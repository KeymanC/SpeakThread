# -*- coding: utf-8 -*-
"""R12-WP3（v0.7.23，审计 D1）：复盘 tips 防编造——「必接地」门。

真机故障复现：同一会话首次 report 的 LLM 输出 tips=["cookie 可以省略"]——
对话里出现 cookie 但没有任何纠错/新词依据（编造）。修复后：
- 非箭头式、非错误断言的 tip 必须引用本会话纠错（fixes.before/after）
  或新学词汇（newWords）中 ≥3 字符的英文词，否则丢弃；
- 箭头式「A」→「B」走既有出处校验（不受影响）；
- 含「错误/应为/写错/拼错」断言词的 tip 走既有 cited 校验（不受影响）。
另附 system prompt 的 2d 防编造约束断言。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from api import routes_post  # noqa: E402


def _cookie_chat():
    """审计 D1 场景：学生说了 cookie 和 a apple；只有 a apple 被纠正；无新词。"""
    return {
        "id": "r12_d1",
        "messages": [
            {"role": "user", "text": "I want to eat a cookie and I have a apple."},
            {"role": "assistant", "text": "Sure! Cookies are sweet. What kind of apple?"},
        ],
        "fixes": [{"before": "a apple", "after": "an apple"}],
        "newWords": [],
    }


class GroundingGateTest(unittest.TestCase):
    def test_fabricated_cookie_tip_dropped(self):
        # 编造建议（cookie 只出现在对话里、从未被纠正）→ 必接地门拦截
        out = routes_post.validate_llm_tips({"tips": ["cookie 可以省略"]}, _cookie_chat())
        self.assertEqual(out, [])

    def test_arrow_tip_kept(self):
        # 有据的箭头式建议照常保留
        out = routes_post.validate_llm_tips({"tips": ["「a apple」→「an apple」"]}, _cookie_chat())
        self.assertEqual(out, ["「a apple」→「an apple」"])

    def test_assertive_tip_kept_by_cited(self):
        # 含断言词「应为」→ 走既有出处校验（before 命中）
        out = routes_post.validate_llm_tips({"tips": ["「a apple」应为「an apple」"]}, _cookie_chat())
        self.assertEqual(out, ["「a apple」应为「an apple」"])

    def test_grounded_plain_tip_kept(self):
        # 非箭头但引用了纠错词（order 在 fixes.before 里）→ 保留
        chat = _cookie_chat()
        chat["fixes"].append({"before": "I want order pizza", "after": "I want to order pizza"})
        out = routes_post.validate_llm_tips({"tips": ["order 后面记得加 to"], "id": chat["id"]}, chat)
        self.assertEqual(out, ["order 后面记得加 to"])

    def test_grounding_by_new_words(self):
        # tip 引用查过的生词（newWords）→ 保留
        chat = _cookie_chat()
        chat["newWords"] = ["exhausted"]
        out = routes_post.validate_llm_tips({"tips": ["exhausted 表示累坏了"]}, chat)
        self.assertEqual(out, ["exhausted 表示累坏了"])

    def test_ungrounded_short_word_still_dropped(self):
        # <3 字符的英文词不算接地依据（防止单字母/两字母偶然命中）
        out = routes_post.validate_llm_tips({"tips": ["go 可以用更正式的说法"]}, _cookie_chat())
        self.assertEqual(out, [])

    def test_existing_blacklists_still_apply(self):
        # 空话黑名单不受新门影响
        chat = _cookie_chat()
        chat["fixes"].append({"before": "cookie", "after": "cookies"})
        out = routes_post.validate_llm_tips({"tips": ["cookie 要多练习"]}, chat)
        self.assertEqual(out, [])


class PromptGuardTest(unittest.TestCase):
    """prompt 里必须有 2d 防编造约束（只允许引用纠错表与新词表）。"""

    def test_prompt_contains_2d(self):
        import inspect
        src = inspect.getsource(routes_post)
        self.assertIn("2d. ONLY reference items from the correction list", src)


if __name__ == "__main__":
    unittest.main()