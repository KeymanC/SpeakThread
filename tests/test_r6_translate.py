# -*- coding: utf-8 -*-
"""FIX-R6-09 / FIX-R6-10（v0.7.13）翻译链路测试：
- _translation_ok_en2zh 质量闸门（问号中间保留、英文保留拒、吞译拒、长度拒、第一人称编故事拒）
- 纯标点/省略号输入 → 400 INVALID_FIELD（旧版回显 200 被前端当「翻译结果」）
- glossary 命中直出、不打 LLM
- 正常 en→zh LLM 路径

运行：runtime\\python\\python.exe -m pytest tests\\test_r6_translate.py -q
"""
import json
import os
import sys
import threading
import unittest
import urllib.request
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from api import routes_post as rp                # noqa: E402
from server import Server, Handler               # noqa: E402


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


class TestTranslationGate(unittest.TestCase):
    """_translation_ok_en2zh 表驱动（纯函数）。"""

    def test_question_mark_kept_mid_sentence(self):
        """FIX-R6-09：问号在中间也算保留（旧版只认结尾问号会误杀合法译文）。"""
        self.assertTrue(rp._translation_ok_en2zh(
            "Could you help me move this box?", "能帮我一下吗？帮我搬一下这个箱子。"))

    def test_question_mark_dropped_rejected(self):
        self.assertFalse(rp._translation_ok_en2zh("Can you help me?", "你可以帮我搬箱子"))

    def test_english_words_kept_rejected(self):
        """原样保留 ≥2 个原文英文实词（整段没翻）→ 拒。"""
        self.assertFalse(rp._translation_ok_en2zh(
            "I like coffee and tea.", "我喜欢 coffee 和 tea。"))

    def test_too_few_cjk_rejected(self):
        """吞译（只回一两个字）→ 拒。"""
        self.assertFalse(rp._translation_ok_en2zh(
            "Do you want coffee or tea with your dessert?", "嗯。"))

    def test_overlong_rejected(self):
        src = "I bought a new car yesterday."       # 5 词 → 上限 5*12+20=80
        self.assertFalse(rp._translation_ok_en2zh(src, "昨天我买了一辆崭新的汽车，" * 12))

    def test_first_person_story_rejected(self):
        """FIX-R5-08 护栏 + R6 口径：原文无 I/we、译文却以「我」开头编故事 → 拒。"""
        self.assertFalse(rp._translation_ok_en2zh(
            "What do you do for a living?",
            "我在做设计方面的工作，每天忙得不可开交，还要照顾家里的一切，真是辛苦得很。"))

    def test_first_person_ok_when_src_has_i(self):
        self.assertTrue(rp._translation_ok_en2zh(
            "What do I need to bring?", "我需要什么带的东西吗？"))

    def test_normal_passes(self):
        self.assertTrue(rp._translation_ok_en2zh(
            "I like drinking coffee.", "我喜欢喝咖啡。"))

    def test_empty_output_rejected(self):
        self.assertFalse(rp._translation_ok_en2zh("Hello?", ""))


class TranslateR6HttpTest(unittest.TestCase):
    server = None
    base = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _boom(self, *a, **k):
        raise AssertionError("命中词库/非法输入不得调用 LLM")

    def _translate(self, body):
        return _req(self.base, "POST", "/api/translate", body)

    def test_01_punctuation_only_400(self):
        """FIX-R6-10：「...」不是可翻译文本 → 400，不再回显 200。"""
        for bad in ("...", "……", "!!!", "123 456"):
            with patch("api.routes_post.llm_chat", self._boom):
                d, c = self._translate({"text": bad, "endpoint": "http://127.0.0.1:8080"})
            self.assertEqual(c, 400, f"{bad!r} 应 400，实际 {c} {d}")
            self.assertEqual(d.get("code"), "INVALID_FIELD")
            self.assertEqual(d.get("field"), "text")

    def test_02_glossary_hit_no_llm(self):
        with patch("api.routes_post.llm_chat", self._boom):
            d, c = self._translate({"text": "for here or to go",
                                    "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 200, d)
        self.assertEqual(d.get("source"), "glossary")
        self.assertEqual(d.get("direction"), "en→zh")
        self.assertTrue(d.get("translation"))

    def test_03_llm_en2zh_happy_path(self):
        def fake(*a, **k):
            return "我喜欢喝咖啡。"
        with patch("api.routes_post.llm_chat", fake):
            d, c = self._translate({"text": "I like drinking coffee.",
                                    "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 200, d)
        self.assertEqual(d.get("source"), "llm")
        self.assertEqual(d.get("direction"), "en→zh")
        self.assertEqual(d.get("translation"), "我喜欢喝咖啡。")

    def test_04_empty_text_400(self):
        with patch("api.routes_post.llm_chat", self._boom):
            d, c = self._translate({"text": "   ", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 400)
        self.assertEqual(d.get("code"), "INVALID_FIELD")


if __name__ == "__main__":
    unittest.main(verbosity=2)