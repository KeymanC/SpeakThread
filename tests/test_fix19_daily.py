# -*- coding: utf-8 -*-
"""FIX-19 契约测试：/api/daily 真实日期校验 400 + send_error 不透传 5xx 异常串。

运行： runtime\\python\\python.exe tests\\test_fix19_daily.py
"""
import json
import os
import sys
import threading
import unittest
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from server import Server, Handler          # noqa: E402
import users as users_mod                    # noqa: E402


def _get(base, path, token=None):
    req = urllib.request.Request(base + path,
                                 headers={"X-User-Token": token} if token else {})
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class Fix19DailyTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        t = threading.Thread(target=cls.server.serve_forever, daemon=True)
        t.start()
        rec = json.loads(urllib.request.urlopen(urllib.request.Request(
            cls.base + "/api/users", data=json.dumps({"name": "FIX19日期测试"}).encode(),
            headers={"Content-Type": "application/json"})).read())
        cls.uid, cls.token = rec["id"], rec["token"]

    @classmethod
    def tearDownClass(cls):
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

    def test_01_fake_date_400(self):
        """验收：2026-99-99 → 400 INVALID_FIELD（不再 500 透传 ValueError 串）"""
        body, code = _get(self.base, "/api/daily?date=2026-99-99", self.token)
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "INVALID_FIELD")
        self.assertEqual(body.get("field"), "date")
        self.assertNotIn("month must be", body.get("error", ""))
        self.assertNotIn("ValueError", body.get("error", ""))

    def test_02_impossible_date_400(self):
        """2026-02-30 这类格式合法但日期不存在的假日期同样 400"""
        body, code = _get(self.base, "/api/daily?date=2026-02-30", self.token)
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "INVALID_FIELD")

    def test_03_valid_date_200(self):
        body, code = _get(self.base, "/api/daily?date=2026-06-15", self.token)
        self.assertEqual(code, 200)
        self.assertEqual(body.get("date"), "2026-06-15")

    def test_04_bad_format_400(self):
        body, code = _get(self.base, "/api/daily?date=abc", self.token)
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "INVALID_FIELD")

    def test_05_send_error_5xx_sanitized(self):
        """send_error 对 5xx 不透传原生异常串（仅日志），客户端拿通用文案"""
        h = Handler.__new__(Handler)
        h._resp_started = False
        sent = {}
        h.send_json = lambda payload, status: sent.update(payload=payload, status=status)
        h.send_error(ValueError("month must be in 1..12"), 500, "INTERNAL")
        self.assertEqual(sent.get("status"), 500)
        self.assertEqual(sent["payload"].get("code"), "INTERNAL")
        self.assertNotIn("month must be", sent["payload"].get("error", ""))

    def test_05b_send_error_4xx_keeps_message(self):
        """4xx 非 ApiError 仍透传消息（既有契约不变）"""
        h = Handler.__new__(Handler)
        h._resp_started = False
        sent = {}
        h.send_json = lambda payload, status: sent.update(payload=payload, status=status)
        h.send_error(ValueError("bad input"), 400, "BAD")
        self.assertEqual(sent.get("status"), 400)
        self.assertEqual(sent["payload"].get("error"), "bad input")


if __name__ == "__main__":
    unittest.main(verbosity=2)