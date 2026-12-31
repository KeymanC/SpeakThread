# -*- coding: utf-8 -*-
"""FIX-R3-03/06：错题本 POST /api/mistakes 返回 id；POST /api/mistakes/delete 删除；
重练答错 score 封顶 60。"""
import json
import os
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


class MistakesRound5Test(unittest.TestCase):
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
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "R5错题本测试"})
        assert ca == 200, ra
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

    def test_1_post_returns_id_and_retry_caps_score(self):
        j, c = _req(self.base, "POST", "/api/mistakes",
                    {"orig": "She go to school.", "fixed": "She goes to school.",
                     "why": "主语是第三人称单数，动词加 -s", "kind": "sentence"}, token=self.token)
        self.assertEqual(c, 200, j)
        self.assertTrue(j.get("ok"))
        self.assertTrue(str(j.get("id") or "").startswith("m_"))
        mid = j["id"]
        # 答错但高度相似 → correct=false 且 score ≤ 60（不再出现「错但 94 分」）
        r, c2 = _req(self.base, "POST", "/api/mistakes/retry",
                     {"id": mid, "answer": "She go to school."}, token=self.token)
        self.assertEqual(c2, 200, r)
        self.assertFalse(r["correct"])
        self.assertLessEqual(r["score"], 60)
        # 答对 → 100
        r2, _ = _req(self.base, "POST", "/api/mistakes/retry",
                     {"id": mid, "answer": "She goes to school."}, token=self.token)
        self.assertTrue(r2["correct"])
        self.assertEqual(r2["score"], 100)

    def test_2_delete_by_id(self):
        j, _ = _req(self.base, "POST", "/api/mistakes",
                    {"orig": "He go home.", "fixed": "He goes home."}, token=self.token)
        mid = j["id"]
        d, c = _req(self.base, "POST", "/api/mistakes/delete", {"id": mid}, token=self.token)
        self.assertEqual(c, 200, d)
        self.assertEqual(d.get("removed"), mid)
        g, _ = _req(self.base, "GET", "/api/mistakes", token=self.token)
        self.assertFalse(any(x.get("id") == mid for x in (g.get("items") or [])))
        # 重复删除 → 404
        d2, c2 = _req(self.base, "POST", "/api/mistakes/delete", {"id": mid}, token=self.token)
        self.assertEqual(c2, 404)
        # 缺 id → 400
        d3, c3 = _req(self.base, "POST", "/api/mistakes/delete", {}, token=self.token)
        self.assertEqual(c3, 400)

    def test_3_delete_requires_auth(self):
        d, c = _req(self.base, "POST", "/api/mistakes/delete", {"id": "m_x"})
        self.assertEqual(c, 401, d)


if __name__ == "__main__":
    unittest.main()
