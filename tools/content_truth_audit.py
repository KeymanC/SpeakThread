# -*- coding: utf-8 -*-
"""content_truth_audit.py — R8 内容真值门禁（WP1-B）。

按 docs/02_修复与新增开发文档.md §3.2-B 实现，断言来源：
  tests/fixtures/content_truth_r8.json（评审 P0 修复清单 + 黄金反例 + 欠账基线）

检查项：
  1. 已知错误反例（forbidden）：数据文件命中禁止值 → 失败（固定错误码）
  2. 小测结构：答案下标合法/选项不重复不空/Q1、Q2 答案可追溯到本课 sentences/
     Q2≠Q3 同答案/quizRechecks 复核项
     R9（WP8）新增：题面命中元语言模板正则 → ERROR（R9-QUIZ-TEMPLATE）；
     选项数 <3 / trim 后重复 → ERROR；选项长度 >70 或极差 >45 → WARN
  3. 音标规范：p 包裹斜杠、无英式记音（əʊ、ɒ）混入默认美音模式
  4. 发牌顺序（P1-04）：weather/cash/the/a 进入前 200，前 100 无 B2+
  5. 覆盖欠账基线（P1-01，既有缺口，只升不降）：目标句/生词课内出现数、
     问句未回答结尾数不得劣于基线；--strict-coverage 要求 100%
  6. 词库质量：cefr/freq 越界 → 失败；重复归一化词形 → 告警

用法：
  python tools/content_truth_audit.py [--data-dir DIR] [--strict-coverage] [--json]
退出码：0 = 通过；1 = 有失败项。可被 pytest 导入（run_audit / main）。
"""
from __future__ import annotations
import argparse, json, re, sys, os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

CEFR_RANK = {"A1": 0, "A2": 1, "B1": 2, "B2": 3, "C1": 4, "C2": 5}
UK_SYMBOLS = ("əʊ", "ɒ")  # 默认 TTS 为 en_US-lessac-medium，不得混入英式记音

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower())

def load_fixture(fixture_path: str) -> dict:
    with open(fixture_path, encoding="utf-8") as f:
        return json.load(f)

def _read(data_dir: str, rel: str):
    p = os.path.join(data_dir, rel.replace("data/", "", 1))
    with open(p, encoding="utf-8") as f:
        return f.read()

# ---------- 1. 已知错误反例 ----------
def check_forbidden(fx: dict, data_dir: str, errors: list):
    for item in fx.get("forbidden", []):
        rel = item["file"]
        try:
            raw = _read(data_dir, rel)
        except OSError as e:
            errors.append(f"[{item['id']}] 读不到 {rel}: {e}")
            continue
        if item["match"] in raw:
            errors.append(f"[{item['id']}] {rel} 命中禁止值「{item['match']}」——{item.get('note','')}")

# ---------- 2. 小测结构 ----------
# R9（WP8 / R9-P1-3）：元语言模板题面正则——命中即 ERROR
R9_QUIZ_TEMPLATE_RE = re.compile(r"(本课的目标句型|下面哪句英语最合适|这一课里，哪一句|这一课的目标)")
QUIZ_OPT_LEN_WARN = 70   # 单选项长度 WARN 线
QUIZ_SPREAD_WARN = 45    # 选项长度极差 WARN 线


def check_quizzes(courses: list, fx: dict, errors: list, warnings: list):
    n = 0
    for course in courses:
        cid = course["id"]
        for li, l in enumerate(course.get("lessons", [])):
            sents = l.get("sentences", [])
            quiz = l.get("quiz", [])
            n += len(quiz)
            if len(quiz) != 3:
                errors.append(f"[QUIZ-COUNT] {cid} L{li+1} 题数 {len(quiz)} ≠ 3")
                continue
            keys = []
            for qi, item in enumerate(quiz):
                opts = item.get("options", [])
                a = item.get("answer")
                q = item.get("q", "")
                if R9_QUIZ_TEMPLATE_RE.search(q):
                    errors.append(f"[R9-QUIZ-TEMPLATE] {cid} L{li+1} Q{qi+1} 题面命中元语言模板: {q[:30]}…")
                if len(opts) < 3:
                    errors.append(f"[QUIZ-MIN3] {cid} L{li+1} Q{qi+1} 选项数 {len(opts)} < 3")
                if not opts or any(not o.strip() for o in opts):
                    errors.append(f"[QUIZ-EMPTY] {cid} L{li+1} Q{qi+1} 空选项")
                if not isinstance(a, int) or not (0 <= a < len(opts)):
                    errors.append(f"[QUIZ-RANGE] {cid} L{li+1} Q{qi+1} 答案下标越界: {a!r}")
                    continue
                trimmed = [o.strip() for o in opts]
                if len(set(trimmed)) != len(trimmed):
                    errors.append(f"[QUIZ-DUP] {cid} L{li+1} Q{qi+1} 选项重复（trim 后）")
                lens = [len(o) for o in opts]
                if max(lens) > QUIZ_OPT_LEN_WARN or (max(lens) - min(lens)) > QUIZ_SPREAD_WARN:
                    warnings.append(f"[QUIZ-LENGTH] {cid} L{li+1} Q{qi+1} 选项长度 {max(lens)}/极差 {max(lens)-min(lens)}")
                if qi in (0, 1) and sents and opts[a] not in sents:
                    errors.append(f"[QUIZ-TRACE] {cid} L{li+1} Q{qi+1} 答案不在本课目标句集合: {opts[a]!r}")
                keys.append(opts[a])
            if len(keys) >= 2 and keys[1] == keys[2]:
                errors.append(f"[QUIZ-Q2Q3] {cid} L{li+1} Q2 与 Q3 同答案: {keys[1]!r}")
    # 复核项：已修题目必须仍满足期望
    cw = {c["id"]: c for c in courses}
    for rc in fx.get("quizRechecks", []):
        c = cw.get(rc["courseId"])
        if c is None:
            errors.append(f"[RECHECK] 找不到课程 {rc['courseId']}")
            continue
        l = c["lessons"][rc["lessonIdx"]]
        item = l["quiz"][rc["quizIdx"]]
        key = item["options"][item["answer"]]
        if key != rc["expectKey"]:
            errors.append(f"[RECHECK] {rc['courseId']} L{rc['lessonIdx']+1} Q{rc['quizIdx']+1} 答案键 {key!r} ≠ 期望 {rc['expectKey']!r}（{rc['rule']}）")

# ---------- 3. 音标规范 ----------
def check_ipa(vocab: list, errors: list):
    for i, e in enumerate(vocab):
        p = e.get("p", "")
        w = e.get("w", "?")
        if not p.startswith("/") or not p.endswith("/") or len(p) < 3:
            errors.append(f"[IPA-FORMAT] words[{i}]({w}) 音标非法: {p!r}")
            continue
        for sym in UK_SYMBOLS:
            if sym in p:
                errors.append(f"[IPA-UK] words[{i}]({w}) 含英式记音 {sym}（默认美音模式）: {p}")

# ---------- 4. 发牌顺序（与 js/services/srs.js dealFreshWords 同口径） ----------
def check_dealing(vocab: list, fx: dict, errors: list):
    cfg = fx.get("dealingCheck") or {}
    words = cfg.get("words", [])
    max_pos = cfg.get("maxPosition", 200)
    order = sorted(vocab, key=lambda e: (int(e.get("freq") or 9),
                                         CEFR_RANK.get(str(e.get("cefr", "")).upper(), 3)))
    pos = {e["w"].lower(): i for i, e in enumerate(order)}
    for w in words:
        p = pos.get(w.lower())
        if p is None:
            errors.append(f"[DEAL] 词库缺少 {w}")
        elif p >= max_pos:
            errors.append(f"[DEAL] {w} 发牌位置 {p+1} ≥ {max_pos}（P1-04 要求进入前 {max_pos}）")
    b2 = [e["w"] for e in order[:100] if CEFR_RANK.get(str(e.get("cefr", "")).upper(), 3) >= 3]
    if b2:
        errors.append(f"[DEAL-B2] 前 100 发牌含 B2+ 词: {b2[:10]}")

# ---------- 5. 覆盖欠账基线 ----------
def check_coverage(courses: list, fx: dict, errors: list, strict: bool):
    base = fx.get("coverageBaseline") or {}
    tot_s = hit_s = tot_w = hit_w = unans = lessons = 0
    for course in courses:
        for l in course.get("lessons", []):
            lessons += 1
            sc = _norm(l.get("script", ""))
            for s in l.get("sentences", []):
                tot_s += 1
                hit_s += _norm(s) in sc
            for w in l.get("words", []):
                tot_w += 1
                hit_w += _norm(w) in sc
            if l.get("script", "").rstrip().endswith("?"):
                unans += 1
    print(f"  覆盖报告：目标句 {hit_s}/{tot_s}（{hit_s*100//max(tot_s,1)}%）· 生词 {hit_w}/{tot_w}"
          f"（{hit_w*100//max(tot_w,1)}%）· 问句未收尾 {unans}/{lessons} 课")
    if strict:
        if hit_s < tot_s:
            errors.append(f"[COV-STRICT] 目标句覆盖 {hit_s}/{tot_s} < 100%")
        if hit_w < tot_w:
            errors.append(f"[COV-STRICT] 生词课内出现 {hit_w}/{tot_w} < 100%")
        if unans > 0:
            errors.append(f"[COV-STRICT] 存在问句未回答结尾对话 {unans} 处")
        return
    b = base.get("targetSentenceCovered")
    if b is not None and hit_s < b:
        errors.append(f"[COV-REGRESS] 目标句覆盖 {hit_s} < 基线 {b}（劣化）")
    b = base.get("vocabSlotCovered")
    if b is not None and hit_w < b:
        errors.append(f"[COV-REGRESS] 生词课内出现 {hit_w} < 基线 {b}（劣化）")
    b = base.get("unansweredEndings")
    if b is not None and unans > b:
        errors.append(f"[COV-REGRESS] 问句未收尾 {unans} > 基线 {b}（劣化）")

# ---------- 6. 词库质量 ----------
def check_vocab_meta(vocab: list, errors: list):
    valid = {"A1", "A2", "B1", "B2", "C1", "C2"}
    for i, e in enumerate(vocab):
        if str(e.get("cefr", "")).upper() not in valid:
            errors.append(f"[META-CEFR] words[{i}]({e.get('w')}) cefr 越界: {e.get('cefr')!r}")
        f = e.get("freq")
        if f is not None and not (isinstance(f, int) and 1 <= f <= 5):
            errors.append(f"[META-FREQ] words[{i}]({e.get('w')}) freq 越界: {f!r}")
    seen: dict[str, int] = {}
    dups = []
    for i, e in enumerate(vocab):
        k = _norm(e.get("w", ""))
        if k in seen:
            dups.append((e.get("w"), seen[k], i))
        else:
            seen[k] = i
    if dups:
        print(f"  告警：重复归一化词形 {len(dups)} 组（未登记别名，P2 待办）: {dups[:5]}")

def run_audit(data_dir: str = None, strict: bool = False, verbose: bool = True):
    """返回 (exit_code, errors, warnings)。data_dir=None 时用仓库 data/。"""
    data_dir = data_dir or os.path.join(ROOT, "data")
    fx_path = os.path.join(ROOT, "tests", "fixtures", "content_truth_r8.json")
    fx = load_fixture(fx_path)
    errors, warnings = [], []  # warnings：R9 起真实收集（选项长度等软告警）

    # 数据加载
    try:
        courses = json.load(open(os.path.join(data_dir, "courses.json"), encoding="utf-8"))["courses"]
        vocab = json.load(open(os.path.join(data_dir, "vocab.json"), encoding="utf-8"))["words"]
        listening = json.load(open(os.path.join(data_dir, "listening.json"), encoding="utf-8"))
    except (OSError, json.JSONDecodeError, KeyError) as e:
        return 1, [f"[LOAD] 数据加载失败: {e}"], []

    check_forbidden(fx, data_dir, errors)
    check_quizzes(courses, fx, errors, warnings)
    check_ipa(vocab, errors)
    check_dealing(vocab, fx, errors)
    check_coverage(courses, fx, errors, strict)
    check_vocab_meta(vocab, errors)

    # listening tips 与词库口径的轻量交叉检查（C-07 防回归）：
    # tip 中出现的「重音在 -X-」若指向已知错误音节模式（-LINE/-REC-/-BACK/-fect-/-B-）→ 失败
    bad_patterns = ("重音在 -LINE", "重音在 -REC-", "重音在 -BACK", "重音在 -fect-", "重音在 -B-")
    items = listening.get("items", listening if isinstance(listening, list) else [])
    for it in items:
        tip = it.get("tip", "")
        for pat in bad_patterns:
            if pat in tip:
                errors.append(f"[TIP-REGRESS] {it.get('id')} tip 含已知错误重音口径「{pat}」")

    if verbose:
        print(f"  小测 {sum(len(l.get('quiz', [])) for c in courses for l in c['lessons'])} 题 · "
              f"词条 {len(vocab)} · 课程 {len(courses)} 门")
    return (1 if errors else 0), errors, warnings

def main(argv=None) -> int:
    # Windows 控制台默认 GBK：统一 UTF-8 输出，避免中文/符号打印崩溃
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="R8 内容真值门禁")
    ap.add_argument("--data-dir", help="数据目录（默认仓库 data/）")
    ap.add_argument("--strict-coverage", action="store_true", help="覆盖欠账按 100% 硬门禁")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args(argv)
    code, errors, warnings = run_audit(args.data_dir, args.strict_coverage)
    if args.json:
        print(json.dumps({"exit": code, "errors": errors, "warnings": warnings}, ensure_ascii=False))
    else:
        print(f"错误 {len(errors)} · 告警 {len(warnings)}")
        for e in errors:
            print("  ✗", e)
        for w in warnings:
            print("  ⚠", w)
        print("✅ 内容真值审计通过" if code == 0 else "❌ 内容真值审计失败")
    return code

if __name__ == "__main__":
    sys.exit(main())