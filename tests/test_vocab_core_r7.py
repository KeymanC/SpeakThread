# -*- coding: utf-8 -*-
r"""FEAT-R7-02（v0.7.14）契约测试：核心高频词库覆盖 + glossary 场景短语。

文档 §FEAT-R7-02 指定的 2 条用例：
  test_vocab_core_coverage —— 直接读 data/vocab.json：
    · CORE_R7 的 120 词 + 3 短语（figure out / on the house / go）全覆盖；
    · 无重复 w（大小写不敏感）；
    · 条数 ≥ 900（806 → 925+）；
    · cefr ∈ {A1,A2,B1,B2}、freq ∈ 1..5；
    · 新条目释义 m 以「词性. 」开头（正则见文件尾，r"^[a-z]{1,6}\.\s"）。
  test_glossary_r7_entries —— data/glossary.json 的 6 条场景短语
    （what would you like to drink / for here or to go / could i get the bill /
      keep the change / i'm just looking / how long is the wait）都在。

口径与 tools/validate_content.py::validate_vocab_core 同源（防两处漂移：
本测试直接断言数据，validate 断言门禁；两边清单一致）。
"""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 与 tools/validate_content.py 的 CORE_R7 完全一致（追加时两处同步改）
CORE_R7 = ["get", "give", "take", "read", "speak", "listen", "learn", "money", "house", "coffee",
           "table", "food", "friend", "school", "family", "happy", "change", "set", "hi", "hello",
           "please", "sorry", "fine", "help", "rest", "sleep", "wash", "buy", "pay", "love", "use",
           "find", "think", "know", "understand", "tell", "bring", "start", "finish", "ask", "answer",
           "walk", "run", "talk", "recommend", "go", "come", "make", "see", "look", "watch", "put",
           "show", "live", "sit", "stand", "keep", "meet", "call", "send", "want", "like", "play",
           "begin", "move", "home", "room", "door", "window", "chair", "tea", "milk", "bread", "rice",
           "meat", "fish", "fruit", "apple", "egg", "teacher", "student", "phone", "car", "bus",
           "train", "airport", "hotel", "restaurant", "cafe", "shop", "hospital", "doctor", "name",
           "age", "email", "problem", "question", "idea", "plan", "sad", "big", "small", "good",
           "bad", "new", "old", "hot", "cold", "easy", "hard", "fast", "slow", "really", "today",
           "tomorrow", "yesterday", "morning", "evening", "night"]
CORE_R7_PHRASES = ["figure out", "on the house", "go"]
MIN_VOCAB = 900

GLOSSARY_R7 = ["what would you like to drink", "for here or to go",
               "could i get the bill", "keep the change",
               "i'm just looking", "how long is the wait"]


class VocabCoreR7Test(unittest.TestCase):
    def setUp(self):
        self.words = json.loads((ROOT / "data" / "vocab.json").read_text(encoding="utf-8"))
        self.words = self.words["words"] if isinstance(self.words, dict) else self.words
        self.word_set = {str(w.get("w", "")).strip().lower(): w for w in self.words}

    def test_vocab_core_coverage(self):
        # 1) 核心词 + 短语全覆盖
        missing = [w for w in CORE_R7 + CORE_R7_PHRASES if w not in self.word_set]
        self.assertEqual(missing, [], f"核心高频词缺失：{missing[:20]}")
        # 2) 无重复 w（大小写不敏感）
        keys = [str(w.get("w", "")).strip().lower() for w in self.words if str(w.get("w", "")).strip()]
        dup = sorted({k for k in keys if keys.count(k) > 1})
        self.assertEqual(dup, [], f"重复词条：{dup}")
        # 3) 条数下限
        self.assertGreaterEqual(len(self.words), MIN_VOCAB)
        # 4) cefr / freq 值域
        bad_cefr = [(w.get("w"), w.get("cefr")) for w in self.words
                    if w.get("cefr") not in ("A1", "A2", "B1", "B2")]
        self.assertEqual(bad_cefr, [], f"cefr 越界：{bad_cefr[:10]}")
        bad_freq = [(w.get("w"), w.get("freq")) for w in self.words
                    if not (isinstance(w.get("freq"), int) and not isinstance(w.get("freq"), bool)
                            and 1 <= w.get("freq") <= 5)]
        self.assertEqual(bad_freq, [], f"freq 越界：{bad_freq[:10]}")
        # 5) 新条目释义格式（词性. 开头，允许 phr./int. 等 ≤6 字母缩写）
        bad_m = [(n, (self.word_set[n].get("m") or "")[:20]) for n in CORE_R7 + CORE_R7_PHRASES
                 if n in self.word_set and not re.match(r"^[a-z]{1,6}\.\s", self.word_set[n].get("m") or "")]
        self.assertEqual(bad_m, [], f"释义未以词性开头：{bad_m[:10]}")

    def test_glossary_r7_entries(self):
        data = json.loads((ROOT / "data" / "glossary.json").read_text(encoding="utf-8-sig"))
        en_zh = data.get("en_zh") if isinstance(data, dict) else None
        self.assertIsInstance(en_zh, dict)
        missing = [k for k in GLOSSARY_R7 if k not in en_zh]
        self.assertEqual(missing, [], f"glossary 缺场景短语：{missing}")
        # 中文值非空且含中文（与 validate_glossary 同口径）
        bad = [k for k in GLOSSARY_R7
               if not re.search(r"[\u4e00-\u9fff]", en_zh.get(k) or "")]
        self.assertEqual(bad, [], f"场景短语译文不含中文：{bad}")


if __name__ == "__main__":
    unittest.main()
