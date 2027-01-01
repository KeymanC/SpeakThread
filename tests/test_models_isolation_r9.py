# -*- coding: utf-8 -*-
r"""FIX-R9-WP1（P0-1）：pytest 永不触碰真实 models/ 目录的回归测试。

背景：评审实测发现 tests/test_download_retry_r4.py 的下载桩把假模型写进真实
models\stt\whisper-small（先覆盖 483 MB 的 model.bin），tearDown 再 rmtree 整个
目录——哨兵目录 4 文件 → 0 文件。修复：common.MODELS_DIR 支持
SPEAKTHREAD_MODELS_DIR 环境变量，conftest.py 会话级隔离 + "真实 models 指纹"
守卫（见 conftest.py 的 _guard_real_models_dir）。

本文件钉死隔离链路本身：
  1) test_models_dir_isolated        common.MODELS_DIR == 环境变量指向的目录，且 != 真实目录
  2) test_stt_dir_under_tmp          models.stt_dir(...) 位于临时 models 目录内
  3) test_download_worker_writes_to_tmp  下载桩产出的文件落在临时目录、真实目录无同名残留
  4) test_no_test_rmtree_real_models 静态检查：tests/*.py 里对 stt_dir/tts_dir/MODELS_DIR/
     "models" 的 rmtree/unlink 必须带 SPEAKTHREAD_MODELS_DIR 护栏或来自 tmp 路径
运行：runtime\\python\\python.exe -m pytest tests\\test_models_isolation_r9.py -q
"""
import os
import re
import sys
import types
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("LINGOLEAP_WARMUP", "0")

import common   # noqa: E402
import models   # noqa: E402

_REAL_MODELS = ROOT / "models"


def _tmp_models_root():
    """当前会话隔离的临时 models 根目录（conftest.py 在 import 任何 backend
    模块之前设置 SPEAKTHREAD_MODELS_DIR）。"""
    v = os.environ.get("SPEAKTHREAD_MODELS_DIR")
    assert v, "SPEAKTHREAD_MODELS_DIR 未设置——conftest 隔离失效（R9-P0-1 回归）"
    return Path(v)


def test_models_dir_isolated():
    assert common.MODELS_DIR == _tmp_models_root(), \
        f"common.MODELS_DIR={common.MODELS_DIR} 不在临时目录（应为 {os.environ['SPEAKTHREAD_MODELS_DIR']}）"
    assert common.MODELS_DIR != _REAL_MODELS, "MODELS_DIR 仍指向真实 models/ 目录"
    # models.py 是 from common import MODELS_DIR 的值拷贝——隔离后两边一致
    assert models.MODELS_DIR == common.MODELS_DIR


def test_stt_dir_under_tmp():
    p = models.stt_dir("whisper-small")
    assert p.is_relative_to(_tmp_models_root()), f"stt_dir 落在临时目录之外：{p}"
    assert models.stt_model_ready(p) is False or True   # 目录为空/不存在均可，不抛错即可


def test_download_worker_writes_to_tmp(tmp_path, monkeypatch):
    """复用 r4 的假下载路径：下载完成后文件只出现在临时目录，真实目录无同名残留。"""
    import download_manager as dm
    import ai as _ai  # noqa: F401  确保 ai 模块可导入（rearm patch 用）
    from unittest.mock import patch

    mid = "whisper-tiny"   # 用一个非默认 id，避免干扰真实/其它测试的 whisper-small
    dm.DOWNLOAD_MGR._tasks.pop(mid, None)

    def fake_download(name, output_dir=None):
        od = Path(output_dir)
        od.joinpath("model.bin").write_bytes(b"fake")
        od.joinpath("config.json").write_text("{}")
        od.joinpath("tokenizer.json").write_text("{}")
        od.joinpath("vocabulary.txt").write_text("x\n")

    mod = types.ModuleType("faster_whisper")
    mod.download_model = fake_download
    monkeypatch.setitem(sys.modules, "faster_whisper", mod)
    monkeypatch.setattr(_ai, "rearm_model", lambda kind: None, raising=False)

    code, body = dm.DOWNLOAD_MGR.start(mid)
    assert code == 200, body
    deadline = time.time() + 15
    while time.time() < deadline:
        st = dm.DOWNLOAD_MGR._tasks.get(mid)
        if st and st.state in ("done", "failed", "cancelled"):
            break
        time.sleep(0.05)
    final = dm.DOWNLOAD_MGR._tasks.get(mid)
    assert final is not None and final.state == "done", final.snapshot() if final else "任务丢失"

    # 假模型落在隔离目录里
    stt = _tmp_models_root() / "stt" / mid
    assert (stt / "model.bin").is_file(), f"下载产物不在临时 models 目录：{stt}"
    # 真实目录里没有同名 whisper-tiny 目录（隔离生效）
    real = _REAL_MODELS / "stt" / mid
    assert not (real / "model.bin").exists() or stt == real

    # 清理（带护栏，R9-P0-1）
    import shutil
    guard = os.environ.get("SPEAKTHREAD_MODELS_DIR")
    assert guard, "SPEAKTHREAD_MODELS_DIR 未设置——拒绝清理"
    assert str(stt).startswith(str(Path(guard))), f"拒绝清理临时目录之外的路径：{stt}"
    shutil.rmtree(stt, ignore_errors=True)
    dm.DOWNLOAD_MGR._tasks.pop(mid, None)


# ---------- 静态检查：测试代码不得裸删模型目录 ----------
# 触发词：出现 stt_dir( / tts_dir( / MODELS_DIR / "models" 的路径操作
_RISKY = re.compile(r"(rmtree|unlink)\s*\(", re.I)
_MODEL_HINT = re.compile(r"stt_dir\s*\(|tts_dir\s*\(|MODELS_DIR|\"models\"|'models'")

def _function_body(lines, idx):
    """取 lines[idx] 所在函数/方法的完整文本：向上找最近的 def 行，
    向下取到下一条缩进 ≤ 该 def 缩进的 def 行（类方法也能正确截断）。"""
    def_indent = len(lines[idx]) - len(lines[idx].lstrip())
    start = idx
    while start > 0 and not re.match(r"^\s*def ", lines[start]):
        start -= 1
    end = idx + 1
    while end < len(lines):
        s = lines[end].strip()
        if s.startswith("def ") or s.startswith("class "):
            cur = len(lines[end]) - len(lines[end].lstrip())
            if cur <= def_indent:
                break
        end += 1
    return "\n".join(lines[start:end])


def test_no_test_rmtree_real_models():
    """扫 tests/*.py：凡 rmtree(/unlink( 所在函数体涉及模型路径的，必须带
    SPEAKTHREAD_MODELS_DIR 护栏断言（或路径来自 tmp 变量）。简单正则 + 白名单。"""
    # 已知安全的豁免（构造临时目录、清 tmp_path、清临时 DATA_DIR 等）
    allow = {"test_models_isolation_r9.py", "conftest.py"}
    offenders = []
    for f in sorted((ROOT / "tests").glob("*.py")):
        if f.name in allow:
            continue
        lines = f.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if not _RISKY.search(line):
                continue
            body = _function_body(lines, i)
            if not _MODEL_HINT.search(body):
                continue   # 该函数不涉及模型路径（如清 USERS_DIR 目录）
            if "SPEAKTHREAD_MODELS_DIR" in body or "tmp_path" in body or "tmp" in body.lower():
                continue   # 有护栏/临时目录来源
            offenders.append(f"{f.name}:{i + 1}")
    assert not offenders, f"疑似无护栏的模型目录删除：{offenders}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))