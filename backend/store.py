# -*- coding: utf-8 -*-
"""SpeakThread 后端模块：store（FIX-05 从 server.py 纯搬移拆分，逻辑零改动）"""

import datetime
import hashlib
import json
import os
import re
import shutil
import threading
import time

from common import DATA_DIR, SRS_INTERVALS, safe_unlink, ApiError  # noqa: F401,F403
from users import current_file, user_backups_dir  # MU-2：私有数据按用户解析路径

__all__ = ['load_vocab', 'load_reviews', 'MISTAKES_MAX', 'load_mistakes', '_mistakes_due_date', 'DAILY_FILE', 'load_daily', 'today_sentence', 'BACKUP_KEEP', 'BACKUP_LOCK', 'today_date', 'load_progress', 'migrate_progress', 'backup_daily', 'load_chats', 'new_chat_id', 'CUSTOM_KINDS', 'CUSTOM_FIELDS', 'CUSTOM_TEXT_MAX', 'load_custom', 'validate_custom', 'backup_current_set', 'reset_day_if_stale', '_touch_streak', 'streak_count']

def load_vocab():
    p = DATA_DIR / "vocab.json"
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8-sig")).get("words") or []
    except json.JSONDecodeError:
        return []


def load_reviews():
    """读 SRS 复习表（不存在 → 空表）。调用方需持有 user_lock("reviews.json")。
    损坏时先把现场备份成 reviews.json.bak 再按空表继续——避免下次写全表时
    静默覆盖丢失全部复习记录（写路径是「读全表→改一条→原子写全表」）。
    MU-2：路径按当前用户解析（data/users/<uid>/reviews.json）。"""
    f = current_file("reviews.json")
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        backup = f.with_name(f.name + ".bak")
        try:
            os.replace(f, backup)
        except OSError as e:
            print(f"[reviews] reviews.json 备份失败：{e}（现场未备份）")
        else:
            print(f"[reviews] reviews.json 解析失败，已备份到 {backup.name} 并按空表继续")
        return {}

# ------------------------------------------------------------------
# round2 新功能（2026-12-29）：语法错题本 / 每日一句 / 发音评分
# ------------------------------------------------------------------
# 语法错题本 data/users/<uid>/mistakes.json —— {"items":[{key,orig,fixed,why,scene,count,updatedAt}]}
# 同一 (orig→fixed) 修复合并计数（count），上限 200 条（超限删最旧 updatedAt）
# MU-2：文件路径按用户解析；锁用 user_lock("mistakes.json")
MISTAKES_MAX = 200

def load_mistakes():
    """读错题本（不存在/损坏 → 空表）。调用方需持有 user_lock("mistakes.json")。
    F-03（评审文档）：旧条目就地补齐 SRS 字段——id（由 key 生成）、attempts=1、
    srsLevel=0、streak=0、masteredAt=null、due=updatedAt（过期则今天，保证旧条目
    立刻出现在「待巩固」里）。"""
    f = current_file("mistakes.json")
    if not f.exists():
        return {"items": []}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            for it in d["items"]:
                if not isinstance(it, dict):
                    continue
                key = str(it.get("key") or "")
                if not it.get("id"):
                    it["id"] = "m_" + hashlib.md5(key.encode("utf-8")).hexdigest()[:12]
                it.setdefault("attempts", 1)
                it.setdefault("srsLevel", 0)
                it.setdefault("streak", 0)
                it.setdefault("masteredAt", None)
                upd = str(it.get("updatedAt") or "")
                it.setdefault("due", upd if upd and upd <= today_date() else today_date())
            return d
        return {"items": []}
    except json.JSONDecodeError:
        # R-1 修复：损坏时备份现场再按空表继续（对齐 load_reviews 口径）。
        # OSError（文件锁/磁盘错误）不捕获——让调用方统一 500，避免把
        # 「读失败」当成「空表」后走读-改-写全表路径覆盖丢失全部错题。
        backup = f.with_name(f.name + ".bak")
        try:
            os.replace(f, backup)
        except OSError as e:
            print(f"[mistakes] mistakes.json 备份失败：{e}（现场未备份）")
        print(f"[mistakes] mistakes.json 解析失败，按空表继续")
        return {"items": []}

# F-03：答案规范化比较——小写、展开常见缩略、只留字母数字空格（去标点、合并空格）。
# 例："You're" / "you are" / "YOU'RE" → 同一形式；句号/逗号/引号不影响判定。
def _mistakes_due_date(srs_level):
    """按 SRS 档位算下次复习日期（复用词表 SRS_INTERVALS 天数）。"""
    days = SRS_INTERVALS[max(0, min(int(srs_level), len(SRS_INTERVALS) - 1))]  # D-1：负档位钳到 0，防 -1 反向索引取到 30 天档
    base = datetime.date.today()
    if days == 0:
        return today_date()             # 0 天档：当天再练
    return (base + datetime.timedelta(days=days)).isoformat()

# 每日一句 data/daily_sentences.json —— FEAT-12：{"sentences":[{scene,en,zh,tip}]}
# date? 可选：存在且等于当天时优先取该句，否则按 dayOfYear % N 轮转
DAILY_FILE = DATA_DIR / "daily_sentences.json"

def load_daily():
    if not DAILY_FILE.exists():
        return []
    try:
        d = json.loads(DAILY_FILE.read_text(encoding="utf-8-sig"))
        return d.get("sentences") or []
    except (json.JSONDecodeError, OSError):
        return []

def today_sentence(sentences, day=None, offset=0):
    """按 FEAT-12 选今日句：date 字段匹配当天优先；否则 dayOfYear % N。
    day 参数（YYYY-MM-DD）仅供测试/演示覆盖，生产恒为今天。
    offset（FE-16 pm-round3）：「换一句」——在选中的下标上再加 offset 轮播。"""
    if not sentences:
        return None, None, 0
    today = day or time.strftime("%Y-%m-%d")
    for i, s in enumerate(sentences):
        if str(s.get("date") or "") == today:
            return sentences[(i + offset) % len(sentences)], today, len(sentences)
    import datetime as _dt
    y, m, dd = [int(x) for x in today.split("-")]
    doy = _dt.date(y, m, dd).timetuple().tm_yday
    return sentences[(doy + offset) % len(sentences)], today, len(sentences)

# 发音评分：目标句 vs 转写文本的逐词对齐打分（不依赖 LLM，纯 difflib）
# MU-2：备份目录按用户（data/users/<uid>/backups/），见 user_backups_dir()；
# 各私有文件的锁改用 users.user_lock(<文件名>)，不再持有全局 *_LOCK 常量
BACKUP_KEEP = 7                               # 每日备份保留天数
BACKUP_LOCK = threading.Lock()                # BE-09：每日备份串行化（多线程不再同时复制/清理备份目录）

def today_date(now=None):
    """当前日期字符串（YYYY-MM-DD），用于 day 字段的按天重置判定。
    R10 WP1（A1-2）：now 参数（datetime 对象）仅供测试注入服务端时钟；
    生产恒为 None → 系统本地时间。客户端上报的日期一律不可信，
    跨天判定只认服务端时钟。"""
    return (now or datetime.datetime.now()).strftime("%Y-%m-%d")

def load_progress(default=None, now=None):
    """BE-15（pm-round3）：progress.json 统一读取入口——原本 4 处散落的
    read_text(utf-8-sig)+exists 判断收敛到这里，编码口径/缺省值只维护一份。
    调用方须持有 user_lock("progress.json")；文件损坏由调用方的统一出口兜住。
    MU-2：路径按当前用户解析。
    R10 WP1（A1-2）：读取时同步做「按服务端时钟跨天清零」——reset_day_if_stale
    只读不写（GET 侧），写路径（_post_progress）随后再调一次（幂等）。
    now 参数仅供测试注入服务端时钟。"""
    f = current_file("progress.json")
    if not f.exists():
        return dict(default) if default is not None else {}
    return reset_day_if_stale(json.loads(f.read_text(encoding="utf-8-sig")), now=now)


def migrate_progress(data):
    """FIX-12：progress.json → schemaVersion 2（幂等：重复调用不改变结果）。
    补 history（每日累计值，最近 366 天）；旧数据的当日计数回填为今日条目。
    在 GET/POST /api/progress 读取之后、reset_day_if_stale 之前调用。"""
    v = int(data.get("schemaVersion") or 1)
    if v < 2:
        data.setdefault("history", {})
        d = data.get("day") or {}
        if d.get("date") and d.get("mins"):
            data["history"].setdefault(d["date"], {
                "mins": d.get("mins", 0), "rounds": d.get("rounds", 0), "sets": d.get("sets", 0)})
        # 截断到最近 366 天（按日期字符串排序，ISO 格式可直接比）
        keys = sorted(data["history"].keys())[-366:]
        data["history"] = {k: data["history"][k] for k in keys}
        data["schemaVersion"] = 2
    return data

def backup_daily(tag, src_file):
    """FIX-12：每日首次写入前备份 data/users/<uid>/backups/<tag>-YYYY-MM-DD.json，保留最近 7 天。
    调用方须持有对应文件的锁；复制失败不中断主流程（备份是尽力而为）。
    BE-09：BACKUP_LOCK 串行化——复制与保留数清理不再被多线程并发交错。
    MU-2：备份目录按当前用户解析。"""
    with BACKUP_LOCK:
        bdir = user_backups_dir()
        dest = bdir / f"{tag}-{today_date()}.json"
        if dest.exists() or not src_file.exists():
            return False
        try:
            shutil.copy2(src_file, dest)
        except OSError:
            return False
        files = sorted(bdir.glob(f"{tag}-*.json"))
        for f in files[:-BACKUP_KEEP]:
            safe_unlink(f)
        return True

def load_chats():
    """FEAT-02：读 data/users/<uid>/chats.json（调用方需持有 user_lock("chats.json")）。
    损坏 → 备份现场后按空骨架继续（与 load_reviews 同一口径）。MU-2：路径按用户解析。"""
    f = current_file("chats.json")
    if not f.exists():
        return {"schemaVersion": 1, "chats": []}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or not isinstance(d.get("chats"), list):
            raise ValueError("chats.json 结构不合法")
        d.setdefault("schemaVersion", 1)
        return d
    except (json.JSONDecodeError, ValueError):
        backup = f.with_name(f.name + ".bak")
        try:
            os.replace(f, backup)
        except OSError as e:
            print(f"[chats] chats.json 备份失败：{e}（现场未备份）")
        else:
            print(f"[chats] chats.json 解析失败，已备份到 {backup.name} 并按空表继续")
        return {"schemaVersion": 1, "chats": []}

def new_chat_id():
    """FEAT-02：归档 id（c_日期_时间_随机），前端生成或后端兜底。"""
    return "c_" + time.strftime("%Y%m%d_%H%M%S") + "_" + hashlib.md5(os.urandom(8)).hexdigest()[:6]

# ------------------------------------------------------------------
# FEAT-01（Lesson Debrief）：data/users/<uid>/lesson_runs.json
# 仅保留最近 LESSON_RUNS_MAX 条（超出从最旧裁剪）；损坏 → 备份现场后按空骨架继续。
# MU-2：文件路径按用户解析；锁用 user_lock("lesson_runs.json")
# ------------------------------------------------------------------
LESSON_RUNS_MAX = 50

def load_lesson_runs():
    """FEAT-01：读 data/users/<uid>/lesson_runs.json（调用方需持有 user_lock("lesson_runs.json")）。
    损坏 → 备份现场后按空骨架继续（与 load_chats 同一口径）。MU-2：路径按用户解析。"""
    f = current_file("lesson_runs.json")
    if not f.exists():
        return {"schemaVersion": 1, "runs": []}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or not isinstance(d.get("runs"), list):
            raise ValueError("lesson_runs.json 结构不合法")
        d.setdefault("schemaVersion", 1)
        return d
    except (json.JSONDecodeError, ValueError):
        backup = f.with_name(f.name + ".bak")
        try:
            os.replace(f, backup)
        except OSError as e:
            print(f"[lesson-runs] lesson_runs.json 备份失败：{e}（现场未备份）")
        else:
            print(f"[lesson-runs] lesson_runs.json 解析失败，已备份到 {backup.name} 并按空表继续")
        return {"schemaVersion": 1, "runs": []}

# ------------------------------------------------------------------
# FEAT-08（M4）：自定义场景 —— data/users/<uid>/custom_agents.json
# 内置场景在前端只读，不落盘；这里只存用户自建项。
# 2026-12-29：角色概念整体移除，custom 只剩 scene。
# MU-2：文件路径按用户解析；锁用 user_lock("custom_agents.json")
# ------------------------------------------------------------------
# 2026-12-29：角色概念整体移除——custom 只接受 scene（旧 persona 数据不再下发/写入）
CUSTOM_KINDS = ("scene",)
# 每类字段白名单（多给的字段一律拒绝，防注入脏数据进 prompt）
CUSTOM_FIELDS = {
    "scene":   ("id", "name", "emoji", "desc", "opener", "prompt"),
}
CUSTOM_TEXT_MAX = 500           # 单字段 ≤500 字（工单要求）

def load_custom():
    """读 data/users/<uid>/custom_agents.json（调用方需持有 user_lock("custom_agents.json")）。
    损坏 → 备份后按空骨架继续。
    2026-12-29：角色概念移除——文件里残留的 personas 读入后一律丢弃。"""
    f = current_file("custom_agents.json")
    if not f.exists():
        return {"schemaVersion": 1, "scenes": []}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or not isinstance(d.get("scenes"), list):
            raise ValueError("custom_agents.json 结构不合法")
        d.setdefault("schemaVersion", 1)
        d.pop("personas", None)
        return d
    except (json.JSONDecodeError, ValueError):
        backup = f.with_name(f.name + ".bak")
        try:
            os.replace(f, backup)
        except OSError as e:
            print(f"[custom] custom_agents.json 备份失败：{e}（现场未备份）")
        else:
            print(f"[custom] custom_agents.json 解析失败，已备份到 {backup.name} 并按空表继续")
        return {"schemaVersion": 1, "scenes": []}

def validate_custom(kind, payload):
    """FEAT-08：upsert 校验 → 返回干净记录或抛 ApiError（字段白名单 + 长度 + id 格式）。"""
    if kind not in CUSTOM_KINDS:
        raise ApiError("INVALID_FIELD", 400, f"kind 须为 {' 或 '.join(CUSTOM_KINDS)}", field="kind")
    allowed = CUSTOM_FIELDS[kind]
    extra = [k for k in payload if k not in allowed]
    if extra:
        raise ApiError("INVALID_FIELD", 400, f"未知字段：{'、'.join(extra[:5])}", field=extra[0])
    rec = {}
    for k in allowed:
        v = payload.get(k)
        if v is None:
            continue
        if not isinstance(v, (str, int, float)):
            raise ApiError("INVALID_FIELD", 400, f"字段 {k} 须为字符串/数值", field=k)
        s = str(v)
        if len(s) > CUSTOM_TEXT_MAX:
            raise ApiError("INVALID_FIELD", 400,
                           f"字段 {k} 超过 {CUSTOM_TEXT_MAX} 字上限", field=k)
        rec[k] = v
    cid = str(rec.get("id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,32}", cid):
        raise ApiError("INVALID_FIELD", 400, "id 缺失或非法（1~32 位字母/数字/_/-）", field="id")
    rec["id"] = cid
    if not str(rec.get("name") or "").strip():
        raise ApiError("INVALID_FIELD", 400, "name 不能为空", field="name")
    return rec

def backup_current_set(dirname):
    """FIX-12：把当前用户的私有数据文件复制到 data/users/<uid>/backups/<dirname>/，
    供 restore / reset 前留现场。返回备份目录路径。MU-2：按当前用户解析。
    FEAT-01：lesson_runs.json 一并留底。
    R8 WP5（AC-WP5-01）：留底清单扩到全部可恢复文件——restore 中途失败时
    可以从这份现场回滚，不只回滚四件套。"""
    d = user_backups_dir() / dirname
    d.mkdir(parents=True, exist_ok=True)
    for name in ("progress.json", "reviews.json", "chats.json", "lesson_runs.json",
                 "mistakes.json", "custom_agents.json", "weakness.json",
                 "weakness_log.json", "dict_feedback.json", "quiz_attempts.json",
                 "grammar_feedback.jsonl"):
        src = current_file(name)
        if src.exists():
            try:
                shutil.copy2(src, d / src.name)
            except OSError as e:
                print(f"[backup] {name} 备份复制失败：{e}")
    return str(d)

def reset_day_if_stale(data, now=None):
    """若 data['day']['date'] 不是今天 → 清零 day 计数并写新日期。
    FIX-01（BUG-01）：先读旧 streak 再替换 day 字典——原实现先把 day 指向新
    空字典再 day.get('streak')，读到的永远是空 → 打卡天数跨天清零。
    R10 WP1（A1-2）：now 参数仅供测试注入服务端时钟（见 today_date）。"""
    day = data.get('day') or {}
    today = today_date(now)
    if (day.get('date') or '') != today:
        prev_streak = day.get('streak') or {}            # ★ 先读旧 streak
        prev_days = [d for d in (prev_streak.get('days') or []) if isinstance(d, str)]
        day = {
            'mins': 0, 'rounds': 0, 'sets': 0, 'reviewed': 0, 'listen_rounds': 0,
            'dictation_rounds': 0,   # FIX-R5-10（v0.7.12）：听写计数与跟读 listen_rounds 分开
            'date': today,
            'activity': day.get('activity', ''),
            'lessons': day.get('lessons', {}),          # 课程完成标记累计保留（不随 day 计数重置）
            'streak': {'days': prev_days, 'lastDate': prev_streak.get('lastDate', ''),
                       'count': len(prev_days)},
        }
        data['day'] = day
    return data


def _touch_streak(day, now=None):
    """今日确有学习行为时调用：维护打卡日期列表（去重 + 断签重置 + 上限 366 天）。
    FIX-01（BUG-01）：从 do_POST 内联逻辑抽出，口径与 reset_day_if_stale 一致。
    R10 WP1（A1-2）：now 参数仅供测试注入服务端时钟（见 today_date）。"""
    today = today_date(now)
    st = day.get('streak') or {}
    days = [d for d in (st.get('days') or []) if isinstance(d, str)]
    last = st.get('lastDate') or (days[-1] if days else '')
    if today not in days:
        # H-02 断档修正：上次打卡是昨天才算连续；隔了多天则从今天重新计
        yesterday = (datetime.datetime.strptime(today, "%Y-%m-%d") - datetime.timedelta(days=1)).isoformat()
        days = days + [today] if last == yesterday or last == today else [today]
    days = sorted(set(days))[-366:]
    day['streak'] = {'days': days, 'lastDate': today, 'count': len(days)}

def streak_count(data):
    """连续打卡天数：day['streak']['days'] 里的日期数（按打卡日期累加，跨天不清零计数）。"""
    day = data.get('day') or {}
    st = day.get('streak') or {}
    days = st.get('days') or []
    return len(days) if isinstance(days, list) else 0

# ---------- BUG-03：常见同音词/大小写确定性规则 ----------
# 3B 小模型常漏 your→you're 这类真错误；这些规则不依赖模型，
# 与 LLM 纠错结果合并去重，LLM 不可用时还能独立兜底。
# 2026-12-29 扩充：面向口语/STT 场景的确定性规则表——
#   A. STT 同音误听（语音转写的高频误听形态）
#   B. 口语缩音（shoulda/gonna 类，书面应写全）
#   C. 中式口语高频语法错误（STT 原样保留，规则可确定性修正）
#   D. 冗余表达（double comparative / return back 类）
# fix 字段支持三种形态：字符串模板（{1} 取命中分组原文）、
# 函数（接收 match 对象返回修正串，处理不规则变化）、见下方 _BE_AGREE/_DID_PAST。
# 注意：只收录「命中即必错」的形态——拿不准的一律交给 LLM 辅助层，规则不猜。
