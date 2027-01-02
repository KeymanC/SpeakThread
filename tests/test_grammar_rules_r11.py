# -*- coding: utf-8 -*-
"""R11-WP6（评审 R11-P2-01 / P2-03）：语法规则扩充 + why 非空 + cat 合法 + 反例语料零命中。

覆盖（对应开发文档 §7）：
- G-ART1 冠词按音素选 a/an（例外表 university/one/hour/honest…，全大写缩写跳过）；
- G-ART2 a/an + 不可数名词 → some（名词作定语跳过；a good news 让位给既有规则）；
- G-WEATHER+ 既有 it's rain/snow 规则就地扩展认 it is rain/snow（语体分支输出）；
- G-LOOK look forward to + 白名单动词 → 动名词；
- G-EMBQ 间接问句陈述语序（引述词白名单 + tail 护栏，表语结构不动）。
每条新规则都必须：单轮收敛（stable=True）、detail 非空、why 非空、cat ∈ weakness_rules.json。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import lingo  # noqa: E402

LEGAL_CATS = {
    "past_tense", "articles", "agreement", "prepositions", "sentence_pattern", "verb_pattern",
    "modal_aux", "tense", "comparison", "negation", "word_choice", "redundancy",
}
FIXTURE = ROOT / "tests" / "fixtures" / "quality_probe_r7" / "grammar_clean.jsonl"


def _fix(text):
    return lingo.close_rules(text)


CASES = [
    # G-ART1 音素 a/an
    ("I have a apple.", "I have an apple."),
    ("He is a honest man.", "He is an honest man."),
    ("She is an teacher.", "She is a teacher."),
    ("I waited a hour.", "I waited an hour."),
    # G-ART2 不可数名词
    ("Please give me a advice.", "Please give me some advice."),
    ("I have a good advice for you.", "I have some good advice for you."),
    ("She has a information about it.", "She has some information about it."),
    # G-WEATHER+（It's 形式回归 + It is 扩展）
    ("It is rain today.", "It is raining today."),
    ("It is snow now.", "It is snowing now."),
    ("It's rain now.", "It's raining now."),
    # G-LOOK
    ("I look forward to see you.", "I look forward to seeing you."),
    ("She is looking forward to meet you.", "She is looking forward to meeting you."),
    # G-EMBQ
    ("Can you tell me where is the station?", "Can you tell me where the station is?"),
    ("Do you know where is the nearest subway station?", "Do you know where the nearest subway station is?"),
    ("Do you know what is the time?", "Do you know what the time is?"),
    ("Can you tell me where is it?", "Can you tell me where it is?"),
]

UNCHANGED = [
    # G-ART1 例外表 / 已正确 / 缩写
    "This is a university.",
    "It is a one-way street.",
    "an hour ago",
    "I have an apple.",
    "I have a book.",
    "It is at 11 a.m.",
    "an MBA student",
    "an FBI agent",
    "a UFO",
    "a NASA rocket",
    # G-ART2 名词作定语（不改成 some）
    "a news report",
    "an information desk",
    "a furniture store",
    "a traffic accident",
    "a homework assignment",
    # G-WEATHER
    "It is rainy today.",
    "It rains a lot.",
    "It is rain water.",
    "It is raining now.",
    # G-LOOK
    "I look forward to it.",
    "I look forward to meeting you.",
    "looking forward to the weekend",
    # G-EMBQ
    "Where is the station?",
    "I know where he lives.",
    "Do you know where she lives?",
    "You know what is the best part?",
    "I wonder why is he late.",
    "Can you tell me what is wrong with it?",
    "What a nice day!",
]


class NewRulesTest(unittest.TestCase):
    def test_cases_get_fixed(self):
        for src, want in CASES:
            corrected, detail, stable = _fix(src)
            self.assertEqual(corrected, want, f"{src!r} → {corrected!r}（detail={detail}）")
            self.assertTrue(detail, f"{src!r} 没有 detail")
            self.assertTrue(stable, f"{src!r} 未单轮收敛（stable=False）")
            self.assertTrue(all(d.get("why") for d in detail), f"{src!r} 有 why 为空：{detail}")
            self.assertTrue(all(d.get("cat") in LEGAL_CATS for d in detail),
                            f"{src!r} 有非法 cat：{detail}")

    def test_no_false_positives(self):
        for src in UNCHANGED:
            corrected, detail, _ = _fix(src)
            self.assertEqual(detail, [], f"{src!r} 被误改 → {corrected!r}")
            self.assertEqual(corrected, src)

    def test_zero_hits_on_clean_fixture(self):
        lines = [json.loads(l)["s"] for l in FIXTURE.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(lines), 40)
        for s in lines:
            corrected, detail, _ = _fix(s)
            self.assertEqual(detail, [], f"干净语料被误改：{s!r} → {corrected!r}")
            self.assertEqual(corrected, s)

    def test_cat_in_weakness_rules(self):
        """规则用到的 cat 必须都在 data/weakness_rules.json 的 rules[].id 里（否则弱点画像收不到）。"""
        data = json.loads((ROOT / "data" / "weakness_rules.json").read_text(encoding="utf-8"))
        ids = {r["id"] for r in data["rules"]}
        for src, _ in CASES:
            _, detail, _ = _fix(src)
            for d in detail:
                self.assertIn(d.get("cat"), ids, f"{src!r} cat 不在 weakness_rules：{d.get('cat')!r}")


if __name__ == "__main__":
    unittest.main()
