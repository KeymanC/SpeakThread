# -*- coding: utf-8 -*-
"""FIX-R4-01 纠错护栏 2.0 + FIX-R4-02 语法规则补全 + FIX-R4-07 长度上限（v0.7.12）。

纯函数单测（不依赖 LLM、不占端口）。运行：
  runtime\\python\\python.exe -m pytest tests\\test_grammar_guard_r4.py -q

覆盖：
  A. 语法规则：want order → want to order / more taller → taller / he want go → he wants to go
  B. 护栏：correction_is_copy_paste 识别「flat white flat white」重复粘贴
  C. 护栏：llm_correction_reasonable 拦截复制粘贴式修正；fix_is_noop_copy 识别单条抄尾
  D. merge_grammar 过滤 fix_is_noop_copy 条目；正常条目保留
  E. GRAMMAR_MAX_CHARS 常量存在且为 300（接口层 400 校验在 test_llm_replay / 契约测试里）
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("LINGOLEAP_WARMUP", "0")

import lingo  # noqa: E402

TC = unittest.TestCase


def _fix(text):
    return lingo.apply_grammar_fixes(text, lingo.grammar_rules(text))


class GrammarRuleTest(TC):
    def test_want_bare_verb_gets_to(self):
        issues = lingo.grammar_rules("I want order a flat white.")
        assert issues, "应命中 want + 裸动词规则"
        assert _fix("I want order a flat white.") == "I want to order a flat white."
        assert _fix("I want go to the park.") == "I want to go to the park."
        assert _fix("I would like order a latte.") == "I would like to order a latte."
        assert _fix("We need get some sleep.") == "We need to get some sleep."

    def test_third_person_want_bare_verb(self):
        assert _fix("He want go home.") == "He wants to go home."
        assert _fix("She go to school every day.") == "She goes to school every day."

    def test_double_comparative(self):
        out = _fix("He is more taller than me.")
        assert out == "He is taller than me.", out
        assert "more tall" not in out

    def test_correct_sentences_untouched(self):
        for s in ("He is going to the park.", "He likes to play football.",
                  "I don't want to order anything.", "This bag is more expensive than that one.",
                  "He has a car.", "Did she go to school?"):
            assert _fix(s) == s, f"正确句不应被改：{s} -> {_fix(s)}"


class CopyPasteGuardTest(TC):
    def test_duplicate_ngram_flagged(self):
        out = lingo.correction_is_copy_paste(
            "I want order a flat white.",
            "I want order a flat white flat white.")
        assert out is True, "把 flat white 再抄一遍必须判为复制粘贴式异常修正"

    def test_triple_word_flagged(self):
        assert lingo.correction_is_copy_paste("I like coffee.", "I like coffee coffee coffee.") is True

    def test_bloat_flagged(self):
        assert lingo.correction_is_copy_paste("I want a coffee.", "I want a coffee please now today") is True

    def test_normal_fix_not_flagged(self):
        assert lingo.correction_is_copy_paste("I want order a flat white.", "I want to order a flat white.") is False
        assert lingo.correction_is_copy_paste("he want go home", "he wants to go home.") is False


class ReasonableGuardTest(TC):
    def test_copy_paste_rejected_by_reasonable(self):
        # 哪怕 diff 很小（只多抄了一遍 flat white 的两个词），也必须拒绝
        assert lingo.llm_correction_reasonable(
            "I want order a flat white.",
            "I want order a flat white flat white.",
            [{"fragment": "flat white", "fix": "flat white flat white", "why": "x"}]) is False

    def test_normal_fix_accepted(self):
        assert lingo.llm_correction_reasonable(
            "I want order a flat white.",
            "I want to order a flat white.",
            [{"fragment": "want order", "fix": "want to order", "why": "want 后接 to do"}]) is True


class NoopCopyFixTest(TC):
    def test_fix_copying_tail_detected(self):
        # fragment 后面把原文尾巴再抄一遍
        assert lingo.fix_is_noop_copy("I want order a flat white.", "order a", "order a flat white") is True
        assert lingo.fix_is_noop_copy("I want order a flat white.", "want order a", "want order a flat white") is True

    def test_real_fix_not_flagged(self):
        assert lingo.fix_is_noop_copy("I want order a flat white.", "want order", "want to order") is False
        assert lingo.fix_is_noop_copy("He want go home.", "he want", "he wants") is False

    def test_merge_grammar_drops_noop_copy(self):
        text = "I want order a flat white."
        rule_detail = []   # 只看 LLM 单条过滤（有规则命中时 merge_grammar 还会走重叠去重，另测）
        llm_detail = [
            {"fragment": "order a", "fix": "order a flat white", "why": "x"},   # 抄尾 → 应被过滤
            {"fragment": "order a", "fix": "to order a", "why": "want 后接 to do"},  # 正常 → 保留
        ]
        merged = lingo.merge_grammar(rule_detail, llm_detail, text)
        fixes = [d.get("fix") for d in merged]
        assert "order a flat white" not in fixes, f"抄尾条目应被 merge_grammar 过滤：{merged}"
        assert any("to order a" in str(f) for f in fixes), f"正常条目应保留：{merged}"
        # 规则与 LLM 同时命中同一处时：只留规则条目（不重复冒两条）
        both = lingo.merge_grammar(lingo.grammar_rules(text), llm_detail, text)
        assert len(both) == 1 and both[0]["fix"] == "want to order", both


class MaxCharsConstTest(TC):
    def test_const(self):
        assert lingo.GRAMMAR_MAX_CHARS == 300
        assert "GRAMMAR_MAX_CHARS" in lingo.__all__
        assert "correction_is_copy_paste" in lingo.__all__
        assert "fix_is_noop_copy" in lingo.__all__


if __name__ == "__main__":
    unittest.main(verbosity=2)
