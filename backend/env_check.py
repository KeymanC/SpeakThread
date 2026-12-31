# -*- coding: utf-8 -*-
"""环境检测与修复（GET /api/env/check + POST /api/env/repair）。

设计：
- check：返回 JSON 体检报告（Python 版本、每个包的 import 结果和版本、
  llama-server 状态、CUDA 有无、模型文件清单），设置页进入时自动调用。
  模型清单部分口径统一（2026-12-31 P2）：委托 model_integrity.assess_model
  （FIX-M00 唯一判定来源），与 /api/models/status 结论一致——下了一半的
  文件不再显示 present，而是 missing + 原因。
- repair：pip 安装缺失依赖（requirements.lock.txt / 清华镜像，300s 超时）；
  有 N 卡且 CUDA wheels 缺失时另装 requirements.cuda.lock.txt（2026-12-31
  按机器适配：nvidia wheels 已从基础 lock 拆出，无卡机器不再多下 ~2GB）。
  修完失效 60s 缓存。注意：repair 目前只修「包」，不下载模型——模型缺失
  只能由用户在模型库手动下载（report 里 missing_models 带原因供前端提示）。
"""
import json
import os
import re
import sys
import time
import subprocess
import shutil
import urllib.parse
from pathlib import Path
from common import ROOT, ApiError, MODELS_DIR

# 项目根目录
PROJECT_ROOT = ROOT

# 环境状态文件
ENV_STATE_FILE = PROJECT_ROOT / "runtime" / "env_state.json"

# FIX-R2-20（升级 FIX-27 的 30s 桶缓存）：60 秒缓存 + ?force=1 绕过 + cached 字段。
# 体检含逐包 import 探测等重操作（实测 ~2s），设置页 Tab 反复进出时命中缓存 <50ms；
# repair 后主动失效；「重新检测」按钮走 ?force=1 拿实时报告。
_ENV_CACHE = {"at": 0.0, "data": None}
ENV_CACHE_TTL = 60

# Manifest 文件
MANIFEST_FILE = PROJECT_ROOT / "env" / "manifest.json"

# 依赖锁文件
REQUIREMENTS_FILE = PROJECT_ROOT / "env" / "requirements.lock.txt"
# CUDA 依赖锁文件（2026-12-31 拆分）：nvidia wheels 不在基础 lock 里，
# 只在有 NVIDIA 卡（compute_cap >= 5.0）且 wheel 缺失时安装——无卡机器
# 不再下载 ~2GB 无用 wheel。与 setup.ps1 第 4 步口径一致。
REQUIREMENTS_CUDA_FILE = PROJECT_ROOT / "env" / "requirements.cuda.lock.txt"

# Python 解释器
PYTHON_EXE = PROJECT_ROOT / "runtime" / "python" / "python.exe"

# 核心包列表（快速检测）
CORE_PACKAGES = [
    "faster_whisper",
    "piper_tts",
    "numpy",
    "onnxruntime",
    "av",
    "huggingface_hub",
    "ctranslate2",
]

# site-packages 目录（检测 nvidia pip wheel 的 DLL 用）
SITE_PACKAGES = PROJECT_ROOT / "runtime" / "python" / "Lib" / "site-packages"

# 可选包：nvidia pip wheel（这些包没有可 import 的 Python 模块，
# 检测方式 = 对应 DLL 文件是否存在）
NVIDIA_WHEELS = [
    ("nvidia-cublas-cu12", "nvidia/cublas/bin/cublas64_12.dll"),
    ("nvidia-cudnn-cu12", "nvidia/cudnn/bin/cudnn64_9.dll"),
    ("nvidia-cuda-nvrtc-cu12", "nvidia/cuda_nvrtc/bin/nvrtc64_120_0.dll"),
]


def _check_nvidia_wheel(pkg_name, dll_rel):
    """检测 nvidia pip wheel：直接看 DLL 文件在不在。"""
    dll = SITE_PACKAGES / dll_rel
    exists = dll.exists()
    return {
        "name": pkg_name,
        "installed": exists,
        "version": None,
        "dll": str(dll),
        "error": None if exists else f"{dll_rel} 不存在（pip 未安装）",
    }


def _load_manifest():
    """加载 manifest.json，失败则返回 None。"""
    if not MANIFEST_FILE.exists():
        return None
    try:
        # utf-8-sig：兼容带 BOM（PowerShell 5.1 的 Get-Content 需要 BOM 才能
        # 正确读中文）与不带 BOM 两种写法。
        with open(MANIFEST_FILE, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return None


def _load_env_state():
    """加载 env_state.json（setup.ps1 写的），失败则返回 None。
    用 utf-8-sig：兼容带 BOM（PS 5.1 Set-Content 默认写 BOM）与不带 BOM 两种。"""
    if not ENV_STATE_FILE.exists():
        return None
    try:
        with open(ENV_STATE_FILE, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return None


def _check_python():
    """检测 Python 版本和路径。"""
    if not PYTHON_EXE.exists():
        return {"exists": False, "version": None, "path": str(PYTHON_EXE)}
    try:
        result = subprocess.run([str(PYTHON_EXE), "--version"],
                               capture_output=True, text=True, timeout=5)
        version = result.stdout.strip() if result.returncode == 0 else None
        return {"exists": True, "version": version, "path": str(PYTHON_EXE)}
    except Exception:
        return {"exists": True, "version": None, "path": str(PYTHON_EXE)}


def _check_package(pkg_name):
    """检测单个包能否 import，并尝试获取版本（FIX-R3-11：__version__ 缺失时回退
    importlib.metadata 查分发包版本；都拿不到 → None，不再输出字面量 'unknown'）。"""
    if not PYTHON_EXE.exists():
        return {"name": pkg_name, "importable": False, "version": None, "error": "python not found"}
    dist = {"piper_tts": "piper-tts"}.get(pkg_name, pkg_name.replace("_", "-"))
    code = (
        f"import importlib.metadata as md, {pkg_name}\n"
        f"v = getattr({pkg_name}, '__version__', None)\n"
        f"if not v:\n"
        f"    try: v = md.version('{dist}')\n"
        f"    except Exception: v = None\n"
        f"print(v or '')\n"
    )
    try:
        result = subprocess.run([str(PYTHON_EXE), "-c", code],
                               capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            version = (result.stdout.strip() or None)
            return {"name": pkg_name, "importable": True, "version": version, "error": None}
        else:
            error = result.stderr.strip()[:200] if result.stderr else "import failed"
            return {"name": pkg_name, "importable": False, "version": None, "error": error}
    except subprocess.TimeoutExpired:
        return {"name": pkg_name, "importable": False, "version": None, "error": "timeout"}
    except Exception as e:
        return {"name": pkg_name, "importable": False, "version": None, "error": str(e)}


def _check_cuda():
    """检测 CUDA 环境（复用 env/cuda_setup.py 的逻辑）。"""
    # 先尝试 import cuda_setup
    try:
        sys.path.insert(0, str(PROJECT_ROOT / "env"))
        from cuda_setup import get_cuda_status
        return get_cuda_status()
    except ImportError:
        # cuda_setup.py 不存在，回退到简单检测
        return {
            "nvidia_smi": shutil.which("nvidia-smi") is not None,
            "gpu_name": None,
            "gpu_memory_mb": None,
            "cuda_path": os.environ.get("CUDA_PATH") or os.environ.get("CUDA_HOME"),
            "nvidia_pip_installed": False,
            "nvidia_pip_packages": [],
            "cuda_ready": False,
            "message": "cuda_setup.py not found",
        }


def _check_llama_cpp():
    """检测 llama-server 可执行文件。"""
    manifest = _load_manifest()
    if not manifest:
        return {"cuda_exists": False, "cpu_exists": False}

    llama_dir = PROJECT_ROOT
    cuda_dir = llama_dir / manifest["llama_cpp"]["cuda_dir"]  # manifest 里已含 "llama.cpp/" 前缀
    cpu_dir = llama_dir / manifest["llama_cpp"]["cpu_dir"]
    server_name = manifest["llama_cpp"]["server_exe"]

    return {
        "cuda_exists": (cuda_dir / server_name).exists(),
        "cpu_exists": (cpu_dir / server_name).exists(),
        "cuda_path": str(cuda_dir / server_name),
        "cpu_path": str(cpu_dir / server_name),
    }


def _check_models():
    """检测模型文件（只查存在性 + 委托唯一判定来源，不自动下载大模型）。

    2026-12-31 修复（P2-3）：区分「必装」与「可选」——
    - LLM：任一 gguf 存在即算有可用对话模型（any_of 语义，不再只认 3B 一个文件名）；
    - STT：required（whisper-small）缺了才算缺；whisper-tiny 等是可选项；
    - TTS：required（en_US-lessac-medium）缺了才算缺；amy / alan 音色是可选项。
    可选未装只进 optional_missing（前端灰字提示），不报 ⚠️ 不触发「有缺失项」。

    2026-12-31 修复（P2）：口径统一——present/missing 不再只看文件存在性，
    改走 model_integrity.assess_model（FIX-M00 唯一判定来源，字节校验 /
    配套文件校验），使本体检与 /api/models/status 对同一模型的结论一致：
    - usable → present；incomplete → missing（原因进 missing_reasons，
      前端提示「重新下载」）；missing → 原口径 missing（原因「未下载」）。
    missing/present 仍保持纯名字列表（前端 env.js 与既有测试按名字断言），
    assess 明细放 details、原因放 missing_reasons 两个附加字段。
    清单映射：MODELS 条目 id = 文件名（LLM/STT）或音色名（TTS），
    manifest 里出现的条目一律走 assess；manifest 里没有的名字回落存在性
    （保持原行为，供离线/无网络时兜底）。Ollama 渠道条目 assess 判 missing，
    但不在 manifest 里 → 不进体检（与旧口径一致）。
    """
    manifest = _load_manifest()
    empty = {"missing": [], "present": [], "optional_missing": [], "details": [], "missing_reasons": {}}
    if not manifest:
        return {"llm": dict(empty), "stt": dict(empty), "tts": dict(empty)}

    models_manifest = manifest.get("models", {})

    # FIX-M00（P2 口径统一）：完整性判定委托 model_integrity.assess_model
    from model_integrity import assess_model, ModelAssessment
    from models import MODELS
    _by_id = {m["id"]: m for m in MODELS}

    def _assess(model_id, kind):
        """按清单条目 id 取 MODELS 条目并 assess；清单里没有 → None（回落存在性口径）。
        注意：入参是 MODELS 里的 id（不是 manifest 的文件名）——LLM 的 manifest
        files 是带 .gguf 的文件名，而 MODELS id 是不带后缀的词干，二者不同（见下）。"""
        m = _by_id.get(model_id)
        if m is None:
            return None
        return assess_model(m)

    # LLM
    llm_info = models_manifest.get("llm", {})
    llm_dir = PROJECT_ROOT / llm_info.get("dir", "models/llm")
    llm_files = llm_info.get("files", [])
    llm_required = llm_info.get("required") or llm_files
    # 口径统一：usable → present；incomplete/missing → missing（原因进 missing_reasons）
    # 映射修复（2026-12-31）：manifest 的 files 是文件名（qwen2.5-7b-gguf.gguf），
    # MODELS 的 id 是词干（qwen2.5-7b-gguf）。assess 按 id 查 → 用文件名去掉
    # .gguf 后缀当 id；details/missing 仍用文件名（前端按文件名展示与断言）。
    llm_present, llm_missing, llm_details, llm_reasons = [], [], [], {}
    for f in llm_files:
        model_id = f[:-5] if f.endswith(".gguf") else f
        a = _assess(model_id, "llm")
        if a is None:
            if (llm_dir / f).exists():
                llm_present.append(f)
                llm_details.append({"name": f, "status": "present", "reason": ""})
            else:
                llm_missing.append(f)
                llm_reasons[f] = "未下载"
            continue
        llm_details.append({"name": f, "status": a.status, "reason": a.reason,
                            "actual_bytes": a.actual_bytes, "expected_bytes": a.expected_bytes})
        if a.usable:
            llm_present.append(f)
        else:
            llm_missing.append(f)
            llm_reasons[f] = a.reason or "文件不完整，请重新下载"
    # 「任一」语义：任一必装清单里的文件 usable 就不缺（incomplete 不算可用）
    if llm_info.get("any_of") or len(llm_required) != 1:
        usable_ids = {d["name"] for d in llm_details if d["status"] == "usable"}
        if usable_ids & set(llm_required):
            llm_missing, llm_reasons = [], {}
        else:
            # P2 口径统一补充（2026-12-31）：无可用项时不再把细节全部折叠成一句
            # 占位语——磁盘上已存在但不完整的文件必须保留具体文件名与「请重新下载」
            # 原因（前端要针对下到一半的文件提示重下）。全都没下载才回落原占位语。
            incomplete = [d for d in llm_details if d["status"] == "incomplete"]
            if incomplete:
                llm_missing = [d["name"] for d in incomplete]
                llm_reasons = {d["name"]: d["reason"] or "文件不完整，请重新下载"
                               for d in incomplete}
            else:
                llm_missing = ["任一对话模型 gguf（推荐 qwen2.5-7b-gguf）"]
                llm_reasons["任一对话模型 gguf（推荐 qwen2.5-7b-gguf）"] = "未下载"

    # STT
    stt_info = models_manifest.get("stt", {})
    stt_dir = PROJECT_ROOT / stt_info.get("dir", "models/stt")
    stt_models = stt_info.get("models", [])
    stt_required = stt_info.get("required") or stt_models
    stt_present, stt_missing, stt_details, stt_reasons, stt_optional_missing = [], [], [], {}, []
    for mname in stt_models:
        a = _assess(mname, "stt")
        if a is None:
            if (stt_dir / mname / "config.json").exists():
                stt_present.append(mname)
                stt_details.append({"name": mname, "status": "present", "reason": ""})
            elif mname in stt_required:
                stt_missing.append(mname)
                stt_reasons[mname] = "未下载"
            else:
                stt_optional_missing.append(mname)
            continue
        stt_details.append({"name": mname, "status": a.status, "reason": a.reason})
        if a.usable:
            stt_present.append(mname)
        elif mname in stt_required:
            stt_missing.append(mname)
            stt_reasons[mname] = a.reason or "文件不完整，请重新下载"
        else:
            stt_optional_missing.append(mname)

    # TTS
    tts_info = models_manifest.get("tts", {})
    tts_dir = PROJECT_ROOT / tts_info.get("dir", "models/tts")
    tts_voices = tts_info.get("voices", [])
    tts_required = tts_info.get("required") or tts_voices
    tts_present, tts_missing, tts_details, tts_reasons, tts_optional_missing = [], [], [], {}, []
    for vname in tts_voices:
        a = _assess(vname, "tts")
        if a is None:
            if (tts_dir / f"{vname}.onnx").exists():
                tts_present.append(vname)
                tts_details.append({"name": vname, "status": "present", "reason": ""})
            elif vname in tts_required:
                tts_missing.append(vname)
                tts_reasons[vname] = "未下载"
            else:
                tts_optional_missing.append(vname)
            continue
        tts_details.append({"name": vname, "status": a.status, "reason": a.reason})
        if a.usable:
            tts_present.append(vname)
        elif vname in tts_required:
            tts_missing.append(vname)
            tts_reasons[vname] = a.reason or "文件不完整，请重新下载"
        else:
            tts_optional_missing.append(vname)

    return {
        "llm": {"present": llm_present, "missing": llm_missing, "optional_missing": [],
                "details": llm_details, "missing_reasons": llm_reasons,
                "dir": str(llm_dir), "auto_download": llm_info.get("auto_download", False)},
        "stt": {"present": stt_present, "missing": stt_missing,
                "optional_missing": stt_optional_missing, "details": stt_details,
                "missing_reasons": stt_reasons,
                "dir": str(stt_dir), "auto_download": stt_info.get("auto_download", False)},
        "tts": {"present": tts_present, "missing": tts_missing,
                "optional_missing": tts_optional_missing, "details": tts_details,
                "missing_reasons": tts_reasons,
                "dir": str(tts_dir), "auto_download": tts_info.get("auto_download", False)},
    }


def _build_report():
    """生成完整的环境体检报告（纯函数，不发送 HTTP）。"""
    manifest = _load_manifest()
    env_state = _load_env_state()

    report = {
        "timestamp": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
        "platform": "win-x64",
        "manifest_loaded": manifest is not None,
        "env_state_loaded": env_state is not None,
        "python": _check_python(),
        "packages": {
            "core": [_check_package(pkg) for pkg in CORE_PACKAGES],
            "optional": [_check_nvidia_wheel(pkg, dll) for pkg, dll in NVIDIA_WHEELS],
        },
        "cuda": _check_cuda(),
        "llama_cpp": _check_llama_cpp(),
        "models": _check_models(),
        "missing_packages": [],
        "missing_models": {
            "llm": [],
            "stt": [],
            "tts": [],
        },
    }

    # 汇总缺失项
    for pkg_info in report["packages"]["core"]:
        if not pkg_info["importable"]:
            report["missing_packages"].append(pkg_info["name"])

    for category in ["llm", "stt", "tts"]:
        report["missing_models"][category] = report["models"][category]["missing"]

    # 从 env_state 补充信息（FIX-R3-09：不再以 env_state 之名混入实时报告——
    # 实时状态以 models/python/packages/cuda/llama_cpp 为准；安装时快照改名
    # setup_snapshot 并标 stale，仅供参考）
    if env_state:
        snap = dict(env_state)
        stale = False
        try:
            live = {k: sorted(report["models"][k]["missing"]) for k in ("llm", "stt", "tts")}
            snap_m = {"llm": sorted(env_state.get("missing_llm_models") or []),
                      "stt": sorted(env_state.get("missing_stt_models") or []),
                      "tts": sorted(env_state.get("missing_tts_voices") or [])}
            if snap_m != live:
                stale = True
            lc = report.get("llama_cpp") or {}
            live_lc = bool(lc.get("cuda_exists") or lc.get("cpu_exists"))
            if env_state.get("llama_cpp_installed") is not None and \
                    bool(env_state.get("llama_cpp_installed")) != live_lc:
                stale = True
        except Exception:
            stale = True
        snap["stale"] = stale
        report["setup_snapshot"] = snap

    return report


def env_check(self, path):
    """GET /api/env/check（路由分发调用：接收 self 和 path）。
    FIX-R2-20：60s 缓存命中返回 cached:true；?force=1 绕过缓存（cached:false）；
    repair 后主动失效；首次进入设置页仍实时检测。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
    force = (qs.get("force") or [""])[0].lower() in ("1", "true", "yes")
    now = time.time()
    if not force and _ENV_CACHE["data"] is not None and now - _ENV_CACHE["at"] < ENV_CACHE_TTL:
        cached = dict(_ENV_CACHE["data"])
        cached["cached"] = True
        self.send_json(cached)
        return
    report = _build_report()
    report["cached"] = False
    _ENV_CACHE["at"] = now
    _ENV_CACHE["data"] = report
    self.send_json(report)


def env_repair(self, path, raw):
    """POST /api/env/repair（路由分发调用：接收 self, path, raw）。"""
    # FIX-R2-20：修复后结果必变——先失效 60s 缓存，随后的重检拿真实报告
    _ENV_CACHE["at"] = 0.0
    _ENV_CACHE["data"] = None
    report = _build_report()  # 先检测

    # 如果 Python 不存在，无法修复
    if not report["python"]["exists"]:
        self.send_json({"error": "Python 未安装，请先运行 setup.ps1", "code": "PYTHON_MISSING"}, 500)
        return

    pip_mirror = "https://pypi.tuna.tsinghua.edu.cn/simple"
    manifest = _load_manifest()
    if manifest:
        pip_mirror = manifest.get("pip_mirror", pip_mirror)

    # 组装要执行的 pip 安装（2026-12-31 按机器适配）：
    # 1) 核心依赖缺失 -> 基础 lock（不含 nvidia wheels）
    # 2) 有 N 卡 + wheel 缺失 + 算力 >= 5.0 -> CUDA lock（与 setup.ps1 第 4 步同口径）
    installs = []  # [(标签, 命令列表)]
    missing = report["missing_packages"]
    if missing:
        if REQUIREMENTS_FILE.exists():
            # 用 requirements.lock.txt 安装（更可靠）
            installs.append(("core", [str(PYTHON_EXE), "-m", "pip", "install", "-r",
                                      str(REQUIREMENTS_FILE), "-i", pip_mirror,
                                      "--no-warn-script-location"]))
        else:
            # 没有 lock 文件，只装缺失的包
            installs.append(("core", [str(PYTHON_EXE), "-m", "pip", "install"]
                             + missing + ["-i", pip_mirror]))
    cuda = report.get("cuda", {})
    wheels_missing = any(not o["installed"] for o in report["packages"]["optional"])
    gpu_cap = _min_gpu_compute_cap()
    if cuda.get("nvidia_smi") and wheels_missing and REQUIREMENTS_CUDA_FILE.exists() \
            and (gpu_cap is None or gpu_cap >= 5.0):
        installs.append(("cuda", [str(PYTHON_EXE), "-m", "pip", "install", "-r",
                                  str(REQUIREMENTS_CUDA_FILE), "-i", pip_mirror,
                                  "--no-warn-script-location"]))

    if not installs:
        self.send_json({"repaired": False, "message": "所有依赖已安装，无需修复", "report": report})
        return

    installed = []
    for label, cmd in installs:
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if result.returncode != 0:
                error = result.stderr.strip()[:500] if result.stderr else "pip install failed"
                self.send_json({"error": f"依赖安装失败（{label}）：{error}",
                                "code": "REPAIR_FAILED", "installed": installed}, 500)
                return
            installed.append(label)
        except subprocess.TimeoutExpired:
            self.send_json({"error": f"依赖安装超时（300秒，{label}）",
                            "code": "REPAIR_TIMEOUT", "installed": installed}, 500)
            return
        except Exception as e:
            self.send_json({"error": f"修复失败（{label}）：{e}",
                            "code": "REPAIR_FAILED", "installed": installed}, 500)
            return

    # 重新检测
    new_report = _build_report()
    self.send_json({"repaired": True, "message": "依赖安装完成（" + "+".join(installed) + "）",
                    "report": new_report, "installed": installed})


def _min_gpu_compute_cap():
    """所有 NVIDIA GPU 中最小的 compute_cap；nvidia-smi 不可用/解析失败返回 None。
    None 按「较新卡」处理（照常装 wheel，宁多勿漏）。cu12 wheels 最低支持 5.0。"""
    if not shutil.which("nvidia-smi"):
        return None
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=compute_cap",
                                 "--format=csv,noheader"],
                                capture_output=True, text=True, timeout=5)
        caps = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if re.match(r"^\d+\.\d+$", line):
                caps.append(float(line))
        return min(caps) if caps else None
    except Exception:
        return None