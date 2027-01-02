# -*- coding: utf-8 -*-
"""SpeakThread 后端模块：models（FIX-05 从 server.py 纯搬移拆分，逻辑零改动）"""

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


from common import ROOT, DATA_DIR, MODELS_DIR, safe_unlink, DownloadCancelledError, guard_redirect, url_is_local  # noqa: F401,F403

__all__ = ['MODELS', 'DOWNLOADS', 'DOWNLOADS_LOCK', 'TTS_VOICE_FILES', 'DEFAULT_STT_MODEL', 'STT_FW_NAMES', 'LEGACY_STT_FILES', 'stt_dir', 'stt_model_ready', 'stt_legacy_path', 'find_stt_model', 'stt_installed_paths', '_status_one', 'stt_official_name', 'model_local_path', 'parse_size_bytes', 'download_space_guard', 'expected_download_bytes', 'llm_model_in_use', '_dir_bytes', 'model_actual_path', 'model_disk_bytes', 'model_public', '_HW_GPU', '_hw_has_gpu', '_size_bytes_guess', '_mark_recommended', 'recommend_llm_id', 'model_installed', 'tts_incomplete', 'find_tts_voice', 'http_forward', 'normalize_local_url', 'download_file']

MODELS = [
    # ---------- LLM ----------
    {
        "id": "qwen2.5:3b", "kind": "llm", "name": "Qwen2.5 3B",
        # 评审BUG-12：Ollama 条目标 ollama 渠道——不是本地可加载模型，
        # 前端模型库折叠为提示，后台页不展示
        "backend": "Ollama", "channel": "ollama", "size": "1.9 GB", "quant": "Q4_K_M",
        "desc": "轻量中文/英文对话，CPU 也能跑，适合入门纠错",
        "install": "ollama pull qwen2.5:3b",
        "download_url": "https://ollama.com/library/qwen2.5",
        "file_url": "",  # Ollama 模型无官方单文件直链，请用下方命令安装
    },
    {
        "id": "qwen2.5:7b", "kind": "llm", "name": "Qwen2.5 7B",
        "backend": "Ollama", "channel": "ollama", "size": "4.7 GB", "quant": "Q4_K_M",
        "desc": "更强的对话与翻译，适合日常使用",
        "install": "ollama pull qwen2.5:7b",
        "download_url": "https://ollama.com/library/qwen2.5",
        "file_url": "",
    },
    {
        "id": "llama3.1:8b", "kind": "llm", "name": "Llama 3.1 8B",
        "backend": "Ollama", "channel": "ollama", "size": "4.9 GB", "quant": "Q4_K_M",
        "desc": "Meta 开源，英文表达地道",
        "install": "ollama pull llama3.1:8b",
        "download_url": "https://ollama.com/library/llama3.1",
        "file_url": "",
    },
    {
        "id": "gemma3:4b", "kind": "llm", "name": "Gemma 3 4B",
        "backend": "Ollama", "channel": "ollama", "size": "3.3 GB", "quant": "Q4_K_M",
        "desc": "Google 开源，多模态，速度快",
        "install": "ollama pull gemma3:4b",
        "download_url": "https://ollama.com/library/gemma3",
        "file_url": "",
    },
    {
        "id": "qwen2.5-3b-gguf", "kind": "llm", "name": "Qwen2.5-3B-Instruct GGUF",
        "backend": "llama.cpp", "size": "2.0 GB", "quant": "Q4_K_M",
        "desc": "llama.cpp 原生 GGUF 文件，可直接用 llama-server 加载（start.bat 已自动拉起）",
        "install": "llama.cpp\\cuda\\llama-server.exe -m models\\llm\\qwen2.5-3b-gguf.gguf --alias qwen2.5-3b --port 8080 -ngl 99",
        "download_url": "https://hf-mirror.com/Qwen/Qwen2.5-3B-Instruct-GGUF",
        "file_url": "https://hf-mirror.com/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf",
        # 文档 02 §8（M-20）：HEAD 实测 2,104,932,768 字节（原 size 标 1.9 GB 低估 ~65MB）
        "bytes": 2104932768,
        # FEAT-R3-02：安装时离线算出的 SHA-256（完整性校验用）
        "sha256": "626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d",
        # 回源链：镜像失败时切 huggingface.co 原站（§5.6.3）
        "url_original": "https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf",
    },
    {
        "id": "qwen2.5-7b-gguf", "kind": "llm", "name": "Qwen2.5-7B-Instruct GGUF",
        "backend": "llama.cpp", "size": "3.0 GB", "quant": "Q2_K",
        # M-20：如实标注量化取舍——官方仓库 q4_k_m 是 2 分片（无单文件直链），
        # 只能提供 Q2_K 单文件；追求更高质量请用下方 Ollama 条目（qwen2.5:7b Q4_K_M）
        "desc": "llama.cpp 原生 GGUF，7B 更强的对话与翻译（注意：官方仓库仅有 Q2_K 单文件，量化质量损失较大；追求质量可改用 Ollama 版）",
        # 评审BUG-12：推荐位改为动态计算（_mark_recommended：已安装优先 +
        # 硬件档位），不再静态标 recommended
        "install": "llama.cpp\\cuda\\llama-server.exe -m models\\llm\\qwen2.5-7b-gguf.gguf --alias qwen2.5-7b --port 8080 -ngl 99",
        "download_url": "https://hf-mirror.com/Qwen/Qwen2.5-7B-Instruct-GGUF",
        # 2026-12-26 修复：官方仓库里 q4_k_m 是 2 分片（无单文件直链）→ 旧 URL 404
        # 「下载不了」；改用仓库内真实存在的单文件 q2_k（3,015,940,000 字节，
        # bytes 字段供下载后完整性校验）
        "file_url": "https://hf-mirror.com/Qwen/Qwen2.5-7B-Instruct-GGUF/resolve/main/qwen2.5-7b-instruct-q2_k.gguf",
        "bytes": 3015940000,
        "url_original": "https://huggingface.co/Qwen/Qwen2.5-7B-Instruct-GGUF/resolve/main/qwen2.5-7b-instruct-q2_k.gguf",
    },
    {
        "id": "llama3.1-8b-gguf", "kind": "llm", "name": "Llama 3.1 8B GGUF",
        "backend": "llama.cpp", "size": "4.9 GB", "quant": "Q4_K_M",
        "desc": "Meta 开源，英文表达地道，llama.cpp GGUF 版",
        "install": "llama.cpp\\cuda\\llama-server.exe -m models\\llm\\llama3.1-8b-gguf.gguf --alias llama3.1-8b --port 8080 -ngl 99",
        "download_url": "https://hf-mirror.com/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF",
        "file_url": "https://hf-mirror.com/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf",
        "bytes": 4920739232,
        "url_original": "https://huggingface.co/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf",
    },
    # ---------- STT ----------
    {
        "id": "whisper-tiny", "kind": "stt", "name": "Whisper Tiny",
        "backend": "Whisper 本地", "size": "75 MB", "quant": "int8",
        "desc": "最快，适合实时字幕",
        "install": "pip install faster-whisper",
        # 评审BUG-04：改为 faster-whisper 目录布局下载（download_model），旧 ggml file_url 已移除
        "download_url": "https://hf-mirror.com/Systran/faster-whisper-tiny.en",
    },
    {
        "id": "whisper-small", "kind": "stt", "name": "Whisper Small",
        "backend": "Whisper 本地", "size": "486 MB", "quant": "int8",
        "desc": "速度与准确率平衡（默认）",
        "install": "pip install faster-whisper",
        "download_url": "https://hf-mirror.com/Systran/faster-whisper-small.en",
        # FEAT-R3-02：STT 主文件 model.bin 的 SHA-256
        "sha256": "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a",
    },
    {
        # M-01：file_url 一直是 ggml-large-v3-turbo.bin（1.5 GB），id/name/size 按实际内容改名对齐
        "id": "whisper-large-v3-turbo", "kind": "stt", "name": "Whisper Large V3 Turbo",
        "backend": "Whisper 本地", "size": "1.5 GB", "quant": "int8",
        "desc": "准确率接近 large-v3、速度快约 5 倍，需要较好的 CPU/GPU",
        "install": "pip install faster-whisper",
        "download_url": "https://hf-mirror.com/Systran/faster-whisper-large-v3-turbo",
    },
    # ---------- TTS ----------
    {
        "id": "en_US-lessac-medium", "kind": "tts", "name": "Piper en_US-lessac",
        "backend": "Piper", "size": "63 MB", "quant": "ONNX", "min_bytes": 57_000_000,
        "desc": "美式女声，Piper 官方音色",
        "install": "piper --model en_US-lessac-medium.onnx",
        "download_url": "https://hf-mirror.com/rhasspy/piper-voices/tree/main/en/en_US/lessac/medium",
        "file_url": "https://hf-mirror.com/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx",
        "json_url": "https://hf-mirror.com/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json",
        # FEAT-R3-02：主文件 .onnx 的 SHA-256
        "sha256": "5efe09e69902187827af646e1a6e9d269dee769f9877d17b16b1b46eeaaf019f",
    },
    {
        "id": "en_GB-alan-medium", "kind": "tts", "name": "Piper en_GB-alan",
        "backend": "Piper", "size": "63 MB", "quant": "ONNX",
        "desc": "英式男声，Piper 官方音色",
        "install": "piper --model en_GB-alan-medium.onnx",
        "download_url": "https://hf-mirror.com/rhasspy/piper-voices/tree/main/en/en_GB/alan/medium",
        "file_url": "https://hf-mirror.com/rhasspy/piper-voices/resolve/main/en/en_GB/alan/medium/en_GB-alan-medium.onnx",
        "json_url": "https://hf-mirror.com/rhasspy/piper-voices/resolve/main/en/en_GB/alan/medium/en_GB-alan-medium.onnx.json",
    },
    {
        "id": "en_US-amy-medium", "kind": "tts", "name": "Piper en_US-amy",
        "backend": "Piper", "size": "63 MB", "quant": "ONNX",
        "desc": "美式女声（Amy），语调自然",
        "install": "piper --model en_US-amy-medium.onnx",
        "download_url": "https://hf-mirror.com/rhasspy/piper-voices/tree/main/en/en_US/amy/medium",
        "file_url": "https://hf-mirror.com/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx",
        "json_url": "https://hf-mirror.com/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx.json",
    },
]

# 下载任务状态表：id -> {"percent": 0-100, "done": bool, "size": int}
DOWNLOADS = {}
DOWNLOADS_LOCK = threading.Lock()

# FIX-03：HF 镜像常量 + 链接改写工具（国内直连 huggingface.co 失败率高）
HF_MIRROR = "https://hf-mirror.com"


def hf_mirror(url):
    """把 huggingface.co 资源链接改写到 hf-mirror（国内可用）；非 HF 链接原样返回。"""
    if not url:
        return url
    return url.replace("https://huggingface.co/", HF_MIRROR + "/", 1)


def tts_voice_urls(mid):
    """TTS 音色的必需文件清单：[(url, dest_name)]。.json 自动由 file_url 派生
    （lessac/amy 原缺 json_url → 音色装不完整、下拉不可选）。"""
    m = next((x for x in MODELS if x["id"] == mid), None)
    if not m or m.get("kind") != "tts" or not m.get("file_url"):
        return []
    onnx = m["file_url"]
    js = m.get("json_url") or (onnx + ".json")
    return [
        (hf_mirror(onnx), f"{mid}.onnx"),
        (hf_mirror(js), f"{mid}.onnx.json"),
    ]

# 内置 TTS 声库的默认文件名（piper 官方命名），供 find_tts_voice 使用
TTS_VOICE_FILES = {
    "en_US-lessac-medium": "en_US-lessac-medium.onnx",
    "en_GB-alan-medium": "en_GB-alan-medium.onnx",
    "en_US-amy-medium": "en_US-amy-medium.onnx",
}

# ---------- 评审BUG-04（P0-4）：STT 统一 faster-whisper 本地目录布局 ----------
# models/stt/<model_id>/ 下必须有 model.bin + config.json + tokenizer.json + vocabulary.txt
# （旧版 ggml 平铺 .bin 文件 faster-whisper 无法加载 → 标记 legacy，提示重新下载）
DEFAULT_STT_MODEL = "whisper-small"
# 模型 id → faster-whisper 仓库名（仅用于下载 download_model；加载一律传本地目录字符串）
STT_FW_NAMES = {
    "whisper-tiny": "tiny.en",
    "whisper-small": "small.en",
    "whisper-large-v3-turbo": "large-v3-turbo",
    # 旧 id 兼容：内容即 turbo
    "whisper-large-v3": "large-v3-turbo",
}
# 旧版 ggml 平铺文件（不兼容新版引擎）→ legacy 标记与一键清理用
LEGACY_STT_FILES = {
    "whisper-tiny": "models/stt/whisper-tiny.bin",
    "whisper-small": "models/stt/whisper-small.bin",
    "whisper-large-v3-turbo": "models/stt/whisper-large-v3.bin",
    "whisper-large-v3": "models/stt/whisper-large-v3.bin",
}

def stt_dir(model_id):
    """本地 faster-whisper 模型目录（评审BUG-04：目录名 = 模型清单 id）。"""
    return MODELS_DIR / "stt" / model_id

def stt_model_ready(p):
    """目录布局完整性校验：4 个必需文件都在且非空才算可用（评审BUG-04）。"""
    need = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
    try:
        return p.is_dir() and all((p / f).is_file() and (p / f).stat().st_size > 0 for f in need)
    except OSError:
        return False

def stt_legacy_path(model_id):
    """旧版 ggml 文件路径（存在且非空则返回，供 legacy 标记与清理）。"""
    rel = LEGACY_STT_FILES.get(model_id)
    if not rel:
        return None
    p = ROOT / rel
    return p if p.exists() and p.stat().st_size > 0 else None

def find_stt_model(model_id=None):
    """返回本地 faster-whisper 目录；未指定时回落默认模型（评审BUG-04）。
    旧 ggml .bin 不再兜底——faster-whisper 加载不了，状态接口标 legacy:true。"""
    model_id = model_id or DEFAULT_STT_MODEL
    p = stt_dir(model_id)
    return p if stt_model_ready(p) else None

def stt_installed_paths():
    """列出 models/stt/ 下布局完整的模型目录（供 /api/models/status 与 ping 用）。"""
    paths = {}
    d = MODELS_DIR / "stt"
    if d.is_dir():
        for sub in sorted(d.iterdir()):
            if sub.is_dir() and stt_model_ready(sub):
                paths[sub.name] = sub
    return paths


def _status_one(m, stt_paths):
    """/api/models/status 单个模型的安装状态判定。

    文档 02 §4（FIX-M00）：installed/incomplete 委托 model_integrity.assess_model
    （唯一判定来源）；本函数只保留 legacy（旧版 ggml 平铺文件）与 local_path
    展示字段的组装，删除独立的大小阈值逻辑。"""
    mid = m["id"]
    kind = m["kind"]
    from model_integrity import assess_model
    a = assess_model(m)
    out = {"id": mid, "installed": a.usable, "incomplete": a.status == "incomplete",
           "status": a.status, "reason": a.reason,
           "actual_bytes": a.actual_bytes, "expected_bytes": a.expected_bytes}
    if kind == "stt":
        p = stt_paths.get(mid) or stt_dir(mid)
        out["local_path"] = str(p) if a.usable else None
        legacy = stt_legacy_path(mid)
        if not a.usable and legacy:
            out["legacy"] = True
            out["local_path"] = str(legacy)
            if a.status == "missing" and "旧版" not in (out["reason"] or ""):
                out["reason"] = out["reason"] + "（旧版语音模型文件不兼容新版引擎，请重新下载）"
        return out
    if kind == "tts":
        p = model_local_path(mid)
        out["local_path"] = str(p) if (p and p.exists()) else None
        return out
    # LLM
    p = model_local_path(mid)
    out["local_path"] = str(p) if (p and p.exists()) else None
    if a.status == "incomplete" and "续传" in (a.reason or ""):
        out["size"] = a.actual_bytes
    return out


def stt_official_name(model_id, path):
    """把模型 id 映射成 faster-whisper 官方仓库名（评审BUG-04 后仅剩校验用途；
    服务端加载一律传本地目录字符串，不再映射仓库名）。"""
    if model_id in STT_FW_NAMES:
        return STT_FW_NAMES[model_id]
    raise ValueError(f"未知的 STT 模型 id：{model_id}（不在 STT_FW_NAMES 清单里，请在模型库选择已有模型）")


def model_local_path(mid):
    """模型下载后的本地路径（按 kind 分目录）。"""
    for m in MODELS:
        if m["id"] == mid:
            safe = m["id"].replace(":", "-").replace("/", "-")
            if m["id"].endswith("gguf"):
                ext = ".gguf"
            elif m["kind"] == "tts":
                ext = ".onnx"
            else:
                ext = ".bin"
            return MODELS_DIR / m["kind"] / (safe + ext)
    return None


def parse_size_bytes(size_str):
    """解析 size 字段（如 '1.9 GB' / '75 MB'）为近似字节数。"""
    if not size_str:
        return 0
    # 提取数字和单位
    m = re.search(r'([\d.]+)\s*(GB|MB|KB)', size_str.strip(), re.IGNORECASE)
    if not m:
        return 0
    num = float(m.group(1))
    unit = m.group(2).upper()
    if unit == "GB":
        return int(num * 1024 ** 3)
    elif unit == "MB":
        return int(num * 1024 ** 2)
    elif unit == "KB":
        return int(num * 1024)
    return 0


def download_space_guard(m):
    """FIX-15：下载前磁盘空间护栏。返回 (need, free, ok)。
    文档 02 §8（M-20）：need = 期望字节×1.05 + 500MB（bytes 精确后不再低估，
    .part 续传与改名都需要额外空间）；free 拿不到（盘符异常）时放行下载。"""
    exp = m.get("bytes") or parse_size_bytes(m.get("size", ""))
    need = int(exp * 1.05) + 500 * 1024 * 1024
    try:
        free = shutil.disk_usage(MODELS_DIR).free
    except OSError:
        return need, None, True
    return need, free, free >= need


def expected_download_bytes(m):
    """FIX-15：模型文件的期望字节数。优先 MODELS 里写死的 bytes 字段；
    否则 HEAD 探测下载源拿 Content-Length；都拿不到 → None（跳过精确校验，
    下载器自身的「收满 total 才算完成」仍是底线）。"""
    if m.get("bytes"):
        return int(m["bytes"])
    url = m.get("file_url") or ""
    if not url:
        return None
    try:
        # FIX-03 同口径：hf-mirror 对无 UA 的请求回 403（见 download_file 注释），
        # 不带 UA 会让 HEAD 探测必失败 → 期望字节数永远为 None、精确校验被静默跳过
        req = urllib.request.Request(url, method="HEAD",
                                     headers={"User-Agent": "SpeakThread/1.0 (Python urllib)"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            n = int(resp.headers.get("Content-Length") or 0)
            return n or None
    except Exception:
        return None


def llm_model_in_use(mid):
    """FIX-15：待删除的模型是否正被 llama-server 加载/即将被启动脚本拉起。
    判定口径：data/model_config.json 的 llm.file 是唯一启动依据（start.bat /
    dev_start.ps1 / 热切换都按它走）——存在就只看它；缺失/损坏时才回落老口径：
    环境变量 LLM_MODEL → start.bat 字面量 set "MODEL=..." → 默认 3B。
    命中 → 拒绝删除（409 MODEL_IN_USE），避免热删正在 mmap 的 GGUF。"""
    dest = model_local_path(mid)
    if not dest:
        return False
    candidates = []
    cfg_ok = False
    try:
        cfg = json.loads((DATA_DIR / "model_config.json").read_text(encoding="utf-8"))
        f = (cfg.get("llm") or {}).get("file") or ""
        if f:
            candidates.append(f)
            cfg_ok = True
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
    if not cfg_ok:
        env = (os.environ.get("LLM_MODEL") or "").strip()
        if env:
            candidates.append(env)
        try:
            bat = (ROOT / "start.bat").read_text(encoding="ascii", errors="ignore")
            # 只认字面量路径（.gguf 后缀、不含 % 批处理变量）；新版 start.bat 的
            # for 循环里有 set "MODEL=%%i" 占位符，不能当作模型路径
            for mm in re.finditer(r'set\s+"MODEL=([^"]+)"', bat):
                v = mm.group(1).strip()
                if v and '%' not in v and v.lower().endswith('.gguf'):
                    candidates.append(v)
        except OSError:
            pass
        # 无任何来源（新机器还没有 model_config.json）→ 按启动脚本兜底口径视作 3B 在用
        if not candidates:
            candidates.append("models\\llm\\qwen2.5-3b-gguf.gguf")
    for c in candidates:
        try:
            if Path(c).resolve() == dest.resolve():
                return True
            # start.bat 里是相对路径时按 ROOT 解析
            if not Path(c).is_absolute() and (ROOT / c).resolve() == dest.resolve():
                return True
        except OSError:
            if Path(c).name == dest.name:
                return True
    return False


def _dir_bytes(p):
    """目录内全部文件字节数之和（目录不存在 / 无文件 → 0）。"""
    total = 0
    if not p.is_dir():
        return 0
    for f in p.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total


def model_actual_path(m):
    """模型的真实本地路径（考虑 STT 别名映射，供展示/统计用）。

    背景瑕疵修复：model_local_path 按 id 拼路径，STT 的 id（如
    whisper-large-v3-turbo）与磁盘文件名（whisper-large-v3.bin，
    见 STT_MODEL_ALIASES）不一致 → 拼出的路径不存在，disk_bytes 恒为 0。
    这里与 installed 判定同口径：STT 走 find_stt_model（文件或官方目录），
    TTS/LLM 走 model_local_path，找不到 → None。
    """
    if m["kind"] == "stt":
        return find_stt_model(m["id"])
    p = model_local_path(m["id"])
    if p and p.exists():
        return p
    return None


def model_disk_bytes(m):
    """实际占用磁盘大小（供前端卡片显示）。

    - STT：find_stt_model 命中——平铺 .bin 取文件大小；官方目录（tiny.en 等）取目录内全部文件之和
    - TTS：.onnx 主文件 + 配套 .onnx.json 一起计入
    - LLM：.gguf 文件字节数
    """
    p = model_actual_path(m)
    if not p:
        return 0
    if p.is_dir():
        return _dir_bytes(p)
    total = 0
    try:
        total += p.stat().st_size
    except OSError:
        return 0
    if m["kind"] == "tts":
        j = p.with_suffix(".onnx.json")
        if j.exists():
            try:
                total += j.stat().st_size
            except OSError:
                pass
    return total


def model_public(m):
    """把内部模型定义映射成前端需要的字段。
    文档 02 §4（FIX-M00）：installed/incomplete 走 model_integrity.assess_model
    唯一判定，并附 status/reason/actual_bytes/expected_bytes 供卡片展示。"""
    ap = model_actual_path(m)
    from model_integrity import assess_model, verify_sha256
    a = assess_model(m)
    try:
        sha_ok = verify_sha256(m) if a.usable else None
    except Exception:
        sha_ok = None
    return {
        "id": m["id"],
        "sha256Ok": sha_ok,
        "kind": m["kind"],
        "name": m["name"],
        "backend": m.get("backend", ""),
        "size": m.get("size", ""),
        "quantization": m.get("quant", ""),
        "description": m.get("desc", ""),
        "install": m.get("install", ""),
        "url": m.get("download_url", ""),
        "file_url": m.get("file_url", ""),
        "installed": a.usable,
        "incomplete": a.status == "incomplete",
        "status": a.status,
        "reason": a.reason,
        "actual_bytes": a.actual_bytes,
        "expected_bytes": a.expected_bytes,
        # local_path / disk_bytes 与 installed 同口径（走 model_actual_path，
        # 含 STT 别名映射），修复「已安装但显示 0 B」的瑕疵
        "local_path": str(ap) if ap else None,
        "disk_bytes": model_disk_bytes(m),
        # 评审BUG-12：channel 区分本地可加载模型与 Ollama 外部服务条目
        "channel": m.get("channel", "local"),
        # 推荐位由 _mark_recommended 动态标记（已安装优先 + 硬件档位），
        # 清单里的静态 recommended 仅作为无安装时的档位兜底来源
        "recommended": False,
    }


# ---------- 评审BUG-12（P1-9）：模型库推荐位动态计算 ----------
_HW_GPU = None  # None=未探测；探测结果缓存（nvidia-smi 只跑一次）

def _hw_has_gpu():
    """是否有 NVIDIA GPU（供推荐位硬件档位判断；结果缓存，探测失败=无独显）。"""
    global _HW_GPU
    if _HW_GPU is None:
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                               capture_output=True, timeout=8)
            _HW_GPU = r.returncode == 0 and bool(r.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            _HW_GPU = False
    return _HW_GPU

def _size_bytes_guess(m):
    """把 "4.7 GB"/"75 MB" 这类标称大小解析成字节数（比较安装模型大小用）。"""
    mo = re.search(r"([\d.]+)\s*(GB|MB|KB|B)?", str(m.get("size") or ""))
    if not mo:
        return 0
    mult = {"GB": 1024 ** 3, "MB": 1024 ** 2, "KB": 1024, "B": 1, None: 1}[mo.group(2)]
    return int(float(mo.group(1)) * mult)

def recommend_llm_id(pubs=None):
    """本地对话模型（llama.cpp GGUF）的【唯一推荐口径】——模型库「推荐」标记、
    tools/model_launcher.py 启动回落、体检向导三处共用，不再各写一套
    （此前 UI 推荐 7B、启动器只认 3B，用户下完 7B 重启照样回落 3B）。

    规则：已安装且完整的本地 LLM 里取标称体积最大的；没装时按硬件档位：
    有独显 → qwen2.5-7b-gguf，否则 qwen2.5-3b-gguf；再依次兜底 3B / 7B / 清单首个。"""
    if pubs is None:
        pubs = [model_public(m) for m in MODELS]
    pool = [p for p in pubs if p.get("kind") == "llm" and p.get("channel", "local") == "local"]
    installed = [p for p in pool if p.get("installed") and not p.get("incomplete")]
    if installed:
        return max(installed, key=_size_bytes_guess)["id"]
    ids = {p["id"] for p in pool}
    order = ("qwen2.5-7b-gguf", "qwen2.5-3b-gguf") if _hw_has_gpu() else ("qwen2.5-3b-gguf", "qwen2.5-7b-gguf")
    for did in order:
        if did in ids:
            return did
    return pool[0]["id"] if pool else None


def _mark_recommended(pubs):
    """给 /api/models 的每类（llm/stt/tts）本地模型标恰好 1 个 recommended：

    口径（评审BUG-12）：
    - 已安装的本地模型优先（取标称体积最大的那个——纠错/识别质量更好）；
    - 没装时按硬件档位给默认候选：有独显 → 大杯（LLM qwen2.5-7b-gguf /
      STT whisper-small / TTS en_US-lessac-medium），无独显 → 小杯
      （LLM qwen2.5-3b-gguf）；
    - Ollama 渠道条目（channel=ollama）不参与推荐——不是本地可加载模型。
    - LLM 的推荐位统一走 recommend_llm_id()（启动器回落 / 体检向导同源）。
    """
    defaults = {
        "stt": DEFAULT_STT_MODEL,
        "tts": "en_US-lessac-medium",
    }
    for kind, did in defaults.items():
        pool = [p for p in pubs if p["kind"] == kind and p.get("channel") == "local"]
        installed = [p for p in pool if p.get("installed") and not p.get("incomplete")]
        pick = None
        if installed:
            pick = max(installed, key=_size_bytes_guess)
        elif did in {p["id"] for p in pool}:
            pick = next(p for p in pool if p["id"] == did)
        if pick:
            pick["recommended"] = True
    llm_id = recommend_llm_id(pubs)
    for p in pubs:
        if p["kind"] == "llm" and p["id"] == llm_id:
            p["recommended"] = True
            break


def model_installed(mid):
    # 文档 02 §4（FIX-M00）：完整性判定收进 model_integrity.assess_model 单一来源——
    # /api/models、/status、selfcheck、activate 四处结论一致（延迟 import 防循环）
    from model_integrity import assess_model_by_id
    a = assess_model_by_id(mid)
    return bool(a and a.usable)


def tts_incomplete(mid):
    """TTS 声库文件存在但缺配套 .onnx.json 或体积明显不足 → 不完整（无法合成）。
    NEW-03：体积校验——标称 63 MB 的模型只下了 2 MB 就断网，光看文件存在会误判
    「已安装」，用户点下载还被拦（model_installed=True）。min_bytes 取标称的 ~90%
    （onnx 量化模型体积波动小，90% 足够安全）。"""
    m = next((x for x in MODELS if x["id"] == mid and x["kind"] == "tts"), None)
    if not m:
        return False
    p = model_local_path(mid)
    if p and p.exists() and p.stat().st_size > 0:
        meta = p.with_suffix(".onnx.json")
        if not (meta.exists() and meta.stat().st_size > 0):
            return True
        return p.stat().st_size < int(m.get("min_bytes", 0))
    return False


def find_tts_voice(name):
    """在 models/tts/ 下按声库名精确匹配，无兜底（P0-7：不拿别的音色顶替）。
    - 指定了名字：只找精确名 / TTS_VOICE_FILES 文件名 / 名字.onnx；缺配套 .onnx.json 判不完整
    - 没指定名字（None/空）：回落默认音色 en_US-lessac-medium，找不到才报错
    """
    name = (name or "").strip()
    default = "en_US-lessac-medium"
    cands = [default, TTS_VOICE_FILES.get(default), default + ".onnx"] if not name else \
            [name, TTS_VOICE_FILES.get(name), name + ".onnx"]
    for cand in filter(None, cands):
        p = MODELS_DIR / "tts" / cand
        if p.exists() and p.stat().st_size > 0:
            # 配套 .onnx.json 必须存在（piper 合成依赖），缺则判不完整
            meta = p.with_suffix(".onnx.json")
            if meta.exists() and meta.stat().st_size > 0:
                return p
            return None
    return None


# ------------------------------------------------------------------
# 工具：转发 HTTP
# ------------------------------------------------------------------
def normalize_local_url(url):
    """本机回环地址归一：localhost / [::1] → 127.0.0.1（纯文本替换，不碰其它主机）。

    背景：Windows 上 localhost 先解析到 ::1，llama-server 只监听 127.0.0.1 →
    每次请求都要等 IPv6 连接失败再回退 IPv4，实测白等 2~3 秒
    （无模型时 /api/llm/chat + /api/llm/grammar 合计 5~7 秒才返回失败）。"""
    u = (url or "").strip()
    if not u:
        return u
    u = re.sub(r"^(https?://)localhost(?=[:/]|$)", r"\g<1>127.0.0.1", u, flags=re.I)
    u = re.sub(r"^(https?://)\[::1\](?=[:/]|$)", r"\g<1>127.0.0.1", u)
    u = re.sub(r"^(https?://)::1(?=[:/]|$)", r"\g<1>127.0.0.1", u)
    return u


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """R8 WP6（P2-10/B-07）：重定向逐跳复核——每一跳的 Location 都要过
    guard_redirect（禁元数据/链路本地/保留段、禁 https→http 降级、公网
    endpoint 禁止跳回环/私网）。违规时抛 URLError，http_forward 统一
    转成用户可读错误，不会跟着跳转探测内网。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            guard_redirect(req.full_url, newurl)
        except ValueError as e:
            raise urllib.error.URLError(f"已拦截不安全重定向：{e}") from e
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_SAFE_OPENER = urllib.request.build_opener(_SafeRedirectHandler())


def http_forward(method, url, data=None, headers=None, timeout=30):
    """转发一次 HTTP 请求，返回 (status, body_bytes, content_type)。

    审查优化：裸 urlopen 的异常（连不上/超时/HTTP 错误码）对用户不可读，
    统一转成带上下文的 RuntimeError；调用方已有 try/except，错误信息
    会经由 send_json 的 error 字段透传给前端。不自动重试：LLM/TTS 的
    POST 非幂等，本地服务连不上时重试只会拖慢失败反馈。
    R8 WP6：经 _SAFE_OPENER 走逐跳重定向复核（防外部服务借 302 探测本机）。
    """
    url = normalize_local_url(url)
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with _SAFE_OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "application/octet-stream")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:200].strip()
        raise RuntimeError(f"{url} 返回 HTTP {e.code}" + (f"：{detail}" if detail else "")) from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"无法连接 {url}：{getattr(e, 'reason', e)}（服务未启动或端口不对？）") from e


def download_file(url, dest, progress_cb=None, max_retries=3, cancel_check=None):
    """断点续传下载：已存在 .part 就从尾部继续；失败重试；完成后清理 .part。
    - progress_cb(done, total) 在下载过程中每推进 1% 回调一次（SSE 推送进度用）；
    - 重试耗尽仍不完整 → 明确报错，绝不把半截 .part 改名成正式模型文件。
    - NF-01：cancel_check() 返回真值即视为用户取消——每读一个 chunk 检查一次，
      取消时清理 .part 并抛 DownloadCancelledError（不参与重试）。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    done = part.stat().st_size if part.exists() else 0
    complete = False
    for attempt in range(max_retries):
        try:
            # FIX-03：hf-mirror 对无 UA 的请求回 403（实测 2026-12-30）——带上浏览器风格 UA
            headers = {"User-Agent": "SpeakThread/1.0 (Python urllib)"}
            if done:
                headers["Range"] = f"bytes={done}-"
            req = urllib.request.Request(url, headers=headers)
            resp = urllib.request.urlopen(req, timeout=60)
            status_code = resp.status
            content_range = resp.headers.get("Content-Range", "")
            content_length = resp.headers.get("Content-Length", "")
            # 先解析预期总大小：206 用 Content-Range 的 total，否则用 Content-Length
            total = 0
            if status_code == 206 and "/" in content_range:
                try:
                    total = int(content_range.split("/")[-1])
                except ValueError:
                    pass
            elif content_length:
                try:
                    total = int(content_length)
                except ValueError:
                    pass
            mode = "ab" if status_code == 206 else "wb"   # 服务端不支持 Range → 从头下载
            if status_code != 206:
                done = 0
            eof = False
            last_pct = -1
            with resp, open(part, mode) as f:
                while True:
                    chunk = resp.read(1024 * 256)
                    # NF-01：用户取消 → 清理半截 .part，抛取消异常（不进重试分支）
                    if cancel_check and cancel_check():
                        raise DownloadCancelledError("下载已取消")
                    if not chunk:
                        eof = True
                        break
                    f.write(chunk)
                    done += len(chunk)
                    # 进度回调节流：每推进 1% 最多回调一次（1.9GB 也就 ~100 次）
                    if progress_cb and total:
                        pct = int(done * 100 / total)
                        if pct != last_pct:
                            last_pct = pct
                            progress_cb(done, total)
            # 完成判定：有 total 则须收满；无 total（服务端不给长度）则流读完即算完成
            if eof and done and (not total or done >= total):
                complete = True
                break
            if not done:
                # 一个字节都没收到 → 走 except 重试（最后一次则抛出）
                raise RuntimeError("下载返回 0 字节")
            # done < total 且流已断 → 截断，重试
        except DownloadCancelledError:
            # NF-01：用户主动取消——立即清理 .part 并退出，不做断点重试
            if part.exists():
                safe_unlink(part)
            raise
        except Exception as e:
            if attempt < max_retries - 1:
                # P1#11 修复：保留 .part，下一轮从断点继续（原实现删除后从头再来，
                # 2GB 模型断网就得重头下载）。服务端若不支持 Range 会回 200 全量，
                # 上面 mode="wb" 分支自动退回全量下载，不会写坏文件。
                done = part.stat().st_size if part.exists() else 0
                print(f"[download] retry {attempt+1}/{max_retries}（从 {done} 字节续传）: {e}")
                # M-21：重试退避——原实现 3 次重试零间隔连续打完（瞬时故障也会秒败），
                # 指数退避 1s/2s/4s…（封顶 15s），网络抖动/镜像限流下才有恢复机会
                time.sleep(min(2 ** attempt, 15))
            else:
                # 最终失败：清理 .part 避免残留
                if part.exists():
                    safe_unlink(part)
                raise
    if not complete:
        # 重试耗尽仍不完整：报错并清理，绝不改名半截文件
        if part.exists():
            safe_unlink(part)
        raise RuntimeError(f"下载不完整（已重试 {max_retries} 次），请重新下载")
    # 下载完成后：.part 已写入完整数据 → rename 到 dest
    # P1#11 修复：rename 失败原实现静默吞掉，调用方随后 dest.stat() 直接崩；
    # 现在显式报错（保留 .part，重试时可续传）
    if part.exists():
        try:
            part.replace(dest)
        except OSError as e:
            raise RuntimeError(f"下载完成但改名为正式文件失败（{e}），请重试下载")


# ------------------------------------------------------------------
# 静态托管黑名单：只对外提供前端文件（index.html / css / js / 探针 html /
# data 下公开 JSON），模型、运行时、后端代码、日志、备份、私有数据一律拒绝
# ------------------------------------------------------------------
