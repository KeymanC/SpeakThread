# -*- coding: utf-8 -*-
"""FIX-R9-WP5（v0.7.16，评审 R9-P1-4）：语法 G1–G8 高频规则 + unverified 中性 hint。

覆盖（文档 2.5.4 用例表）：
  ① G1×4 正例 + 5 反例护栏（already / did / to+原形 / 三单 / be 动词）
  ② G2×3 正例 + 3 反例（have done / have had / have got 是正确英语）
  ③ G3×2 口语缩写触发（I'm living / He's working + since）
  ④ G4 正例 + 物/景主语反例；G5×1；G6×2；G7×2；G8×2
  ⑤ 反例语料零命中（clean 句不产生任何 issue）
  ⑥ unverified hint：LLM 坏帧（llm 不可用）→ 通用提示；LLM 判错但改法过不了校验 → 「没把握给改法」
  ⑦ issue 分支不带 hint（不给正确句加噪音）
纯函数离线可跑（unittest）；⑥⑦ 起临时 server 并 mock llm_chat。
"""
import json
import shutil
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from lingo import grammar_rules, close_rules            # noqa: E402
from server import Server, Handler                      # noqa: E402
import users as users_mod                               # noqa: E402
from api import routes_post                             # noqa: E402


def _hits(text):
    return [(h["fragment"], h["fix"], h["cat"]) for h in grammar_rules(text)]


def _req(base, method, path, body=None, token=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token:
        headers["X-User-Token"] = token
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class TestG1PastTimeAdverbial(unittest.TestCase):
    """G1：过去时间状语 + 一般现在时 → 过去式（曾是「零反馈」漏检的代表）。"""

    def test_g1_positive(self):
        cases = [
            ("I go to school yesterday.", "I went to school yesterday."),
            ("She watch TV last night.", "She watched TV last night."),
            ("We visit Beijing two days ago.", "We visited Beijing two days ago."),
            ("He buy a car last week.", "He bought a car last week."),
        ]
        for text, want in cases:
            hits = grammar_rules(text)
            self.assertTrue(hits, f"G1 应命中：{text!r}")
            self.assertEqual(hits[0]["cat"], "tense")
            corrected, _, stable = close_rules(text)
            self.assertEqual(corrected, want)
            self.assertTrue(stable)

    def test_g1_guard_no_hit(self):
        # 文档 2.5.2 护栏：already 完成时 / did+原形 / to+原形 / 三单现在时 / be 动词
        for text in [
            "I have already gone to school.",
            "Did you go to school yesterday?",
            "I want to go to school tomorrow.",
            "She goes to school by bike.",
            "Yesterday was Sunday.",
        ]:
            self.assertEqual(_hits(text), [], f"G1 护栏失效：{text!r}")


class TestG2HavePastParticiple(unittest.TestCase):
    """G2：have/has + 错误过去式 → 过去分词。"""

    def test_g2_positive(self):
        cases = [
            # R10：句内有确定过去时间（last year）时由时间护栏 G9 处理，G2 让位；
            # 此处用无时间状语的句子验证 G2 本身
            ("I have went to Beijing twice.", "have gone"),
            ("She has ate lunch.", "has eaten"),
            ("They have took the bus.", "have taken"),
        ]
        for text, want_fix in cases:
            hits = grammar_rules(text)
            self.assertTrue(hits, f"G2 应命中：{text!r}")
            self.assertEqual(hits[0]["fix"], want_fix)
            self.assertEqual(hits[0]["cat"], "tense")
            corrected, _, stable = close_rules(text)
            self.assertIn(want_fix.split()[-1], corrected)
            self.assertTrue(stable)

    def test_g2_correct_perfect_forms_no_hit(self):
        # have done / have had / have got 都是正确英语，不得命中
        for text in [
            "I have done my homework.",
            "She has had enough.",
            "I have got a car.",
        ]:
            self.assertEqual(_hits(text), [], f"G2 误伤：{text!r}")


class TestG3SincePresentPerfect(unittest.TestCase):
    """G3：since + 现在（进行）时 → 现在完成（进行）；口语缩写 I'm / He's 也要触发。"""

    def test_g3_positive(self):
        corrected, _, stable = close_rules("I'm living here since 2020.")
        self.assertEqual(corrected, "I have been living here since 2020.")
        self.assertTrue(stable)
        corrected2, _, stable2 = close_rules("He's working here since 2019.")
        self.assertEqual(corrected2, "He has been working here since 2019.")
        self.assertTrue(stable2)


class TestG4G5G6G7G8(unittest.TestCase):
    def test_g4_ed_adjective(self):
        hits = grammar_rules("I'm interesting in art.")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["fix"], "I'm interested in")
        self.assertEqual(hits[0]["cat"], "word_choice")
        # 物/景作主语的描述句不命中（宁缺毋错）
        self.assertEqual(_hits("The film was boring in the last act."), [])

    def test_g5_fell_asleep(self):
        corrected, _, stable = close_rules("I felt asleep after lunch.")
        self.assertEqual(corrected, "I fell asleep after lunch.")
        self.assertTrue(stable)

    def test_g6_suggest_pattern(self):
        # R12-WP1（v0.7.23，审计 C4）：输出补 should——裸虚拟语气会被下一轮三单规则改写错
        corrected, _, stable = close_rules("My doctor suggested me to rest more.")
        self.assertEqual(corrected, "My doctor suggested that I should rest more.")
        self.assertTrue(stable)
        corrected2, _, stable2 = close_rules("She recommended him to see a specialist.")
        self.assertEqual(corrected2, "She recommended that he should see a specialist.")
        self.assertTrue(stable2)

    def test_g7_no_will_in_condition(self):
        corrected, _, stable = close_rules("If I will be free tomorrow, I will call you.")
        self.assertEqual(corrected, "If I am free tomorrow, I will call you.")
        self.assertTrue(stable)
        corrected2, _, stable2 = close_rules("Call me when you will arrive.")
        self.assertEqual(corrected2, "Call me when you arrive.")
        self.assertTrue(stable2)

    def test_g8_no_most_with_superlative(self):
        corrected, _, stable = close_rules("This is most easiest way.")
        self.assertEqual(corrected, "This is easiest way.")
        self.assertTrue(stable)
        corrected2, _, stable2 = close_rules("It was most happy day.")
        self.assertEqual(corrected2, "It was happiest day.")
        self.assertTrue(stable2)


class TestCleanCorpusZeroHits(unittest.TestCase):
    """反例语料零命中：正确口语句不产生任何 issue（新增 G 段不引入误伤）。"""

    def test_clean_sentences_no_hit(self):
        clean = [
            "I have already gone to school.",
            "Did you go to school yesterday?",
            "I want to go to school tomorrow.",
            "She goes to school by bike.",
            "Yesterday was Sunday.",
            "I have done my homework.",
            "She has had enough.",
            "I have got a car.",
            "I am a student.",
            "She works at a hospital.",
            "I've been living here since 2020.",
            "The most interesting thing happened yesterday.",
            "I'll call you when I arrive.",
        ]
        for text in clean:
            self.assertEqual(grammar_rules(text), [], f"clean 句命中规则：{text!r}")


class TestUnverifiedHint(unittest.TestCase):
    """unverified 不再静默：响应带中性 hint；issue/clean 分支不带。"""

    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        users_mod.USERS_DIR.mkdir(parents=True, exist_ok=True)
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "R9语法hint测试"})
        assert ca == 200, ra
        cls.uid, cls.token = ra["id"], ra["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        reg_file = users_mod.REGISTRY_FILE
        if reg_file.exists():
            reg = json.loads(reg_file.read_text(encoding="utf-8"))
            reg["users"] = [u for u in reg["users"] if u.get("id") != cls.uid]
            users_mod.save_registry(reg)
        d = users_mod.USERS_DIR / cls.uid
        if d.exists():
            shutil.rmtree(d)

    def _grammar(self, text, reply=None, boom=False):
        body = {"text": text, "model": "qwen2.5-3b"}
        if boom:
            with patch.object(routes_post, "llm_chat", side_effect=RuntimeError("llm down")):
                return _req(self.base, "POST", "/api/llm/grammar", body, token=self.token)
        with patch.object(routes_post, "llm_chat", lambda *a, **k: reply):
            return _req(self.base, "POST", "/api/llm/grammar", body, token=self.token)

    def test_unverified_llm_down_has_generic_hint(self):
        j, c = self._grammar("The weather is nice today.", boom=True)
        self.assertEqual(c, 200)
        self.assertEqual(j["verdict"], "unverified")
        hint = j.get("hint") or ""
        self.assertIn("没把握判对错", hint)
        self.assertIn("不自动修改", hint)
        self.assertNotIn("可能有错", hint)  # 文案不写断言

    def test_unverified_llm_said_wrong_has_uncertain_fix_hint(self):
        # LLM 判错，但 issue 的 fragment 不在原文里（无法通过校验）+ better 空 → unverified
        reply = json.dumps({"correct": False,
                            "issues": [{"fragment": "studyed", "fix": "studied", "why": "拼写"}],
                            "better": ""})
        j, c = self._grammar("I am a student today.", reply)
        self.assertEqual(c, 200)
        self.assertEqual(j["verdict"], "unverified")
        hint = j.get("hint") or ""
        self.assertIn("没把握给改法", hint)
        self.assertIn("不自动修改", hint)

    def test_issue_branch_has_no_hint(self):
        # 规则命中的 issue 分支：不带 hint（不给确定纠错加噪音文案）
        j, c = self._grammar("I go to school yesterday.",
                             json.dumps({"correct": False, "issues": [], "better": ""}))
        self.assertEqual(c, 200)
        self.assertEqual(j["verdict"], "issue")
        self.assertTrue(j["applied"])
        self.assertIn("went", j["corrected"])
        self.assertEqual(j.get("hint"), None)

    def test_clean_branch_has_no_hint(self):
        j, c = self._grammar("I am a student.", '{"correct": true, "issues": [], "better": ""}')
        self.assertEqual(c, 200)
        self.assertEqual(j["verdict"], "clean")
        self.assertEqual(j.get("hint"), None)


if __name__ == "__main__":
    unittest.main()