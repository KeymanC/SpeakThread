# -*- coding: utf-8 -*-
"""SpeakThread 后端模块：common（FIX-05 从 server.py 纯搬移拆分，逻辑零改动）"""

import argparse
import datetime
import difflib
import hashlib
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import ipaddress
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path



__all__ = ['ROOT', 'MODELS_DIR', 'LOG_DIR', 'clean_logs', 'DATA_DIR', 'SRS_INTERVALS', 'MAX_BODY_BYTES', 'SSE_TOTAL_TIMEOUT', 'CHAT_MAX', 'HISTORY_KEEP_DAYS', 'DOWNLOAD_STALE_SECONDS', 'write_json_atomic', 'safe_unlink', 'BLOCKED_HOSTS', 'BLOCKED_IPS', 'check_endpoint', 'url_is_local', 'guard_redirect', 'ApiError', 'DownloadCorruptError', 'DownloadCancelledError', 'parse_int', 'parse_num', 'require_endpoint', 'LLM_MAX_MESSAGES', 'LLM_MAX_CONTENT_BYTES', 'LLM_TEMP_RANGE', 'LLM_MAX_TOKENS_RANGE', 'validate_chat_payload', 'KNOWN_PORTS', 'infer_backend']


# ------------------------------------------------------------------
# 路径
# ------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent          # lingoleap/
# FIX-R9-WP1（P0-1）：SPEAKTHREAD_MODELS_DIR 可把模型目录指到别处（测试隔离、同机多开），
# 与 DATA_DIR（SPEAKTHREAD_DATA_DIR）完全同构；没设 → 默认 ROOT/models，旧行为不变。
# models.py 的 stt_dir/tts_dir/model_local_path 全部基于本常量（import 时求值），改这一处全链路生效。
MODELS_DIR = Path(os.environ.get("SPEAKTHREAD_MODELS_DIR") or (ROOT / "models"))   # 下载的模型存放处
MODELS_DIR.mkdir(parents=True, exist_ok=True)

# ------------------------------------------------------------------
# 第 2 项：日志治理——定期清理旧日志文件
# ------------------------------------------------------------------
# llama-server.log 与 server.err.log 由 llama-server 进程写入，堆积会占磁盘。
# 超过 30 天的日志文件自动删除；保留最新一份用于排查。
LOG_DIR = ROOT                                 # 日志文件都在根目录
def clean_logs():
    """删除超过 30 天的日志文件（保留最新一份用于排查）。"""
    now = time.time()
    cutoff = 30 * 24 * 3600                 # 30 天（秒）
    for name in ("llama-server.log", "llama-server.err.log", Path("backend") / "server.out.log",
                 Path("logs") / "llama-server.log", Path("logs") / "llama-server.log.1",
                 Path("logs") / "download.log"):
        f = ROOT / name   # 根目录旧位置 + logs\ 新位置（runtime_manager / download_manager 写入处）
        if not f.exists():
            continue
        try:
            age = now - f.stat().st_mtime
            if age > cutoff:
                f.unlink()                      # 超龄 → 删除
        except OSError:
            pass                               # 权限问题 → 静默跳过
# 启动时清一次旧日志（llama-server 由 start.bat 管理，其日志不在本进程职责内）
clean_logs()

# ------------------------------------------------------------------
# P1-4 轻量存储：data/progress.json（每日学习分钟数、完成词汇组数、对话轮数）
# 2026-12-29 多用户隔离（MU-2）：PROGRESS_FILE/REVIEWS_FILE 及锁常量已移除，
# 私有数据按用户存 data/users/<uid>/，路径与锁一律经 users.current_file()/user_lock()。
# ------------------------------------------------------------------
# FIX-08：data/ 下全是用户数据（progress/reviews/chats/users 注册表…），
# 测试或多开绝不允许写真实 data/。SPEAKTHREAD_DATA_DIR 环境变量可把整个
# 数据目录指到别处（隔离测试、同机多开）；没设 → 默认 ROOT/data，与旧行为一致。
# 注意：users.py 的 USERS_DIR/REGISTRY_FILE、store.py 的共享数据路径都派生自
# DATA_DIR，改这一处即可全链路生效（import 时求值，进程生命周期内不变）。
DATA_DIR = Path(os.environ.get("SPEAKTHREAD_DATA_DIR") or (ROOT / "data"))  # 共享只读数据 + users/ 注册表
DATA_DIR.mkdir(parents=True, exist_ok=True)
# 轻量 SM-2 间隔表（天）：level 0=今天再出现（不认识），1/3/7/14/30 逐级拉长
SRS_INTERVALS = [0, 1, 3, 7, 14, 30]

# ------------------------------------------------------------------
# BE-25（pm-round3）：魔法数字集中管理（模块级常量，勿再散落字面量）
# ------------------------------------------------------------------
MAX_BODY_BYTES = 64 * 1024 * 1024        # POST 请求体上限（STT base64 音频几十 MB 级足够）
SSE_TOTAL_TIMEOUT = 600                  # SSE 流式响应总时长上限（10 分钟；防上游停摆挂死）
CHAT_MAX = 200                           # data/chats.json 归档条数上限
HISTORY_KEEP_DAYS = 366                  # progress.history 保留天数（周点阵/热力图）
DOWNLOAD_STALE_SECONDS = 1800            # BE-11：DOWNLOADS 条目陈旧判定（30 分钟未完成视为中断）

def write_json_atomic(path, obj):
    """临时文件 + 原子替换写 JSON：防并发写/进程崩溃把单文件 JSON 写坏（产品建议 2.1）。
    P2 修复：rename 前 fsync——断电/蓝屏不再留下半截正式文件（数据先落盘再改名）。
    BE-09：临时文件名带 pid+tid——同进程内两个线程并发写同一路径不再抢同一个 .tmp
    （既有文件锁挡住常规竞争，此改动兜底未来漏加锁的调用方）；写失败清掉残留临时文件。"""
    tmp = Path(f"{path}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        safe_unlink(tmp)   # 失败不留 .tmp 残渣（safe_unlink 静默吞错）
        raise

def safe_unlink(p):
    """静默删除文件：不存在或删除失败都忽略（清理场景，失败不应打断主流程）。"""
    try:
        p.unlink()
    except OSError:
        pass


# FIX-08（BE-01）：云元数据服务主机黑名单（字面量拦截；DNS 解析层再封链路本地兜底）
BLOCKED_HOSTS = {"metadata.google.internal", "metadata.goog", "instance-data"}
# R8 WP6（P2-10/B-06）：元数据/特殊段 IP 字面量黑名单（IPv4-mapped IPv6 解包后再比）
BLOCKED_IPS = {"100.100.100.200", "fd00:ec2::254", "169.254.169.254"}


def _ip_unwrapped(ip):
    """IPv4-mapped/compatible IPv6 解包成对应 IPv4（防 ::ffff:169.254.169.254 绕过）。"""
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped or ip


def _ip_endpoint_blocked(ip):
    """endpoint/重定向目标 IP 是否必须拒绝：元数据字面量、链路本地、组播、
    未指定、保留段（含 100.64.0.0/10 CGNAT——覆盖 100.100.100.200 一类地址）。
    有意允许回环与私网（127.0.0.1 / 192.168 / 10 / 172.16-31）：本地 Ollama /
    LM Studio / 局域网推理机是产品场景。"""
    ip = _ip_unwrapped(ip)
    if str(ip) in BLOCKED_IPS:
        return True
    return ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved


def check_endpoint(url):
    """FIX-08（BE-01）+ R8 WP6：endpoint 护栏——只允许 http(s)、不带账号/密码、
    封元数据服务主机；DNS 解析后逐个 IP 检查：封链路本地 / 组播 / 未指定 / 保留段
    （169.254.0.0/16、fe80::/10、fd00:ec2::254、100.100.100.200 等），
    IPv4-mapped IPv6 先解包再判（防 ::ffff: 前缀绕过）。
    有意允许回环与私网：本地 Ollama / LM Studio / 局域网推理机是产品场景。"""
    p = urllib.parse.urlparse(url or "")
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("endpoint 必须是 http(s) 地址")
    if p.username or p.password:
        raise ValueError("endpoint 不允许携带账号/密码")
    host = p.hostname.lower().rstrip(".")
    if host in BLOCKED_HOSTS:
        raise ValueError("endpoint 不能指向元数据服务")
    try:
        infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise ValueError("endpoint 主机无法解析")
    for _fam, _stype, _proto, _canon, sa in infos:
        if _ip_endpoint_blocked(ipaddress.ip_address(sa[0])):
            raise ValueError("endpoint 不能指向元数据 / 链路本地 / 组播 / 保留地址")
    return url


def url_is_local(url):
    """URL 主机是否解析到回环/私网（重定向降级校验用）；解析失败按「非本机」处理。"""
    try:
        p = urllib.parse.urlparse(url or "")
        if not p.hostname:
            return False
        infos = socket.getaddrinfo(p.hostname, p.port or 80, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, ValueError):
        return False
    for _fam, _stype, _proto, _canon, sa in infos:
        ip = _ip_unwrapped(ipaddress.ip_address(sa[0]))
        if ip.is_loopback or ip.is_private:
            return True
    return False


def guard_redirect(original_url, new_url):
    """R8 WP6（P2-10/B-07）：重定向逐跳复核——
    · 只允许 http(s)；禁止 https→http 降级；
    · 目标不得是元数据主机 / 链路本地 / 保留段；
    · 原始 endpoint 是公网时，禁止跳到回环/私网（公网服务被劫持后
      借重定向探测本机服务是经典 SSRF 路径）。"""
    po = urllib.parse.urlparse(original_url or "")
    pn = urllib.parse.urlparse(new_url or "")
    if pn.scheme not in ("http", "https") or not pn.hostname:
        raise ValueError("重定向只允许 http(s) 地址")
    if po.scheme == "https" and pn.scheme == "http":
        raise ValueError("不允许 https→http 降级重定向")
    host = pn.hostname.lower().rstrip(".")
    if host in BLOCKED_HOSTS:
        raise ValueError("重定向目标不能指向元数据服务")
    try:
        infos = socket.getaddrinfo(host, pn.port or 80, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise ValueError("重定向目标无法解析")
    for _fam, _stype, _proto, _canon, sa in infos:
        ip = _ip_unwrapped(ipaddress.ip_address(sa[0]))
        if _ip_endpoint_blocked(ip):
            raise ValueError("重定向目标不能指向元数据 / 链路本地 / 保留地址")
        if not url_is_local(original_url) and (ip.is_loopback or ip.is_private):
            raise ValueError("公网 endpoint 不允许重定向到本机 / 私网地址")
    return new_url


# FIX-09（BE-03）：统一 API 错误契约——所有错误响应 {error, code, field?}
class ApiError(Exception):
    def __init__(self, code, status=400, message="", field=None, **extra):
        super().__init__(message or code)
        self.code = code
        self.status = status
        self.message = message or code
        self.field = field
        self.extra = extra

    def to_dict(self):
        d = {"error": self.message, "code": self.code}
        if self.field:
            d["field"] = self.field
        d.update(self.extra)
        return d


class DownloadCorruptError(Exception):
    """FIX-15：模型下载完整性校验失败（字节数/sha256 不符）。
    与普通下载异常区分：调用方按 DOWNLOAD_CORRUPT 契约上报并删除坏文件。"""


class DownloadCancelledError(Exception):
    """NF-01（pm-round3）：用户在设置页主动取消下载。
    download_file 每 chunk 检查取消标志，命中即清理 .part 并抛此异常；
    不参与断点续传重试（区别于普通网络异常）。"""


def parse_int(payload, key, default=0, lo=0, hi=10**6):
    """FIX-09：整数字段校验——拒绝 bool / 非数值 / 超出范围 → ApiError(INVALID_FIELD)。
    FIX-R7-18（v0.7.14）：整数字段拒绝非整数 float / 带小数点的字符串
    （原 int(1.5) 静默截成 1，「rounds:1.5 → 200」不该发生）。
    parse_num 不受影响；mins 走 parse_num（两位小数）不动。"""
    v = payload.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ApiError("INVALID_FIELD", 400, f"字段 {key} 不合法", field=key)
    if isinstance(v, float) and not v.is_integer():
        raise ApiError("INVALID_FIELD", 400, f"字段 {key} 必须是整数", field=key)
    if isinstance(v, str) and "." in v:      # 字符串 "1.5" 同样拒绝
        raise ApiError("INVALID_FIELD", 400, f"字段 {key} 必须是整数", field=key)
    try:
        iv = int(v)
    except (TypeError, ValueError):
        raise ApiError("INVALID_FIELD", 400, f"字段 {key} 需为整数", field=key)
    if not (lo <= iv <= hi):
        raise ApiError("INVALID_FIELD", 400, f"字段 {key} 超出范围（{lo}~{hi}）", field=key)
    return iv


def parse_num(payload, key, default=0.0, lo=0.0, hi=10**6, nd=2):
    """评审BUG-07（P1-2）：小数字段校验——mins 允许两位小数（聊天/跟读/复习按真实耗时上报），
    仍拒绝 bool / 非数值 / 超出范围 → ApiError(INVALID_FIELD)。"""
    v = payload.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ApiError("INVALID_FIELD", 400, f"字段 {key} 不合法", field=key)
    try:
        fv = float(v)
    except (TypeError, ValueError):
        raise ApiError("INVALID_FIELD", 400, f"字段 {key} 需为数字", field=key)
    if not (lo <= fv <= hi):
        raise ApiError("INVALID_FIELD", 400, f"字段 {key} 超出范围（{lo}~{hi}）", field=key)
    return round(fv, nd)


def require_endpoint(payload, default="http://127.0.0.1:8080"):
    """FIX-08：从请求体读 endpoint 并过护栏——失败抛 ApiError(BAD_ENDPOINT)。
    /api/llm/grammar、/api/llm/chat、/api/translate、/api/tts/speak、/api/stt/transcribe 统一接入。
    默认地址用 127.0.0.1（不是 localhost）：Windows 上 localhost 先连 ::1 要白等一笔超时。"""
    try:
        raw = str(payload.get("endpoint") or default).strip().rstrip("/")
    except Exception:
        raw = default
    raw = re.sub(r"^https?://(\[::1\]|localhost)(?=[:/]|$)", "http://127.0.0.1", raw, flags=re.I)
    try:
        return check_endpoint(raw)
    except ValueError as e:
        raise ApiError("BAD_ENDPOINT", 400, str(e))


# BE-14（pm-round3）：LLM 入参校验集中化——非法值在入口就拒绝（INVALID_FIELD/400），
# 不再把超大/超范围参数转发给上游后端换取一个难读的 500。
LLM_MAX_MESSAGES = 200          # messages 条数上限
LLM_MAX_CONTENT_BYTES = 64 * 1024   # 单条 content 字节上限
LLM_TEMP_RANGE = (0.0, 2.0)    # temperature 允许区间
LLM_MAX_TOKENS_RANGE = (1, 4096)    # max_tokens 允许区间

def validate_chat_payload(payload):
    """校验 /api/llm/chat 的 messages / temperature / max_tokens。
    返回归一化后的 (messages, temperature, max_tokens)；非法 → ApiError(INVALID_FIELD)。"""
    messages = payload.get("messages")
    if messages is not None:
        if not isinstance(messages, list) or not messages or len(messages) > LLM_MAX_MESSAGES:
            raise ApiError("INVALID_FIELD", 400,
                           f"messages 须为非空数组且不超过 {LLM_MAX_MESSAGES} 条", field="messages")
        for i, msg in enumerate(messages):
            if not isinstance(msg, dict) or msg.get("role") not in ("system", "user", "assistant"):
                raise ApiError("INVALID_FIELD", 400, f"messages[{i}] 须为含合法 role 的对象", field="messages")
            content = msg.get("content")
            if not isinstance(content, str) or len(content.encode("utf-8")) > LLM_MAX_CONTENT_BYTES:
                raise ApiError("INVALID_FIELD", 400,
                               f"messages[{i}].content 须为字符串且不超过 {LLM_MAX_CONTENT_BYTES // 1024}KB",
                               field="messages")
    temp = payload.get("temperature")
    if temp is not None:
        if isinstance(temp, bool) or not isinstance(temp, (int, float)) \
                or not (LLM_TEMP_RANGE[0] <= float(temp) <= LLM_TEMP_RANGE[1]):
            raise ApiError("INVALID_FIELD", 400,
                           f"temperature 须在 {LLM_TEMP_RANGE[0]}~{LLM_TEMP_RANGE[1]} 之间", field="temperature")
        temp = float(temp)
    mt = payload.get("max_tokens")
    if mt is not None:
        if isinstance(mt, bool) or not isinstance(mt, (int, float)) \
                or not (LLM_MAX_TOKENS_RANGE[0] <= int(mt) <= LLM_MAX_TOKENS_RANGE[1]):
            raise ApiError("INVALID_FIELD", 400,
                           f"max_tokens 须在 {LLM_MAX_TOKENS_RANGE[0]}~{LLM_MAX_TOKENS_RANGE[1]} 之间", field="max_tokens")
        mt = int(mt)
    return messages, temp, mt


# BE-05（pm-round3）：backend 类型推断单一化——端口表集中管理，
# 替换散落在 llm_chat / tags / chat 里的 endswith(":8080") 魔法判断。
KNOWN_PORTS = {"Ollama": 11434}   # 其余端口（8080/1234/8000 等）一律按 OpenAI 兼容后端处理

def infer_backend(endpoint, explicit=None):
    """显式参数优先；端口命中 KNOWN_PORTS → 对应后端；否则 llama.cpp
    （llama-server / vLLM / LM Studio 都兼容 OpenAI 协议，非标端口不再误走 Ollama /api/chat）。"""
    if explicit and str(explicit).strip():
        return str(explicit)
    try:
        port = urllib.parse.urlparse(endpoint or "").port
    except ValueError:
        port = None
    for name, known in KNOWN_PORTS.items():
        if port == known:
            return name
    return "llama.cpp"


# FIX-11：词库只读加载（GET /api/reviews/queue 服务端组队列用；损坏/缺失 → 空表不抛错）
