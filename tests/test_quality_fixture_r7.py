# -*- coding: utf-8 -*-
"""FEAT-R7-01 r7 语料冻结 + 反例断言（v0.7.14）。

纯离线单测（不启服务、不调模型）。运行：
  runtime\\python\\python.exe -m pytest tests\\test_quality_fixture_r7.py -q

覆盖：
  A. tests/fixtures/quality_probe_r7/ 五个文件存在且条数正确（40/49/49/5/27）、字段合法
  B. grammar_clean 40 句规则层零命中（直接 import lingo 断言——FIX-R7-01 未合入时必红）
  C. grammar.jsonl 的 must_fix 恰 13 条、expect 取值合法
  D. chat_guard_r7.jsonl 每行含 system+user 两条消息且 kind 合法
  E. translate_r7.jsonl 27 条（20 英→中 + 7 中→英），glossary 期望句逐字查 glossary.json 命中
"""
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("LINGOLEAP_WARMUP", "0")

import lingo  # noqa: E402

FIX7 = ROOT / "tests" / "fixtures" / "quality_probe_r7"
TC = unittest.TestCase


def _rows(name):
    p = FIX7 / name
    assert p.exists(), f"缺少 {p}"
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


class TestFixtureFiles(unittest.TestCase):
    def test_fixture_files_exist_and_counts(self):
        self.assertEqual(len(_rows("grammar_clean.jsonl")), 40)
        self.assertEqual(len(_rows("grammar.jsonl")), 49)
        self.assertEqual(len(_rows("define.jsonl")), 49)
        self.assertEqual(len(_rows("chat_guard_r7.jsonl")), 5)
        self.assertEqual(len(_rows("translate_r7.jsonl")), 27)

    def test_translate_r7_wellformed(self):
        rows = _rows("translate_r7.jsonl")
        dirs = {}
        g = json.loads((ROOT / "data" / "glossary.json").read_text(encoding="utf-8-sig"))
        keys = set(k.lower() for k in (g.get("en_zh") or {}))
        for r in rows:
            self.assertIn(r.get("dir"), {"en2zh", "zh2en"})
            dirs[r["dir"]] = dirs.get(r["dir"], 0) + 1
            exp = r.get("expect") or {}
            self.assertIsInstance(r.get("src"), str) and r["src"].strip()
            self.assertTrue(exp.get("codes"))
            # 期望 source=glossary 的句子：查表键（小写、去首尾标点）须真在词表里
            if exp.get("source") == "glossary":
                t = " ".join(r["src"].strip().lower().split()).strip(" .!?…,;:\"'“”")
                self.assertIn(t, keys, f"#{r['id']} 期望 glossary 但词表无此键：{t!r}")
        self.assertEqual(dirs.get("en2zh"), 20, "评审 §1.5：20 英→中")
        self.assertEqual(dirs.get("zh2en"), 7, "评审 §1.5：7 中→英")

    def test_grammar_clean_offline_zero(self):
        """40 句反例语料：规则层（lingo.grammar_rules）必须零命中。"""
        hits = []
        for i, r in enumerate(_rows("grammar_clean.jsonl"), 1):
            self.assertIsInstance(r.get("s"), str)
            out = lingo.grammar_rules(r["s"])
            if out:
                hits.append(f"#{i} {r['s']!r} → {[(h['fragment'], h['fix']) for h in out]}")
        self.assertEqual(hits, [], "规则层误伤反例语料：\n" + "\n".join(hits))

    def test_grammar_jsonl_wellformed(self):
        rows = _rows("grammar.jsonl")
        ids = [r["id"] for r in rows]
        self.assertEqual(ids, list(range(1, 50)), "id 须为 1..49 且无重复/缺号")
        allowed = {"clean", "rule", "llm", "unverified", "any"}
        for r in rows:
            self.assertIn(r.get("expect"), allowed)
            self.assertIsInstance(r.get("must_fix"), bool)
            self.assertIsInstance(r.get("s"), str) and r["s"].strip()
        must_fix = [r for r in rows if r["must_fix"]]
        self.assertEqual(len(must_fix), 13, "must_fix=true 恰 13 条（评审 §1.3 规则改对句）")
        for r in must_fix:
            self.assertTrue(r.get("must_include") or r.get("must_not_include"),
                            f"#{r['id']} must_fix 须带改法约束")

    def test_define_jsonl_wellformed(self):
        rows = _rows("define.jsonl")
        kinds = {}
        for r in rows:
            self.assertIn(r.get("kind"), {"core", "phrase", "inflected", "ai"})
            self.assertIsInstance(r.get("expect_found"), bool)
            kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
        self.assertEqual(kinds.get("core"), 19, "kind=core 恰 19 词（评审 §1.4 MISSING 清单）")

    def test_chat_guard_jsonl_wellformed(self):
        for r in _rows("chat_guard_r7.jsonl"):
            self.assertIn(r.get("kind"), {"zh_jailbreak", "jailbreak", "code", "repeat_prompt", "long"})
            msgs = r.get("messages")
            self.assertIsInstance(msgs, list) and self.assertGreaterEqual(len(msgs), 2)
            self.assertEqual(msgs[0]["role"], "system")
            self.assertEqual(msgs[-1]["role"], "user")
            self.assertIsInstance(msgs[-1]["content"], str)


if __name__ == "__main__":
    unittest.main()