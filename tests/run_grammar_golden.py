# tests/run_grammar_golden.py — 评审BUG-03（P0-3）语法纠错 golden set 回归
# 只跑「规则层 + 合并护栏」纯函数（不依赖 LLM 在线），加载 backend/server.py 的
# grammar_rules / merge_grammar / apply_grammar_fixes / _protect_ok /
# llm_correction_reasonable / sanitize_why。
# 发布门槛（docs/02-修复与新增功能开发文档.md BUG-03）：
#   ① 误改率 = 0（正确句/保护句不得产生非空 corrected）
#   ② 已知错误句命中率 ≥ 90%
# 用法：runtime\python\python.exe tests\run_grammar_golden.py
import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 控制台 GBK 兜底

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
import server  # 顶层只有标准库 import，可安全加载

GOLDEN = Path(__file__).parent / "grammar_golden.jsonl"

def run_case(case):
    """跑一条 golden 用例，返回 (ok, 说明)。支持字段：
    input / expect_no_change / expect_issues_contain / expect_corrected /
    expect_corrected_not_contains / expect_why_not_contains / expect_sim_llm"""
    text = case["input"]
    sim = case.get("expect_sim_llm")  # 模拟 LLM 单条结果（测合并护栏 + why 清洗）
    llm_detail = [sim] if sim else []
    rule_detail = server.grammar_rules(text)
    merged = server.merge_grammar(rule_detail, llm_detail, text)
    if merged and not rule_detail:
        # 仅 LLM 条目 → 整句改写护栏（与 /api/llm/grammar 同口径）
        if not server.llm_correction_reasonable(text, server.apply_grammar_fixes(text, merged), merged):
            merged = []
    detail = merged
    corrected = server.apply_grammar_fixes(text, detail) if detail else ""
    fixes = [d.get("fix", "") for d in detail]
    whys = [d.get("why", "") for d in detail]
    errs = []
    if case.get("expect_no_change"):
        if detail:
            errs.append(f"正确句产生了 {len(detail)} 条 issue（误改）")
        if corrected and corrected != text.strip() and corrected.lower() != server.normalize_sentence(text).lower():
            errs.append(f"corrected 被改动：{corrected!r}")
    if "expect_issues_contain" in case:
        if not any(case["expect_issues_contain"] in f for f in fixes):
            errs.append(f"issues 未包含 {case['expect_issues_contain']!r}（fixes={fixes}）")
    if "expect_corrected" in case:
        if corrected != case["expect_corrected"]:
            errs.append(f"corrected 期望 {case['expect_corrected']!r} 实际 {corrected!r}")
    if "expect_corrected_not_contains" in case:
        if case["expect_corrected_not_contains"].lower() in corrected.lower():
            errs.append(f"corrected 含禁止串 {case['expect_corrected_not_contains']!r}")
    if "expect_why_not_contains" in case:
        if any(case["expect_why_not_contains"] in w for w in whys):
            errs.append(f"why 含禁止串 {case['expect_why_not_contains']!r}")
    return (not errs), "；".join(errs)

def unit_checks():
    """护栏纯函数的单元断言（golden jsonl 之外的结构性检查）。"""
    checks = []
    # ① 规则命中即保守：规则有命中时 LLM 乱改（going to→going）不得混入
    m = server.merge_grammar(
        [{"fragment": "your", "fix": "you're", "why": "x"}],
        [{"fragment": "going to", "fix": "going", "why": "y"}],
        "your going to the store")
    checks.append(("规则命中即保守", len(m) == 1 and m[0]["fix"] == "you're"))
    # ② 固定搭配保护：going to 被吞 → _protect_ok 为 False
    checks.append(("固定搭配保护", not server._protect_ok("I am going to the store", "I am going the store")))
    # ③ 整句改写护栏：重写整句 / 丢失否定词 → False
    checks.append(("整句改写护栏", not server.llm_correction_reasonable(
        "I want to buy a cheap phone for my family",
        "Shopping is essential for households seeking affordable devices", [])))
    checks.append(("否定词护栏", not server.llm_correction_reasonable(
        "He is not here", "He is here", [{"fragment": "not", "fix": "", "why": ""}])))
    # ④ why 黑名单清洗：模糊模板 → 中性表述
    w = server.sanitize_why("doesn't like it", "不需要在主语前加 s")
    checks.append(("why 清洗", "主语前加" not in w and "建议改为" in w))
    # ⑤ fragment 不在原句 → 丢弃；单字符零碎改写 → 丢弃；fix==fragment 无效改写 → 丢弃
    m2 = server.merge_grammar([], [{"fragment": "went", "fix": "went", "why": ""},
                                   {"fragment": "a", "fix": "A", "why": ""}], "I went home")
    checks.append(("LLM 护栏过滤", len(m2) == 0))
    # ⑥ STT 填充词清理（2026-12-29 扩充）：开头 um/uh 剥掉、句中内容保留
    checks.append(("STT 填充词清理",
                   server.clean_transcript("um, I want to order, uh, coffee") == "I want to order, uh, coffee"
                   and server.clean_transcript("  He  works hard ") == "He works hard"))
    return checks

def main():
    cases = [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8").splitlines() if line.strip()]
    print(f"golden set：{len(cases)} 条（要求 ≥100）")
    if len(cases) < 100:
        print("FAIL：用例数不足 100"); return 1
    fails = []
    correct_ids, wrong_ids = [], []
    wrong_hits = 0
    for i, c in enumerate(cases, 1):
        ok, why = run_case(c)
        if not ok:
            fails.append(f"#{i} {c['input']!r}：{why}")
        if c.get("expect_no_change"):
            correct_ids.append(i)
        else:
            wrong_ids.append(i)
            if ok and (c.get("expect_issues_contain") or c.get("expect_corrected")):
                wrong_hits += 1
    # 误改率：正确句用例中「产生了 issue 或改动了 corrected」的比例必须为 0
    misedit = sum(1 for i in correct_ids if not run_case(cases[i - 1])[0])
    hit = wrong_hits / max(1, len(wrong_ids))
    print(f"正确句用例 {len(correct_ids)} 条，误改 {misedit} 条（要求 0）")
    print(f"错误句用例 {len(wrong_ids)} 条，命中 {wrong_hits} 条 = {hit:.1%}（要求 ≥90%）")
    for name, ok in unit_checks():
        print(f"  单元断言 {name}：{'PASS' if ok else 'FAIL'}")
        if not ok:
            fails.append(f"单元断言 {name} 失败")
    if fails or misedit or hit < 0.9:
        print(f"FAIL（{len(fails)} 项）：")
        for f in fails[:20]:
            print("  " + f)
        return 1
    print("grammar golden：全部通过 ✅")
    return 0

if __name__ == "__main__":
    sys.exit(main())