# -*- coding: utf-8 -*-
"""FIX-20 契约测试：清空口径对齐——scope=all 必须清错题本+自定义场景；
mistakes/custom 单项可清；未知 scope 400。

运行： runtime\\python\\python.exe tests\\test_fix20_reset.py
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


def _post(base, path, body, token=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          **({"X-User-Token": token} if token else {})})
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class Fix20ResetTest(unittest.TestCase):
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
            cls.base + "/api/users", data=json.dumps({"name": "FIX20清空测试"}).encode(),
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

    def _seed(self):
        """造一条错题 + 一个自定义场景"""
        d, code = _post(self.base, "/api/mistakes",
                        {"orig": "he go home", "fixed": "he goes home"}, self.token)
        self.assertEqual(code, 200)
        d, code = _post(self.base, "/api/custom/scene",
                        {"id": "fix20_scene", "name": "FIX20场景", "emoji": "🧪",
                         "desc": "测试场景", "opener": "Hello!", "prompt": "You are a coach."},
                        self.token)
        self.assertEqual(code, 200)

    def test_01_all_clears_mistakes_and_custom(self):
        """验收：scope=all 后错题本=0 条、自定义场景=0 个（旧实现只清三项）"""
        self._seed()
        m, code = _get(self.base, "/api/mistakes", self.token)
        self.assertGreater(m["total"], 0)
        r, code = _post(self.base, "/api/data/reset", {"confirm": "清空", "scope": "all"}, self.token)
        self.assertEqual(code, 200)
        self.assertTrue(r["ok"])
        m, code = _get(self.base, "/api/mistakes", self.token)
        self.assertEqual(code, 200)
        self.assertEqual(m["total"], 0, "scope=all 必须清错题本")
        x, code = _get(self.base, "/api/custom/scene", self.token)
        self.assertEqual(code, 200)
        self.assertEqual(len(x.get("items") or []), 0, "scope=all 必须清自定义场景")

    def test_02_mistakes_only(self):
        """scope=mistakes 只清错题本，自定义场景保留"""
        self._seed()
        r, code = _post(self.base, "/api/data/reset", {"confirm": "清空", "scope": "mistakes"}, self.token)
        self.assertEqual(code, 200)
        m, code = _get(self.base, "/api/mistakes", self.token)
        self.assertEqual(m["total"], 0)
        x, code = _get(self.base, "/api/custom/scene", self.token)
        self.assertGreaterEqual(len(x.get("items") or []), 1, "mistakes 单项不应动自定义场景")

    def test_03_custom_only(self):
        """scope=custom 只清自定义场景，错题本保留"""
        self._seed()
        r, code = _post(self.base, "/api/data/reset", {"confirm": "清空", "scope": "custom"}, self.token)
        self.assertEqual(code, 200)
        x, code = _get(self.base, "/api/custom/scene", self.token)
        self.assertEqual(len(x.get("items") or []), 0)
        m, code = _get(self.base, "/api/mistakes", self.token)
        self.assertGreater(m["total"], 0, "custom 单项不应动错题本")

    def test_04_unknown_scope_400(self):
        body, code = _post(self.base, "/api/data/reset", {"confirm": "清空", "scope": "everything"}, self.token)
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "INVALID_FIELD")

    def test_05_no_confirm_400(self):
        body, code = _post(self.base, "/api/data/reset", {"scope": "all"}, self.token)
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "INVALID_FIELD")


if __name__ == "__main__":
    unittest.main(verbosity=2)