# -*- coding: utf-8 -*-
"""FIX-R9-WP2（P0-2）：/api/quiz/attempts 纳入私有接口——鉴权回归测试。

背景：评审实测（无 X-User-Token）抽查 7 个私有接口全部 401，唯独
GET/POST /api/quiz/attempts 返回 200 并读写 data/users/u_default/quiz_attempts.json。
修复：handler.py PRIVATE_API_PREFIXES 追加该前缀；js/core/auth.js 同口径同步
（未登录时不发请求，避免 401 噪音）。

用例（文档 §2.2.3）：
  1) test_quiz_get_requires_login       无 token GET → 401 NOT_LOGIN
  2) test_quiz_post_requires_login      无 token 合法 body POST → 401，且不落盘
  3) test_quiz_post_bad_token           X-User-Token: deadbeef → 401
  4) test_quiz_user_isolation           用户 A 提交 1 条 → A 的 total=1，B 的 total=0
  5) test_private_prefix_contains_quiz  源码级钉死后端前缀
  6) test_frontend_private_prefix_parity 前端 auth.js 与后端前缀完全一致
运行：runtime\\python\\python.exe -m pytest tests\\test_quiz_auth_r9.py -q
"""
import json
import os
import re
import sys
import threading
import unittest
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from server import Server, Handler   # noqa: E402
import handler as handler_mod        # noqa: E402
import users as users_mod            # noqa: E402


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


class QuizAuthTest(unittest.TestCase):
    server = None
    base = None
    uid_a = None
    token_a = None
    uid_b = None
    token_b = None
    course_id = None

    @classmethod
    def setUpClass(cls):
        # 挑一门有 quiz 的课（conftest 已把 courses.json 拷进临时 DATA_DIR）
        courses = json.loads((users_mod.DATA_DIR / "courses.json").read_text(encoding="utf-8"))
        lst = courses if isinstance(courses, list) else courses.get("courses")
        cls.course_id = next(c["id"] for c in lst
                             if isinstance(c, dict) and (c.get("lessons") or [])
                             and (c["lessons"][0].get("quiz") or []))
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "鉴权测试A"})
        assert ca == 200, f"创建测试用户 A 失败：{ra}"
        cls.uid_a, cls.token_a = ra["id"], ra["token"]
        rb, cb = _req(cls.base, "POST", "/api/users", {"name": "鉴权测试B"})
        assert cb == 200, f"创建测试用户 B 失败：{rb}"
        cls.uid_b, cls.token_b = rb["id"], rb["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _body(self):
        return {"courseId": self.course_id, "lessonIdx": 0,
                "answers": [{"qIndex": 0, "choice": 0}]}

    def test_quiz_get_requires_login(self):
        j, c = _req(self.base, "GET", "/api/quiz/attempts")
        self.assertEqual(c, 401)
        self.assertEqual(j.get("code"), "NOT_LOGIN")

    def test_quiz_post_requires_login(self):
        # 先记下默认用户目录现状（不应被匿名请求新建/改动）
        default_dir = users_mod.USERS_DIR / users_mod.DEFAULT_UID
        before = default_dir / "quiz_attempts.json"
        had_before = before.exists()
        j, c = _req(self.base, "POST", "/api/quiz/attempts", self._body())
        self.assertEqual(c, 401)
        self.assertEqual(j.get("code"), "NOT_LOGIN")
        # 匿名 POST 不得落盘到默认用户
        if had_before:
            self.assertTrue(before.exists())
        else:
            self.assertFalse(before.exists(), "匿名 POST 写了 u_default/quiz_attempts.json（P0-2 回归）")

    def test_quiz_post_bad_token(self):
        j, c = _req(self.base, "POST", "/api/quiz/attempts", self._body(), token="deadbeef")
        self.assertEqual(c, 401)
        self.assertEqual(j.get("code"), "NOT_LOGIN")

    def test_quiz_user_isolation(self):
        j, c = _req(self.base, "POST", "/api/quiz/attempts", self._body(), token=self.token_a)
        self.assertEqual(c, 200, j)
        self.assertTrue(j.get("ok"))
        ja, _ = _req(self.base, "GET", "/api/quiz/attempts", token=self.token_a)
        attempts_a = ja.get("attempts") or []
        self.assertGreaterEqual(len(attempts_a), 1)
        jb, _ = _req(self.base, "GET", "/api/quiz/attempts", token=self.token_b)
        self.assertEqual(len(jb.get("attempts") or []), 0, "用户 B 不应看到 A 的成绩")

    def test_private_prefix_contains_quiz(self):
        self.assertIn("/api/quiz/attempts", handler_mod.PRIVATE_API_PREFIXES)

    def test_frontend_private_prefix_parity(self):
        """js/core/auth.js 的 PRIVATE_API_PREFIXES 与后端完全一致（R9 起要求完全一致）。"""
        src = (ROOT / "js" / "core" / "auth.js").read_text(encoding="utf-8")
        m = re.search(r"const PRIVATE_API_PREFIXES = \[(.*?)\];", src, re.S)
        self.assertIsNotNone(m, "auth.js 里找不到 PRIVATE_API_PREFIXES 数组")
        fe = set(re.findall(r"'([^']+)'", m.group(1)))
        be = set(handler_mod.PRIVATE_API_PREFIXES)
        self.assertEqual(fe, be, f"前后端私有前缀不一致：前端多 {fe - be}，后端多 {be - fe}")


if __name__ == "__main__":
    unittest.main(verbosity=2)