# -*- coding: utf-8 -*-
"""FEAT-R3-04：纠错反馈 POST /api/grammar/feedback → grammar_feedback.jsonl；/api/export 带出。"""
import json
import os
import shutil
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from server import Server, Handler           # noqa: E402
import users as users_mod                    # noqa: E402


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


class GrammarFeedbackTest(unittest.TestCase):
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
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "R5纠错反馈测试"})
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

    def test_1_record_and_export(self):
        body = {"text": "She go to school.", "corrected": "She goes to school.",
                "detail": [{"fragment": "go", "fix": "goes", "why": "第三人称单数"}],
                "source": "llm", "engine": "qwen2.5-3b", "verdict": "issue"}
        j, c = _req(self.base, "POST", "/api/grammar/feedback", body, token=self.token)
        self.assertEqual(c, 200, j)
        self.assertTrue(j.get("ok"))
        p = users_mod.USERS_DIR / self.uid / "grammar_feedback.jsonl"
        self.assertTrue(p.exists())
        lines = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertGreaterEqual(len(lines), 1)
        self.assertEqual(lines[-1]["text"], "She go to school.")
        self.assertEqual(lines[-1]["engine"], "qwen2.5-3b")
        # /api/export 带出
        ex, c2 = _req(self.base, "GET", "/api/export", token=self.token)
        self.assertEqual(c2, 200)
        gf = ex["data"]["grammarFeedback"]
        self.assertTrue(any(x.get("text") == "She go to school." for x in gf))

    def test_2_validation(self):
        j, c = _req(self.base, "POST", "/api/grammar/feedback", {}, token=self.token)
        self.assertEqual(c, 400, j)
        j2, c2 = _req(self.base, "POST", "/api/grammar/feedback", {"text": "x" * 501}, token=self.token)
        self.assertEqual(c2, 400, j2)

    def test_3_requires_auth(self):
        j, c = _req(self.base, "POST", "/api/grammar/feedback", {"text": "hi"})
        self.assertEqual(c, 401, j)


if __name__ == "__main__":
    unittest.main()
