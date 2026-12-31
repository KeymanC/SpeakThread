# -*- coding: utf-8 -*-
"""FIX-R6-02（v0.7.13）：运行 tests/fixtures/llm_replay_r6/*.json 回放（等价 pytest tests/test_r6_replay.py）。"""
import runpy, sys
from pathlib import Path
sys.argv = [sys.argv[0], '-v']
runpy.run_path(str(Path(__file__).resolve().parent / 'test_r6_replay.py'), run_name='__main__')
