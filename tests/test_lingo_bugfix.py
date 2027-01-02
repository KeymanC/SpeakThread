# -*- coding: utf-8 -*-
"""bug 修复轮回归：lingo.py 已确认 bug（快节奏审查轮）。

1) _expand_num_token 序数分支 KeyError 崩溃：11th–19th（_NUM_TENS[1] 不存在）、0th；
   触发条件：target/transcript 含 "13th" 等 → score_pronunciation 直接抛异常。
2) _score_expanded 转写侧丢弃可选 "and" 后 h_map 未同步裁剪 → extra 把
   被丢弃的 "and"/错位原词报成「多说词」（fifteen dollars [and] thirty cents）。
3) G1 三单规则错改宾格位 + 感官/使役语境：
   "I saw him leave yesterday." → "him left"（错改）；
   "We watched it fall yesterday." → 三单规则 "it falls"（错改）。
4) G9 的 [a-z]+ed 分支把 -ed 副词当分词：
   "She has indeed left yesterday." → fix "indeed" 删掉 has（错改）。

运行：runtime\\python\\python.exe -m pytest tests\\test_lingo_bugfix.py -q
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import lingo  # noqa: E402


class OrdinalNoCrashTest(unittest.TestCase):
    """11th–19th / 0th 序数展开不得崩溃；不规则形（twelfth）宁漏勿错。"""

    def test_ordinal_expand(self):
        self.assertEqual(lingo._expand_num_token("13th"), ["thirteenth"])
        self.assertEqual(lingo._expand_num_token("11th"), ["eleventh"])
        self.assertEqual(lingo._expand_num_token("21st"), ["twenty", "first"])
        self.assertEqual(lingo._expand_num_token("20th"), ["twenty"])
        self.assertIsNone(lingo._expand_num_token("12th"))   # twelfth 不规则 → 不展开
        self.assertIsNone(lingo._expand_num_token("0th"))    # 无真实读法

    def test_score_pronunciation_ordinal_no_crash(self):
        # 旧版此处 KeyError: 1 直接崩
        r = lingo.score_pronunciation("This is my 13th attempt.",
                                      "This is my 13th attempt.")
        self.assertTrue(r["exact"])
        self.assertEqual(r["score"], 100.0)
        r2 = lingo.score_pronunciation("This is my 13th attempt.",
                                       "This is my thirteenth attempt.")
        self.assertTrue(r2["exact"], "13th ≡ thirteenth 应满分")


class ExtraMappingTest(unittest.TestCase):
    """转写侧丢弃 and 后，extra 必须映回真实原词（不得报 and/错位词）。
    R11 WP1（§2.4.7）：默认引擎改为 units-v3——金额短语（fifteen dollars and
    thirty cents）整体合成 m:USD:15.30，对齐为 replace 而非 insert，extra 为空；
    旧「insert 区回映原词」语义保留在 _score_legacy（SPEAKTHREAD_SCORE_ENGINE=
    legacy 回退路径），两套引擎分别回归。不允许为旧断言改新实现。"""

    def test_extra_maps_back_to_original_words(self):
        # legacy（回退引擎）：h_map 同步裁剪，extra 映回真实原词
        r = lingo._score_legacy(
            "I have fifteen dollars",
            "I have fifteen dollars and thirty cents")
        self.assertEqual(r["extra"], ["thirty", "cents"])
        self.assertNotIn("and", r["extra"], "可选 and 被丢弃，不得报成多说词")
        self.assertTrue(r["numberNormalized"])
        self.assertFalse(r["exact"])

    def test_v3_absorbs_amount_unit(self):
        # v3（默认引擎）：金额整体合成，多说部分进 replace 区 → extra 为空，
        # 但读错金额必须扣分且不得 exact（不变量 I4）
        r = lingo.score_pronunciation(
            "I have fifteen dollars",
            "I have fifteen dollars and thirty cents")
        self.assertEqual(r["extra"], [])
        self.assertNotIn("and", r["extra"], "可选 and 被单元吸收，不得报成多说词")
        self.assertTrue(r["numberNormalized"])
        self.assertFalse(r["exact"])
        self.assertLess(r["score"], 90.0, "金额读错（15.00≠15.30）必须 <90")
        self.assertEqual(r.get("scoreEngine"), "units-v3")

    def test_no_number_sentence_untouched(self):
        r = lingo.score_pronunciation("I have a cat", "I have a cat")
        self.assertTrue(r["exact"])
        self.assertFalse(r["numberNormalized"])


class G1ObjectAndPerceptionGuardTest(unittest.TestCase):
    """G1/三单规则不得错改宾格位与感官/使役语境（宁漏勿错）。"""

    def test_object_pronoun_not_fixed(self):
        self.assertEqual(lingo.grammar_rules("I saw him leave yesterday."), [])
        self.assertEqual(lingo.grammar_rules("I heard them sing yesterday."), [])
        out = lingo.apply_grammar_fixes("I saw him leave yesterday.", [])
        self.assertEqual(out, "I saw him leave yesterday.")

    def test_perception_context_not_fixed(self):
        self.assertEqual(lingo.grammar_rules("We watched it fall yesterday."), [])
        self.assertEqual(lingo.grammar_rules("I saw it fall yesterday."), [])

    def test_positive_still_fires(self):
        rules = lingo.grammar_rules("I go to school yesterday.")
        self.assertIn("I went", [d["fix"] for d in rules], "G1 正常命中不得被护栏误伤")
        out = lingo.apply_grammar_fixes("It fall down sometimes.",
                                        lingo.grammar_rules("It fall down sometimes."))
        self.assertIn("It falls", out, "普通三单修正仍须生效")


class G9IndeedSkipTest(unittest.TestCase):
    """-ed 副词（indeed）不得被 G9 当分词处理而删掉 have/has。"""

    def test_indeed_skipped(self):
        self.assertEqual(lingo.grammar_rules("She has indeed left yesterday."), [])

    def test_positive_still_fires(self):
        rules = lingo.grammar_rules("She has left yesterday.")
        self.assertEqual([d["fix"] for d in rules], ["left"])


if __name__ == "__main__":
    unittest.main()
