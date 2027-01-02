#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SpeakThread HTTP 传输壳（零依赖，仅标准库）
=============================================
阶段 B4（2026-12-30，docs/04-结构化模块化方案.md）：从 server.py **逐字迁出**——
本文件是「传输层」：
  · 本机准入护栏（Host 白名单防 DNS rebinding + Origin/Sec-Fetch-Site +
    Content-Type 强校验，FIX-08）
  · CORS 收紧（只回显本机来源）与安全响应头（CSP/nosniff 等）
  · MU-1 用户身份准入（X-User-Token → 线程级绑定）
  · 统一响应助手（send_json / send_bytes / send_error，{error, code} 契约）
  · GET / POST / DELETE 路由分发（路由表在 api/ 包，B1）
  · 静态文件托管（防路径穿越 + 黑名单 + O_NOFOLLOW + 64KB 分块发送）

server.py 是唯一入口（start.bat）：它先设置 HF_ENDPOINT 镜像再 import 本模块，
组装 Server 并启动。本模块也可被独立加载——下面的 setdefault 是幂等的，
作为「先 import 本模块而没走入口」情形的双保险。

红线：所有安全护栏的注释与逻辑逐字保留，本阶段只做「搬家」，不改任何语义。
"""

import json
import mimetypes
import os
import re
import shutil
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler
from pathlib import Path

# 国内直连 huggingface.co 会超时（实测 2026-12）：huggingface_hub 首次 import 时
# 读取该变量，必须在任何 hub 相关 import 之前设置（评审BUG-04 STT 下载走镜像）。
# 入口 server.py 已先设置同一行；setdefault 幂等，此处再兜一层。
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

# ---- FIX-05 拆包：同目录模块（按文件路径加载也能 import）----
_BACKEND_DIR = str(Path(__file__).resolve().parent)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from common import ROOT, ApiError  # noqa: F401  路径/锁/原子写/ApiError/参数解析
from users import uid_for_token, set_current  # noqa: F401  MU-1：token 解析/按用户数据路径
from api import routes_get, routes_delete, routes_post  # noqa: F401  B1 路由表


# R8 WP6（P2-10/B-13）：静态托管改为「顶层白名单」——只有前端真正依赖的目录放行，
# 其余（logs/、runtime/、backend/、tests/、docs/、tools/、env/、根目录杂项文件、
# 私有学习数据）一律拒绝。黑名单只作兜底（点段/备份后缀仍显式拒绝）。
STATIC_ALLOW_DIRS = {"assets", "css", "js"}          # 前端静态资源
STATIC_ALLOW_ROOT_FILES = {"index.html"}             # 单页入口
# data/ 整体不对外静态托管，只放行前端依赖的公开数据文件（须直接位于 data/ 下）；
# progress.json / reviews.json 等私有学习数据一律拒绝（含 courses.json.bak 等备份）
STATIC_DATA_PUBLIC = {"courses.json", "vocab.json", "listening.json", "daily_sentences.json",
                      "glossary.json", "weakness_rules.json", "numbers.json"}  # v0.7.25（N1）：数字读法专项题库
# 兜底拒绝的后缀（白名单目录内也不该出现的私有/可执行文件）
STATIC_BLOCK_SUFFIXES = {".gguf", ".bin", ".onnx", ".dll", ".exe", ".zip", ".log", ".py", ".pyc", ".wav", ".tmp", ".part",
                         ".md", ".ps1", ".bat", ".sh", ".jsonl", ".bak"}
# MU-1（2026-12-29 多用户隔离）：触及「当前用户私有数据」的接口前缀——
# 请求必须带有效 X-User-Token，否则统一 401 NOT_LOGIN（沿用 FIX-09 错误契约）。
# 公开接口（模型库列表/状态/TTS/STT/健康检查/共享题库/登录注册）不校验身份。
# R8 WP6（P2-10）：补 define/feedback 鉴权、后台日志/运行控制面按用户隔离。
PRIVATE_API_PREFIXES = ("/api/progress", "/api/reviews", "/api/chats",
                        "/api/mistakes", "/api/custom", "/api/export",
                        "/api/restore", "/api/data/", "/api/today-plan",
                        "/api/stats", "/api/whoami", "/api/lesson-runs",  # FEAT-01 课时记录按用户隔离
                        "/api/weakness",  # FEAT-02 弱点画像按用户隔离（派生数据，可重建）
                        "/api/grammar/feedback",  # FEAT-R3-04 纠错反馈按用户落盘
                        "/api/llm/define/feedback",  # R8 WP6：查词反馈按用户落盘，不再匿名可写
                        "/api/quiz/attempts",   # FIX-R9-WP2（P0-2）：小测成绩按用户落盘，须登录（原漏网 → 匿名读写 u_default）
                        # R12（v0.7.24）：学习状态/备份/自愈报告都触及用户私有数据，须登录
                        "/api/state", "/api/backups", "/api/recovery",
                        "/api/backend",   # R8 WP6：后台日志/运行状态按最小暴露原则要求登录
                        # 注：/api/models/download/* 的 GET（列表/状态/已废弃 410 端点）保持公开；
                        # 下载/取消/激活等写操作由下方 _CONTROL_PLANE_WRITE_RE 要求登录
                        "/api/runtime",  # R8 WP6：模型配置写操作/回滚要求登录（GET 只读同样要求）
                        "/api/env/repair")  # R8 WP6：环境修复是写操作，要求登录（/api/env/check 只读保持公开）
# R8 WP6（P2-10）：控制面「写操作」还需登录的模型管理路径（GET 列表/状态仍公开，
# 供登录前展示脱敏的安装状态；写副作用必须带有效 token）
_CONTROL_PLANE_WRITE_RE = re.compile(
    r"^/api/models/(?:download/[^/]+(?:/(?:cancel|stream|tasks))?|[^/]+(?:/(?:activate|deactivate))?)$")


def _static_blocked(file, root_real):
    """判断静态请求路径是否放行（R8 WP6：顶层白名单 + 兜底黑名单）。"""
    try:
        rel = file.relative_to(root_real)
    except ValueError:
        return True
    parts = rel.parts
    # 任何以 "." 开头的路径段一律拒绝（.git/HEAD、.gitignore、.env、.vscode…）
    if any(p.startswith(".") for p in parts):
        return True
    if not parts:
        return True
    if parts[0] == "data":
        # 只放行白名单公开数据文件（须直接位于 data/ 下，嵌套一律拒绝）
        return len(parts) != 2 or parts[1] not in STATIC_DATA_PUBLIC
    if len(parts) == 1:
        # 根目录只放行 index.html（README/LICENSE/临时产物等不对外）
        return parts[0] not in STATIC_ALLOW_ROOT_FILES
    # 其余只放行前端静态目录
    if parts[0] not in STATIC_ALLOW_DIRS:
        return True
    name = rel.name
    if ".bak" in name.lower():                # *.bak / *.bak-ui 等备份一律拒绝
        return True
    return Path(name).suffix.lower() in STATIC_BLOCK_SUFFIXES


# ------------------------------------------------------------------
# HTTP 处理器
# ------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # BE-02（pm-round3）：每连接 30s socket 超时——停摆客户端（不发数据）30s 内被断开。
    # （StreamRequestHandler.setup() 会按该值 connection.settimeout；空闲 keep-alive
    # 连接超时后由 process_one_request 静默关闭，不算错误。）
    timeout = 30
    # BE-01：本请求是否已开始发响应头（send_error 据此决定走 JSON 响应还是流内错误帧）
    _resp_started = False

    # ---------- 基础 ----------
    def log_message(self, fmt, *args):
        # 日志治理：只记录关键请求路径，过滤噪音（反复探测/OPTIONS）
        # 修复：畸形请求行时 parse_request 尚未给 self.path 赋值，直接访问会
        # AttributeError——send_error 回响应途中 log_request 崩掉、错误响应发不出去。
        path = getattr(self, "path", "") or ""
        if path.startswith("/api/") or path.endswith((".html", ".js", ".css", ".json")):
            print(f"[{time.strftime('%H:%M:%S')}] {self.address_string()} {fmt % args}")

    # HTTP 处理器没有 handle_one_request 可覆盖（BaseHTTPRequestHandler 只有
    # process_one_request），原来的重写方法根本不会生效；改为覆盖 process_one_request
    def process_one_request(self):
        self._resp_started = False   # BE-01：每请求复位（keep-alive 复用同一 Handler 实例）
        # 屏蔽浏览器提前关连接产生的噪音（ConnectionResetError / BrokenPipeError）
        # 以及空闲 keep-alive 到时的 socket 超时（BE-02，属正常断开不是错误）
        try:
            super().process_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError):
            self.close_connection = True

    def _server_port(self):
        addr = getattr(self.server, "server_address", None) or ("127.0.0.1", 8766)
        return addr[1]

    def _origin_allowed(self, origin):
        """R8 WP6（P2-10）：Origin 精确同源白名单——只允许本机 UI 的实际来源
        http://127.0.0.1:<本服务端口> / http://localhost:<本服务端口> / http://[::1]:<端口>。
        其它来源（包括同机其它 localhost 端口，如 http://localhost:9999）一律拒绝：
        同机任意网页/扩展都可能触达 8766，「本机」不等于「只允许我们的页面」。"""
        try:
            op = urllib.parse.urlparse(origin)
            port_ok = op.port == self._server_port()  # urlparse.port 对畸形端口（如 :abc）抛 ValueError
        except Exception:
            return False
        if op.scheme != "http":
            return False
        if (op.hostname or "") not in ("127.0.0.1", "localhost", "::1"):
            return False
        return port_ok   # 浏览器同源 Origin 必带端口；缺端口视为非法

    def _cors_headers(self):
        """CORS 收紧：只回显精确同源 Origin；其它来源不发头。
        前端与探针都跑在本服务同源上，不依赖 CORS 头；收紧后外部网页的 JS
        无法读取本机 API 响应（防恶意页面读学习数据 / 删模型 / 驱动本地 LLM）。
        修复：畸形请求行时 parse_request 尚未读头部，self.headers 不存在——
        send_error 回错误响应途中这里 AttributeError，错误响应发不出去。"""
        headers = getattr(self, "headers", None)
        origin = (headers.get("Origin") if headers else "") or ""
        if origin and self._origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    # FIX-08（BE-02）：本机请求准入——Host 白名单（防 DNS rebinding）+ Origin /
    # Sec-Fetch-Site 校验 +（可选）Content-Type 必须 application/json。
    # 本机 curl / 测试脚本（Host=127.0.0.1 且无 Origin）仍然放行。
    LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}

    def _host_only(self):
        h = (self.headers.get("Host") or "").strip().lower()
        if h.startswith("["):                       # [::1]:8766
            return h.split("]")[0] + "]"
        return h.rsplit(":", 1)[0] if ":" in h else h

    def _auth_gate(self, path, method="GET"):
        """MU-1：用户身份准入。私有接口无有效 X-User-Token → 401 NOT_LOGIN 并返回 False；
        有 token → 绑定当前线程用户（ThreadingHTTPServer 每请求一线程，set_current 线程内生效）。
        公开接口不校验身份；带了 token 也绑定（统计/日志口径统一）。
        R8 WP6（P2-10）：控制面写操作（模型下载/取消/删除/激活、runtime 写）也要求登录；
        GET 列表/状态保持公开（登录前展示脱敏安装状态）。"""
        token = self.headers.get("X-User-Token") or ""
        uid = uid_for_token(token)
        need_auth = any(path.startswith(p) for p in PRIVATE_API_PREFIXES)
        if not need_auth and method in ("POST", "DELETE", "PATCH") \
                and _CONTROL_PLANE_WRITE_RE.match(path):
            need_auth = True
        if need_auth:
            if not uid:
                self.send_json({"error": "未登录或用户不存在，请重新选择用户",
                                "code": "NOT_LOGIN"}, 401)
                return False
            set_current(uid)
        else:
            set_current(uid or None)   # None → current_uid() 回落 DEFAULT_UID
        return True

    def guard_local_request(self, require_json=False):
        if self._host_only() not in self.LOCAL_HOSTS:
            self.send_json({"error": "forbidden host", "code": "FORBIDDEN_HOST"}, 403)
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            # R8 WP6（P2-10）：精确同源白名单（同机其它 localhost 端口一律拒绝）
            if not self._origin_allowed(origin):
                self.send_json({"error": "forbidden origin", "code": "FORBIDDEN_ORIGIN"}, 403)
                return False
        elif (self.headers.get("Sec-Fetch-Site") or "") == "cross-site":
            self.send_json({"error": "forbidden cross-site request", "code": "FORBIDDEN_ORIGIN"}, 403)
            return False
        if require_json:
            ct = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ct != "application/json":
                self.send_json({"error": "Content-Type 必须为 application/json",
                                "code": "UNSUPPORTED_MEDIA_TYPE"}, 415)
                return False
        return True

    def _security_headers(self):
        """FIX-08 §8.3：安全响应头。style-src 'unsafe-inline' 是因为 app.js 仍有内联
        style="..."（showSessionSummary / notice 等）；M4 清理后去掉。"""
        self.send_header("Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")

    def _read_json_body(self, raw):
        """FIX-09：统一请求体解析——空 body / 非法 JSON / 非对象 → ApiError 契约错误。"""
        if not raw.strip():
            raise ApiError("INVALID_BODY", 400, "请求体为空")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ApiError("INVALID_JSON", 400, "请求体不是合法 JSON")
        if not isinstance(payload, dict):
            raise ApiError("INVALID_BODY", 400, "请求体须为 JSON 对象")
        return payload

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors_headers()
        self._security_headers()   # FIX-08 §8.3：API 响应也带 CSP 等安全头
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionResetError, BrokenPipeError):
            pass  # 浏览器提前关连接 → 静默处理

    def send_bytes(self, data, ctype, status=200, cache=None, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self._cors_headers()
        self._security_headers()   # FIX-08 §8.3
        # 静态文件传 cache="no-store"：防止浏览器按 Last-Modified 启发式缓存旧版 JS/CSS
        if cache:
            self.send_header("Cache-Control", cache)
        # FEAT-05 前置（FIX-05）：TTS 合成结果缓存命中标记 X-TTS-Cache: hit|miss
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionResetError, BrokenPipeError):
            pass  # 浏览器提前关连接 → 静默处理

    def send_response(self, code, message=None):
        # BE-01：标记「响应已开始」——SSE 等手工响应路径也会经过本方法
        self._resp_started = True
        super().send_response(code, message)

    def send_error(self, exc, status=500, code="INTERNAL"):
        """BE-01：统一错误出口——所有异常最终都走这里，响应恒为 {error, code} 契约。
        ApiError 自带 status/code/field；若响应已开始（如 SSE 流中出错），不能再发
        一份 HTTP 头，改为向流里推一条错误帧（推不动 → 静默）。
        兼容基类位置调用：http.server 内部（畸形请求行 / 不支持的方法 / 超长
        URL / 头部过多等）会以 send_error(HTTPStatus.X, "msg") 位置参数调用本方法，
        此时 status 收到的是字符串——不转换则下面 `status >= 500` 比较抛 TypeError，
        工作线程死亡、不发任何响应直接断连（浏览器/探测端只看到连接被 reset）。"""
        if isinstance(exc, int) and not isinstance(exc, BaseException):
            detail = status if isinstance(status, str) else ""
            exc = ApiError("INVALID_REQUEST", int(exc), detail or "请求无效")
            # 请求行解析失败时 request_version 仍是类默认 'HTTP/0.9'：基类
            # send_response_only / end_headers 会按它跳过状态行与头部 flush，
            # 结果只发一段裸 JSON body（非法 HTTP 响应）。强制 HTTP/1.1 + 关连接。
            self.request_version = "HTTP/1.1"
            self.close_connection = True
        if isinstance(exc, ApiError):
            payload, status = exc.to_dict(), exc.status
        elif isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)) and status >= 500:
            # FIX-R4-14（v0.7.12）：客户端提前关连接（切页/取消请求）不是服务器故障——
            # 只记一行连接日志，不打 INTERNAL、不伪造 500 响应
            print(f"[{time.strftime('%H:%M:%S')}] [conn] client closed before response: {self.command} {self.path}")
            return
        elif status >= 500:
            # FIX-19：5xx 不透传原生异常字符串给客户端（信息泄漏 + 用户看不懂），仅进日志
            print(f"[{time.strftime('%H:%M:%S')}] INTERNAL {type(exc).__name__}: {exc}")
            payload = {"error": "服务器内部错误，请查看后台日志", "code": code}
        else:
            payload = {"error": str(exc) or code, "code": code}
        if self._resp_started:
            try:
                self.wfile.write(("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
            except Exception:
                pass
            return
        return self.send_json(payload, status)

    def do_OPTIONS(self):
        # FIX-08 §8.2：预检也校验 Origin——非法 Origin 不发 CORS 允许头（预检失败被浏览器拦下）
        # R8 WP6（P2-10）：精确同源白名单（同机其它 localhost 端口一律拒绝）
        origin = (self.headers.get("Origin") or "").strip()
        if origin and not self._origin_allowed(origin):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(204)
        self._cors_headers()  # 外部来源无 ACAO → 预检失败，浏览器拦下
        # P2-3 模型库删除接口：前端 fetch DELETE /api/models/{id}，CORS 需放行 DELETE
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-User-Token")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # 评审BUG-13（P2-5）：未实现的写方法统一回 405 JSON（而非 BaseHTTPRequestHandler
    # 默认的 501 HTML），错误契约与其余接口一致
    # （do_PATCH 已由 FIX-09 实现，见下方 _dispatch_patch，不再在此回 405）
    def do_PUT(self):
        self.send_json({"error": "方法不支持", "code": "METHOD_NOT_ALLOWED"}, 405)

    # ---------- 路由 ----------

    def do_GET(self):
        # BE-01：统一出口——漏网的 ApiError/异常一律走 send_error（{error, code} 契约）
        try:
            self._dispatch_get()
        except ApiError as e:
            self.send_error(e)
        except Exception as e:
            self.send_error(e)

    def _dispatch_get(self):
        # FIX-08（BE-02）：GET 也做本机准入（Host 白名单防 DNS rebinding；
        # 本机 curl / 测试脚本 Host=127.0.0.1 且无 Origin 仍放行）
        if not self.guard_local_request():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        # MU-1：私有接口须带有效 X-User-Token，否则 401
        if not self._auth_gate(path, "GET"):
            return
        # 阶段 B1：路由表在 api/routes_get.py（dispatch 返回 True=已处理）；
        # 未命中 → 静态文件托管（下面原逻辑）
        if routes_get.dispatch(self, path):
            return
        # 静态文件（防路径穿越 + 收窄范围 + 分块发送，不整读进内存）
        rel = urllib.parse.unquote(path.lstrip("/") or "index.html")
        root_real = ROOT.resolve()
        file = (ROOT / rel).resolve()
        if file != root_real and root_real not in file.parents:
            return self.send_json({"error": "forbidden", "code": "FORBIDDEN"}, 403)
        if _static_blocked(file, root_real):
            return self.send_json({"error": "forbidden", "code": "FORBIDDEN"}, 403)
        if file.is_file():
            # BE-13：os.open + O_NOFOLLOW——关掉 is_file()→open() 的竞态窗口
            # （窗口内文件被换成符号链接时 open 直接 ELOOP 失败，不再跟着链接读任意文件）
            try:
                fd = os.open(str(file), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except OSError:
                return self.send_json({"error": "not found", "code": "NOT_FOUND"}, 404)
            ctype = mimetypes.guess_type(str(file))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            try:
                size = os.fstat(fd).st_size
            except OSError:
                size = file.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self._cors_headers()
            self._security_headers()   # FIX-08 §8.3：静态页也带 CSP/nosniff 等安全头
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                with os.fdopen(fd, "rb") as f:
                    shutil.copyfileobj(f, self.wfile, 64 * 1024)  # 64KB 分块
            except (ConnectionResetError, BrokenPipeError):
                pass
            return
        return self.send_json({"error": "not found", "code": "NOT_FOUND"}, 404)

    def do_DELETE(self):
        # BE-01：统一出口——漏网的 ApiError/异常一律走 send_error（{error, code} 契约）
        try:
            self._dispatch_delete()
        except ApiError as e:
            self.send_error(e)
        except Exception as e:
            self.send_error(e)

    def _dispatch_delete(self):
        # FIX-08 §8.1：删除是副作用操作 → 本机准入（Host 白名单 + Origin/Sec-Fetch-Site）
        if not self.guard_local_request():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        # FIX-09：读请求体（DELETE /api/users/{id} 需要 {"confirmName": ...}）。
        # 修复：畸形/超限 Content-Length 旧写法静默按空 body 继续，请求体残字节
        # 留在 rfile 里污染同一条 keep-alive 连接的下一个请求帧（协议错乱）。
        # 现在与 POST/PATCH 同口径：拒绝 400 并关闭连接，不再复用。
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            self.close_connection = True
            return self.send_json({"error": "bad Content-Length", "code": "INVALID_BODY"}, 400)
        if length < 0 or length > 64 * 1024:
            self.close_connection = True
            return self.send_json({"error": "请求体过大", "code": "INVALID_BODY"}, 400)
        raw = self.rfile.read(length) if length else b""
        # MU-1：私有接口须带有效 X-User-Token，否则 401
        if not self._auth_gate(path, "DELETE"):
            return
        # 阶段 B1：路由表在 api/routes_delete.py
        routes_delete.dispatch_delete(self, path, raw)

    def do_PATCH(self):
        # FIX-09：PATCH /api/users/{id} 改名（统一出口契约同 POST/DELETE）
        try:
            self._dispatch_patch()
        except ApiError as e:
            self.send_error(e)
        except Exception as e:
            self.send_error(e)

    def _dispatch_patch(self):
        # 写操作准入同 POST：Host 白名单 + Origin/Sec-Fetch-Site + JSON Content-Type
        if not self.guard_local_request(require_json=True):
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            return self.send_json({"error": "bad Content-Length", "code": "INVALID_BODY"}, 400)
        if length < 0 or length > 64 * 1024:
            return self.send_json({"error": "请求体过大", "code": "INVALID_BODY"}, 400)
        raw = self.rfile.read(length) if length else b""
        if not self._auth_gate(path, "PATCH"):
            return
        routes_post._patch_user(self, path, raw)

    def do_POST(self):
        # BE-01：统一出口——漏网的 ApiError/异常一律走 send_error（{error, code} 契约）；
        # 各分支内部已有自己的契约错误处理，这里只兜底（如 send 半途异常、未捕获 bug）
        try:
            return self._dispatch_post()
        except ApiError as e:
            self.send_error(e)
        except Exception as e:
            self.send_error(e)

    def _dispatch_post(self):
        # FIX-08 §8.1/§8.2：写操作准入——Host 白名单（防 DNS rebinding）+ Origin /
        # Sec-Fetch-Site 校验 + JSON Content-Type 强校验；非法 → 403/415，不碰任何数据
        # 2026-12-26 修复「模型都下载不了」：下载端点的 POST 是无 body 的 fetch（浏览器
        # 不发 Content-Type），旧守卫 415 UNSUPPORTED_MEDIA_TYPE 一律拒绝 → 前端显示
        # "HTTP 415"。这两个端点不读 body、无数据可注入，且仍受 Host/Origin 本机准入
        # 保护，故豁免 JSON 强校验（其余 POST 口径不变）。
        path = urllib.parse.urlparse(self.path).path
        # 热切换（/api/models/{id}/activate、/api/models/deactivate、
        # /api/runtime/rollback）为无 body 的副作用操作：豁免 JSON 强校验
        exempt = path.startswith("/api/models/download/") \
            or path == "/api/models/deactivate" \
            or path == "/api/runtime/rollback" \
            or (path.startswith("/api/models/") and path.endswith("/activate"))
        if not self.guard_local_request(require_json=not exempt):
            return
        # Content-Length 校验：畸形值 → 400（原写法抛 ValueError 会杀掉工作线程）；
        # 上限 64MB（STT base64 音频几十 MB 级足够，防离谱长度吃内存）
        MAX_BODY = 64 * 1024 * 1024
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            return self.send_json({"error": "bad Content-Length", "code": "INVALID_BODY"}, 400)
        if length < 0 or length > MAX_BODY:
            return self.send_json({"error": "请求体过大", "code": "INVALID_BODY"}, 400)
        raw = self.rfile.read(length) if length else b""
        # MU-1：私有接口须带有效 X-User-Token，否则 401（放在读完 body 之后，避免残留请求体污染连接）
        if not self._auth_gate(path, "POST"):
            return
        # 阶段 B1：路由表在 api/routes_post.py（BE-08 路由表分发，异常统一走 do_POST 出口）
        routes_post.dispatch_post(self, path, raw)
