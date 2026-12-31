# -*- coding: utf-8 -*-
"""FIX-01 Step B：ASR/评分参数校准（母语 TTS 自读自评）。

流程：courses.json 每课 sentences + listening.json 全部句子（≥120 句）
  × 模型库里 3 个 piper 音色 → /api/tts/speak 合成 wav → /api/score 评分
  → 汇总 exact_rate / avg_score / below_85_rate / 最差 20 句
  → 写 tools/shots/score_calibration/latest.json + report.md

阈值（文档 4.x 硬门槛，未达标则保持 advisory=true，不得上线确定性发音等级）：
  - 母语 TTS exact_rate >= 98%
  - score < 90 的比例 <= 1%
  - 任一课程核心句不得在 3 个音色中均低于 85

用法：
  runtime\\python\\python.exe tools\\score_calibration.py [--base-url URL] [--token T] [--limit N] [--strict]
  环境变量覆盖：ST_BASE_URL / ST_TOKEN / ST_UID（与 verify_round2.py 同口径）。
  --strict 时阈值未达标退出码非 0（CI 门禁用）；默认总是产出报告并退出 0。
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "tools" / "shots" / "score_calibration"
VOICES = ["en_US-lessac-medium", "en_GB-alan-medium", "en_US-amy-medium"]

# 阈值（文档硬门槛）
EXACT_RATE_MIN = 0.98
BELOW_90_MAX = 0.01


def http_json(url, payload=None, timeout=120):
    req = urllib.request.Request(url, method="POST" if payload is not None else "GET")
    req.add_header("Content-Type", "application/json")
    tok = os.environ.get("ST_TOKEN") or ""
    if tok:
        req.add_header("X-User-Token", tok)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    try:
        with urllib.request.urlopen(req, data, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"_http": e.code, "_error": e.read().decode("utf-8", "replace")[:200]}


def build_corpus(data_dir):
    """返回 [(target, tag)]：listening 全句 + 每课课时句（tag 标记课程归属）。"""
    out, seen = [], set()
    listening = json.loads((data_dir / "listening.json").read_text(encoding="utf-8"))
    for it in listening.get("items", []):
        s = (it.get("en") or "").strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append((s, f"listening/{it.get('id')}"))
    courses = json.loads((data_dir / "courses.json").read_text(encoding="utf-8"))
    cs = courses.get("courses", courses if isinstance(courses, list) else [])
    for ci, c in enumerate(cs):
        for li, l in enumerate(c.get("lessons", [])):
            for si, s in enumerate(l.get("sentences", [])):
                s = str(s).strip()
                if s and s.lower() not in seen:
                    seen.add(s.lower())
                    out.append((s, f"course{ci}/lesson{li}"))
    return out


def calibrate(base_url, voices, corpus, limit=None):
    rows = []
    if limit:
        corpus = corpus[:limit]
    n = len(corpus) * len(voices)
    i = 0
    for text, tag in corpus:
        for voice in voices:
            i += 1
            print(f"[{i}/{n}] {voice} :: {text[:50]}", flush=True)
            # TTS 返回的是 wav 二进制（不是 JSON），直接取字节
            req = urllib.request.Request(base_url + "/api/tts/speak",
                                         data=json.dumps({"text": text, "voice": voice,
                                                          "endpoint": "local"}).encode())
            req.add_header("Content-Type", "application/json")
            tok = os.environ.get("ST_TOKEN") or ""
            if tok:
                req.add_header("X-User-Token", tok)
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    wav = r.read()
            except Exception as e:
                rows.append({"text": text, "tag": tag, "voice": voice,
                             "error": f"tts: {e}", "score": None})
                continue
            sc = http_json(base_url + "/api/score",
                           {"target": text, "audio": base64.b64encode(wav).decode(),
                            "format": "wav"})
            if "_http" in sc:
                rows.append({"text": text, "tag": tag, "voice": voice,
                             "error": f"score {_http_str(sc)}", "score": None})
            else:
                rows.append({"text": text, "tag": tag, "voice": voice,
                             "score": sc.get("score"), "exact": sc.get("exact"),
                             "confidence": sc.get("confidence"),
                             "advisory": sc.get("advisory"),
                             "transcript": sc.get("transcript", "")})
            time.sleep(0.05)
    return rows


def _http_str(d):
    return f"{d.get('_http')} {d.get('_error', '')[:80]}"


def report(rows, voices):
    scored = [r for r in rows if r.get("score") is not None]
    errs = [r for r in rows if r.get("score") is None]
    n = len(scored)
    exact = sum(1 for r in scored if r.get("exact"))
    avg = sum(r["score"] for r in scored) / n if n else 0
    below85 = sum(1 for r in scored if r["score"] < 85)
    below90 = sum(1 for r in scored if r["score"] < 90)
    exact_rate = exact / n if n else 0
    b85 = below85 / n if n else 0
    b90 = below90 / n if n else 0
    worst = sorted(scored, key=lambda r: r["score"])[:20]
    # 课程核心句：同一句在全部音色中都 <85 → 违规
    by_text = {}
    for r in scored:
        by_text.setdefault(r["text"], []).append(r["score"])
    core_fail = [t for t, ss in by_text.items()
                 if len(ss) == len(voices) and all(s < 85 for s in ss)]
    return {
        "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n_scored": n, "n_errors": len(errs), "voices": voices,
        "exact_rate": round(exact_rate, 4), "avg_score": round(avg, 1),
        "below_85_rate": round(b85, 4), "below_90_rate": round(b90, 4),
        "thresholds": {
            "exact_rate_min": EXACT_RATE_MIN, "below_90_max": BELOW_90_MAX,
            "pass_exact": exact_rate >= EXACT_RATE_MIN,
            "pass_below90": b90 <= BELOW_90_MAX,
            "pass_core": len(core_fail) == 0,
        },
        "core_fail": core_fail[:20],
        "worst20": [{"text": r["text"], "voice": r["voice"], "score": r["score"],
                     "transcript": r.get("transcript", "")} for r in worst],
        "errors": errs[:20],
    }


def write_md(rep):
    t = rep["thresholds"]
    verdict = "达标" if (t["pass_exact"] and t["pass_below90"] and t["pass_core"]) else "未达标（保持 advisory）"
    lines = [
        "# 发音评分校准报告（FIX-01 Step B）", "",
        f"- 生成时间：{rep['generatedAt']}",
        f"- 样本：{rep['n_scored']} 次评分（{rep['n_errors']} 次接口错误），音色：{', '.join(rep['voices'])}",
        f"- exact_rate = {rep['exact_rate']:.2%}（门槛 ≥ {EXACT_RATE_MIN:.0%}）→ {'PASS' if t['pass_exact'] else 'FAIL'}",
        f"- avg_score = {rep['avg_score']}",
        f"- below_85_rate = {rep['below_85_rate']:.2%}",
        f"- score<90 比例 = {rep['below_90_rate']:.2%}（门槛 ≤ {BELOW_90_MAX:.0%}）→ {'PASS' if t['pass_below90'] else 'FAIL'}",
        f"- 课程核心句 3 音色均 <85：{len(rep['core_fail'])} 句 → {'PASS' if t['pass_core'] else 'FAIL'}",
        "", f"## 结论：{verdict}", "",
        "> 未达标时：产品口径保持「转写匹配 · 建议核对」（advisory=true），不得上线确定性发音等级/排行榜。", "",
        "## 最差 20 句", "",
    ]
    for r in rep["worst20"]:
        lines.append(f"- {r['score']}% [{r['voice']}] {r['text']}")
        if r.get("transcript"):
            lines.append(f"  - 转写：{r['transcript']}")
    if rep["errors"]:
        lines += ["", "## 接口错误（前 20）", ""]
        for e in rep["errors"]:
            lines.append(f"- {e.get('error')} :: {e['text'][:60]}")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("ST_BASE_URL") or "http://127.0.0.1:8766")
    ap.add_argument("--data-dir", default=os.environ.get("ST_DATA_DIR") or str(ROOT / "data"))
    ap.add_argument("--voices", nargs="*", default=VOICES)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    corpus = build_corpus(data_dir)
    print(f"语料 {len(corpus)} 句 × {len(args.voices)} 音色 = {len(corpus) * len(args.voices)} 次评分")
    rows = calibrate(args.base_url, args.voices, corpus, args.limit)
    rep = report(rows, args.voices)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "latest.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_DIR / "report.md").write_text(write_md(rep), encoding="utf-8")
    print(f"报告已写入 {OUT_DIR / 'latest.json'} 与 report.md")
    print(f"exact_rate={rep['exact_rate']:.2%} avg={rep['avg_score']} below85={rep['below_85_rate']:.2%} below90={rep['below_90_rate']:.2%}")
    ok = rep["thresholds"]["pass_exact"] and rep["thresholds"]["pass_below90"] and rep["thresholds"]["pass_core"]
    print("达标（可考虑取消 advisory）" if ok else "未达标 → 保持 advisory=true")
    if args.strict and not ok:
        sys.exit(2)


if __name__ == "__main__":
    main()