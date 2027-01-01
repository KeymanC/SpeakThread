# -*- coding: utf-8 -*-
"""test_quiz_content_r9.py — R9 WP8（R9-P1-3）：课后小测去模板化回归。

验收线（docs/02_…_R9.md §2.8.3）：
  1) 模板题计数 = 0（元语言题面正则不命中任何题）
  2) 总题数 324 不变、每课时 3 题
  3) 审计 0 错 0 警（run_audit warnings 为空 → 选项长度/极差达标）
  4) 重写过的 Q1/Q2 附 why 且 ≤ 40 字
  5) 干扰项不是一眼假稻草人：Q1/Q2 三个选项都是本课目标句（全地道）
  6) 黄金基线 quizRechecks 的 Q2 键仍保留（与 test_content_truth_r8 双保险）

运行：runtime\\python\\python.exe -m pytest tests\\test_quiz_content_r9.py -q
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import content_truth_audit as audit  # noqa: E402

TEMPLATE_RE = audit.R9_QUIZ_TEMPLATE_RE

def _load():
    with open(os.path.join(ROOT, "data", "courses.json"), encoding="utf-8") as f:
        return json.load(f)["courses"]

def _fx():
    with open(os.path.join(ROOT, "tests", "fixtures", "content_truth_r8.json"), encoding="utf-8") as f:
        return json.load(f)


def test_no_template_questions():
    """216 道元语言模板题已全部重写：正则 0 命中。"""
    courses = _load()
    hits = [(c["id"], l["title"], q["q"][:40])
            for c in courses for l in c["lessons"]
            for q in l.get("quiz", []) if TEMPLATE_RE.search(q["q"])]
    assert not hits, f"仍有模板题 {len(hits)} 处: {hits[:3]}"


def test_total_and_shape_unchanged():
    """总题数 324、每课时 3 题、结构不变（兼容旧前端）。"""
    courses = _load()
    total = sum(len(l.get("quiz", [])) for c in courses for l in c["lessons"])
    assert total == 324, f"总题数 {total} ≠ 324"
    for c in courses:
        for l in c["lessons"]:
            if l.get("quiz"):
                assert len(l["quiz"]) == 3
                for q in l["quiz"]:
                    assert len(q["options"]) >= 3
                    assert 0 <= q["answer"] < len(q["options"])
                    assert len({o.strip() for o in q["options"]}) == len(q["options"])


def test_audit_zero_error_zero_warning():
    """门禁全量跑：0 错 0 警（含 QUIZ-LENGTH WARN 线）。"""
    code, errors, warnings = audit.run_audit(verbose=False)
    assert code == 0, f"审计失败: {errors[:5]}"
    assert not warnings, f"存在告警（选项长度/极差等）: {warnings[:5]}"


def test_new_questions_have_why():
    """重写的 Q1/Q2 都带 why，且 ≤ 40 字中文。"""
    courses = _load()
    bad = []
    for c in courses:
        for l in c["lessons"]:
            quiz = l.get("quiz") or []
            if len(quiz) == 3:
                for qi in (0, 1):
                    why = quiz[qi].get("why", "")
                    if not why or len(why) > 40:
                        bad.append((c["id"], l["title"], qi + 1, why))
    assert not bad, f"why 缺失/超长 {len(bad)} 处: {bad[:3]}"


def test_distractors_are_real_lesson_sentences():
    """干扰项不是稻草人：Q1/Q2 的 3 个选项全部取自本课 sentences（都地道）。"""
    courses = _load()
    bad = []
    for c in courses:
        for l in c["lessons"]:
            quiz = l.get("quiz") or []
            if len(quiz) == 3 and l.get("sentences"):
                for qi in (0, 1):
                    for o in quiz[qi]["options"]:
                        if o not in l["sentences"]:
                            bad.append((c["id"], l["title"], qi + 1, o[:40]))
    assert not bad, f"选项非本课目标句 {len(bad)} 处: {bad[:3]}"


def test_recheck_keys_survive_rewrite():
    """黄金基线：quizRechecks（含 3 处 Q2）答案键仍与期望一致。"""
    fx = _fx()
    courses = {c["id"]: c for c in _load()}
    for rc in fx.get("quizRechecks", []):
        l = courses[rc["courseId"]]["lessons"][rc["lessonIdx"]]
        item = l["quiz"][rc["quizIdx"]]
        assert item["options"][item["answer"]] == rc["expectKey"], \
            f"{rc['courseId']} L{rc['lessonIdx']+1} Q{rc['quizIdx']+1} 基线丢失"
