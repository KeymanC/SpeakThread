# -*- coding: utf-8 -*-
"""FIX-03 单测：hf_mirror 链接改写 + TTS 音色文件清单派生。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from models import hf_mirror, tts_voice_urls, MODELS  # noqa: E402


class MirrorTest(unittest.TestCase):
    def test_hf_mirror_rewrites_domain(self):
        self.assertEqual(hf_mirror("https://huggingface.co/a/b.onnx"),
                         "https://hf-mirror.com/a/b.onnx")

    def test_hf_mirror_passthrough(self):
        self.assertEqual(hf_mirror("https://hf-mirror.com/a/b.onnx"), "https://hf-mirror.com/a/b.onnx")
        self.assertEqual(hf_mirror("https://example.com/x"), "https://example.com/x")
        self.assertEqual(hf_mirror(""), "")

    def test_lessac_voice_urls_complete(self):
        urls = tts_voice_urls("en_US-lessac-medium")
        self.assertEqual(len(urls), 2)
        self.assertTrue(urls[0][1].endswith(".onnx"))
        self.assertTrue(urls[1][1].endswith(".onnx.json"))
        self.assertTrue(all("hf-mirror.com" in u for u, _ in urls))

    def test_amy_voice_urls_complete(self):
        urls = tts_voice_urls("en_US-amy-medium")
        self.assertEqual(len(urls), 2)
        self.assertTrue(urls[1][1].endswith(".onnx.json"))

    def test_all_tts_models_have_json_url(self):
        for m in MODELS:
            if m.get("kind") == "tts" and m.get("file_url"):
                self.assertTrue(m.get("json_url") or m["file_url"].endswith(".onnx"),
                                f"{m['id']} 缺 json_url")

    def test_non_tts_empty(self):
        self.assertEqual(tts_voice_urls("whisper-small"), [])
        self.assertEqual(tts_voice_urls("no-such-id"), [])


if __name__ == "__main__":
    unittest.main()