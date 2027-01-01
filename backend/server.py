#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SpeakThread Python 后端（零依赖，仅标准库）
=============================================
一个进程同时干三件事：
  1. 托管前端静态文件（后端端口默认 8766，start.bat 是唯一入口）
  2. API 代理：/api/llm/chat、/api/stt/transcribe、/api/tts/speak
     把浏览器请求转发到本地 Ollama / Whisper / Piper 等后端，
     顺便解决 CORS 问题
  3. 模型库：/api/models  返回模型列表（含下载链接）；
     /api/models/download/{id}  流式下载模型文件到 models/ 目录

启动方式：
  runtime\\python\\python.exe backend\\server.py --port 8766 [--host 127.0.0.1]
  或直接双击 start.bat（start.bat 是唯一入口）

接口说明（DOC-01：与实现逐条核对，示例可直接 curl）：
  GET  /api/health                       {"ok":true,"service":...,"version":...,"port":...,"python":...,"models_dir":...}
  GET  /api/models                       模型列表；模型库 id 以本接口返回为准——
                                         本地直链下载用 gguf/whisper id（如 qwen2.5-3b-gguf、
                                         whisper-small），Ollama 风格 id（qwen2.5:3b 等）
                                         仅在装有 Ollama 时显示"已安装"
  GET  /api/models/status                各模型本地安装状态 {models:[{id,installed,incomplete}]}
  GET  /api/backend/logs                 后端日志尾部（「后台」页用）：?name=backend|llm&lines=1..500
                                         返回 {name,exists,size,mtime,lines[]}
  POST /api/models/download/{id}         流式下载指定模型（SSE data: 帧；id 需 URL 编码，
                                         冒号编码为 %3A）。示例：
  POST /api/models/download/{id}/cancel  NF-01：取消进行中的下载——置取消标志，下载线程
                                         退出时清理 .part；未在下载中回 409 NOT_DOWNLOADING
  GET  /api/llm/chat                     body {messages:[{role,content}], model, endpoint,
                                         stream, temperature, max_tokens}；SSE 流式返回
                                         data: {"delta":"..."} 帧。model 是 llama-server/
                                         Ollama 的模型名（默认 qwen2.5-3b），不是模型库 id
  POST /api/llm/grammar                  body {"text": "...", "endpoint", "backend", "model"}
                                         ——参数名是 text（不是 sentence）；返回
                                         {correct, issues[], detail[{fragment,fix,why}],
                                         better, corrected}。示例：
                                         curl -s -X POST http://127.0.0.1:8766/api/llm/grammar ^
                                           -H "Content-Type: application/json" ^
                                           -d "{\"text\":\"your the best barista in town!\"}"
  POST /api/translate                    body {"text", "context"(可选), "endpoint", ...}；
                                         自动检测方向：含中文→英，否则→中（BUG-02）。
                                         返回 {"translation", "direction"}
  POST /api/stt/transcribe               body 是 JSON（不是 multipart）：
                                         {"audio":"<base64>","format":"webm|wav","lang":"en",
                                         "model":"whisper-small"}，query 可选 ?endpoint=local。
                                         返回 {"text": "..."}。示例：
                                         curl -s -X POST "http://127.0.0.1:8766/api/stt/transcribe?endpoint=local" ^
                                           -H "Content-Type: application/json" ^
                                           -d "{\"audio\":\"<BASE64>\",\"model\":\"whisper-small\"}"
  POST /api/tts/speak                    body {text, endpoint, voice, rate}，返回 wav 音频
  POST /api/progress                     学习进度上报（累加 data/progress.json）：
                                         {"activity":"chat|vocab|course","mins":0,"rounds":1,
                                         "sets":0,"real_reply":true,"course_idx":0,"lesson_idx":1}
                                         ——course_idx/lesson_idx 出现即写课时完成标记
                                         （BUG-01：课时练习每轮真实回复都带这俩字段）
  GET  /api/progress                     {"progress":{day:{mins,rounds,sets,lessons,date,streak},...},
                                         "streak_days":N}；day.lessons 为 课程下标→课时下标→次数
  POST /api/reviews                      SRS 复习调度 {"word","result":"know|dont"}（SM-2 简化版）
  GET  /api/reviews                      全部复习条目 {reviews:{word:{level,interval,due,...}}}
  GET  /api/llm/tags                     {endpoint} -> 已装模型清单（Ollama 风格）
"""

import argparse  # 阶段 B4：其余标准库 import 随 HTTP 传输壳迁到 handler.py
import os
import sys
import threading

# 国内直连 huggingface.co 会超时（实测 2026-12）：huggingface_hub 首次 import 时
# 读取该变量，必须在任何 hub 相关 import 之前设置（评审BUG-04 STT 下载走镜像）
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
from http.server import ThreadingHTTPServer
from pathlib import Path

# ---- FIX-05 拆包：同目录模块（按文件路径加载也能 import）----
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ROOT, MODELS_DIR, ApiError  # noqa: F401,F403  路径/锁/原子写/ApiError/参数解析
from users import DEFAULT_UID, RegistryCorruptError, uid_for_token, set_current, migrate_legacy  # noqa: F401,F403  MU-1：用户注册表/token 解析/按用户数据路径与锁
from ai import prewarm_models  # noqa: F401,F403   LLM 转发/Whisper/Piper/预热
# ---- B2 回归兼容层：tools/verify_round2.py 把 server.py 加载为 ll_server 并直接调用
# store/lingo/models/ai 的领域函数（历史上靠星号导入再导出）。具名导入后在此显式
# 再导出这批名字，保证回归脚本的访问面不变（红线：回归资产不许改）。----
from store import reset_day_if_stale, streak_count, _touch_streak, migrate_progress  # noqa: F401
from lingo import normalize_sentence, grammar_rules, merge_grammar, apply_grammar_fixes, build_issue_lines, _protect_ok, clean_transcript, llm_correction_reasonable, sanitize_why, correction_is_copy_paste, fix_is_noop_copy, GRAMMAR_MAX_CHARS  # noqa: F401
from models import download_space_guard, expected_download_bytes, llm_model_in_use  # noqa: F401
from ai import WARM  # noqa: F401
# ---- 阶段 B4（2026-12-30）：HTTP 传输壳逐字迁到 handler.py ----
# Handler（本机准入/CORS/安全头/统一响应助手/路由分发/静态托管）与静态黑名单常量
# 已在 handler.py；本文件只剩「薄入口」：领域导入 + 回归兼容层 + Server 组装 + main()。
# 显式再导出 Handler 与原有常量/助手，保持 server 模块命名空间与改动前一致
# （回归脚本按模块属性访问；红线：公开面不许缩）。----
from handler import Handler, _static_blocked  # noqa: F401
from handler import STATIC_ALLOW_DIRS, STATIC_ALLOW_ROOT_FILES, STATIC_DATA_PUBLIC, STATIC_BLOCK_SUFFIXES, PRIVATE_API_PREFIXES  # noqa: F401


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        # 屏蔽浏览器提前关连接产生的噪音（ConnectionResetError / BrokenPipeError）
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def main():
    ap = argparse.ArgumentParser(description="SpeakThread Python 后端")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()

    # 重定向到文件时 stdout 默认块缓冲，print 会卡在缓冲区里、日志看似为空；
    # 强制行缓冲 + UTF-8（start.bat 里也加了 -u，双保险）
    try:
        sys.stdout.reconfigure(line_buffering=True, encoding="utf-8", errors="replace")
    except Exception:
        pass

    # MU-2：一次性迁移旧单机数据到 data/users/u_default/；注册表损坏则拒绝启动
    # （数据归属不明时静默重建会把用户数据认错主人）
    try:
        moved = migrate_legacy()
    except RegistryCorruptError as e:
        print(f"启动失败：data/users/users.json 损坏（{e}）。请修复注册表后再启动。")
        sys.exit(1)
    if moved:
        print(f"已迁移旧数据到 data/users/{DEFAULT_UID}/：{'、'.join(moved)}")

    server = Server((args.host, args.port), Handler)
    # §5.3：启动时运行状态对账——上次进程被杀留下的 pending_switch.json 按
    # target 就绪/previous 在跑/无进程/外部干扰 四种情况收尾，model_state.json
    # 不再「文件说 running、实际没进程」（M-08）。失败只警告不阻断启动。
    try:
        import runtime_manager
        runtime_manager.RUNTIME.reconcile_on_boot()
        # P2-1：start.bat 是在后端起来之后才拉起 llama-server 的 → 对账时 8080 还没就绪，
        # model_state.json 会被写成 not_running。后台线程等它真的探活通过后补写成 running。
        threading.Thread(target=runtime_manager.RUNTIME.watch_boot_ready,
                         daemon=True, name="boot-probe").start()
    except Exception as e:
        print(f"运行状态对账失败（已忽略，不影响启动）：{e}")
    # FIX-04：默认开启后台预热（whisper-small）；LINGOLEAP_WARMUP=0 关闭
    if os.environ.get("LINGOLEAP_WARMUP", "1") != "0":
        prewarm_models()
    print(f"SpeakThread 后端已启动： http://{args.host}:{args.port}/")
    print(f"前端： http://{args.host}:{args.port}/index.html")
    print(f"模型库 API： http://{args.host}:{args.port}/api/models")
    print(f"模型存放： {MODELS_DIR}")
    print("按 Ctrl+C 停止。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()