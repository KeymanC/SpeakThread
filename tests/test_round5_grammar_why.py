# -*- coding: utf-8 -*-
"""FIX-R3-03：LLM 纠错 why 模板化（canonical_why）——宁可不说，也不说错术语。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from lingo import canonical_why, sanitize_why, merge_grammar  # noqa: E402


class CanonicalWhyTest(unittest.TestCase):
    def test_third_person(self):
        self.assertEqual(canonical_why("he like", "he likes", ""),
                         "主语是第三人称单数，动词加 -s")
        # 原 why 再离谱也覆盖成模板
        self.assertEqual(canonical_why("he like", "he likes", "助动词过去式用错"),
                         "主语是第三人称单数，动词加 -s")

    def test_have_gone(self):
        self.assertEqual(canonical_why("I have went", "I have gone", "x"),
                         "have/has 后接过去分词")

    def test_auxiliary_base_form(self):
        w = canonical_why("didn't went", "didn't go", "误用过去式")
        self.assertEqual(w, "助动词 did/does/do 后动词用原形")

    def test_look_forward_to(self):
        w = canonical_why("look forward to meet you", "look forward to meeting you", "")
        self.assertIn("look forward to", w)

    def test_there_is_are(self):
        w = canonical_why("there is many people", "there are many people", "")
        self.assertIn("there are", w)

    def test_bad_terms_dropped(self):
        for why in ("hear 是感官动词，后接动词原形", "助动词过去式不一致",
                    "be动词单数第三人称形式不一致", "have gone表示已经完成",
                    "不需要在主语前加 s", "这是一个非常非常长的理由" * 4):
            self.assertEqual(canonical_why("abc", "abd", why), "", why)

    def test_good_plain_kept(self):
        self.assertEqual(canonical_why("a lot of books", "many books", "口语里 many 更简洁"), "口语里 many 更简洁")

    def test_merge_grammar_uses_canonical(self):
        out = merge_grammar([], [{"fragment": "he like", "fix": "he likes",
                                  "why": "助动词过去式用错"}], "he like apples.")
        self.assertTrue(out)
        self.assertEqual(out[0]["why"], "主语是第三人称单数，动词加 -s")

    def test_sanitize_why_kept_for_rules(self):
        self.assertIn("建议改为", sanitize_why("doesn't", "不需要在主语前加 s"))


if __name__ == "__main__":
    unittest.main()
