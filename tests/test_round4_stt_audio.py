# -*- coding: utf-8 -*-
"""round4 契约测试：FIX-R2-09 STT 音频入参校验 + 异常脱敏。

运行： runtime\\python\\python.exe tests\\test_round4_stt_audio.py
（进程内起真实 Server + 临时测试用户；本地推理路径 patch routes_post.get_whisper，
 不加载真实 whisper 模型）
"""
import base64
import json
import os
import sys
import threading
import types
import unittest
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from server import Server, Handler          # noqa: E402
import users as users_mod                    # noqa: E402
from api import routes_post                   # noqa: E402


def _post(base, path, body, token=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          **({"X-User-Token": token} if token else {})})
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class SttAudioTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None
    _real_get_whisper = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        t = threading.Thread(target=cls.server.serve_forever, daemon=True)
        t.start()
        rec = json.loads(urllib.request.urlopen(urllib.request.Request(
            cls.base + "/api/users", data=json.dumps({"name": "R4 STT入参测试"}).encode(),
            headers={"Content-Type": "application/json"})).read())
        cls.uid, cls.token = rec["id"], rec["token"]
        cls._real_get_whisper = routes_post.get_whisper

    @classmethod
    def tearDownClass(cls):
        routes_post.get_whisper = cls._real_get_whisper
        cls.server.shutdown()
        cls.server.server_close()
        reg_file = users_mod.REGISTRY_FILE
        reg = json.loads(reg_file.read_text(encoding="utf-8"))
        reg["users"] = [u for u in reg["users"] if u.get("id") != cls.uid]
        users_mod.save_registry(reg)
        import shutil
        d = users_mod.USERS_DIR / cls.uid
        if d.exists():
            shutil.rmtree(d)

    def _transcribe(self, audio_b64, fmt="wav"):
        return _post(self.base, "/api/stt/transcribe", {"audio": audio_b64, "format": fmt}, self.token)

    def test_01_bad_base64_400(self):
        """'@@@' 严格解码失败 → 400 INVALID_FIELD（原宽松解码成空字节 → ffmpeg 炸 → 500）"""
        d, code = self._transcribe("@@@", "wav")
        self.assertEqual(code, 400)
        self.assertEqual(d["code"], "INVALID_FIELD")
        self.assertEqual(d["field"], "audio")

    def test_02_too_short_400(self):
        """合法 base64 但只有 3 字节 → 400（空/残缺录音不进推理）"""
        d, code = self._transcribe(base64.b64encode(b"abc").decode(), "wav")
        self.assertEqual(code, 400)
        self.assertEqual(d["code"], "INVALID_FIELD")
        self.assertEqual(d["field"], "audio")

    def test_03_magic_mismatch_400(self):
        """OggS 魔数数据声明 format=wav → 400 field=format（声明与实际不符）"""
        d, code = self._transcribe(base64.b64encode(b"OggS" + b"\0" * 100).decode(), "wav")
        self.assertEqual(code, 400)
        self.assertEqual(d["code"], "INVALID_FIELD")
        self.assertEqual(d["field"], "format")

    def test_04_inference_error_sanitized(self):
        """推理异常 → 500 STT_FAILED，响应体不含本机临时路径/errno（细节只进服务端日志）"""
        def fake_get_whisper(_name=None):
            def boom(path, language=None, beam_size=None, vad_filter=None):
                raise RuntimeError(
                    "Invalid data found when processing input: "
                    r"C:\Users\x\AppData\Local\Temp\tmpabc.wav (Errno 2)")
            return types.SimpleNamespace(transcribe=boom)
        routes_post.get_whisper = fake_get_whisper
        try:
            d, code = self._transcribe(base64.b64encode(b"RIFF" + b"\0" * 60).decode(), "wav")
            self.assertEqual(code, 500)
            self.assertEqual(d["code"], "STT_FAILED")
            body = json.dumps(d, ensure_ascii=False)
            for leak in ("tmpabc", "Temp", "Errno", "AppData"):
                self.assertNotIn(leak, body)
        finally:
            routes_post.get_whisper = self._real_get_whisper

    def test_05_valid_riff_200(self):
        """合法 RIFF 头（≥44 字节）+ patch 推理返回段落 → 200 {"text": ...}（正常链路不变）"""
        def fake_get_whisper(_name=None):
            return types.SimpleNamespace(transcribe=lambda path, language=None, beam_size=None,
                                         vad_filter=None: (
                [types.SimpleNamespace(text=" hello "), types.SimpleNamespace(text="world")], {}))
        routes_post.get_whisper = fake_get_whisper
        try:
            d, code = self._transcribe(base64.b64encode(b"RIFF" + b"\0" * 60).decode(), "wav")
            self.assertEqual(code, 200)
            self.assertEqual(d["text"], "hello world")
        finally:
            routes_post.get_whisper = self._real_get_whisper


if __name__ == "__main__":
    unittest.main()