# -*- coding: utf-8 -*-
"""FIX-R4-06（v0.7.12）：字幕翻译闸门 + 术语表 glossary.json。

1) 纯函数：_translation_ok_en2zh 8 例（好译文通过；吞译/原文照抄/夹带英文/长度失控拒绝）
2) 集成：glossary 整句命中 → 200 source=glossary，不调用 LLM
3) 集成：句中含术语（未整句命中）→ system prompt 注入 Glossary（MUST use…），返回 source=llm
4) 集成：LLM 连续两次输出不合格（英文原样/吞译）→ 502 TRANSLATE_BAD_OUTPUT
5) 纯标点/省略号 → 不调 LLM，原样返回（既有行为）

运行：runtime\\python\\python.exe -m pytest tests\\test_translate_gate_r4.py -q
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

from api import routes_post          # noqa: E402
from server import Server, Handler   # noqa: E402
import users as users_mod            # noqa: E402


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


class GatePureTest(unittest.TestCase):
    def test_good_translations_pass(self):
        ok = routes_post._translation_ok_en2zh
        self.assertTrue(ok("Could I get a flat white with oat milk?", "我可以来一杯加燕麦奶的馥芮白吗？"))
        self.assertTrue(ok("See you later, alligator!", "回头见，老兄！"))
        self.assertTrue(ok("Break a leg!", "祝你好运！"))
        self.assertTrue(ok("Where is the boarding pass?", "登机牌在哪里？"))
        self.assertTrue(ok("I'd like a latte, please.", "请给我一杯拿铁。"))

    def test_bad_translations_rejected(self):
        ok = routes_post._translation_ok_en2zh
        # 原文照抄（一个汉字都没有）
        self.assertFalse(ok("Where is the boarding pass?", "Where is the boarding pass?"))
        # 吞译：只剩一个汉字 / 空
        self.assertFalse(ok("Could I get a flat white with oat milk?", "好的"))
        self.assertFalse(ok("Could I get a flat white with oat milk?", ""))
        # 半译：原样保留 ≥2 个原文英文实词
        self.assertFalse(ok("I would like a flat white with oat milk.",
                            "我想要一个 flat white with oat milk"))
        # 长度失控（复读机）
        self.assertFalse(ok("Hello there.", "你好" * 80))


class TranslateGateApiTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            leftovers = [u for u in reg["users"] if str(u.get("name", "")).startswith("翻译闸门R4")]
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
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "翻译闸门R4"})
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
        body = {"endpoint": "http://127.0.0.1:8080", **body}
        return _req(self.base, "POST", "/api/translate", body, token=self.token)

    def test_01_glossary_exact_hit_no_llm(self):
        def boom(*a, **k):
            raise AssertionError("glossary 整句命中不得调用 LLM")
        with patch("api.routes_post.llm_chat", boom), \
             patch("api.routes_post.check_local_model_guard", lambda *a, **k: None):
            d, c = self._translate({"text": "Could I get a flat white with oat milk?"})
        self.assertEqual(c, 200)
        self.assertEqual(d.get("source"), "glossary")
        self.assertEqual(d.get("direction"), "en→zh")
        self.assertIn("馥芮白", d.get("translation", ""))
        self.assertIn("燕麦奶", d.get("translation", ""))
        self.assertEqual(d.get("glossaryVersion"), routes_post.glossary()["version"])

    def test_02_term_in_sentence_injected_into_prompt(self):
        captured = {}

        def fake(endpoint, backend, model, messages, **kw):
            captured["messages"] = messages
            return "我想要一杯馥芮白，谢谢。"
        with patch("api.routes_post.llm_chat", fake), \
             patch("api.routes_post.check_local_model_guard", lambda *a, **k: None):
            d, c = self._translate({"text": "I'd like a flat white, please."})
        self.assertEqual(c, 200)
        self.assertEqual(d.get("source"), "llm")
        sys_prompt = captured["messages"][0]["content"]
        self.assertIn("Glossary", sys_prompt)
        self.assertIn("flat white", sys_prompt)
        self.assertIn("馥芮白", sys_prompt)

    def test_03_bad_llm_output_twice_502(self):
        calls = []

        def fake(*a, **k):
            calls.append(1)
            return "flat white flat white"     # 英文原样 + 复读 → 两次都被闸门拒
        with patch("api.routes_post.llm_chat", fake), \
             patch("api.routes_post.check_local_model_guard", lambda *a, **k: None):
            d, c = self._translate({"text": "I'd like a flat white, please."})
        self.assertEqual(c, 502)
        self.assertEqual(d.get("code"), "TRANSLATE_BAD_OUTPUT")
        self.assertIsNone(d.get("translation"))
        self.assertEqual(len(calls), 2, "应重试 1 次（共 2 次）")

    def test_04_punctuation_only_400(self):
        # FIX-R6-10（v0.7.13）：纯标点/省略号 → 400 INVALID_FIELD（不再回显 200）
        def boom(*a, **k):
            raise AssertionError("纯标点不得调用 LLM")
        with patch("api.routes_post.llm_chat", boom), \
             patch("api.routes_post.check_local_model_guard", lambda *a, **k: None):
            d, c = self._translate({"text": "…"})
        self.assertEqual(c, 400)
        self.assertEqual(d.get("code"), "INVALID_FIELD")
        self.assertEqual(d.get("field"), "text")


class GlossaryDataTest(unittest.TestCase):
    def test_glossary_loaded_and_key_terms_present(self):
        g = routes_post.glossary()
        self.assertGreaterEqual(g["version"], 1)
        en = g["en_zh"]
        self.assertGreaterEqual(len(en), 60, "术语表条目太少")
        for k, v in (("flat white", "馥芮白"), ("oat milk", "燕麦奶"), ("break a leg", "好运"),
                     ("split the bill", "AA"), ("boarding pass", "登机牌")):
            self.assertIn(k, en)
            self.assertIn(v.lower(), en[k].lower(), f"{k} → {en[k]}")
        # 大小写/尾标点不敏感
        self.assertEqual(routes_post.glossary_lookup("Break a leg!"), en["break a leg"])
        self.assertIsNone(routes_post.glossary_lookup("this sentence is not in glossary at all"))
        # 术语抽取：长词优先
        hits = dict(routes_post.glossary_terms_in("Could I get a flat white with oat milk?"))
        self.assertIn("flat white", hits)
        self.assertIn("oat milk", hits)


if __name__ == "__main__":
    unittest.main(verbosity=2)
