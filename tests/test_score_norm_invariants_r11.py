# -*- coding: utf-8 -*-
"""R11-WP1（评审 R11-P0-01）：跟读评分数值归一化不变量。
覆盖：附录 B 的 20 组「读对」必须满分；exact⇒100；读错必须扣分；words 完整（and 不丢）；非数字零回归。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from lingo import score_pronunciation, build_units  # noqa: E402

# 20 组「读得完全正确」——全部必须 score == 100.0 且 exact == True
GOLDEN_OK = [
    ("My phone number is 138-0013-8000.",
     "My phone number is one three eight zero zero one three eight zero zero zero."),
    ("It costs $15.50.", "It costs fifteen dollars and fifty cents."),
    ("Our standup is at 9:30.", "Our standup is at nine thirty."),
    ("Our standup is at 9:30.", "Our standup is at 9.30."),
    ("The meeting is at 7:30.", "The meeting is at seven thirty."),
    ("Be at the lobby by 8:30.", "Be at the lobby by 8.30."),
    ("Check-out is at 11 a.m.", "Check-out is at eleven a m."),
    ("I'm here for a 5-day business trip.", "I'm here for a five day business trip."),
    ("Are liquids limited to 100 ml?", "Are liquids limited to one hundred milliliters?"),
    ("This is 12 Maple Street, apartment 4B.", "This is twelve Maple Street, apartment four b."),
    ("I'm calling 911 to report a fire.", "I'm calling nine one one to report a fire."),
    ("Just to confirm, the total is 420?", "Just to confirm, the total is four hundred and twenty?"),
    ("Is the gym open 24 hours?", "Is the gym open twenty four hours?"),
    ("Could you take me to 52 Oxford Street?", "Could you take me to fifty two Oxford Street?"),
    ("I'd like to withdraw 500 dollars.", "I'd like to withdraw five hundred dollars."),
    ("The result was a 20% efficiency boost.", "The result was a twenty percent efficiency boost."),
    ("It costs fifteen dollars and fifty cents.", "It costs fifteen dollars and fifty cents."),
    ("It costs one hundred and twenty dollars.", "It costs one hundred and twenty dollars."),
    ("He ran two hundred and twenty meters.", "He ran two hundred and twenty meters."),
    ("I was born in two thousand and one.", "I was born in two thousand and one."),
]

# 读错——必须 < 90 且 exact == False
GOLDEN_WRONG = [
    ("Our standup is at 9:30.", "Our standup is at nine forty."),
    ("It costs fifteen dollars and fifty cents.", "It costs fifty dollars and fifteen cents."),
    ("Is the gym open 24 hours?", "Is the gym open twenty five hours."),
]


class GoldenReadingTest(unittest.TestCase):
    def test_all_correct_readings_get_full_marks(self):
        for target, heard in GOLDEN_OK:
            r = score_pronunciation(target, heard)
            self.assertEqual(r["score"], 100.0, f"{target!r} ← {heard!r} → {r['score']}")
            self.assertTrue(r["exact"], f"{target!r} ← {heard!r} 未 exact")
            self.assertEqual([w for w in r["words"] if w["status"] != "ok"], [], target)
            self.assertEqual(r["extra"], [], target)

    def test_exact_implies_hundred(self):
        for target, heard in GOLDEN_OK + GOLDEN_WRONG + [
            ("It costs $15.50.", "It costs fifteen dollars and fifty cents please."),
            ("Hello there.", "Hello there."), ("Hello there.", "Hello"),
        ]:
            r = score_pronunciation(target, heard)
            if r["exact"]:
                self.assertEqual(r["score"], 100.0, f"exact=true 却 {r['score']}：{target!r} ← {heard!r}")

    def test_words_cover_every_target_word_in_order(self):
        for target, heard in GOLDEN_OK:
            r = score_pronunciation(target, heard)
            raw = target.split()
            self.assertEqual([w["w"] for w in r["words"]], raw, target)   # I5：and 等一个不少

    def test_and_is_kept_as_ok_word(self):
        r = score_pronunciation("It costs fifteen dollars and fifty cents.",
                                "It costs fifteen dollars and fifty cents.")
        self.assertIn({"w": "and", "status": "ok"}, r["words"])


class WrongReadingTest(unittest.TestCase):
    def test_wrong_numbers_lose_points(self):
        for target, heard in GOLDEN_WRONG:
            r = score_pronunciation(target, heard)
            self.assertLess(r["score"], 90.0, f"{target!r} ← {heard!r} → {r['score']}")
            self.assertFalse(r["exact"], f"{target!r} ← {heard!r} 不应 exact")

    def test_extra_words_are_penalized(self):
        r = score_pronunciation("It costs $15.50.", "It costs fifteen dollars and fifty cents please.")
        self.assertFalse(r["exact"])
        self.assertLess(r["score"], 100.0)
        self.assertIn("please", r["extra"])


class NoRegressionOnPlainTextTest(unittest.TestCase):
    def test_plain_sentences_unchanged(self):
        self.assertEqual(score_pronunciation("Hello there.", "Hello there.")["score"], 100.0)
        r = score_pronunciation("I like green tea.", "I like tea.")
        self.assertLess(r["score"], 100.0)
        self.assertFalse(r["exact"])

    def test_non_numeric_words_have_word_keys_only(self):
        units = build_units("I like green tea.", side="target")
        self.assertEqual(len(units), 4)
        self.assertTrue(all(k.startswith("w:") for u in units for k in u.keys))


class KnownUnsupportedTest(unittest.TestCase):
    """已知不支持（本版范围外，防止后来人误当 bug 修）："""
    @unittest.expectedFailure
    def test_half_past_not_supported(self):
        self.assertEqual(score_pronunciation("The class is at 9:30.", "The class is at half past nine.")["score"], 100.0)

    @unittest.expectedFailure
    def test_quarter_to_not_supported(self):
        self.assertEqual(score_pronunciation("The class is at 9:45.", "The class is at a quarter to ten.")["score"], 100.0)


if __name__ == "__main__":
    unittest.main()
