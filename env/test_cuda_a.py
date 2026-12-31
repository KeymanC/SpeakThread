# -*- coding: utf-8 -*-
"""方案 A 实测脚本：模拟「新电脑没装系统 CUDA Toolkit」。

做法：
1. 把 CUDA_PATH 的 bin 从 PATH 里摘掉、清掉 CUDA_PATH 环境变量
   （本开发机装了 Toolkit v13.0，不摘掉就无法证明 wheel 真的生效）
2. 只靠 nvidia pip wheel 的 bin 目录（os.add_dll_directory）提供运行库
3. import ctranslate2 → 查 CUDA 设备数 → 用本地 whisper 模型跑一次 GPU 转写

用法：runtime\\python\\python.exe env\\test_cuda_a.py
"""
import os
import sys

# ---- 1. 摘掉系统 Toolkit（把 PATH 里所有 CUDA Toolkit 目录都摘掉）----
cuda_path = os.environ.get("CUDA_PATH") or os.environ.get("CUDA_HOME")
os.environ["CUDA_PATH"] = ""
os.environ["CUDA_HOME"] = ""
os.environ["PATH"] = ";".join(
    p for p in os.environ["PATH"].split(";")
    if "NVIDIA GPU Computing Toolkit" not in p
)
print(f"[test] 已清掉 CUDA_PATH={cuda_path} 及 PATH 中所有 Toolkit 目录")

# ---- 2. 只加 nvidia wheel 的 DLL 目录 ----
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
from cuda_setup import add_nvidia_dll_dirs

added = add_nvidia_dll_dirs()
print(f"[test] add_dll_directory 成功：{len(added)} 个目录")
for d in added:
    print(f"       {d}")
if not added:
    print("[test] 失败：没有找到 nvidia wheel 的 bin 目录")
    sys.exit(1)

# ---- 3. ctranslate2 能否在纯 wheel 环境下跑 CUDA ----
try:
    import ctranslate2
    print(f"[test] import ctranslate2 成功，版本 {ctranslate2.__version__}")
except OSError as e:
    print(f"[test] import ctranslate2 失败（缺 DLL）：{e}")
    sys.exit(2)

n_gpu = ctranslate2.get_cuda_device_count()
print(f"[test] CUDA 设备数：{n_gpu}")
if n_gpu == 0:
    print("[test] 警告：能看到设备但为 0，wheel 版本与驱动不匹配？")

# ---- 4. 端到端：走生产路径 faster_whisper，whisper-small GPU 转写 ----
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
stt_dir = os.path.join(ROOT, "models", "stt", "whisper-small")
if not os.path.isdir(stt_dir):
    print(f"[test] 本地没有 whisper-small 模型目录（{stt_dir}），跳过端到端转写")
else:
    import numpy as np
    import wave
    # 生成 1 秒 440Hz 正弦波（无声也能验证模型加载 + GPU 推理链路）
    sr = 16000
    t = np.linspace(0, 1, sr, False)
    pcm = (np.sin(2 * np.pi * 440 * t) * 16000).astype(np.int16)
    wav_path = os.path.join(ROOT, "runtime", "_test_tone.wav")
    os.makedirs(os.path.dirname(wav_path), exist_ok=True)
    with wave.open(wav_path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    try:
        import faster_whisper
        model = faster_whisper.WhisperModel(stt_dir, device="cuda", compute_type="float16")
        segs, info = model.transcribe(wav_path)
        text = "".join(s.text for s in segs)
        print(f"[test] faster_whisper GPU 转写成功（device=cuda）→ 方案 A 生效 ✅ 输出：{text!r}")
    except Exception as e:
        print(f"[test] device=cuda 失败：{e}")
        print("[test] 结论：nvidia wheel 的 DLL 没被找到，方案 A 不可行，需退回方案 B")
        sys.exit(3)
print("[test] 完成")