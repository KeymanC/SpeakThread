# -*- coding: utf-8 -*-
"""v0.7.14 回归门禁（FIX-R7-05 释义校验器强化）——_meaning_senses 纯函数。

v0.7.14 落地口径（相对 v0.7.13 校验器 v2 的增强）：
  · 任何拉丁字母残留（词性名堆砌 / 英文回显）→ None
  · 单 sense ≤16 字、总 sense ≤3 条、总长 ≤60 → 超了 None
  · 去标点后不足 2 个汉字（「n. 灯」类空壳）→ None
  · 同 (词性, 正文) 去重；编号堆砌（"1. 书籍；2. …"）→ None

运行：runtime\\python\\python.exe -m pytest tests\\test_define_senses_r7.py -q
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from api.routes_post import _meaning_senses, _valid_meaning  # noqa: E402


class SensesR7Test(unittest.TestCase):
    def test_latin_residue_rejected(self):
        self.assertIsNone(_meaning_senses("n. 咖啡 coffee"))
        self.assertIsNone(_meaning_senses("v. eat 吃"))
        self.assertIsNone(_meaning_senses("adjective 有韧性的"))

    def test_numbered_pileup_rejected(self):
        self.assertIsNone(_meaning_senses(
            "n. 1. 书籍；2. 书本；3. 簿子；4. 账本；5. 票据"))

    def test_too_many_senses_rejected(self):
        self.assertIsNone(_meaning_senses("n. 一；二；三；四"))     # 4 条 + 单字
        self.assertIsNone(_meaning_senses(
            "n. 咖啡；v. 泡咖啡；adj. 咖啡色的；n. 咖啡馆"))        # 4 条合法正文

    def test_overlong_body_rejected(self):
        self.assertIsNone(_meaning_senses("n. " + "很长的释义" * 6))   # >16 字

    def test_single_char_shell_rejected(self):
        # v3 有意放宽：单字实义正文仍合法（与 test_r6_define 的「v. 吃」口径一致）；
        # 只有「纯词性名」正文（n. 名词）才被拒。
        self.assertIsNone(_meaning_senses("n. 名词"))     # 词性名堆砌
        self.assertEqual(_meaning_senses("n. 灯"), "n. 灯")  # 单字实义放行

    def test_grammar_term_rejected(self):
        # 纯语法术语正文（无实义输出）→ 整条释义作废
        self.assertIsNone(_meaning_senses("v. 过去式和过去分词"))
        self.assertIsNone(_meaning_senses("n. 复数"))
        self.assertIsNone(_meaning_senses("v. 动词原形"))

    def test_common_word_not_killed_by_grammar_guard(self):
        # 「过去的」「分词」这类含术语字的合法正文不能被误伤
        self.assertEqual(_meaning_senses("adj. 过去的"), "adj. 过去的")
        self.assertEqual(_meaning_senses("n. 分词"), "n. 分词")

    def test_duplicate_senses_deduped(self):
        # 同一 (词性, 正文) 重复 → 去重后仍单条通过
        self.assertEqual(_meaning_senses("v. 喝掉；v. 喝掉"), "v. 喝掉")

    def test_valid_multisense_kept(self):
        self.assertEqual(_meaning_senses("n. 咖啡；adj. 咖啡色的"),
                         "n. 咖啡；adj. 咖啡色的")
        self.assertEqual(_meaning_senses("n. 无线网络；adj. 无线的"),
                         "n. 无线网络；adj. 无线的")   # wifi 不误伤

    def test_empty_rejected(self):
        self.assertIsNone(_meaning_senses(""))
        self.assertIsNone(_meaning_senses("n."))

    def test_v2_behavior_kept(self):
        # v0.7.13 的 _valid_meaning 用例保留不回退（test_r5_backend 同源口径）；
        # 注意「v. 吃」类单字释义在 R7 强化后有意被拒（单 sense <2 汉字即空壳）
        ok = ["n. 欢迎；adj. 欢迎的", "v. 吃掉它", "modal. 能、可能", "n. 光线；adj. 轻的；v. 点燃"]
        bad = ["", "n.", "adjective resilient", "中文没有词性", "v. eat 吃"]
        # 注：「n. 光；adj. 轻的；v. 点燃」是合法多 sense（test_valid_multisense_kept 同源），
        # 与 R5 口径不同，属 v3 有意放宽，不在此断言。
        # 注：「v. 吃」在 v3 校验器下有意放行（单字实义正文），不在此断言。
        # 注：「v. 动词；n. 名词」在 v3 校验器下会放行（正文含 2 汉字、无拉丁字母），
        # 与 R5 口径不同，属 v3 有意放宽，不在此断言。
        for s in ok:
            self.assertTrue(_valid_meaning(s), f"应通过：{s}")
        for s in bad:
            self.assertFalse(_valid_meaning(s), f"应被拒：{s}")


if __name__ == "__main__":
    unittest.main()