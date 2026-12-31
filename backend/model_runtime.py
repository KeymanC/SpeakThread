# -*- coding: utf-8 -*-
"""SpeakThread 后端模块：model_runtime —— 薄兼容层（文档 02 §5.2，2026-12-31）。

切换状态机已整体迁到 runtime_manager.py（LlamaTarget / RuntimeManager /
pending_switch 对账 / 统一失败恢复）。本文件保留两类东西：
1. 基础工具（被 runtime_manager 顶层 import，也是 launcher 的复用面）：
   常量、model_config.json 读写、/health 探活、进程枚举/清理、alias 解析。
2. 旧公开函数名（activate_model / deactivate_model / rollback_model /
   runtime_config_view / check_local_model_guard / _launch_llama / _switch_worker）
   延迟 import runtime_manager 后转调，外部脚本（回归资产）无需改动。

注意：本模块顶层不得 import runtime_manager（runtime_manager 顶层 import
本模块，会循环导入）；所有转调都在函数体内延迟 import。
"""

import datetime
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from common import ROOT, DATA_DIR, write_json_atomic  # noqa: F401
from models import MODELS, model_local_path, model_installed, parse_size_bytes  # noqa: F401

# 机器级配置与运行时状态文件（DATA_DIR 可注入 → 测试隔离天然生效）
MODEL_CONFIG_FILE = DATA_DIR / "model_config.json"
RUNTIME_DIR = DATA_DIR / "runtime"
MODEL_STATE_FILE = RUNTIME_DIR / "model_state.json"
LLAMA_PID_FILE = RUNTIME_DIR / "llama.pid"

LLAMA_PORT = 8080
# 默认档位：与旧 start.bat/dev_start.ps1 的硬编码口径一致（3B 最快）
DEFAULT_MODEL_ID = "qwen2.5-3b-gguf"
DEFAULT_ALIAS = "qwen2.5-3b"
# 切换任务上限：10~60 秒（文档口径），探活超时后判失败并回滚
ACTIVATE_TIMEOUT = 90

# 切换任务表：jobId -> {state, message, startedAt, updatedAt}
# （runtime_manager 复用这张表 + JOBS_LOCK；终态时同步落盘 last_job.json）
JOBS = {}
JOBS_LOCK = threading.Lock()


def _now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _local_llm_models():
    """本地可加载的 llama.cpp GGUF 条目（channel 非 ollama）。"""
    return [m for m in MODELS if m["kind"] == "llm" and m.get("backend") == "llama.cpp"]


def _model_entry(mid):
    return next((m for m in MODELS if m["id"] == mid), None)


def derive_default_config():
    """model_config.json 不存在时推导默认配置并回写（文档 4.1 迁移策略）。
    优先级：环境变量 LLM_MODEL（老 start.bat 已导出，可能是文件名）> 默认 3B。
    LLM_MODEL 能对上清单里的某个 GGUF id 就按它走，否则回落默认。"""
    cfg = {
        "schemaVersion": 1,
        "llm": {
            "backend": "llama.cpp",
            "modelId": DEFAULT_MODEL_ID,
            "modelAlias": DEFAULT_ALIAS,
            "file": "models/llm/qwen2.5-3b-gguf.gguf",
            "port": LLAMA_PORT,
        },
        "updatedAt": _now_iso(),
    }
    env = (os.environ.get("LLM_MODEL") or "").strip()
    if env:
        # LLM_MODEL 可能存文件名（qwen2.5-3b-gguf.gguf）或绝对路径；按文件名对 id
        name = Path(env).name.lower()
        for m in _local_llm_models():
            p = model_local_path(m["id"])
            if p and name.lower() == p.name.lower():
                cfg["llm"]["modelId"] = m["id"]
                # alias 沿用清单 install 命令里的 --alias（与 llama-server 口径一致）
                mo = re.search(r"--alias\s+([A-Za-z0-9._\-]+)", m.get("install", ""))
                cfg["llm"]["modelAlias"] = mo.group(1) if mo else m["id"].split("-")[0]
                cfg["llm"]["file"] = str(p.relative_to(ROOT)).replace("\\", "/")
                break
    return cfg


def load_model_config():
    """读全局运行配置；文件缺失/损坏 → 推导默认并回写（原子写）。"""
    if MODEL_CONFIG_FILE.exists():
        try:
            d = json.loads(MODEL_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("llm", {}).get("modelId"):
                return d
        except (json.JSONDecodeError, OSError, AttributeError):
            pass
    cfg = derive_default_config()
    write_json_atomic(MODEL_CONFIG_FILE, cfg)
    return cfg


def save_model_config(cfg):
    cfg["updatedAt"] = _now_iso()
    write_json_atomic(MODEL_CONFIG_FILE, cfg)
    return cfg


def model_state():
    """读切换任务/运行状态；不存在返回 None（冷启动、还没切过）。"""
    if MODEL_STATE_FILE.exists():
        try:
            return json.loads(MODEL_STATE_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
    return None


def save_model_state(state):
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    write_json_atomic(MODEL_STATE_FILE, state)
    return state


def job_state(job_id):
    with JOBS_LOCK:
        return dict(JOBS.get(job_id) or {})


def _probe_llama(timeout=3):
    """llama-server /health 探活：200 → (True, 'ready')；连不上 → (False, None)。"""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{LLAMA_PORT}/health")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200, "ready"
    except (urllib.error.URLError, OSError, TimeoutError):
        return False, None


def running_alias():
    """当前 8080 上实际运行的模型别名（/v1/models 的 id；探不到 → None）。
    M-3 修复：只捕获连接类异常（连不上/解析失败 = 探不到），不再裸捕
    Exception 把编程错误等吞成「无模型在跑」；其余异常向上传播。"""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{LLAMA_PORT}/v1/models")
        with urllib.request.urlopen(req, timeout=3) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        ids = [m.get("id") for m in (d.get("data") or []) if m.get("id")]
        return ids[0] if ids else None
    except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError):
        return None


def _app_llama_pids():
    """本应用安装目录下拉起的全部 llama-server.exe PID（按可执行路径过滤，
    不碰用户自装的其他 llama.cpp 实例）。"""
    prefix = str((ROOT / "llama.cpp").resolve()).lower()
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | "
             "Where-Object { $_.Name -eq 'llama-server.exe' } | "
             "ForEach-Object { '{0}|{1}' -f $_.ProcessId, $_.ExecutablePath }"],
            capture_output=True, timeout=20)
        pids = []
        for line in out.stdout.decode("utf-8", "replace").splitlines():
            parts = line.split("|", 1)
            if len(parts) == 2 and parts[1].lower().startswith(prefix):
                try:
                    pids.append(int(parts[0]))
                except ValueError:
                    pass
        return pids
    except (OSError, subprocess.SubprocessError):
        return []


def _port_listening(port, timeout=0.5):
    """TCP 连接探一下端口是否有人监听（连得上=监听中）。"""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except (OSError, TimeoutError):
        return False


def _kill_llama_all_and_wait(wait_sec=15):
    """停掉本应用的全部 llama-server 实例并等 8080 端口释放。
    旧实现只杀 llama.pid 里的单个 PID：dev_start.ps1 / start.bat 直接拉起
    llama-server 不写 pid 文件，或文件里是上次会话的死 PID 时（taskkill 对
    已退出 PID 也返回 0），杀进程静默失效 → 旧模型占着端口、新进程起不来、
    探活打到旧模型误报成功。2026-12-30 实测踩中，改为按可执行路径杀全部
    实例 + 轮询端口释放。返回 True=端口已释放。"""
    for pid in _app_llama_pids():
        try:
            subprocess.run(["taskkill", "/F", "/pid", str(pid)],
                           capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    # pid 文件已不可信（指向刚被杀的/死进程），清掉避免下次读到死值
    try:
        if LLAMA_PID_FILE.exists():
            LLAMA_PID_FILE.unlink()
    except OSError:
        pass
    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        if not _port_listening(LLAMA_PORT):
            return True
        time.sleep(0.5)
    return not _port_listening(LLAMA_PORT)


def _find_llama_exe():
    for rel in (r"llama.cpp\cuda\llama-server.exe", r"llama.cpp\cpu\llama-server.exe"):
        p = ROOT / rel
        if p.exists():
            return p
    return None


def alias_of(m):
    mo = re.search(r"--alias\s+([A-Za-z0-9._\-]+)", m.get("install", ""))
    return mo.group(1) if mo else m["id"].split("-")[0]


# ---------------------------------------------------------------------------
# 以下旧公开函数全部转调 runtime_manager（延迟 import 防循环）。
# 返回值口径与旧版一致（一个 dict）；新路由直接用 RUNTIME 的 (code, payload)。
# ---------------------------------------------------------------------------

def _run():
    import runtime_manager
    return runtime_manager.RUNTIME


def _launch_llama(target_entry):
    """旧接口保留：dict 条目 → LlamaTarget → runtime_manager.spawn_llama，
    失败转成 (False, message)。不再裸取 entry["id"]（M-17 修复点）。"""
    import runtime_manager
    try:
        t = runtime_manager.LlamaTarget.from_entry(target_entry)
        runtime_manager.spawn_llama(t)
        return True, f"已启动 llama-server（模型 {t.alias}）"
    except runtime_manager.SwitchError as e:
        return False, e.user_msg


def _switch_worker(job_id, target_entry, prev_snapshot):
    """旧接口保留：直接走新状态机（统一失败恢复 + commit 时机）。"""
    import runtime_manager
    _run().start_switch(runtime_manager.LlamaTarget.from_entry(target_entry),
                        reason="legacy")


def activate_model(mid, token_ok=False):
    """POST /api/models/{id}/activate：已下载且完整 → 异步切换，返回 jobId；
    未下载/不完整 → MODEL_NOT_USABLE（不再先写配置，修 M-06）。"""
    import runtime_manager
    _code, payload = _run().activate(mid)
    return payload


def deactivate_model():
    """POST /api/models/deactivate：切回默认 3B（不删除文件）。"""
    _code, payload = _run().deactivate()
    return payload


def rollback_model():
    """POST /api/runtime/rollback：切回 model_config.previous（复用状态机，
    commit 后才写配置——失败时配置停留在当前值）。"""
    _code, payload = _run().rollback()
    return payload


def runtime_config_view():
    """GET /api/runtime/model-config：当前运行模型 / 配置目标 / 文件存在 / 是否一致。"""
    import runtime_manager
    return runtime_manager.runtime_config_view()


# M-04 守卫的 running_alias 缓存（5 秒 TTL）：每条聊天请求都探一次 /v1/models
# 会给对话平添 0.1~3s 延迟；TTL 内复用上次结果，切换完成后最多 5s 内守卫跟上。
_GUARD_CACHE = {"ts": 0.0, "alias": None}
_GUARD_CACHE_TTL = 5.0


def _guard_running_alias():
    """带 5s TTL 缓存的运行别名（探不到 → None）。"""
    now = time.monotonic()
    if now - _GUARD_CACHE["ts"] > _GUARD_CACHE_TTL:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{LLAMA_PORT}/v1/models")
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                d = json.loads(resp.read().decode("utf-8"))
            ids = [m.get("id") for m in (d.get("data") or []) if m.get("id")]
            _GUARD_CACHE["alias"] = ids[0] if ids else None
        except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError):
            _GUARD_CACHE["alias"] = None   # 探不到 = 守卫放行（与 running_alias 口径一致，M-3）
        _GUARD_CACHE["ts"] = now
    return _GUARD_CACHE["alias"]


def check_local_model_guard(endpoint, model):
    """M-04：本地 LLM 别名守卫——仅对 8080（llama.cpp 本地端点）强校验。
    参数口径：(endpoint=请求里的 URL, model=请求里用户选的模型名/别名)。
    以【实时运行别名】为准（比配置文件更准确：切换失败回滚后配置可能滞后）；
    llama-server 没在跑 → 不拦截（下游连接报错本身就明确）。
    外部 OpenAI 兼容端点（非 8080 端口）不强校验。
    返回 None=放行；dict=应回给前端的 409 载荷（code=MODEL_NOT_LOADED，
    附 running/requested，前端据此自动纠正下拉——文档 02 §3.2 契约）。"""
    ep = (endpoint or "").strip()
    if not ep or ep in ("local", "piper"):
        return None  # 后端自己代管本地端点，alias 由运行状态说了算
    try:
        port = urllib.parse.urlparse(ep).port
    except ValueError:
        return None
    if port != LLAMA_PORT:
        return None  # 非 8080：LM Studio / vLLM 等外部 OpenAI 兼容端点，不强校验
    want = (model or "").strip()
    if not want:
        return None  # 未指定模型：走后端默认，不拦
    running = _guard_running_alias()
    if not running or want.lower() == running.lower():
        return None
    return {"error": f"当前运行 {running}，未加载 {want}（请在设置里改选 {running}，或到 📦 模型库点「▶ 立即启用」）",
            "code": "MODEL_NOT_LOADED", "running": running, "requested": want}