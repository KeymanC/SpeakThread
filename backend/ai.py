# -*- coding: utf-8 -*-
"""SpeakThread 后端模块：ai（FIX-05 从 server.py 纯搬移拆分，逻辑零改动）"""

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


from common import ROOT, DATA_DIR, infer_backend  # noqa: F401,F403
from models import DEFAULT_STT_MODEL, stt_dir, find_stt_model, find_tts_voice, http_forward, normalize_local_url  # noqa: F401,F403

__all__ = ['llm_chat', '_STT', '_STT_LOCK', '_STT_CACHE', '_STT_CACHE_MAX', '_STT_INFER_LOCK', 'get_whisper', '_stt_self_test', 'WARM', '_WARM_LOCK', 'prewarm_models', 'warm_stt_async', 'warm_tts_async', 'rearm_model', 'reset_warm', '_TTS', '_TTS_LOCK', '_TTS_WAV_CACHE', '_TTS_WAV_BYTES', '_TTS_WAV_CACHE_MAX', '_TTS_WAV_CACHE_BYTES_MAX', '_TTS_WAV_LOCK', '_tts_cache_key', 'tts_cache_get', 'tts_cache_put', 'get_piper']

def llm_chat(endpoint, backend, model, messages, temperature=0.7, timeout=120, max_tokens=None):
    """统一 LLM 调用，返回回复文本。

    - llama.cpp / OpenAI 兼容后端：POST {endpoint}/v1/chat/completions
      （llama-server 的 model 用 --alias 指定的别名，如 qwen2.5-3b）
    - Ollama：POST {endpoint}/api/chat
    """
    endpoint = normalize_local_url(endpoint or "http://127.0.0.1:8080").rstrip("/")  # 统一默认地址为 llama.cpp 8080（localhost → 127.0.0.1，省掉 Windows 的 IPv6 回退等待）
    # BE-05：backend 推断收敛到 infer_backend()（KNOWN_PORTS 端口表）——
    # 显式参数优先；端口 11434 → Ollama，其余（8080/1234/8000 等）一律按
    # OpenAI 兼容处理，非标端口的 llama-server 不再误走 Ollama /api/chat。
    backend = infer_backend(endpoint, backend)
    # OpenAI 兼容后端统一走 /v1/chat/completions（llama-server / vLLM / LM Studio 都兼容）
    if backend and backend.lower() in ("llama.cpp", "openai", "lm studio", "vllm"):
        body = {"model": model, "stream": False, "temperature": temperature,
                "messages": messages}
        # 测试连接用最小 chat 探测：max_tokens=1 只生成一个 token，快速验证模型可用
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        _, resp_body, _ = http_forward(
            "POST", endpoint + "/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, timeout=timeout)
        data = json.loads(resp_body.decode("utf-8"))
        return ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
    body = {"model": model, "stream": False,
            "options": {"temperature": temperature}, "messages": messages}
    # BE-04：Ollama 生成长度走官方 options.num_predict 字段（原顶层 max_tokens
    # 是 OpenAI 字段名，Ollama 不识别 → 长度护栏实际无效）
    if max_tokens is not None:
        body["options"]["num_predict"] = int(max_tokens)
    _, resp_body, _ = http_forward(
        "POST", endpoint + "/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, timeout=timeout)
    data = json.loads(resp_body.decode("utf-8"))
    # Ollama 原生格式：顶层 message.content
    content = (data.get("message") or {}).get("content", "")
    if not content:
        # 兼容 OpenAI 格式响应：某些服务器（如 llama-server 的 /api/chat 兼容路由）
        # 返回 choices[].message，避免静默返回空串导致前端「empty reply」走演示回复
        content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
    if not content:
        raise ValueError(f"LLM 返回空回复或意外响应格式（endpoint={endpoint}）")
    return content


# ------------------------------------------------------------------
# 本地推理：faster-whisper（STT）与 piper-tts（TTS）
# 依赖按需加载：没装库时给出明确的安装提示，不影响其他功能
# ------------------------------------------------------------------
_STT = {"model": None, "path": None, "device": None}
_STT_LOCK = threading.Lock()   # 加载全程持锁：防止并发请求各自加载一份数 GB 模型
# P2 修复：模型缓存扩到 2 槽（path → model）——tiny ↔ small 来回切换不再每次触发完整重载
_STT_CACHE = {}
_STT_CACHE_MAX = 2
# BE-06：STT 推理互斥锁——faster-whisper 内部 CUDA stream 复用不并发安全，
# 并发 transcribe 会串扰/崩溃；/api/stt/transcribe 与 /api/score 两处推理全程持锁。
_STT_INFER_LOCK = threading.Lock()

def _stt_self_test(model):
    """FIX-12 预热自检：0.6s 静音 wav 跑一次完整转写（含 silero VAD onnx 加载与首帧）。
    必须消费生成器（惰性执行，构造不算数）。异常 → 吞掉返回 False（预热失败不影响
    懒加载兜底，与 get_whisper 内预热口径一致）。"""
    import io
    import wave
    import tempfile
    import os
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 9600)   # 0.6s @16k 静音
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name
    try:
        with open(tmp, "wb") as f:
            f.write(buf.getvalue())
        with _STT_INFER_LOCK:   # BE-06 口径：与首个真实请求互斥
            segs, _ = model.transcribe(tmp, language="en", beam_size=1, vad_filter=True)
            list(segs)          # ★ 消费生成器
        return True
    except Exception as e:
        print(f"[stt] 预热自检失败（不影响懒加载兜底）：{e}")
        return False
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass

def get_whisper(model_id=None):
    """加载 faster-whisper 模型（评审BUG-04：一律传本地目录字符串 + local_files_only，
    绝不传仓库名联网拉取；未指定模型时回落 DEFAULT_STT_MODEL）。"""
    model_id = model_id or DEFAULT_STT_MODEL
    path = find_stt_model(model_id)
    if not path:
        raise FileNotFoundError(
            f"未找到可用的本地语音识别模型 {model_id}。请到「设置 → 模型库」下载 Whisper 模型")
    _remember_stt(model_id)   # M-19：记录用户最近使用的 STT 模型（下次启动预热跟随它）
    key = str(path)
    with _STT_LOCK:
        cached = _STT_CACHE.get(key)
        if cached is not None:
            # BE-12：命中即移到队尾（dict 保序）——缓存语义从 FIFO 升级为 LRU，
            # 常用模型不再被「最早插入」规则误淘汰。
            # 修复：dict 对已存在键直接赋值【不会】改变顺序（位置保持插入序），
            # 必须先 pop 再插才能真的移到队尾，否则 LRU 语义名存实亡。
            _STT_CACHE.pop(key)
            _STT_CACHE[key] = cached
            _STT["model"], _STT["path"] = cached, key
            return cached
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise RuntimeError("缺少依赖：pip install faster-whisper")
        # FIX 2026-12-28 提速：优先 GPU（用户反馈语音转文字慢）；无 CUDA / 驱动异常
        # 时自动退回 CPU，不影响原有链路。local_files_only=True 保证离线可加载。
        # 2026-12-30 环境自愈：新电脑没装系统 CUDA Toolkit 时，把「一键修复」装的
        # nvidia pip wheel bin 目录加进 DLL 搜索路径（ctranslate2 走普通 LoadLibrary
        # 找 cuBLAS/cuDNN，需要 PATH；add_dll_directory 作双保险）。已装 Toolkit
        # 或未装 wheel 时为空操作，幂等无副作用（方案 A，env/test_cuda_a.py 实测通过）。
        try:
            sys.path.insert(0, str(ROOT / "env"))
            from cuda_setup import add_nvidia_dll_dirs
            _nv = add_nvidia_dll_dirs()
            if _nv:
                print(f"[stt] 已加入 nvidia wheel DLL 路径：{len(_nv)} 个目录")
        except Exception:
            pass
        model = None
        for device, ctype in (("cuda", "float16"), ("cpu", "int8")):
            try:
                model = WhisperModel(key, device=device, compute_type=ctype, local_files_only=True)
                _STT["device"] = device
                break
            except Exception as e:
                print(f"[stt] {device} 加载失败：{e}")
        if model is None:
            raise RuntimeError(f"语音识别模型加载失败：{path}")
        # 预热（FIX-12）：① 3s 正弦波跑一次**真实**转写——吸收 CTranslate2 首帧
        # 推理图编译/cuDNN 内核校准；必须消费生成器（transcribe 返回惰性生成器，
        # 旧实现只构造不消费 = 假预热，首次真实语音仍要 16.9s）；② 0.6s 静音 wav
        # 带 vad_filter=True——吸收 silero VAD onnx 加载与首帧。预热失败不影响识别本身。
        # BE-06：预热推理也持 _STT_INFER_LOCK，避免与首个真实请求并发串扰。
        try:
            import numpy as _np
            _buf = (0.02 * _np.sin(2 * _np.pi * 440.0 * _np.linspace(0, 3, 48000))).astype(_np.float32)
            with _STT_INFER_LOCK:
                _segs, _ = model.transcribe(_buf, language="en", beam_size=1)
                list(_segs)   # ★ 消费生成器，否则整段预热是空转
            _stt_self_test(model)   # VAD 预热（静音 → 无语音段，只验 VAD 加载与首帧）
        except Exception:
            pass
        _STT["model"] = model
        _STT["path"] = key
        _STT_CACHE[key] = model
        # 超过 2 个缓存槽 → 淘汰最早加载的一个（dict 保序）
        while len(_STT_CACHE) > _STT_CACHE_MAX:
            _STT_CACHE.pop(next(iter(_STT_CACHE)))
        return model


# ------------------------------------------------------------------
# FIX-04：模型预热（P0-04 首录 30s+ → 打开页面就静默加载）
# 只预热 whisper-small：tiny 识别质量差、large-v3 占显存大（风险表）。
# 预热失败不影响懒加载兜底：用户点麦克风时仍走 get_whisper 正常链路。
# LINGOLEAP_WARMUP=0 可整体关闭预热（省内存/显存）。
# ------------------------------------------------------------------
WARM = {}                      # {"stt": {"state": "idle|warming|ready|failed", "detail": ..., "ms": 预热耗时}}
_WARM_LOCK = threading.Lock()

# M-19：预热跟随「用户当前 STT 模型」——设置页选择变更（下次转写即生效），
# 启动时预热最近一次使用的模型；文件缺失/损坏回落 DEFAULT_STT_MODEL。
_STT_PREFS_FILE = DATA_DIR / "runtime" / "stt_prefs.json"

def _remember_stt(model_id):
    try:
        _STT_PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STT_PREFS_FILE.write_text(json.dumps({"sttModel": model_id}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass

def _last_stt():
    try:
        d = json.loads(_STT_PREFS_FILE.read_text(encoding="utf-8"))
        mid = d.get("sttModel") or ""
        return mid or None
    except (OSError, json.JSONDecodeError):
        return None

def _prewarm_stt_worker():
    """STT 预热线程体。M-19：跟随用户最近使用的模型（data/runtime/stt_prefs.json），
    没有记录或本地目录缺失时回落 whisper-small（tiny 质量差、large-v3 占显存大）。"""
    import time as _time
    t0 = _time.monotonic()
    mid = _last_stt()
    if not mid or not find_stt_model(mid):
        mid = DEFAULT_STT_MODEL
    with _WARM_LOCK:
        WARM["stt"] = {"state": "warming", "detail": f"加载 {mid} …", "ms": 0}
    try:
        get_whisper(mid)   # M-19：预热用户当前模型（不再是固定 DEFAULT_STT_MODEL）
        # FIX-12：get_whisper 内含真实转写预热（正弦波，消费生成器）+ VAD 自检，
        # 到此 state=ready 时首次真实语音已无需冷启动（验收：≤1.5s）
        with _WARM_LOCK:
            WARM["stt"] = {"state": "ready", "detail": "STT 已预热（含真实推理+VAD 自检）",
                           "ms": int((_time.monotonic() - t0) * 1000)}
    except Exception as e:
        with _WARM_LOCK:
            WARM["stt"] = {"state": "failed", "detail": _warm_detail("stt", e),
                           "ms": int((_time.monotonic() - t0) * 1000)}
        print(f"[warm] STT 预热失败（不影响懒加载兜底）：{e}")


def _warm_detail(kind, e):
    """FIX-R4-07（v0.7.12）：预热失败的一句话中文（不塞绝对路径 / ggml 等内部术语）；
    完整异常仍打印到后端控制台日志。"""
    s = str(e or "")
    low = s.lower()
    if "语音识别模型" in s:
        return "语音识别模型未安装（约 480MB）：到「设置 → 模型库」下载 Whisper Small"
    if kind == "tts" and ("音色" in s or "voice" in low or "onnx" in low or "piper" in low):
        return "英文音色未安装：到「设置 → 模型库」下载音色（约 63MB）"
    s = s.strip().replace("\n", " ")
    return (s[:60] + "…") if len(s) > 60 else (s or "未知原因")


def _prewarm_tts_worker():
    """TTS 预热线程体：加载默认音色并合成一段示例音频，吸收掉首次 TTS 等待。"""
    import time as _time
    t0 = _time.monotonic()
    with _WARM_LOCK:
        WARM["tts"] = {"state": "warming", "detail": "加载默认音色 …", "ms": 0}
    try:
        voice = get_piper()            # 默认音色 en_US-lessac-medium
        import io, wave as _wave
        buf = io.BytesIO()
        with _wave.open(buf, "wb") as wf:
            voice.synthesize_wav("Hello!", wf)   # 冷启动 2s 级，吸收掉首次 TTS 等待
        with _WARM_LOCK:
            WARM["tts"] = {"state": "ready", "detail": "TTS 已预热",
                           "ms": int((_time.monotonic() - t0) * 1000)}
    except Exception as e:
        with _WARM_LOCK:
            WARM["tts"] = {"state": "failed", "detail": _warm_detail("tts", e),
                           "ms": int((_time.monotonic() - t0) * 1000)}
        print(f"[warm] TTS 预热失败（不影响懒加载兜底）：{e}")


def warm_stt_async():
    """重新预热 STT（后台线程）。模型文件变化（下载完成/删除）后调用——
    启动时那次预热若因「模型未下载」失败，WARM['stt'] 会一直是 failed；
    下载完成必须显式重跑，否则 /api/health 与体检向导永远报旧状态。"""
    threading.Thread(target=_prewarm_stt_worker, name="prewarm-stt", daemon=True).start()


def warm_tts_async():
    """重新预热 TTS（后台线程）。"""
    threading.Thread(target=_prewarm_tts_worker, name="prewarm-tts", daemon=True).start()


def prewarm_models():
    """后台预热 STT + TTS。在 main() 里以守护线程调用，不阻塞启动。"""
    warm_stt_async()
    warm_tts_async()


def reset_warm(kind=None):
    """清掉某类（或全部）模型的已加载缓存 + 预热状态——删除模型文件后调用，
    避免继续用着已删除的内存副本，也让 /api/health 如实反映「未就绪」。"""
    global _TTS_WAV_BYTES   # 清空缓存必须同步清零字节计数（否则残留计数会让后续 put 立刻淘汰）
    kinds = (kind,) if kind else ("stt", "tts")
    if "stt" in kinds:
        with _STT_LOCK:
            _STT["model"], _STT["path"] = None, None
            _STT_CACHE.clear()
        with _WARM_LOCK:
            WARM["stt"] = {"state": "idle", "detail": "模型已删除，等待重新下载", "ms": 0}
    if "tts" in kinds:
        with _TTS_LOCK:
            _TTS["model"], _TTS["path"] = None, None
        with _TTS_WAV_LOCK:
            _TTS_WAV_CACHE.clear()
            _TTS_WAV_BYTES = 0
        with _WARM_LOCK:
            WARM["tts"] = {"state": "idle", "detail": "音色已删除，等待重新下载", "ms": 0}


def rearm_model(kind):
    """模型文件发生变化（下载完成）后重新预热：先清旧缓存/旧状态 → 后台重跑。"""
    if kind == "stt":
        with _STT_LOCK:
            # 只清失败缓存：同 path 的半成品已被新文件覆盖，旧 model 对象可能来自半截目录
            _STT["model"], _STT["path"] = None, None
            _STT_CACHE.clear()
        with _WARM_LOCK:
            WARM["stt"] = {"state": "idle", "detail": "检测到新下载的模型，准备预热 …", "ms": 0}
        warm_stt_async()
    elif kind == "tts":
        global _TTS_WAV_BYTES   # 同上：清缓存同步清零字节计数
        with _TTS_LOCK:
            _TTS["model"], _TTS["path"] = None, None
        with _TTS_WAV_LOCK:
            _TTS_WAV_CACHE.clear()
            _TTS_WAV_BYTES = 0
        with _WARM_LOCK:
            WARM["tts"] = {"state": "idle", "detail": "检测到新下载的音色，准备预热 …", "ms": 0}
        warm_tts_async()


_TTS = {"model": None, "path": None}
_TTS_LOCK = threading.Lock()   # 加载全程持锁：防止并发请求重复加载声库

# FIX-05（M2 前置，FEAT-05 依赖）：TTS 合成结果缓存 —— 同一 (text, voice, rate)
# 的 wav 只合成一次；重播 / 再次朗读直接命中（响应头 X-TTS-Cache: hit）。
# LRU 上限：条数 + 总字节双限，防长对话把内存吃满。
_TTS_WAV_CACHE = {}            # key -> wav bytes（dict 保序，即 LRU 序）
_TTS_WAV_BYTES = 0
_TTS_WAV_CACHE_MAX = 48        # 条数上限
_TTS_WAV_CACHE_BYTES_MAX = 32 * 1024 * 1024   # 总字节上限（32MB）
_TTS_WAV_LOCK = threading.Lock()

def _tts_cache_key(text, voice, rate):
    import hashlib
    return hashlib.sha256(f"{text}\x00{voice or ''}\x00{rate}".encode("utf-8")).hexdigest()

def tts_cache_get(key):
    with _TTS_WAV_LOCK:
        wav = _TTS_WAV_CACHE.get(key)
        if wav is not None:      # 命中 → 移到队尾（最近使用）
            _TTS_WAV_CACHE.pop(key)
            _TTS_WAV_CACHE[key] = wav
        return wav

def tts_cache_put(key, wav):
    global _TTS_WAV_BYTES
    with _TTS_WAV_LOCK:
        if key in _TTS_WAV_CACHE:
            _TTS_WAV_BYTES -= len(_TTS_WAV_CACHE.pop(key))
        _TTS_WAV_CACHE[key] = wav
        _TTS_WAV_BYTES += len(wav)
        # 双限淘汰：先按条数，再按总字节
        while len(_TTS_WAV_CACHE) > _TTS_WAV_CACHE_MAX:
            _TTS_WAV_BYTES -= len(_TTS_WAV_CACHE.pop(next(iter(_TTS_WAV_CACHE))))
        while _TTS_WAV_BYTES > _TTS_WAV_CACHE_BYTES_MAX and len(_TTS_WAV_CACHE) > 1:
            _TTS_WAV_BYTES -= len(_TTS_WAV_CACHE.pop(next(iter(_TTS_WAV_CACHE))))

def get_piper(voice_name=None):
    """加载 piper 声库（按声库缓存；换声库时重新加载）。"""
    path = find_tts_voice(voice_name)
    if not path:
        if voice_name:
            raise FileNotFoundError(f"声库 {voice_name} 未安装：models/tts/ 下找不到对应 .onnx，请在模型库页下载该音色")
        raise FileNotFoundError("默认音色 en_US-lessac-medium 未安装，请在模型库页下载该音色")
    try:
        # piper 2.x 改名为 piper_tts（旧 import piper 只报 DeprecationWarning）
        from piper_tts import PiperVoice
    except ImportError:
        raise RuntimeError("缺少依赖：pip install piper-tts")
    with _TTS_LOCK:
        if _TTS["model"] is not None and _TTS["path"] == str(path):
            return _TTS["model"]
        try:
            model = PiperVoice.load(str(path))
        except Exception as e:
            raise RuntimeError(f"{voice_name} 声库不完整（缺少 .onnx.json 配套文件或 .onnx 损坏）：{e}")
        _TTS["model"] = model
        _TTS["path"] = str(path)
        return model
