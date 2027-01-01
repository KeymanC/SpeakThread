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
           "_LEMMA_IRREGULAR", "_lemma_candidates"]

# FIX-R9-WP4 回滚开关（docs §4.3）：False → routes_post 跳过离线词典层
DICT_STORE_ENABLED = True

DICT_PATH = ROOT / "data" / "dict" / "en_zh.mini.json.gz"

_dict = None            # word -> {"p","m","e"}
_meta = None
_lock = threading.Lock()


def load_dict():
    """懒加载 + 线程安全：首次调用解析 gz → {"entries": {...}, "meta": {...}}；
    文件不存在/损坏 → 空词典（查词退回 LLM 兜底，不抛异常）。"""
    global _dict, _meta
    if _dict is not None:
        return _dict
    with _lock:
        if _dict is None:
            try:
                with gzip.open(DICT_PATH, "rt", encoding="utf-8") as f:
                    payload = json.load(f)
                _dict = payload.get("entries") or {}
                _meta = payload.get("meta") or {}
            except (OSError, json.JSONDecodeError, EOFError) as e:
                print(f"[dict_store] 离线词典加载失败（{e}）→ 查词退回 LLM 兜底")
                _dict = {}
                _meta = {}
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


def _lemma_candidates(word):
    """FIX-R7-06：查词用词形还原候选列表（原词 + 规则变形 + 不规则表）。
    规则：去 -s/-es/-ed/-ing 后回原形候选；不规则表反向/正向都收。
    FIX-R9-WP4（v0.7.16）：改用有序 list——原词永远排第一（relieved 优先命中
    adj. 词条而非还原成 relieve 的动词义；旧版 set 遍历顺序不确定，结果抖动）。"""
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
        if w.endswith("es"):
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
            if w.endswith("es"):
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


def lookup(word):
    """查离线词典。命中 → {"word","phonetic","meaning","example","source":"offline_dict"}；
    未命中 → None。word 调用方已折叠（小写/去重音）；本函数再做防御性 strip。"""
    if not DICT_STORE_ENABLED:
        return None
    d = load_dict()
    if not d:
        return None
    w = (word or "").strip().lower()
    if not w:
        return None
    candidates = _lemma_candidates(w) + _phrase_variants(w)
    for cand in candidates:
        hit = d.get(cand)
        if hit:
            return {"word": cand,
                    "phonetic": hit.get("p", ""),
                    "meaning": hit.get("m", ""),
                    "example": hit.get("e", ""),
                    "source": "offline_dict"}
    return None