# -*- coding: utf-8 -*-
"""FIX-14 契约测试：3B 查词质量护栏——不合格释义/音标不把给前端。

运行： runtime\\python\\python.exe tests\\test_dict_quality.py
（单测校验器 + 进程内起真实 Server、mock llm_chat，按文档 2.12 验收表逐条核对）
"""
import json
import sys
import threading
import unittest
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from server import Server, Handler          # noqa: E402
from api import routes_post                 # noqa: E402  必须走包路径（handler 同款 import），否则 mock 打到另一个模块实例


def _post(base, body):
    req = urllib.request.Request(base + "/api/llm/define",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


class ValidatorTest(unittest.TestCase):
    """文档 2.12 的 _valid_meaning / _looks_like_ipa 单测。"""

    def test_01_valid_meaning(self):
        self.assertFalse(routes_post._valid_meaning("n."))          # 验收表：不能返回 meaning:"n."
        self.assertFalse(routes_post._valid_meaning(""))
        self.assertFalse(routes_post._valid_meaning("serendipitous"))  # 无中文
        self.assertTrue(routes_post._valid_meaning("n. 意外发现珍奇事物的本领"))
        self.assertTrue(routes_post._valid_meaning("adj. 有韧性的，能迅速恢复的"))
        self.assertFalse(routes_post._valid_meaning("x" * 41))      # 超长拒绝

    def test_02_looks_like_ipa(self):
        self.assertTrue(routes_post._looks_like_ipa("/ˈrɛzɪliənt/"))
        self.assertTrue(routes_post._looks_like_ipa("/ˌprəʊˈkræstɪneɪt/"))
        self.assertFalse(routes_post._looks_like_ipa("abc"))        # 验收表：mock 的 "abc"
        self.assertFalse(routes_post._looks_like_ipa(""))
        self.assertFalse(routes_post._looks_like_ipa("resilient"))  # 无斜杠


class HttpTest(unittest.TestCase):
    server = None
    base = None
    _orig_llm = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        t = threading.Thread(target=cls.server.serve_forever, daemon=True)
        t.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        routes_post.llm_chat = cls._orig_llm

    def _mock_reply(self, reply):
        """替换 llm_chat 为固定应答的 mock。"""
        routes_post.llm_chat = lambda *a, **k: reply

    def test_03_mock_bad_output_rejected(self):
        # 验收表：mock LLM 返回 {"phonetic":"abc","meaning":"n."} → 不合格释义不上屏
        # FIX-R4-04（v0.7.12）：契约从 502 LLM_BAD_OUTPUT 改为诚实返回 200 {found:false}
        # FIX-R9-WP4（v0.7.16）：测试词改用离线词典未收录的 zizzle（serendipity 已走离线层）
        self._mock_reply('{"phonetic":"abc","meaning":"n."}')
        code, d = _post(self.base, {"word": "zizzle"})
        self.assertEqual(code, 200)
        self.assertIs(d.get("found"), False)
        self.assertEqual(d.get("reason"), "unverified")
        self.assertNotIn("phonetic", d)   # 不合格的音标/释义不把给前端
        self.assertNotIn("meaning", d)

    def test_04_valid_llm_result_passed(self):
        # zizzle 合格应答 → 200，source=llm；FIX-R2-03：AI 音标不可验证，
        # 契约改为 LLM 路径一律不回传 phonetic（宁缺毋错），例句含词则保留
        self._mock_reply('{"phonetic":"/ˈzɪzəl/","meaning":"n. 一种虚构的玩具鸟",'
                         '"example":"My little boy caught a zizzle in the garden."}')
        code, d = _post(self.base, {"word": "zizzle"})
        self.assertEqual(code, 200)
        self.assertEqual(d["source"], "llm")
        self.assertEqual(d["phonetic"], "")
        self.assertIn("玩具鸟", d["meaning"])
        self.assertIn("zizzle", d["example"])

    def test_05_junk_phonetic_dropped(self):
        # zizzle：释义合格但音标是 "abc"（非 IPA）→ 200 但 phonetic 为空（宁可不给）
        self._mock_reply('{"phonetic":"abc","meaning":"n. 一种虚构的玩具鸟",'
                         '"example":"My little boy caught a zizzle in the garden."}')
        code, d = _post(self.base, {"word": "zizzle"})
        self.assertEqual(code, 200)
        self.assertEqual(d["phonetic"], "")
        self.assertIn("玩具鸟", d["meaning"])

    def test_06_vocab_hit_no_llm(self):
        # 验收表：已存在于 vocab.json 的词（itinerary）走 vocab，完全不经 LLM
        def _boom(*a, **k):
            raise AssertionError("vocab 命中时不得调用 LLM")
        routes_post.llm_chat = _boom
        code, d = _post(self.base, {"word": "itinerary"})
        self.assertEqual(code, 200)
        self.assertEqual(d["source"], "vocab")
        self.assertEqual(d["word"], "itinerary")

    def test_07_parse_failure_unverified(self):
        # FIX-R6-03（v0.7.13）：LLM 未返回 JSON → 不再 502 糊脸，
        # 诚实返回 200 {"found":false,"reason":"unverified"}
        # FIX-R9-WP4（v0.7.16）：blorx 未收录于离线词典 → 必走 LLM
        self._mock_reply("sorry I cannot help")
        code, d = _post(self.base, {"word": "blorx"})
        self.assertEqual(code, 200)
        self.assertFalse(d["found"])
        self.assertEqual(d.get("reason"), "unverified")

    def test_07b_upstream_exception_502_fixed_text(self):
        # FIX-R6-03（v0.7.13）：上游真异常 → 502，文案固定中文、不泄露异常原文
        def _boom(*a, **k):
            raise RuntimeError("boom-internal-detail")
        routes_post.llm_chat = _boom
        code, d = _post(self.base, {"word": "zorble"})
        self.assertEqual(code, 502)
        self.assertEqual(d.get("code"), "UPSTREAM_ERROR")
        self.assertNotIn("boom", d.get("error", ""))


if __name__ == "__main__":
    unittest.main()