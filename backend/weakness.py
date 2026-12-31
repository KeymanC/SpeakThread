# -*- coding: utf-8 -*-
"""SpeakThread 后端模块：weakness（FEAT-02，个人弱点画像与「今日重点 2.0」）。

信号源（全部本地派生，不额外上传）：
- mistakes.json    语法错题（14 天半衰期加权，按规则表分类标签）
- reviews.json     SRS 遗忘（misses>=1 或 level<=1 且到期的词）
- lesson_runs.json 课时目标句（advisory=false 且 bestScore<85 → sentence_pattern）
- progress.listenBest 听读低分句（score<listenLowScore → listening）

派生数据可重建：weakness.json 只存缓存（scoreCache 含衰减系数 decay），
读取失败按空画像处理；weakness_log.json 存任务完成事件（幂等 eventId）。
规则表 data/weakness_rules.json 可配置；缺失/损坏时用内置默认（不写回）。
MU-2：weakness*.json 按用户隔离，锁用 user_lock(<文件名>)。
"""

import datetime
import json
import re
import time

from common import DATA_DIR, write_json_atomic, ApiError  # noqa: F401
from users import current_file, user_lock  # noqa: F401
from store import load_mistakes, load_reviews, load_lesson_runs, load_progress, today_date  # noqa: F401

WEAKNESS_RULES_FILE = DATA_DIR / "weakness_rules.json"
WEAKNESS_LOG_MAX = 200          # 事件日志只留最近 200 条
TOP_N = 3                       # 「今日重点」取加权分最高的 3 类
DECAY_STREAK = 3                # 连续 3 次做对 → 权重衰减 50%
VOCAB_CAP = 30                  # vocab_lapse 词数贡献上限（防单项淹没）
LISTEN_CAP = 10                 # listening 句数贡献上限

# 与 data/weakness_rules.json 同构的内置默认（文件缺失/损坏时的兜底）
_DEFAULT_RULES = {
    "schemaVersion": 1,
    "halfLifeDays": 14,
    "listenLowScore": 70,
    "lessonScoreLine": 85,
    "rules": [
        {"id": "past_tense", "label": "一般过去时", "zh": ["过去式", "过去时"],
         "en": r"\b(?:goed|writed|thinked|speaked|teached|finded|buyed|drinked|sleeped|runned|swimmed|comeed|holded|keeped|breaked|choosed|broughted|taked|gived|haved|catched|fighted|getted|seeed|telled|wented|doed|sawed|hitted)\b",
         "task": {"title": "5 分钟重练过去式", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "past_tense"}}, "cta": "#vocab"}},
        {"id": "articles", "label": "冠词（a/an/the）", "zh": ["冠词"], "en": "",
         "task": {"title": "5 分钟重练冠词", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "articles"}}, "cta": "#vocab"}},
        {"id": "agreement", "label": "主谓一致 / 单复数", "zh": ["主谓", "一致", "单数", "复数", "三单"], "en": "",
         "task": {"title": "5 分钟重练主谓一致", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "agreement"}}, "cta": "#vocab"}},
        {"id": "prepositions", "label": "介词搭配", "zh": ["介词"], "en": "",
         "task": {"title": "5 分钟重练介词搭配", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "prepositions"}}, "cta": "#vocab"}},
        {"id": "sentence_pattern", "label": "句型 / 语序", "zh": ["语序", "句型", "疑问句", "陈述语序"], "en": "",
         "task": {"title": "5 分钟重练目标句型", "minutes": 5,
                  "action": {"kind": "lesson_target", "params": {}}, "cta": "#courses"}},
        # ---- FIX-R5-04（v0.7.12）：与 lingo.GRAMMAR_RULES 第 4 元素 cat 对齐的 7 个新分类 ----
        # 旧版只有 5 类，36 条规则里 29 条归类不了 → /api/weakness/profile 永远 hasSignals:false
        {"id": "verb_pattern", "label": "动词搭配（want to do 等）", "zh": ["动词搭配", "后接动词", "want to"], "en": "",
         "task": {"title": "5 分钟重练动词搭配", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "verb_pattern"}}, "cta": "#vocab"}},
        {"id": "modal_aux", "label": "情态动词 / 助动词", "zh": ["情态动词", "助动词", "情态"], "en": "",
         "task": {"title": "5 分钟重练情态动词/助动词", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "modal_aux"}}, "cta": "#vocab"}},
        {"id": "tense", "label": "时态（进行时 / 过去时）", "zh": ["时态", "进行时", "过去时"], "en": "",
         "task": {"title": "5 分钟重练时态", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "tense"}}, "cta": "#vocab"}},
        {"id": "comparison", "label": "比较级", "zh": ["比较级"], "en": "",
         "task": {"title": "5 分钟重练比较级", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "comparison"}}, "cta": "#vocab"}},
        {"id": "negation", "label": "否定句", "zh": ["否定"], "en": "",
         "task": {"title": "5 分钟重练否定句", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "negation"}}, "cta": "#vocab"}},
        {"id": "word_choice", "label": "易混词 / 同音词", "zh": ["同音", "易混", "用词", "拼错"], "en": "",
         "task": {"title": "5 分钟辨析易混词", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "word_choice"}}, "cta": "#vocab"}},
        {"id": "redundancy", "label": "冗余表达", "zh": ["冗余", "重复"], "en": "",
         "task": {"title": "5 分钟纠冗余表达", "minutes": 5,
                  "action": {"kind": "mistake_review", "params": {"tag": "redundancy"}}, "cta": "#vocab"}},
    ],
    "special": {
        "vocab_lapse": {"label": "词汇遗忘",
                        "task": {"title": "5 分钟复习到期单词", "minutes": 5,
                                 "action": {"kind": "review_due", "params": {}}, "cta": "#vocab"}},
        "listening": {"label": "听读失分句",
                      "task": {"title": "重练 1 句听读", "minutes": 3,
                               "action": {"kind": "listen_one", "params": {}}, "cta": "#listening"}},
    },
}


def load_rules():
    """读规则表；缺失/损坏 → 内置默认（只读兜底，不回写文件）。
    FIX-R5-04（v0.7.12）：用户文件里缺内置默认的规则 id（旧版本文件没有新分类）→ 只补不覆盖地合并进来，
    保证 lingo.GRAMMAR_RULES 的 cat 都能在规则表里找到（否则该类错题永远进不了画像）。"""
    if not WEAKNESS_RULES_FILE.exists():
        return dict(_DEFAULT_RULES)
    try:
        d = json.loads(WEAKNESS_RULES_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("rules"), list) and d["rules"]:
            have = {r.get("id") for r in d["rules"] if isinstance(r, dict)}
            missing = [r for r in _DEFAULT_RULES["rules"] if r.get("id") not in have]
            if missing:
                d["rules"] = list(d["rules"]) + missing
            sp = d.get("special") if isinstance(d.get("special"), dict) else {}
            for k, v in (_DEFAULT_RULES.get("special") or {}).items():
                sp.setdefault(k, v)
            d["special"] = sp
            return d
    except (json.JSONDecodeError, OSError):
        pass
    return dict(_DEFAULT_RULES)


def _now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_age_days(s):
    """ISO 日期/时间串 → 距今天数（解析失败或未来 → 0，即按最新算）。"""
    s = str(s or "").strip()
    if not s:
        return 0
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = datetime.datetime.fromisoformat(s[:10])
        except ValueError:
            return 0
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    days = (datetime.datetime.now() - dt).days
    return max(0, min(days, 365))


def _half_life(age_days, half=14):
    """14 天半衰期权重：0 天=1.0，14 天=0.5，28 天=0.25…"""
    return 0.5 ** (age_days / max(1, half))


def classify_mistake(item, rules):
    """错题 → 弱点标签 id。
    FIX-R5-04（v0.7.12）：① 错题自带 cat（来自 lingo.GRAMMAR_RULES 第 4 元素，前端 postMistake 透传）
    且 cat 在规则表里 → 直接用（权威口径）；
    ② 旧错题（无 cat）兜底：zh 关键词命中 why/fixed，en 正则命中 orig，按规则表顺序取第一个命中；
    都不命中 → None（不计入，宁可漏记不误记）。"""
    known = {r.get("id") for r in (rules.get("rules") or []) if isinstance(r, dict)}
    known |= set((rules.get("special") or {}).keys())
    cat = str(item.get("cat") or "").strip()
    if cat and cat in known:
        return cat
    why = str(item.get("why") or "")
    fixed = str(item.get("fixed") or "")
    orig = str(item.get("orig") or "")
    blob_zh = why + " " + fixed
    for r in rules.get("rules") or []:
        for kw in r.get("zh") or []:
            if kw and kw in blob_zh:
                return r["id"]
        pat = r.get("en") or ""
        if pat and re.search(pat, orig, re.IGNORECASE):
            return r["id"]
    return None


def empty_cache():
    return {"schemaVersion": 1, "updatedAt": _now_iso(), "scoreCache": {}, "overrides": {}}


def load_weakness_cache():
    """读 data/users/<uid>/weakness.json（调用方持 user_lock("weakness.json")）。
    不存在/损坏 → 空画像（派生数据可重建，下次事件重算）。"""
    f = current_file("weakness.json")
    if not f.exists():
        return empty_cache()
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("scoreCache"), dict):
            d.setdefault("schemaVersion", 1)
            d.setdefault("overrides", {})
            return d
        return empty_cache()
    except (json.JSONDecodeError, OSError):
        return empty_cache()


def load_weakness_log():
    """读 data/users/<uid>/weakness_log.json（调用方持 user_lock("weakness_log.json")）。
    不存在/损坏 → 空日志。"""
    f = current_file("weakness_log.json")
    if not f.exists():
        return {"schemaVersion": 1, "events": []}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("events"), list):
            return d
        return {"schemaVersion": 1, "events": []}
    except (json.JSONDecodeError, OSError):
        return {"schemaVersion": 1, "events": []}


def recompute(rules, mistakes, reviews, runs, progress, cache):
    """纯函数：四路信号 → 加权分 → top3「今日重点」。同时更新 cache（decay 保留）。
    调用方负责加锁读数据与落盘。返回 profile dict（GET /api/weakness/profile 口径）。"""
    half = int(rules.get("halfLifeDays") or 14)
    listen_line = int(rules.get("listenLowScore") or 70)
    lesson_line = float(rules.get("lessonScoreLine") or 85)
    today = today_date()

    raw = {}       # tag -> 加权原始分
    ev = {}        # tag -> 依据描述素材（计数/样例）
    cache = cache if isinstance(cache, dict) else empty_cache()
    sc = cache.setdefault("scoreCache", {})

    # 1) 语法错题：未掌握条目，count × 半衰期权重，按规则分类
    for it in (mistakes.get("items") or []):
        if not isinstance(it, dict) or it.get("masteredAt"):
            continue
        tag = classify_mistake(it, rules)
        if not tag:
            continue
        w = max(1, int(it.get("count") or 1)) * _half_life(_parse_age_days(it.get("updatedAt")), half)
        raw[tag] = raw.get(tag, 0.0) + w
        e = ev.setdefault(tag, {"n": 0, "samples": []})
        e["n"] += max(1, int(it.get("count") or 1))
        if len(e["samples"]) < 2:
            o = str(it.get("orig") or "")[:60]
            f = str(it.get("fixed") or "")[:60]
            if o or f:
                e["samples"].append(f"{o} → {f}".strip(" →"))

    # 2) SRS 遗忘：misses>=1 或 level<=1 且到期（due<=today）的词
    lapse_n = 0
    for k, v in (reviews or {}).items():
        if not isinstance(v, dict):
            continue
        if str(v.get("due") or "") > today:
            continue
        if int(v.get("misses") or 0) < 1 and int(v.get("level", 0)) > 1:
            continue
        if lapse_n >= VOCAB_CAP:
            break
        w = _half_life(_parse_age_days(v.get("lastSeen")), half)
        raw["vocab_lapse"] = raw.get("vocab_lapse", 0.0) + w
        lapse_n += 1
    if lapse_n:
        ev["vocab_lapse"] = {"n": lapse_n, "samples": []}

    # 3) 课时目标句：advisory 非 true 且 bestScore 有值且 < lesson_line
    pat_n = 0
    pat_samples = []
    for run in (runs or []):
        if not isinstance(run, dict):
            continue
        age = _parse_age_days(run.get("endedAt") or run.get("startedAt"), )
        for t in (run.get("targets") or []):
            if not isinstance(t, dict):
                continue
            if t.get("advisory") is True:   # FIX-01 参考项不计入弱点
                continue
            bs = t.get("bestScore")
            if bs is None or float(bs) >= lesson_line:
                continue
            if pat_n >= 10:
                break
            raw["sentence_pattern"] = raw.get("sentence_pattern", 0.0) + _half_life(age, half)
            pat_n += 1
            if len(pat_samples) < 1:
                pat_samples.append(str(t.get("text") or "")[:60])
        if pat_n >= 10:
            break
    if pat_n:
        ev["sentence_pattern"] = {"n": pat_n, "samples": pat_samples}

    # 4) 听读低分句：listenBest 里 score < listen_line（按句 ID 聚合）
    best = progress.get("listenBest") if isinstance(progress, dict) else None
    lis_n = 0
    for sid, b in (best or {}).items():
        if not isinstance(b, dict):
            continue
        if int(b.get("score") or 0) >= listen_line:
            continue
        if lis_n >= LISTEN_CAP:
            break
        raw["listening"] = raw.get("listening", 0.0) + _half_life(_parse_age_days(b.get("date")), half)
        lis_n += 1
    if lis_n:
        ev["listening"] = {"n": lis_n, "samples": []}

    # 衰减系数（连续 3 次做对 → ×0.5，见 record_event）；overrides 预留人工调整
    items = []
    for tag, score in sorted(raw.items(), key=lambda kv: -kv[1]):
        meta = _tag_meta(rules, tag)
        if not meta:
            continue
        decay = float((sc.get(tag) or {}).get("decay") or 1.0)
        eff = round(score * decay, 2)
        if eff <= 0:
            continue
        reason = _reason_text(tag, ev.get(tag), meta, half)
        task = dict(meta.get("task") or {})
        # 任务条数随信号量走（错题/到期词/句子），上限与基础任务口径一致
        n = (ev.get(tag) or {}).get("n") or 0
        if n:
            task["count"] = min(n, 10 if tag == "vocab_lapse" else 5)
        items.append({"id": tag, "label": meta.get("label") or tag, "score": eff,
                      "reason": reason, "task": task})
        # 缓存回写（派生可重建，这里只是让前端/日志看到最新分）
        c = sc.setdefault(tag, {})
        c["score"] = eff
        c.setdefault("drills", 0)
        c.setdefault("streak", 0)
        c["decay"] = decay
    items = items[:TOP_N]

    cache["updatedAt"] = _now_iso()
    return {"updatedAt": cache["updatedAt"], "items": items, "hasSignals": bool(items)}


def _tag_meta(rules, tag):
    for r in rules.get("rules") or []:
        if r.get("id") == tag:
            return r
    sp = rules.get("special") or {}
    return sp.get(tag)


def _reason_text(tag, e, meta, half):
    n = int((e or {}).get("n") or 0)
    samples = (e or {}).get("samples") or []
    label = meta.get("label") or tag
    if tag == "vocab_lapse":
        return f"最近 {half} 天内有 {n} 个词遗忘或到期未复习"
    if tag == "listening":
        return f"最近 {half} 天内有 {n} 句听读得分偏低"
    if tag == "sentence_pattern":
        s = samples[0] if samples else ""
        return f"最近 {half} 天内有 {n} 个课时目标句得分偏低" + (f"（如「{s}」）" if s else "")
    s = "、".join(samples[:2])
    return f"最近 {half} 天内出现 {n} 次{label}类错误" + (f"（{s}）" if s else "")


def record_event(rules, payload, cache, log):
    """POST /api/weakness/events：drill_done 事件入账（幂等 eventId）。
    返回 (resp_dict, status)；调用方负责落盘与锁。"""
    if not isinstance(payload, dict):
        return {"error": "请求体须为对象", "code": "INVALID_BODY"}, 400
    etype = str(payload.get("type") or "").strip()
    if etype != "drill_done":
        return {"error": "type 须为 drill_done", "code": "INVALID_FIELD", "field": "type"}, 400
    eid = str(payload.get("eventId") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-:.]{1,64}", eid):
        return {"error": "eventId 缺失或非法（1~64 位）", "code": "INVALID_FIELD", "field": "eventId"}, 400
    tag = str(payload.get("weakness") or "").strip()
    known = {r.get("id") for r in rules.get("rules") or []}
    known |= set((rules.get("special") or {}).keys())
    known |= set((cache.get("scoreCache") or {}).keys())
    if tag not in known:
        return {"error": f"未知弱点标签 {tag}", "code": "INVALID_FIELD", "field": "weakness"}, 400
    correct = bool(payload.get("correct"))
    source = str(payload.get("source") or "").strip()[:40]
    # 幂等：同 eventId 已在日志里 → 不重复入账
    for e in log.get("events") or []:
        if isinstance(e, dict) and e.get("eventId") == eid:
            return {"ok": True, "duplicate": True, "eventId": eid}, 200
    ev = {"eventId": eid, "type": etype, "weakness": tag, "correct": correct,
          "source": source, "at": _now_iso()}
    log["events"].append(ev)
    if len(log["events"]) > WEAKNESS_LOG_MAX:
        log["events"] = log["events"][-WEAKNESS_LOG_MAX:]
    c = (cache.get("scoreCache") or {}).setdefault(tag, {})
    c.setdefault("drills", 0)
    c.setdefault("streak", 0)
    c.setdefault("decay", 1.0)
    c["drills"] = int(c.get("drills") or 0) + 1
    c["lastDone"] = today_date()
    if correct:
        c["streak"] = int(c.get("streak") or 0) + 1
        if c["streak"] >= DECAY_STREAK:
            # 连续 3 次做对 → 权重衰减 50%（不删除原始记录，重算时乘 decay）
            c["decay"] = round(float(c.get("decay") or 1.0) * 0.5, 4)
            c["streak"] = 0
    else:
        c["streak"] = 0
    cache["updatedAt"] = _now_iso()
    return {"ok": True, "eventId": eid, "weakness": tag,
            "scoreCache": cache.get("scoreCache", {}).get(tag, {})}, 200


def save_weakness(cache):
    """落盘 weakness.json（调用方持 user_lock("weakness.json")）。"""
    write_json_atomic(current_file("weakness.json"), cache)


def save_weakness_log(log):
    """落盘 weakness_log.json（调用方持 user_lock("weakness_log.json")）。"""
    write_json_atomic(current_file("weakness_log.json"), log)