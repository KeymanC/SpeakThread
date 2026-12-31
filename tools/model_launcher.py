# -*- coding: utf-8 -*-
"""SpeakThread 唯一 llama-server 启动入口（文档 02 §5.5 / FIX-M05，修 M-16）。

口径（与 backend/runtime_manager.spawn_llama 完全同源，不再有两套参数拼装）：
- 读 data/model_config.json 的 llm 段（modelId / modelAlias / file / port）；
- 配置缺失/损坏/指向不可用模型 → 回落默认 3B 并【改写配置】（previous 保留
  原值，E-18），日志输出说明；
- 完整性判定统一走 model_integrity.assess_model_by_id（不再只看文件存在）；
- 日志统一追加 logs/llama-server.log（带 launch 分隔行，超 5MB 轮转）；
- 写 data/runtime/llama.pid，供删除护栏/对账使用。

用法：
  runtime\\python\\python.exe tools\\model_launcher.py          # 拉起后立刻返回
  runtime\\python\\python.exe tools\\model_launcher.py --wait 90  # 等探活通过（0=就绪，1=超时）
  runtime\\python\\python.exe tools\\model_launcher.py --check  # 只解析并打印将要启动的参数，不拉起

start.bat / dev_start.ps1 均调用本脚本；热切换路径（runtime_manager.spawn_llama）
与本脚本共用同一套 spawn 逻辑。
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def main():
    args = sys.argv[1:]
    check_only = "--check" in args
    wait_sec = 0
    if "--wait" in args:
        i = args.index("--wait")
        try:
            wait_sec = int(args[i + 1])
        except (IndexError, ValueError):
            print("[launcher] --wait 需要秒数参数"); return 2

    from model_runtime import (load_model_config, save_model_config,
                               _model_entry, alias_of, _find_llama_exe,
                               _probe_llama, running_alias, _port_listening,
                               _kill_llama_all_and_wait, LLAMA_PORT)
    from model_integrity import assess_model_by_id
    import runtime_manager as rm

    cfg = load_model_config()
    llm = cfg.get("llm") or {}
    mid = llm.get("modelId") or ""
    entry = _model_entry(mid) if mid else None

    # ---- 解析目标模型：配置可用就用配置，否则回落「本机已安装的推荐模型」----
    # 2026-12-31 修复（P0-2）：旧逻辑只回落写死的默认 3B——模型库给有独显的机器推荐
    # 7B，用户下完 7B 重启却被告知「默认模型也不可用」，逼着再下 2.1GB 的 3B。
    # 现在与模型库「推荐」标记共用 recommend_llm_id()：已安装的优先，其次按硬件档位。
    target_mid, target_alias = None, None
    a = None
    fell_back = False
    if entry and entry.get("kind") == "llm" and entry.get("backend") == "llama.cpp" \
            and entry.get("channel") != "ollama":
        a = assess_model_by_id(mid)
        if a and a.usable:
            target_mid, target_alias = mid, llm.get("modelAlias") or alias_of(entry)
    if target_mid is None:
        from models import MODELS, recommend_llm_id
        reason = f"配置的模型不可用（{mid or '无配置'}：{a.reason if a else '不在清单/非 llama.cpp'}）" if mid else "无有效配置"
        usable = []
        for x in MODELS:
            if x.get("kind") != "llm" or x.get("backend") != "llama.cpp" or x.get("channel") == "ollama":
                continue
            ax = assess_model_by_id(x["id"])
            if ax and ax.usable:
                usable.append(x)
        rec_id = recommend_llm_id()
        usable.sort(key=lambda x: 0 if x["id"] == rec_id else 1)
        if not usable:
            print(f"[launcher] {reason} → 本机还没有已安装的对话模型（models/llm 为空），不启动 llama-server；"
                  "聊天将走演示模式。请打开应用 → 设置 → 📦 模型库，下载推荐模型（下载后点「▶ 立即启用」）。")
            return 2
        pick = usable[0]
        target_mid = pick["id"]
        target_alias = alias_of(pick) or pick["id"]
        fell_back = True
        names = "、".join(f"{x['name']}（{x['id']}）" for x in usable)
        print(f"[launcher] {reason} → 改用本机已安装的 {pick['name']}（{target_mid}）；已安装可用：{names}")
        # E-18：改写配置（previous 保留原值），下次启动/对账不再依赖回落逻辑
        if llm.get("modelId") != target_mid:
            new_cfg = dict(cfg)
            if llm.get("modelId"):
                new_cfg["previous"] = dict(llm)
            new_cfg["schemaVersion"] = 2
            new_cfg["llm"] = {"backend": "llama.cpp", "modelId": target_mid,
                              "modelAlias": target_alias,
                              "file": str(rm._rel_file(target_mid) or "").replace("\\", "/") or f"models/llm/{target_mid}.gguf",
                              "port": llm.get("port") or LLAMA_PORT, "ctx": llm.get("ctx") or 4096}
            save_model_config(new_cfg)
            print(f"[launcher] 已改写 data/model_config.json（llm → {target_alias}，previous 保留原值）")

    port = int(llm.get("port") or LLAMA_PORT)
    exe = _find_llama_exe()

    # ---- 幂等：目标模型已在 8080 运行 → 不重复拉起 ----
    if not check_only:
        alive, _ = _probe_llama(timeout=3)
        if alive and running_alias() == target_alias and port == LLAMA_PORT:
            print(f"[launcher] 模型 {target_alias} 已在运行（幂等，跳过启动）")
            return 0
        if _port_listening(port):
            # 端口被占：先杀本应用的 llama-server 实例（外部进程占用则启动会失败）
            _kill_llama_all_and_wait(wait_sec=10)

    if check_only:
        print(f"[launcher] model={target_mid} alias={target_alias} port={port} "
              f"exe={exe} file={rm.model_local_path(target_mid)}")
        return 0 if exe else 2
    if not exe:
        print("[launcher] 未找到 llama.cpp\\…\\llama-server.exe（请运行 env\\setup.ps1）")
        return 2

    t = rm.LlamaTarget(model_id=target_mid, alias=target_alias,
                       file=str(rm.model_local_path(target_mid)), port=port)
    try:
        proc = rm.spawn_llama(t)
    except rm.SwitchError as e:
        print(f"[launcher] 启动失败：{e.user_msg}")
        return 2
    print(f"[launcher] 已拉起 llama-server：pid={proc.pid} 模型={target_alias} 端口={port} "
          f"日志=logs/llama-server.log")
    rm.log_event("launch.cold", modelId=target_mid, alias=target_alias, port=port, pid=proc.pid)

    if wait_sec > 0:
        deadline = time.time() + wait_sec
        while time.time() < deadline:
            alive, _ = _probe_llama(timeout=3)
            if alive and running_alias() == target_alias:
                print(f"[launcher] 探活通过：{target_alias} 就绪（{round(wait_sec - (deadline - time.time()), 1)}s）")
                return 0
            if proc.poll() is not None:
                print(f"[launcher] llama-server 进程已退出（exit={proc.poll()}），详见 logs/llama-server.log")
                print(rm.tail_llama_log(20))
                return 1
            time.sleep(1)
        print(f"[launcher] 等待 {wait_sec}s 仍未就绪（模型可能仍在加载），详见 logs/llama-server.log")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())