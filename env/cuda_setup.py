# -*- coding: utf-8 -*-
"""CUDA 环境初始化（方案 A 已验证可行）。

新电脑（没装 CUDA Toolkit）跑 GPU 加速的 STT 需要：
1. pip 装 nvidia-cublas-cu12 + nvidia-cudnn-cu12 + nvidia-cuda-nvrtc-cu12
2. 启动时把这些 wheel 的 bin 目录加进 **PATH**（ctranslate2 用普通 LoadLibrary
   找 cuBLAS/cuDNN，不吃 add_dll_directory 的目录）+ add_dll_directory 双保险
   —— 2026-12-30 用 env/test_cuda_a.py 实测通过（摘掉系统 Toolkit 也能 GPU 转写）

本模块在 backend/ai.py 加载 STT 模型之前调用，确保 ctranslate2 能找到 CUDA 运行库。
"""
import os
import sys

def add_nvidia_dll_dirs():
    """把 site-packages/nvidia/*/bin 加进 Windows DLL 搜索路径。
    返回成功添加的目录列表（用于日志）。"""
    py_dir = os.path.dirname(sys.executable)
    # embeddable 版 Python 的 site-packages 在 <python_dir>/Lib/site-packages
    candidates = [
        os.path.join(py_dir, "Lib", "site-packages"),
        os.path.join(py_dir, "site-packages"),
    ]
    sp = None
    for p in candidates:
        if os.path.isdir(p):
            sp = p
            break
    if sp is None:
        return []

    nvidia = os.path.join(sp, "nvidia")
    added = []
    if os.path.isdir(nvidia):
        # 注意：ctranslate2 找 cuBLAS/cuDNN 用的是普通 LoadLibrary（走 PATH），
        # 不吃 os.add_dll_directory 加的目录——必须把 bin 目录放进 PATH。
        # add_dll_directory 保留作双保险（扩展模块自身依赖解析也受益）。
        new_path_parts = []
        for sub in ("cublas", "cudnn", "cuda_nvrtc"):
            bin_dir = os.path.join(nvidia, sub, "bin")
            if os.path.isdir(bin_dir):
                try:
                    os.add_dll_directory(bin_dir)
                except Exception:
                    pass
                new_path_parts.append(bin_dir)
                added.append(bin_dir)
        if added:
            os.environ["PATH"] = os.pathsep.join(new_path_parts + [
                p for p in os.environ.get("PATH", "").split(os.pathsep)
                if p and p.lower() not in [b.lower() for b in added]
            ])
    return added

def ensure_cuda_ready():
    """检查 CUDA 是否可用，返回 (cuda_ready: bool, message: str)。
    - 如果有系统 CUDA Toolkit（CUDA_PATH 或 PATH 里有 cudart），直接可用
    - 否则检查 pip 装的 nvidia wheel 是否存在，存在就加 DLL 路径
    - 都没有则返回 False（应用会退回 CPU）
    """
    # 先检查系统 CUDA
    cuda_path = os.environ.get("CUDA_PATH") or os.environ.get("CUDA_HOME")
    if cuda_path and os.path.isdir(cuda_path):
        # 系统装了 CUDA Toolkit，直接用
        return True, f"system CUDA Toolkit at {cuda_path}"

    # 检查 PATH 里有没有 cudart/cublas（可能是系统装的但没设 CUDA_PATH）
    # 或者 pip 装的 nvidia wheel
    nvidia_dir = None
    py_dir = os.path.dirname(sys.executable)
    for p in [os.path.join(py_dir, "Lib", "site-packages"),
              os.path.join(py_dir, "site-packages")]:
        nv = os.path.join(p, "nvidia")
        if os.path.isdir(nv):
            nvidia_dir = nv
            break

    if nvidia_dir:
        # pip 装了 nvidia wheel，加 DLL 路径
        added = add_nvidia_dll_dirs()
        if added:
            return True, f"nvidia pip wheels, {len(added)} DLL dirs added"
        return False, "nvidia dir exists but no bin dirs found"

    # 都没有
    return False, "no CUDA runtime found (system or pip)"

def get_cuda_status():
    """供设置页调用的详细状态字典。"""
    import shutil
    import subprocess

    status = {
        "nvidia_smi": shutil.which("nvidia-smi") is not None,
        "gpu_name": None,
        "gpu_memory_mb": None,
        "cuda_path": os.environ.get("CUDA_PATH") or os.environ.get("CUDA_HOME"),
        "nvidia_pip_installed": False,
        "nvidia_pip_packages": [],
        "cuda_ready": False,
        "message": "",
    }

    # 检测 GPU
    if status["nvidia_smi"]:
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total",
                                 "--format=csv,noheader,nounits"],
                                capture_output=True, text=True, timeout=5).stdout.strip()
            if out:
                parts = out.split(", ")
                status["gpu_name"] = parts[0] if len(parts) >= 1 else None
                status["gpu_memory_mb"] = int(parts[1]) if len(parts) >= 2 else None
        except Exception:
            pass

    # 检测 pip 装的 nvidia 包
    try:
        import ctranslate2
        # 检查 nvidia 目录是否存在
        py_dir = os.path.dirname(sys.executable)
        for p in [os.path.join(py_dir, "Lib", "site-packages"),
                  os.path.join(py_dir, "site-packages")]:
            nv = os.path.join(p, "nvidia")
            if os.path.isdir(nv):
                status["nvidia_pip_installed"] = True
                for sub in ("cublas", "cudnn", "cuda_nvrtc"):
                    sub_dir = os.path.join(nv, sub)
                    if os.path.isdir(sub_dir):
                        status["nvidia_pip_packages"].append(sub)
                break
    except ImportError:
        pass

    # 综合判断 CUDA 是否就绪
    cuda_ready, msg = ensure_cuda_ready()
    status["cuda_ready"] = cuda_ready
    status["message"] = msg

    return status