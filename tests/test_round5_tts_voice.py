# -*- coding: utf-8 -*-
"""FIX-R3-05：未安装音色 → 400 VOICE_NOT_INSTALLED（不再 500 TTS_FAILED）。"""
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from server import Server, Handler           # noqa: E402
import models as models_mod                  # noqa: E402


def _post(base, path, body):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class TtsVoiceTest(unittest.TestCase):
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

    def test_uninstalled_voice_returns_400(self):
        # 找一个确实未安装的已知音色（不依赖本机是否装了 alan）
        missing = next((v for v in models_mod.TTS_VOICE_FILES if not models_mod.find_tts_voice(v)), None)
        if missing is None:
            self.skipTest("本机所有音色均已安装，无法构造未安装场景")
        j, c = _post(self.base, "/api/tts/speak", {"text": "Hello there", "voice": missing})
        self.assertEqual(c, 400, j)
        self.assertEqual(j.get("code"), "VOICE_NOT_INSTALLED")
        self.assertEqual(j.get("field"), "voice")
        self.assertEqual(j.get("voice"), missing)
        self.assertIsInstance(j.get("installed"), list)
        # 错误信息面向用户：说明怎么修
        self.assertIn("安装", j.get("error", ""))

    def test_installed_voice_not_rejected_with_400(self):
        installed = next((v for v in models_mod.TTS_VOICE_FILES if models_mod.find_tts_voice(v)), None)
        if installed is None:
            self.skipTest("本机无已安装音色")
        req = urllib.request.Request(self.base + "/api/tts/speak",
                                     data=json.dumps({"text": "Hi", "voice": installed}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            resp = urllib.request.urlopen(req)
            raw = resp.read()
            self.assertEqual(resp.status, 200)
            # 成功时返回音频字节（WAV/MP3），不是 VOICE_NOT_INSTALLED JSON
            self.assertFalse(raw.lstrip().startswith(b"{"), raw[:60])
        except urllib.error.HTTPError as e:
            j = json.loads(e.read())
            self.assertNotEqual(j.get("code"), "VOICE_NOT_INSTALLED", (e.code, j))


if __name__ == "__main__":
    unittest.main()
