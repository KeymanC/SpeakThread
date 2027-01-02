"""阶段 B1：GET 路由（原 server.py _dispatch_get 的分支逐段迁移，逻辑零改动）。

dispatch(self, path) 由 server.py 外壳调用：本机准入、path/query 解析、
X-User-Token 校验都在外壳完成；这里只收已解析的 path。
"""

import urllib.parse
import re
import json
import time
import sys
import os
import mimetypes
import shutil
import hashlib
import datetime
import difflib
import threading
import uuid
import tempfile
from pathlib import Path

# server.py 已把 backend/ 加入 sys.path（脚本式/包式运行皆可），按平级模块导入
from common import ROOT, DATA_DIR, MODELS_DIR, DOWNLOAD_STALE_SECONDS, check_endpoint, ApiError, parse_int, infer_backend  # noqa: F401,F403
from users import RegistryCorruptError, list_users, get_user, uid_for_token, user_lock, current_file  # noqa: F401,F403
from store import load_vocab, load_reviews, load_mistakes, load_daily, today_sentence, today_date, load_progress, migrate_progress, load_chats, load_custom, reset_day_if_stale, load_lesson_runs, load_user_state, list_user_backups  # noqa: F401,F403（R12 v0.7.24：state/备份列表）
from models import MODELS, DOWNLOADS, DOWNLOADS_LOCK, find_stt_model, stt_installed_paths, _status_one, model_public, _mark_recommended, find_tts_voice, http_forward, model_installed, DEFAULT_STT_MODEL, stt_model_ready, model_local_path, parse_size_bytes, normalize_local_url  # noqa: F401,F403
from ai import llm_chat, WARM  # noqa: F401,F403
from env_check import env_check as _env_check_handler  # noqa: F401  环境检测
from weakness import load_rules, recompute, load_weakness_cache, load_weakness_log, save_weakness  # noqa: F401  FEAT-02 弱点画像



# 应用版本号（单一来源）：backend/version.py；/api/health、/api/onboarding/check、
# /api/export 共用（FIX-R3-08）
from version import APP_VERSION


def install_id():
    """FIX-R4-12（v0.7.12）：本机 data 目录的安装标识（首次生成 32 位 hex）。
    前端据此识别「换了 data 目录 / 重装了」→ 清理旧安装残留的本地历史缓存。"""
    p = DATA_DIR / ".install_id"
    try:
        v = p.read_text(encoding="utf-8").strip()
        if len(v) >= 16:
            return v
    except OSError:
        pass
    v = uuid.uuid4().hex
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(v, encoding="utf-8")
    except OSError:
        pass
    return v


def _get_health(self, path):
    from api import routes_post as _rp   # FEAT-R3-01：纠错健康度计数器（进程内）
    gm = dict(getattr(_rp, "_GRAMMAR_METRICS", {}) or {})
    return self.send_json({"ok": True, "service": "lingoleap-backend",
                           "version": APP_VERSION,
                           "port": self.server.server_address[1],
                           "python": sys.version.split()[0],
                           "models_dir": str(MODELS_DIR),
                           # FIX-R4-12：安装标识（换 data 目录/重装后会变）
                           "installId": install_id(),
                           # FIX-04：预热状态——前端轮询它决定麦克风按钮提示与转写超时
                           "warm": {"stt": WARM.get("stt") or {}, "tts": WARM.get("tts") or {}},
                           # FEAT-R3-01：纠错引擎健康度（本次后端进程启动以来）
                           # FEAT-R6-02（v0.7.13）：只增字段——查词反馈计数（只报数量，不暴露内容）
                           # v0.7.25（审计 N4，§3.25）：只增字段——复盘 tips 降级统计 / 语境选义来源分布
                           "metrics": {"grammar": gm,
                                       "dict_feedback": {"marked": _rp._dict_feedback_count()},
                                       "report_tips": dict(getattr(_rp, "_REPORT_TIPS_METRICS", {}) or {}),
                                       "dict_sentenceSense": dict(getattr(_rp, "_DICT_SENSE_METRICS", {}) or {})}})

    # MU-1：用户注册表（公开接口——登录页要先列出用户才能选）
def _get_users(self, path):
    try:
        return self.send_json({"users": list_users()})
    except RegistryCorruptError as e:
        return self.send_json({"error": f"用户注册表损坏：{e}", "code": "REGISTRY_CORRUPT"}, 500)

    # MU-1：当前身份（带 X-User-Token 才有意义）
def _get_whoami(self, path):
    uid = uid_for_token(self.headers.get("X-User-Token") or "")
    u = get_user(uid) if uid else None
    if not u:
        return self.send_json({"error": "未登录或用户不存在", "code": "NOT_LOGIN"}, 401)
    return self.send_json({"userId": u["id"], "name": u.get("name") or u["id"]})

    # 2026-12-29「后台」页：查看后端日志尾部（窗口已隐藏，排障靠这里）
    # GET /api/backend/logs?name=backend|llm&lines=1..500 → {name, exists, size, mtime, lines[]}
def _get_backend_logs(self, path):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    name = (qs.get("name", ["backend"])[0] or "").strip().lower()
    # M-09（FIX-M01 §5.5）：热切换日志统一写 logs\llama-server.log（runtime_manager
    # 负责 5MB 轮转）；旧版 start.bat 直启时写在根目录——两处都认，新位置优先。
    # 新增 runtime 页签：切换事件流水（data/runtime/events.jsonl，每行一个 JSON）。
    LOG_FILES = {"backend": ROOT / "backend" / "server.out.log",
                 "llm": ROOT / "logs" / "llama-server.log",
                 "runtime": DATA_DIR / "runtime" / "events.jsonl"}
    if name not in LOG_FILES:
        return self.send_json({"error": "name 须为 backend、llm 或 runtime",
                               "code": "INVALID_FIELD", "field": "name"}, 400)
    # llm 新位置不存在时回落旧根目录位置（手工启动的老环境）
    f = LOG_FILES[name]
    if name == "llm" and not f.exists() and (ROOT / "llama-server.log").exists():
        f = ROOT / "llama-server.log"
    try:
        lines_n = parse_int({"lines": (qs.get("lines", ["200"])[0] or "200")}, "lines", 200, 1, 500)
    except ApiError as e:
        return self.send_json(e.to_dict(), e.status)
    if not f.exists():
        return self.send_json({"name": name, "exists": False, "size": 0,
                               "mtime": None, "lines": []})
    try:
        size = f.stat().st_size
        mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(f.stat().st_mtime))
        # 只读尾部 512KB，防止日志变大后整读进内存
        with f.open("rb") as fp:
            fp.seek(max(0, size - 512 * 1024))
            tail = fp.read().decode("utf-8", errors="replace")
        tail_lines = tail.splitlines()[-lines_n:]
        return self.send_json({"name": name, "exists": True, "size": size,
                               "mtime": mtime, "lines": tail_lines})
    except OSError as e:
        return self.send_json({"error": f"读取日志失败：{e}", "code": "INTERNAL"}, 500)

def _get_models(self, path):
    # 评审BUG-12：推荐位动态计算（已安装优先 + 硬件档位），每类恰好 1 个
    pubs = [model_public(m) for m in MODELS]
    _mark_recommended(pubs)
    return self.send_json({"models": pubs})

def _get_models_status(self, path):
    # 口径统一：与 /api/models 的 installed 判定一致（精确匹配，无兜底）。
    # 单模型判定逻辑抽到模块级 _status_one（stt/tts/llm 三段）
    # M-20：Ollama 渠道条目剔除——它们不是本地可加载模型，混在 status 里
    # 返回 installed:false 会误导前端（卡片/下拉按 id 查表）
    stt_paths = stt_installed_paths()
    results = [_status_one(m, stt_paths) for m in MODELS if m.get("channel") != "ollama"]
    return self.send_json({"models": results})

# NEW-02（v1.1）：首跑体检向导的模型层聚合——前端向导页调它拿 LLM/TTS/STT 三项状态
#（backend 连通性由前端自己 ping /api/health；麦克风权限只能在前端测）
def _get_onboarding_check(self, path):
    # 2027-01-02 性能修复（用户反馈「体检向导缓慢」）：旧版每次体检都用
    # running_alias() 裸探 8080（超时 3s、无缓存）——在「连接被拒」返回慢的
    # 机器上（实测本机 ~2s），体检要等满探活才出结果。改用 _guard_running_alias()：
    # 1s 超时 + 5s TTL 缓存（与 M-04 守卫同一口径），连续体检/复检几乎零等待。
    from model_runtime import _guard_running_alias, alias_of
    from models import recommend_llm_id
    stt_paths = stt_installed_paths()
    items = []
    # ① LLM 三态（2026-12-31 修复 P0-3）：只查「有没有某个模型文件」不够——
    #    已下载没加载时用户看到 ✅ 却在聊天页拿到演示回复。
    #    运行中 → ok；已安装但没跑 → warn + 「▶ 立即启用」；一个都没装 → warn + 去模型库。
    llm_local = [x for x in MODELS if x["kind"] == "llm" and x.get("channel", "local") != "ollama"]
    installed_llms = [x for x in llm_local if model_installed(x["id"])]
    rec_id = recommend_llm_id()
    installed_llms.sort(key=lambda x: 0 if x["id"] == rec_id else 1)
    try:
        running = _guard_running_alias()
    except Exception:
        running = None
    running_entry = next((x for x in llm_local if running and (alias_of(x) or "") == running), None)
    if running and (running_entry or not installed_llms):
        items.append({"id": "llm", "title": "AI 对话模型", "state": "ok",
                      "detail": f"运行中：{running_entry['name'] if running_entry else running}（{running}）",
                      "action": "models"})
    elif installed_llms:
        top = installed_llms[0]
        items.append({"id": "llm", "title": "AI 对话模型", "state": "warn",
                      "detail": f"已下载 {top['name']}，但对话模型还没加载——点右侧「▶ 立即启用」加载它（约 5~30 秒）",
                      "action": f"activate:{top['id']}", "actionLabel": "▶ 立即启用"})
    else:
        rec_m = next((x for x in llm_local if x["id"] == rec_id), None)
        items.append({"id": "llm", "title": "AI 对话模型", "state": "warn",
                      "detail": "尚未安装——没有它只能使用离线课程（演示模式），建议在模型库下载"
                                + (f"推荐模型 {rec_m['name']}" if rec_m else "推荐模型"),
                      "action": "models"})
    # ② TTS：默认音色文件完整性（缺 .onnx.json → fail；未下载 → warn）
    tts_m = next((x for x in MODELS if x["id"] == "en_US-lessac-medium"), None)
    if tts_m:
        st = _status_one(tts_m, {})
        state = "ok" if st.get("installed") else ("fail" if st.get("incomplete") else "warn")
        items.append({"id": "tts", "title": "语音朗读音色",
                      "state": state,
                      "detail": st.get("reason") or ("已安装" if st.get("installed") else "未下载——发音示范无法播放，建议在模型库下载"),
                      "action": "models"})
    # ③ STT：默认模型目录布局 + 预热状态（warming → warn；failed → warn 带原因）
    mid = DEFAULT_STT_MODEL
    ready = mid in stt_paths or find_stt_model(mid) is not None
    warm_info = WARM.get("stt") or {}
    warm = warm_info.get("state", "")
    warm_detail = str(warm_info.get("detail", ""))
    # 2026-12-31 修复（P1-1）：启动时模型还没下载 → 预热 failed；现在文件已就绪，
    # 不能再拿着旧 failed 状态报「预热失败」——重新预热并如实显示「预热中」
    if ready and warm == "failed" and ("未找到可用的本地语音识别模型" in warm_detail or "未安装" in warm_detail):
        try:
            from ai import warm_stt_async
            warm_stt_async()
            warm = "warming"
        except Exception:
            pass
    if not ready:
        items.append({"id": "stt", "title": "语音识别模型", "state": "warn",
                      "detail": f"未下载 {mid}——麦克风转写不可用，建议在模型库下载", "action": "models"})
    elif warm == "warming":
        items.append({"id": "stt", "title": "语音识别模型", "state": "warn",
                      "detail": "正在预热加载，首次转写可能稍慢，请稍候", "action": None})
    elif warm == "failed":
        items.append({"id": "stt", "title": "语音识别模型", "state": "warn",
                      "detail": "预热失败（不影响懒加载兜底）：" + warm_detail[:200], "action": None})
    else:
        items.append({"id": "stt", "title": "语音识别模型", "state": "ok",
                      "detail": "模型就绪，可开始说话练习", "action": None})
    # NEW-R2-04「状态 × 动作」矩阵：action=models 的项按状态给按钮文案——
    # ok → 「查看模型库」，warn/fail → 「去修复 →」（前端 onboarding.js 有同口径兜底）
    for it in items:
        if it.get("action") == "models":
            it["actionLabel"] = "查看模型库" if it["state"] == "ok" else "去修复 →"
    return self.send_json({"items": items, "version": APP_VERSION})


def _get_download_status(self, path):
    """FIX-R3-07：已废弃的旧版下载状态接口 → 410 GONE。
    下载进度请用 /api/models/download/<id>（SSE 流）或 /api/models/download/tasks（任务表）。"""
    return self.send_json({"error": "该接口已废弃，请使用 /api/models/download/tasks",
                           "code": "GONE"}, 410)

    # 产品建议 1.5/2.2：SRS 复习调度（GET，返回 data/reviews.json 的 词→状态 表）
def _get_reviews(self, path):
    try:
        with user_lock("reviews.json"):
            data = load_reviews()
        return self.send_json({"reviews": data})
    except Exception as e:
        # BE-01：裸 error 出口改走统一出口（带 code）
        return self.send_error(e, 500, "INTERNAL")

    # FIX-11（FIX-03 改动 B）：服务端组 SRS 复习队列——队列规则只维护一处，
    # 前端优先用它、失败回退本地 buildReviewDeck。
    # ?limit_due=20&limit_new=10&mode=smart|all → {deck, due_count, new_count, total_vocab}
def _get_reviews_queue(self, path):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    try:
        limit_due = parse_int({"limit_due": (qs.get("limit_due", ["20"])[0] or "20")},
                              "limit_due", 20, 0, 200)
        limit_new = parse_int({"limit_new": (qs.get("limit_new", ["10"])[0] or "10")},
                              "limit_new", 10, 0, 200)
        mode = (qs.get("mode", ["smart"])[0] or "smart").strip().lower()
        if mode not in ("smart", "all"):
            raise ApiError("INVALID_FIELD", 400, "mode 须为 smart 或 all", field="mode")
    except ApiError as e:
        return self.send_json(e.to_dict(), e.status)
    try:
        words = load_vocab()
        with user_lock("reviews.json"):
            reviews = load_reviews()
        today = today_date()
        lower_map = {str(k).lower(): v for k, v in reviews.items()}
        # FIX-17：vocab.json 条目是 {w,p,m,e,...} 字典——原实现 str(dict) 匹配
        # reviews 的「词」键永远 miss（due 恒空、smart 队列只剩新词）。统一取词：
        def word_of(v):
            return str(v.get("w", "")).strip() if isinstance(v, dict) else str(v).strip()
        def entry_of(v):
            return lower_map.get(word_of(v).lower())
        if mode == "all":
            deck = list(words)
        else:
            due = sorted(
                (w for w in words
                 if (e := entry_of(w)) and e.get("due") and str(e.get("due")) <= today),
                key=lambda w: int((entry_of(w) or {}).get("level") or 0))[:limit_due]
            fresh = [w for w in words if not entry_of(w)][:limit_new]
            deck = due + fresh
        due_count = sum(1 for w in deck
                        if (e := entry_of(w)) and e.get("due") and str(e.get("due")) <= today)
        new_count = sum(1 for w in deck if not entry_of(w))
        return self.send_json({"deck": deck, "due_count": due_count,
                               "new_count": new_count, "total_vocab": len(words)})
    except ApiError as e:
        return self.send_json(e.to_dict(), e.status)
    except Exception as e:
        return self.send_json({"error": str(e), "code": "INTERNAL"}, 500)

    # P1-4：今日学习进度（GET，返回 data/progress.json）
    # P2-4 按日期重置：GET 时先检查 day.date，跨天则清零 day 计数再返回
def _get_progress(self, path):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    try:
        with user_lock("progress.json"):
            data = load_progress()   # BE-15：统一读取入口
        # FIX-12：schema v2 迁移（幂等）必须在跨天清零之前——否则旧 day
        # 数据还没进 history 就被清掉，周点阵/热力图缺当天记录
        data = migrate_progress(data)
        # 跨天判定：day.date != 今天 → day 计数归零（累计值保留）
        data = reset_day_if_stale(data)
        # F-5：打卡天数随 GET 返回（连续打卡 N 天）；口径统一为 day.streak.count
        streak = data['day'].get('streak') or {}
        st_days = streak.get('days') if isinstance(streak.get('days'), list) else []
        data['day']['streak'] = {'days': st_days, 'lastDate': streak.get('lastDate', ''), 'count': len(st_days)}
        data['streak_days'] = len(st_days)  # GET 直接给 streak 天数，前端首页渲染用
        # FIX-12：?lite=1 不带 history（首页轮询用，避免每次拖 366 天数据）
        if qs.get("lite", [""])[0] == "1":
            lite = {k: v for k, v in data.items() if k != "history"}
            return self.send_json({"progress": lite, "hasHistory": True})
        return self.send_json({"progress": data})
    except Exception as e:
        # BE-01：裸 error 出口改走统一出口（带 code）
        return self.send_error(e, 500, "INTERNAL")

    # F-01（评审文档）今日学习任务清单：读 progress/reviews/vocab + 当日计数，
    # 组装「现在该做什么、做完没有」的条目；前端首页 #today-plan 卡片渲染。
def _get_today_plan(self, path):
    try:
        with user_lock("progress.json"):
            pdata = load_progress()
        pdata = migrate_progress(pdata)
        pdata = reset_day_if_stale(pdata)
        day = pdata.get("day") or {}
        words = load_vocab()
        with user_lock("reviews.json"):
            reviews = load_reviews()
        today = today_date()
        lower_map = {str(k).lower(): v for k, v in reviews.items()}
        # FIX-17：vocab.json 条目是字典 {w,...}——原实现 str(dict) 匹配 reviews 的
        # 「词」键永远 miss（due_count 恒 0 → 「复习到期单词」任务从未生成；
        # new_count 恒全量）。统一取词后再匹配。
        def word_of(v):
            return str(v.get("w", "")).strip() if isinstance(v, dict) else str(v).strip()
        due_count = sum(1 for v in words
                        if (e := lower_map.get(word_of(v).lower()))
                        and e.get("due") and str(e.get("due")) <= today)
        new_count = sum(1 for v in words if word_of(v).lower() not in lower_map)
        items = []
        # 复习到期词：FIX-17 done 口径改「按词」——读 day.words_reviewed（每卡评分即上报）；
        # 旧前端数据只有 day.reviewed（按组），words_reviewed 为 0 时回退兼容
        wr = int(day.get("words_reviewed") or 0) or int(day.get("reviewed") or 0)
        if due_count > 0:
            t = min(due_count, 10)
            items.append({"id": "review_due", "type": "vocab", "title": "复习到期单词",
                          "target": t, "done": min(wr, t),
                          "cta": "#vocab"})
        # 新学单词：FIX-17 done 单位回到「词」——读 day.words_new；
        # 旧口径用 day.sets（组）冒充词数，words_new 为 0 时回退兼容
        wn = int(day.get("words_new") or 0) or int(day.get("sets") or 0)
        if new_count > 0:
            t = min(new_count, 10)
            items.append({"id": "learn_new", "type": "vocab", "title": f"新学 {t} 个单词",
                          "target": t, "done": min(wn, t),
                          "cta": "#vocab"})
        # 听读练习 3 句：FIX-R5-10（v0.7.12，评审 P2-1）——跟读（listen_rounds）与听写（dictation_rounds）
        # 拆开存储、合并计 done；任务名亦改为「跟读或听写」，不再把听写算成「跟读」
        _listen_done_today = int(day.get("listen_rounds") or 0) + int(day.get("dictation_rounds") or 0)
        items.append({"id": "listen_3", "type": "listen", "title": "完成 3 句听读练习（跟读或听写）",
                      "target": 3, "done": min(_listen_done_today, 3),
                      "cta": "#listening"})
        # AI 对话 3 轮：done 取今日真实对话轮数（rounds，演示回复不计）
        # FIX-R2-13：文案去掉内部口径「当日归档」——done 仍按当日归档计（rounds）
        items.append({"id": "chat_3", "type": "chat", "title": "与 AI 对话 3 轮",
                      "target": 3, "done": min(int(day.get("rounds") or 0), 3),
                      "cta": "#chat"})
        # F-03 集成：语法错题到期数（due<=today 且未掌握）作为一条任务，CTA 到复习页错题本
        with user_lock("mistakes.json"):
            mitems = load_mistakes()["items"]
        due_mistakes = sum(1 for x in mitems
                           if not x.get("masteredAt") and str(x.get("due") or "") <= today)
        if due_mistakes > 0:
            # FIX-16：done 读当日 mistakes_retried 累计（/api/mistakes/retry 每次有效重练 +1）
            done_m = min(int(day.get("mistakes_retried") or 0), min(due_mistakes, 5))
            items.append({"id": "mistakes_due", "type": "vocab", "title": f"重练 {min(due_mistakes, 5)} 条语法错题",
                          "target": min(due_mistakes, 5), "done": done_m, "cta": "#vocab"})
        # 时长达标项：FIX-16 目标分钟参数化——前端带 ?goal=（与设置页一致，10~240），缺省 25
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        goal = 25
        if qs.get("goal"):
            try:
                goal = parse_int({"goal": qs["goal"][0]}, "goal", 25, 10, 240)
            except ApiError:
                goal = 25   # 非法 goal 静默回缺省，不让今日任务卡因参数错误整卡消失
        # FIX-R2-10：时长任务常驻（原实现只有达标后才出现，任务清单中途从 4 项变 5 项，无法当 to-do）
        mins_val = float(day.get("mins") or 0)
        items.append({"id": "goal_min", "type": "time", "title": f"达到今日 {goal} 分钟目标",
                      "target": goal, "done": min(int(round(mins_val)), goal), "cta": ""})
        completed = sum(1 for it in items if it["done"] >= it["target"])
        return self.send_json({"date": today, "items": items,
                               "completed": completed, "total": len(items)})
    except Exception as e:
        return self.send_error(e, 500, "INTERNAL")

def _get_export(self, path):
    # FIX-12：导出全量备份（词书/收藏/设置仍由前端补齐后整包落盘）
    # 评审BUG-05（P0-5）：本响应保持 v1 结构不变（向后兼容旧工具）；
    # 前端拿到后补 frontend 段并升 schemaVersion=2 再落盘。
    # R8 WP5（B-01）：信封升 v3——kind 标识键 + appVersion + user(id/name，不含 token)
    # + mistakes/customAgents/dictFeedback/quizAttempts 真值入包；
    # 兼容键 format/schemaVersion/app 保留，旧前端/旧工具照常可用。
    try:
        with user_lock("progress.json"):
            progress = load_progress()   # BE-15：统一读取入口
            progress = migrate_progress(progress)
        with user_lock("reviews.json"):
            reviews = load_reviews()
        with user_lock("chats.json"):
            chats = load_chats()["chats"]
        with user_lock("lesson_runs.json"):
            lesson_runs = load_lesson_runs()["runs"]
        with user_lock("weakness.json"):
            weakness = load_weakness_cache()
        with user_lock("weakness_log.json"):
            weakness_log = load_weakness_log()
        # R8 WP5：错题/自定义 Agent/查词反馈/小测记录入包（只读，缺文件 → 空骨架）
        mistakes = load_mistakes()
        custom_agents = load_custom()
        dict_feedback = _read_dict_feedback()
        quiz_attempts = _read_quiz_attempts()
        # FEAT-R3-04：纠错反馈（JSONL → 数组；行损坏跳过，不阻断导出）
        grammar_feedback = []
        try:
            gf = current_file("grammar_feedback.jsonl")
            if gf.exists():
                for ln in gf.read_text(encoding="utf-8", errors="replace").splitlines():
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        grammar_feedback.append(json.loads(ln))
                    except Exception:
                        continue
        except Exception:
            grammar_feedback = []
        # 身份段：只报 id/name，绝不带 token（AC-WP5-01）
        uid = uid_for_token(self.headers.get("X-User-Token") or "")
        u = get_user(uid) if uid else None
        user = {"id": u["id"], "name": u.get("name") or ""} if u else None
        return self.send_json({
            "kind": "speakthread-backup",     # R8 v3 信封标识键
            "format": "lingoleap-backup",     # 兼容键（前端 data.js / 旧工具仍读它）
            "schemaVersion": 3,
            "version": 3,
            "app": APP_VERSION,   # FIX-R3-08：与 /api/health.version 同源（兼容键）
            "appVersion": APP_VERSION,   # R8：显式版本字段（恢复时比对，不匹配只告警）
            "user": user,
            "exportedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "data": {
                "progress": progress, "reviews": reviews, "chats": chats,
                # FEAT-01：课时记录随整包导出（新增字段——旧工具忽略未知键，向后兼容）
                "lessonRuns": lesson_runs,
                # FEAT-02：弱点画像缓存 + 事件日志（派生数据，导入时可整体重建）
                # FIX-R9-WP9#8（v0.7.16）：空日志导出骨架而非 {}，避免回灌时误报警
                "weakness": weakness, "weaknessLog": weakness_log or {"schemaVersion": 1, "events": []},
                # FEAT-R3-04：纠错准确性反馈（纯新增，向后兼容）
                "grammarFeedback": grammar_feedback,
                # R8 WP5：真值入包（纯新增键，旧工具忽略——向后兼容）
                "mistakes": mistakes, "customAgents": custom_agents,
                "dictFeedback": dict_feedback, "quizAttempts": quiz_attempts,
                # 前端补齐的三块：后端只给占位，前端组装时覆盖
                "wordbook": [], "favorites": [], "settings": {},
            },
        })
    except Exception as e:
        return self.send_json({"error": f"导出失败：{e}", "code": "EXPORT_FAILED"}, 500)


def _read_dict_feedback():
    """读当前用户 dict_feedback.json（不存在/损坏 → 空骨架）。导出用，只读。"""
    p = current_file("dict_feedback.json")
    if not p.exists():
        return {"entries": []}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("entries"), list):
            return d
    except Exception:
        pass
    return {"entries": []}


def _read_quiz_attempts():
    """读当前用户 quiz_attempts.json（不存在/损坏 → 空骨架）。导出用，只读。
    R8 WP5（P1-10/B-01）：小测记录纳入真值备份；写入方（学习工作台）R8 后续接入。"""
    p = current_file("quiz_attempts.json")
    if not p.exists():
        return {"schemaVersion": 1, "attempts": []}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("attempts"), list):
            return d
    except Exception:
        pass
    return {"schemaVersion": 1, "attempts": []}

def _get_quiz_attempts(self, path):
    # R8 WP2（§2.4）：小测记录查询（?courseId=&lessonIdx=&limit=，按用户隔离）——
    # 结课判断与成果卡数据源；按 completedAt 倒序。
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
    limit = parse_int({"limit": qs.get("limit", ["20"])[0]}, "limit", 20, 1, 200)
    course_id = (qs.get("courseId") or [""])[0].strip()[:100]
    lesson_raw = (qs.get("lessonIdx") or [""])[0].strip()
    lesson_idx = None
    if lesson_raw:
        try:
            lesson_idx = int(lesson_raw)
        except ValueError:
            return self.send_json({"error": "lessonIdx 须为整数",
                                   "code": "INVALID_FIELD", "field": "lessonIdx"}, 400)
    with user_lock("quiz_attempts.json"):
        d = _read_quiz_attempts()
    atts = d.get("attempts") or []
    if course_id:
        atts = [x for x in atts if isinstance(x, dict) and x.get("courseId") == course_id]
    if lesson_idx is not None:
        atts = [x for x in atts if isinstance(x, dict) and x.get("lessonIdx") == lesson_idx]
    atts = sorted(atts, key=lambda x: str(x.get("completedAt") or ""), reverse=True)
    return self.send_json({"attempts": atts[:limit], "total": len(atts)})

def _get_chats(self, path):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    # FEAT-02：归档列表（不带 messages，按 startedAt 倒序）
    limit = parse_int({"limit": qs.get("limit", ["50"])[0]}, "limit", 50, 1, 500)
    with user_lock("chats.json"):
        d = load_chats()
    # R12（v0.7.24，审计 §3.24.3/F2）：slim 记录补摘要——历史列表对「仅服务端」
    # 条目不再显示「（无消息内容）」：preview 取最后 2 条消息文本（截断 80 字），
    # lastTime 取最后一条消息的 time（无则前端回落 recUpdatedAtMs）。
    by_id = {c.get("id"): c for c in d["chats"]}
    slim = []
    for c in d["chats"]:
        s = {k: v for k, v in c.items() if k != "messages"}
        msgs = c.get("messages") or []
        text = " · ".join(str(m.get("text") or "") for m in msgs[-2:] if isinstance(m, dict))
        s["preview"] = text[:80]
        if msgs and isinstance(msgs[-1], dict) and msgs[-1].get("time"):
            s["lastTime"] = msgs[-1].get("time")
        slim.append(s)
    slim.sort(key=lambda c: int(c.get("startedAt") or 0), reverse=True)
    return self.send_json({"chats": slim[:limit], "total": len(slim)})


# R12（v0.7.24，审计 §3.24.2）：损坏自愈事件计数（进程内，与 _GRAMMAR_METRICS
# 同口径的「本次后端进程启动以来」语义）——store.recover_from_backups 成功后
# 调 note_recovery()；/api/recovery 供前端启动时拉取（私有，带用户身份）。
_RECOVERY_EVENTS = []
_RECOVERY_LOCK = threading.Lock()


def note_recovery(name, from_file):
    with _RECOVERY_LOCK:
        _RECOVERY_EVENTS.append({"file": name, "from": from_file,
                                 "at": int(time.time() * 1000)})


def _get_state(self, path):
    """R12（v0.7.24，审计 §3.24.1/G1）：学习状态服务端为源——
    GET /api/state → {state: {...} | null, updatedAt: <ms>}。
    无 state.json / 损坏 → state=null（前端据此判断首次上传/自愈口径）。"""
    with user_lock("state.json"):
        return self.send_json(load_user_state())


def _get_backups(self, path):
    """R12（v0.7.24，审计 §3.24.2）：备份列表——data/users/<uid>/backups/
    下全部条目（每日备份 *.json + 现场目录 pre-restore-* 等），按时间倒序。"""
    return self.send_json({"backups": list_user_backups()})


def _get_recovery(self, path):
    """R12（v0.7.24，审计 §3.24.2）：损坏自愈报告——进程内计数器，
    前端启动时拉取并 toast「已从备份恢复 xx.json」。"""
    with _RECOVERY_LOCK:
        return self.send_json({"ok": True, "recovery": list(_RECOVERY_EVENTS)})

def _get_lesson_runs(self, path):
    # FEAT-01：课时记录列表（?courseId=&limit=，按 endedAt 倒序）
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
    limit = parse_int({"limit": qs.get("limit", ["50"])[0]}, "limit", 50, 1, 200)
    course_id = (qs.get("courseId") or [""])[0].strip()[:100]
    with user_lock("lesson_runs.json"):
        d = load_lesson_runs()
    runs = d["runs"]
    if course_id:
        runs = [x for x in runs if x.get("courseId") == course_id]
    runs = sorted(runs, key=lambda x: str(x.get("endedAt") or ""), reverse=True)
    return self.send_json({"runs": runs[:limit], "total": len(runs)})

def _get_lesson_runs_latest(self, path):
    # FEAT-01：某课程/课时的最近一条记录（?courseId=&lessonIdx=）——课程详情「回看」用
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
    course_id = (qs.get("courseId") or [""])[0].strip()[:100]
    lesson_raw = (qs.get("lessonIdx") or [""])[0].strip()
    lesson_idx = None
    if lesson_raw:
        try:
            lesson_idx = int(lesson_raw)
        except ValueError:
            return self.send_json({"error": "lessonIdx 须为整数",
                                   "code": "INVALID_FIELD", "field": "lessonIdx"}, 400)
    with user_lock("lesson_runs.json"):
        d = load_lesson_runs()
    runs = d["runs"]
    if course_id:
        runs = [x for x in runs if x.get("courseId") == course_id]
    if lesson_idx is not None:
        runs = [x for x in runs if x.get("lessonIdx") == lesson_idx]
    if not runs:
        return self.send_json({"run": None})
    latest = sorted(runs, key=lambda x: str(x.get("endedAt") or ""), reverse=True)[0]
    return self.send_json({"run": latest})

def _get_stats(self, path):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    # FEAT-07（M4）：学习周报聚合 —— 数据源 progress.history（FIX-12）
    # ?range=7|30（1~365）&goal=每日目标分钟（前端设置传，默认 25）
    try:
        rng = parse_int({"range": qs.get("range", ["7"])[0]}, "range", 7, 1, 365)
        goal = parse_int({"goal": qs.get("goal", ["25"])[0]}, "goal", 25, 1, 240)
    except ApiError as e:
        return self.send_json(e.to_dict(), e.status)
    try:
        with user_lock("progress.json"):
            progress = load_progress()   # BE-15：统一读取入口
        progress = migrate_progress(progress)
        history = progress.get("history") or {}
        streak_days = ((progress.get("day") or {}).get("streak") or {}).get("days") or []
    except Exception as e:
        return self.send_json({"error": f"统计失败：{e}", "code": "INTERNAL"}, 500)
    today = datetime.date.today()
    days, active = [], 0
    t_mins = t_rounds = t_sets = t_listen = t_reviewed = 0
    # FIX-R7-09（v0.7.14）：听写 / 背词 4 个口径（_post_progress 写入，旧字段不动）
    t_dict = t_wnew = t_wrev = t_vocab = 0
    for i in range(rng - 1, -1, -1):
        d = today - datetime.timedelta(days=i)
        key = d.isoformat()
        rec = history.get(key) or {}
        # FIX-15：mins 不再 int() 截断（保留两位小数）；听读/复习计入活跃与明细
        mins = round(float(rec.get("mins") or 0), 2)
        rounds = int(rec.get("rounds") or 0)
        sets = int(rec.get("sets") or 0)
        listen_r = int(rec.get("listen_rounds") or 0)
        reviewed = int(rec.get("reviewed") or 0)
        # FIX-R7-09（v0.7.14）：听写 / 背词 4 个口径（_post_progress 写入，旧字段不动）
        dict_r = int(rec.get("dictation_rounds") or 0)
        w_new = int(rec.get("words_new") or 0)
        w_rev = int(rec.get("words_reviewed") or 0)
        v_rounds = int(rec.get("rounds_vocab") or 0)
        t_mins += mins; t_rounds += rounds; t_sets += sets; t_listen += listen_r; t_reviewed += reviewed
        t_dict += dict_r; t_wnew += w_new; t_wrev += w_rev; t_vocab += v_rounds
        if mins > 0 or rounds or sets or listen_r or reviewed or dict_r or w_new or w_rev or v_rounds:
            active += 1
        # FIX-R2-04：达标唯一定义 = 当日学习分钟 ≥ 目标（与首页环/热力图/周报柱/导出同源）。
        # "≥3 轮对话" 曾作为兜底达标条件，导致同一天首页"进行中"、周报"达标"，现废弃；
        # 若将来要保留，必须作为设置项并同步改 progress.js / home.js。
        days.append({"date": key, "mins": mins, "rounds": rounds, "sets": sets,
                     "listenRounds": listen_r, "reviewed": reviewed,
                     # FIX-R7-09：新增可选字段（旧前端忽略）——goalMet 口径不动（仍只看 mins）
                     "dictationRounds": dict_r, "wordsNew": w_new,
                     "wordsReviewed": w_rev, "vocabRounds": v_rounds,
                     "goalMet": bool(mins >= goal)})
    # streak：current = 从今天往回连续打卡的天数；longest = 打卡日序列最长连续段
    ds = sorted(set(streak_days))
    def _streak_run(seq):
        best = run = 0
        prev = None
        for x in seq:
            d0 = datetime.date.fromisoformat(x)
            run = run + 1 if (prev and (d0 - prev).days == 1) else 1
            prev = d0
            best = max(best, run)
        return best
    # FIX-15：longest 取「写入时固化的 longestStreak」与当前 days 序列最长段的较大者
    # （断签会把 streak.days 重置，只靠当前序列会把历史最长算丢）
    longest = max(int(progress.get("longestStreak") or 0), _streak_run(ds) if ds else 0)
    current = 0
    probe = today
    ds_set = set(ds)
    while probe.isoformat() in ds_set:
        current += 1
        probe -= datetime.timedelta(days=1)
    # FEAT-R7-03（v0.7.14）：topErrors 真正聚合（此前是空数组占位）——见 _top_errors()
    return self.send_json({
        "range": rng, "goal": goal, "days": days,
        # FIX-R7-09（v0.7.14）：totals 内新增可选字段——旧前端忽略；新前端据此做口径卡
        "totals": {"mins": round(t_mins, 2), "rounds": t_rounds, "sets": t_sets,
                   "listenRounds": t_listen, "reviewed": t_reviewed, "activeDays": active,
                   "dictationRounds": t_dict, "wordsNew": t_wnew,
                   "wordsReviewed": t_wrev, "vocabRounds": t_vocab},
        "streak": {"current": current, "longest": longest},
        "topErrors": _top_errors(today, rng),
    })

# ------------------------------------------------------------------
# FEAT-R7-03（v0.7.14）：高频错误真正聚合——替代旧实现里的空数组占位
# 来源：① data/users/<uid>/chats.json 每个归档的 fixes（按 endedAt 本地日期
#        落入 [today-(rng-1), today] 区间；时间戳 ms/s 兼容）；
#       ② data/users/<uid>/mistakes.json 的句子错题（kind=="sentence"，权重 count）。
# 去重：同一 (before.lower(), after.lower()) 只计一条，显示用首次出现的原文；
# 排序：count 降序，同分按首次出现顺序（order 字典记序号，避免 O(n²)）；Top5。
# 兼容：chats.json 顶层 {"chats":[...]} 或 [...] 都可；before/after 为空或
#       超 80 字符的跳过。注意：mistakes.json 条目实际字段是 orig/fixed
#       （store.py 注释为准），文档写的 before/after 已适配为两键都试。
# 锁：chats.json / mistakes.json 都要持 user_lock；本函数内部自行加锁。
# 任何数据源读取失败都静默跳过（不阻断 /api/stats 主响应）。
# ------------------------------------------------------------------
def _top_errors(today, rng):
    """FEAT-R7-03（v0.7.14）：区间内最常出错 Top5。
    返回 [{"before": "...", "after": "...", "count": n}]，
    按 count 降序、同分按首次出现顺序；无数据 → []。"""
    start = (today - datetime.timedelta(days=rng - 1)).isoformat()
    end = today.isoformat()
    cnt, first, order = {}, {}, {}

    def _day(ts):
        """毫秒/秒时间戳 → 本地日期 ISO 串；解析失败 → ""（不参与区间过滤即跳过）。"""
        try:
            ts = float(ts)
            if ts <= 0:
                return ""
            return datetime.date.fromtimestamp(ts / (1000.0 if ts > 1e11 else 1.0)).isoformat()
        except (TypeError, ValueError, OSError, OverflowError):
            return ""

    def _add(b, a, n):
        k = (b.lower(), a.lower())
        cnt[k] = cnt.get(k, 0) + n
        if k not in first:
            first[k] = (b, a)
            order[k] = len(order)

    try:
        with user_lock("chats.json"):
            d = load_chats()
        chats = d.get("chats") if isinstance(d, dict) else d
        for c in chats or []:
            if not isinstance(c, dict):
                continue
            day = _day(c.get("endedAt") or c.get("updatedAt") or 0)
            if not (start <= day <= end):
                continue
            for f in (c.get("fixes") or []):
                if not isinstance(f, dict):
                    continue
                b, a = str(f.get("before") or "").strip(), str(f.get("after") or "").strip()
                if not b or not a or len(b) > 80 or len(a) > 80:
                    continue
                _add(b, a, 1)
    except Exception:
        pass
    try:
        with user_lock("mistakes.json"):
            d2 = load_mistakes()
        items = d2.get("items") if isinstance(d2, dict) else d2
        for m in items or []:
            if not isinstance(m, dict):
                continue
            if m.get("kind") != "sentence":   # 文档口径：只计句子类错题（对话纠错入的 kind=sentence）
                continue
            b = str(m.get("before") or m.get("orig") or "").strip()
            a = str(m.get("after") or m.get("fixed") or "").strip()
            if not b or not a or len(b) > 80 or len(a) > 80:
                continue
            _add(b, a, max(1, int(m.get("count") or 1)))
    except Exception:
        pass
    if not cnt:
        return []
    keys = sorted(cnt, key=lambda k: (-cnt[k], order.get(k, 0)))[:5]
    return [{"before": first[k][0], "after": first[k][1], "count": cnt[k]} for k in keys]

def _get_custom(self, path):
    # FEAT-08（M4）：自定义角色 / 场景清单（内置项在前端只读，不落这里）
    try:
        with user_lock("custom_agents.json"):
            d = load_custom()
    except Exception as e:
        return self.send_json({"error": f"读取自定义配置失败：{e}", "code": "INTERNAL"}, 500)
    return self.send_json(d)

def _get_llm_config_default(self, path):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    # 前端切换后端时取默认地址/模型（开箱可用：四种后端各自约定）
    b = (qs.get("backend", ["llama.cpp"])[0] or "").strip().lower()
    DEFAULTS = {
        "llama.cpp": {"endpoint": "http://127.0.0.1:8080", "model": "qwen2.5-3b", "models": ["qwen2.5-3b", "qwen2.5-7b", "llama3.1-8b"], "style": "gguf"},
        "ollama": {"endpoint": "http://localhost:11434", "model": "qwen2.5:3b", "models": ["qwen2.5:3b", "qwen2.5:7b", "llama3.1:8b", "gemma3:4b"], "style": "colon"},
        "lm studio": {"endpoint": "http://localhost:1234", "model": "qwen2.5-3b", "models": ["qwen2.5-3b", "qwen2.5-7b", "llama3.1-8b"], "style": "gguf"},
        "vllm": {"endpoint": "http://localhost:8000", "model": "qwen2.5-3b", "models": ["qwen2.5-3b", "qwen2.5-7b", "llama3.1-8b"], "style": "gguf"},
    }
    d = DEFAULTS.get(b, DEFAULTS["llama.cpp"])
    return self.send_json({"backend": b or "llama.cpp", **d})

def _get_llm_tags(self, path):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    endpoint = normalize_local_url(qs.get("endpoint", ["http://127.0.0.1:8080"])[0]).rstrip("/")
    # P1#12：GET 带 endpoint 参数 → 过 URL 护栏，防被当 SSRF 探针
    # FIX-09：错误契约——带 code=BAD_ENDPOINT
    try:
        check_endpoint(endpoint)
    except ValueError as ve:
        return self.send_json({"error": str(ve), "code": "BAD_ENDPOINT"}, 400)
    # 识别后端类型：显式 backend 参数优先；未传时按端口表推断（BE-05）
    backend = (qs.get("backend", [None])[0] or "").lower()
    # KNOWN_PORTS 命中（如 11434 → Ollama /api/tags）否则按 OpenAI 兼容后端走 /v1/models
    if not backend:
        backend = infer_backend(endpoint)  # BE-05：端口表集中推断，非标端口不再误走 Ollama
    # 最小 chat 探测：服务在线 ≠ 模型可用（模型名不存在时 llama-server 会报错）
    model = qs.get("model", [""])[0].strip()
    probe = lambda err: (self.send_json({"ok": True, "model_ok": False, "error": err})
                         if model else None)
    # llama-server 对不存在的模型名不报错而是回退到已加载模型：
    # 先对照 /v1/models 清单，不在清单里直接判「模型不可用」
    def check_openai_model(endpoint, backend_raw, model, models):
        ids = [m.get("id") for m in models]
        aliases = sorted({a for m in models for a in (m.get("aliases") or [])})
        if ids and model not in ids + aliases:
            return False, ("已连接，但模型 " + model + " 未加载（已加载："
                           + ", ".join(str(i) for i in ids) + "），请在「📦 模型库」点它的「▶ 立即启用」，或在设置里改选已加载的模型")
        try:
            # 2026-12-31 提速：最少生成（max_tokens=8）——旧版不传上限，测试连接白等 3~5 秒
            reply = llm_chat(endpoint, backend_raw, model,
                             [{"role": "user", "content": "hi"}], timeout=15, max_tokens=8)
            if not (reply or "").strip():
                return False, "已连接，但模型 " + model + " 不可用（回复为空）"
        except Exception as e:
            return False, "已连接，但模型 " + model + " 不可用：" + str(e)[:150]
        return True, None
    try:
        # 与 llm_chat() 一致的兼容判定：llama.cpp / openai / lm studio / vllm 都走 /v1/models
        if backend in ("llama.cpp", "openai", "lm studio", "vllm"):
            # OpenAI 兼容后端（llama-server / vLLM / LMStudio）：走 /v1/models
            _, body, _ = http_forward("GET", endpoint + "/v1/models", timeout=5)
            data = json.loads(body.decode("utf-8"))
            models = data.get("data") or []
            if model:
                ok, err = check_openai_model(endpoint, qs.get("backend", [None])[0], model, models)
                if not ok:
                    return probe(err)
                return self.send_json({"ok": True, "model_ok": True, "models": models})
            return self.send_json({"ok": True, "models": models})
        elif endpoint.endswith(":8766"):
            # Python 后端：返回内置模型清单（id 即别名）
            models = [m["id"] for m in MODELS if m.get("backend") == "llama.cpp"]
            return self.send_json({"ok": True, "models": models})
        else:
            # Ollama：走 /api/tags
            _, body, _ = http_forward("GET", endpoint + "/api/tags", timeout=5)
            data = json.loads(body.decode("utf-8"))
            if model:
                try:
                    reply = llm_chat(endpoint, qs.get("backend", [None])[0], model,
                                     [{"role": "user", "content": "hi"}], timeout=15)
                    if not (reply or "").strip():
                        return probe("已连接，但模型 " + model + " 不可用（回复为空）")
                    return self.send_json({"ok": True, "model_ok": True,
                                           "models": data.get("models") or []})
                except Exception as e:
                    return probe("已连接，但模型 " + model + " 不可用：" + str(e)[:150])
            return self.send_json(data)
    except Exception as e:
        # SET-06：error 为空时补具体原因（如 llama-server 未启动或端口不可达），前端不再显示孤零零的「未连接：」
        # BE-01：契约要求 code——上游故障统一 UPSTREAM_ERROR
        return self.send_json({"error": str(e) or (endpoint + " 服务未启动或端口不可达"),
                               "code": "UPSTREAM_ERROR"}, 502)

def _get_stt_tts_ping(self, path):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    # P1#12 修复：ping 只做「文件校验 / 连通性探测」，不再加载数 GB 模型
    # （原实现探活一次就把整个模型载入内存）。口径与 /api/models 的
    # installed 判定一致（精确匹配，无兜底，含 .onnx.json 配套检查）。
    endpoint = qs.get("endpoint", [""])[0].rstrip("/")
    if not endpoint or endpoint == "local":
        # FIX-R5-14（v0.7.12，评审 P3）：模型没装是「正常状态」不是「探测失败」——
        # 旧版回 502 让浏览器控制台每条 ping 都红一次（评审里 console 唯一红字）；现在一律 200 + ok:false
        if path.startswith("/api/stt"):
            model = (qs.get("model", [None])[0] or "").strip()
            if find_stt_model(model or None):
                return self.send_json({"ok": True})
            return self.send_json({"ok": False, "reason": "not_installed",
                                   "error": "STT 模型未安装，请在模型库页下载"})
        voice = (qs.get("voice", [None])[0] or "").strip()
        if find_tts_voice(voice or None):
            return self.send_json({"ok": True})
        return self.send_json({"ok": False, "reason": "not_installed",
                               "error": "音色未安装（或缺 .onnx.json 配套文件），请在模型库页下载"})
    # 外部服务：先过 URL 护栏（SSRF 防护），再探连通性
    # FIX-09：错误契约——带 code=BAD_ENDPOINT
    try:
        check_endpoint(endpoint)
    except ValueError as ve:
        return self.send_json({"ok": False, "error": str(ve), "code": "BAD_ENDPOINT"}, 400)
    try:
        http_forward("GET", endpoint + "/", timeout=3)
        return self.send_json({"ok": True})
    except Exception as e:
        # BE-01：补 code（上游探活失败统一 UPSTREAM_ERROR）
        return self.send_json({"ok": False, "error": str(e), "code": "UPSTREAM_ERROR"}, 502)

    # round2 FEAT-12：每日一句——按 dayOfYear % N 取句（?date= 仅测试覆盖）
    # FE-16（pm-round3 M2）：?offset=N 当天「换一句」轮播（前端每日一句卡片的 🔄 按钮用）
def _get_daily(self, path):
    sents = load_daily()
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
    dayq = (qs.get("date", [None])[0] or "").strip()
    offq = (qs.get("offset", [None])[0] or "").strip()
    if dayq and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dayq):
        return self.send_json({"error": "date 须为 YYYY-MM-DD", "code": "INVALID_FIELD", "field": "date"}, 400)
    # FIX-19：正则过不了真实日期校验（2026-99-99 这类假日期曾 500 并透传异常串）
    if dayq:
        try:
            datetime.date.fromisoformat(dayq)
        except ValueError:
            return self.send_json({"error": "date 不是有效日期（如 2026-02-30、2026-99-99）",
                                   "code": "INVALID_FIELD", "field": "date"}, 400)
    offset = 0
    if offq:
        if not re.fullmatch(r"\d{1,6}", offq):
            return self.send_json({"error": "offset 须为 0-999999 的整数", "code": "INVALID_FIELD", "field": "offset"}, 400)
        offset = int(offq)
    if not sents:
        return self.send_json({"error": "每日一句数据缺失：data/daily_sentences.json",
                               "code": "NOT_FOUND"}, 404)
    s, today, total = today_sentence(sents, dayq or None, offset)
    return self.send_json({"date": today, "total": total, "offset": offset,
                           "scene": s.get("scene", ""), "en": s.get("en", ""),
                           "zh": s.get("zh", ""), "tip": s.get("tip", "")})

    # round2 语法错题本：GET 列表
    # F-03（评审文档）：排序改为「待巩固且到期（due<=today）优先 → 待巩固未到期 →
    # 已掌握（最近掌握在前）」，同档按 count 降序；响应加 pending/mastered 统计
def _get_mistakes(self, path):
    today = today_date()
    with user_lock("mistakes.json"):
        items = load_mistakes()["items"]
    # 三档拼装：到期待巩固（count 降序）→ 未到期待巩固（count 降序）→ 已掌握（最近在前）
    # NEW-R2-03：旧数据缺 kind → GET 自动补 "grammar"（只补响应视图，不回写文件）
    for x in items:
        x.setdefault("kind", "grammar")
    due_pool = sorted([x for x in items if not x.get("masteredAt") and str(x.get("due") or "") <= today],
                      key=lambda x: -(int(x.get("count") or 0)))
    later_pool = sorted([x for x in items if not x.get("masteredAt") and str(x.get("due") or "") > today],
                        key=lambda x: -(int(x.get("count") or 0)))
    done_pool = sorted([x for x in items if x.get("masteredAt")],
                       key=lambda x: str(x.get("masteredAt") or ""), reverse=True)
    items = due_pool + later_pool + done_pool
    mastered_n = len(done_pool)
    return self.send_json({"items": items, "total": len(items),
                           "pending": len(items) - mastered_n, "mastered": mastered_n})


def _get_weakness_profile(self, path):
    # FEAT-02：个人弱点画像（今日重点 2.0）——四路信号实时重算，无定时任务。
    # 信号：mistakes（14 天半衰期）/ reviews 到期遗忘词 / lesson_runs 目标句低分 / listenBest 低分句。
    # 只读派生计算 + 缓存落盘（decay 衰减系数保留在 weakness.json 里）。
    try:
        rules = load_rules()
        with user_lock("mistakes.json"):
            mistakes = load_mistakes()
        with user_lock("reviews.json"):
            reviews = load_reviews()
        with user_lock("lesson_runs.json"):
            runs = load_lesson_runs()["runs"]
        with user_lock("progress.json"):
            progress = load_progress()
        with user_lock("weakness.json"):
            cache = load_weakness_cache()
        profile = recompute(rules, mistakes, reviews, runs, progress, cache)
        save_weakness(cache)   # 回写最新分（派生可重建，落盘只为前端展示一致）
        return self.send_json(profile)
    except Exception as e:
        return self.send_json({"error": f"弱点画像计算失败：{e}", "code": "INTERNAL"}, 500)

def _get_weakness_log(self, path):
    # FEAT-02：任务完成事件日志（前端历史展示；只留最近 200 条）
    try:
        with user_lock("weakness_log.json"):
            log = load_weakness_log()
        return self.send_json({"events": log["events"][-50:], "total": len(log["events"])})
    except Exception as e:
        return self.send_json({"error": f"事件日志读取失败：{e}", "code": "INTERNAL"}, 500)

def _get_runtime_model_config(self, path):
    """GET /api/runtime/model-config：当前运行模型/配置目标/文件完整性/是否一致
    （设置页「运行中」标识与「回滚」按钮的数据源；§5.4 M-02 补路由）。"""
    import runtime_manager
    try:
        return self.send_json(runtime_manager.runtime_config_view())
    except Exception as e:
        return self.send_json({"error": f"运行配置读取失败：{e}", "code": "INTERNAL"}, 500)

def _get_download_tasks(self, path):
    """GET /api/models/download/tasks：下载任务快照列表（§5.6，M-14）。
    页面刷新后据此恢复各卡片的进度条；failed 的卡片显示上次失败原因 + 重试按钮。"""
    from download_manager import DOWNLOAD_MGR
    try:
        return self.send_json({"tasks": DOWNLOAD_MGR.tasks()})
    except Exception as e:
        return self.send_json({"error": f"下载任务读取失败：{e}", "code": "INTERNAL"}, 500)

def _get_download_stream(self, path):
    """GET /api/models/download/{id}/stream（§5.6，M-14）：重连订阅当前任务的
    SSE 进度流（浏览器刷新/断连后可接着看）。任务已结束 → 推一帧终态后关闭。
    复用 routes_post._download_sse 的旧前端帧翻译（percent/stage/done/error），
    models.js 的下载 reader 逻辑无需改动即可兼容。"""
    from download_manager import DOWNLOAD_MGR
    mid = urllib.parse.unquote(path.split("/")[-2])
    m = next((x for x in MODELS if x["id"] == mid), None)
    if not m:
        return self.send_json({"error": "model not found", "code": "NOT_FOUND"}, 404)
    if not DOWNLOAD_MGR.is_active(mid) and not DOWNLOAD_MGR.tasks():
        # 从未有过任务（或已全部清理）→ 直接 409，前端据此显示「未下载」
        return self.send_json({"error": "该模型没有下载任务记录", "code": "NO_ACTIVE_DOWNLOAD"}, 409)
    try:
        from api import routes_post
        routes_post._download_sse(self, mid, m)   # 模块级函数（同 routes_get 的用法）；Handler 上没有该方法
    except Exception as e:
        return self.send_json({"error": f"订阅下载进度失败：{e}", "code": "INTERNAL"}, 500)

def _get_model_switch_status(self, path):
    """切换轮询：GET /api/models/switch-status?jobId=… → 切换任务状态
    （state: switching/ready/failed/rolled_back/degraded + message）；同时回
    当前已加载模型 runningAlias（8080 没跑=null）与 model_state 快照。
    无 jobId → 回最近一次任务（last_job.json，重启后仍可回查，T-25）。"""
    import runtime_manager
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
    job_id = (qs.get("jobId") or [""])[0]
    return self.send_json(runtime_manager.RUNTIME.state_view(job_id or None))

def _get_notices(self, path):
    """R8 WP7（§9.1C）：第三方许可与条款内容入口——「关于」页据此展示许可说明。
    固定读根目录 THIRD_PARTY_NOTICES.md，不接受任何用户传入路径
    （.md 已在静态托管黑名单里，本 API 是唯一出口，故路径必须写死）。"""
    f = ROOT / "THIRD_PARTY_NOTICES.md"
    try:
        text = f.read_text(encoding="utf-8")
    except OSError:
        return self.send_json({"error": "许可文件不存在", "code": "NOT_FOUND"}, 404)
    return self.send_json({"ok": True, "version": APP_VERSION, "markdown": text})

GET_EXACT = {
    "/api/health": _get_health,
    "/api/notices": _get_notices,
    "/api/users": _get_users,
    "/api/whoami": _get_whoami,
    "/api/backend/logs": _get_backend_logs,
    "/api/models": _get_models,
    "/api/models/status": _get_models_status,
    "/api/models/switch-status": _get_model_switch_status,  # 热切换进度轮询
    "/api/runtime/model-config": _get_runtime_model_config,  # 运行配置视图（§5.4）
    "/api/models/download/tasks": _get_download_tasks,     # 下载任务快照（§5.6 M-14）
    "/api/models/download/status": _get_download_status,
    "/api/reviews": _get_reviews,
    "/api/reviews/queue": _get_reviews_queue,
    "/api/progress": _get_progress,
    "/api/today-plan": _get_today_plan,
    "/api/export": _get_export,
    "/api/chats": _get_chats,
    "/api/lesson-runs": _get_lesson_runs,            # FEAT-01：课时记录列表
    "/api/lesson-runs/latest": _get_lesson_runs_latest,  # FEAT-01：最近一条（课程详情回看）
    "/api/quiz/attempts": _get_quiz_attempts,          # R8 WP2（§2.4）：小测记录查询（结课/成果卡）
    "/api/state": _get_state,                             # R12（v0.7.24）：学习状态服务端为源
    "/api/backups": _get_backups,                         # R12（v0.7.24）：备份列表
    "/api/recovery": _get_recovery,                       # R12（v0.7.24）：损坏自愈报告
    "/api/stats": _get_stats,
    "/api/custom": _get_custom,
    "/api/llm/config-default": _get_llm_config_default,
    "/api/llm/tags": _get_llm_tags,
    "/api/daily": _get_daily,
    "/api/mistakes": _get_mistakes,
    "/api/weakness/profile": _get_weakness_profile,  # FEAT-02：弱点画像（今日重点 2.0）
    "/api/weakness/log": _get_weakness_log,          # FEAT-02：任务完成事件日志
    "/api/env/check": _env_check_handler,  # 环境检测
    "/api/onboarding/check": _get_onboarding_check,  # NEW-02 首跑体检（模型层聚合）
}


def dispatch(self, path):
    """按序分发（与原 _dispatch_get 的 if 链顺序一致）。
    返回 True=已处理（外壳直接返回）；False=未命中（外壳继续静态托管）。
    ⚠️ 处理函数的 send_json 返回值恒为 None，不能拿返回值当「是否已处理」的标志
    （B1 修复：否则每个 API 请求都会再落一次静态分支多回 404，污染 keep-alive 连接）。"""
    handler = GET_EXACT.get(path)
    if handler:
        handler(self, path)
        return True
    # FEAT-02：单条归档详情（原 586-596 startswith 分支）
    if path.startswith("/api/chats/"):
        cid = urllib.parse.unquote(path.split("/")[-1])
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", cid):
            self.send_json({"error": "非法的归档 id", "code": "INVALID_FIELD", "field": "id"}, 400)
            return True
        with user_lock("chats.json"):
            d = load_chats()
        chat = next((c for c in d["chats"] if c.get("id") == cid), None)
        if not chat:
            self.send_json({"error": f"找不到归档 {cid}", "code": "NOT_FOUND"}, 404)
            return True
        self.send_json({"chat": chat})
        return True
    # FEAT-08：自定义场景清单（原 661-669 正则分支；2026-12-29 只剩 scene）
    m = re.fullmatch(r"/api/custom/(scene)", path)
    if m:
        try:
            with user_lock("custom_agents.json"):
                d = load_custom()
        except Exception as e:
            self.send_json({"error": f"读取自定义配置失败：{e}", "code": "INTERNAL"}, 500)
            return True
        self.send_json({"kind": "scene", "items": d["scenes"]})
        return True
    # NEW-03：模型自检端点（文档口径二选一：TTS 下载完成后的完整性自检）
    # 只读校验（文件存在 / 大小达标 / json 可解析），不触发合成，秒级返回。
    m = re.fullmatch(r"/api/models/selfcheck/([A-Za-z0-9._\-]{1,64})", path)
    if m:
        mid = urllib.parse.unquote(m.group(1))
        mm = next((x for x in MODELS if x["id"] == mid), None)
        if not mm:
            self.send_json({"error": f"未知模型 {mid}", "code": "NOT_FOUND"}, 404)
            return True
        stt_paths = stt_installed_paths()
        checks = []
        if mm["kind"] == "tts":
            # 主文件存在且达到 min_bytes（截断文件 → 提示重新下载）
            p = model_local_path(mm["id"])
            size = os.path.getsize(p) if os.path.exists(p) else 0
            # min_bytes 优先；没配的音色按标称体积的 90% 兜底（与 LLM 口径一致）
            floor = int(mm.get("min_bytes", 0)) or int(parse_size_bytes(mm.get("size", "")) * 0.9)
            ok_size = size >= floor
            checks.append({"name": "main", "ok": ok_size,
                           "detail": f"{size/1e6:.1f} MB" + ("（不完整，请重新下载）" if p and not ok_size else "")})
            # 配置文件存在且是合法 JSON（老版本缺 json → 提示重新下载补齐）
            jp = p.with_suffix(".onnx.json")   # 配套配置与主文件同目录同名
            jok = False
            try:
                with open(jp, encoding="utf-8-sig") as f:
                    json.load(f)
                jok = True
            except Exception:
                jok = False
            checks.append({"name": "config", "ok": jok, "detail": "voice 配置缺失或不可解析" if not jok else "voice 配置有效"})
        elif mm["kind"] == "stt":
            # M-15 修复：stt_model_ready 的入参是目录 Path（原实现误传 id + stt_paths
            # 两个参数 → TypeError 500）。目录 = models/stt/<模型 id>（评审BUG-04 口径）
            from models import stt_dir
            ok = stt_model_ready(stt_dir(mm["id"]))
            checks.append({"name": "layout", "ok": ok,
                           "detail": "" if ok else "model.bin / config.json / tokenizer.json / vocabulary.txt 不齐或为空"})
        else:  # llm：沿用 /status 的口径
            st = _status_one(mm, stt_paths)
            checks.append({"name": "file", "ok": bool(st.get("installed")),
                           "detail": st.get("reason") or ""})
        ok_all = all(c["ok"] for c in checks)
        self.send_json({"id": mid, "kind": mm["kind"], "ok": ok_all, "checks": checks})
        # B1 模式修复（2026-12-31 复核发现）：send_json 恒返回 None，旧写法
        # `return self.send_json(...)` 让 dispatch 误判为「未处理」→ 外壳继续
        # 静态托管，在同一条 keep-alive 连接上再写一个 404（实测日志 200+404+
        # ConnectionAbortedError）。与其他分支一致：send_json 后 return True。
        return True
    # stt/tts ping 双路径（原 751-777）
    if path == "/api/stt/ping" or path == "/api/tts/ping":
        _get_stt_tts_ping(self, path)
        return True
    # FIX-M04（M-14）：下载任务快照 + 重连订阅进度流（只读端点，不触发下载）
    if path == "/api/models/download/tasks":
        _get_download_tasks(self, path)
        return True
    # /api/models/download/{id}/stream → 重连订阅当前任务的 SSE（已结束则推终态后关闭）
    m = re.fullmatch(r"/api/models/download/([^/]+)/stream", path)
    if m:
        _get_download_stream(self, path)
        return True
    # P1#12：GET 一律拒绝触发下载（副作用操作只许 POST，原 779-784）
    if path.startswith("/api/models/download/"):
        self.send_json({"error": "请使用 POST /api/models/download/{id}",
                       "code": "METHOD_NOT_ALLOWED"}, 405)
        return True
    # 其余路径 → 外壳的静态文件托管（server.py 继续处理）
    return False
