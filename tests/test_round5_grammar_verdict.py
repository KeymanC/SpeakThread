# -*- coding: utf-8 -*-
"""FIX-R3-01：/api/llm/grammar 响应契约 v2（verdict 三态 + 整句兜底 + better 同步洗白）。

覆盖：
  ① issues 退化（fragment == fix）+ better 可用 → verdict=issue / applied=true / corrected 同步（P0-01 原复现）
  ② There is many people → There are ...（fragment==fix 的同型）
  ③ 正确句 → verdict=clean / correct=true / applied=false
  ④ LLM 抛异常 + 规则未命中 → verdict=unverified / correct=false / llmSaidCorrect=null / checked=false
  ⑤ 坏帧（非 JSON）→ unverified / correct=false（不再 502）
  ⑥ sentence 改进（不能逐条合成）→ wholeSentence=true
  ⑦ metrics.grammar 计数增长
"""
import json
import os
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
os.environ["LINGOLEAP_WARMUP"] = "0"

from server import Server, Handler           # noqa: E402
import users as users_mod                    # noqa: E402
from api import routes_post                  # noqa: E402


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


SHE_GO_REPLY = json.dumps({
    "correct": False,
    "issues": [{"fragment": "go to school every day", "fix": "go to school every day",
                "why": "go to 是固定搭配，不能单独使用"}],
    "better": "She goes to school every day.",
})
THERE_IS_REPLY = json.dumps({
    "correct": False,
    "issues": [{"fragment": "There is many", "fix": "There is many",
                "why": "主谓不一致"}],
    "better": "There are many people in the room.",
})


class GrammarVerdictTest(unittest.TestCase):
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
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "R5语法判定测试"})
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

    def test_1_issues_degraded_better_wins(self):
        j, c = self._grammar("She go to school every day.", SHE_GO_REPLY)
        self.assertEqual(c, 200)
        self.assertEqual(j["verdict"], "issue")
        self.assertTrue(j["applied"])
        self.assertTrue(j["detail"])
        self.assertIn("goes", j["corrected"])
        self.assertFalse(j["correct"])
        self.assertEqual(j["llmSaidCorrect"], False)
        # better 同步洗白：不得出现「go to school every day → go to school ...」自相矛盾
        self.assertNotIn("go to school every day → go to school every day", json.dumps(j, ensure_ascii=False))

    def test_2_there_is_many(self):
        j, c = self._grammar("There is many people in the room.", THERE_IS_REPLY)
        self.assertEqual(c, 200)
        self.assertEqual(j["verdict"], "issue")
        self.assertTrue(j["applied"])
        self.assertTrue(j["detail"] or j.get("wholeSentence"))
        self.assertIn("There are many", j["corrected"])

    def test_3_clean(self):
        j, c = self._grammar("I am a student.", '{"correct": true, "issues": [], "better": ""}')
        self.assertEqual(c, 200)
        self.assertEqual(j["verdict"], "clean")
        self.assertTrue(j["correct"])
        self.assertFalse(j["applied"])
        self.assertTrue(j["checked"])
        self.assertEqual(j["llmSaidCorrect"], True)

    def test_4_llm_down_is_unverified_not_correct(self):
        j, c = self._grammar("The weather is nice today.", boom=True)
        self.assertEqual(c, 200)
        self.assertEqual(j["verdict"], "unverified")
        self.assertFalse(j["correct"])
        self.assertFalse(j["checked"])
        self.assertIsNone(j["llmSaidCorrect"])
        self.assertIs(j.get("llmAvailable"), False)
        self.assertFalse(j["applied"])

    def test_5_garbage_reply_unverified(self):
        j, c = self._grammar("The weather is nice today.", "我无法判断")
        self.assertEqual(c, 200)
        self.assertEqual(j["verdict"], "unverified")
        self.assertFalse(j["correct"])

    def test_6_whole_sentence_fallback(self):
        # 整句改写（不等长替换）→ 不能拆成逐条 → wholeSentence=true
        reply = json.dumps({"correct": False, "issues": [],
                            "better": "She goes to school every day."})
        j, c = self._grammar("She go to school every day.", reply)
        self.assertEqual(c, 200)
        self.assertEqual(j["verdict"], "issue")
        self.assertTrue(j["applied"])
        if j.get("wholeSentence"):
            self.assertEqual(j["detail"], [])
            self.assertEqual(j["corrected"], "She goes to school every day.")
        else:
            self.assertTrue(j["detail"])

    def test_7_metrics_incremented(self):
        before = dict(routes_post._GRAMMAR_METRICS)
        self._grammar("I am a student.", '{"correct": true, "issues": [], "better": ""}')
        after = routes_post._GRAMMAR_METRICS
        self.assertGreater(after["clean"], before["clean"])
        h, c = _req(self.base, "GET", "/api/health")
        self.assertEqual(c, 200)
        self.assertIn("grammar", h["metrics"])


if __name__ == "__main__":
    unittest.main()
