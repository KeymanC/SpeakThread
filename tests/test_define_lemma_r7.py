# -*- coding: utf-8 -*-
"""v0.7.14 回归门禁（FIX-R7-06）——查词词数上限 6 + 词形还原兜底。

覆盖：
  · _lemma_candidates 纯函数：went/books/bought/running → 原形候选；wifi/bus 不展开
  · /api/llm/define：≤6 词放行（6 词走 LLM 正常回卡）、7 词 400 且文案含「6 个词」
  · 词形还原命中词库不打 LLM（books → book、went → go）
  · /api/llm/define/feedback 同口径（7 词 → 400）

运行：runtime\\python\\python.exe -m pytest tests\\test_define_lemma_r7.py -q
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

from server import Server, Handler    # noqa: E402
import users as users_mod             # noqa: E402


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


class LemmaPureTest(unittest.TestCase):
    def setUp(self):
        from api import routes_post as rp
        self.rp = rp

    def test_irregular_and_suffix(self):
        self.assertIn("go", self.rp._lemma_candidates("went"))
        self.assertIn("book", self.rp._lemma_candidates("books"))
        self.assertIn("buy", self.rp._lemma_candidates("bought"))
        self.assertIn("run", self.rp._lemma_candidates("running"))

    def test_no_expansion_for_nonwords(self):
        self.assertEqual(self.rp._lemma_candidates("wifi"), ["wifi"])   # 不展开
        self.assertEqual(self.rp._lemma_candidates("bus"), ["bus"])     # ≤3 字母不动
        # 系动词映射到 be（原形候选），不会全塞 am/is/are
        self.assertIn("be", self.rp._lemma_candidates("was"))

    def test_en_form_not_in_table(self):
        # children 不在不规则表 → 只有自身（已知限制，词库若有 child 也不会被此函数还原）
        self.assertEqual(self.rp._lemma_candidates("children"), ["children"])


class DefineLemmaHttpTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "R7查词测试"})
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

    def test_word_limit_six(self):
        # v0.7.22（审计 B3）：词数上限 6 → 10（且 ≤80 字符）；11 词 → 400
        from api import routes_post as rp
        rp._DEFINE_POS.clear()
        rp._DEFINE_NEG.clear()
        d, c = _req(self.base, "POST", "/api/llm/define",
                    {"word": "how are you doing today sir mister doctor professor",
                     "endpoint": "http://127.0.0.1:8080"},
                    token=self.token)
        self.assertEqual(c, 400)
        self.assertEqual(d.get("code"), "INVALID_FIELD")
        self.assertIn("10", d.get("error") or "")

    def test_six_words_goes_through(self):
        from api import routes_post as rp
        rp._DEFINE_POS.clear()
        reply = json.dumps({"phonetic": "", "meaning": "adv. 怎么样",
                            "example": "How are you doing today?"}, ensure_ascii=False)
        with patch.object(rp, "llm_chat", lambda *a, **k: reply):
            d, c = _req(self.base, "POST", "/api/llm/define",
                        {"word": "how are you doing today", "endpoint": "http://127.0.0.1:8080"},
                        token=self.token)
        self.assertEqual(c, 200, d)
        self.assertTrue(d.get("found"))
        self.assertEqual(d.get("source"), "llm")

    def test_lemma_hits_vocab_no_llm(self):
        from api import routes_post as rp
        def boom(*a, **k):
            raise AssertionError("词形还原命中不得调用 LLM")
        with patch.object(rp, "llm_chat", boom):
            d1, c1 = _req(self.base, "POST", "/api/llm/define",
                          {"word": "books", "endpoint": "http://127.0.0.1:8080"}, token=self.token)
            d2, c2 = _req(self.base, "POST", "/api/llm/define",
                          {"word": "went", "endpoint": "http://127.0.0.1:8080"}, token=self.token)
        self.assertEqual(c1, 200, d1)
        self.assertEqual(c2, 200, d2)
        self.assertTrue(d1.get("found"))
        self.assertTrue(d2.get("found"))
        # R10-WP3 §4.2：三阶段匹配——离线词典原词/词形还原优先于 vocab 的 lemma 模糊命中
        # （旧契约 d1.word=="book"/source=vocab 在新排序下变为 offline_dict + 词形标注）
        self.assertEqual(d1.get("source"), "offline_dict")
        self.assertEqual(d1.get("word"), "books")
        self.assertEqual(d1.get("matchedWord"), "book")
        self.assertEqual(d1.get("lemma"), "book")
        self.assertEqual(d2.get("source"), "offline_dict")
        self.assertEqual(d2.get("word"), "went")
        self.assertEqual(d2.get("matchedWord"), "go")
        self.assertEqual(d2.get("lemma"), "go")

    def test_feedback_same_limit(self):
        # v0.7.22：feedback 与 define 同口径，11 词 → 400（文案含「10」）
        d, c = _req(self.base, "POST", "/api/llm/define/feedback",
                    {"word": "a b c d e f g h i j k", "verdict": "bad",
                     "endpoint": "http://127.0.0.1:8080"}, token=self.token)
        self.assertEqual(c, 400)
        self.assertIn("10", d.get("error") or "")


if __name__ == "__main__":
    unittest.main()