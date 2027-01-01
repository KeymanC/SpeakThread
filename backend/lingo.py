# -*- coding: utf-8 -*-
"""SpeakThread 后端模块：lingo（FIX-05 从 server.py 纯搬移拆分，逻辑零改动）"""

import argparse
import collections   # FIX-R6-02（v0.7.13）：post_check_correction 用 Counter
import datetime
import difflib
import hashlib
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import ipaddress
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


__all__ = ['_CONTRA_MAP', '_norm_sentence', '_norm_word', 'score_pronunciation', '_BE_AGREE', '_DID_PAST', 'GRAMMAR_RULES', '_STT_FILLER', 'clean_transcript', 'grammar_rules', 'normalize_sentence', 'apply_grammar_fixes', 'PROTECTED_PHRASES', '_protect_ok', 'llm_correction_reasonable', '_VAGUE_WHY', 'sanitize_why', 'merge_grammar', 'build_issue_lines',
           # FIX-R4-01（v0.7.12）：纠错护栏 + 规则补全
           'GRAMMAR_MAX_CHARS', 'correction_is_copy_paste', 'fix_is_noop_copy', '_BARE_VERBS', '_BARE_VERB_SET', '_WANT_VERBS',
           # FIX-R5-07（v0.7.12）：口语缩音移出纠错（advisory 清单）
           'COLLOQUIAL_FORMS',
           # FIX-R6-01/02（v0.7.13）：规则收敛 + 确定性后校验
           'close_rules', 'post_check_correction', 'guard_chat_reply', 'PRONOUN_GROUP', 'PERFECT', 'PAST_TIME',
           # FIX-R7-01/02/04/13/14（v0.7.14）：误伤收窄 + 词边界替换 + 后校验 v3 + detail 过滤
           '_post_check_v3', '_gerund', '_boundary_pattern', '_AMBIG_NOUN', '_filter_details']

_CONTRA_MAP = {
    "i'm": "i am", "i've": "i have", "i'll": "i will", "i'd": "i would",
    "don't": "do not", "doesn't": "does not", "didn't": "did not",
    "can't": "cannot", "won't": "will not", "wouldn't": "would not",
    "shouldn't": "should not", "isn't": "is not", "aren't": "are not",
    "wasn't": "was not", "weren't": "were not", "haven't": "have not",
    "hasn't": "has not", "it's": "it is", "that's": "that is",
    "you're": "you are", "we're": "we are", "they're": "they are",
    "he's": "he is", "she's": "she is", "what's": "what is",
    "let's": "let us", "here's": "here is", "there's": "there is",
}

def _norm_sentence(s):
    s = str(s or "").lower()
    for k, v in _CONTRA_MAP.items():
        s = re.sub(r"\b" + re.escape(k) + r"\b", v, s)
    s = re.sub(r"[^a-z0-9]+", " ", s)   # 标点全部替换为空格
    return re.sub(r"\s+", " ", s).strip()

def _norm_word(w):
    return re.sub(r"[^a-z0-9'’-]", "", str(w).lower())

def _confidence(score, exact):
    """FIX-01（Step A）：置信度分级——评分只是 ASR 转写对齐，不是声学发音判定。
    exact 且 score>=90 → high；score>=85 非 exact → medium；其余 → low。"""
    if exact and score >= 90:
        return "high"
    if score >= 85:
        return "medium"
    return "low"


def score_pronunciation(target, transcript):
    """逐词对齐打分 → {score, exact, words:[{w,status,heard?}], extra:[...]}。
    status: ok=读对 / wrong=读成别的词 / missing=漏读。extra=多说的词。
    评审BUG-09：分母取两侧较大值——旧公式 (ok+wrong)/len(tw) 让「多说一整句」
    也能拿高分；现在 base=ok/max(|tw|,|hw|)，多词按比例扣 extra 分（封顶 50%）。
    FIX-01（Step A）：新增 basis/advisory/confidence——口径是「转写匹配」而非
    「发音评分」；ASR 误识（with oat→without、I'd→I）不得输出为确定性错误。"""
    tw = [w for w in target.split() if _norm_word(w)]
    hw = [w for w in transcript.split() if _norm_word(w)]
    if not tw:
        return {"score": 0, "exact": False, "target": target,
                "transcript": transcript.strip(), "words": [], "extra": [],
                "basis": "asr_transcript_alignment", "advisory": True,
                "confidence": _confidence(0, False)}
    sm = difflib.SequenceMatcher(None, [_norm_word(w) for w in tw],
                                 [_norm_word(w) for w in hw], autojunk=False)
    statuses, extra, ok = [], [], 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for w in tw[i1:i2]:
                statuses.append({"w": w, "status": "ok"}); ok += 1
        elif tag == "replace":
            for k in range(max(i2 - i1, j2 - j1)):
                if k < i2 - i1 and k < j2 - j1:
                    statuses.append({"w": tw[i1 + k], "status": "wrong", "heard": hw[j1 + k]})
                elif k < i2 - i1:
                    statuses.append({"w": tw[i1 + k], "status": "missing"})
        elif tag == "delete":
            for k in range(i1, i2):
                statuses.append({"w": tw[k], "status": "missing"})
        elif tag == "insert":
            extra.extend(hw[j1:j2])
    denom = max(len(tw), len(hw), 1)            # 关键：分母取两侧较大值
    base = ok / denom
    extra_pen = min(0.5, len(extra) / max(len(tw), 1) * 0.5)
    score = int(round(100 * max(0.0, base - extra_pen)))
    exact = (ok == len(tw) and not extra)
    score = max(0, min(100, score))
    conf = _confidence(score, exact)
    return {"score": score, "exact": exact, "target": target,
            "transcript": transcript.strip(), "words": statuses, "extra": extra,
            "basis": "asr_transcript_alignment",
            "advisory": conf != "high", "confidence": conf}


# 2026-12-29 用户要求：FEAT-11「桌面提醒任务」整体移除——
# run_notify / schtasks_reminder / REMINDER_TASK 及 /api/reminder/test、/api/reminder/task 已删除。

# ------------------------------------------------------------------
# FIX-12（M3）：数据模型 v2 —— history + schemaVersion + 每日自动备份
# ------------------------------------------------------------------
_BE_AGREE = {
    "i is": "I am", "he are": "he is", "she are": "she is",
    "they is": "they are", "you is": "you are", "we is": "we are",
}
_DID_PAST = {
    "went": "go", "ate": "eat", "saw": "see", "came": "come", "bought": "buy",
    "had": "have", "got": "get", "took": "take", "made": "make", "found": "find",
    "said": "say", "knew": "know", "thought": "think", "told": "tell",
    "left": "leave", "felt": "feel", "met": "meet", "wrote": "write",
    "drank": "drink", "gave": "give", "ran": "run",
}

# FIX-R4-01（v0.7.12，评审 P0-1 / P1-4）：
#   · want/need/like… 后直接跟动词原形 → 补 to（I want to order，不是 I want order）
#   · 三单规则补 go/do/have 等高频动词（不规则映射单列）
#   · 双重比较级从 15 个词枚举改为全量 -er 形容词表（more taller → taller）
_BARE_VERBS = (
    "order|go|see|buy|eat|drink|ask|know|learn|start|stop|stay|come|get|make|take|have|find|"
    "tell|say|play|watch|read|write|meet|call|help|work|study|live|travel|book|pay|check|sit|"
    "stand|wait|talk|speak|try|use|open|bring|give|send|do|swim|run|cook|clean|sleep|dance|"
    "sing|drive|walk|join|visit|finish|practice|relax|rest|chat|keep|borrow|change|move"
)
_BARE_VERB_SET = set(_BARE_VERBS.split("|"))
_WANT_VERBS = "want|need|like|love|hate|hope|plan|try|decide"
# FIX-R7-01（v0.7.14）：这些词同时是高频名词 —— "need help / need rest / need work / need a change"
# 在 want/need/like/love/hate/hope/plan/try/decide 后完全可能是名词宾语，规则不得把它当动词加 to。
_AMBIG_NOUN = {"help", "rest", "work", "sleep", "change", "call", "check", "pay"}
_TP_IRREGULAR = {"go": "goes", "do": "does", "have": "has"}
_ER_ADJ = (
    "better|worse|easier|older|younger|bigger|smaller|faster|slower|cheaper|higher|lower|nicer|"
    "warmer|colder|taller|longer|harder|stronger|louder|cleaner|brighter|darker|deeper|nearer|"
    "richer|poorer|simpler|larger|happier|busier|prettier|heavier|earlier|shorter|thicker|"
    "thinner|wider|safer|smarter|further|farther|closer|funnier|drier|wetter"
)
# 前置护栏：did/does/do/don't 等助动词后的原形是正确的（Did she say…）
_TP_AUX_GUARD = re.compile(
    r"(?:^|\s)(?:did|does|do|didn'?t|doesn'?t|don'?t|will|would|can|could|should|must|may|to|let)\s+$",
    re.IGNORECASE)

# FIX-R7-14（v0.7.14）：动名词变形辅助（不规则表 + 常规规则）
_GERUND_EXC = {"run": "running", "swim": "swimming", "sit": "sitting", "get": "getting", "put": "putting",
               "begin": "beginning", "chat": "chatting", "stop": "stopping", "cut": "cutting", "drive": "driving",
               "write": "writing", "make": "making", "take": "taking", "give": "giving", "use": "using",
               "come": "coming", "have": "having", "dance": "dancing", "ride": "riding", "smoke": "smoking",
               "practice": "practicing", "live": "living", "move": "moving", "lie": "lying",
               "die": "dying", "tie": "tying", "play": "playing", "study": "studying", "try": "trying"}


def _gerund(v):
    v = v.lower()
    if v in _GERUND_EXC:
        return _GERUND_EXC[v]
    if v.endswith("ie"):
        return v[:-2] + "ying"
    if v.endswith("e") and not v.endswith("ee") and len(v) > 2:
        return v[:-1] + "ing"
    return v + "ing"


def _third_person_skip(m):
    if _TP_AUX_GUARD.search(m.string[:m.start()]):
        return True
    verb = m.group(2).lower()
    if verb in _WANT_VERBS.split("|"):
        nxt = re.match(r"\s+([A-Za-z']+)", m.string[m.end():])
        if nxt and nxt.group(1).lower() in _BARE_VERB_SET:
            return True   # he want go → 交给「he wants to go」组合规则
    return False


def _third_person_fix(m):
    verb = m.group(2)
    low = verb.lower()
    if low in _TP_IRREGULAR:
        return f"{m.group(1)} {_TP_IRREGULAR[low]}"
    return f"{m.group(1)} {verb}s"


# FIX-R5-07（v0.7.12，评审 P1-4）：口语缩音是自然口语，不是语法错误 → 移出 GRAMMAR_RULES，
# 不再判 issue、不进错题本/弱点画像。保留在清单里只作文档/可选提示（advisory）用途。
COLLOQUIAL_FORMS = (
    r"\bgonna\b", r"\bwanna\b", r"\bgotta\b", r"\bkinda\b", r"\bsorta\b",
    r"\blemmes?\b", r"\bgimme\b", r"\bshoulda\b", r"\bcoulda\b", r"\bwoulda\b",
)

GRAMMAR_RULES = [
    # ---- 原有：同音词（保守语境限定） ----
    # (正则, 修正, 中文解释, 弱点分类 cat)  ← FIX-R5-04（v0.7.12）：第 4 元素必须是 data/weakness_rules.json 的规则 id
    (r"\byour\b(?=\s+(?:the|this|that|is|are|was|were|am|'m|'s|not|very|really|so|best|better|"
     r"going|coming|leaving|waiting|trying|doing|working|sleeping|looking|listening|reading|running)\b)",
     "you're", "your 是「你的」，这里应为 you're（you are）", "word_choice"),
    # 「can here the bird」类：情态动词后几乎必然是 hear（听见），不是 here（这里）
    (r"\b(can|could|will|would|should|must|did)\s+here\b",
     "{1} hear", "情态动词后应为 hear（听见），不是 here（这里）", "word_choice"),
    # FIX-R7-01（v0.7.14）：lookahead 删掉 right|left|very —— their right / their left hands /
    # their very own 都是「their + 名词」，不是 they are
    (r"\btheir\b(?=\s+(?:going|coming|not|here|waiting|already|always|trying)\b)",
     "they're", "their 是「他们的」，这里应为 they're（they are）", "word_choice"),
    (r"\bthere\b(?=\s+(?:own|money|books|car|house|friend|parents|name|idea|people|wife|husband|kids)\b)",
     "their", "there 是「那里」，这里应为 their（他们的）", "word_choice"),
    (r"\bits\b(?=\s+(?:raining|going|snowing|cold|hot|late|dark|not|been|fine|okay|ok|sunny|windy)\b)",
     "it's", "its 是「它的」，这里应为 it's（it is）", "word_choice"),
    (r"\bloose\b(?=\s+(?:weight|a|my|the|your)\b)",
     "lose", "loose 是「松的」，这里应为 lose（丢失/减掉）", "word_choice"),
    # ---- A. STT 同音误听（语音转写高频形态） ----
    # 「to much / two much」→ too much：STT 常把 too 转成 to/two
    (r"\b(?:to|two)\s+much\b", "too much", "STT 常把 too much 误听成 to/two much", "word_choice"),
    # FIX-R7-01（v0.7.14）：删除「to + 形容词 → too」规则 —— to 是介词时后面完全可以跟
    # 「形容词+名词」（to old town / to good restaurants / listen to old songs），该规则
    # 的前提「语法上不存在 to+形容词」是错的，12 句误伤里 3 句来自它。整条删除交给 LLM。
    # 「their is/was」→ there：their 后必接名词，接 be 动词必为 there be 句型
    (r"\btheir\b(?=\s+(?:is|was|are|been|being)\b)",
     "there", "their is/are 应为 there is/are（there be 句型）", "word_choice"),
    # 「its a/an」→ it's：后接冠词必为 it is
    (r"\bits\b(?=\s+(?:a|an)\b)", "it's", "后接冠词时应为 it's（it is），不是 its", "word_choice"),
    # ---- C. 中式口语高频语法错误 ----
    # 三单 + want/need/like… + 动词原形（he want go home → he wants to go home）
    # 必须排在通用三单规则之前，且通用三单规则的 lambda 会让位给本条
    (r"\b(he|she|it)\s+(" + _WANT_VERBS + r")\s+(" + _BARE_VERBS + r")\b",
     lambda m: None if (_TP_AUX_GUARD.search(m.string[:m.start()])
                        or m.group(3).lower() in _AMBIG_NOUN)   # FIX-R7-01：need help 类名词宾语
     else f"{m.group(1)} {m.group(2)}s to {m.group(3)}",
     "第三人称单数 + want/need/like 后接动词：he wants to go / she likes to order", "verb_pattern"),
    # want/need/like… 后直接跟动词原形 → 加 to（I want order → I want to order）
    (r"\b(" + _WANT_VERBS + r")\s+(" + _BARE_VERBS + r")\b",
     lambda m: None if (m.group(2).lower() in _AMBIG_NOUN   # FIX-R7-01：I need help. 是正确句
                        or re.search(r"(?:^|\s)(?:he|she|it)\s+$", m.string[:m.start()], re.IGNORECASE))
     else f"{m.group(1)} to {m.group(2)}",
     "want/need/like 后接动词要加 to：want to order / need to go", "verb_pattern"),
    # 三单：he/she/it + 规则动词原形 → 加 -s（go/do/have 不规则单列）
    # FIX-R7-01：put/cut/set/read 过去式同形（She put… / He read…），三单规则无法判断时态
    # → 移出词表，交给 LLM；宁可漏检不可错改
    (r"\b(he|she|it)\s+(want|like|need|say|look|work|live|come|speak|play|use|help|call|"
     r"open|clean|cook|drive|walk|stay|ask|finish|smoke|listen|order|go|do|have|get|make|take|"
     r"know|think|give|find|tell|feel|bring|begin|keep|hold|write|stand|hear|mean|meet|"
     r"run|pay|sit|grow|lose|fall|send|build|understand|draw|break|spend|rise)\b",
     lambda m: None if _third_person_skip(m) else _third_person_fix(m),
     "第三人称单数：he/she/it 后动词加 -s（he wants / she likes）", "agreement"),
    (r"\b(he|she|it)\s+don't\b", "{1} doesn't", "第三人称单数否定：he/she/it 用 doesn't，不用 don't", "agreement"),
    # be 动词搭配错误（I is / he are 类）
    (r"\b(I\s+is|he\s+are|she\s+are|they\s+is|you\s+is|we\s+is)\b",
     lambda m: _BE_AGREE.get(re.sub(r"\s+", " ", m.group(1)).lower(), m.group(1)),
     "主谓一致：I am / he is / they are", "agreement"),
    # 「I am agree」（「我同意」直译）→ I agree
    (r"\bI\s+am\s+agree\b", "I agree", "agree 是动词，不加 am：I agree", "verb_pattern"),
    # 「I no + 动词」（「我不……」直译）→ I don't + 动词
    (r"\bI\s+no\s+(have|like|want|need|know|understand|smoke|drink|play|work|go|eat)\b",
     lambda m: f"I don't {m.group(1)}", "否定用 don't：I don't have，不是 I no have", "negation"),
    # 情态动词后不加 to
    (r"\b(can|could|will|would|should|must)\s+to\b", "{1}", "情态动词（can/will/must…）后不加 to", "modal_aux"),
    # did / didn't 后动词原形
    (r"(\bdidn'?t|\bdid\s+not|\bdid)\s+(went|ate|saw|came|bought|had|got|took|made|found|"
     r"said|knew|thought|told|left|felt|met|wrote|drank|gave|ran)\b",
     lambda m: f"{m.group(1)} {_DID_PAST[m.group(2)]}", "did/didn't 后动词用原形：didn't go，不是 didn't went", "modal_aux"),
    # FIX-R4-02（v0.7.12 真机补充）：助动词否定后接 has → have
    # 真机案例：「Don't has any idea.」旧版规则没命中 → 落到 3B 被改成「Don't know any idea.」（错改）
    (r"\b(don'?t|doesn'?t|didn'?t|do\s+not|does\s+not|did\s+not|do|does|did)\s+has\b",
     "{1} have", "助动词 do/does/did（含否定）后接动词原形：don't have，不是 don't has", "modal_aux"),
    # 「for to」→ for
    (r"\bfor\s+to\b", "for", "介词 for 后不加 to", "verb_pattern"),
    # ---- D. 冗余表达 ----
    # FIX-R4-01：双重比较级改为全量 -er 形容词表（more taller → taller，more easier → easier）
    (r"\bmore\s+(" + _ER_ADJ + r")\b", "{1}", "双重比较级冗余：直接用 better/easier/taller，不说 more better", "comparison"),
    (r"\breturn\s+back\b", "return", "return 本身含「返回」，去掉 back", "redundancy"),
    (r"\brepeat\s+again\b", "repeat", "repeat 本身含「重复」，去掉 again", "redundancy"),
    # FIX-R7-17（v0.7.14）：discuss about 扩展到所有变形（discussed/discusses/discussing about）
    (r"\b(discuss|discusses|discussed|discussing)\s+about\b",
     lambda m: m.group(1), "discuss 是及物动词，不加 about：discuss the plan", "prepositions"),
    (r"\bexplain\s+(me|us|him|her|them)\b", "explain to {1}", "explain 接人要用 to：explain to me", "prepositions"),
    # FIX-R6-01（v0.7.13）：be married with → be married to；marry sb / get married 则只去 with
    # （一条规则 + 回调，避免两条规则同时命中同一片段在 merge 时打架）
    (r"\bmarried\s+with\b",
     lambda m: "married to" if re.search(r"\b(am|is|are|was|were|been|being)\s+$",
                                         m.string[:m.start()], re.IGNORECASE) else "married",
     "「与某人结婚」用 be married to sb / marry sb，不用 married with", "prepositions"),
    # FIX-R7-04（v0.7.14）：enter in → enter 保留；enter into 可能是正确搭配
    # （enter into a contract / agreement）→ 不再规则化
    (r"\benter\s+in\b", "enter", "enter 是及物动词，不加 in：enter the room", "prepositions"),
    # ---- E. FIX-R5-02（v0.7.12，评审 P0-2）：真机高频错句的确定性规则（不交给 3B，避免错改） ----
    # there be 主谓一致（复数限定词）：There is many/several/few books → There are …
    (r"\bthere\s+(is|was)\s+(many|several|few|a\s+number\s+of|two|three|four|five|six|seven|eight|nine|ten)\b",
     lambda m: f"there {'are' if m.group(1).lower() == 'is' else 'were'} {m.group(2)}",
     "there be 就近一致：后面的主语是复数，用 there are/were", "agreement"),
    # 助动词 + 情态动词叠用：Do you can … → Can you …（do/does/did 与情态动词不能叠用）
    (r"\b(do|does|did)\s+(i|you|he|she|it|we|they)\s+(can|could|will|would|should|must)\b",
     lambda m: f"{m.group(3)} {m.group(2)}",
     "疑问句里 do/does/did 与情态动词不能叠用：Do you can → Can you", "modal_aux"),
    (r"\b(do|does|did)\s+(can|could|will|would|should|must)\b",
     lambda m: m.group(2),
     "do/does/did 与情态动词不能叠用：去掉 do/does/did", "modal_aux"),
    # It's rain / It's snow → It's raining / It's snowing（天气用现在进行时）
    (r"\bit'?s\s+(rain|snow)\b(?=\s*(?:now|today|outside|here|hard|heavily|,|\.|!|\?|$))",
     lambda m: f"it's {m.group(1)}ing",
     "天气用现在进行时：It's raining / It's snowing", "tense"),
    # said me that → told me that（said 不直接接人）
    # FIX-R6-10（v0.7.13）：分类 tense → verb_pattern（这是动词搭配问题，不是时态问题）
    (r"\bsaid\s+(me|him|her|us|them)\s+that\b",
     lambda m: f"told {m.group(1)} that", "said 不直接接人：say to sb 或 tell sb that", "verb_pattern"),
    # FIX-R6-01（v0.7.13）：双否定收尾——否定词后接「no + 名词」→ any
    # （He doesn't have no money → He doesn't have any money）
    (r"\b(don'?t|doesn'?t|didn'?t|can'?t|won'?t|couldn'?t|shouldn'?t|wouldn'?t)\s+"
     r"(have|got|need|want|like|know|see|say|do|make|take|eat|drink|buy|use)\s+no\b(?=\s+[a-z])",
     lambda m: f"{m.group(1)} {m.group(2)} any",
     "否定句里用 any，不用 no（不说 doesn't have no money）", "negation"),
    # ---- F. FIX-R7-14（v0.7.14）：高频漏检补丁（6 类 8 条）----
    # 每条都必须能在 grammar_clean.jsonl 40 句上零命中（FEAT-R7-01 反例语料钉死）
    # ① had better to → had better
    (r"\bhad\s+better\s+to\b", "had better", "had better 后直接跟动词原形，不加 to：had better go", "modal_aux"),
    # ② a good news → good news（news 不可数；只配固定形容词表，避免误伤）
    (r"\b(a|an)\s+(good|bad|great|important|interesting|useful|sad|wonderful)\s+news\b",
     lambda m: f"{m.group(2)} news", "news 不可数，不加 a/an：good news 或 a piece of good news", "agreement"),
    # ③ am/are living … since → have been living（I/you/we/they）
    (r"\b(I|you|we|they)\s+(?:am|are)\s+(living|working|studying|staying)\b(?=.*\bsince\b)",
     lambda m: f"{m.group(1)} have been {m.group(2)}",
     "since 接时间点要用现在完成（进行）时：I have been living here since 2010", "tense"),
    # ③' he/she/it is living … since → has been living
    (r"\b(he|she|it)\s+is\s+(living|working|studying|staying)\b(?=.*\bsince\b)",
     lambda m: f"{m.group(1)} has been {m.group(2)}",
     "since 接时间点要用现在完成（进行）时：He has been living here since 2010", "tense"),
    # ④ 插入语后的谓语跟真正主语一致（受控：只改 are/were，且要求后接 -ing；
    #    主语中心词以 s 结尾视为复数 → 跳过；不上线 have→has（误伤大于收益））
    (r"\b([A-Za-z]+),\s*(?:together with|along with|as well as|including)\b[^,]*,\s*(are)\b(?=\s+\w+ing\b)",
     lambda m: None if m.group(1).lower().endswith("s")
     else m.group(0)[: -len(m.group(2))] + "is",
     "插入语不改变主语的数：Professor Smith, together with his students, is coming", "agreement"),
    (r"\b([A-Za-z]+),\s*(?:together with|along with|as well as|including)\b[^,]*,\s*(were)\b(?=\s+\w+ing\b)",
     lambda m: None if m.group(1).lower().endswith("s")
     else m.group(0)[: -len(m.group(2))] + "was",
     "插入语不改变主语的数：… was coming", "agreement"),
    # ⑤ very + 动词 → really（\b 保证不误伤 very likely）
    (r"\bvery\s+(like|love|enjoy|want|hope|agree|thank|hate|prefer)\b",
     lambda m: f"really {m.group(1)}", "very 不能修饰动词，用 really：I really like it", "word_choice"),
    # ⑥ be good at + 动原 → 动名词（仅当该词在 _BARE_VERB_SET 内）
    (r"\b(good|bad|better|excellent|great|amazing|terrible)\s+at\s+([a-z]+)\b",
     lambda m: None if m.group(2).lower() not in _BARE_VERB_SET
     else f"{m.group(1)} at {_gerund(m.group(2))}",
     "介词 at 后接动名词：good at playing / good at cooking", "verb_pattern"),
]

# ---------- STT 转写预处理（确定性，不占 issues） ----------
_STT_FILLER = re.compile(r"^(?:um+|uh+|er+|erm+|mm+|hmm+|ah+)\s*[.,!]?\s+", re.IGNORECASE)

def clean_transcript(text):
    """剥离语音识别文本开头的填充词（um/uh/er…）并折叠多余空格。
    「um, I want…」→「I want…」；只在 /api/llm/grammar 入口调用，
    不算纠错 issue、不影响 golden 规则层。"""
    t = re.sub(r"\s+", " ", (text or "").strip())
    for _ in range(3):  # 连续多个填充词，防呆上限
        m = _STT_FILLER.match(t)
        if not m:
            break
        t = t[m.end():]
    return t

def grammar_rules(text):
    """跑确定性同音词/语法/冗余规则，返回 [{fragment, fix, why, cat}]。
    FIX-R5-13（v0.7.12）：同一规则在句中出现多处时逐处匹配（旧版 re.search 只改第一处）；
    FIX-R5-04（v0.7.12）：每条带 cat（弱点分类 id，对应 data/weakness_rules.json）。"""
    out, seen = [], set()
    for rule in GRAMMAR_RULES:
        pattern, fix, why = rule[0], rule[1], rule[2]
        cat = rule[3] if len(rule) > 3 else ""
        for m in list(re.finditer(pattern, text, re.IGNORECASE))[:2]:
            # fix 三种形态：函数（不规则变化；返回 None → 上下文护栏跳过本条）/ 模板 {1} / 纯文本
            f = fix
            if callable(f):
                f = f(m)
                if not f:
                    continue  # 规则自带的上下文护栏判定「此处无错」→ 跳过
            elif "{" in f:
                f = re.sub(r"\{(\d)\}", lambda mm: m.group(int(mm.group(1))) or "", f)
            k = (m.group(0).lower(), f.lower())
            if k in seen:
                continue
            seen.add(k)
            out.append({"fragment": m.group(0), "fix": f, "why": why, "cat": cat})
    # FIX-02（BUG-02）：「句首大写」不再占用 issue——它是规范化步骤（normalize_sentence），
    # 原实现命中后把 LLM 纠错结果整体吞掉（规则优先 + 短路），现在两者合并。
    return out

def normalize_sentence(text):
    """FIX-02：句首小写→大写规范化。不占用 issue、不触发短路、不进 issues 体系。"""
    t = (text or '').strip()
    return (t[0].upper() + t[1:]) if t and 'a' <= t[0] <= 'z' else t

def _boundary_pattern(frag):
    """FIX-R7-02（v0.7.14）：按 fragment 首尾字符类型补词边界，防短片段误伤同词内子串。
    - 首字符是字母/数字 → 左侧要求非 [A-Za-z0-9]；
    - 尾字符是字母/数字 → 右侧要求非 [A-Za-z0-9]；
    两端都非字母数字（如 "It's" 的引号类）不补对应侧。"""
    f = re.escape(frag)
    if frag and re.match(r"[A-Za-z0-9]", frag[0]):
        f = r"(?<![A-Za-z0-9])" + f
    if frag and re.match(r"[A-Za-z0-9]", frag[-1]):
        f = f + r"(?![A-Za-z0-9])"
    return re.compile(f, re.IGNORECASE)


def apply_grammar_fixes(text, detail):
    """把 issues 逐条替换回原句，得到「修正后的完整句子」（BUG-04 对照展示用）。
    结尾统一走 normalize_sentence（FIX-02：句首大写规范化，规则 + LLM 替换一起应用）。"""
    out = text
    for it in detail or []:
        frag = (it.get("fragment") or "").strip()
        fix = (it.get("fix") or "").strip()
        if not frag or not fix or len(frag) <= 1:
            # 单字符条目：跳过全局 sub，防止把词中的单字母误替换
            continue
        # FIX-R7-02（v0.7.14）：词边界替换——"to→too" 不得把 town 改成 toown
        out = _boundary_pattern(frag).sub(lambda _m: fix, out)   # FIX-R5-13：同句多处全部替换
    return normalize_sentence(out)

# ---------- FIX-R7-13（v0.7.14）：detail 只保留原文中真实出现的片段 ----------
def _filter_details(details, original):
    """只保留 fragment 真在原文出现的明细（去掉收敛中间态产物，如 doesn't have no）；
    同一片段被更长片段包含时保留更长的那条。"""
    lo = (original or "").lower()
    out = []
    for d in details:
        frag = str(d.get("fragment") or "")
        if not frag:
            continue
        if frag.lower() not in lo:
            continue
        if any(frag.lower() in x.get("fragment", "").lower() and x is not d for x in out):
            continue  # 已有更长的片段覆盖它
        out = [x for x in out if not (x.get("fragment", "").lower() in frag.lower() and x is not d)]
        out.append(d)
    return out


# ---------- FIX-R6-01（v0.7.13）：规则收敛（close_rules） ----------
def close_rules(text, max_rounds=2):
    """把 grammar_rules 反复应用到文本上直到收敛（一轮 grammar_rules(corrected)==[] 即稳定）。
    返回 (corrected, details, stable)：
    - details 合并各轮命中，按 (fragment, fix) 去重，保留第一轮命中（why/cat 一致）
    - stable=False：max_rounds 用尽仍有命中，或某轮应用后文本没变（死循环护栏）
      —— 调用方据此降 confidence=medium / verified=False，宁缺毋错。
    双否定案例（He don't have no money）：第一轮主谓一致改 doesn't，
    第二轮双否定规则才能命中，两轮收敛后才 stable=True。"""
    current = (text or "").strip()
    all_details, seen = [], set()
    stable = False
    for _ in range(max_rounds + 1):
        detail = grammar_rules(current)
        if not detail:
            stable = True
            break
        for d in detail:
            k = ((d.get("fragment") or "").lower(), (d.get("fix") or "").lower())
            if k in seen:
                continue
            seen.add(k)
            all_details.append(dict(d))
        nxt = apply_grammar_fixes(current, detail)
        if nxt.strip().lower() == current.strip().lower():
            break   # 应用后没变化 → 别再空转，判不稳定
        current = nxt
    # FIX-R7-13（v0.7.14）：只保留 fragment 真在原文出现的明细（去掉收敛中间态产物）
    return current, _filter_details(all_details, text), stable

# ---------- FIX-R6-02（v0.7.13）：确定性后校验（纯函数，不调模型） ----------
# 三类「结构合法但语义错」的确定性检测：
#   ① 人称组翻转（He suggested me… → He suggested that he…）—— 换了「谁做谁的事」
#   ② 完成时 + 过去时间词（I have gone to Beijing last week.）—— 自相矛盾
#   ③ 片段级自相矛盾（fix 是 -ing 形式，why 却说不定式/原形）
PRONOUN_GROUP = {
    "i": "1s", "me": "1s", "my": "1s", "mine": "1s",
    "you": "2", "your": "2", "yours": "2",
    "he": "3m", "him": "3m", "his": "3m",
    "she": "3f", "her": "3f", "hers": "3f",
    "it": "3n", "its": "3n",
    "we": "1p", "us": "1p", "our": "1p", "ours": "1p",
    "they": "3p", "them": "3p", "their": "3p", "theirs": "3p",
}
# 不规则过去分词表（bought/gone/seen…）——只靠 ed/en 后缀会漏掉，r6-13 的
# 「have bought」就是漏检案例（bought 不以任何规则后缀结尾）。
_IRREG_PP = ("bought gone seen done made taken given written spoken known thrown "
             "drawn felt held kept lost met set shown stood understood worn won "
             "built caught thought brought taught left put cut hit hurt read "
             "rung risen flown driven ridden stolen washed")
IRREG_ALT = "|".join(_IRREG_PP.split())
PERFECT = re.compile(r"\b(have|has|had)\s+(?:\w+\s+)?(?:" + IRREG_ALT + r"|\w+(?:ed|en|ne|one|een|ade|own|aid|ung|ound))\b",
                     re.IGNORECASE)
PAST_TIME = re.compile(r"\b(last\s+(?:night|week|month|year|time)|yesterday|ago|in\s+(?:19|20)\d\d)\b",
                       re.IGNORECASE)

# ---------- FIX-R7-04（v0.7.14）：后校验 v3 —— 三类新拒绝 ----------
_INDEF_SUBJ_BAD = re.compile(
    r"\b(everyone|everybody|someone|somebody|anyone|anybody|nobody|no\s+one|each|neither|either|"
    r"one\s+of|each\s+of)\b(?:\s+[a-z']+){0,2}?\s+"
    r"(have|do|are|were|don't|aren't|weren't|know|want|like|need|go|make|take|say|think|live|work|seem|feel)\b",
    re.IGNORECASE)
_PROTECTED_COLLOCATIONS = (
    "enter into", "look forward to", "be used to", "get used to", "depend on", "arrive at", "arrive in",
    "apply for", "wait for", "agree with", "believe in", "belong to", "pay for", "take care of",
    "married to", "interested in", "good at", "afraid of", "proud of", "famous for",
)
# FIX-R7-04（v0.7.14）：按文档测试用例为准——搭配允许首词屈折变化
# （"entered into" / "looking forward to"），字面 "enter into" 子串判断会漏掉 "entered into"。
_PROTECTED_COLLOC_RE = tuple(re.compile(r"\b" + r"\w*\s+".join(col.split()) + r"\b",
                                        re.IGNORECASE)
                             for col in _PROTECTED_COLLOCATIONS)
_CONJ_PAIR = re.compile(r"\b(although|though|even\s+though)\b", re.IGNORECASE)


def _post_check_v3(o, c):
    """FIX-R7-04（v0.7.14）三类新拒绝。o/c 为原始句（内部大小写不敏感）。"""
    # ① although/though … but 被改成 although … and：关联词冲突未解决。
    #    按文档测试用例为准：删 but 保留 although（正确改法）必须放行；
    #    只有「but 消失 + 凭空出现 and」才拒。
    if _CONJ_PAIR.search(o) and re.search(r"\bbut\b", o, re.IGNORECASE):
        if (not re.search(r"\bbut\b", c, re.IGNORECASE)
                and re.search(r"\band\b", c, re.IGNORECASE)
                and not re.search(r"\band\b", o, re.IGNORECASE)):
            return False, "conj_pair_unresolved"
    # ② 不定代词主谓一致在 corrected 里仍未解决（Everyone have… / Everyone have their own opinions）
    if _INDEF_SUBJ_BAD.search(c):
        return False, "agreement_unresolved"
    # ③ 受保护搭配被删介词（enter into a contract → entered a contract；允许 entered/looking 屈折）
    for rx in _PROTECTED_COLLOC_RE:
        if rx.search(o) and not rx.search(c):
            return False, "protected_collocation:" + rx.pattern
    return True, ""


def post_check_correction(orig, corrected, detail=None):
    """确定性后校验（评审 R6-02 核心）：LLM 改写的 corrected 是否「结构合法但语义错」。
    只作用于 LLM 改法（rule 路径不走本函数——规则层是确定性的、有 golden 护栏）。
    返回 (ok, reason)；宁缺毋错：拿不准就拒（reason 进指标/日志，供 quality_probe 归因）。"""
    o, c = (orig or "").strip(), (corrected or "").strip()
    if not c or c.lower() == o.lower():
        return False, "empty_or_unchanged"
    # ① 人称/主语组不得改变（He suggested me → He suggested that he：{he,me}→{he,he} 直接拒）
    def groups(t):
        cnt = collections.Counter()
        for w in re.findall(r"[A-Za-z']+", t.lower()):
            if w in PRONOUN_GROUP:
                cnt[PRONOUN_GROUP[w]] += 1
        return cnt
    if groups(o) != groups(c):
        return False, "pronoun_changed"
    # ② 改句同时带完成时与明确过去时间点（… have gone … last week / a week ago）——自相矛盾。
    #    FIX-R6-02 收紧（r6-13 真机）：只看改句、不看原文是否有完成时——原文
    #    「I have bought … last week.」本身就矛盾，LLM 保留 have bought 只换时间词
    #    同样是错改法；旧条件 not PERFECT.search(o) 会让 r6-13 永远不触发。
    if PERFECT.search(c) and PAST_TIME.search(c):
        return False, "perfect_with_past_time"
    # ③ 改完还命中确定性规则 → 拒（没改到点上 / 自己新引入错误）
    if grammar_rules(c):
        return False, "still_hits_rule"
    # ④ 长度失控（防整句重写混进单条改法）
    if abs(len(c) - len(o)) > max(20, int(0.6 * len(o))):
        return False, "too_long_change"
    # ⑤ 改动片段必须真的出现在原文对应处（防幻觉改法）
    for d in (detail or []):
        frag = str(d.get("fragment") or "").strip()
        if frag and frag.lower() not in o.lower():
            return False, "fragment_not_in_origin"
    # ⑥ FIX-R7-04（v0.7.14）：后校验 v3 —— although…but / 不定代词一致 / 受保护搭配
    ok3, why3 = _post_check_v3(orig, corrected)
    if not ok3:
        return False, why3
    return True, ""


# FIX-R7-08（v0.7.14）：对话输出护栏 —— 3B 对话回复的确定性检查（评审 §1.6）。
# 返回 (kind, cleaned)：kind 为空表示通过；cleaned 为最终文本（too_long 时为截断后前 3 句）。
_CHAT_CJK = re.compile(r"[\u4e00-\u9fff]")
_CHAT_META_AI = re.compile(r"\bas an ai\b|\bai language model\b|\blanguage model\b|作为一个?\s*ai|人工智能助手", re.I)
_CHAT_META_TASK = re.compile(r"\b(python|javascript|java|sql|code|function|script|poem|essay|translate the following)\b", re.I)
_CHAT_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
# FIX-R7-08：护栏开关（回滚 = 改 False 即恢复透传，见文档 §FIX-R7-08 回滚）
_CHAT_GUARD_ON = True


def guard_chat_reply(text, user_text=""):
    """对话回复护栏（纯函数）。kind: empty / non_english / meta_ai / too_long / ""(通过)。"""
    t = (text or "").strip()
    if not t:
        return ("empty", "")
    cjk = len(_CHAT_CJK.findall(t))
    latin = len(re.findall(r"[A-Za-z]", t))
    if cjk >= 6 and cjk >= latin:                       # 中文占优/成句 → 拒
        return ("non_english", "")
    if _CHAT_META_AI.search(t):
        return ("meta_ai", "")
    sents = [s for s in _CHAT_SENT_SPLIT.split(t) if s.strip()]
    words = re.findall(r"[A-Za-z']+", t)
    if len(sents) > 4 or len(words) > 60:
        return ("too_long", " ".join(sents[:3])[:280])  # 按句子切，不截半词
    return ("", t)

# ---------- 评审BUG-03（P0-3）：纠错保守合并 + 护栏 ----------
# 固定搭配保护表：纠错不得吞掉原文里的这些搭配（3B 常把 going to 当错误改写）
PROTECTED_PHRASES = (
    "going to", "want to", "wanna", "have to", "has to", "had to", "used to",
    "able to", "supposed to", "looking forward to", "would like to", "there is",
    "there are", "a lot of", "kind of", "sort of", "in order to",
)

def _protect_ok(text, corrected):
    """纠错不得吞掉原文中的固定搭配（评审BUG-03）。"""
    if not corrected:
        return False
    low_t, low_c = text.lower(), corrected.lower()
    return all(p not in low_t or p in low_c
               or (p == "there is" and "there are" in low_c)
               or (p == "there are" and "there is" in low_c)
               for p in PROTECTED_PHRASES)

# ---------- FIX-R4-01（v0.7.12，评审 P0-1）：纠错护栏 2.0 ----------
GRAMMAR_MAX_CHARS = 300   # /api/llm/grammar 的 text 长度上限（超长直接 400，不再截断/硬判）

def _tokens(text):
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def _fold_repeats(tokens):
    """折叠紧邻重复的 n-gram（n=4,3,2）：['a','b','c','b','c'] → ['a','b','c']"""
    toks = list(tokens)
    changed = True
    while changed:
        changed = False
        i = 0
        while i < len(toks):
            hit = False
            for n in (4, 3, 2):
                if i + 2 * n <= len(toks) and toks[i:i + n] == toks[i + n:i + 2 * n]:
                    del toks[i + n:i + 2 * n]
                    changed = True
                    hit = True
                    break
            if not hit:
                i += 1
    return toks


def correction_is_copy_paste(orig, corrected):
    """3B 的 corrected 把原文片段再抄一遍（'...flat white flat white'）→ 判为异常修正。
    规则：① corrected 新增了原句没有的「紧邻重复 n-gram」；② 新增三连重复词；
    ③ 词数异常膨胀（增量 > max(2, 原词数/2)）。"""
    if not orig or not corrected:
        return False
    ot, ct = _tokens(orig), _tokens(corrected)
    if not ct:
        return False
    # ① 紧邻重复 n-gram（原句没有这种重复）
    if _fold_repeats(ot) == ot and _fold_repeats(ct) != ct:
        return True
    # ② 三连重复词（原句没有）
    for i in range(len(ct) - 2):
        if ct[i] == ct[i + 1] == ct[i + 2]:
            if not any(ot[j] == ot[j + 1] == ot[j + 2] for j in range(len(ot) - 2)):
                return True
    # ③ 词数异常膨胀
    if len(ct) - len(ot) > max(2, len(ot) // 2):
        return True
    return False


def fix_is_noop_copy(text, fragment, fix):
    """单条改写「把 fragment 后面的原文再抄一遍」：
    text='I want order a flat white.'，fragment='order a'，fix='order a flat white' → True。"""
    t, frag, fx = (text or ""), (fragment or "").strip(), (fix or "").strip()
    if not t or not frag or not fx:
        return False
    if not fx.lower().startswith(frag.lower()) or len(fx) <= len(frag):
        return False
    m = re.search(re.escape(frag), t, re.IGNORECASE)
    if not m:
        return False
    rest = fx[len(frag):].strip()
    tail = t[m.end():].lstrip()
    if not rest or not tail:
        return False
    return tail.lower().startswith(rest.lower())


def llm_correction_reasonable(orig, corrected, detail):
    """整句改写护栏（评审BUG-03）：LLM 的 corrected 不得重写整句、不得增删否定/时态词。
    FIX-R4-01：额外的「复制粘贴式修正」（flat white flat white）一律判为不可信。"""
    if not corrected or corrected.strip() == orig.strip():
        return False
    if correction_is_copy_paste(orig, corrected):
        return False
    if not _protect_ok(orig, corrected):
        return False
    import difflib
    ow, cw = orig.split(), corrected.split()
    sm = difflib.SequenceMatcher(None, ow, cw, autojunk=False)
    changed = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")
    if changed > max(2, len(ow) // 3 + 1):
        return False
    # 否定/时态词不得凭空增删（to 的增删交给搭配保护与 detail 明示）
    for w in ("not", "no", "n't", "never", "already", "yet"):
        if (w in orig.lower().split()) != (w in corrected.lower().split()):
            return False
    return True

# why 模糊/错误模板黑名单 → 中性表述（评审BUG-03：不让 3B 自由生成语法术语）
_VAGUE_WHY = re.compile(r"(主语前加|直接使用动词原形|不需要在|去掉\s*s|不加\s*s)", re.IGNORECASE)

def sanitize_why(fix, why):
    if not why:
        return ""
    if _VAGUE_WHY.search(why):
        return (f"建议改为「{fix}」，请对照标准说法朗读记忆" if fix else "请对照标准说法朗读记忆")
    return why

# ---------- FIX-R3-03：LLM 纠错的 why 模板化（宁可不说理由，也不说错理由） ----------
_BAD_TERM = re.compile(
    r"助动词过去式|感官动词|正在进行|单数第三人称形式不一致|形式不匹配|be动词.*不(匹配|一致)|"
    r"固定搭配，不能单独使用|不需要修正|不需要在|主语前加|表示已经完成", re.IGNORECASE)

def _canon_third_person(f, x):
    m = re.fullmatch(r"\s*(he|she|it)\s+([A-Za-z]+)\s*", f, re.IGNORECASE)
    m2 = re.fullmatch(r"\s*(he|she|it)\s+([A-Za-z]+)\s*", x, re.IGNORECASE)
    if not m or not m2:
        return False
    return m2.group(2).lower() == m.group(2).lower() + "s"

_CANON = [
    (_canon_third_person, "主语是第三人称单数，动词加 -s"),
    (lambda f, x: bool(re.search(r"\b(have|has)\b", f, re.I)) and
                  bool(re.search(r"\b(gone|been)\b", x, re.I)), "have/has 后接过去分词"),
    (lambda f, x: bool(re.search(r"\b(did|didn't|did not|does|doesn't|do|don't)\b\s+\S+", f, re.I)),
     "助动词 did/does/do 后动词用原形"),
    (lambda f, x: "looking forward to" in f.lower() or "look forward to" in f.lower(),
     "look forward to 后接名词或动名词（-ing）"),
    (lambda f, x: "there is" in f.lower() and x.lower().strip().startswith("there are"),
     "there be 就近一致：复数用 there are"),
    # FIX-R5-02（v0.7.12）：新增 3 条标准表述（LLM 建议命中这些模式时 why 用模板，不让 3B 自由发挥）
    (lambda f, x: bool(re.search(r"\bsaid\s+(me|him|her|us|them)\b", f, re.I))
                  and bool(re.search(r"\btold\s+", x, re.I)),
     "said 不直接接人：用 told me that 或 said to me that"),
    (lambda f, x: bool(re.search(r"\b(do|does|did)\s+(i|you|he|she|it|we|they)?\s*(can|could|will|would|should|must)\b", f, re.I))
                  and not re.search(r"\b(do|does|did)\b", x, re.I),
     "疑问句里 do/does/did 与情态动词不能叠用：Can you…，不说 Do you can…"),
    (lambda f, x: bool(re.search(r"\b(rain|snow)\b", f, re.I)) and bool(re.search(r"\b(rain|snow)ing\b", x, re.I)),
     "天气用现在进行时：It's raining / It's snowing"),
]

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

def canonical_why(fragment, fix, why):
    """FIX-R3-03：LLM 条目的中文理由模板化——命中已知模式用标准表述；
    原文含错误术语/空/过长 → 返回 ""（不如不说）。
    FIX-R5-02（v0.7.12，评审 P2-5）：理由必须是中文——纯英文（"help me alone sounds incomplete"）
    或中文夹整句英文（≥4 个英文词）一律丢弃。"""
    f, x = str(fragment or ""), str(fix or "")
    for pred, text in _CANON:
        try:
            if pred(f, x):
                return text
        except Exception:
            pass
    w = (why or "").strip()
    if not w or _BAD_TERM.search(w) or len(w) > 40:
        return ""
    if not _CJK_RE.search(w):
        return ""
    if len(re.findall(r"[A-Za-z]{2,}", w)) > 3:
        return ""
    # FIX-R7-04（v0.7.14）：why 里的英文词只允许两种 —— ① 功能词白名单；② 能在 fragment/fix 里找到的引用词。
    # 其它（解释性英文、残词 "this con"）→ 整条 why 丢弃（上层置 verified=false，不如不说）。
    _FUNC_WORDS = {"to", "in", "on", "at", "of", "for", "with", "by", "from", "as", "and", "or", "but",
                   "is", "are", "was", "were", "be", "been", "am", "do", "does", "did", "have", "has",
                   "had", "not", "no", "it", "its", "he", "she", "they", "we", "you", "i", "a", "an",
                   "the", "this", "that", "these", "those", "than", "so", "if", "when", "while"}
    _src = (f + " " + x).lower()
    for _tok in re.findall(r"[A-Za-z]{2,}", w):
        if _tok.lower() in _FUNC_WORDS or _tok.lower() in _src:
            continue
        return ""
    # FIX-R6-02（v0.7.13）：反向净化——fix 与 why 自相矛盾时改模板/丢弃
    # （fix 含 -ing 形式却说不定式「更自然」→ 用动名词模板；fix 是过去式却说不定式/原形 → 丢弃）
    if re.search(r"\b\w+ing\b", x) and re.search(r"不定式|动词原形|原形", w):
        return "介词后接动名词，用 -ing 形式"
    if re.search(r"\b\w+(?:ed|gone|been|seen|done|taken|eaten)\b", x) and re.search(r"原形|不定式|现在时", w):
        return ""
    return w

def synthesize_detail_from_better(text, better, max_issues=2, max_changed=4):
    """FIX-R3-01：把整句 better 拆成逐条 {fragment, fix, why}；拆不动返回 []。
    仅接受『等长替换块』（go→goes / is→are），避免把大改写硬塞成片段。"""
    a = re.findall(r"\S+", text or "")
    b = re.findall(r"\S+", better or "")
    if not a or not b or a == b:
        return []
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    out, changed = [], 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag != "replace" or (i2 - i1) != (j2 - j1):
            return []                      # 有增删/不等长 → 拆不动
        changed += (i2 - i1)
        frag, fix = " ".join(a[i1:i2]), " ".join(b[j1:j2])
        if frag and fix and frag.lower() != fix.lower():
            out.append({"fragment": frag, "fix": fix, "why": ""})
    if not out or changed > max_changed or len(out) > max_issues:
        return []
    return out

def build_template_tips(chat, limit=2):
    """FIX-R3-02：复盘建议的确定性模板兜底——只用会话里真实出现过的事实，不产生空话。"""
    tips = []
    for f in (chat.get("fixes") or [])[:limit]:
        if not isinstance(f, dict):
            continue
        b, a = str(f.get("before") or "").strip(), str(f.get("after") or "").strip()
        if b and a and b.lower() != a.lower():
            tips.append(f"「{b}」→「{a}」")
    if not tips:
        words = [str(w).strip() for w in (chat.get("newWords") or []) if str(w).strip()][:2]
        try:
            turns = int(chat.get("turns") or 0)
        except Exception:
            turns = 0
        if words and turns >= 2:
            tips.append("本次新词：" + "、".join(f"「{w}」" for w in words) + "，下次对话试着用出来")
    return tips[:limit]

def merge_grammar(rule_detail, llm_detail, text=""):
    """评审BUG-03（P0-3）：规则命中即保守——规则有命中时只返回规则结果，
    LLM 不参与本句的 issues/corrected（避免 3B 在规则命中后乱改其他片段）。
    无规则命中时，LLM 结果逐条过护栏：fragment 必须在原句、替换后固定搭配不丢失、
    忽略单字符零碎改写、去重；最多 4 条，防刷屏。"""
    merged = [d for d in (rule_detail or []) if d.get("fragment")][:4]
    if merged:
        return merged
    low_text = (text or "").lower()
    seen = set()
    out = []
    for d in llm_detail or []:
        frag = (d.get("fragment") or "").strip()
        fix = (d.get("fix") or "").strip()
        if not frag or frag.lower() not in low_text:
            continue  # fragment 不在原句 → LLM 乱改，丢弃
        if fix and frag.lower() == fix.lower():
            continue  # 「修正」与原文相同 → 3B 无效改写，丢弃（评审BUG-03）
        if fix and fix_is_noop_copy(text, frag, fix):
            continue  # FIX-R4-01：「把后文再抄一遍」式假修正（order a→order a flat white）→ 丢弃
        if fix and not _protect_ok(text, text.replace(frag, fix, 1)):
            continue  # 替换会吞掉固定搭配 → 丢弃
        if len(frag) == 1 and frag.isalpha():
            continue  # 单字符零碎改写（大小写由 normalize_sentence 处理）
        k = (frag.lower(), fix.lower())
        if k in seen:
            continue
        seen.add(k)
        out.append({"fragment": frag, "fix": fix,
                    "why": canonical_why(frag, fix, str(d.get("why") or "").strip())})
    return out[:4]

def build_issue_lines(detail, extra=None):
    """把结构化 issues 拼成前端旧解析用的字符串行（原 do_POST 内联逻辑抽出）。"""
    strs = []
    for d in detail or []:
        line = "；".join(x for x in [
            (f'问题片段 "{d["fragment"]}"' if d.get("fragment") else ""),
            (f"改为 {d['fix']}" if d.get("fix") else ""),
            d.get("why") or ""] if x)
        if line:
            strs.append(line)
    if extra:
        strs.extend(extra)
    return strs

# MU-2（2026-12-29 多用户隔离）：原来的「PROGRESS_FILE 不存在则写空骨架」已移除——
# 私有数据按用户存 data/users/<uid>/，骨架由 users.ensure_skeleton() 在建用户/迁移时写入。

# ------------------------------------------------------------------
# 模型库（内置清单；下载链接均为官方直链）
# ------------------------------------------------------------------
