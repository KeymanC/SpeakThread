# -*- coding: utf-8 -*-
"""FIX-R3-02：复盘 AI 建议——宽容解析 + 重试一次 + 模板兜底（tips 永不为空，除非无素材）。"""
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


class ReportTipsTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None
    seq = 0

    @classmethod
    def setUpClass(cls):
        users_mod.USERS_DIR.mkdir(parents=True, exist_ok=True)
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "R5复盘建议测试"})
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

    def _make_report(self, fixes=None, new_words=None, turns=2, reply="", side_effect=None):
        ReportTipsTest.seq += 1
        cid = f"r5_chat_{ReportTipsTest.seq}"
        chat = {
            "id": cid, "persona": "barista", "scene": "☕ 咖啡馆",
            "startedAt": 0, "endedAt": 0, "turns": turns,
            "messages": [
                {"role": "user", "text": "he want go to school yesterday"},
                {"role": "ai", "text": "He wants to go to school."},
            ],
            "fixes": fixes if fixes is not None else [{"before": "he want", "after": "he wants"}],
            "newWords": new_words or [],
            "report": None,
        }
        j, c = _req(self.base, "POST", "/api/chats", chat, token=self.token)
        self.assertEqual(c, 200, j)
        if side_effect is not None:
            ctx = patch.object(routes_post, "llm_chat", side_effect=side_effect)
        else:
            ctx = patch.object(routes_post, "llm_chat", lambda *a, **k: reply)
        with ctx:
            return _req(self.base, "POST", f"/api/chats/{cid}/report", {}, token=self.token)

    def test_1_fenced_reply_parses(self):
        reply = '```json\n{"tips": ["he want 应为 he wants"], "strengths": ["表达清楚"]}\n```'
        j, c = self._make_report(reply=reply)
        self.assertEqual(c, 200, j)
        rep = j["report"]
        self.assertFalse(j.get("degraded"))
        self.assertEqual(rep["tipsSource"], "llm")
        self.assertIn("he want 应为 he wants", rep["tips"])

    def test_2_garbage_retries_twice_then_template(self):
        calls = []

        def fake(*a, **k):
            calls.append(1)
            return "抱歉，我无法给出 JSON"

        j, c = self._make_report(side_effect=fake)
        self.assertEqual(c, 200, j)
        rep = j["report"]
        self.assertTrue(j.get("degraded"))
        self.assertEqual(len(calls), 2, "解析失败应重试一次（共 2 次调用）")
        self.assertEqual(rep["tipsSource"], "template")
        self.assertEqual(rep["tips"], ["「he want」→「he wants」"])

    def test_3_trailing_comma_reply_parses(self):
        # R12-WP3（v0.7.23，审计 D1）：tip 必须接地（引用本会话纠错词），
        # 宽容解析语义不变——换成有据条目验证尾逗号仍可解析
        reply = '{"tips": ["he want 应为 he wants",],}'
        j, c = self._make_report(reply=reply)
        self.assertEqual(c, 200, j)
        self.assertFalse(j.get("degraded"))
        self.assertEqual(j["report"]["tipsSource"], "llm")

    def test_4_no_material_stays_empty(self):
        j, c = self._make_report(fixes=[], new_words=[], turns=1, reply="garbage")
        self.assertEqual(c, 200, j)
        self.assertEqual(j["report"]["tips"], [])
        self.assertEqual(j["report"]["tipsSource"], "none")

    def test_5_validate_relaxed_newwords_citation(self):
        chat = {"fixes": [], "newWords": ["coffee"],
                "messages": [{"role": "user", "text": "I like coffee"}]}
        tips = routes_post.validate_llm_tips({"tips": ["coffee 用得很自然"]}, chat)
        self.assertEqual(tips, ["coffee 用得很自然"])
        # 幻觉指控仍然拒绝
        bad = routes_post.validate_llm_tips({"tips": ["school 拼写错误"]}, chat)
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
