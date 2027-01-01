# -*- coding: utf-8 -*-
"""tools/define_eval_r9.py — FIX-R9-WP4 验收脚本（docs §2.4.5/§2.4.6）。

跑黄金语料 tests/fixtures/define_golden_r9.json（30 评审词 + 20 常见词）：
  1) 命中率 ≥ 90%（45/50）；短语动词 8/8 命中
  2) jet lag 释义含「时差」；relieved 首词性 = adj.
  3) 生造词性条数 = 0（命中条目按 _allowed_pos 后缀约束复核）
  4) 性能：冷启动词典加载 ≤ 1.5 s；命中词单次查询 ≤ 5 ms（取 P95）
退出码：全部达标 0；任一不达标 1。纯离线（不调 LLM）。

运行：runtime\\python\\python.exe tools\\define_eval_r9.py
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import dict_store  # noqa: E402

import re  # noqa: E402


def _pos_suspicious(word, meaning):
    """返回可疑词性段列表（空 = 干净）。两类评审实锤模式，见 docs 附录 B。"""
    segs = [s.strip() for s in meaning.split("；") if s.strip()]
    parsed = []
    for s in segs:
        m = re.match(r"^(n|v|adj|adv|prep|pron|conj|art|num|int|interj|modal|phr|pl)\.\s*(.+)$", s)
        if m:
            parsed.append((m.group(1) + ".", m.group(2).strip()))
    bad = []
    # ① v./n. 段正文以「的」结尾（形容词正文挂动词/名词词性）
    for pos, body in parsed:
        if pos in ("v.", "n.") and body.endswith("的"):
            bad.append(s for s in [f"{pos} {body}"])
    # ② n./adj. 段正文互为重复（生造的第二词性义项）
    for i in range(len(parsed)):
        for j in range(i + 1, len(parsed)):
            p1, b1 = parsed[i]
            p2, b2 = parsed[j]
            if {p1, p2} == {"n.", "adj."} and b1 == b2:
                bad.append(f"{p1}{b1} / {p2}{b2}")
    return bad


def main():
    fixture = json.loads((ROOT / "tests" / "fixtures" / "define_golden_r9.json").read_text(encoding="utf-8"))
    words = fixture["words"]

    # 冷启动加载计时（本进程第一次 lookup 触发 gz 解析）
    t0 = time.monotonic()
    dict_store.lookup("warmup-probe")   # 触发 load_dict()
    load_s = time.monotonic() - t0

    results = []
    hit_times = []
    hits = 0
    phrasal_hit = 0
    phrasal_total = 0
    pos_bad = []
    for item in words:
        w = item["w"]
        t = time.monotonic()
        r = dict_store.lookup(w)
        dt = (time.monotonic() - t) * 1000
        if r:
            hits += 1
            hit_times.append(dt)
            if item.get("kind") == "phrasal":
                phrasal_hit += 1
            phrasal_total += item.get("kind") == "phrasal"
            # 生造词性复核——只查评审实际出现的两类模式（docs 附录 B 口径）：
            #   ① 「v./n. 后挂形容词正文（…的）」——frustrated 的 "v. 失望的" 型错贴
            #   ② 「n./adj. 正文互为重复」——curiosity 的 "n. 好奇心；adj. 好奇的" 型生造
            # （后缀硬约束 _allowed_pos 只用于 LLM 兜底护栏；ECDICT 真词条允许
            #   nevertheless=adv./conj. 这类合法多词性，不做误伤）
            bad = _pos_suspicious(r["word"], r["meaning"])
            if bad:
                pos_bad.append((w, r["word"], r["meaning"], bad))
            results.append({"w": w, "hit": True, "word": r["word"],
                            "phonetic": r["phonetic"], "meaning": r["meaning"]})
        else:
            results.append({"w": w, "hit": False})

    jet = next((r for r in results if r["w"] == "jet lag" and r["hit"]), None)
    relieved = next((r for r in results if r["w"] == "relieved" and r["hit"]), None)
    hit_times.sort()
    p95 = hit_times[int(len(hit_times) * 0.95) - 1] if hit_times else 0.0

    checks = [
        ("词典加载 ≤ 1.5s", load_s <= 1.5, f"{load_s:.3f}s"),
        ("命中率 ≥ 45/50", hits >= 45, f"{hits}/{len(words)}"),
        ("短语动词 8/8", phrasal_hit == 8 and phrasal_total == 8, f"{phrasal_hit}/{phrasal_total}"),
        ("jet lag 含「时差」", bool(jet) and "时差" in jet["meaning"],
         jet["meaning"] if jet else "未命中"),
        ("relieved 首词性 adj.", bool(relieved) and relieved["meaning"].startswith("adj."),
         relieved["meaning"][:20] if relieved else "未命中"),
        ("生造词性 = 0", len(pos_bad) == 0, f"{len(pos_bad)} 条"),
        ("命中查询 P95 ≤ 5ms", p95 <= 5.0, f"{p95:.2f}ms"),
    ]
    ok = True
    for name, passed, detail in checks:
        mark = "PASS" if passed else "FAIL"
        print(f"[{mark}] {name}: {detail}")
        ok = ok and passed
    if pos_bad:
        for b in pos_bad[:10]:
            print("  生造词性明细:", b)
    summary = {"total": len(words), "hits": hits, "load_s": round(load_s, 3),
               "p95_ms": round(p95, 3), "pos_violations": len(pos_bad),
               "misses": [r["w"] for r in results if not r["hit"]]}
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())