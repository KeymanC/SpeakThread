# -*- coding: utf-8 -*-
"""dict_store.py — FIX-R9-WP4（v0.7.16，评审 R9-P1-2）：内置离线词典存储层。

数据：data/dict/en_zh.mini.json.gz（ECDICT 裁剪版，MIT License © skywind3000，
由 tools/build_offline_dict.py 构建；来源与许可见 data/dict/README.md 与
THIRD_PARTY_NOTICES.md）。

查词链路（routes_post._post_llm_define）：
  ① vocab.json（人工审校）→ ② glossary（场景短语）→ ③【本模块】离线词典
  → ④ 3B LLM（仅③未收录时兜底，带词性护栏）。

设计约束：
  - 懒加载 + 线程安全 + 只读（load_dict 首次调用解析 gz，之后常驻内存；
    46k 条 JSON 约 1.2 MB gz / 解压后 <60 MB，实测常驻增量 <120 MB）；
  - DICT_STORE_ENABLED=False 时 routes_post 直接跳过本层（回滚开关，
    回到 v0.7.15 行为，见 docs §4.3）；
  - lookup 依次尝试：原词 → 词形还原候选（_lemma_candidates，自 routes_post
    挪来，两边共用）→ 短语动词还原（去 to / 三单变形还原 / -ing 还原）。

词形还原表 _LEMMA_IRREGULAR 与 _lemma_candidates 由本模块统一定义，
routes_post 从这里 import（tests/test_define_lemma_r7.py 经 routes_post
命名空间访问，保持兼容）。
"""
import gzip
import json
import re
import threading
from pathlib import Path

from common import ROOT

__all__ = ["DICT_STORE_ENABLED", "load_dict", "lookup", "dict_stats",
           "_LEMMA_IRREGULAR", "_lemma_candidates", "_PHRASE_PATCHES", "_morphology"]

# FIX-R9-WP4 回滚开关（docs §4.3）：False → routes_post 跳过离线词典层
DICT_STORE_ENABLED = True

DICT_PATH = ROOT / "data" / "dict" / "en_zh.mini.json.gz"
OVERRIDES_PATH = ROOT / "data" / "dict" / "overrides.json"   # R10-WP3 §4.4：人工审校覆盖（可选）

_dict = None            # word -> {"p","m","e"}
_overrides = None       # word -> {"p","m","e"}（overrides.json，懒加载）
_meta = None
_lock = threading.Lock()


def load_dict():
    """懒加载 + 线程安全：首次调用解析 gz + overrides.json → {"entries": {...}, "meta": {...}}；
    文件不存在/损坏 → 空词典（查词退回 LLM 兜底，不抛异常）。
    BUG 修复：① 损坏 gz 里的非 UTF-8 字节会抛 UnicodeDecodeError（ValueError 子类，
    旧 except 只收 JSONDecodeError/OSError/EOFError → 违反「不抛异常」契约，查词接口崩）；
    ② 发布顺序——旧版先赋 _dict 再装 _overrides，并发首查时快路径线程可能看到
    _dict 已就绪但 _overrides 还是 None（人工覆盖被静默丢掉）。现在 _dict 最后发布。"""
    global _dict, _meta, _overrides
    if _dict is not None:
        return _dict
    with _lock:
        if _dict is None:
            entries, meta = {}, {}
            try:
                with gzip.open(DICT_PATH, "rt", encoding="utf-8") as f:
                    payload = json.load(f)
                entries = payload.get("entries") or {}
                meta = payload.get("meta") or {}
            except (OSError, ValueError, EOFError) as e:   # ValueError 覆盖 JSONDecodeError/UnicodeDecodeError
                print(f"[dict_store] 离线词典加载失败（{e}）→ 查词退回 LLM 兜底")
            # 人工审校覆盖（R10-WP3 §4.4）：坏文件不阻断主词典
            try:
                if OVERRIDES_PATH.exists():
                    payload = json.loads(OVERRIDES_PATH.read_text(encoding="utf-8"))
                    _overrides = {str(k).lower().strip(): v
                                  for k, v in (payload.get("overrides") or {}).items()
                                  if isinstance(v, dict)}
                else:
                    _overrides = {}
            except (OSError, ValueError):
                _overrides = {}
            _meta = meta
            _dict = entries   # 最后发布：快路径看到 _dict 时 _overrides/_meta 必已就绪
        return _dict


def dict_stats():
    """(条数, meta)——供测试/后台页展示。"""
    d = load_dict()
    return len(d), (_meta or {})


# ------------------------------------------------------------------
# 词形还原（自 routes_post 挪来，FIX-R9-WP4；两边共用同一份）
# ------------------------------------------------------------------
# FIX-R7-06（v0.7.14）：不规则动词原形/过去式映射（查词词形还原用）
_LEMMA_IRREGULAR = {
    "was": "be", "were": "be", "been": "be", "am": "be", "is": "be", "are": "be",
    "went": "go", "gone": "go", "ate": "eat", "eaten": "eat", "saw": "see", "seen": "see",
    "bought": "buy", "caught": "catch", "taught": "teach", "thought": "think",
    "brought": "bring", "found": "find", "heard": "hear", "kept": "keep",
    "left": "leave", "felt": "feel", "met": "meet", "paid": "pay",
    "ran": "run", "sat": "sit", "stood": "stand", "understood": "understand",
    "got": "get", "gotten": "get", "drew": "draw", "wrote": "write",
    "spoke": "speak", "took": "take", "made": "make", "came": "come",
    "had": "have", "did": "do",
}


# 词干以嘶音结尾才剥 -es（goes→go / watches→watch / shoes→shoe / potatoes→potato）；
# makes→mak 是错剥（应只剥 -s 得 make）——旧版 _strip/_lemma_candidates 无条件去 -es。
_ES_SIBILANT = re.compile(r"(?:s|x|z|ch|sh|o)es$")


def _lemma_candidates(word):
    """FIX-R7-06：查词用词形还原候选列表（原词 + 规则变形 + 不规则表）。
    规则：去 -s/-es/-ed/-ing 后回原形候选；不规则表反向/正向都收。
    FIX-R9-WP4（v0.7.16）：改用有序 list——原词永远排第一（relieved 优先命中
    adj. 词条而非还原成 relieve 的动词义；旧版 set 遍历顺序不确定，结果抖动）。
    BUG 修复：-es 只在词干以嘶音结尾时剥离（goes→go / watches→watch）；
    旧版无条件去 -es 会产出 mak（makes）这类垃圾候选，可能误命中词条。"""
    w = (word or "").strip().lower()
    if not w:
        return []
    cands = [w]

    def add(c):
        if c and c not in cands:
            cands.append(c)

    if len(w) > 3:
        if w.endswith("ies"):
            add(w[:-3] + "y")
        if _ES_SIBILANT.search(w):
            add(w[:-2])
        if w.endswith("s"):
            add(w[:-1])
        if w.endswith("ed"):
            add(w[:-2]); add(w[:-1])
            if len(w) > 5 and w.endswith("ied"):
                add(w[:-3] + "y")
        if w.endswith("ing"):
            add(w[:-3]); add(w[:-4])
            stem = w[:-3]
            if len(stem) > 2 and stem[-1] == stem[-2]:
                add(stem[:-1])
    # 不规则：词本身在表里 → 用原形（ate→eat）；不反向展开（避免 be→am/is/are 全塞）
    if w in _LEMMA_IRREGULAR and _LEMMA_IRREGULAR.get(w):
        add(_LEMMA_IRREGULAR[w])
    return cands


# ------------------------------------------------------------------
# 查询
# ------------------------------------------------------------------
def _phrase_variants(word):
    """短语动词还原候选：原样 / 去 to / 各词去 -s/-es/-ed/-ing（goes off→go off、
    turning into→turn into、takes care of→take care of）。只处理 ≤4 词的短语。"""
    ws = word.split()
    if len(ws) < 2 or len(ws) > 4:
        return []
    out = []
    # 去 to（"to go off" → "go off"）
    if ws[0] == "to":
        out.append(" ".join(ws[1:]))
    # 逐词去变形（最多还原两处，避免组合爆炸）
    def _strip(w):
        if len(w) > 3:
            if w.endswith("ies"):
                return w[:-3] + "y"
            if _ES_SIBILANT.search(w):
                return w[:-2]
            if w.endswith("s"):
                return w[:-1]
            if w.endswith("ed"):
                return w[:-2]
            if w.endswith("ing"):
                return w[:-3]
        return w
    stripped = [_strip(w) for w in ws]
    if stripped != ws:
        out.append(" ".join(stripped))
    return out


def _morphology(word, matched):
    """R10-WP3 §4.3：命中词与查询词的形态关系标签（前端「原形：xxx」小字用）。
    精确命中/未还原 → ""（不展示）；不规则表还原 → past_tense/past_participle；
    规则变形还原 → inflected_form。"""
    if word == matched:
        return ""
    if word in ("went", "ate", "saw", "came", "took", "made", "got",
                "bought", "caught", "taught", "thought", "brought", "found",
                "heard", "kept", "left", "felt", "met", "paid", "ran", "sat",
                "stood", "understood", "drew", "wrote", "spoke", "had", "did",
                "was", "were", "been"):
        return "past_tense_or_participle"
    return "inflected_form"


# R10-WP3 §4.4：项目高频短语补丁（人工审校义项，可审计、随仓库发布）。
# 构建脚本 tools/build_offline_dict.py 合并顺序：
#   ECDICT 裁剪结果 → 本补丁 → 人工审校覆盖（overrides.json，可选）
# 运行时 dict_store 与构建脚本共用同一份数据，避免两个数据源长期重复。
# 注意：补丁只补「常用义项」，不改写 ECDICT 原有释义（build 脚本里覆盖文件优先）。
_PHRASE_PATCHES = {
    "go off":        "phr. （闹钟/警报）响起；（食物）变质；爆炸",
    "make up":       "phr. 编造；化妆；和好",
    "get over":      "phr. 从疾病/失恋中恢复；克服",
    "run out of":    "phr. 用完；耗尽",
    "come up with":  "phr. 提出（想法/方案）；赶上",
    "pull off":      "phr. 成功完成（难事）；成功脱下",
    "end up":        "phr. 最终处于/到达（某状态/地方）",
    "put off":       "phr. 推迟；延期",
    "break a leg":   "phr. 祝你好运（演出前的吉利话）",
    "hit the sack":  "phr. 去睡觉",
    "once in a blue moon": "phr. 千载难逢；极少发生",
    "raining cats and dogs": "phr. 下倾盆大雨",
    "jet lag":       "n. 时差（跨时区飞行后的生理节律紊乱）",
}


def _load_phrase_patch():
    """读人工审校覆盖（data/dict/overrides.json，R10-WP3 §4.4，可选）。
    坏文件/缺失 → {}（不报错）。与 load_dict 共用 _overrides 懒加载。"""
    load_dict()
    return _overrides or {}


def _patch_entry(v):
    """补丁值归一为 {"p","m","e"} 词条形状：_PHRASE_PATCHES 里是纯义项字符串
    （无音标/例句），overrides.json 里是完整词条 dict。非 dict/str → None。"""
    if isinstance(v, str):
        return {"p": "", "m": v, "e": ""}
    if isinstance(v, dict):
        return v
    return None


def lookup(word):
    """查离线词典。命中 → {"word","matchedWord","lemma","morphology","phonetic",
    "meaning","example","source":"offline_dict"}；未命中 → None。
    word 调用方已折叠（小写/去重音）；本函数再做防御性 strip。

    R10-WP3 §4.2 三阶段匹配（修复「relieved 先命中 relieve 的动词义」）：
      ① 原词精确命中（含项目短语补丁 data/dict/overrides.json）；
      ② 短语变体（goes off→go off、making up→make up）；
      ③ lemma/词形还原（went→go、relieved→relieve）——仅在①②无结果时使用。
    matchedWord 返回实际命中的词条词头；lemma/morphology 供前端展示「原形：xxx」。"""
    if not DICT_STORE_ENABLED:
        return None
    d = load_dict()
    if not d:
        return None
    w = (word or "").strip().lower()
    if not w:
        return None
    # ① 原词精确（gz 词典 + 短语补丁 + 人工覆盖，覆盖优先级最高）
    ov = _load_phrase_patch()
    hit = d.get(w) or _patch_entry(ov.get(w)) or _patch_entry(_PHRASE_PATCHES.get(w))
    if hit:
        return {"word": w, "matchedWord": w, "lemma": "", "morphology": "",
                "phonetic": hit.get("p", ""),
                "meaning": hit.get("m", ""),
                "example": hit.get("e", ""),
                "source": "offline_dict"}
    # ② 短语变体（去 to / 逐词去变形）
    for cand in _phrase_variants(w):
        hit = d.get(cand) or _patch_entry(ov.get(cand)) or _patch_entry(_PHRASE_PATCHES.get(cand))
        if hit:
            return {"word": w, "matchedWord": cand,
                    "lemma": cand, "morphology": _morphology(w, cand),
                    "phonetic": hit.get("p", ""),
                    "meaning": hit.get("m", ""),
                    "example": hit.get("e", ""),
                    "source": "offline_dict"}
    # ③ lemma 还原（原词优先排在候选里，_lemma_candidates 保证确定性）
    for cand in _lemma_candidates(w):
        hit = d.get(cand) or _patch_entry(ov.get(cand)) or _patch_entry(_PHRASE_PATCHES.get(cand))
        if hit:
            return {"word": w, "matchedWord": cand,
                    "lemma": cand if cand != w else "",
                    "morphology": _morphology(w, cand),
                    "phonetic": hit.get("p", ""),
                    "meaning": hit.get("m", ""),
                    "example": hit.get("e", ""),
                    "source": "offline_dict"}
    return None