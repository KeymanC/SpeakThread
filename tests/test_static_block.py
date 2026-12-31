# -*- coding: utf-8 -*-
"""FIX-13 契约测试：静态托管黑名单——敏感目录/点段/后缀一律拒绝，公开资源放行。

运行： runtime\\python\\python.exe tests\\test_static_block.py
（进程内起真实 ThreadingHTTPServer，按文档 2.11 验收表逐条核对状态码）
"""
import sys
import threading
import unittest
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from server import Server, Handler   # noqa: E402


def _get(base, path, raw_path=None):
    """raw_path 优先（测编码穿越时不被 urllib 规范化干扰）。"""
    url = base + (raw_path or path)
    req = urllib.request.Request(url, method="GET")
    try:
        r = urllib.request.urlopen(req)
        return r.status, r.read()[:64]
    except urllib.error.HTTPError as e:
        return e.code, b""


class StaticBlockTest(unittest.TestCase):
    server = None
    base = None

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

    # ---- 必须全部拒绝（403/404/400）----
    def test_01_dot_paths_blocked(self):
        for p in ("/.git/HEAD", "/.git/config", "/.gitignore"):
            code, _ = _get(self.base, p)
            self.assertIn(code, (403, 404), f"{p} 应拒绝，实际 {code}")

    def test_02_sensitive_dirs_blocked(self):
        for p in ("/env/manifest.json", "/env/setup.ps1", "/tests/grammar_golden.jsonl",
                  "/backend/server.py", "/models/x.gguf", "/docs/readme.md", "/tools/x.bat"):
            code, _ = _get(self.base, p)
            self.assertIn(code, (403, 404), f"{p} 应拒绝，实际 {code}")

    def test_03_private_data_blocked(self):
        for p in ("/data/users/users.json", "/data/users/u_default/progress.json",
                  "/data/courses.json.bak", "/data/notes.json"):
            code, _ = _get(self.base, p)
            self.assertIn(code, (403, 404), f"{p} 应拒绝，实际 {code}")

    def test_04_traversal_blocked(self):
        # 字面 ../ 穿越
        code, _ = _get(self.base, "", raw_path="/../backend/server.py")
        self.assertIn(code, (400, 403, 404), f"../ 穿越应拒绝，实际 {code}")
        # %2e%2e 编码穿越
        code, _ = _get(self.base, "", raw_path="/%2e%2e/backend/server.py")
        self.assertIn(code, (400, 403, 404), f"%2e%2e 穿越应拒绝，实际 {code}")
        # 绝对路径外泄（Windows 盘符）
        code, _ = _get(self.base, "", raw_path="/C:/Windows/win.ini")
        self.assertIn(code, (400, 403, 404), f"盘符穿越应拒绝，实际 {code}")

    # ---- 公开资源必须 200 ----
    def test_05_public_data_allowed(self):
        for p in ("/data/courses.json", "/data/vocab.json", "/data/listening.json",
                  "/data/daily_sentences.json"):
            code, body = _get(self.base, p)
            self.assertEqual(code, 200, f"{p} 应放行，实际 {code}")
            self.assertTrue(body.startswith(b"{"), f"{p} 内容应为 JSON")

    def test_06_page_assets_allowed(self):
        for p in ("/index.html", "/css/theme.css", "/js/main.js"):
            code, _ = _get(self.base, p)
            self.assertEqual(code, 200, f"{p} 应放行，实际 {code}")


if __name__ == "__main__":
    unittest.main()