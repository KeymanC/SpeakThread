# -*- coding: utf-8 -*-
"""回归测试：handler.py 传输壳三处缺陷（2027-01 bug 排查，范围 handler.py）。

1) send_error 签名冲突（严重）：http.server 内部以位置参数
   send_error(HTTPStatus.X, "msg") 调用本方法（不支持的方法 / 畸形请求行 /
   超长请求行 / 头部过多等）。旧实现把 "msg" 当作 status →
   `status >= 500` 对 str 比较抛 TypeError → 工作线程死亡、不发任何响应、
   连接直接断开。修法：首参为 int 时转换为 ApiError 契约。
2) DELETE 畸形/超限 Content-Length（严重）：旧实现静默按空 body 继续，
   未读的请求体残字节留在 rfile 里，污染同一条 keep-alive 连接的下一个
   请求帧（协议错乱）。修法：与 POST/PATCH 同口径 400 + 关闭连接。
3) _origin_allowed 畸形端口（建议级）：Origin: http://localhost:abc 使
   urlparse().port 抛 ValueError，逃出 guard → do_GET 兜底 500；
   应为 403 FORBIDDEN_ORIGIN。修法：port 访问纳入 try。

进程内起真实 Server（同 test_api_contracts.py 口径）；DATA_DIR 由
tests/conftest.py 会话级隔离，不触碰真实 data/。
"""
import json
import os
import socket
import sys
import threading
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

import pytest

from server import Server, Handler


@pytest.fixture(scope="module")
def srv():
    server = Server(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", server.server_address[1]
    server.shutdown()
    server.server_close()


def _raw(port, payload):
    """裸 socket 发一段字节流，读到服务器关闭为止（请求自带 Connection: close）。"""
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(payload)
    chunks = []
    try:
        while True:
            b = s.recv(65536)
            if not b:
                break
            chunks.append(b)
    except (ConnectionResetError, TimeoutError, OSError):
        pass
    s.close()
    return b"".join(chunks)


def _json_body(resp):
    assert b"\r\n\r\n" in resp, f"无完整响应头：{resp[:120]!r}"
    return json.loads(resp.split(b"\r\n\r\n", 1)[1].decode("utf-8"))


# ---------- 1) send_error 兼容基类位置调用 ----------

def test_unsupported_method_gets_json_501(srv):
    """不支持的方法（do_TRACE 未定义）→ 基类 send_error(501, msg) 位置调用。
    旧行为：TypeError → 无响应直接断连；新行为：501 + {error, code} JSON。"""
    _, port = srv
    resp = _raw(port, b"TRACE /api/health HTTP/1.1\r\n"
                      b"Host: 127.0.0.1\r\nConnection: close\r\n\r\n")
    assert resp.startswith(b"HTTP/1.1 501"), resp[:80]
    j = _json_body(resp)
    assert j.get("code") == "INVALID_REQUEST"
    assert j.get("error")


def test_bad_request_version_gets_400(srv):
    """畸形版本号（HTTP/abc）→ 基类 send_error(400, "Bad request version") 位置调用。
    旧行为：status 为 str → TypeError → 断连无响应；新行为：400 JSON 契约。"""
    _, port = srv
    resp = _raw(port, b"GET / HTTP/abc\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
    assert resp.startswith(b"HTTP/1.1 400"), resp[:80]
    j = _json_body(resp)
    assert j.get("code") == "INVALID_REQUEST"


def test_health_still_ok(srv):
    """守卫修复不得影响正常请求。"""
    base, _ = srv
    req = urllib.request.Request(base + "/api/health")
    with urllib.request.urlopen(req, timeout=5) as r:
        j = json.loads(r.read())
    assert j.get("ok") is True


# ---------- 2) DELETE 畸形/超限 Content-Length ----------

def test_delete_oversized_content_length_rejected(srv):
    """DELETE 带 Content-Length: 200000（> 64KB 上限）→ 400 INVALID_BODY，
    且不再按空 body 继续（旧行为会把残字节留在连接里污染下一请求帧）。"""
    _, port = srv
    resp = _raw(port, b"DELETE /api/users/u_nope HTTP/1.1\r\n"
                      b"Host: 127.0.0.1\r\nConnection: close\r\n"
                      b"Content-Length: 200000\r\n\r\n" + b"x" * 100)
    assert resp.startswith(b"HTTP/1.1 400"), resp[:80]
    assert _json_body(resp)["code"] == "INVALID_BODY"


def test_delete_negative_content_length_rejected(srv):
    _, port = srv
    resp = _raw(port, b"DELETE /api/users/u_nope HTTP/1.1\r\n"
                      b"Host: 127.0.0.1\r\nConnection: close\r\n"
                      b"Content-Length: -3\r\n\r\n")
    assert resp.startswith(b"HTTP/1.1 400"), resp[:80]
    assert _json_body(resp)["code"] == "INVALID_BODY"


def test_delete_normal_body_still_works(srv):
    """正常小 body 的 DELETE 路由不受影响（词不在复习表 → 404 NOT_FOUND）。
    /api/reviews 是私有接口：先建临时用户拿 token 再带 token 请求。"""
    base, _ = srv
    req = urllib.request.Request(base + "/api/users",
                                 data=json.dumps({"name": "守卫回归测试A"}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        u = json.loads(r.read())
    req2 = urllib.request.Request(base + "/api/reviews/no_such_word",
                                  headers={"X-User-Token": u["token"]}, method="DELETE")
    try:
        urllib.request.urlopen(req2, timeout=5)
        raised = None
    except urllib.error.HTTPError as e:
        raised = (e.code, json.loads(e.read()))
    assert raised is not None
    assert raised[0] == 404
    assert raised[1]["code"] == "NOT_FOUND"


# ---------- 3) Origin 畸形端口 → 403 而非 500 ----------

def test_malformed_origin_port_is_403(srv):
    """Origin: http://localhost:abc（端口非法）→ 应 403 FORBIDDEN_ORIGIN；
    旧行为：urlparse().port 抛 ValueError 逃过 guard → do_GET 兜底 500。"""
    base, _ = srv
    req = urllib.request.Request(base + "/api/health",
                                 headers={"Origin": "http://localhost:abc"})
    try:
        urllib.request.urlopen(req, timeout=5)
        pytest.fail("畸形 Origin 应被拒绝")
    except urllib.error.HTTPError as e:
        assert e.code == 403
        j = json.loads(e.read())
        assert j.get("code") == "FORBIDDEN_ORIGIN"


def test_same_origin_still_allowed(srv):
    """同源 Origin 正常放行（守卫收紧不得误伤）。"""
    base, port = srv
    req = urllib.request.Request(base + "/api/health",
                                 headers={"Origin": f"http://127.0.0.1:{port}"})
    with urllib.request.urlopen(req, timeout=5) as r:
        assert json.loads(r.read()).get("ok") is True