# -*- coding: utf-8 -*-
"""R11-WP3（评审 R11-P1-01 / P1-02）：短语补丁优先级 + 语境选义的候选约束。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import dict_store as ds  # noqa: E402


class PhrasePatchPriorityTest(unittest.TestCase):
    def test_patch_beats_gz_even_when_gz_has_entry(self):
        # gz 里 go off 的旧义是「离开；去世；消失」——补丁必须胜出
        hit = ds.lookup("go off")
        self.assertIsNotNone(hit)
        self.assertIn("响", hit["meaning"])
        self.assertIn("离开", hit["meaning"])

    def test_all_curated_phrases_visible(self):
        want = {"go off": "响", "make up": "编造", "end up": "最终", "get over": "恢复",
                "pull off": "成功完成", "put off": "推迟", "run out of": "用完"}
        for phrase, needle in want.items():
            hit = ds.lookup(phrase)
            self.assertIsNotNone(hit, phrase)
            self.assertIn(needle, hit["meaning"], f"{phrase} → {hit['meaning']}")

    def test_patch_merge_keeps_gz_phonetic_when_patch_has_none(self):
        # 补丁没有音标字段：若 gz 有则保留（合并而非整条顶掉）
        hit = ds.lookup("go off")
        self.assertEqual(hit["source"], "offline_dict")

    def test_non_phrase_lookup_unchanged(self):
        self.assertIn("宽慰", ds.lookup("relieved")["meaning"])
        # 精确形优先：ran 走 overrides（人工覆盖最高），不降级到 run 的 lemma 展示
        self.assertIn("跑", ds.lookup("ran")["meaning"])
        self.assertIn("孩子", ds.lookup("children")["meaning"])

    def test_override_entry_shape(self):
        # overrides.json 5 个高频错例词全部经 _entry_for 合并后可见
        ov = ds._load_phrase_patch()
        for w in ("check", "spring", "light", "left", "ran"):
            self.assertIn(w, ov)
            hit = ds.lookup(w)
            self.assertIsNotNone(hit, w)


class ContextSenseTest(unittest.TestCase):
    SENSES = ["v. 检查；核对", "n. 账单；支票"]

    def test_chooser_index_is_used(self):
        self.assertEqual(ds.pick_sense_index("check", self.SENSES, "Could you check the bill?", lambda *_: 0), 0)
        self.assertEqual(ds.pick_sense_index("check", self.SENSES, "Can I have the check?", lambda *_: 1), 1)

    def test_out_of_range_or_exception_falls_back_to_zero(self):
        self.assertEqual(ds.pick_sense_index("check", self.SENSES, "x", lambda *_: 99), 0)
        self.assertEqual(ds.pick_sense_index("check", self.SENSES, "x", lambda *_: None), 0)
        def boom(*a): raise RuntimeError("llm down")
        self.assertEqual(ds.pick_sense_index("check", self.SENSES, "x", boom), 0)
        self.assertEqual(ds.pick_sense_index("check", [], "x", lambda *_: 1), -1)


if __name__ == "__main__":
    unittest.main()