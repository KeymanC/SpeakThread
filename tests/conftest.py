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

# FIX-R9-WP1（P0-1）：pytest 绝不触碰真实 models/ 目录。
# 背景：tests/test_download_retry_r4.py 的下载桩把假模型写进 output_dir（来自
# models.stt_dir → common.MODELS_DIR），tearDown 再 rmtree 整个目录——隔离前
# 会把真实 models\stt\whisper-small 里的 483 MB model.bin 删掉。common.py 的
# MODELS_DIR 现在支持 SPEAKTHREAD_MODELS_DIR 环境变量（与 DATA_DIR 同构），
# 这里在【任何 backend 模块被 import 之前】统一重定向到会话级临时目录。
import hashlib

# 内容题库（只读源码，非用户积累物）——测试需要它们存在
# FIX-R4-06：glossary.json（术语小词典）随题库一起复制
_CONTENT_FILES = ("courses.json", "vocab.json", "listening.json",
                  "daily_sentences.json", "weakness_rules.json", "glossary.json")

_tmp_root = Path(tempfile.mkdtemp(prefix="speakthread-tests-"))
os.environ["SPEAKTHREAD_DATA_DIR"] = str(_tmp_root)
os.environ["SPEAKTHREAD_MODELS_DIR"] = str(_tmp_root / "models")   # R9-WP1
os.environ.setdefault("LINGOLEAP_WARMUP", "0")   # 测试不跑云预热
# 用户目录先建好：单独运行某个测试模块时 /api/users 也能落盘（原来依赖先跑的模块顺手建目录）
(_tmp_root / "users").mkdir(exist_ok=True)
(_tmp_root / "models").mkdir(parents=True, exist_ok=True)

_src_data = Path(__file__).resolve().parent.parent / "data"
for name in _CONTENT_FILES:
    src = _src_data / name
    if src.exists():
        shutil.copy2(src, _tmp_root / name)


# ---------- R9-WP1 守卫：会话结束时断言真实 models/ 未被任何测试改动 ----------
_REAL_MODELS = Path(__file__).resolve().parent.parent / "models"


def _fingerprint(root):
    """目录指纹：{相对路径: (size, mtime_ns)}；目录不存在 → None。只读不写。"""
    if not root.exists():
        return None
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return out


import pytest


@pytest.fixture(scope="session", autouse=True)
def _guard_real_models_dir():
    """测试会话前后真实 models/ 指纹必须完全一致（P0-1 回归守卫）。"""
    before = _fingerprint(_REAL_MODELS)
    yield
    after = _fingerprint(_REAL_MODELS)
    assert before == after, (
        "测试改动了真实 models/ 目录（R9-P0-1 回归）！"
        f" 新增/变化: {sorted(set((after or {})) ^ set((before or {})))[:10]}"
    )


def pytest_sessionfinish(session, exitstatus):
    """会话结束：删掉整个临时数据目录（失败静默——清理不应打断退出码）。"""
    shutil.rmtree(_tmp_root, ignore_errors=True)
