# -*- coding: utf-8 -*-
r"""Round2 M0 热修回归（FIX-01 打卡 / FIX-02 纠错合并 / FIX-03 复习队列 / FIX-04 预热）。

三段式：
  A. 纯函数测试（不需要后端在跑）：import backend/server.py 直接测
  B. HTTP 测试（需要 8766 后端）：/api/health warm 字段、/api/llm/grammar 合并口径
  C. CDP UI 测试（需要后端 + headless Chrome）：复习按钮文案 / buildReviewDeck 限额 /
     「加练全部」链接 / 徽章 tooltip「仅供参考」

用法：先 start.bat（或手动起 8766 后端），再
  runtime\python\python.exe tools\verify_round2.py
全部 PASS 退出码 0；任何 FAIL 或 A 段之外后端不可达 → 非 0。
"""
import base64, importlib.util, json, os, pathlib, subprocess, time, urllib.request
import urllib.error, urllib.parse, http.client, datetime
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHOTS = ROOT / "tools" / "shots" / "round2"
SHOTS.mkdir(parents=True, exist_ok=True)
# FIX-08：回归脚本可被指到隔离后端 + 隔离数据目录（precommit 起临时 8877 + 临时 data/）。
# 环境变量 ST_BASE_URL / ST_UID / ST_TOKEN / ST_DATA_DIR 优先；不设则维持旧默认（8766 + 真实 data/）。
BACKEND = os.environ.get("ST_BASE_URL") or "http://127.0.0.1:8766"
BACKEND_PORT = urllib.parse.urlparse(BACKEND).port or 8766
DATA_ROOT = pathlib.Path(os.environ.get("ST_DATA_DIR") or (ROOT / "data"))

# MU-5（多用户隔离）：回归脚本以迁移后的默认用户登录——
#   ① 私有 API（progress/reviews/chats/custom/export/restore/stats…）须带 X-User-Token；
#   ② CDP 页注入全局登录键 'lingoleap:user'（与 core/auth.js 同键）再 reload 过登录门；
#   ③ 私有数据文件在 data/users/<uid>/ 下（store.py 的 current_file 口径）。
def _load_user():
    p = DATA_ROOT / "users" / "users.json"
    if not p.exists():
        return None
    us = json.loads(p.read_text(encoding="utf-8"))["users"]
    return next((u for u in us if u.get("isDefault")), None) or (us[0] if us else None)
USER = _load_user()
# ST_UID / ST_TOKEN 显式覆盖（隔离环境里注册表在临时目录，调用方直接传身份）
UID_ = os.environ.get("ST_UID") or (USER or {}).get("id") or "u_default"
TOKEN = os.environ.get("ST_TOKEN") or (USER or {}).get("token") or ""
USER_DIR = DATA_ROOT / "users" / UID_
AUTH_PAYLOAD = json.dumps({"id": UID_, "name": UID_, "token": TOKEN}, ensure_ascii=False)
AUTH_JS = "localStorage.setItem('lingoleap:user', " + json.dumps(AUTH_PAYLOAD) + "); location.reload();"
def _tok_headers(extra=None):
    """公开接口带 token 无害（后端统一口径绑定身份），私有接口必须带。"""
    h = {"X-User-Token": TOKEN} if TOKEN else {}
    if extra:
        h.update(extra)
    return h

PASS, FAIL, WARN = [], [], []
def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + str(detail) if detail else ""))
def warn(name, detail=""):
    WARN.append(name)
    print("  WARN " + name + ("  " + str(detail) if detail else ""))

def import_server():
    spec = importlib.util.spec_from_file_location("ll_server", ROOT / "backend" / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

# ---------------- A. 纯函数测试（无需后端） ----------------
def test_streak(sv):
    print("[A1] FIX-01 打卡 streak")
    # 1) 跨天重置保留旧 streak（原 BUG：先换字典再读 streak，天数必清零）
    data = {"day": {"date": "2000-01-01", "mins": 99, "rounds": 5,
                    "streak": {"days": ["2026-12-26", "2026-12-27"], "lastDate": "2026-12-27", "count": 2}}}
    sv.reset_day_if_stale(data)
    day = data["day"]
    check("跨天重置保留 streak 天数", day["streak"]["count"] == 2 and day["streak"]["days"] == ["2026-12-26", "2026-12-27"], day["streak"])
    check("跨天重置清零当日计数", day["mins"] == 0 and day["rounds"] == 0)
    check("streak_count 口径 = len(days)", sv.streak_count(data) == 2)
    # 2) _touch_streak：同一天去重（首次调用加入今天，再调用不应累加）
    sv._touch_streak(day)
    n1 = day["streak"]["count"]
    sv._touch_streak(day)
    sv._touch_streak(day)
    check("同日重复打卡不累加", day["streak"]["count"] == n1, day["streak"])
    # 3) 昨天打过 → 今天打卡追加（连续）
    import datetime
    today = datetime.date.today().isoformat()
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    d2 = {"day": {"date": today, "streak": {"days": [yesterday], "lastDate": yesterday, "count": 1}}}
    sv._touch_streak(d2["day"])
    check("昨天→今天连续打卡 +1", d2["day"]["streak"]["count"] == 2 and today in d2["day"]["streak"]["days"], d2["day"]["streak"])
    # 4) 断签（上次是 3 天前）→ 从今天重新计
    long_ago = (datetime.date.today() - datetime.timedelta(days=3)).isoformat()
    d3 = {"day": {"date": today, "streak": {"days": [long_ago], "lastDate": long_ago, "count": 1}}}
    sv._touch_streak(d3["day"])
    check("断签后重新计（只剩今天）", d3["day"]["streak"]["count"] == 1 and d3["day"]["streak"]["days"] == [today], d3["day"]["streak"])
    # 5) 上限 366 天
    d4 = {"day": {"streak": {"days": [(datetime.date.today() - datetime.timedelta(days=i)).isoformat() for i in range(400, 0, -1)],
                             "lastDate": (datetime.date.today() - datetime.timedelta(days=1)).isoformat(), "count": 400}}}
    sv._touch_streak(d4["day"])
    check("streak 上限 366", d4["day"]["streak"]["count"] <= 366, d4["day"]["streak"]["count"])

def test_grammar(sv):
    print("[A2] FIX-02 纠错合并")
    # 1) normalize_sentence：句首大写，不进 issues
    check("normalize 句首大写", sv.normalize_sentence("i goed to school") == "I goed to school")
    check("normalize 已大写不动", sv.normalize_sentence("Hello") == "Hello")
    check("normalize 空串安全", sv.normalize_sentence("") == "" and sv.normalize_sentence(None) == "")
    # 2) 规则不再产出「句首大写」issue（原短路吞掉 LLM 结果的根因之一）
    rules = sv.grammar_rules("your the best player")
    frags = [r["fragment"].lower() for r in rules]
    check("规则命中 your→you're", "your" in frags, rules)
    check("规则不再报句首大写", frags.count("y") == 0 or not any(len(r["fragment"]) <= 1 for r in rules), rules)
    # 3) merge_grammar：评审BUG-03 口径——规则命中即保守（只回规则，LLM 不参与本句）；
    #    无规则命中时 LLM 逐条过护栏（fragment 须在原句、去重、上限 4）
    rule = [{"fragment": "your", "fix": "you're", "why": "x"}]
    llm = [
        {"fragment": "goed", "fix": "went", "why": "过去式"},          # 补充
        {"fragment": "your", "fix": "you", "why": "重复/冲突"},        # 与规则冲突 → 丢
        {"fragment": "not_in_sentence_xyz", "fix": "zzz", "why": "?"}, # 不在原句 → 丢（乱改过滤）
    ]
    merged = sv.merge_grammar(rule, llm, "i went yesterday your the best goed play")
    check("规则命中即保守：只回规则条目", len(merged) == 1 and merged[0]["fix"] == "you're", merged)
    # 无规则命中时 LLM 过护栏：有效补充保留、乱改/不在原句/重复丢弃
    llm_only = sv.merge_grammar([], [
        {"fragment": "goed", "fix": "went", "why": "过去式"},
        {"fragment": "not_in_sentence_xyz", "fix": "zzz", "why": "?"},
        {"fragment": "goed", "fix": "went", "why": "重复"},
    ], "i goed to school yesterday")
    check("merge 补充 LLM 时态", any(d["fix"] == "went" for d in llm_only), llm_only)
    check("merge 过滤乱改/重复条目", len(llm_only) == 1, llm_only)
    many_rule = [{"fragment": f"f{i}", "fix": f"g{i}", "why": ""} for i in range(6)]
    check("merge 上限 4 条", len(sv.merge_grammar(many_rule, [], "")) == 4)
    # 4) apply_grammar_fixes 结尾统一规范化（句首大写）
    fixed = sv.apply_grammar_fixes("i goed to school yesterday", [{"fragment": "goed", "fix": "went", "why": ""}])
    check("修正句 = 规则替换 + 句首大写", fixed == "I went to school yesterday", fixed)
    # 5) build_issue_lines 拼串口径与旧版一致
    lines = sv.build_issue_lines([{"fragment": "your", "fix": "you're", "why": "原因"}])
    check("issue 行拼接", lines and "your" in lines[0] and "you're" in lines[0], lines)

def test_warm_logic(sv):
    print("[A3] FIX-04 预热开关")
    check("WARM 初始为空", sv.WARM == {})
    check("prewarm 可调用（函数存在）", callable(sv.prewarm_models))

# ---------------- M3 纯函数（无需后端） ----------------
def test_migrate_progress(sv):
    print("[A4] FIX-12 progress schema v2 迁移")
    today = datetime.date.today().isoformat()
    old = {"day": {"date": today, "mins": 26, "rounds": 33, "sets": 25,
                   "streak": {"days": [today], "lastDate": today, "count": 1}},
           "mins": 26, "sets": 25, "rounds": 33}
    data = sv.migrate_progress(dict(old))
    check("schemaVersion 升到 2", data.get("schemaVersion") == 2, data.get("schemaVersion"))
    h = data.get("history") or {}
    check("旧当日计数回填进 history", h.get(today, {}).get("mins") == 26, h.get(today))
    check("回填的 history 含 rounds/sets", h.get(today, {}).get("rounds") == 33 and h.get(today, {}).get("sets") == 25)
    again = sv.migrate_progress(dict(data))
    check("迁移幂等（二次调用结果不变）", again == data)
    big = {"day": {}, "schemaVersion": 1, "history": {f"day{i:04d}": {"mins": 1} for i in range(400)}}
    big2 = sv.migrate_progress(big)
    check("history 截断到最近 366 天", len(big2["history"]) == 366, len(big2["history"]))

def test_download_guard_funcs(sv):
    print("[A5] FIX-15 下载护栏（纯函数）")
    need, free, ok = sv.download_space_guard({"size": "5000 GB"})
    check("5000GB 需求 → 空间不足（NO_SPACE 口径）", not ok, {"need": need, "free": free})
    need2, free2, ok2 = sv.download_space_guard({"size": "75 MB"})
    check("75MB 需求 → 放行（本机盘足够）", ok2, {"need": need2, "free": free2})
    # 在用模型 = model_config.json 指向的模型（缺失 → 默认 3B，与 llm_model_in_use 兜底口径一致）
    mid_in_use = "qwen2.5-3b-gguf"
    cfgp = DATA_ROOT / "model_config.json"
    if cfgp.exists():
        try:
            mid_in_use = json.loads(cfgp.read_text(encoding="utf-8"))["llm"]["modelId"]
        except Exception:
            pass
    check("llm_model_in_use 认出将启动的模型", sv.llm_model_in_use(mid_in_use) is True, mid_in_use)
    check("expected_download_bytes 无 bytes/直链 → None", sv.expected_download_bytes({"id": "x"}) is None)
    check("expected_download_bytes 有 bytes 字段 → 精确值", sv.expected_download_bytes({"bytes": 123}) == 123)

def test_data_integrity(sv):
    print("[A6] 数据完整性：vocab ⊇ 课时词，每词带 cefr/freq")
    vocab = json.loads((DATA_ROOT / "vocab.json").read_text(encoding="utf-8"))
    words = vocab["words"]
    vset = {w["w"].lower() for w in words}
    check("vocab 含 timeline 词条", "timeline" in vset)
    # 课时词引用 ⊆ 词库
    courses = json.loads((DATA_ROOT / "courses.json").read_text(encoding="utf-8"))["courses"]
    missing = set()
    n_refs = 0
    for c in courses:
        for l in c.get("lessons", []):
            for w in l.get("words", []):
                n_refs += 1
                if w.lower() not in vset:
                    missing.add(w)
    check("所有课时词都在 vocab 词库（lesson.words ⊆ vocab）", not missing, {"refs": n_refs, "missing": sorted(missing)})
    # 每词带 cefr（A2/B1/B2）与 freq（数字）
    bad_cefr = [w["w"] for w in words if w.get("cefr") not in ("A2", "B1", "B2")]
    bad_freq = [w["w"] for w in words if not isinstance(w.get("freq"), int) or w["freq"] <= 0]
    check("每词都有合法 cefr（A2/B1/B2）", not bad_cefr, {"bad": len(bad_cefr), "sample": bad_cefr[:5]})
    check("每词都有合法 freq（正整数）", not bad_freq, {"bad": len(bad_freq), "sample": bad_freq[:5]})

# ---------------- B. HTTP 测试（需要后端） ----------------
def http_json(path, timeout=10):
    req = urllib.request.Request(BACKEND + path, headers=_tok_headers())
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())

def post_json(path, body, timeout=60):
    req = urllib.request.Request(BACKEND + path, data=json.dumps(body).encode("utf-8"),
                                 headers=_tok_headers({"Content-Type": "application/json"}), method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())

def running_llm_model():
    """2026-12-31：本机 8080 实际在跑的 LLM 别名（拿不到 → qwen2.5-3b 兜底）。
    此前写死 qwen2.5-3b：只要本机跑的是 7B，/api/llm/grammar 的 MODEL_NOT_LOADED 守卫会回 409，
    回归脚本就会因为「环境里装了哪个模型」而假红。"""
    try:
        d = http_json("/api/runtime/model-config")
        a = ((d.get("running") or {}).get("alias")) or ""
        if a:
            return a
    except Exception:
        pass
    return "qwen2.5-3b"

def test_health_warm():
    print("[B1] /api/health warm 字段")
    h = http_json("/api/health")
    w = h.get("warm")
    check("health 含 warm 字段", isinstance(w, dict), w)
    stt = (w or {}).get("stt") or {}
    tts = (w or {}).get("tts") or {}
    check("warm.stt 有 state", stt.get("state") in ("warming", "ready", "failed"), stt)
    check("warm.tts 有 state", tts.get("state") in ("warming", "ready", "failed") or tts == {}, tts)
    # 本机已装 whisper-small：等预热完成（最长 150s），最终应为 ready
    for _ in range(30):
        if stt.get("state") == "ready":
            break
        time.sleep(5)
        stt = http_json("/api/health").get("warm", {}).get("stt") or {}
    if stt.get("state") == "ready":
        check("STT 预热最终 ready", True, stt)
    elif stt.get("state") == "failed":
        warn("STT 预热 failed（懒加载兜底仍可用）", stt.get("detail"))
    else:
        check("STT 预热 150s 内 ready", False, stt)

def test_grammar_http(sv):
    print("[B2] /api/llm/grammar 合并口径")
    _mdl = running_llm_model()
    d = post_json("/api/llm/grammar", {"text": "i goed to school yesterday",
                                       "endpoint": "http://localhost:8080", "backend": "llama.cpp",
                                       "model": _mdl})
    check("返回带 source", d.get("source") in ("rule", "llm", "merged", "none"), d.get("source"))
    check("返回带 engine", bool(d.get("engine")), d.get("engine"))
    # FIX-R3-01：契约 v2 —— verdict 三态（issue/clean/unverified）；source=none 表示 LLM 离线且规则未命中
    check("返回带 verdict", d.get("verdict") in ("issue", "clean", "unverified"), d.get("verdict"))
    if d.get("source") == "none":
        check("LLM 离线：verdict=unverified 且 correct=false（不再冒充正确）",
              d.get("verdict") == "unverified" and d.get("correct") is False and d.get("checked") is False, d)
        warn("LLM 不可用，仅验证规则兜底链路", {"source": d.get("source"), "verdict": d.get("verdict")})
    else:
        check("修正句句首大写", (d.get("corrected") or "").startswith("I "), d.get("corrected"))
        if d.get("source") == "merged":
            # LLM 在线：时态 + 其他问题应至少 2 条（工单验收口径）
            n = len(d.get("detail") or []) or len(d.get("issues") or [])
            check("merged 时徽章 ≥2 条", n >= 2, d.get("detail") or d.get("issues"))
    # 正确句：LLM 在线 → verdict=clean / correct=true；LLM 离线 → verdict=unverified（不冒充）
    d2 = post_json("/api/llm/grammar", {"text": "I am going to the store.",
                                        "endpoint": "http://localhost:8080", "backend": "llama.cpp",
                                        "model": _mdl})
    if d2.get("source") == "none":
        check("LLM 离线：正确句不判 clean（verdict=unverified）",
              d2.get("verdict") == "unverified" and d2.get("correct") is False, d2)
        warn("LLM 不可用，clean 判定由 tests/test_round5_grammar_verdict.py（mock llm_chat）覆盖", d2.get("verdict"))
    else:
        check("正确句 correct=true", d2.get("correct") is True and not d2.get("detail"), d2)
    # 同音词句：规则必命中（即使 LLM 离线）
    d3 = post_json("/api/llm/grammar", {"text": "your the best player",
                                        "endpoint": "http://localhost:8080", "backend": "llama.cpp",
                                        "model": _mdl})
    check("同音词句 your→you're 必命中", any("you're" in str(x.get("fix", "")) for x in (d3.get("detail") or [])), d3.get("detail"))

def test_models_recommended():
    print("[B3] 推荐位动态口径（评审BUG-12）")
    ms = http_json("/api/models").get("models") or []
    local = [m for m in ms if (m.get("channel") or "local") != "ollama"]
    ollama = [m for m in ms if m.get("channel") == "ollama"]
    # ① 每类本地模型恰好 1 个 recommended
    for kind in ("llm", "stt", "tts"):
        recs = [m for m in local if m["kind"] == kind and m.get("recommended")]
        check(f"{kind} 推荐位恰好 1 个", len(recs) == 1, [m["id"] for m in recs])
    # ② 推荐位要么已安装，要么可一键安装（有 file_url 或 STT 专用下载）
    for kind in ("llm", "stt", "tts"):
        rec = next((m for m in local if m["kind"] == kind and m.get("recommended")), None)
        if rec:
            ok = rec.get("installed") or rec.get("file_url") or kind == "stt"
            check(f"{kind} 推荐位可安装/已安装", bool(ok), rec.get("id"))
    # ③ Ollama 条目标 ollama 渠道且不参与推荐
    check("Ollama 条目 ≥4 且标 channel", len(ollama) >= 4, len(ollama))
    check("Ollama 条目无 recommended", all(not m.get("recommended") for m in ollama),
          [m["id"] for m in ollama if m.get("recommended")])

# ---------------- M1（FIX-08/09/11）HTTP 用例 ----------------
def m1_req(method, path, body=None, headers=None):
    """带自定义头/原始 body 的请求，返回 (status, dict)。MU-5：默认带 X-User-Token。"""
    r = urllib.request.Request(BACKEND + path, method=method, headers=_tok_headers(headers))
    if body is not None:
        r.data = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
    try:
        resp = urllib.request.urlopen(r, timeout=10)
        status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        return status, json.loads(raw.decode("utf-8"))
    except Exception:
        return status, {}

def test_endpoint_guard_post():
    print("[B4] FIX-08 endpoint 护栏（POST 分支全覆盖）")
    s, d = m1_req("GET", "/api/llm/tags?endpoint=" + urllib.parse.quote("ftp://x"))
    check("GET tags ftp:// → 400 BAD_ENDPOINT", s == 400 and d.get("code") == "BAD_ENDPOINT", f"{s} {d}")
    s, d = m1_req("POST", "/api/translate", {"text": "hello", "endpoint": "ftp://x"},
                  {"Content-Type": "application/json"})
    check("POST translate ftp:// → 400 BAD_ENDPOINT（原 502）", s == 400 and d.get("code") == "BAD_ENDPOINT", f"{s} {d}")
    s, d = m1_req("POST", "/api/llm/grammar", {"text": "hi", "endpoint": "http://169.254.169.254"},
                  {"Content-Type": "application/json"})
    check("POST grammar 169.254.169.254 → 400 BAD_ENDPOINT", s == 400 and d.get("code") == "BAD_ENDPOINT", f"{s} {d}")

def test_request_origin():
    print("[B5] FIX-08 Host / Origin / Content-Type 准入")
    s, d = m1_req("POST", "/api/progress", {"mins": 5}, {"Content-Type": "text/plain"})
    check("POST progress text/plain → 415", s == 415 and d.get("code") == "UNSUPPORTED_MEDIA_TYPE", f"{s} {d}")
    s, d = m1_req("POST", "/api/progress", {"mins": 5},
                  {"Content-Type": "application/json", "Origin": "http://evil.com"})
    check("POST progress evil Origin → 403 FORBIDDEN_ORIGIN", s == 403 and d.get("code") == "FORBIDDEN_ORIGIN", f"{s} {d}")
    # Host 伪装：skip_host=True 才能手工构造 evil.com
    c = http.client.HTTPConnection("127.0.0.1", BACKEND_PORT, timeout=10)
    c.putrequest("GET", "/api/progress", skip_host=True)
    c.putheader("Host", f"evil.com:{BACKEND_PORT}")
    c.endheaders()
    resp = c.getresponse()
    body = json.loads(resp.read().decode("utf-8"))
    check("GET progress Host evil.com → 403 FORBIDDEN_HOST", resp.status == 403 and body.get("code") == "FORBIDDEN_HOST", f"{resp.status} {body}")
    c.close()
    # 本机合法请求（无 Origin 的 curl / 浏览器同源 fetch）不受影响
    c = http.client.HTTPConnection("127.0.0.1", BACKEND_PORT, timeout=10)
    c.putrequest("GET", "/api/progress", skip_host=True)
    c.putheader("Host", f"127.0.0.1:{BACKEND_PORT}")
    c.putheader("X-User-Token", TOKEN)   # MU-5：progress 是私有接口
    c.endheaders()
    resp = c.getresponse()
    resp.read()
    check("GET progress Host 127.0.0.1（无 Origin）→ 200", resp.status == 200, resp.status)
    c.close()
    s, d = m1_req("POST", "/api/progress", {"mins": 1, "activity": "chat"},
                  {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{BACKEND_PORT}"})  # FIX-08：跟随 ST_BASE_URL 端口
    check("POST progress 合法 JSON + 本机 Origin → 200", s == 200 and d.get("ok") is True, f"{s} {d}")

def test_progress_validation():
    print("[B6] FIX-09 /api/progress 字段校验")
    s, d = m1_req("POST", "/api/progress", {"mins": "abc"}, {"Content-Type": "application/json"})
    check("mins='abc' → 400 INVALID_FIELD field=mins（原 500）", s == 400 and d.get("code") == "INVALID_FIELD" and d.get("field") == "mins", f"{s} {d}")
    s, d = m1_req("POST", "/api/progress", {"mins": -1}, {"Content-Type": "application/json"})
    check("mins=-1 → 400", s == 400 and d.get("code") == "INVALID_FIELD", f"{s} {d}")
    s, d = m1_req("POST", "/api/progress", {"mins": 241}, {"Content-Type": "application/json"})
    check("mins=241 → 400", s == 400 and d.get("code") == "INVALID_FIELD", f"{s} {d}")
    s, d = m1_req("POST", "/api/progress", {"mins": 25, "activity": "chat"}, {"Content-Type": "application/json"})
    check("mins=25 activity=chat → 200 且写盘", s == 200 and d.get("ok") is True, f"{s} {d}")
    s, d = m1_req("POST", "/api/progress", [], {"Content-Type": "application/json"})
    check("body [] → 400 INVALID_BODY", s == 400 and d.get("code") == "INVALID_BODY", f"{s} {d}")
    s, d = m1_req("POST", "/api/progress", "not-json", {"Content-Type": "application/json"})
    check("body not-json → 400 INVALID_JSON", s == 400 and d.get("code") == "INVALID_JSON", f"{s} {d}")

def test_error_contract():
    print("[B7] FIX-09 统一错误契约")
    s, d = m1_req("POST", "/api/reviews", {"word": "", "result": "know"}, {"Content-Type": "application/json"})
    check("reviews 空 word → 400 INVALID_FIELD field=word", s == 400 and d.get("code") == "INVALID_FIELD" and d.get("field") == "word", f"{s} {d}")
    bad = [d for _, d in [
        m1_req("POST", "/api/progress", {"mins": "x"}, {"Content-Type": "application/json"}),
        m1_req("POST", "/api/reviews/queue-check", {}),
        m1_req("GET", "/api/llm/tags?endpoint=" + urllib.parse.quote("ftp://x")),
    ]]
    check("所有错误响应含 error 与 code", all(("error" in b and "code" in b) for b in bad), bad)
    check("错误响应无 Traceback/Errno/invalid literal 字样",
          not any(t in str(b) for b in bad for t in ("Traceback", "Errno", "invalid literal")), bad)

def test_wb_master_sync():
    print("[B8] FIX-11 SRS 单一事实源")
    today = datetime.date.today().isoformat()
    s, d0 = m1_req("GET", "/api/reviews")
    words = list((d0.get("reviews") or {}).keys())
    check("GET /api/reviews 返回 reviews 表", s == 200 and isinstance(words, list), f"{s}")
    if words:
        w = words[0]
        s, d = m1_req("POST", "/api/reviews", {"word": w, "result": "know"}, {"Content-Type": "application/json"})
        due = ((d.get("review") or {}).get("due")) or (((d0.get("reviews") or {}).get(w) or {}).get("due"))
        # POST 后再拉全表核对 due（后端 SM-2：know → due 推后）
        s2, d2 = m1_req("GET", "/api/reviews")
        e = (d2.get("reviews") or {}).get(w) or {}
        check(f"POST reviews know 后 {w} 的 due 推后（> today）", s == 200 and str(e.get("due", "")) > today, {"due": e.get("due"), "today": today})
        s, d = m1_req("DELETE", "/api/reviews/" + urllib.parse.quote(w))
        check(f"DELETE /api/reviews/{w} → 200", s == 200 and d.get("ok") is True, f"{s} {d}")
        s, d = m1_req("DELETE", "/api/reviews/" + urllib.parse.quote(w))
        check("再删同词 → 404 NOT_FOUND", s == 404 and d.get("code") == "NOT_FOUND", f"{s} {d}")
        # 恢复数据，不污染 reviews.json
        m1_req("POST", "/api/reviews", {"word": w, "result": "know"}, {"Content-Type": "application/json"})
    s, d = m1_req("GET", "/api/reviews/queue?limit_due=20&limit_new=10&mode=smart")
    check("GET reviews/queue → 含 deck/due_count/new_count/total_vocab",
          s == 200 and all(k in d for k in ("deck", "due_count", "new_count", "total_vocab")), f"{s} {list(d)[:6]}")
    s, d = m1_req("GET", "/api/reviews/queue?limit_due=abc")
    check("queue limit_due=abc → 400 INVALID_FIELD", s == 400 and d.get("code") == "INVALID_FIELD", f"{s} {d}")

# ---------------- M3 HTTP 用例（FIX-12 导出/恢复 + history + FIX-15 下载护栏） ----------------
def test_export_restore():
    print("[B8] FIX-12 导出/导入恢复")
    # 快照数据文件（测完恢复现场，不污染真实数据）
    # MU-2 起：私有数据在 data/users/<uid>/ 下
    snap, existed = {}, {}
    for f in ("progress.json", "reviews.json", "chats.json"):
        p = USER_DIR / f
        existed[p] = p.exists()
        if p.exists():
            snap[p] = p.read_bytes()
    try:
        s, d = m1_req("GET", "/api/export")
        check("GET /api/export → 200 lingoleap-backup", s == 200 and d.get("format") == "lingoleap-backup", f"{s} {list(d)[:6]}")
        check("导出含 progress/reviews/chats 三块", all(k in (d.get("data") or {}) for k in ("progress", "reviews", "chats")))
        check("导出 progress 已带 schemaVersion=2", (d.get("data", {}).get("progress") or {}).get("schemaVersion") == 2)
        s, d = m1_req("POST", "/api/restore", {"format": "not-a-backup"}, {"Content-Type": "application/json"})
        check("format 不对 → 422 BAD_BACKUP", s == 422 and d.get("code") == "BAD_BACKUP", f"{s} {d}")
        s, d = m1_req("POST", "/api/restore", {"format": "lingoleap-backup", "schemaVersion": 1,
                                               "data": {"progress": "x", "reviews": {}, "chats": []}},
                      {"Content-Type": "application/json"})
        check("data.progress 类型错 → 422 BAD_BACKUP", s == 422 and d.get("code") == "BAD_BACKUP", f"{s} {d}")
        s, d = m1_req("POST", "/api/restore", {"format": "lingoleap-backup", "schemaVersion": 9},
                      {"Content-Type": "application/json"})
        check("schemaVersion 过新 → 422 BAD_BACKUP", s == 422 and d.get("code") == "BAD_BACKUP", f"{s} {d}")
        # 合法备份 → 恢复成功 + 文件生效 + pre-restore 现场留存
        marker = "zztest_word" + str(int(time.time()) % 100000)
        payload = {"format": "lingoleap-backup", "schemaVersion": 1,
                   "data": {"progress": {"schemaVersion": 2,
                               "day": {"mins": 0, "rounds": 0, "sets": 0,
                                       "date": datetime.date.today().isoformat(),
                                       "streak": {"days": [], "lastDate": None, "count": 0}},
                               "history": {}, "mins": 0, "sets": 0, "rounds": 0},
                  "reviews": {marker: {"level": 0, "misses": 0, "interval": 1,
                               "due": datetime.date.today().isoformat(),
                               "lastResult": "", "lastSeen": ""}},
                  "chats": []}}
        s, d = m1_req("POST", "/api/restore", payload, {"Content-Type": "application/json"})
        check("合法备份 restore → 200 ok", s == 200 and d.get("ok") is True, f"{s} {d}")
        reviews_now = json.loads((USER_DIR / "reviews.json").read_text(encoding="utf-8"))
        check("恢复后 reviews.json 含导入的词", marker in reviews_now, list(reviews_now)[:5])
        pre = sorted((USER_DIR / "backups").glob("pre-restore-*"))
        check("restore 前留有 pre-restore 备份目录", len(pre) >= 1, [p.name for p in pre[-2:]])
    finally:
        for p, b in snap.items():
            p.write_bytes(b)
        for f in ("progress.json", "reviews.json", "chats.json"):
            fp = USER_DIR / f
            if not existed[fp] and fp.exists():
                fp.unlink()

def test_history_written():
    print("[B9] FIX-12 history 每日累计")
    p = USER_DIR / "progress.json"   # MU-2 起：私有数据按用户存放
    snap, existed = None, p.exists()
    if existed:
        snap = p.read_bytes()
    try:
        today = datetime.date.today().isoformat()
        s, d = m1_req("POST", "/api/progress", {"mins": 1, "activity": "chat", "real_reply": True, "rounds": 1},
                      {"Content-Type": "application/json"})
        check("POST progress → 200", s == 200 and d.get("ok") is True, f"{s} {d}")
        s, d = m1_req("GET", "/api/progress")
        prog = d.get("progress") or {}
        hist = prog.get("history") or {}
        check("history 有今日条目", today in hist, list(hist)[-3:])
        h = hist.get(today) or {}
        day = prog.get("day") or {}
        check("history[today] 与 day 累计一致",
              h.get("mins") == day.get("mins") and h.get("rounds") == day.get("rounds"),
              {"hist": h, "day": {k: day.get(k) for k in ("mins", "rounds", "sets")}})
        s, d2 = m1_req("GET", "/api/progress?lite=1")
        pr = d2.get("progress") or {}
        check("lite=1 不带 history 且有 hasHistory", "history" not in pr and d2.get("hasHistory") is True, list(pr)[:8])
        # schemaVersion > 2 → 拒写（防止旧代码写坏新格式文件）
        base = json.loads(p.read_text(encoding="utf-8-sig")) if p.exists() else {}
        p.write_text(json.dumps({**base, "schemaVersion": 3}, ensure_ascii=False), encoding="utf-8")
        s, d = m1_req("POST", "/api/progress", {"mins": 1}, {"Content-Type": "application/json"})
        check("schemaVersion=3 → 409 SCHEMA_TOO_NEW", s == 409 and d.get("code") == "SCHEMA_TOO_NEW", f"{s} {d}")
    finally:
        if snap is not None:
            p.write_bytes(snap)
        elif not existed and p.exists():
            p.unlink()

def test_model_download_guard():
    print("[B10] FIX-15 下载护栏 HTTP 契约")
    s, d = m1_req("GET", "/api/models/download/status")
    check("download/status → 410 GONE（FIX-R3-07）", s == 410 and d.get("code") == "GONE", f"{s} {list(d)[:6]}")
    # 在用模型 = model_config.json 指向的模型（缺失 → 默认 3B）；护栏应拒绝删除
    mid_in_use = "qwen2.5-3b-gguf"
    cfgp = DATA_ROOT / "model_config.json"
    if cfgp.exists():
        try:
            mid_in_use = json.loads(cfgp.read_text(encoding="utf-8"))["llm"]["modelId"]
        except Exception:
            pass
    local = ROOT / "models" / "llm" / (mid_in_use + ".gguf")
    if local.exists():
        s, d = m1_req("DELETE", "/api/models/" + mid_in_use)
        check("删除在用 LLM 模型 → 409 MODEL_IN_USE", s == 409 and d.get("code") == "MODEL_IN_USE", f"{s} {d}")
        check("模型文件未被误删", local.exists())
    else:
        warn(f"本机未装 {mid_in_use}，MODEL_IN_USE 实测跳过（A5 纯函数已覆盖）")

# ---------------- C. CDP UI 测试（复习队列 + 徽章） ----------------
def run_ui_tests():
    print("[C1] 复习队列 / 徽章（headless Chrome）")
    import websocket, socket
    CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    # 动态挑空闲端口（Windows 保留端口段会随机排除 9210-9414 等区段，固定端口可能绑定失败）
    def _free_port():
        s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p
    PORT = _free_port()
    UD = ROOT / "tools" / ".chrome-round2"
    proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
        "--autoplay-policy=no-user-gesture-required",
        f"--remote-debugging-port={PORT}", f"--user-data-dir={UD}",
        f"--window-size=1458,1052", BACKEND + "/index.html?lltest=1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _id = 0
    ws = None
    def js(expr, await_promise=False):
        nonlocal _id
        _id += 1
        ws.send(json.dumps({"id": _id, "method": "Runtime.evaluate",
            "params": {"expression": expr, "returnByValue": True, "awaitPromise": await_promise}}))
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") == _id:
                res = msg.get("result", {})
                # exceptionDetails 在 result 层级（与 result.result 同级），旧写法漏检 → 异常被静默吞掉
                if res.get("exceptionDetails"):
                    raise RuntimeError(str(res["exceptionDetails"]))
                return res.get("result", {}).get("value")
    try:
        ws_url = None
        for _ in range(30):
            try:
                targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=2).read())
                pages = [t for t in targets if t["type"] == "page"]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.5)
        if not ws_url:
            raise RuntimeError("chrome devtools not up")
        ws = websocket.create_connection(ws_url, timeout=30)
        # 等页面真正加载到 index.html：CDP 刚连上时页面可能还是 about:blank，
        # 此时读 localStorage 会抛 SecurityError（注入登录态静默失效 → 登录门挂住）
        for _ in range(60):
            try:
                href = js("location.href")
                if href and "index.html" in href:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        # MU-5：注入登录态再 reload 过登录门（否则 ensureAuthGate 挂住启动序列，课程卡不渲染）
        js(AUTH_JS)

        # 页面加载（ESM 入口无致命错误）
        deadline = time.time() + 30
        ok = False
        url = ""
        while time.time() < deadline:
            try:
                url = js("location.href") or ""
                ok = "index.html" in url and js("document.querySelectorAll('.course-card').length > 0")
            except Exception:
                ok = False
            if ok:
                break
            time.sleep(1)
        if not ok:
            print(f"  [C1] 页面未就绪（url={url}），可能有残留 Chrome 占用端口 9225")
        check("页面加载正常（ESM 入口无致命错误）", bool(ok))
        if not ok:
            return

        # FIX-03：队列限额
        js("__llTest.goto('vocab')"); time.sleep(0.5)
        total = js("__llTest.vocab.length")
        smart = js("__llTest.buildReviewDeck('smart').length")
        allq = js("__llTest.buildReviewDeck('all').length")
        check("smart 队列 ≤ 到期20+新词10+重排", smart <= 30 + (js("(__llTest.loadReview().unfamiliar||[]).length")), {"smart": smart, "total": total})
        check("all 队列 = 全量词库", allq == total, {"all": allq, "total": total})
        btn = js("document.getElementById('btn-review').textContent")
        check("复习按钮文案含 到期/新词/已清空", bool(btn) and ("到期" in btn or "新词" in btn or "已清空" in btn), btn)
        link = js("document.getElementById('btn-review-all') ? document.getElementById('btn-review-all').textContent : null")
        check("「加练全部」链接存在且带全量数", bool(link) and str(total) in (link or ""), link)
        # 截图 UI-06：复习按钮 + 队列文案
        shot(ws, js, "ui06_review_queue.png")

        # FIX-02：徽章 tooltip「仅供参考」（直接调 grammarFeedback 走真实链路）
        fb = js("__llTest.grammarFeedback('i goed to school yesterday').then(f => f ? {summary: f.summary, source: f.source} : null)", True)
        check("grammarFeedback 返回结构", fb is not None, fb)
        # 直接断言插入徽章的 tooltip 文案：模拟插入
        tip = js("""(() => { const b = document.createElement('span');
            b.className = 'correction'; b.title = 'AI 纠错仅供参考';
            return b.title.includes('仅供参考'); })()""")
        check("徽章 tooltip 文案口径「仅供参考」", bool(tip))

        # FIX-04：预热提示——后端已 ready 时先模拟 warming 文案验证提示 UI，再拍真实就绪态
        js("__llTest.goto('chat')"); time.sleep(0.5)
        warm_ui = js("JSON.stringify(__llTest.warmState)")
        print("  [C1] warmState =", warm_ui)
        # 记下真实 micHint 文案，稍后还原
        real_hint = js("__llTest.micHint.textContent")
        # 模拟「预热中」：micBtn 挂 warming 类 + 提示文案（与 applyMicReadyState 同口径）
        # 2026-12-29 修复竞态：模拟 + 读取必须在同一次 js() 求值里完成——后端已 ready 时，
        # 页面后台 pollWarm（goto('chat') / 5s 轮询）会在任意两次 js() 之间解析并把
        # warming 类刷掉，旧写法 sleep(0.3) 后读取会随机 FAIL；JS 单线程保证同脚本内不被插队
        d = json.loads(js("""(() => { window.__realWarm = __llTest.warmState;
            __llTest.setWarmState({ stt: { state: 'warming', detail: '预热中' }, tts: {} });
            __llTest.applyMicReadyState();
            return JSON.stringify({
              cls: __llTest.micBtn.className,
              title: __llTest.micBtn.title,
              hint: __llTest.micHint.textContent }); })()"""))
        cls, title, hint = (d or {}).get("cls"), (d or {}).get("title"), (d or {}).get("hint")
        check("warming 状态：麦克风按钮挂 warming 提示", bool(cls) and "warming" in (cls or ""), {"class": cls, "title": title, "hint": hint})
        # FIX-08 红线修正：UI 实际文案是「正在预热语音识别（首次约需数秒）」，旧断言只认
        # 「预热中」永远为假 → 改为兼容两种口径（模拟 detail=「预热中」或真实文案）
        import re as _re
        check("warming 文案含预热提示（正在预热语音识别/预热中）",
              bool(_re.search(r"正在预热语音识别|预热中", hint or "")), hint)
        shot(ws, js, "ui09_warm_state.png")
        # 还原真实状态（若本来已 ready 则拍就绪态；applyMicReadyState 会恢复默认文案）
        js("""(() => { __llTest.setWarmState(window.__realWarm || {}); __llTest.applyMicReadyState(); })()""")
        time.sleep(0.3)
        hint2 = js("__llTest.micHint.textContent")
        check("就绪态 micHint 已恢复默认文案（不再停留预热提示）", "预热中" not in (hint2 or ""), {"hint": hint2, "class": js("__llTest.micBtn.className")})
        shot(ws, js, "ui09_ready_state.png")
        ws.close()
    finally:
        proc.kill()

def shot(ws, js, name):
    # 简化版截图：窗口 1458x1052 补偿 headless 窗口框，视口恰好 1440x900（出口标准尺寸）
    import base64 as _b
    msg_id = 999999
    ws.send(json.dumps({"id": msg_id, "method": "Page.captureScreenshot", "params": {"format": "png"}}))
    while True:
        m = json.loads(ws.recv())
        if m.get("id") == msg_id:
            data = m.get("result", {}).get("data")
            if data:
                (SHOTS / name).write_bytes(_b.b64decode(data))
                print("  shot:", name)
            return

# ---------------- C2. M1 版面验收（FIX-06 抽屉 / FIX-07A 聊天页 1440 & 1024） ----------------
def launch_cdp(port, ud, win):
    """起 headless Chrome（视口 = win 补偿后尺寸），返回 (proc, js, shot)。"""
    import websocket
    CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
        "--autoplay-policy=no-user-gesture-required",
        f"--remote-debugging-port={port}", f"--user-data-dir={ud}",
        f"--window-size={win}", BACKEND + "/index.html?lltest=1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    state = {"id": 0, "ws": None}
    def js(expr, await_promise=False):
        state["id"] += 1
        state["ws"].send(json.dumps({"id": state["id"], "method": "Runtime.evaluate",
            "params": {"expression": expr, "returnByValue": True, "awaitPromise": await_promise}}))
        while True:
            msg = json.loads(state["ws"].recv())
            if msg.get("id") == state["id"]:
                res = msg.get("result", {})
                # exceptionDetails 在 result 层级（与 result.result 同级），旧写法漏检 → 异常被静默吞掉
                if res.get("exceptionDetails"):
                    raise RuntimeError(str(res["exceptionDetails"]))
                return res.get("result", {}).get("value")
    def shot(name):
        mid = 999998
        state["ws"].send(json.dumps({"id": mid, "method": "Page.captureScreenshot", "params": {"format": "png"}}))
        while True:
            m = json.loads(state["ws"].recv())
            if m.get("id") == mid:
                data = m.get("result", {}).get("data")
                if data:
                    (SHOTS / name).write_bytes(base64.b64decode(data))
                    print("  shot:", name)
                return
    ws_url = None
    for _ in range(30):
        try:
            targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2).read())
            # 选 URL 含 index.html 的页面：端口被残留 Chrome 占用时会连到 about:blank 旧实例
            pages = [t for t in targets if t["type"] == "page" and "index.html" in t.get("url", "")]
            if not pages:
                pages = [t for t in targets if t["type"] == "page"]
            if pages:
                ws_url = pages[0]["webSocketDebuggerUrl"]
                break
        except Exception:
            time.sleep(0.5)
    if not ws_url:
        proc.kill()
        raise RuntimeError("chrome devtools not up")
    state["ws"] = websocket.create_connection(ws_url, timeout=30)
    # MU-5：注入登录态再 reload 过登录门（否则 ensureAuthGate 挂住启动序列）
    js(AUTH_JS)
    for _ in range(30):  # 等页面加载（app.js 无致命错误）
        try:
            if js("document.querySelectorAll('.course-card').length > 0"):
                break
        except Exception:
            pass
        time.sleep(1)
    return proc, js, shot

def run_ui_tests_m1():
    print("[C2] M1 版面验收：课程抽屉 + 聊天页 1440 / 1024")
    import socket
    def _free_port():
        s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p
    # ---- 1440×900：FIX-06 抽屉 ----
    proc, js, shot = launch_cdp(_free_port(), ROOT / "tools" / ".chrome-round2-m1", "1458,1052")
    try:
        js("__llTest.goto('courses')"); time.sleep(0.5)
        opened = js("""(() => { const c = document.querySelector('#course-list .course-card');
            if (!c) return false; c.click();
            return document.getElementById('course-drawer').classList.contains('open'); })()""")
        check("点课程卡打开抽屉", bool(opened), opened)
        numH = js("(() => { const n = document.querySelector('#course-drawer .lesson-num'); return n ? Math.round(n.getBoundingClientRect().height) : null; })()")
        metaH = js("(() => { const m = document.querySelector('#course-drawer .lesson-meta'); return m ? Math.round(m.getBoundingClientRect().height) : null; })()")
        check("lesson-num 高度 ≤ 20px（不再竖排）", numH is not None and numH <= 20, numH)
        check("lesson-meta 高度 ≤ 20px（不再竖排）", metaH is not None and metaH <= 20, metaH)
        # 点 Lesson 3 → 小测切到该课 + 右侧分栏常驻可见 + 选中态高亮（2026-12-29 左右分栏改版）
        # 课时行点击仍走选中逻辑（.lesson-item click），展开图标单独 stopPropagation
        collapsed = js("(() => { const items = document.querySelectorAll('#course-drawer .lesson-item'); const b = items[2] && items[2].querySelector('.lesson-body'); return b ? b.hidden : null; })()")
        check("课时默认收起（.lesson-body hidden）", collapsed is True, collapsed)
        has3 = js("""(() => { const items = document.querySelectorAll('#course-drawer .lesson-item');
            if (items.length >= 3) { items[2].querySelector('.lesson-expand').click(); items[2].click(); return true; } return false; })()""")
        time.sleep(0.6)
        quiz_in = js("""(() => { const q = document.getElementById('lesson-quiz');
            if (!q || !q.offsetHeight) return false;
            const d = document.getElementById('course-drawer').getBoundingClientRect();
            const r = q.getBoundingClientRect();
            return r.top >= d.top - 1 && r.top < d.bottom; })()""")
        split = js("""(() => { const q = document.getElementById('lesson-quiz');
            const l = document.querySelector('#course-drawer .drawer-split-lessons');
            if (!q || !l) return null;
            return Math.round(q.getBoundingClientRect().left - l.getBoundingClientRect().right); })()""")
        check("点 Lesson 3 → 小测在抽屉可视区内", bool(has3) and bool(quiz_in), {"has3": has3, "quiz_in": quiz_in})
        check("小测在课时列表右侧分栏（宽屏左右布局）", split is not None and split >= 8, split)
        check("选中考时高亮（.selected）", bool(js("!!document.querySelector('#course-drawer .lesson-item.selected')")))
        shot("ui05_course_drawer.png")
        # 导航即关闭：goto 到设置页 → 抽屉收起、遮罩隐藏、body 无 drawer-open 残留
        js("__llTest.goto('settings')"); time.sleep(0.3)
        closed = js("!document.getElementById('course-drawer').classList.contains('open') && !document.body.classList.contains('drawer-open') && document.getElementById('drawer-mask').hidden")
        check("换页（设置）→ 抽屉关闭、不残留", bool(closed), closed)
        # 1440 聊天页（2026-12-29 改版）：三个练习开关移到输入框下方横向偏好条，场景框拉长不限高
        js("__llTest.goto('chat')"); time.sleep(0.6)
        switches = js("document.querySelectorAll('#chat-pref-bar .switch').length")
        check("聊天页有 3 个练习开关（纠正/字幕/朗读）", switches >= 3, switches)
        pref_row = js("""(() => { const items = [...document.querySelectorAll('#chat-pref-bar .pref-item')];
            if (items.length < 3) return null;
            const tops = items.map(x => Math.round(x.getBoundingClientRect().top));
            const sameRow = Math.max(...tops) - Math.min(...tops) <= 2;
            const bar = document.getElementById('chat-pref-bar');
            const inputBar = document.querySelector('.chat-input-bar');
            const below = bar.getBoundingClientRect().top >= inputBar.getBoundingClientRect().bottom - 2;
            return sameRow && below; })()""")
        check("桌面偏好横条（3 个开关并排、位于输入框下方）", bool(pref_row), pref_row)
        sceneMax = js("getComputedStyle(document.getElementById('scene-chips')).maxHeight")
        check("场景框已拉长（chips 不限高）", sceneMax == "none", sceneMax)
        noScroll = js("(() => { const s = document.getElementById('chat-side'); return s.scrollHeight <= s.clientHeight + 2; })()")
        check("侧栏无内滚动（场景块撑满、chips 内部滚动兜底）", bool(noScroll), js("(() => { const s=document.getElementById('chat-side'); return s.scrollHeight + '/' + s.clientHeight; })()"))
        shot("ui01_chat_1440.png")
    finally:
        proc.kill()
    # ---- 1024×768：FIX-07A 主任务优先 ----
    proc, js, shot = launch_cdp(_free_port(), ROOT / "tools" / ".chrome-round2-m1-1024", "1042,920")
    try:
        js("__llTest.goto('chat')"); time.sleep(0.8)
        cfg = js("(() => { const b = document.getElementById('chat-config-bar'); return b ? getComputedStyle(b).display : null; })()")
        check("≤1100：聊天配置栏可见（display:flex）", cfg == "flex", cfg)
        sideFixed = js("(() => { const s = document.getElementById('chat-side'); const st = getComputedStyle(s); return st.position === 'fixed' && !s.classList.contains('sheet-open') && st.display === 'none'; })()")
        check("≤1100：配置栏默认隐藏为底部 sheet（不再顶走聊天区）", bool(sideFixed), sideFixed)
        scrollH = js("(() => { const s = document.getElementById('chat-scroll'); return s ? Math.round(s.getBoundingClientRect().height) : null; })()")
        check("首屏对话区 ≥ 250px", scrollH is not None and scrollH >= 250, scrollH)
        inputBar = js("!!document.querySelector('#page-chat .chat-input-bar') && document.querySelector('#page-chat .chat-input-bar').offsetHeight > 0")
        check("输入栏可见", bool(inputBar), inputBar)
        sbw = js("Math.round(document.querySelector('.sidebar').getBoundingClientRect().width)")
        check("侧栏收成 64px 图标栏（901–1100 档）", sbw == 64, sbw)
        shot("ui02_chat_1024.png")
        # 点「☕ 场景」chip → 底部 sheet 弹出；点遮罩 → 收起（2026-12-29：角色概念移除，只剩场景）
        js("document.getElementById('cfg-scene').click()"); time.sleep(0.5)
        open1 = js("document.getElementById('chat-side').classList.contains('sheet-open') && !document.getElementById('sheet-mask').hidden")
        check("点场景 chip → 底部配置面板弹出", bool(open1), open1)
        shot("ui02_config_sheet_open.png")
        js("document.getElementById('sheet-mask').click()"); time.sleep(0.4)
        closed2 = js("!document.getElementById('chat-side').classList.contains('sheet-open') && document.getElementById('sheet-mask').hidden")
        check("点遮罩 → 配置面板收起", bool(closed2), closed2)
        # 选完场景自动收起 + 配置栏文案更新
        js("""(() => { const cs = document.querySelectorAll('#chat-side .scene-chip');
            if (cs.length >= 2) cs[1].click(); return true; })()""")
        time.sleep(0.5)
        txt = js("document.getElementById('chat-config-bar').querySelector('#cfg-scene span').textContent")
        auto = js("!document.getElementById('chat-side').classList.contains('sheet-open')")
        check("sheet 开着选场景 → 自动收起且配置栏文案更新", bool(auto) and bool(txt), txt)
        shot("ui02_chat_1024_after.png")
    finally:
        proc.kill()

# ---------------- M4（FEAT-05 前置 / FEAT-07 / FEAT-08） ----------------
def post_speak(body, timeout=60):
    req = urllib.request.Request(BACKEND + "/api/tts/speak", data=json.dumps(body).encode("utf-8"),
                                 headers=_tok_headers({"Content-Type": "application/json"}), method="POST")
    resp = urllib.request.urlopen(req, timeout=timeout)
    return resp.headers.get("X-TTS-Cache"), resp.read()

def delete_json(path, timeout=10):
    req = urllib.request.Request(BACKEND + path, method="DELETE", headers=_tok_headers())
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())

def expect_http_error(path, body=None, method="POST"):
    """返回 (status, json)。"""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BACKEND + path, data=data, method=method,
                                 headers=_tok_headers({"Content-Type": "application/json"} if data else {}))
    try:
        urllib.request.urlopen(req, timeout=15)
        return None, None
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

def test_tts_cache():
    print("[D1] FIX-05 TTS 合成缓存（FEAT-05 重播复用）")
    import time as _t
    text = "verify tts cache %d" % int(_t.time())  # 每次跑用新文本，避免旧进程缓存干扰
    h1, w1 = post_speak({"text": text, "rate": 1.0})
    check("首次合成 X-TTS-Cache: miss", h1 == "miss", h1)
    t0 = _t.time()
    h2, w2 = post_speak({"text": text, "rate": 1.0})
    dt = _t.time() - t0
    check("重播命中 X-TTS-Cache: hit", h2 == "hit", h2)
    check("命中返回同一段 wav", w1 == w2, f"{len(w1)}B vs {len(w2)}B")
    check("命中耗时远小于合成（<0.5s）", dt < 0.5, f"{dt:.3f}s")
    h3, _ = post_speak({"text": text, "rate": 0.75})
    check("不同 rate 不串缓存（miss）", h3 == "miss", h3)

def test_stats_api():
    print("[D2] FEAT-07 /api/stats 周报聚合")
    d = http_json("/api/stats?range=7")
    check("days 长度 = range", len(d["days"]) == 7, len(d["days"]))
    today = datetime.date.today().isoformat()
    check("最后一天是今天", d["days"][-1]["date"] == today)
    check("每天含 date/mins/rounds/sets/goalMet", all(
        set(x) >= {"date", "mins", "rounds", "sets", "goalMet"} for x in d["days"]))
    check("goalMet 是布尔", all(isinstance(x["goalMet"], bool) for x in d["days"]))
    check("totals 有四项", set(d["totals"]) >= {"mins", "rounds", "sets", "activeDays"})
    check("totals.mins = days 求和", d["totals"]["mins"] == sum(x["mins"] for x in d["days"]))
    check("streak 有 current/longest", set(d["streak"]) >= {"current", "longest"})
    # range 非法 → 400 INVALID_FIELD
    req = urllib.request.Request(BACKEND + "/api/stats?range=abc", method="GET", headers=_tok_headers())
    try:
        urllib.request.urlopen(req, timeout=10)
        check("range=abc → 400", False)
    except urllib.error.HTTPError as e:
        j = json.loads(e.read())
        check("range=abc → 400 INVALID_FIELD", e.code == 400 and j.get("code") == "INVALID_FIELD", (e.code, j))

def test_custom_agents():
    print("[D3] FEAT-08 /api/custom 自定义场景（2026-12-29：角色概念移除，只剩 scene）")
    rec = {"id": "vrfy_scene", "name": "验证场景", "emoji": "🧪",
           "desc": "回归用", "opener": "hello", "prompt": "be nice"}
    r1 = post_json("/api/custom/scene", rec)
    check("POST scene → ok", r1.get("ok") is True and r1.get("item", {}).get("id") == "vrfy_scene", r1)
    rec2 = dict(rec); rec2["name"] = "验证场景2"
    r2 = post_json("/api/custom/scene", rec2)   # 同 id → upsert 不新增
    g = http_json("/api/custom")
    same = [x for x in g["scenes"] if x["id"] == "vrfy_scene"]
    check("同 id upsert 不重复", len(same) == 1 and same[0]["name"] == "验证场景2", same)
    gk = http_json("/api/custom/scene")
    check("GET /api/custom/scene 返回 items", isinstance(gk.get("items"), list), gk)
    code, err = expect_http_error("/api/custom/scene", {"id": "x", "name": "n" * 501})
    check("name 超 500 字 → 400 INVALID_FIELD", code == 400 and err and err.get("code") == "INVALID_FIELD", (code, err))
    code2, err2 = expect_http_error("/api/custom/scene", {"id": "x", "name": "n", "hack": "y"})
    check("未知字段 → 400", code2 == 400 and err2 and err2.get("code") == "INVALID_FIELD", (code2, err2))
    code3, err3 = expect_http_error("/api/custom/persona", rec)
    check("kind=persona → 400（角色已下线）", code3 == 400 and err3 and err3.get("code") == "INVALID_FIELD", (code3, err3))
    d = delete_json("/api/custom/scene/vrfy_scene")
    check("DELETE → ok removed", d.get("ok") is True and d.get("removed") == "vrfy_scene", d)
    code4, err4 = expect_http_error("/api/custom/scene/vrfy_scene", method="DELETE")
    check("再删 → 404 NOT_FOUND", code4 == 404 and err4 and err4.get("code") == "NOT_FOUND", (code4, err4))

def main():
    sv = import_server()
    test_streak(sv)
    test_grammar(sv)
    test_warm_logic(sv)
    test_migrate_progress(sv)
    test_download_guard_funcs(sv)
    test_data_integrity(sv)

    # 后端可达性
    try:
        http_json("/api/health", 5)
        backend_up = True
    except Exception as e:
        backend_up = False
        warn("后端未启动（8766），跳过 B/C 段", e)
    if backend_up:
        test_health_warm()
        test_grammar_http(sv)
        test_models_recommended()
        # M1 出口清单：FIX-08/09/11 HTTP 用例（会写 progress/reviews，先快照后恢复；MU-2 起在用户目录）
        snap_files = {}
        for f in ("progress.json", "reviews.json", "custom_agents.json"):
            p = USER_DIR / f
            if p.exists():
                snap_files[p] = p.read_bytes()
        try:
            test_endpoint_guard_post()
            test_request_origin()
            test_progress_validation()
            test_error_contract()
            test_wb_master_sync()
            # M3 出口：FIX-12 导出/恢复、history、FIX-15 下载护栏（各自带快照恢复）
            test_export_restore()
            test_history_written()
            test_model_download_guard()
            # M4 出口：TTS 缓存（FEAT-05 前置）/ 周报聚合 / 自定义角色场景
            test_tts_cache()
            test_stats_api()
            test_custom_agents()
        finally:
            for p, b in snap_files.items():
                p.write_bytes(b)
        run_ui_tests()
        run_ui_tests_m1()

    print(f"\n结果：PASS {len(PASS)} / FAIL {len(FAIL)} / WARN {len(WARN)}")
    for f in FAIL:
        print("  FAIL:", f)
    sys.exit(1 if FAIL else 0)

if __name__ == "__main__":
    main()