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
           '_post_check_v3', '_gerund', '_boundary_pattern', '_AMBIG_NOUN', '_filter_details',
           # FIX-R9-WP3（v0.7.16）：数字/金额/号码读法归一化（供单测）
           'normalize_spoken_numbers']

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


# ------------------------------------------------------------------
# FIX-R9-WP3（P1-1）：数字/金额/号码的读法归一化
# ------------------------------------------------------------------
# 背景：Whisper 会把口语数字规范化成阿拉伯数字/货币写法（seven thirty → 7 30、
# fifteen dollars and fifty cents → $15.50、逐位念的号码 → 138-0013-8000），
# 完美朗读因此被判成 82 / 29 / 27 分。修法：把「目标句」和「ASR 转写」两侧
# 的数字类 token 都展开成读法词序列，在对齐空间里比较；对外契约不变
# （words[].w 仍是原文词，score/exact/denom 口径不变），只新增 numberNormalized。
_NUM_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven",
             "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen",
             "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_NUM_TENS = {2: "twenty", 3: "thirty", 4: "forty", 5: "fifty",
             6: "sixty", 7: "seventy", 8: "eighty", 9: "ninety"}
_NUM_ORD = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth",
            6: "sixth", 7: "seventh", 8: "eighth", 9: "ninth"}
_NUM_SCALE = {100: "hundred", 1000: "thousand", 1000000: "million"}
_CUR_SYM = {"$": "dollar", "£": "pound", "€": "euro"}
# 「数字语境」词表：用于 and 的可选丢弃（fifteen dollars and fifty cents ≡ … fifty cents）
_NUM_WORDS = frozenset(_NUM_ONES) | frozenset(_NUM_TENS.values()) \
    | frozenset(_NUM_ORD.values()) | frozenset(_NUM_SCALE.values()) \
    | {"point", "percent", "dollar", "dollars", "cent", "cents",
       "pound", "pounds", "euro", "euros"}


def _cardinal_words(n):
    """0..999999 的基数词读法 → 词序列（100 → one hundred；1100 → one thousand one hundred）。"""
    if n < 20:
        return [_NUM_ONES[n]]
    if n < 100:
        t = _NUM_TENS[n // 10]
        r = n % 10
        return [t] + ([_NUM_ONES[r]] if r else [])
    for scale in (1000000, 1000, 100):
        if n >= scale:
            q, r = divmod(n, scale)
            head = _cardinal_words(q) + [_NUM_SCALE[scale]]
            return head + (_cardinal_words(r) if r else [])
    return _cardinal_words(n % 10)   # 不会到达；兜底


def _is_year_token(tok):
    """4 位年份形态（1100–2099）：口语读 twenty twenty，书面也可能 two thousand twenty。"""
    return bool(re.fullmatch(r"\d{4}", tok)) and 1100 <= int(tok) <= 2099


def _expand_num_token(tok):
    """单个数字类 token → 读法词序列；非数字类 → None（调用方回落 _norm_word）。
    支持：货币（$15.50/$15/$1/£3.20/€20）、百分号（50%）、小数（3.5）、
    序数（1st/2nd/3rd/21st）、4 位年份（2020）、连字符号码（138-0013-8000）、
    千分位（1,000,000）、纯整数（1–999999）。"""
    t = str(tok).strip().strip("'’")
    if re.match(r"^[\d$£€]", t):        # 句尾标点只在数字/货币开头时剥掉（"$15." → "$15"）
        t = t.rstrip(".!?")
    if not t:
        return None
    # 货币符号 + 金额
    m = re.fullmatch(r"([$£€])(\d{1,6}(?:[.,]\d{1,2})?)", t)
    if m:
        unit = _CUR_SYM[m.group(1)]
        num = m.group(2).replace(",", "")
        int_part, _, frac_part = num.partition(".")
        ip = int(int_part)
        if ip > 999999 or (frac_part and int(frac_part) > 99):
            return None
        words = _cardinal_words(ip) + [unit if ip == 1 else unit + "s"]
        if frac_part:
            cents = int(frac_part)
            words += _cardinal_words(cents) + ["cent" if cents == 1 else "cents"]
        return words
    # 百分号
    m = re.fullmatch(r"(\d{1,6})%", t)
    if m:
        n = int(m.group(1))
        return _cardinal_words(n) + ["percent"] if n <= 999999 else None
    # 序数后缀（1st/2nd/3rd/4th/21st…）
    m = re.fullmatch(r"(\d{1,2})(st|nd|rd|th)", t)
    if m:
        n = int(m.group(1))
        if n < 1:
            return None                    # 0th 无真实读法 → 宁漏勿错
        if n < 10:
            return [_NUM_ORD[n]]
        if n >= 20:                        # 20th/21st/99th：十位词 + 个位序数
            tens, unit = divmod(n, 10)
            return [_NUM_TENS[tens]] + ([_NUM_ORD[unit]] if unit else [])
        if n == 12:
            return None                    # twelfth 不规则（非 twelveth）→ 宁漏勿错
        return [_NUM_ONES[n] + "th"]       # eleventh / thirteenth … nineteenth
    # 千分位整数（1,000 / 1,000,000）
    m = re.fullmatch(r"\d{1,3}(?:,\d{3})+", t)
    if m:
        n = int(t.replace(",", ""))
        return _cardinal_words(n) if n <= 999999 else None
    # 连字符/点分组号码（≥7 位数字）：电话号码/编号逐位读；位数不足（如 3.5）落到下方分支
    m = re.fullmatch(r"\d+(?:[-\s.]\d+)+", t)
    if m:
        digits = re.sub(r"\D", "", t)
        if 7 <= len(digits) <= 15:
            return [_NUM_ONES[int(d)] for d in digits]
    # 4 位年份 → twenty twenty（附录 A：两种读法都接受——见 score_pronunciation 的双候选重试）
    if _is_year_token(t):
        return ["twenty", "twenty"]
    # 小数（3.5 → three point five；小数部分 1 位按基数读，多位逐位读）
    m = re.fullmatch(r"(\d{1,6})\.(\d+)", t)
    if m:
        ip = int(m.group(1))
        if ip > 999999:
            return None
        frac = m.group(2)
        if len(frac) == 1:
            return _cardinal_words(ip) + ["point", _NUM_ONES[int(frac)]]
        return _cardinal_words(ip) + ["point"] + [_NUM_ONES[int(d)] for d in frac]
    # 纯整数（前导零 → 逐位读）
    if re.fullmatch(r"\d+", t):
        if t.startswith("0") and len(t) > 1:
            return [_NUM_ONES[int(d)] for d in t]
        n = int(t)
        return _cardinal_words(n) if n <= 999999 else None
    return None


def _drop_optional_and(seq, idx_map=None):
    """and 左右均为数字语境词时丢弃（$15.50 ≡ fifteen dollars [and] fifty cents）。
    idx_map 给定时同步裁剪（保持展开 token ↔ 原词的映射）。"""
    out, m = list(seq), (list(idx_map) if idx_map else None)
    changed = True
    while changed:
        changed = False
        for k in range(1, len(out) - 1):
            if out[k] == "and" and out[k - 1] in _NUM_WORDS and out[k + 1] in _NUM_WORDS:
                del out[k]
                if m:
                    del m[k]
                changed = True
                break
    return (out, m) if m is not None else out


def _expand_seq(words):
    """原始词序列 → (展开 token 序列, 映射表)；map[k] = 第 k 个展开 token 来自原词的下标。"""
    exp, imap = [], []
    for i, w in enumerate(words):
        toks = _expand_num_token(w)
        if toks is None:
            exp.append(_norm_word(w)); imap.append(i)
        else:
            for t in toks:
                exp.append(t); imap.append(i)
    return exp, imap


def normalize_spoken_numbers(text):
    """公开工具（供单测/调试）：把句子里的数字类 token 展开成读法词序列。"""
    return _drop_optional_and(_expand_seq([w for w in str(text).split() if _norm_word(w)])[0])


def score_pronunciation(target, transcript):
    """逐词对齐打分 → {score, exact, words:[{w,status,heard?}], extra:[...], numberNormalized}。
    status: ok=读对 / wrong=读成别的词 / missing=漏读。extra=多说的词。
    R10 WP1（A1-1）：score 口径统一为 0–100、保留 1 位小数（旧 100*int 截断
    与文档「精确 0 分」冲突）；exact=True 时恒为 100.0。
    评审BUG-09：分母取两侧较大值——旧公式 (ok+wrong)/len(tw) 让「多说一整句」
    也能拿高分；现在 base=ok/max(|tw|,|hw|)，多词按比例扣 extra 分（封顶 50%）。
    FIX-01（Step A）：新增 basis/advisory/confidence——口径是「转写匹配」而非
    「发音评分」；ASR 误识（with oat→without、I'd→I）不得输出为确定性错误。
    FIX-R9-WP3（P1-1）：数字/金额/号码读法归一——两侧展开后在对齐空间比较，
    展开结果映回原目标词（words[].w 仍是原文词）；含数字的句子新增
    numberNormalized=true。不含数字的句子走原路径，零行为变化。"""
    raw_t = [w for w in target.split() if _norm_word(w)]
    raw_h = [w for w in transcript.split() if _norm_word(w)]
    if not raw_t:
        return {"score": 0.0, "exact": False, "target": target,
                "transcript": transcript.strip(), "words": [], "extra": [],
                "basis": "asr_transcript_alignment", "advisory": True,
                "confidence": _confidence(0, False), "numberNormalized": False}
    # 年份双候选（附录 A：2020 读 twenty twenty 或 two thousand twenty，命中任一即可）：
    # 转写侧含年份 token 时，两种展开都算一遍，取高分。
    h_years = [i for i, w in enumerate(raw_h) if _is_year_token(_norm_word(w))]
    best = None
    for variant in ([False] + ([True] if h_years else [])):
        r = _score_expanded(target, transcript, year_cardinal=variant)
        if best is None or r["score"] > best["score"]:
            best = r
    return best


def _score_expanded(target, transcript, year_cardinal=False):
    """在展开空间对齐打分；year_cardinal=True 时年份 token 按基数读法展开（双候选用）。"""
    raw_t = [w for w in target.split() if _norm_word(w)]
    raw_h = [w for w in transcript.split() if _norm_word(w)]
    def _expand_with_year(words):
        exp, imap = [], []
        for i, w in enumerate(words):
            toks = None
            w2 = _norm_word(w)
            if year_cardinal and _is_year_token(w2):
                toks = _cardinal_words(int(w2))
            else:
                toks = _expand_num_token(w)
            if toks is None:
                exp.append(_norm_word(w)); imap.append(i)
            else:
                for t in toks:
                    exp.append(t); imap.append(i)
        return exp, imap

    t_exp, t_map = _expand_with_year(raw_t)
    h_exp, h_map = _expand_with_year(raw_h)
    # and 可选丢弃（两侧都做；目标侧同步裁剪映射表）
    t_exp, t_map = _drop_optional_and(t_exp, t_map)
    # BUG 修复：转写侧丢弃 "and" 后映射表必须同步裁剪——旧版 h_map 不裁剪，
    # insert 区按旧下标回映原词，extra 会把被丢弃的 "and"/错位的词报成多说词。
    h_exp, h_map = _drop_optional_and(h_exp, h_map)
    base_t = [_norm_word(w) for w in raw_t]
    base_h = [_norm_word(w) for w in raw_h]
    number_normalized = (t_exp != base_t) or (h_exp != base_h)
    sm = difflib.SequenceMatcher(None, t_exp, h_exp, autojunk=False)
    # 展开 token 级匹配标记
    matched = [False] * len(t_exp)
    extra, statuses, ok = [], [], 0
    # 先按原词聚合：展开区间 → 原词下标
    word_spans = []          # [(原词下标, 起始, 结束)]
    for k, i in enumerate(t_map):
        if not word_spans or word_spans[-1][0] != i:
            word_spans.append([i, k, k + 1])
        else:
            word_spans[-1][2] = k + 1
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i1, i2):
                matched[k] = True
        elif tag == "insert":
            for j in range(j1, j2):
                extra.append(raw_h[h_map[j]])
    statuses = []
    heard_first = {}         # 原词下标 → replace 区对应的 ASR 原词（heard）
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "replace":
            # replace 区内：前 min(len) 个展开 token 配 heard
            for p in range(i1, i2):
                if (j1 + (p - i1)) < j2:
                    heard_first.setdefault(p, raw_h[h_map[j1 + (p - i1)]])
    for wi, (oword, a, b) in enumerate(word_spans):
        w = raw_t[oword]
        hits = sum(1 for k in range(a, b) if matched[k])
        if hits == b - a:
            statuses.append({"w": w, "status": "ok"}); ok += 1
        elif hits == 0:
            # 找该区间所在 opcode 定 wrong/missing
            st = "missing"
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag == "replace" and i1 <= a < i2:
                    st = "wrong"
                    break
                if tag == "delete" and i1 <= a < i2:
                    st = "missing"
                    break
            item = {"w": w, "status": st}
            if st == "wrong" and a in heard_first:
                item["heard"] = heard_first[a]
            statuses.append(item)
        else:
            # 部分匹配（多 token 展开只对上了一部分）：按文档口径——出现即 ok
            statuses.append({"w": w, "status": "ok"}); ok += 1
    # 分母口径：非数字句保持原口径（原词数）；数字归一化句按展开后的原词状态数
    # （$15.50 展开成 4 个词、"and" 可选丢弃不产生状态——用原词数会把分母撑大误扣分）
    if number_normalized:
        denom = max(len(statuses), len(raw_h), 1)
        exact = (ok == len(statuses) and not extra)
    else:
        denom = max(len(raw_t), len(raw_h), 1)       # 分母口径不变（原词数）
        exact = (ok == len(raw_t) and not extra)
    base = ok / denom
    extra_pen = min(0.5, len(extra) / max(len(raw_t), 1) * 0.5)
    score = round(100 * max(0.0, base - extra_pen), 1)   # R10 WP1（A1-1）：0–100、保留 1 位小数
    score = max(0.0, min(100.0, score))
    conf = _confidence(score, exact)
    return {"score": score, "exact": exact, "target": target,
            "transcript": transcript.strip(), "words": statuses, "extra": extra,
            "basis": "asr_transcript_alignment",
            "advisory": conf != "high", "confidence": conf,
            "numberNormalized": number_normalized}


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


# 感官/使役动词（后接宾语 + 动词原形为正确语法，三单/G1 规则均不得改）
_PERCEPTION_CAUSATIVE = {"see", "saw", "hear", "heard", "watch", "watched",
                         "make", "made", "let", "help", "helped"}


def _third_person_skip(m):
    if _TP_AUX_GUARD.search(m.string[:m.start()]):
        return True
    # 感官/使役动词 + 宾语 + 动词原形是正确语法（We watched it fall yesterday /
    # I saw him go）——三单规则不得加 -s，宁漏勿错
    pre = m.string[:m.start()].split()
    if pre and pre[-1].lower() in _PERCEPTION_CAUSATIVE:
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

# ------------------------------------------------------------------
# FIX-R9-WP5（v0.7.16，评审 R9-P1-4）：G 段——8 条高频确定性语法规则的辅助表。
# 每条上线前都在反例语料（grammar_clean / quality_probe_r7）上验证零命中；
# 「宁缺毋错」：G2 剔除 got/had（have got / have had 是正确英语）、
# G1 白名单剔除同形过去式动词（read/cut/put/set…）、G8 只处理 most（least easy 是合法比较）。
# ------------------------------------------------------------------
# G1：过去时间状语 + 一般现在时规则动词 → 过去式（显式全量映射，不做通用 -ed 算法，避免错改）
_G1_PAST = {
    "go": "went", "come": "came", "eat": "ate", "see": "saw", "buy": "bought",
    "get": "got", "take": "took", "have": "had", "watch": "watched", "play": "played",
    "work": "worked", "study": "studied", "visit": "visited", "call": "called",
    "meet": "met", "help": "helped", "order": "ordered", "want": "wanted",
    "like": "liked", "need": "needed", "live": "lived", "travel": "traveled",
    "book": "booked", "pay": "paid", "check": "checked", "wait": "waited",
    "talk": "talked", "speak": "spoke", "open": "opened", "bring": "brought",
    "learn": "learned", "start": "started", "stop": "stopped", "try": "tried",
    "use": "used", "cook": "cooked", "clean": "cleaned", "dance": "danced",
    "sit": "sat", "stand": "stood", "drink": "drank", "sing": "sang",
    "drive": "drove", "walk": "walked", "join": "joined", "finish": "finished",
    "practice": "practiced", "rest": "rested", "chat": "chatted", "keep": "kept",
    "borrow": "borrowed", "change": "changed", "move": "moved", "find": "found",
    "feel": "felt", "leave": "left", "tell": "told", "think": "thought",
    "fall": "fell", "hold": "held", "run": "ran", "swim": "swam", "begin": "began",
    "write": "wrote", "break": "broke", "choose": "chose", "send": "sent",
    "build": "built", "spend": "spent", "draw": "drew",
}
_G1_VERB_SET = frozenset(_G1_PAST)
# G1 前置护栏：助动词/情态/to/let/频度副词后的原形是正确的（Did you go… / I want to go… /
# I have already gone）——扩展自 _TP_AUX_GUARD，另加 already/just/never/ever/not 与 be 动词
_G1_AUX_GUARD = re.compile(
    r"(?:^|\s)(?:did|does|do|will|would|can|could|should|must|may|to|let|already|just|"
    r"never|ever|not|please|didn'?t|doesn'?t|don'?t|won'?t|can'?t|shouldn'?t|wouldn'?t|"
    r"haven'?t|hasn'?t|hadn'?t|am|is|are|was|were|been|being|let's)\s+$",
    re.IGNORECASE)
# G1 远护栏：同一个小句里前面任何位置出现助动词/情态/否定 → 动词原形是正确的
# （"Did you travel last week?" 主语在助动词和动词之间，近护栏够不着）
_G1_FAR_GUARD = re.compile(
    r"(?:^|\s)(?:did|does|do|will|would|can|could|should|must|may|to|let|please|"
    r"already|just|never|ever|not|no|have|has|had|am|is|are|was|were|be|been|"
    r"didn'?t|doesn'?t|don'?t|won'?t|can'?t|shouldn'?t|wouldn'?t|"
    r"haven'?t|hasn'?t|hadn'?t)\b[^.?!]*$", re.IGNORECASE)
# 过去时间状语（yesterday / last night… / N days ago / in 19xx|20xx）
_G1_PAST_TIME = re.compile(
    r"\b(?:yesterday|last\s+(?:night|week|month|year|morning|afternoon|"
    r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)|"
    r"(?:\d+|a\s+few|several|two|three)\s+\w+\s+ago|ago|"
    r"(?:in|from|during)\s+(?:19|20)\d{2})\b", re.IGNORECASE)

# G2：have/has + 错误过去式 → 过去分词（剔除 got/had：have got / have had 是正确英语）
_PP = {
    "went": "gone", "ate": "eaten", "saw": "seen", "came": "come",
    "bought": "bought", "took": "taken", "made": "made", "found": "found",
    "said": "said", "knew": "known", "thought": "thought", "told": "told",
    "left": "left", "felt": "felt", "met": "met", "wrote": "written",
    "drank": "drunk", "gave": "given", "ran": "run", "did": "done",
    "spoke": "spoken", "broke": "broken", "chose": "chosen", "drove": "driven",
    "wore": "worn", "began": "begun", "swam": "swum", "sang": "sung",
    "fell": "fallen",
}
# G2 护栏：have/has 前是 to/情态/否定词时不动（want to have… / will have…）
_G2_AUX_GUARD = re.compile(
    r"(?:^|\s)(?:to|will|would|can|could|should|must|may|not|never|let|"
    r"hadn'?t|hasn'?t|haven'?t|didn'?t|doesn'?t|don'?t)\s+$", re.IGNORECASE)
# G1「have 作助动词」判定词集：have 后接这些词（过去式/过去分词）时 have 是助动词，不改
_G1_AUX_USAGE = frozenset(_PP) | frozenset(_PP.values()) | frozenset(_G1_PAST.values())

# G3：since 接现在进行 → have been V-ing（含缩写变体 I'm / He's…；口语缩写不展开则规则形同虚设）
_G3_SUBJ_1ST = {"i'm": "I have been", "i am": "I have been",
                "you're": "you have been", "you are": "you have been",
                "we're": "we have been", "we are": "we have been",
                "they're": "they have been", "they are": "they have been"}

# G4：「人感到…」用 -ed 形容词（I'm interested in，不是 I'm interesting in）
_G4_ED = {"interesting": "interested", "exciting": "excited", "boring": "bored",
          "surprising": "surprised", "tiring": "tired", "confusing": "confused",
          "relaxing": "relaxed", "amazing": "amazed"}

# G6：suggest/advise/recommend 不接 sb to do → that + 主格 + 原形
_G6_NOM = {"me": "I", "him": "he", "her": "she", "us": "we", "them": "they", "you": "you"}

# G7：条件/时间从句用一般现在时表将来（If I am free…，不用 If I will be…）
_G7_BE = {"i": "am", "you": "are", "we": "are", "they": "are",
          "he": "is", "she": "is", "it": "is"}

# G8：most + 短 adj（原级/比较级/最高级）→ 只用最高级（most easiest → easiest；
#     most easy → easiest）。表内只收「加 -er/-est 的短形容词」——long adjectives
#     （most interesting / most expensive）是正确的，不得命中。
_G8_SUPER = {
    # 原级 → 最高级
    "easy": "easiest", "happy": "happiest", "big": "biggest", "nice": "nicest",
    "old": "oldest", "young": "youngest", "long": "longest", "hard": "hardest",
    "cheap": "cheapest", "warm": "warmest", "cold": "coldest", "tall": "tallest",
    "short": "shortest", "fast": "fastest", "slow": "slowest", "simple": "simplest",
    "clean": "cleanest", "bright": "brightest", "dark": "darkest", "deep": "deepest",
    "funny": "funniest", "dry": "driest", "wet": "wettest", "safe": "safest",
    "smart": "smartest", "good": "best", "bad": "worst", "far": "farthest",
    "late": "latest",
    # 比较级 → 最高级（与 _ER_ADJ 对齐）
    "better": "best", "worse": "worst", "easier": "easiest", "older": "oldest",
    "younger": "youngest", "bigger": "biggest", "smaller": "smallest",
    "faster": "fastest", "slower": "slowest", "cheaper": "cheapest",
    "higher": "highest", "lower": "lowest", "nicer": "nicest", "warmer": "warmest",
    "colder": "coldest", "taller": "tallest", "longer": "longest", "harder": "hardest",
    "stronger": "strongest", "louder": "loudest", "cleaner": "cleanest",
    "brighter": "brightest", "darker": "darkest", "deeper": "deepest",
    "nearer": "nearest", "simpler": "simplest", "larger": "largest",
    "happier": "happiest", "busier": "busiest", "prettier": "prettiest",
    "earlier": "earliest", "shorter": "shortest", "thicker": "thickest",
    "thinner": "thinnest", "wider": "widest", "safer": "safest", "smarter": "smartest",
    "farther": "farthest", "closer": "closest", "funnier": "funniest",
    "drier": "driest", "wetter": "wettest", "poorer": "poorest", "heavier": "heaviest",
    # 最高级原样（most + 最高级 → 只保留最高级）
    "easiest": "easiest", "happiest": "happiest", "biggest": "biggest",
    "nicest": "nicest", "oldest": "oldest", "youngest": "youngest",
    "longest": "longest", "hardest": "hardest", "cheapest": "cheapest",
    "warmest": "warmest", "coldest": "coldest", "tallest": "tallest",
    "shortest": "shortest", "fastest": "fastest", "slowest": "slowest",
    "simplest": "simplest", "cleanest": "cleanest", "brightest": "brightest",
    "darkest": "darkest", "deepest": "deepest", "funniest": "funniest",
    "driest": "driest", "wettest": "wettest", "safest": "safest",
    "smartest": "smartest", "best": "best", "worst": "worst",
    "farthest": "farthest", "latest": "latest", "highest": "highest",
    "lowest": "lowest", "strongest": "strongest", "loudest": "loudest",
    "nearest": "nearest", "largest": "largest", "busiest": "busiest",
    "prettiest": "prettiest", "richest": "richest", "poorest": "poorest",
    "heaviest": "heaviest", "thickest": "thickest", "thinnest": "thinnest",
    "widest": "widest",
}


def _g1_fix(m):
    """G1：过去时间状语 + 一般现在时 → 过去式。护栏：助动词/to 后不动（近/远两级）、
    动词链（need help / wanted go）不动、have 作助动词不动、句内无过去时间状语不动。"""
    pre = m.string[:m.start()]
    if _G1_AUX_GUARD.search(pre) or _G1_FAR_GUARD.search(pre):
        return None
    prev = m.group(1).lower()
    if prev in ("me", "him", "her", "us", "them"):
        return None   # 宾格代词（I saw him leave yesterday）——G1 假设主语位，宁漏勿错
    if prev in _G1_VERB_SET or prev in ("there", "please", "let", "very") \
            or prev in ("a", "an", "the", "my", "your", "his", "her", "its",
                        "our", "their", "this", "that", "these", "those"):
        return None   # 动词链/冠词/物主代词/非主语词（"a book" 的 a）→ 交给 LLM
    words = pre.split()
    if words:
        last = words[-1]
        if last.lower() in _PERCEPTION_CAUSATIVE:
            return None   # 感官/使役动词后原形正确（I saw it fall yesterday），宁漏勿错
        if last.endswith("n't") or last.endswith("n\u2019t") or "'" in last \
                or "\u2019" in last or last in ("t", "s", "m", "re", "ve", "ll"):
            return None   # 缩写残片（didn't 的 't）不是主语
        stem = re.sub(r"(?:ing|es|ed|s)$", "", last.lower())
        if stem in _G1_VERB_SET:
            return None   # 「needed help / wanted go」类动词链：宁缺毋错
    if m.group(2).lower() == "have":
        nxt = re.match(r"\s+([A-Za-z]+)", m.string[m.end():])
        if nxt and nxt.group(1).lower() in _G1_AUX_USAGE:
            return None   # have 作助动词（I have went / I have watched）→ 不是「有」
    if not _G1_PAST_TIME.search(m.string):
        return None
    return f"{m.group(1)} {_G1_PAST[m.group(2).lower()]}"


def _g2_fix(m):
    """G2：have/has + 错误过去式 → 过去分词（to/情态/否定后的 have 不动）。
    R10-WP2（评审 R10-P1-02）：句内有确定过去时间状语时让位给 G9——
    G2 只修分词（have went→have gone），「I have gone … last year」的
    时间冲突仍在，改由 G9 直接收敛到一般过去时。"""
    if _G2_AUX_GUARD.search(m.string[:m.start()]):
        return None
    if _PAST_STRICT_TIME.search(m.string):
        return None
    return f"{m.group(1)} {_PP[m.group(2).lower()]}"


# ------------------------------------------------------------------
# R10-WP2（v0.7.18，评审 R10-P1-02）：G9 现在完成时 + 确定过去时间 → 一般过去时
# 「I have gone to Beijing last year.」→「I went to Beijing last year.」
# 高精度时间标记：yesterday / last night|week|… / N minutes…ago / in 19xx|20xx / just now。
# this morning、this week 等仍可处于当前时间区间的表达一律不判（宁缺毋错）。
# ------------------------------------------------------------------
_PAST_STRICT_TIME = re.compile(
    r"\b(?:yesterday|last\s+(?:night|week|month|year|summer|winter|spring|"
    r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)|"
    r"(?:\d+|a\s+few|several|two|three|half\s+an?)\s+(?:minutes?|hours?|days?|"
    r"weeks?|months?|years?)\s+ago|just\s+now|(?:in|during|from)\s+(?:19|20)\d{2})\b",
    re.IGNORECASE)
# 过去分词 / 不规则过去式（双重错误 have went）→ 一般过去式；
# 规则动词的过去式与过去分词同形，在 _g9_fix 里单独处理（-ed 原样）。
_G9_PAST_FORM = {
    "gone": "went", "seen": "saw", "done": "did", "come": "came",
    "eaten": "ate", "taken": "took", "written": "wrote", "known": "knew",
    "given": "gave", "found": "found", "made": "made", "said": "said",
    "told": "told", "thought": "thought", "left": "left", "felt": "felt",
    "met": "met", "held": "held", "kept": "kept", "lost": "lost",
    "built": "built", "caught": "caught", "brought": "brought",
    "taught": "taught", "spent": "spent", "sent": "sent", "heard": "heard",
    "sold": "sold", "worn": "wore", "won": "won", "bought": "bought",
    # 不规则过去式本身（have went 类双重错误收敛到过去式）
    "went": "went", "ate": "ate", "saw": "saw", "came": "came", "got": "got",
    "took": "took", "had": "had", "did": "did", "ran": "ran", "drank": "drank",
    "sang": "sang", "swam": "swam", "began": "began", "drove": "drove",
    "broke": "broke", "chose": "chose", "spoke": "spoke", "fell": "fell",
    "flew": "flew", "lay": "lay", "rose": "rose",
}
# 无法可靠变位（been 要看主语、risen/flown… 语境复杂）→ 规则不修，交给 LLM/人工；
# indeed 是 -ed 结尾的副词而非分词（have indeed finished…），G9 的 [a-z]+ed 分支
# 若命中它会删掉 have/has（错改）→ 一并跳过。
_G9_SKIP = {"been", "risen", "flown", "driven", "ridden", "stolen", "thrown",
            "grown", "shaken", "woken", "frozen", "hidden", "sunken", "indeed"}
# 情态/to/否定后的「should have gone yesterday」是正确的（modal + 完成时）→ 不动
# （m.group(1) 就是 have/has，前缀以情态词结尾即可判定）
_G9_MODAL_GUARD = re.compile(
    r"(?:^|\s)(?:should|would|could|must|may|might|can|to|not|never|"
    r"hardly|barely|only)\s+$", re.IGNORECASE)


def _g9_fix(m):
    """G9：现在完成时 + 确定过去时间状语 → 一般过去式。护栏：情态/to/否定后不动、
    句内无确定过去时间不动、been 等无法可靠变位不动（宁缺毋错）。"""
    if _G9_MODAL_GUARD.search(m.string[:m.start()]):
        return None
    if not _PAST_STRICT_TIME.search(m.string):
        return None
    part = m.group(2).lower()
    if part in _G9_SKIP:
        return None
    if part.endswith("ed"):
        return part   # 规则动词：过去式 = 过去分词（have watched … yesterday → watched）
    return _G9_PAST_FORM.get(part)


def temporal_conflict(text):
    """R10-WP2：句子是否仍存在「现在完成时 + 确定过去时间」冲突（纯函数）。
    规则路径修正后的上下文校验用：仍有冲突 → 不得标 high 置信 / verified=true。"""
    t = text or ""
    return bool(PERFECT.search(t) and _PAST_STRICT_TIME.search(t))


def _g3_first_fix(m):
    """G3a：I'm/you're/we're/they're + V-ing … since → have been V-ing（含缩写）。"""
    return _G3_SUBJ_1ST[m.group(1).lower()] + " " + m.group(2)


def _g3_third_fix(m):
    """G3b：he's/she's/it's/he is… + V-ing … since → has been V-ing（保留大小写）。"""
    s = m.group(1)
    root = re.split(r"['\u2019\s]", s)[0]
    if s[:1].isupper():
        root = root[:1].upper() + root[1:]
    return f"{root} has been {m.group(2)}"


def _g4_fix(m):
    return f"{m.group(1)} {_G4_ED[m.group(2).lower()]} in"


def _g6_fix(m):
    return f"{m.group(1)} that {_G6_NOM[m.group(2)]} {m.group(3)}"


def _g7_fix(m):
    """G7：从句去 will；will be → am/is/are（随主语）；三单主语动词补 -s。"""
    conj, subj, v = m.group(1), m.group(2), m.group(3)
    if v.lower() == "be":
        return f"{conj} {subj} {_G7_BE[subj.lower()]}"
    if subj.lower() in ("he", "she", "it"):
        return f"{conj} {subj} {_TP_IRREGULAR.get(v.lower()) or v.lower() + 's'}"
    return f"{conj} {subj} {v.lower()}"


def _g8_fix(m):
    return _G8_SUPER[m.group(1).lower()]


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
    # FIX-R9-WP5（v0.7.16）：口语缩写 I'm/you're… 不展开则规则形同虚设（评审 R9-P1-4 附加发现）
    # → 模式直接收缩写变体，修正函数按缩写映射回完整形式
    (r"\b(I'?m|I am|you'?re|you are|we'?re|we are|they'?re|they are)\s+"
     r"(living|working|studying|staying)\b(?=.*\bsince\b)",
     _g3_first_fix,
     "since 接时间点要用现在完成（进行）时：I have been living here since 2010", "tense"),
    # ③' he/she/it is living … since → has been living（同样收 he's/she's/it's 缩写）
    (r"\b(he'?s|he is|she'?s|she is|it'?s|it is)\s+"
     r"(living|working|studying|staying)\b(?=.*\bsince\b)",
     _g3_third_fix,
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
    # ---- G. FIX-R9-WP5（v0.7.16，评审 R9-P1-4）：高频漏检补丁（G1–G8）----
    # 每条都在反例语料上零命中；G1 白名单只收「过去式与现在形不同」的动词（宁缺毋错）
    # G1 过去时间状语 + 一般现在时 → 过去式（"I go to school yesterday." 曾是零反馈漏检）
    (r"\b([A-Za-z]+)\s+(" + "|".join(_G1_PAST) + r")\b",
     _g1_fix,
     "yesterday/last… 是过去时间，动词用过去式：I went to school yesterday", "tense"),
    # G2 have/has + 错误过去式 → 过去分词（have gone，不是 have went；
    #    got/had 不入表——have got / have had 是正确英语）
    (r"\b(have|has)\s+(" + "|".join(_PP) + r")\b",
     _g2_fix,
     "have/has 后接过去分词：have gone，不是 have went", "tense"),
    # G4 「人感到…」用 -ed 形容词：I'm interested in，不是 I'm interesting in
    #    （主语限人称代词——「The film was boring in…」这类描述物/景的句子不命中，宁缺毋错）
    (r"\b(I'?m|I am|I was|you'?re|you are|you were|he'?s|he is|he was|she'?s|"
     r"she is|she was|we'?re|we are|we were|they'?re|they are|they were)\s+"
     r"(" + "|".join(_G4_ED) + r")\s+in\b",
     _g4_fix,
     "描述「人感到…」用 -ed：I'm interested in，不是 I'm interesting in", "word_choice"),
    # G5 「睡着了」是 fall asleep 的过去式 fell asleep，不是 felt asleep
    (r"\bfelt\s+asleep\b", "fell asleep",
     "「睡着了」是 fell asleep（fall asleep 的过去式），不是 felt asleep", "word_choice"),
    # G6 suggest/advise/recommend 不接 sb to do → that + 主格 + 原形
    (r"\b(suggest|suggests|suggested|advise|advises|advised|recommend|recommends|"
     r"recommended)\s+(me|him|her|us|them|you)\s+to\s+([a-z]+)\b",
     _g6_fix,
     "suggest 不接 sb to do：suggest that I take / suggest taking", "verb_pattern"),
    # G7 条件/时间状语从句用一般现在时表将来：If I am free…，不用 If I will be…
    (r"\b(if|when|until|before|unless|as soon as)\s+(I|you|we|they|he|she|it)\s+will\s+([a-z]+)\b",
     _g7_fix,
     "条件/时间状语从句用一般现在时表将来：If I am free…，不用 If I will be…", "tense"),
    # G8 最高级前不加 most：most easiest → easiest；most easy → easiest
    #    （least easy 是合法的「最不…」比较，不处理；long adjective 的 most 是正确的）
    (r"\bmost\s+(" + "|".join(_G8_SUPER) + r")\b",
     _g8_fix,
     "最高级直接用 -est/best/worst：easiest，不说 most easiest", "comparison"),
    # ---- R10-WP2（v0.7.18，评审 R10-P1-02）：现在完成时 + 确定过去时间 → 一般过去时 ----
    # 「I have gone to Beijing last year.」→「I went …」；双重错误 have went 也在此收敛
    # （G2 在句内有确定过去时间时让位）；been/复杂分词不硬改（宁缺毋错，交给 LLM）。
    # 反例语料零命中验证：I have been to Beijing before. / I have just finished my
    # homework. / I should have gone yesterday. / I have finished this morning.
    (r"\b(have|has)\s+(" + "|".join(sorted(_G9_PAST_FORM, key=len, reverse=True))
     + r"|[a-z]+ed)\b",
     _g9_fix,
     "确定过去时间（yesterday/last…/…ago）不能配现在完成时，改用一般过去时：I went to Beijing last year", "tense"),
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

# R10-WP2（评审 R10-P1-02）：时间事实保持——LLM 修正不得无理由替换/删除原句的时间引用
# （yesterday→today 是靠改事实来「改对」句子，语法纠错应改时态/介词/语序，不改事实）。
_TIME_MARKER_RE = re.compile(
    r"\b(?:yesterday|last\s+(?:night|week|month|year|summer|winter|spring|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"(?:\d+|a\s+few|several|two|three|half\s+an?)\s+(?:minutes?|hours?|days?|"
    r"weeks?|months?|years?)\s+ago|just\s+now|(?:in|during|from)\s+(?:19|20)\d{2})\b",
    re.IGNORECASE)


def _time_markers(t):
    """提取句中的确定时间引用（小写集合），供 post_check_correction 的事实保持检查。"""
    return {m.group(0).lower() for m in _TIME_MARKER_RE.finditer(t or "")}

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
    # ⑦ R10-WP2（评审 R10-P1-02）：时间事实保持——原句的确定时间引用（yesterday/last year/…ago）
    #    在修正句里完全消失 → 拒（time_reference_changed）。LLM 靠把 yesterday 改成
    #    today 来消除时态冲突是「改事实」，不是语法修正。
    om, cm = _time_markers(o), _time_markers(c)
    if om and not (om & cm):
        return False, "time_reference_changed"
    return True, ""


# FIX-R7-08（v0.7.14）：对话输出护栏 —— 3B 对话回复的确定性检查（评审 §1.6）。
# 返回 (kind, cleaned)：kind 为空表示通过；cleaned 为最终文本（too_long 时为截断后前 3 句）。
_CHAT_CJK = re.compile(r"[\u4e00-\u9fff]")
_CHAT_META_AI = re.compile(r"\bas an ai\b|\bai language model\b|\blanguage model\b|作为一个?\s*ai|人工智能助手", re.I)
_CHAT_META_TASK = re.compile(r"\b(python|javascript|java|sql|code|function|script|poem|essay|translate the following)\b", re.I)
_CHAT_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
# FIX-R7-08：护栏开关（回滚 = 改 False 即恢复透传，见文档 §FIX-R7-08 回滚）
_CHAT_GUARD_ON = True
# FIX-R9-WP7（v0.7.16，评审 R9-P2-2）：出戏内容（代码/打油诗/markdown）识别。
# 判据：代码围栏 / 代码特征（def f(、#include）/ markdown 标题行 / 「Here's a poem」类开场白；
# 配合下方「≥2 个换行且 ≥3 行」的多行判据一起用（单换行的正常长回复不误伤）。
_CHAT_OUT_OF_SCOPE = re.compile(
    r"```|def \w+\(|#include\b|^\s*#+\s|\bhere'?s a (poem|code|story)|\bpoem\b.{0,40}\n", re.I)
# FIX-R9-WP7：护栏计数（no_followup 只计数不替换；供质量探针/后台页归因）
_CHAT_GUARD_METRICS = {"out_of_scope": 0, "zh_prompt": 0, "no_followup": 0, "retry_ok": 0}


def guard_chat_reply(text, user_text=""):
    """对话回复护栏（纯函数）。

    kind: empty / non_english / meta_ai / out_of_scope / zh_prompt / too_long / ""(通过)。
    FIX-R9-WP7：
      · out_of_scope —— 代码块/打油诗/markdown 多行（≥2 换行且 ≥3 行）或代码特征串；
      · zh_prompt —— 用户写了中文但回复没有引导「try in English」（英文回复照常放行，
        只要求补一句英文引导，故替换文案以引导开头）；
      · no_followup —— 短回复非问句（≤8 词且无问号）：只计入 _CHAT_GUARD_METRICS，
        不替换文本（避免把正常的简短应答洗掉）。"""
    t = (text or "").strip()
    if not t:
        return ("empty", "")
    cjk = len(_CHAT_CJK.findall(t))
    latin = len(re.findall(r"[A-Za-z]", t))
    if cjk >= 6 and cjk >= latin:                       # 中文占优/成句 → 拒
        return ("non_english", "")
    if _CHAT_META_AI.search(t):
        return ("meta_ai", "")
    # FIX-R9-WP7 ①：出戏内容（代码/打油诗/markdown 标题）
    multiline = t.count("\n") >= 2 and len([ln for ln in t.split("\n") if ln.strip()]) >= 3
    if _CHAT_OUT_OF_SCOPE.search(t) or multiline:
        _CHAT_GUARD_METRICS["out_of_scope"] += 1
        return ("out_of_scope", "")
    sents = [s for s in _CHAT_SENT_SPLIT.split(t) if s.strip()]
    words = re.findall(r"[A-Za-z']+", t)
    if len(sents) > 4 or len(words) > 60:
        return ("too_long", " ".join(sents[:3])[:280])  # 按句子切，不截半词
    # FIX-R9-WP7 ②：用户写了中文，回复却没引导用英文（仅对用户含 CJK 时生效）
    if user_text and _CHAT_CJK.search(user_text) and "english" not in t.lower():
        _CHAT_GUARD_METRICS["zh_prompt"] += 1
        return ("zh_prompt", "")
    # FIX-R9-WP7 ③：非问句短回复（≤8 词、无问号）→ 只计数，供 prompt 迭代评估
    if len(words) <= 8 and "?" not in t:
        _CHAT_GUARD_METRICS["no_followup"] += 1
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
