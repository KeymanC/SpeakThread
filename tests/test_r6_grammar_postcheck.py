# -*- coding: utf-8 -*-
"""FIX-R6-02（v0.7.13）确定性后校验测试：post_check_correction 5 类规则正反用例
+ canonical_why 反向净化。纯函数、离线可跑（unittest，≥12 条）。

5 类拒绝原因：empty_or_unchanged / pronoun_changed / perfect_with_past_time /
still_hits_rule / fragment_not_in_origin / too_long_change（宁缺毋错）。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from lingo import post_check_correction, canonical_why, PRONOUN_GROUP  # noqa: E402


class TestPostCheckReject(unittest.TestCase):
    def test_unchanged_rejected(self):
        ok, reason = post_check_correction("I like apple.", "I like apple.")
        self.assertFalse(ok)
        self.assertEqual(reason, "empty_or_unchanged")

    def test_empty_correction_rejected(self):
        ok, reason = post_check_correction("I like apple.", "")
        self.assertFalse(ok)
        self.assertEqual(reason, "empty_or_unchanged")

    def test_pronoun_flip_rejected(self):
        """文档 r6-09：He suggested me to… → He suggested that he… 换了人称组 → 拒。"""
        ok, reason = post_check_correction(
            "He suggested me to take a rest.", "He suggested that he take a rest.")
        self.assertFalse(ok)
        self.assertEqual(reason, "pronoun_changed")

    def test_pronoun_kept_passes(self):
        """人称组不变（me→me 的宾格修正）不该被 ① 误伤。"""
        ok, reason = post_check_correction(
            "She explained me the plan.", "She explained to me the plan.")
        self.assertTrue(ok, reason)

    def test_pronoun_group_table(self):
        """I/me/my 同组（1s），he/him 同组（3m）——翻转检测的基础。"""
        self.assertEqual(PRONOUN_GROUP["i"], PRONOUN_GROUP["me"])
        self.assertNotEqual(PRONOUN_GROUP["he"], PRONOUN_GROUP["i"])
        self.assertEqual(PRONOUN_GROUP["him"], PRONOUN_GROUP["he"])

    def test_perfect_with_past_time_rejected(self):
        """文档 r6-13：原文带过去时间点、改句换成完成时——自相矛盾 → 拒。
        （回归护栏：旧实现要求「原文无过去时间点」才拒，本例永远不触发。）"""
        ok, reason = post_check_correction(
            "I went to Beijing a week ago.", "I have gone to Beijing a week ago.")
        self.assertFalse(ok)
        self.assertEqual(reason, "perfect_with_past_time")

    def test_perfect_without_past_time_passes(self):
        """完成时 + 无过去时间点（before/already）是合法改法 → 过。"""
        ok, reason = post_check_correction(
            "I have went to Beijing before.", "I have gone to Beijing before.")
        self.assertTrue(ok, reason)

    def test_irregular_participle_perfect_rejected(self):
        """r6-13 真机：have bought（不规则分词，不以任何规则后缀结尾）+ 过去时间点 → 拒。
        （回归护栏：旧 PERFECT 正则只认 ed/en 等后缀，bought 漏检 → 坏改法放行。）"""
        ok, reason = post_check_correction(
            "I have bought a new phone last week.", "I have bought a new phone a week ago.")
        self.assertFalse(ok)
        self.assertEqual(reason, "perfect_with_past_time")
        # 副词插档仍识别：have just gone
        from lingo import PERFECT
        self.assertTrue(PERFECT.search("I have just gone home"))
        # 不误判：have to call（have to 是「必须」不是完成时）
        self.assertFalse(PERFECT.search("I have to call you"))

    def test_still_hits_rule_rejected(self):
        """改完还命中确定性规则（want order 没加 to）→ 没改到点上 → 拒。"""
        ok, reason = post_check_correction(
            "I want order a flat white.", "I want order a cup of tea.")
        self.assertFalse(ok)
        self.assertEqual(reason, "still_hits_rule")

    def test_fragment_not_in_origin_rejected(self):
        """detail 的 fragment 不在原文里（幻觉改法）→ 拒。"""
        ok, reason = post_check_correction(
            "I like apple.", "I like an apple.",
            [{"fragment": "likes an apple", "fix": "like an apple"}])
        self.assertFalse(ok)
        self.assertEqual(reason, "fragment_not_in_origin")

    def test_fragment_in_origin_passes(self):
        ok, reason = post_check_correction(
            "I like apple.", "I like an apple.",
            [{"fragment": "apple", "fix": "an apple"}])
        self.assertTrue(ok, reason)

    def test_too_long_change_rejected(self):
        """整句重写混进单条改法（长度失控）→ 拒。"""
        ok, reason = post_check_correction(
            "I like apple.",
            "Yesterday I visited the supermarket and bought a really nice big apple for everyone at home.")
        self.assertFalse(ok)
        self.assertEqual(reason, "too_long_change")


class TestCanonicalWhy(unittest.TestCase):
    def test_ing_fix_with_infinitive_why_rewritten(self):
        """文档 r6-08：fix 是 -ing、why 说不定式 → 换成动名词固定话术。"""
        why = canonical_why("to see you", "to seeing you", "直接用动词不定式更自然")
        self.assertNotIn("不定式", why)
        self.assertNotIn("原形", why)

    def test_past_participle_fix_with_contradictory_why_cleared(self):
        """fix 是过去分词（gone/seen…）、理由却说原形/现在时 → 回退为空（宁可不说）。
        （注意 _CANON 模板优先：fragment 带 have/has 时先命中标准模板，这里用不命中 _CANON 的形态。）"""
        # 注意：净化正则匹配的是「以 ed/gone/… 结尾的词」，gone 单独成词不命中，用 -ed 形态验证
        why = canonical_why("I finish the work", "I finished the work", "用动词原形更自然")
        self.assertEqual(why, "")
        # 命中 _CANON 的形态（have + gone）→ 标准模板，同样不含矛盾词
        why2 = canonical_why("have went", "have gone", "应该用一般现在时")
        self.assertNotIn("现在时", why2)

    def test_neutral_why_untouched(self):
        why = canonical_why("married with", "married to", "与某人结婚用 be married to")
        self.assertEqual(why, "与某人结婚用 be married to")


if __name__ == "__main__":
    unittest.main(verbosity=2)
