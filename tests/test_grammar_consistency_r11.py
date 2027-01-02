# -*- coding: utf-8 -*-
"""R11-WP2（评审 R11-P0-02）：纠错响应一致性不变量。
1) 单字符 fragment 按词边界落地，不误伤 a.m. / apple；
2) from_better 合成出的明细能真正改到句子上（apply 失败 → 整句兜底）；
3) verdict=issue ⇒ corrected != 原文（守卫纯函数），否则降级 unverified。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import lingo  # noqa: E402

BUG_TEXT = "Please give me a advice."
BUG_BETTER = "Please give me some advice."


class SingleCharFragmentTest(unittest.TestCase):
    def test_article_fragment_is_applied(self):
        self.assertEqual(lingo.apply_grammar_fixes(BUG_TEXT, [{"fragment": "a", "fix": "some"}]),
                         "Please give me some advice.")

    def test_single_a_does_not_touch_am_pm_or_words(self):
        self.assertEqual(lingo.apply_grammar_fixes("It is at 11 a.m. today.", [{"fragment": "a", "fix": "some"}]),
                         "It is at 11 a.m. today.")
        self.assertEqual(lingo.apply_grammar_fixes("She has an apple.", [{"fragment": "a", "fix": "some"}]),
                         "She has an apple.")

    def test_multi_word_fragment_still_works(self):
        out = lingo.apply_grammar_fixes("He discussed about it.", [{"fragment": "discussed about", "fix": "discussed"}])
        self.assertEqual(out, "He discussed it.")


class FromBetterSynthesisTest(unittest.TestCase):
    def test_synth_detail_applies_to_text(self):
        synth = lingo.synthesize_detail_from_better(BUG_TEXT, BUG_BETTER)
        self.assertTrue(synth)
        out = lingo.apply_grammar_fixes(BUG_TEXT, synth)
        self.assertEqual(lingo.normalize_sentence(out).lower(), lingo.normalize_sentence(BUG_BETTER).lower())


class IssueInvariantTest(unittest.TestCase):
    def _call(self, text, verdict, corrected, better="", merged=None, whole=False):
        return lingo.enforce_issue_invariant(text, verdict, corrected, better, merged or [], whole)

    def test_unchanged_corrected_downgrades_to_unverified(self):
        v, c, m, w = self._call(BUG_TEXT, "issue", BUG_TEXT, better=BUG_TEXT)
        self.assertEqual((v, c, bool(m), w), ("unverified", "", False, False))

    def test_unchanged_corrected_falls_back_to_better(self):
        v, c, m, w = self._call(BUG_TEXT, "issue", BUG_TEXT, better=BUG_BETTER)
        self.assertEqual(v, "issue")
        self.assertEqual(c, BUG_BETTER)
        self.assertTrue(w)

    def test_valid_corrected_passes_through(self):
        v, c, m, w = self._call(BUG_TEXT, "issue", BUG_BETTER, better=BUG_BETTER,
                                merged=[{"fragment": "a", "fix": "some", "why": "元音音素前用 an"}])
        self.assertEqual((v, c), ("issue", BUG_BETTER))
        self.assertFalse(w)

    def test_clean_and_unverified_untouched(self):
        self.assertEqual(self._call("I am fine.", "clean", "")[0], "clean")
        self.assertEqual(self._call(BUG_TEXT, "unverified", "")[0], "unverified")

    def test_repro_payload_shape_is_impossible(self):
        """旧响应形态：verdict=issue + corrected==text + applied=true → 守卫之后不允许出现。"""
        v, c, m, w = self._call(BUG_TEXT, "issue", BUG_TEXT, better=BUG_TEXT,
                                merged=[{"fragment": "a", "fix": "some", "why": ""}], whole=False)
        self.assertFalse(v == "issue" and lingo.normalize_sentence(c) == lingo.normalize_sentence(BUG_TEXT))


if __name__ == "__main__":
    unittest.main()