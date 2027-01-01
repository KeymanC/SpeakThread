# 课后小测出题规范（R9 / WP8）

来源：`docs/02_修复与新增开发文档_R9.md` §2.8.2、`docs/01_PM评审报告_R9.md` R9-P1-3。
门禁：`tools/content_truth_audit.py`（规则 `R9-QUIZ-TEMPLATE` 等）。
生成器：`tools/rewrite_quiz_r9.py`（108 课 × Q1/Q2 重写，可 `--dry-run` 复查）。

## 规则（新增/改动题目必须全部满足）

1. **题面 = 场景化任务**：中文情境（可含对方英文台词），**不得**出现
   「本课的目标句型」「下面哪句英语最合适」「这一课里，哪一句」「这一课的目标」
   等元语言（审计正则命中即 ERROR）。
2. **选项**：3 个，来自本课目标句（`sentences`），正确 1 个 + 干扰 2 个。
   干扰项必须是**地道自然但表达别的需求**的句子——不得出现
   "Give me coffee, quick now." 这类一眼假稻草人。trim 后两两不等（重复 → ERROR）。
3. **长度**：单选项 ≤ 70 字符、选项极差 ≤ 45 字符（超出 → WARN，门禁要求 0 警）。
4. **考点分布**：每课时 3 题中至少 1 题考「听懂对方话后如何回应」（交际功能，
   题面含对方台词），至少 1 题考词汇/搭配/表达选句。
5. **可追溯**：Q1、Q2 的 `answer` 指向的句子必须在本课 `sentences` 里；
   Q2 答案 ≠ Q3 答案（`QUIZ-Q2Q3`）。
6. **why**：每题建议附 `why`（≤ 40 字中文），说明为何选这句、另两句错在哪类。
7. **黄金基线**：`tests/fixtures/content_truth_r8.json` 的 `quizRechecks`
   expectKey 不得因重写丢失（重写脚本内置 `RECHECK_KEEP` 强制保留 3 课）。

## 题面模板池（生成器在用，人工出题可参照）

- 交际功能：`对话里对方说"{stim}"。这时你想表达「{zh}」，最自然的说法是？`
  / `对方问"{stim}"，你想回答「{zh}」，下面哪种说法最自然？`
- 表达选句：`在{scene}里，你想说「{zh}」，下面哪种说法最自然？`
  / `想表达「{zh}」，下面哪种说法最地道？`

## 验收

```
python tools/content_truth_audit.py        # 0 错 0 警；模板题 = 0；总题数 324
python -m pytest tests/test_quiz_content_r9.py tests/test_content_truth_r8.py -q
```
