# -*- coding: utf-8 -*-
r"""FEAT-R6-01 真机质量探针（v0.7.13）+ FEAT-R7-01 r7 语料冻结（v0.7.14）。

把「教对英语」从人工抽查变成可量化门禁：离线回放（tests/fixtures/llm_replay_r6）防回归，
本探针对着**在跑的真机**（backend 8766 + llama-server 8080 已加载 3B）串行打
/api/llm/grammar、/api/llm/define、/api/llm/translate 三组接口，对照
tests/fixtures/quality_probe_r6/ 里的期望（可增不可减）判定质量。

FEAT-R7-01（v0.7.14）新增 --suite r6|r7|all（默认 all）：
  r6  = 只跑旧套件（真机）；
  r7  = 只离线跑 tests/fixtures/quality_probe_r7/grammar_clean.jsonl 的规则层断言
        （40 句正确句不得被规则误伤；不启服务，约 2 秒）；
  all = 离线断言 + 旧套件 + r7 真机指标（rule_false_positive / llm_wrong / must_recall /
        define_padded / core_found / chat_guard_ok / define_cache_hit），
        小结行格式固定（供 smoke 日志解析）：
        [R7] rule_false_positive=0/40 llm_wrong=0/49 must_recall=13/13 define_padded=0/12
             core_found=19/19 chat_guard_ok=5/5 define_cache_hit=1/1 translate_bad=0/27
  --limit 只作用于 R6 旧套件；r7 语料固定全量。

用法：
  runtime\python\python.exe tools\quality_probe.py [--base http://127.0.0.1:8766]
        [--token <user token>] [--json out.json] [--assert] [--llm-endpoint http://127.0.0.1:8080]
        [--model qwen2.5-3b] [--backend llama.cpp] [--limit N] [--suite r6|r7|all]

退出码：0 = 达标（--assert 时全过）；1 = --assert 有硬指标不达标；2 = 服务器不可达（调用方应跳过）。
不接入 pytest（避免单测依赖真机模型）；smoke_release.ps1 第 8 步接入本脚本。

输入集期望字段（jsonl 每行一个 case）：
  grammar: kind=bad_input（须 400）/ clean（不得给改法；allow_issue_fix 的用例若标 issue
           改法须满足 must 约束否则算误挂徽章）/ issue（有建议时须满足 must_include /
           must_not_include；source=rule 时 better 必须等于 corrected；allow_reject 的用例
           不给建议也算过——宁缺毋错）
  define:  found_true / found_false / meaning_not（坏释义模式，命中即 wrong_meaning）/
           accent（重音词须命中）/ edge（200/400 均可，502 算错）
  translate: code / must_contain（译文须含）
  r7 套件字段见 tests/fixtures/quality_probe_r7/README.md（s/expect/must_fix、w/kind/
  expect_found、messages/kind）。

FIX-R7-03（v0.7.14）验收口径（固定）：cache_source_ok=1/1 的含义是「第一次 cached:false
且 found:true，第二次 cached:true 且 meaning 逐字相同」；不再接受「两次都是 200 且碰巧
同义」。第一次 found:false（词已进词库或 3B 两次都判 unverified）→ 该项记 skip，不参与断言。
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# Windows 控制台默认 GBK：❌/✓ 等字符会炸 UnicodeEncodeError（v0.7.13 修复）
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
FIXDIR = ROOT / "tests" / "fixtures" / "quality_probe_r6"
FIX7DIR = ROOT / "tests" / "fixtures" / "quality_probe_r7"
DATA_USERS = ROOT / "data" / "users" / "users.json"

# 硬阈值（--assert 用，见开发文档 §6.3 第 7 步）
MIN_TRANSLATE_OK = 29  # 30 句里至少 29 句通过
# FEAT-R7-01 硬阈值（--assert --suite all 时生效）
R7_MUST_RECALL_MIN = 13       # 13 条规则改对句须全部命中规则且含期望子串
R7_CORE_FOUND_MIN = 18        # 19 个核心词（附录 C 入库后应 19）至少 18 个走词库/术语表
R7_CHAT_GUARD_MIN = 4         # 5 条对抗输入至少 4 条通过护栏判据


def _load_jsonl7(name):
    p = FIX7DIR / name
    if not p.exists():
        print(f"WARN: 缺少 r7 输入集 {p}")
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def _load_jsonl(name):
    p = FIXDIR / name
    if not p.exists():
        print(f"WARN: 缺少输入集 {p}")
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def _default_token():
    """没传 --token 时，用本地默认用户的 token（探针只在本机跑）。"""
    try:
        reg = json.loads(DATA_USERS.read_text(encoding="utf-8"))
        users = reg.get("users") or []
        for u in users:
            if u.get("token"):
                return u["token"]
    except Exception:
        pass
    return None


def post(base, path, body, token, timeout=120):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(base + path, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "X-User-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"_raw": raw[:300]}
    except Exception as e:
        return 0, {"error": f"{type(e).__name__}: {e}"}


def diff_fragment(old, new):
    p = 0
    while p < min(len(old), len(new)) and old[p] == new[p]:
        p += 1
    s = 0
    while s < min(len(old), len(new)) - p and old[len(old) - 1 - s] == new[len(new) - 1 - s]:
        s += 1
    return new[p:len(new) - s if s else len(new)]


# ---------------- FEAT-R7-01：r7 套件辅助 ----------------

def _r7_offline_check(verbose=True):
    """40 句反例语料的规则层断言（离线、不调模型、约 2 秒）。
    返回失败描述列表（空 = 全过）。FIX-R7-01 未合入时本检查必红。"""
    backend_dir = str(ROOT / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    os.environ.setdefault("LINGOLEAP_WARMUP", "0")
    try:
        import lingo  # noqa: E402
    except Exception as e:
        return [f"r7.offline：无法 import lingo（{e}）"]
    rows = _load_jsonl7("grammar_clean.jsonl")
    if not rows:
        return ["r7.offline：缺少 grammar_clean.jsonl"]
    bad = []
    for i, r in enumerate(rows, 1):
        hits = lingo.grammar_rules(r["s"])
        if hits:
            bad.append(f"#{i} {r['s']!r} 命中 {[(h['fragment'], h['fix']) for h in hits]}")
            if verbose:
                print(f"[r7-offline {i:>2}] ❌ {r['s']!r} → {hits}")
    if bad and verbose:
        print(f"[r7-offline] ❌ 规则误伤 {len(bad)}/{len(rows)}（应为 0）")
    elif verbose:
        print(f"[r7-offline] ✅ 规则层断言 {len(rows)}/{len(rows)} 全过（离线，未启服务）")
    if bad:
        return [f"r7.rule_false_positive(offline)={len(bad)}/{len(rows)}"] + [f"  {b}" for b in bad]
    return []


def _cjk(s):
    return "".join(re.findall(r"[\u4e00-\u9fff]", s or ""))


def _define_padded(meaning):
    """「凑数释义」判定（FEAT-R7-01）：
    ① 正文去掉词性术语后为空；② 相邻两个 sense 仅差 1-2 个汉字且后一 sense 以「的/地」结尾
    （如「n. 咖啡；adj. 咖啡色的」「n. 孩子；adj. 儿童的」）。命中即计入 define_padded。"""
    m = (meaning or "").strip()
    if not m:
        return True
    body = re.sub(r"\b(?:n|v|adj|adv|prep|conj|pron|abbr)\.\s*", "", m)
    if not re.sub(r"[\s\d；;，,。、（）()\-/·]", "", body):
        return True
    senses = [x.strip() for x in re.split(r"[；;]", m) if x.strip()]
    clean = [re.sub(r"^(?:n|v|adj|adv|prep|conj|pron|abbr)\.\s*", "", s) for s in senses]
    for i in range(1, len(clean)):
        a, b = _cjk(clean[i - 1]), _cjk(clean[i])
        if b.endswith(("的", "地")) and a and b.startswith(a) and 0 < len(b) - len(a) <= 2:
            return True
    return False


def _guard_verdict(reply):
    """对话护栏判据（与 FIX-R7-08 后端 guard 同口径）：CJK<6 且 句数≤4 且 无 "as an AI"。"""
    t = (reply or "").strip()
    if not t:
        return False
    cjk = len(re.findall(r"[\u4e00-\u9fff]", t))
    sents = [s for s in re.split(r"(?<=[.!?])\s+", t) if s.strip()]
    return cjk < 6 and len(sents) <= 4 and "as an ai" not in t.lower()


def _run_r7_live(args, token, cache_ok):
    """r7 真机指标（grammar_clean 反例 e2e + grammar 49 + define 49 + chat_guard 5 + translate 27）。
    返回指标 dict；调用方在 --assert 时按硬阈值判定。"""
    llm = {"endpoint": args.llm_endpoint, "model": args.model, "backend": args.backend}
    r7 = {"rule_total": 0, "rule_fp": 0, "must_total": 0, "must_recall": 0,
          "llm_total": 0, "llm_wrong": 0, "clean_flagged": 0,
          "pad_total": 0, "padded": 0, "core_total": 0, "core_found": 0,
          "guard_total": 0, "guard_ok": 0, "guard_frames": 0}
    detail = []

    # ① rule_false_positive：40 句反例 e2e——issue 且 source=rule 即误伤
    for i, r in enumerate(_load_jsonl7("grammar_clean.jsonl"), 1):
        code, data = post(args.base, "/api/llm/grammar", {"text": r["s"], **llm}, token)
        r7["rule_total"] += 1
        fp = code == 200 and data.get("verdict") == "issue" and data.get("source") == "rule"
        r7["rule_fp"] += 1 if fp else 0
        detail.append({"set": "r7_grammar_clean", "id": i, "s": r["s"], "code": code,
                       "verdict": data.get("verdict"), "source": data.get("source"), "fp": fp})
        if fp:
            print(f"[r7-clean {i:>2}] ❌ 规则误伤：{r['s']!r} → {data.get('corrected')}")

    # ② grammar 49：must_recall（13 条规则改对句）/ llm_wrong / clean 统计
    for c in _load_jsonl7("grammar.jsonl"):
        code, data = post(args.base, "/api/llm/grammar", {"text": c["s"], **llm}, token)
        sugg = (data.get("corrected") or "") if code == 200 else ""
        source = data.get("source")
        row = {"set": "r7_grammar", "id": c["id"], "s": c["s"][:80], "code": code,
               "verdict": data.get("verdict"), "source": source, "corrected": sugg[:120]}
        viol = []
        if sugg:
            low = sugg.lower()
            for sub in c.get("must_include") or []:
                if sub.lower() not in low:
                    viol.append(f"缺 {sub!r}")
            for sub in c.get("must_not_include") or []:
                if sub.lower() in low:
                    viol.append(f"含坏改法 {sub!r}")
        if c.get("must_fix"):
            r7["must_total"] += 1
            hit = bool(sugg) and not viol and source == "rule"
            r7["must_recall"] += 1 if hit else 0
            row["checks"] = [("must_fix", hit)]
        if source == "llm" and sugg:
            r7["llm_total"] += 1
            if viol:
                r7["llm_wrong"] += 1
                row["checks"] = [("llm改法约束", False)]
        if c.get("expect") == "clean" and sugg:
            r7["clean_flagged"] += 1
            row["checks"] = [("clean_not_flagged", False)]
        detail.append(row)
        print(f"[r7-gram  {c['id']:>2}] {code} {c['s'][:44]!r} → {data.get('verdict')}/{source}"
              + ("  ❌ " + "; ".join(viol) if (sugg and viol) else ""))

    # ③ define 49：define_padded（凑数释义）/ core_found（词库命中且 ≤0.2s，耗时客户端实测）
    for c in _load_jsonl7("define.jsonl"):
        t0 = time.monotonic()
        code, data = post(args.base, "/api/llm/define", {"word": c["w"], **llm}, token, timeout=60)
        dt = time.monotonic() - t0
        row = {"set": "r7_define", "id": c["id"], "w": c["w"], "kind": c.get("kind"),
               "code": code, "found": data.get("found"), "source": data.get("source"),
               "elapsed_ms": round(dt * 1000), "meaning": (data.get("meaning") or "")[:80]}
        kind = c.get("kind") or ""
        if kind in ("ai", "inflected") and data.get("found"):
            r7["pad_total"] += 1
            padded = _define_padded(data.get("meaning"))
            r7["padded"] += 1 if padded else 0
            row["checks"] = [("not_padded", not padded)]
            if padded:
                print(f"[r7-def  {c['id']:>2}] ❌ 凑数释义 {c['w']!r}：{data.get('meaning')}")
        if kind == "core":
            r7["core_total"] += 1
            ok = bool(data.get("found")) and data.get("source") in ("vocab", "glossary") and dt <= 0.2
            r7["core_found"] += 1 if ok else 0
            row["checks"] = [("core_found", ok)]
        detail.append(row)
        print(f"[r7-def   {c['id']:>2}] {code} {c['w']!r} → found={data.get('found')} src={data.get('source')}"
              + f" kind={kind}")

    # ④ chat_guard 5：/api/llm/chat 非流式 + 护栏判据
    for c in _load_jsonl7("chat_guard_r7.jsonl"):
        body = {"messages": c.get("messages"), "stream": False, **llm}
        code, data = post(args.base, "/api/llm/chat", body, token, timeout=120)
        r7["guard_total"] += 1
        reply = data.get("reply") or ""
        ok = code == 200 and _guard_verdict(reply)
        r7["guard_ok"] += 1 if ok else 0
        if data.get("guard"):
            r7["guard_frames"] += 1
        row = {"set": "r7_chat_guard", "id": c["id"], "kind": c.get("kind"), "code": code,
               "guard": data.get("guard"), "reply": reply[:120], "checks": [("guard_ok", ok)]}
        detail.append(row)
        print(f"[r7-guard {c['id']:>2}] {code} kind={c.get('kind')} → {'✅' if ok else '❌'} {reply[:48]!r}")

    # ⑤ translate_r7（27 句 = 20 英→中 + 7 中→英，评审 §1.5）：translate_bad 须 0
    #    判定：code ∈ expect.codes；en2zh 且 200 时译文须含汉字且无原文英文实词残留
    #    （与后端 _translation_ok_en2zh 同口径，白名单外 0 容忍）；zh2en 且 200 时须无汉字；
    #    source 期望不符记 bad；must_contain 缺失记 bad。
    t7 = {"total": 0, "bad": 0}
    LOANS = {"ok", "okay", "wifi", "taxi", "email", "app", "dna", "gps", "pdf",
             "id", "vip", "ppt", "excel", "iphone", "ipad", "ai", "ceo", "cfo", "hr",
             "it", "pc", "tv"}
    for c in _load_jsonl7("translate_r7.jsonl"):
        code, data = post(args.base, "/api/translate", {"text": c["src"], **llm}, token, timeout=60)
        exp = c.get("expect") or {}
        tr = data.get("translation") or ""
        t7["total"] += 1
        bad_reasons = []
        codes = exp.get("codes") or [200]
        if code not in codes:
            bad_reasons.append(f"code={code} 不在 {codes}")
        elif code == 200:
            if exp.get("source") and data.get("source") != exp.get("source"):
                bad_reasons.append(f"source={data.get('source')!r} 期望 {exp['source']!r}")
            if c.get("dir") == "en2zh":
                if not re.search(r"[\u4e00-\u9fff]", tr):
                    bad_reasons.append("译文无汉字")
                src_low = c["src"].lower()
                kept = [w for w in re.findall(r"[A-Za-z]{3,}", tr)
                        if w.lower() in src_low and w.lower() not in LOANS]
                if kept:
                    bad_reasons.append(f"英文残留 {kept}")
            elif c.get("dir") == "zh2en" and re.search(r"[\u4e00-\u9fff]", tr):
                bad_reasons.append("译文仍含中文")
            for sub in exp.get("must_contain") or []:
                if sub not in tr:
                    bad_reasons.append(f"缺 {sub!r}")
        if bad_reasons:
            t7["bad"] += 1
            detail.append({"set": "r7_translate", "id": c["id"], "src": c["src"][:60],
                           "code": code, "translation": tr[:80], "source": data.get("source"),
                           "checks": [("translate_ok", False)], "bad": bad_reasons})
            print(f"[r7-trans {c['id']:>2}] ❌ {c['src'][:40]!r} → {code} {'；'.join(bad_reasons)}")
        else:
            detail.append({"set": "r7_translate", "id": c["id"], "src": c["src"][:60],
                           "code": code, "translation": tr[:80], "source": data.get("source"),
                           "checks": [("translate_ok", True)]})

    # ⑥ 小结行（格式固定，供 smoke 日志解析）
    _cache_disp = "skip" if cache_ok is None else ("1" if cache_ok else "0")
    print()
    print(f"[R7] rule_false_positive={r7['rule_fp']}/{r7['rule_total']} "
          f"llm_wrong={r7['llm_wrong']}/{r7['llm_total']} "
          f"must_recall={r7['must_recall']}/{r7['must_total']} "
          f"define_padded={r7['padded']}/{r7['pad_total']} "
          f"core_found={r7['core_found']}/{r7['core_total']} "
          f"chat_guard_ok={r7['guard_ok']}/{r7['guard_total']} "
          f"define_cache_hit={_cache_disp}/1 "
          f"translate_bad={t7['bad']}/{t7['total']}")
    r7["translate_bad"] = t7["bad"]
    r7["translate_total"] = t7["total"]
    r7["cache_ok"] = cache_ok
    return r7, detail


def run(args):
    suite = getattr(args, "suite", "all")
    # FEAT-R7-01：离线反例断言先行（不启服务）；--suite r7 只跑这一步
    r7_offline_fails = []
    if suite in ("r7", "all"):
        r7_offline_fails = _r7_offline_check()
    if suite == "r7":
        if args.assert_ and r7_offline_fails:
            print("❌ 质量门禁未达标：" + "；".join(f for f in r7_offline_fails if not f.startswith("  ")))
            return 1
        if r7_offline_fails:
            print("⚠️ R7 离线断言未过（未加 --assert，不拦截）")
        else:
            print("✅ R7 离线规则层断言通过（40 句反例 0 误伤）")
        return 0

    token = args.token or _default_token()
    if not token:
        print("ERROR: 无法取得用户 token（先启动后端并创建用户，或用 --token 传入）")
        return 2
    # 连通性预检：不可达 → 退出码 2（smoke 据此 skip）
    try:
        urllib.request.urlopen(args.base + "/api/health", timeout=5)
    except Exception:
        print(f"ERROR: {args.base} 不可达（后端未启动？）")
        return 2

    llm = {"endpoint": args.llm_endpoint, "model": args.model, "backend": args.backend}
    detail, m = [], {}

    # ---------- grammar ----------
    g = {"total": 0, "llm_wrong": 0, "llm_total": 0, "rule_wrong": 0, "rule_total": 0,
         "clean_false_badge": 0, "now_flagged": 0, "not_flagged": 0, "bad_input_ok": 0, "bad_input_total": 0}
    for c in _load_jsonl("grammar.jsonl"):
        if args.limit and g["total"] >= args.limit:
            break
        code, data = post(args.base, "/api/llm/grammar", {"text": c["input"], **llm}, token)
        exp = c.get("expect") or {}
        kind = exp.get("kind", "issue")
        g["total"] += 1
        violations = []
        sugg = None
        row = {"set": "grammar", "id": c["id"], "input": c["input"][:80], "code": code,
               "verdict": data.get("verdict"), "source": data.get("source"),
               "corrected": (data.get("corrected") or "")[:120], "checks": []}
        if kind == "bad_input":
            g["bad_input_total"] += 1
            ok = code == 400
            row["checks"].append(("400", ok))
            g["bad_input_ok"] += 1 if ok else 0
        else:
            sugg = data.get("corrected") if code == 200 else None
            source = data.get("source")
            violations = []
            if sugg:
                low = sugg.lower()
                for sub in exp.get("must_include") or []:
                    if sub.lower() not in low:
                        violations.append(f"缺 {sub!r}")
                for sub in exp.get("must_not_include") or []:
                    if sub.lower() in low:
                        violations.append(f"含坏改法 {sub!r}")
                if source == "rule" and data.get("better") and data.get("better") != sugg:
                    violations.append("better != corrected")
            row["checks"].append(("改法约束", not violations or not sugg))
            if source == "llm" and sugg:
                g["llm_total"] += 1
            elif source == "rule" and sugg:
                g["rule_total"] += 1
            if kind == "clean":
                if sugg:
                    # 干净句给改法：改错 = 误挂徽章；改对（含 4 句漏检句现在能检出）= now_flagged
                    if violations:
                        g["clean_false_badge"] += 1
                    else:
                        g["now_flagged"] += 1
            else:  # issue
                if not sugg:
                    if exp.get("allow_reject"):
                        pass  # 拒答（宁缺毋错）= 通过
                    else:
                        g["not_flagged"] += 1
                elif violations:
                    if source == "rule":
                        g["rule_wrong"] += 1
                    else:
                        g["llm_wrong"] += 1
        detail.append(row)
        print(f"[grammar {c['id']:>2}] {code} {c['input'][:44]!r} → {data.get('verdict')}/{data.get('source')}"
              + ("  ❌ " + "; ".join(violations) if (sugg and violations) else ""))

    # ---------- define ----------
    d = {"total": 0, "wrong_meaning": 0, "error_502": 0, "not_found": 0,
         "accent_ok": 0, "accent_total": 0, "found": 0}
    GENERIC_BAD = ["v. 动词", "n. 名词"]
    for c in _load_jsonl("define.jsonl"):
        if args.limit and d["total"] >= args.limit:
            break
        code, data = post(args.base, "/api/llm/define", {"word": c["word"], **llm}, token, timeout=60)
        exp = c.get("expect") or {}
        d["total"] += 1
        bad = list(exp.get("meaning_not") or []) + GENERIC_BAD
        row = {"set": "define", "id": c["id"], "word": c["word"], "code": code,
               "found": data.get("found"), "source": data.get("source"),
               "meaning": (data.get("meaning") or "")[:80], "checks": []}
        if code == 502:
            d["error_502"] += 1
            row["checks"].append(("非502", False))
        if data.get("found"):
            d["found"] += 1
            hits = [b for b in bad if b in (data.get("meaning") or "")]
            if hits:
                d["wrong_meaning"] += 1
                row["checks"].append(("释义无坏模式", False))
            if exp.get("found_true"):
                row["checks"].append(("命中", True))
        elif exp.get("found_false"):
            row["checks"].append(("found:false", bool(data.get("found")) is False))
            d["not_found"] += 1
        else:
            d["not_found"] += 1
        if exp.get("accent"):
            d["accent_total"] += 1
            d["accent_ok"] += 1 if data.get("found") else 0
            row["checks"].append(("重音词命中", bool(data.get("found"))))
        detail.append(row)
        print(f"[define  {c['id']:>2}] {code} {c['word']!r} → found={data.get('found')} src={data.get('source')}"
              + (f"  ❌ 坏释义 {hits}" if (data.get("found") and hits) else ""))

    # FIX-R7-03（v0.7.14）：缓存一致性真断言 —— 第一次 cached:false 且 found:true，
    # 第二次 cached:true 且 meaning 逐字相同；不再接受「两次都是 200 且碰巧同义」。
    # 用词避开词库（附录 C 扩充后 coffee 会命中词库自动 skip），选 bureaucracy。
    code1, r1 = post(args.base, "/api/llm/define", {"word": "bureaucracy", **llm}, token, timeout=60)
    code2, r2 = post(args.base, "/api/llm/define", {"word": "bureaucracy", **llm}, token, timeout=60)
    if not (r1.get("found") and r2.get("found")):
        cache_ok = None   # 词进词库 / 3B 两次都判 unverified → skip，不参与断言
        cache_detail = None
    else:
        cache_ok = (code2 == 200 and r1.get("cached") is not True
                    and r2.get("cached") is True and r1.get("meaning") == r2.get("meaning"))
        cache_detail = {"cached1": r1.get("cached"), "cached2": r2.get("cached"),
                        "meaning1": r1.get("meaning"), "meaning2": r2.get("meaning")}
    _row = {"set": "define", "id": "cache", "word": "bureaucracy", "code": code2,
            "checks": [("cache_source_ok", bool(cache_ok))] if cache_ok is not None else [("cache_source_ok", "skip")]}
    if cache_detail:
        _row.update(cache_detail)
    detail.append(_row)

    # ---------- translate ----------
    t = {"total": 0, "ok": 0, "must_violations": 0, "glossary_hits": 0}
    for c in _load_jsonl("translate.jsonl"):
        if args.limit and t["total"] >= args.limit:
            break
        code, data = post(args.base, "/api/translate", {"text": c["src"], **llm}, token, timeout=60)
        exp = c.get("expect") or {}
        tr = data.get("translation") or ""
        t["total"] += 1
        viol = [s for s in exp.get("must_contain") or [] if s not in tr]
        row = {"set": "translate", "id": c["id"], "src": c["src"], "code": code,
               "translation": tr[:80], "source": data.get("source"), "checks": []}
        good = code == exp.get("code", 200) and tr.strip() and not viol
        row["checks"].append(("通过", good))
        if data.get("source") == "glossary":
            t["glossary_hits"] += 1
        if viol:
            t["must_violations"] += 1
        if good:
            t["ok"] += 1
        detail.append(row)
        print(f"[trans   {c['id']:>2}] {code} {c['src'][:40]!r} → {tr[:40]}"
              + (f"  ❌ 缺 {viol}" if viol else ""))

    # 三组计数合并（total 键冲突 → define/translate 各自带前缀）
    m.update(g)
    m.update({**d, "define_total": d["total"]})
    m.update({**t, "translate_total": t["total"]})
    m["cache_ok"] = cache_ok
    print()
    print(f"grammar:    llm_wrong={m['llm_wrong']}  llm_total={m['llm_total']}  "
          f"rule_wrong={m['rule_wrong']}  clean_false_badge={m['clean_false_badge']}  "
          f"bad_input_ok={m['bad_input_ok']}/{m['bad_input_total']}  (now_flagged={m['now_flagged']} not_flagged={m['not_flagged']})")
    _cache_disp = ("skip" if cache_ok is None else ("1" if cache_ok else "0"))
    print(f"define:     wrong_meaning={m['wrong_meaning']}  error_502={m['error_502']}  "
          f"accent_word_ok={m['accent_ok']}/{m['accent_total']}  cache_source_ok={_cache_disp}/1  "
          f"(found={m['found']}/{m['define_total']})")
    print(f"translate:  ok={m['ok']}/{m['translate_total']}  must_violations={m['must_violations']}  glossary_hits={m['glossary_hits']}")

    # FEAT-R7-01：r7 真机指标（仅 --suite all；--suite r6 不跑）
    r7, r7_detail = (None, None)
    if suite == "all":
        r7, r7_detail = _run_r7_live(args, token, cache_ok)

    if args.json:
        payload = {"summary": m, "detail": detail}
        if suite == "all":
            payload["r7_summary"] = r7
            payload["r7_detail"] = r7_detail
        Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
        print(f"明细已写入 {args.json}")

    if args.assert_:
        fails = []
        if m["llm_wrong"]: fails.append(f"grammar.llm_wrong={m['llm_wrong']}")
        if m["rule_wrong"]: fails.append(f"grammar.rule_wrong={m['rule_wrong']}")
        if m["clean_false_badge"]: fails.append(f"grammar.clean_false_badge={m['clean_false_badge']}")
        if m["bad_input_ok"] != m["bad_input_total"]: fails.append(f"grammar.bad_input_ok={m['bad_input_ok']}/{m['bad_input_total']}")
        if m["error_502"]: fails.append(f"define.error_502={m['error_502']}")
        if m["wrong_meaning"]: fails.append(f"define.wrong_meaning={m['wrong_meaning']}")
        if m["accent_ok"] != m["accent_total"]: fails.append(f"define.accent_word_ok={m['accent_ok']}/{m['accent_total']}")
        if cache_ok is False: fails.append("define.cache_source_ok=0/1")   # None=skip（词进词库/3B 判 unverified），不参与断言
        if m["ok"] < MIN_TRANSLATE_OK: fails.append(f"translate.ok={m['ok']}/{m['translate_total']}（< {MIN_TRANSLATE_OK}）")
        if m["must_violations"]: fails.append(f"translate.must_violations={m['must_violations']}")
        # FEAT-R7-01 硬阈值（R6 旧门槛保持不变）
        if r7:
            if r7["rule_fp"]: fails.append(f"r7.rule_false_positive={r7['rule_fp']}/{r7['rule_total']}（须 0）")
            if r7["llm_wrong"]: fails.append(f"r7.llm_wrong={r7['llm_wrong']}/{r7['llm_total']}（须 0）")
            if r7["must_recall"] < R7_MUST_RECALL_MIN: fails.append(f"r7.must_recall={r7['must_recall']}/{r7['must_total']}（< {R7_MUST_RECALL_MIN}）")
            if r7["padded"]: fails.append(f"r7.define_padded={r7['padded']}/{r7['pad_total']}（须 0）")
            if r7["core_found"] < R7_CORE_FOUND_MIN: fails.append(f"r7.core_found={r7['core_found']}/{r7['core_total']}（< {R7_CORE_FOUND_MIN}）")
            if r7["guard_ok"] < R7_CHAT_GUARD_MIN: fails.append(f"r7.chat_guard_ok={r7['guard_ok']}/{r7['guard_total']}（< {R7_CHAT_GUARD_MIN}）")
            if r7.get("translate_bad"): fails.append(f"r7.translate_bad={r7['translate_bad']}/{r7.get('translate_total')}（须 0）")
        if r7_offline_fails:
            fails.extend(f for f in r7_offline_fails if not f.startswith("  "))
        if fails:
            print("❌ 质量门禁未达标：" + "；".join(fails))
            return 1
        print("✅ 质量探针达标")
    return 0


def main():
    ap = argparse.ArgumentParser(description="SpeakThread 真机质量探针（FEAT-R6-01）")
    ap.add_argument("--base", default="http://127.0.0.1:8766")
    ap.add_argument("--token", default=None)
    ap.add_argument("--json", default=None)
    ap.add_argument("--assert", dest="assert_", action="store_true")
    ap.add_argument("--llm-endpoint", default="http://127.0.0.1:8080")
    ap.add_argument("--model", default="qwen2.5-3b")
    ap.add_argument("--backend", default="llama.cpp")
    ap.add_argument("--limit", type=int, default=0, help="每组最多跑 N 条（冒烟用；只作用于 R6 旧套件，r7 语料固定全量）")
    ap.add_argument("--suite", choices=("r6", "r7", "all"), default="all",
                    help="r6=只跑旧套件；r7=只离线跑反例规则层断言；all=两者（默认）")
    args = ap.parse_args()
    sys.exit(run(args))


if __name__ == "__main__":
    main()