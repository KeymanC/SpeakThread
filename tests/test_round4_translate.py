# -*- coding: utf-8 -*-
"""FIX-R2-02 翻译接口回归（评审 P1-2：字幕翻译错对象）。

覆盖：
  1) 带 context 也不进入 messages（context 不得拼进翻译 prompt）
  2) en→zh 输出不含汉字 → 重试 1 次 → 仍不行 502 TRANSLATE_BAD_OUTPUT（绝不返回英文当译文）
  3) zh→en 正常 → 200 direction=zh→en
  4) 空 text → 400 INVALID_FIELD（既有行为不变）

进程内起真实 Server + 临时测试用户，结束清理。
运行：runtime\\python\\python.exe tests\\test_round4_translate.py
"""
import json
import os
import sys
import shutil
import threading
import unittest
import urllib.request
import urllib.error
from pathlib import Path
from unittest.mock import patch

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


class TranslateFixTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        # 自愈：清掉上次被强杀残留的「翻译回归测试」用户
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            leftovers = [u for u in reg["users"] if str(u.get("name", "")).startswith("翻译回归测试")]
            if leftovers:
                reg["users"] = [u for u in reg["users"] if u["id"] not in {x["id"] for x in leftovers}]
                users_mod.save_registry(reg)
                for u in leftovers:
                    d = users_mod.USERS_DIR / u["id"]
                    if d.exists():
                        shutil.rmtree(d)
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "翻译回归测试"})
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

    def _translate(self, body):
        return _req(self.base, "POST", "/api/translate", body, token=self.token)

    def test_01_context_not_in_prompt(self):
        captured = {}
        def fake_llm(endpoint, backend, model, messages, **kw):
            captured["messages"] = messages
            return "他想去哪儿？你问了什么？"
        with patch("api.routes_post.llm_chat", fake_llm), \
             patch("api.routes_post.check_local_model_guard", lambda *a, **k: None):
            data, code = self._translate({"text": "Where did he want to go?",
                                          "context": "he want go",
                                          "endpoint": "http://127.0.0.1:8080",
                                          "model": "qwen2.5-3b"})
        self.assertEqual(code, 200)
        self.assertEqual(data["translation"], "他想去哪儿？你问了什么？")
        joined = "\n".join(m["content"] for m in captured["messages"])
        self.assertNotIn("he want go", joined, "context 不得进入翻译 prompt")
        self.assertNotIn("Conversation context", joined)

    def test_02_en_to_zh_no_cjk_retries_then_502(self):
        calls = []
        def fake_llm(endpoint, backend, model, messages, **kw):
            calls.append(messages)
            return "Where did he go?"          # 两次都是英文 → 校验必失败
        with patch("api.routes_post.llm_chat", fake_llm):
            data, code = self._translate({"text": "Where did he go?",
                                          "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 502)
        self.assertEqual(data.get("code"), "TRANSLATE_BAD_OUTPUT")
        self.assertEqual(len(calls), 2, "应重试 1 次（共 2 次调用）")

    def test_03_zh_to_en_ok(self):
        with patch("api.routes_post.llm_chat", lambda *a, **k: "Hello!"):
            data, code = self._translate({"text": "你好",
                                          "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200)
        self.assertEqual(data["direction"], "zh→en")
        self.assertEqual(data["translation"], "Hello!")

    def test_04_empty_text_400(self):
        data, code = self._translate({"text": "   ",
                                      "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 400)
        self.assertEqual(data.get("code"), "INVALID_FIELD")
        self.assertEqual(data.get("field"), "text")


if __name__ == "__main__":
    unittest.main(verbosity=2)