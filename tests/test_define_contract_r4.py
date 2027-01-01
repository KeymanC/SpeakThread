# -*- coding: utf-8 -*-
"""FIX-R4-04（v0.7.12）：查词契约 v2 —— found:true / found:false + 输入校验 + 重音折叠。

覆盖：
  1) 词库命中：flat white / café（cafe 无重音也能命中）→ 200 found:true source=vocab
  2) LLM 说「不是词」→ 200 {found:false, reason:"not_word"}（不编释义）
  3) 两次输出都不合格 → 200 {found:false, reason:"unverified"}
  4) 中文 / 邮箱 / 4 个词以上 → 400 INVALID_FIELD field=word
  5) LLM 异常（连不上）→ 502 UPSTREAM_ERROR（与原契约一致，不是 found:false）

运行：runtime\\python\\python.exe -m pytest tests\\test_define_contract_r4.py -q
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


class DefineContractR4Test(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            leftovers = [u for u in reg["users"] if str(u.get("name", "")).startswith("查词契约R4")]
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
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "查词契约R4"})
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

    def _define(self, body):
        return _req(self.base, "POST", "/api/llm/define", body, token=self.token)

    def _boom(self, *a, **k):
        raise AssertionError("词库/非法输入不得调用 LLM")

    def test_01_vocab_flat_white_and_cafe_folded(self):
        with patch("api.routes_post.llm_chat", self._boom):
            d1, c1 = self._define({"word": "flat white", "endpoint": "http://127.0.0.1:8080"})
            d2, c2 = self._define({"word": "cafe", "endpoint": "http://127.0.0.1:8080"})      # 无重音
            d3, c3 = self._define({"word": "CAFÉ", "endpoint": "http://127.0.0.1:8080"})       # 大写+重音
        for d, c in ((d1, c1), (d2, c2), (d3, c3)):
            self.assertEqual(c, 200)
            self.assertIs(d.get("found"), True, d)
            self.assertEqual(d.get("source"), "vocab", d)
            self.assertTrue(d.get("meaning"), d)
        self.assertEqual(d1["word"], "flat white")
        self.assertIn("馥芮白", d1["meaning"])
        self.assertEqual(d2["word"], "café")
        self.assertTrue(d3["meaning"])

    def test_02_not_word_returns_found_false(self):
        with patch("api.routes_post.llm_chat", lambda *a, **k: '{"not_word": true}'):
            d, c = self._define({"word": "asdfghjkl", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 200)
        self.assertIs(d.get("found"), False)
        self.assertEqual(d.get("reason"), "not_word")
        self.assertEqual(d.get("word"), "asdfghjkl")
        self.assertNotIn("meaning", d)

    def test_03_two_bad_outputs_unverified(self):
        calls = []

        def fake(*a, **k):
            calls.append(1)
            return json.dumps({"phonetic": "/x/", "meaning": "a thing that is resilient", "example": "x"})
        # FIX-R9-WP4（v0.7.16）：测试词改用离线词典未收录的词（各文件用不同词，避免进程内缓存串扰）
        # ——serendipity 现已命中内置词典，不再走 LLM 路径（离线层优先）
        with patch("api.routes_post.llm_chat", fake):
            d, c = self._define({"word": "glork", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 200)
        self.assertIs(d.get("found"), False)
        self.assertEqual(d.get("reason"), "unverified")
        self.assertNotIn("meaning", d)
        self.assertEqual(len(calls), 2)

    def test_04_non_english_or_too_many_words_400(self):
        with patch("api.routes_post.llm_chat", self._boom):
            for bad in ("谢谢", "a@b", "123"):
                d, c = self._define({"word": bad, "endpoint": "http://127.0.0.1:8080"})
                self.assertEqual(c, 400, f"{bad!r} 应 400，实际 {c} {d}")
                self.assertEqual(d.get("code"), "INVALID_FIELD")
                self.assertEqual(d.get("field"), "word")
        # FIX-R7-06（v0.7.14）：词数上限 3→6，「one two three four」（4 词）不再 400，
        # 而是走 LLM；上游异常时按既有契约回 502（不是 400）。
        with patch("api.routes_post.llm_chat", self._boom):
            d, c = self._define({"word": "one two three four", "endpoint": "http://127.0.0.1:8080"})
            self.assertEqual(c, 502, f"4 词短语应走 LLM → 上游异常 502，实际 {c} {d}")

    def test_05_llm_exception_is_502_upstream(self):
        def boom(*a, **k):
            raise RuntimeError("connection refused")
        # FIX-R9-WP4（v0.7.16）：flurb 未收录于离线词典 → 必走 LLM（上游异常契约）
        with patch("api.routes_post.llm_chat", boom):
            d, c = self._define({"word": "flurb", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 502)
        self.assertEqual(d.get("code"), "UPSTREAM_ERROR")


if __name__ == "__main__":
    unittest.main(verbosity=2)
