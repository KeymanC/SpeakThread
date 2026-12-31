# -*- coding: utf-8 -*-
"""pytest 包装：把 tests/run_llm_replay.py 的回放用例纳入 pytest 全量回归。

直接用 python 跑完整报告：runtime\\python\\python.exe tests\\run_llm_replay.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_llm_replay import LlmReplayTest  # noqa: E402,F401  (pytest 收集该类下的 test_fixtures)
