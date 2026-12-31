# -*- coding: utf-8 -*-
"""冒烟：runtime_manager 切换状态机（M01~M03 落地验证，2026-12-31）。

隔离口径：SPEAKTHREAD_DATA_DIR 指向临时目录（import common 前设置），
不碰真实 data/；不启动真实 llama-server（只测预检拒绝 + 直接调
spawn_llama/_recover 的失败路径）。
"""
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ll_smoke_"))
os.environ["SPEAKTHREAD_DATA_DIR"] = str(TMP)
BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import py_compile  # noqa: E402
for f in ("runtime_manager.py", "model_runtime.py", "api/routes_post.py",
          "api/routes_get.py", "handler.py", "server.py"):
    py_compile.compile(str(BACKEND / f), doraise=True)
print("[ok] 六个改动文件语法编译通过")

import common  # noqa: E402
assert str(common.DATA_DIR) == str(TMP), f"DATA_DIR 未隔离：{common.DATA_DIR}"

import model_runtime as mr  # noqa: E402
import runtime_manager as rm  # noqa: E402
from models import MODELS, model_installed  # noqa: E402
from model_integrity import assess_model_by_id  # noqa: E402

# ---- 1. LlamaTarget / entry_from_config ----
t = rm.LlamaTarget.from_entry({"id": "qwen2.5-3b-gguf", "modelAlias": "qwen2.5-3b",
                               "file": "models/llm/qwen2.5-3b-gguf.gguf", "port": 8080})
assert t.model_id == "qwen2.5-3b-gguf" and t.alias == "qwen2.5-3b" and t.port == 8080
e = rm.entry_from_config({"modelId": "qwen2.5-3b-gguf", "modelAlias": "qwen2.5-3b"})
assert e["modelId"] == "qwen2.5-3b-gguf" and e["backend"] == "llama.cpp"
print("[ok] LlamaTarget.from_entry / entry_from_config")

# ---- 2. activate 预检拒绝 ----
code, payload = rm.RUNTIME.activate("no-such-model")
assert code == 400 and payload["code"] == "INVALID_FIELD", (code, payload)
code2, payload2 = rm.RUNTIME.activate("qwen2.5:3b")  # Ollama 条目
assert code2 == 400 and payload2["code"] == "INVALID_FIELD", (code2, payload2)
# 找一个清单里当前不可用的本地 llama.cpp 模型（动态选，不硬编码路径）
cand = None
for m in MODELS:
    if m["kind"] == "llm" and m.get("backend") == "llama.cpp" and m.get("channel") != "ollama":
        a = assess_model_by_id(m["id"])
        if a is None or not a.usable:
            cand = m["id"]
            break
if cand:
    code3, payload3 = rm.RUNTIME.activate(cand)
    assert code3 == 409 and payload3["code"] == "MODEL_NOT_USABLE", (code3, payload3)
    print(f"[ok] activate 预检拒绝（未知→400 / Ollama→400 / 不可用 {cand}→409）")
else:
    print("[skip] 所有本地 LLM 都可用，跳过 409 用例")

# ---- 3. spawn_llama 失败路径（文件缺失 → SwitchError） ----
fake = rm.LlamaTarget(model_id="no-such-model", alias="x", file="models/llm/no-such-model.gguf")
try:
    rm.spawn_llama(fake)
    raise AssertionError("spawn_llama 应抛 SwitchError")
except rm.SwitchError as se:
    assert se.phase == "launching"
print("[ok] spawn_llama 缺文件 → SwitchError(launching)")

# ---- 4. _recover 失败路径（previous 不可用 → degraded，配置不写） ----
# 冒烟环境不杀真实进程：打桩端口清理（本机可能有用户正在跑的 llama-server）
rm._kill_llama_all_and_wait = lambda wait_sec=15: True
cfg_before = mr.load_model_config()
llm_before = dict(cfg_before["llm"])
rm.RUNTIME._recover("sw_smoke_1", {"modelId": "no-such-model"}, "smoke failure")
st = mr.model_state() or {}
assert st.get("status") == "degraded", st
cfg_after = mr.load_model_config()
assert cfg_after["llm"] == llm_before, "失败路径不得改配置（M-06）"
print("[ok] _recover 不可用 previous → degraded；配置未被改写")

# ---- 5. reconcile_on_boot 冷启动（无 pending） ----
rm.RUNTIME.reconcile_on_boot()
st2 = mr.model_state() or {}
assert st2.get("status") in ("running", "degraded", "not_running"), st2
print(f"[ok] reconcile_on_boot 冷启动 → status={st2.get('status')}")

# ---- 6. 兼容层转调 ----
p = mr.activate_model("no-such-model")
assert p.get("code") == "INVALID_FIELD", p
v = mr.runtime_config_view()
assert "config" in v and "fileExists" in v
print("[ok] model_runtime 兼容层（activate_model / runtime_config_view）转调正常")

print(f"ALL PASS（临时数据目录 {TMP}）")