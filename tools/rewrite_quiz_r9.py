# -*- coding: utf-8 -*-
"""rewrite_quiz_r9.py — R9 WP8：课后小测去模板化（一次性生成器，可重跑）。

背景（docs/01_PM评审报告_R9.md R9-P1-3 / docs/02_…_R9.md §WP8）：
19 门课 / 108 课时 / 324 题，其中 216 题为模板元语言题
（「哪一句是本课的目标句型？」「下面哪句英语最合适？」）。本脚本把每课时
的 Q1、Q2 重写为「用语言做事」的情景题，Q3（真情景题）保持不动。

出题规范（与 02_修复与新增开发文档_R9.md §2.8.2 一致）：
- 题面 = 场景化任务（中文情境），不出现「本课/目标句型/下面哪句英语最合适」等元语言；
- 3 个选项都取自本课目标句（全部地道自然），正确 1 个 + 干扰 2 个——干扰项
  是「地道但表达别的需求」的句子，天然避免一眼假稻草人，且长度接近（极差小）；
- Q1 侧重交际功能：对方说了一句（取自本课对话），此时你想表达某意思该怎么说；
- Q2 侧重表达选句：直接给出中文意图，选最自然的说法；
- 每题补 why（≤40 字中文）；答案下标可追溯（answer ∈ sentences）；
- Q2 答案 ≠ Q3 答案（沿用 R8 QUIZ-Q2Q3 约束）；
- 黄金基线 quizRechecks（content_truth_r8.json）里指向 Q2 的 3 个 expectKey
  在重写时强制保留（RECHECK_KEEP），基线不用改。

用法：
  python tools/rewrite_quiz_r9.py            # 重写 data/courses.json（自动备份）
  python tools/rewrite_quiz_r9.py --dry-run  # 只打印统计，不落盘
退出码：0 = 成功；1 = 校验失败（未落盘）。
"""
from __future__ import annotations
import argparse, json, os, random, re, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data", "courses.json")
FIXTURE = os.path.join(ROOT, "tests", "fixtures", "content_truth_r8.json")

TEMPLATE_RE = re.compile(r"(本课的目标句型|下面哪句英语最合适|这一课里，哪一句|这一课的目标)")
MAX_OPTION_LEN = 70   # 审计 WARN 线
MAX_SPREAD = 45       # 选项极差 WARN 线

# 黄金基线：这三课的 Q2 答案必须保留（quizRechecks expectKey）
RECHECK_KEEP = {("hotel", 0), ("dining", 3), ("dining", 0)}

Q1_PATTERNS = [
    "对话里对方说“{stim}”。这时你想表达「{zh}」，最自然的说法是？",
    "对方问“{stim}”，你想回答「{zh}」，下面哪种说法最自然？",
    "在{scene}里，对方说“{stim}”。你想表达「{zh}」，哪种说法最地道？",
    "在{scene}里，你想表达「{zh}」，最自然的说法是？",
]
Q2_PATTERNS = [
    "在{scene}里，你想说「{zh}」，下面哪种说法最自然？",
    "你想用英语表达「{zh}」，哪种说法最符合英语习惯？",
    "想表达「{zh}」，下面哪种说法最地道？",
]
WHY_Q1 = "表达「{short_zh}」用这句最自然；另两句地道但场景不符。"
WHY_Q2 = "「{short_zh}」用这句最自然；另两句地道但不合题意。"


def _scene(c):
    return re.sub(r"^\S+\s+", "", c.get("scene") or "")


def _short_zh(zh, n=12):
    zh = zh.rstrip("。？！")
    return zh if len(zh) <= n else zh[:n] + "…"


def _build_lesson(c, l, li, fx_keep):
    """返回 (new_q1, new_q2, stats)；不改原对象。"""
    sents = l["sentences"]
    zh = l.get("sentences_zh") or []
    assert len(sents) == len(zh), f"sentences/sentences_zh 不齐: {c['id']} L{li+1}"
    q3 = l["quiz"][2]
    q3key = q3["options"][q3["answer"]]

    # 候选答案：排除 Q3 答案，长度可控
    cand = [i for i, s in enumerate(sents) if s != q3key and len(s) <= 68]
    rng = random.Random(f"{c['id']}|{li}")
    a1 = rng.choice(cand)
    rest = [i for i in cand if i != a1]
    if fx_keep:
        a2 = next(i for i, s in enumerate(sents) if s == fx_keep)
        assert a2 != a1, f"RECHECK_KEEP 与 Q1 答案冲突: {c['id']} L{li+1}"
    else:
        a2 = rng.choice(rest)

    # 干扰项：其余目标句（含 Q3 答案句也允许做干扰——都地道、语义不同）
    pool = [i for i in range(len(sents)) if i not in (a1, a2)]
    # 选使 3 选项极差最小的干扰对
    best = None
    for x in range(len(pool)):
        for y in range(x + 1, len(pool)):
            lens = [len(sents[a1]), len(sents[pool[x]]), len(sents[pool[y]])]
            spread = max(lens) - min(lens)
            if best is None or spread < best[0]:
                best = (spread, pool[x], pool[y])
    _, d1, d2 = best

    def mk(opts_idx, answer_idx, pattern, fmt_kw, why_tpl, qi):
        opts = [sents[i] for i in opts_idx]
        rng2 = random.Random(f"{c['id']}|{li}|{qi}|opts")
        order = list(range(3))
        rng2.shuffle(order)
        opts_s = [sents[opts_idx[o]] for o in order]
        ans_pos = order.index(0)  # opts_idx[0] 是正确项
        return {
            "q": pattern.format(**fmt_kw),
            "options": opts_s,
            "answer": ans_pos,
            "why": why_tpl.format(short_zh=_short_zh(zh[answer_idx])),
        }

    # Q1 素材：本课问句做「对方说的话」（排除 Q1 答案自身）
    stimuli = [i for i in range(len(sents))
               if sents[i].rstrip().endswith("?") and i != a1]
    stim_kw = {}
    if stimuli:
        stim = rng.choice(stimuli)
        stim_kw = {"stim": sents[stim]}
        pat1 = rng.choice(Q1_PATTERNS)
        if "{stim}" not in pat1:  # 无问句素材时用表达型题面
            pat1 = "你想表达「{zh}」，下面哪种说法最自然？"
            stim_kw = {}
    else:
        pat1 = rng.choice(["在{scene}里，你想表达「{zh}」，最自然的说法是？",
                           "你想表达「{zh}」，下面哪种说法最自然？"])

    z1 = zh[a1].rstrip("。")
    z2 = zh[a2].rstrip("。")
    q1 = mk([a1, d1, d2], a1, pat1,
            {"scene": _scene(c), **stim_kw, "zh": z1}, WHY_Q1, 0)
    q2 = mk([a2, d1 if d1 != a2 else d2, d2 if d2 != a2 else d1], a2,
            rng.choice(Q2_PATTERNS), {"scene": _scene(c), "zh": z2}, WHY_Q2, 1)

    # 自检
    for item, key in ((q1, sents[a1]), (q2, sents[a2])):
        assert item["options"][item["answer"]] == key
        assert not TEMPLATE_RE.search(item["q"])
        assert len(item["options"]) == 3
        assert len(set(item["options"])) == 3
        assert max(len(o) for o in item["options"]) <= MAX_OPTION_LEN, item
        assert max(len(o) for o in item["options"]) - min(len(o) for o in item["options"]) <= MAX_SPREAD, item
        assert len(item["why"]) <= 40, item["why"]
    assert q2["options"][q2["answer"]] != q3key
    return q1, q2


def run(dry=False):
    data = json.load(open(DATA, encoding="utf-8"))
    fx = json.load(open(FIXTURE, encoding="utf-8"))
    keep = {(rc["courseId"], rc["lessonIdx"]): rc["expectKey"]
            for rc in fx.get("quizRechecks", []) if rc["quizIdx"] == 1}

    changed = 0
    for c in data["courses"]:
        for li, l in enumerate(c["lessons"]):
            if not l.get("quiz"):
                continue
            q1, q2 = _build_lesson(c, l, li, keep.get((c["id"], li)))
            if (l["quiz"][0]["q"] != q1["q"]) or (l["quiz"][1]["q"] != q2["q"]):
                l["quiz"][0], l["quiz"][1] = q1, q2
                changed += 1

    if dry:
        print(f"[dry-run] 将重写 {changed} 题（模板题 + 答案变动）")
        return 0

    backup = os.path.join(ROOT, "..", "courses_backup_r8.json")
    if not os.path.exists(backup):  # 保留最早的 R8 备份，重跑不覆盖
        shutil.copyfile(DATA, backup)
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"✅ 重写 {changed} 题；备份 → {backup}")
    return 0


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    return run(dry=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
