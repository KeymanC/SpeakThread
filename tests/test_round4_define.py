# -*- coding: utf-8 -*-
"""FIX-R2-03 / NEW-R2-01 查词接口回归（评审 P1-3：502 多、AI 音标错、例句不含词）。

覆盖：
  ① 合法返回 → 200：phonetic == ""、example 保留、source == "llm"
  ② example 不含词 → 200 且 example == ""
  ③ meaning 非中文 → llm_chat 被调用 2 次 → 502 LLM_BAD_OUTPUT
  ④ 词库命中（barista）→ 不调用 llm_chat → 200 source=="vocab" 且带词库音标
  ⑤ 缺 word / 超长 → 400（既有行为不变）

进程内起真实 Server + 临时测试用户，结束清理。
运行：runtime\\python\\python.exe tests\\test_round4_define.py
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


class DefineFixTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            leftovers = [u for u in reg["users"] if str(u.get("name", "")).startswith("查词回归测试")]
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
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "查词回归测试"})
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

    def setUp(self):
        # FIX-R7-03（v0.7.14）：正向缓存是进程内共享的 —— 每个用例前清掉，
        # 否则 test_01 缓存的 resilient 会让 test_03 拿到 cached 回包（期望走 LLM 重试）。
        from api import routes_post as rp
        rp._DEFINE_POS.clear()
        rp._DEFINE_NEG.clear()

    def _define(self, body):
        return _req(self.base, "POST", "/api/llm/define", body, token=self.token)

    def test_01_valid_llm_result(self):
        # FIX-R9-WP4（v0.7.16）：resilient 已收录离线词典 → 改用未收录词 zurfle 走 LLM 路径
        reply = json.dumps({"phonetic": "/ˈzɜːflɛnt/", "meaning": "adj. 有韧性的",
                           "example": "He stayed a zurfle person who never gives up."})
        with patch("api.routes_post.llm_chat", lambda *a, **k: reply):
            data, code = self._define({"word": "zurfle", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200)
        self.assertEqual(data["phonetic"], "", "AI 音标不可验证 → 不回传")
        self.assertIn("zurfle", data["example"])
        self.assertEqual(data["source"], "llm")

    def test_02_example_not_containing_word_is_cleared(self):
        # FIX-R9-WP4（v0.7.16）：serendipity 已收录离线词典 → 改用未收录词 snortle
        reply = json.dumps({"phonetic": "/ˈx/", "meaning": "n. 咖啡师",
                            "example": "The barista recommends today's special."})
        with patch("api.routes_post.llm_chat", lambda *a, **k: reply):
            data, code = self._define({"word": "snortle", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200)
        self.assertEqual(data["example"], "", "例句不含该词 → 置空")

    def test_03_bad_meaning_retries_then_not_found(self):
        # FIX-R4-04（v0.7.12）：两次都不合格 → 不再 502 糊脸，改为诚实返回 200 {found:false}
        # FIX-R9-WP4（v0.7.16）：改用未收录词 borzel（与 test_01/02 不同词，防进程内缓存串扰）
        calls = []
        def fake(endpoint, backend, model, messages, **kw):
            calls.append(1)
            return json.dumps({"phonetic": "/x/", "meaning": "adjective resilient",
                               "example": "x resilient y"})
        with patch("api.routes_post.llm_chat", fake):
            data, code = self._define({"word": "borzel", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200)
        self.assertIs(data.get("found"), False)
        self.assertEqual(data.get("reason"), "unverified")
        self.assertNotIn("meaning", data)
        self.assertEqual(len(calls), 2, "应重试 1 次（共 2 次调用）")

    def test_04_vocab_hit_no_llm(self):
        def boom(*a, **k):
            raise AssertionError("词库命中不得调用 LLM")
        with patch("api.routes_post.llm_chat", boom):
            data, code = self._define({"word": "barista", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200)
        self.assertEqual(data["source"], "vocab")
        self.assertTrue(data["phonetic"], "词库音标应保留")

    def test_05_missing_or_overlong_word_400(self):
        data, code = self._define({"endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 400)
        self.assertEqual(data.get("code"), "INVALID_FIELD")
        data2, code2 = self._define({"word": "w" * 41, "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code2, 400)
        self.assertEqual(data2.get("field"), "word")


if __name__ == "__main__":
    unittest.main(verbosity=2)