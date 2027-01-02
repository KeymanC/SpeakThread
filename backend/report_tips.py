# -*- coding: utf-8 -*-
"""R11-WP7（v0.7.19，评审 R11-P2-02）：复盘 tips 降级口径收敛（纯函数，可单测）。

把「LLM tips → 校验 → 降级」收敛成 4 元组，保证不变量：
    tipsSource != "llm"  ⇔  degraded == True  ⇔  reason 非空枚举
旧缺陷（评审 r1 实测）：LLM 走了、validator 拒空时返回 degraded=false 且无 reason，
前端无法区分「AI 建议」与「模板兜底」。
"""

__all__ = ["finalize_report_tips", "TIPS_DEGRADE_REASONS"]

# 降级原因枚举（对外口径，前端按 reason 展示诊断）
TIPS_DEGRADE_REASONS = (
    "LLM_UNAVAILABLE",            # LLM 调用失败（超时/非 200/连接错误）
    "LLM_OUTPUT_UNPARSEABLE",     # 输出不是 JSON / 形状不对（tips 缺失或不是数组）
    "LLM_TIPS_REJECTED",          # 解析成功但校验器拒掉全部条目（含校验器自身抛错）
)


def finalize_report_tips(llm_ok, llm_obj, validate_fn):
    """返回 (tips, tipsSource, degraded, reason)。
    - llm_ok=False                         → ([], "template", True, "LLM_UNAVAILABLE")
    - llm_obj 非 dict / tips 非 list       → ([], "template", True, "LLM_OUTPUT_UNPARSEABLE")
    - validate_fn 拒空或抛错               → ([], "template", True, "LLM_TIPS_REJECTED")
    - 校验通过                             → (tips, "llm", False, None)
    绝不接受校验器之外的条目；tips 可为空列表（无素材时调用方自行走模板）。
    """
    if not llm_ok:
        return [], "template", True, "LLM_UNAVAILABLE"
    if not isinstance(llm_obj, dict):
        return [], "template", True, "LLM_OUTPUT_UNPARSEABLE"
    raw = llm_obj.get("tips")
    if not isinstance(raw, list):
        return [], "template", True, "LLM_OUTPUT_UNPARSEABLE"
    try:
        tips = validate_fn(raw)
    except Exception:
        tips = []
    if not tips:
        return [], "template", True, "LLM_TIPS_REJECTED"
    return list(tips), "llm", False, None
