# -*- coding: utf-8 -*-
"""FIX-R6-01（v0.7.13）规则层测试：married with 分流、双否定收尾、close_rules 收敛、
better/corrected 一致、golden 性质、幂等。纯函数，离线可跑（unittest）。

文档验收 6 组 + 收敛/幂等补充，共 ≥8 条。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from lingo import grammar_rules, close_rules, apply_grammar_fixes  # noqa: E402


class TestMarriedWith(unittest.TestCase):
    def test_be_married_with_to_doctor(self):
        """文档组 1：She is married with a doctor. → married to（be 动词分流）。"""
        corrected, details, stable = close_rules("She is married with a doctor.")
        self.assertEqual(corrected, "She is married to a doctor.")
        self.assertTrue(stable)
        cats = [d.get("cat") for d in details]
        self.assertIn("prepositions", cats)
        self.assertTrue(all(d.get("fragment", "").lower() == "married with" for d in details))

    def test_marry_without_be_drops_with(self):
        """文档组 2：I married with him last year. → I married him last year.（无 be → 只去 with）。"""
        corrected, details, stable = close_rules("I married with him last year.")
        self.assertEqual(corrected, "I married him last year.")
        self.assertTrue(stable)


class TestDoubleNegation(unittest.TestCase):
    def test_don_t_have_no_money(self):
        """文档组 3：He don't have no money. → He doesn't have any money.（两轮收敛）。"""
        corrected, details, stable = close_rules("He don't have no money.")
        self.assertEqual(corrected, "He doesn't have any money.")
        self.assertTrue(stable, "双否定应在 max_rounds 内收敛（第一轮 doesn't、第二轮 any）")
        self.assertEqual(grammar_rules(corrected), [], "收敛后不应再命中任何规则")

    def test_didn_t_buy_nothing_still_hits(self):
        """否定词后接 no + 名词的收尾规则覆盖 have/got/need 等常见动词。"""
        corrected, _, stable = close_rules("I didn't need no help.")
        self.assertIn("didn't need any", corrected)
        self.assertEqual(grammar_rules(corrected), [])


class TestConvergenceAndIdempotence(unittest.TestCase):
    def test_repeated_occurrence_both_fixed(self):
        """文档组 4：同一错误出现两处都要改（R5-13 逐处匹配 + 收敛不丢第二处）。"""
        corrected, _, _ = close_rules("I want order a flat white. I want order a flat white.")
        self.assertIn("want to order", corrected)
        self.assertNotIn("want order ", corrected.replace("want to order ", ""))
        self.assertEqual(grammar_rules(corrected), [])

    def test_idempotent(self):
        """文档组 6：连续两次调用结果一致（幂等）。"""
        text = "She is married with a doctor."
        r1 = close_rules(text)[0]
        r2 = close_rules(r1)[0]
        self.assertEqual(r1, r2)
        self.assertTrue(close_rules(r1)[2])

    def test_clean_text_untouched_stable(self):
        """干净句：无命中、原文返回、stable=True（不误伤）。"""
        corrected, details, stable = close_rules("Could you say that again, please?")
        self.assertEqual(corrected, "Could you say that again, please?")
        self.assertEqual(details, [])
        self.assertTrue(stable)

    def test_empty_text(self):
        corrected, details, stable = close_rules("")
        self.assertEqual(corrected, "")
        self.assertEqual(details, [])
        self.assertTrue(stable)


class TestGoldenProperty(unittest.TestCase):
    """文档组 5：golden 用例库里所有规则命中句，close_rules 后不再命中规则（收敛性质）。"""

    def _golden_inputs(self):
        path = ROOT / "tests" / "grammar_golden.jsonl"
        out = []
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    def test_rule_hits_converge(self):
        checked = 0
        for case in self._golden_inputs():
            text = case.get("input") or ""
            if not grammar_rules(text):
                continue  # 只看规则命中的句子
            checked += 1
            corrected, _, stable = close_rules(text)
            self.assertEqual(grammar_rules(corrected), [],
                             f"收敛失败：{text!r} → {corrected!r} 仍命中规则")
            self.assertTrue(stable, f"{text!r} 应在两轮内收敛")
        self.assertGreaterEqual(checked, 10, "golden 库里规则命中句应 ≥10 条，否则性质测试没跑到东西")

    def test_better_equals_corrected_when_rule_hit(self):
        """文档改动 5（纯函数侧）：规则命中时 corrected 由 apply_grammar_fixes 全量生成，
        不含 LLM better 原文——路由侧 better==corrected 由 replay 覆盖，这里保证替换完整性。"""
        text = "I want order a flat white."
        _, detail, _ = close_rules(text)
        rebuilt = apply_grammar_fixes(text, detail)
        self.assertEqual(rebuilt, "I want to order a flat white.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
