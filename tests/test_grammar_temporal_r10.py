# -*- coding: utf-8 -*-
"""R10-WP2（v0.7.17 信任修复包，评审 R10-P1-02）：语法时间一致性与「不得替换事实」护栏。

覆盖（文档 §3.3 用例 + 验收标准 §3.4）：
  ① 现在完成时 + 确定过去时间（yesterday / last year / … ago / in 19xx）→ 一般过去时，
     双重错误（have went）也优先收敛到一般过去时；
  ② 无法可靠变位（been）不硬改、不标高置信；this morning 等模糊时间不一刀切；
  ③ before / ever / never / just 等合法现在完成时不被误杀；
  ④ LLM 修正不得替换时间事实（yesterday→today → time_reference_changed）；
  ⑤ temporal_conflict 纯函数：改句仍带冲突 → 规则路径降置信（路由层契约）。
纯函数离线可跑（unittest），不起 server。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from lingo import grammar_rules, close_rules, post_check_correction, temporal_conflict  # noqa: E402


def _grammar_api(text):
    """与 /api/llm/grammar 规则路径同口径的纯函数封装（LLM 不可用时行为）。"""
    corrected, detail, stable = close_rules(text)
    return {
        "verdict": "issue" if detail else "clean",
        "corrected": corrected,
        "better": corrected,
        "detail": detail,
        "stable": stable,
        "temporal_conflict": bool(detail) and temporal_conflict(corrected),
    }


class TestG9PerfectPastTime(unittest.TestCase):
    """① 现在完成时 + 确定过去时间 → 一般过去时（优先改时态，不改时间词）。"""

    def test_have_went_with_last_year_prefers_simple_past(self):
        r = _grammar_api("I have went to Beijing last year.")
        self.assertEqual(r["verdict"], "issue")
        self.assertIn("I went to Beijing last year.", {r["better"], r["corrected"]})

    def test_have_seen_yesterday_prefers_saw(self):
        r = _grammar_api("I have seen him yesterday.")
        self.assertIn("I saw him yesterday.", {r["better"], r["corrected"]})

    def test_have_gone_last_month_becomes_went(self):
        r = _grammar_api("I have gone to Beijing last month.")
        self.assertIn("I went to Beijing last month.", {r["better"], r["corrected"]})

    def test_two_days_ago_and_in_2019(self):
        self.assertIn("I bought it two days ago.",
                      _grammar_api("I have bought it two days ago.")["corrected"])
        self.assertIn("I lived there in 2019.",
                      _grammar_api("I have lived there in 2019.")["corrected"])

    def test_regular_ed_participle(self):
        r = _grammar_api("I have watched that film yesterday.")
        self.assertIn("I watched that film yesterday.", {r["better"], r["corrected"]})

    def test_g2_yields_when_past_time_present(self):
        # G2（have went→have gone）在句内有确定过去时间时让位给 G9，
        # 不再产出「修一半」的 have gone … last year
        hits = grammar_rules("I have went to Beijing last year.")
        self.assertFalse(any(f["fix"].lower().startswith("have gone") for f in hits))

    def test_g2_still_fixes_without_past_time(self):
        # 无过去时间时 G2 照常修分词（回归保护）
        r = _grammar_api("I have went to Beijing.")
        self.assertIn("I have gone to Beijing.", {r["better"], r["corrected"]})


class TestNoFalsePositive(unittest.TestCase):
    """② ③ 合法现在完成时 / 模糊时间 / 情态完成式不被误杀（宁缺毋错）。"""

    def test_before_ever_never_not_flagged(self):
        for text in ("I have been to Beijing before.",
                     "I have never seen him.",
                     "Have you ever eaten octopus?"):
            r = _grammar_api(text)
            self.assertNotIn("tense", {f.get("cat") for f in r["detail"]}, text)

    def test_just_finished_not_flagged(self):
        r = _grammar_api("I have just finished my homework.")
        self.assertEqual(r["verdict"], "clean")

    def test_this_morning_ambiguous_not_high_confidence_reject(self):
        # 产品策略：this morning 仍可处于当前时间区间 → 不得无上下文直接改成过去时
        r = _grammar_api("I have finished my homework this morning.")
        self.assertFalse(any(f.get("cat") == "tense" for f in r["detail"]))
        self.assertFalse(temporal_conflict("I have finished my homework this morning."))

    def test_modal_perfect_with_past_time_is_correct(self):
        # I should have gone yesterday. 是正确的（modal + 完成时），不得动
        r = _grammar_api("I should have gone yesterday.")
        self.assertFalse(any(f.get("cat") == "tense" for f in r["detail"]))

    def test_been_not_force_fixed(self):
        # been 要看主语（was/were）→ 规则不硬改；temporal_conflict 供路由层降置信
        text = "I have been ill last week and I am fine now."
        r = _grammar_api(text)
        self.assertTrue(temporal_conflict("I have been ill last week."))  # 冲突存在 → 路由降置信
        # 注意：G9 不产出 been 的硬改法（无 was/were 修正）
        self.assertFalse(any("was" in f["fix"].lower() or "were" in f["fix"].lower()
                             for f in r["detail"]))

    def test_temporal_conflict_pure_function(self):
        self.assertTrue(temporal_conflict("I have gone to Beijing last year."))
        self.assertTrue(temporal_conflict("She has seen the film yesterday."))
        self.assertFalse(temporal_conflict("I went to Beijing last year."))
        self.assertFalse(temporal_conflict("I have been to Beijing before."))
        self.assertFalse(temporal_conflict(""))


class TestTimeReferencePreserved(unittest.TestCase):
    """④ LLM 修正不得替换时间事实（post_check_correction 第⑦检查）。"""

    def test_llm_cannot_replace_yesterday_with_today(self):
        ok, reason = post_check_correction(
            "I have seen him yesterday.",
            "I have seen him today.",
            [{"fragment": "yesterday", "fix": "today"}])
        self.assertFalse(ok)
        self.assertEqual(reason, "time_reference_changed")

    def test_dropping_time_reference_rejected(self):
        ok, reason = post_check_correction(
            "I go to school yesterday.",
            "I go to school.")
        self.assertFalse(ok)
        self.assertEqual(reason, "time_reference_changed")

    def test_tense_fix_preserving_time_passes(self):
        # I saw him yesterday. —— 改时态、保留 yesterday，必须放行
        ok, _ = post_check_correction(
            "I have seen him yesterday.",
            "I saw him yesterday.",
            None)
        self.assertTrue(ok)

    def test_no_time_reference_in_origin_no_restriction(self):
        ok, _ = post_check_correction(
            "He go to school every day.",
            "He goes to school every day.",
            None)
        self.assertTrue(ok)


class TestRouteContract(unittest.TestCase):
    """⑤ 路由层契约（源码静态断言）：规则路径的 temporal_flag 降级 + 系统提示词事实保持。"""

    def test_route_downgrades_confidence_on_temporal_conflict(self):
        src = (ROOT / "backend" / "api" / "routes_post.py").read_text(encoding="utf-8")
        self.assertIn("temporal_conflict(corrected)", src)
        self.assertIn("rule_detail and stable and not temporal_flag", src)
        self.assertIn("bool(stable) and not temporal_flag", src)
        self.assertIn("这句话的时间表达和时态可能有冲突", src)

    def test_prompt_preserves_time_facts(self):
        src = (ROOT / "backend" / "api" / "routes_post.py").read_text(encoding="utf-8")
        self.assertIn("verb tense, not the time expression", src)
        self.assertIn("Preserve the user's intended time", src)


if __name__ == "__main__":
    unittest.main()