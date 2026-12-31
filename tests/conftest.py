# -*- coding: utf-8 -*-
"""pytest 会话级数据隔离（FIX-12）。

背景：backend/common.py 的 DATA_DIR 在 import 时求值（读 SPEAKTHREAD_DATA_DIR
环境变量），进程生命周期内不变。各测试文件在模块顶层自行设环境变量，但 pytest
按字母序加载：test_api_contracts.py 最先被 import（它不设环境变量），common
在那一刻就绑定到真实 data/——之后 test_lesson_runs.py / test_weakness.py 再设
环境变量已经太晚（模块已缓存），它们的测试实际跑在真实数据上，把测试用户
（课时记录测试A/B、弱点测试A/B 等）写进了 data/users/users.json。

conftest.py 在 pytest 收集/导入任何测试模块【之前】被加载，在这里统一重定向：
1. SPEAKTHREAD_DATA_DIR → 会话级临时目录（全程零接触真实 data/）；
2. 复制 data/ 根的 5 个内容题库文件（courses/vocab/listening/
   daily_sentences/weakness_rules.json）到临时目录——它们是只读题库源码，
   测试依赖其内容（如 /data/courses.json 200 契约、课程解析断言）；
3. 会话结束删除临时目录。

各测试文件自己再设环境变量/建临时目录依然无害：common 已按本文件绑定，
它们的多开隔离口径（单独运行本文件时）不受影响。
"""
import os
import shutil
import tempfile
from pathlib import Path

# 内容题库（只读源码，非用户积累物）——测试需要它们存在
# FIX-R4-06：glossary.json（术语小词典）随题库一起复制
_CONTENT_FILES = ("courses.json", "vocab.json", "listening.json",
                  "daily_sentences.json", "weakness_rules.json", "glossary.json")

_tmp_root = Path(tempfile.mkdtemp(prefix="speakthread-tests-"))
os.environ["SPEAKTHREAD_DATA_DIR"] = str(_tmp_root)
os.environ.setdefault("LINGOLEAP_WARMUP", "0")   # 测试不跑云预热
# 用户目录先建好：单独运行某个测试模块时 /api/users 也能落盘（原来依赖先跑的模块顺手建目录）
(_tmp_root / "users").mkdir(exist_ok=True)

_src_data = Path(__file__).resolve().parent.parent / "data"
for name in _CONTENT_FILES:
    src = _src_data / name
    if src.exists():
        shutil.copy2(src, _tmp_root / name)


def pytest_sessionfinish(session, exitstatus):
    """会话结束：删掉整个临时数据目录（失败静默——清理不应打断退出码）。"""
    shutil.rmtree(_tmp_root, ignore_errors=True)
