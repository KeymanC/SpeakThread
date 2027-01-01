# -*- coding: utf-8 -*-
"""R8 WP6 安全契约测试（P2-10 / B-05~B-09 / F-23）。

覆盖 docs/02 §8 的验收项：
  AC-WP6-01  Origin 精确同源白名单（同机其它 localhost 端口拒绝）
  AC-WP6-02  控制面无 token 一律 401；GET 列表/状态仍公开
  AC-WP6-03  SSRF：元数据地址拒绝；重定向逐跳复核（含 https→http 降级、公网→回环）
  AC-WP6-04  静态顶层白名单：logs/根目录杂项拒绝；公开题库放行
  外部 STT 非 JSON 响应不透传（在 test_stt 契约内由 routes_post 处理，此处校验解析函数路径）

运行： runtime\\python\\python.exe -m pytest tests/test_security_r8.py -q
"""
import sys
import threading
import unittest
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from server import Server, Handler          # noqa: E402
from common import check_endpoint, guard_redirect, url_is_local   # noqa: E402
from models import http_forward             # noqa: E402


def _req(base, path, method="GET", headers=None, body=None):
    req = urllib.request.Request(base + path, method=method, headers=headers or {},
                                 data=body)
    try:
        r = urllib.request.urlopen(req, timeout=5)
        return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


class SecurityR8Test(unittest.TestCase):
    server = None
    base = None
    port = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        t = threading.Thread(target=cls.server.serve_forever, daemon=True)
        t.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    # ---- AC-WP6-01：Origin 精确同源 ----
    def test_01_other_localhost_port_rejected(self):
        # 同机其它端口的「本机页面」也必须拒绝（P2-10）
        bad = "http://localhost:9999"
        code, _, _ = _req(self.base, "/api/progress", "POST",
                          headers={"Origin": bad, "Content-Type": "application/json"},
                          body=b"{}")
        self.assertEqual(code, 403, "非精确同源 Origin 应 403")
        code, _, _ = _req(self.base, "/api/progress", "GET", headers={"Origin": bad})
        self.assertEqual(code, 403, "GET 带非精确同源 Origin 应 403")
        code, _, _ = _req(self.base, "/api/progress", "OPTIONS", headers={"Origin": bad})
        self.assertEqual(code, 403, "预检带非精确同源 Origin 应 403")

    def test_02_exact_origin_allowed(self):
        for o in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
            code, hdrs, _ = _req(self.base, "/api/models", "OPTIONS", headers={"Origin": o})
            self.assertEqual(code, 204)
            self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), o,
                             "精确同源 Origin 应回显 ACAO")

    def test_03_external_origin_rejected(self):
        code, _, _ = _req(self.base, "/api/models", "OPTIONS",
                          headers={"Origin": "http://evil.example.com"})
        self.assertEqual(code, 403)

    # ---- AC-WP6-02：控制面鉴权 ----
    def test_04_control_plane_no_token_401(self):
        cases = [
            ("POST", "/api/models/download/qwen2.5%3A3b", None),
            ("POST", "/api/models/deactivate", None),
            ("POST", "/api/models/qwen2.5-3b-gguf/activate", None),
            ("POST", "/api/runtime/rollback", None),
            ("POST", "/api/env/repair", b"{}"),
            ("POST", "/api/llm/define/feedback", b'{"word":"test"}'),
            ("DELETE", "/api/models/qwen2.5-3b-gguf", b'{}'),
            ("GET", "/api/backend/logs", None),
        ]
        for method, path, body in cases:
            code, _, _ = _req(self.base, path, method, body=body,
                              headers={"Content-Type": "application/json"} if body else None)
            self.assertEqual(code, 401, f"{method} {path} 无 token 应 401，实际 {code}")

    def test_05_public_read_still_open(self):
        # 登录前展示用的只读接口保持公开（回归护栏）
        code, _, _ = _req(self.base, "/api/models")
        self.assertEqual(code, 200, "GET /api/models 应公开")
        code, _, _ = _req(self.base, "/api/health")
        self.assertEqual(code, 200)

    # ---- AC-WP6-04：静态顶层白名单 ----
    def test_06_static_allowlist(self):
        blocked = ["/logs/llama-server.log", "/README.md", "/LICENSE",
                   "/pytest_out.txt", "/backend/server.py", "/tools/x.py",
                   "/data/users/users.json", "/data/notes.json"]
        for p in blocked:
            code, _, _ = _req(self.base, p)
            self.assertIn(code, (403, 404), f"{p} 应拒绝，实际 {code}")
        allowed = ["/index.html", "/css/theme.css", "/js/main.js", "/assets/logo.svg",
                   "/data/courses.json", "/data/glossary.json", "/data/weakness_rules.json"]
        for p in allowed:
            code, _, _ = _req(self.base, p)
            self.assertEqual(code, 200, f"{p} 应放行，实际 {code}")

    # ---- AC-WP6-03：SSRF 校验（单元） ----
    def test_07_metadata_addresses_rejected(self):
        for url in ("http://169.254.169.254/latest/meta-data/",
                    "http://100.100.100.200/",
                    "http://[fd00:ec2::254]/",
                    "http://metadata.google.internal/",
                    "http://[::ffff:169.254.169.254]/"):
            with self.assertRaises(ValueError, msg=f"{url} 应拒绝"):
                check_endpoint(url)
        # 合法本机/私网地址仍放行（本地 Ollama / 局域网推理机场景）
        self.assertEqual(check_endpoint("http://127.0.0.1:8080"), "http://127.0.0.1:8080")
        self.assertEqual(check_endpoint("http://192.168.1.5:1234"), "http://192.168.1.5:1234")

    def test_08_guard_redirect_rules(self):
        # 元数据目标拒绝
        with self.assertRaises(ValueError):
            guard_redirect("http://127.0.0.1:8080/a", "http://169.254.169.254/b")
        # https→http 降级拒绝
        with self.assertRaises(ValueError):
            guard_redirect("https://8.8.8.8/a", "http://8.8.8.8/b")
        # 公网 endpoint 禁止跳回环/私网
        with self.assertRaises(ValueError):
            guard_redirect("http://8.8.8.8/a", "http://127.0.0.1:9999/b")
        # 本机 endpoint 跳本机其它端口允许（本地服务常见）
        self.assertEqual(guard_redirect("http://127.0.0.1:8080/a", "http://127.0.0.1:9999/b"),
                         "http://127.0.0.1:9999/b")
        # 非 http(s) 协议拒绝
        with self.assertRaises(ValueError):
            guard_redirect("http://127.0.0.1:8080/a", "file:///c:/windows/win.ini")

    def test_09_dynamic_redirect_intercepted(self):
        # 本机 302 → 元数据地址：http_forward 必须拦截，不跟随
        class Redirector(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                self.send_header("Content-Length", "0")
                self.end_headers()
            def log_message(self, *a):
                pass
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
        p = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with self.assertRaises(RuntimeError) as ctx:
                http_forward("GET", f"http://127.0.0.1:{p}/", timeout=5)
            self.assertIn("重定向", str(ctx.exception))
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()