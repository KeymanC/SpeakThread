# -*- coding: utf-8 -*-
"""setup.ps1 依赖探测：逐个 import 核心包，输出 JSON 缺失清单。

输出形如 ["faster_whisper","av"]（空数组 = 全部就绪）。
Traceback 等噪音在本进程内部消化，不会污染 PowerShell 的 stderr。
"""
import importlib
import json
import sys

CORE_PACKAGES = ["faster_whisper", "piper_tts", "numpy", "onnxruntime", "av", "huggingface_hub"]

missing = []
for name in CORE_PACKAGES:
    try:
        importlib.import_module(name)
    except Exception:
        missing.append(name)

print(json.dumps(missing))
sys.exit(1 if missing else 0)