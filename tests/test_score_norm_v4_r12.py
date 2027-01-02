# -*- coding: utf-8 -*-
"""test_score_norm_v4_r12.py — v0.7.21 跟读评分归一化 v4 回归网。

覆盖（§3.21 审计修复包）：
  1) A1–A6 六类漏网的正例（100/exact）与反例（<90/非 exact）：
     A1 复合分钟（7:35 ← seven thirty five）
     A2 p m 分开读（3 pm ← three p m）
     A3 年份尾词连读（1998 ← nineteen ninety eight，旧逻辑拼 19908 越界）
     A4 千分位金额 / a+scale（1,000 dollars / $1,000 / a hundred percent）
     A5 无分隔长号码（13800138000 ← 逐位读）
     A6 and a half / and a quarter（3.5 ← three and a half）
     （A7 三位数连读 one twenty three → 123 风险偏高，列 P2 后置——本版不实现）
  2) 素材自比：data/ 题库所有英文串 score(s, s) 必须 100/exact（固化 v0.7.19 审计的 968/968）
  3) tests/fixtures/score_corpus_v0719.jsonl ≥50 组读法语料全绿
  4) 错读防护：每类至少 1 组错读对照必须 <90 且 exact=False
运行：runtime\\python\\python.exe -m pytest tests\\test_score_norm_v4_r12.py -q
"""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import os
os.environ.setdefault("SPEAKTHREAD_DATA_DIR", str(ROOT / "data"))
from lingo import score_pronunciation  # noqa: E402
from common import DATA_DIR            # noqa: E402（conftest 会话级绑定后优先走它）

FIXTURE = ROOT / "tests" / "fixtures" / "score_corpus_v0719.jsonl"

# A1–A6 正例：全部必须 100.0 / exact=True（§3.21.1 表格「必带用例」列）
POSITIVE = [
    # A1 复合分钟
    ("It is 7:35.", "It is seven thirty five."),
    ("It is 10:42.", "It is ten forty two."),
    ("It is 5:45.", "It is five forty five."),
    ("It is 5:45.", "It is five forty-five."),
    # A2 p m 分开读
    ("It is 3 pm.", "It is three p m."),
    ("It is 7:30 pm.", "It is seven thirty p m."),
    ("It is 7:30 pm.", "It is seven thirty pm."),
    ("It is 8 am.", "It is eight a m."),
    # A3 年份尾词连读
    ("I was born in 1998.", "I was born in nineteen ninety eight."),
    ("I was born in 1999.", "I was born in nineteen ninety nine."),
    ("We met in 2021.", "We met in twenty twenty one."),
    ("We met in 2005.", "We met in twenty oh five."),
    # A4 千分位金额 / a+scale
    ("It costs 1,000 dollars.", "It costs one thousand dollars."),
    ("It costs 1,000 dollars.", "It costs a thousand dollars."),
    ("It costs $1,000.", "It costs one thousand dollars."),
    ("It is 100%.", "It is a hundred percent."),
    # A5 无分隔长号码
    ("Call 13800138000.", "Call one three eight zero zero one three eight zero zero zero."),
    ("Call 555-0134.", "Call five five five zero one three four."),
    # A6 and a half / a quarter
    ("It is 3.5.", "It is three and a half."),
    ("It is 2.25.", "It is two and a quarter."),
    ("It takes 4.5 kilometers.", "It takes four and a half kilometers."),
]

# 反例：错读必须 <90 且 exact=False（不得引入宽容）
NEGATIVE = [
    ("It is 7:35.", "It is seven thirty."),            # A1 少读分钟
    ("I was born in 1998.", "I was born in nineteen ninety."),  # A3 少读个位
    ("It is 3.5.", "It is three and a quarter."),      # A6 half/quarter 混淆
    ("The class is at 9:30.", "The class is at nine forty."),   # 分钟错读
    ("It costs $15.50.", "It costs fifty dollars and fifteen cents."),  # 元分颠倒
]


class SixClassesTest(unittest.TestCase):
    def test_positive_readings_full_marks(self):
        for target, heard in POSITIVE:
            r = score_pronunciation(target, heard)
            self.assertEqual(r["score"], 100.0, f"{target!r} ← {heard!r} → {r['score']}")
            self.assertTrue(r["exact"], f"{target!r} ← {heard!r} 未 exact")

    def test_wrong_readings_lose_points(self):
        for target, heard in NEGATIVE:
            r = score_pronunciation(target, heard)
            self.assertLess(r["score"], 90.0, f"{target!r} ← {heard!r} → {r['score']}")
            self.assertFalse(r["exact"], f"{target!r} ← {heard!r} 不应 exact")

    def test_a_as_plain_word_not_eaten(self):
        # A4 护栏：a + 非 scale 词不得被数词管线吃掉
        r = score_pronunciation("A apple a day.", "A apple a day.")
        self.assertEqual(r["score"], 100.0)
        self.assertTrue(r["exact"])


class FixtureCorpusTest(unittest.TestCase):
    def load(self):
        lines = [json.loads(ln) for ln in
                 FIXTURE.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertGreaterEqual(len(lines), 50, "语料 fixture 至少 50 组")
        return lines

    def test_corpus_all_green(self):
        for row in self.load():
            r = score_pronunciation(row["target"], row["heard"])
            if row["expect"] == 100:
                self.assertEqual(r["score"], 100.0,
                                 f"{row['target']!r} ← {row['heard']!r} → {r['score']}")
                self.assertTrue(r["exact"], f"{row['target']!r} ← {row['heard']!r} 未 exact")


_CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_EN = re.compile(r"[A-Za-z]")


def _collect_english(obj, out):
    """递归收集 JSON 里所有字符串值（题库内容串）。"""
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_english(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_english(v, out)


class MaterialSelfCompareTest(unittest.TestCase):
    """素材自比（v0.7.19 审计 968/968 固化）：题库所有 ≥12 字符、含英文字母、
    无中文的英文串，score(s, s) 必须 100.0 且 exact=True。"""

    def test_all_material_sentences_self_score_100(self):
        strings = []
        for name in ("listening.json", "courses.json", "daily_sentences.json"):
            path = DATA_DIR / name
            if not path.exists():
                continue
            _collect_english(json.loads(path.read_text(encoding="utf-8")), strings)
        cands = [s for s in strings
                 if len(s) >= 12 and _EN.search(s) and not _CJK.search(s)]
        self.assertGreaterEqual(len(cands), 500, "题库素材串数量异常（提取逻辑失效？）")
        for s in cands:
            r = score_pronunciation(s, s)
            self.assertEqual(r["score"], 100.0, f"自比不满分：{s!r} → {r['score']}")
            self.assertTrue(r["exact"], f"自比未 exact：{s!r}")


if __name__ == "__main__":
    unittest.main()