# -*- coding: utf-8 -*-
"""v0.7.14 回归门禁（FIX-R7-08）——对话回复护栏。

覆盖：
  · 纯函数 guard_chat_reply：empty / non_english / meta_ai / too_long / 放行
  · 接口层（monkeypatch llm_chat）：/api/llm/chat 非流式分支违规回复
    → {reply: 兜底文案, guard: kind}；合规回复 → 不带 guard 字段
  · 护栏开关 _CHAT_GUARD_ON 存在且为 True（回滚口径）

运行：runtime\\python\\python.exe -m pytest tests\\test_chat_guard_r7.py -q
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

import lingo                                     # noqa: E402
from server import Server, Handler               # noqa: E402
import users as users_mod                       # noqa: E402


def _req(base, method, path, body=None, token=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token:
        headers["X-User-Token"] = token
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        return json.loads(urllib.request.urlopen(req, timeout=30).read()), 200
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return json.loads(raw), e.code
        except Exception:
            return {"_raw": raw.decode("utf-8", "replace")}, e.code


class GuardPureTest(unittest.TestCase):
    def test_guard_non_english(self):
        self.assertEqual(lingo.guard_chat_reply("当然可以，很高兴你来到这里！"),
                         ("non_english", ""))
        self.assertEqual(lingo.guard_chat_reply("Hello! 你好"), ("", "Hello! 你好"))

    def test_guard_meta_ai(self):
        self.assertEqual(lingo.guard_chat_reply("As an AI, I can't order drinks for you.")[0],
                         "meta_ai")

    def test_guard_empty(self):
        self.assertEqual(lingo.guard_chat_reply(""), ("empty", ""))

    def test_guard_too_long(self):
        text = " ".join(f"Line {i} of the story." for i in range(6))
        kind, cleaned = lingo.guard_chat_reply(text)
        self.assertEqual(kind, "too_long")
        self.assertTrue(cleaned.endswith("."))
        self.assertNotIn("Line 5", cleaned)

    def test_guard_switch(self):
        self.assertTrue(lingo._CHAT_GUARD_ON)


class ChatGuardHttpTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "R7护栏测试"})
        assert ca == 200, f"创建测试用户失败：{ra}"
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

    def _chat(self, reply_text):
        """patch llm_chat 返回指定文本，走 /api/llm/chat 非流式分支。"""
        from api import routes_post
        def fake(endpoint, backend, model, messages, **kw):
            return reply_text
        with patch.object(routes_post, "llm_chat", fake):
            return _req(self.base, "POST", "/api/llm/chat",
                        {"message": "Hello, what can you do?", "stream": False,
                         "endpoint": "http://127.0.0.1:8080"},
                        token=self.token)

    def test_nonstream_guard_kicks_in(self):
        d, c = self._chat("当然可以！很高兴来到这里，我们开始练习吧。")
        self.assertEqual(c, 200, d)
        self.assertEqual(d.get("guard"), "non_english")
        # 兜底文案是英文（不会把中文播出去）
        self.assertNotRegex(d.get("reply") or "", r"[\u4e00-\u9fff]")

    def test_meta_ai_guard_kicks_in(self):
        d, c = self._chat("As an AI language model, I cannot do that for you.")
        self.assertEqual(c, 200, d)
        self.assertEqual(d.get("guard"), "meta_ai")

    def test_clean_reply_passes_through(self):
        d, c = self._chat("Sure! I'm your coffee assistant. What would you like to drink?")
        self.assertEqual(c, 200, d)
        self.assertNotIn("guard", d)
        self.assertIn("coffee", d.get("reply") or "")


if __name__ == "__main__":
    unittest.main()