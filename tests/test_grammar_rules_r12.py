# -*- coding: utf-8 -*-
"""R12（v0.7.23，审计 C1–C4）：语法纠错加固。

覆盖（对应审计修订版 §3.23）：
- C1 新增 4 条规则：G-SINCE（since+时长→for）/ G-SUCH（so+adj+单数名词→such a/an）
  / G-ADVICES（advices→advice）/ G-SUGGEST（suggest to do→suggest doing）。
  每条：正例收敛 + detail 非空 + why 非空 + cat 合法；反例零命中；修正结果不再触发任何规则。
- C4 既有 G6（suggest sb to do）输出补 should（旧输出会被下一轮三单规则改写错成 he goes）。
- C2 过度纠正护栏：_style_only_variant / post_check_correction——
  比较句代词格（than me↔than I 等）判 style_only 拒绝；真实修正不误伤。
- C3 why 全量兜底：routes_post 层 issue 响应 detail[].why 全非空不变量。
- 干净语料（grammar_clean.jsonl 40 句）零命中。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import lingo  # noqa: E402
from api import routes_post  # noqa: E402

LEGAL_CATS = {
    "past_tense", "articles", "agreement", "prepositions", "sentence_pattern", "verb_pattern",
    "modal_aux", "tense", "comparison", "negation", "word_choice", "redundancy",
}
FIXTURE = ROOT / "tests" / "fixtures" / "quality_probe_r7" / "grammar_clean.jsonl"

FIX_CASES = [
    # G-SINCE
    ("I have been living here since two years.", "I have been living here for two years."),
    ("He has been working here since three months.", "He has been working here for three months."),
    ("We have been waiting since several days.", "We have been waiting for several days."),
    ("I have been ill since half an hour.", "I have been ill for half an hour."),
    # G-SUCH
    ("It was so boring movie.", "It was such a boring movie."),
    ("He is so funny guy.", "He is such a funny guy."),
    ("It was so amazing idea.", "It was such an amazing idea."),
    ("That was so difficult question.", "That was such a difficult question."),
    # G-ADVICES
    ("Please give me some advices.", "Please give me some advice."),
    ("He gave me good advices.", "He gave me good advice."),
    ("I need some advices from you.", "I need some advice from you."),
    # G-SUGGEST
    ("I suggested to go home.", "I suggested going home."),
    ("He suggests to take a break.", "He suggests taking a break."),
    ("They suggested to start early.", "They suggested starting early."),
    ("She suggested to stop smoking.", "She suggested stopping smoking."),
    # C4：G6 补 should（旧输出 he go 会被下一轮三单规则改写错）
    ("My doctor suggested me to rest more.", "My doctor suggested that I should rest more."),
    ("She recommended him to see a specialist.", "She recommended that he should see a specialist."),
]

UNCHANGED = [
    # G-SINCE 反例（since 接时间点/从句，不是时长）
    "I have lived here since 2020.",
    "I have lived here since Monday.",
    "I have known her since I was a kid.",
    "It has been two years since I left home.",
    "She has worked here since Monday.",
    # G-SUCH 反例（so 不带名词 / so many + 复数 / 名词不在白名单）
    "The movie is so boring.",
    "There are so many people here.",
    "It is so nice.",
    "She is so good.",
    "I had so much fun last night.",
    # G-ADVICES 反例
    "Let me give you some advice.",
    "He advised me to study harder.",
    "My device is old.",
    "The advice was very useful.",
    # G-SUGGEST 反例（to 后接人称代词 / 已是动名词 / 无 to）
    "I suggested to him that we go first.",
    "She suggested going to the park.",
    "I suggested a different plan.",
    "Can you suggest to me a good book?",
]


class NewRulesTest(unittest.TestCase):
    def test_cases_get_fixed(self):
        for src, want in FIX_CASES:
            corrected, detail, stable = lingo.close_rules(src)
            self.assertEqual(corrected, want, f"{src!r} → {corrected!r}（detail={detail}）")
            self.assertTrue(detail, f"{src!r} 没有 detail")
            self.assertTrue(stable, f"{src!r} 未收敛（stable=False）")
            self.assertTrue(all(d.get("why") for d in detail), f"{src!r} 有 why 为空：{detail}")
            self.assertTrue(all(d.get("cat") in LEGAL_CATS for d in detail),
                            f"{src!r} 有非法 cat：{detail}")
            # 修正结果不再触发任何规则（close_rules 收敛的强化断言）
            self.assertEqual(lingo.grammar_rules(corrected), [],
                             f"{src!r} 修正后仍命中规则：{corrected!r}")

    def test_no_false_positives(self):
        for src in UNCHANGED:
            corrected, detail, _ = lingo.close_rules(src)
            # v0.7.23（审计 D2）：advised me to study 是合法双宾结构，不得误改
            self.assertEqual(detail, [], f"{src!r} 被误改 → {corrected!r}")
            self.assertEqual(corrected, src)

    def test_zero_hits_on_clean_fixture(self):
        lines = [json.loads(l)["s"] for l in FIXTURE.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(lines), 40)
        for s in lines:
            corrected, detail, _ = lingo.close_rules(s)
            self.assertEqual(detail, [], f"干净语料被误改：{s!r} → {corrected!r}")
            self.assertEqual(corrected, s)

    def test_cat_in_weakness_rules(self):
        data = json.loads((ROOT / "data" / "weakness_rules.json").read_text(encoding="utf-8"))
        ids = {r["id"] for r in data["rules"]}
        for src, _ in FIX_CASES:
            _, detail, _ = lingo.close_rules(src)
            for d in detail:
                self.assertIn(d.get("cat"), ids, f"{src!r} cat 不在 weakness_rules：{d.get('cat')!r}")


class StyleOnlyGuardTest(unittest.TestCase):
    """C2：LLM 过度纠正护栏——比较句代词格不是错误。"""

    def test_style_pairs_rejected(self):
        pairs = [
            ("He is taller than me.", "He is taller than I."),
            ("She is older than him.", "She is older than he."),
            ("He is younger than us.", "He is younger than we."),
            ("It looks as her.", "It looks as she."),
            ("Nobody else did as them.", "Nobody else did as they."),
        ]
        for o, c in pairs:
            ok, reason = lingo.post_check_correction(o, c)
            self.assertFalse(ok, f"{o!r} → {c!r} 应被拒")
            self.assertEqual(reason, "style_only")

    def test_real_fixes_not_hurt(self):
        # 真实修正（非代词格差异）不受影响：后校验照常放行
        ok, _ = lingo.post_check_correction("I want order pizza.", "I want to order pizza.")
        self.assertTrue(ok)
        ok2, _ = lingo.post_check_correction("It is rain now.", "It is raining now.")
        self.assertTrue(ok2)

    def test_helper_pure(self):
        self.assertTrue(lingo._style_only_variant("He is taller than me.", "He is taller than I."))
        self.assertFalse(lingo._style_only_variant("He is taller than me.", "He is taller than me."))
        self.assertFalse(lingo._style_only_variant("I want order pizza.", "I want to order pizza."))


class WhyFallbackTest(unittest.TestCase):
    """C3：routes_post 层 why 全量兜底——issue 响应 detail[].why 全非空。"""

    def test_empty_why_gets_template(self):
        # 审计 C3 案例：The people is happy. 的 detail [is→are] why 为空 → 兜底非空
        merged = [{"fragment": "is", "fix": "are", "why": ""}]
        routes_post._ensure_detail_why(merged)
        self.assertTrue(merged[0]["why"].strip())

    def test_all_entries_nonempty(self):
        merged = [
            {"fragment": "", "fix": "", "why": None},
            {"fragment": "suggested to go", "fix": "suggested going", "why": "  "},
            {"fragment": "advices", "fix": "advice", "why": "advice 不可数"},
        ]
        routes_post._ensure_detail_why(merged)
        for s in merged:
            self.assertTrue(str(s.get("why") or "").strip())
        self.assertEqual(merged[2]["why"], "advice 不可数")   # 已有 why 不动

    def test_invariant_on_all_issues(self):
        """不变量：任意 detail 集合经兜底后 why 全非空（随机形态抽查）。"""
        import random
        random.seed(7)
        shapes = [{"fragment": random.choice(["", "is", "a apple", "since two years"]),
                   "fix": random.choice(["", "are", "an apple", "for two years"]),
                   "why": random.choice(["", None, "   ", "中文理由"])} for _ in range(20)]
        routes_post._ensure_detail_why(shapes)
        self.assertTrue(all(str(s.get("why") or "").strip() for s in shapes))


if __name__ == "__main__":
    unittest.main()