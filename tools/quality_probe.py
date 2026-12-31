# -*- coding: utf-8 -*-
r"""FEAT-R6-01 真机质量探针（v0.7.13）。

把「教对英语」从人工抽查变成可量化门禁：离线回放（tests/fixtures/llm_replay_r6）防回归，
本探针对着**在跑的真机**（backend 8766 + llama-server 8080 已加载 3B）串行打
/api/llm/grammar、/api/llm/define、/api/llm/translate 三组接口，对照
tests/fixtures/quality_probe_r6/ 里的期望（可增不可减）判定质量。

用法：
  runtime\python\python.exe tools\quality_probe.py [--base http://127.0.0.1:8766]
        [--token <user token>] [--json out.json] [--assert] [--llm-endpoint http://127.0.0.1:8080]
        [--model qwen2.5-3b] [--backend llama.cpp] [--limit N]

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
"""
import argparse
import json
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
DATA_USERS = ROOT / "data" / "users" / "users.json"

# 硬阈值（--assert 用，见开发文档 §6.3 第 7 步）
MIN_TRANSLATE_OK = 29  # 30 句里至少 29 句通过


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


def run(args):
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

    # 缓存一致性抽查（UI 的「来源：缓存」标识由前端 node 测试覆盖；这里验证二次查询结果一致）
    code1, r1 = post(args.base, "/api/llm/define", {"word": "coffee", **llm}, token, timeout=60)
    code2, r2 = post(args.base, "/api/llm/define", {"word": "coffee", **llm}, token, timeout=60)
    cache_ok = (code2 == 200 and (r1.get("meaning") == r2.get("meaning")
                                  or not r1.get("found") or not r2.get("found")))
    detail.append({"set": "define", "id": "cache", "word": "coffee", "code": code2, "checks": [("两次一致", cache_ok)]})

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
    print(f"define:     wrong_meaning={m['wrong_meaning']}  error_502={m['error_502']}  "
          f"accent_word_ok={m['accent_ok']}/{m['accent_total']}  cache_source_ok={1 if cache_ok else 0}/1  "
          f"(found={m['found']}/{m['define_total']})")
    print(f"translate:  ok={m['ok']}/{m['translate_total']}  must_violations={m['must_violations']}  glossary_hits={m['glossary_hits']}")

    if args.json:
        Path(args.json).write_text(json.dumps({"summary": m, "detail": detail}, ensure_ascii=False, indent=1),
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
        if not cache_ok: fails.append("define.cache_source_ok=0/1")
        if m["ok"] < MIN_TRANSLATE_OK: fails.append(f"translate.ok={m['ok']}/{m['translate_total']}（< {MIN_TRANSLATE_OK}）")
        if m["must_violations"]: fails.append(f"translate.must_violations={m['must_violations']}")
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
    ap.add_argument("--limit", type=int, default=0, help="每组最多跑 N 条（冒烟用）")
    args = ap.parse_args()
    sys.exit(run(args))


if __name__ == "__main__":
    main()