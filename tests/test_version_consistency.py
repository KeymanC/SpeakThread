# -*- coding: utf-8 -*-
"""FIX-R3-07/08：版本号单一来源；/api/models/download/status 废弃 → 410 GONE。"""
import json
import os
import re
import shutil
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
import users as users_mod                    # noqa: E402
from version import APP_VERSION              # noqa: E402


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


class VersionConsistencyTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        users_mod.USERS_DIR.mkdir(parents=True, exist_ok=True)
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "R5版本一致性测试"})
        assert ca == 200, ra
        cls.uid, cls.token = ra["id"], ra["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            reg["users"] = [u for u in reg["users"] if u.get("id") != cls.uid]
            users_mod.save_registry(reg)
        d = users_mod.USERS_DIR / cls.uid
        if d.exists():
            shutil.rmtree(d)

    def test_1_health_export_index_same_version(self):
        self.assertRegex(APP_VERSION, r"^\d+\.\d+\.\d+$")
        h, _ = _req(self.base, "GET", "/api/health")
        self.assertEqual(h["version"], APP_VERSION)
        ex, _ = _req(self.base, "GET", "/api/export", token=self.token)
        self.assertEqual(ex["app"], APP_VERSION)
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn(f"v{APP_VERSION}", html)
        # 不允许残留旧版本字面量
        self.assertNotIn("v0.8.10", html)
        self.assertNotIn('"app": "1.0.0"', (ROOT / "backend" / "api" / "routes_get.py").read_text(encoding="utf-8"))

    def test_2_no_new_hardcoded_version_in_backend(self):
        for rel in ("backend/api/routes_get.py", "backend/api/routes_post.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r'APP_VERSION\s*=\s*"', src), rel)

    def test_3_download_status_gone(self):
        j, c = _req(self.base, "GET", "/api/models/download/status")
        self.assertEqual(c, 410, j)
        self.assertEqual(j.get("code"), "GONE")


if __name__ == "__main__":
    unittest.main()
