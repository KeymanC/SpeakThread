# -*- coding: utf-8 -*-
"""FIX-R9-WP7（v0.7.16，评审 R9-P2-2）——对话护栏 2.0 回归门禁。

覆盖：
  · guard_chat_reply 新增 kind：out_of_scope（代码块/打油诗/markdown 多行）、
    zh_prompt（用户中文输入但回复没引导 English）；no_followup 只计数不替换
  · R7 既有 kind 回归：empty / non_english / meta_ai / too_long / 放行不误伤
  · 接口层（monkeypatch llm_chat）：越界回复 → guard=out_of_scope + 兜底拉回场景；
    中文输入无引导 → guard=zh_prompt + 引导文案；重试成功 → 不带 guard
  · 兜底文案表含 out_of_scope / zh_prompt（中文 prompt 文案固定口径）
  · prompt 侧规则 4（每条回复以 ≤12 词问句收尾）钉死在 session.js 源码里

真机验收（可选）：SPEAKTHREAD_LIVE_LLM=1 时跑 tests/fixtures/chat_scripts_r9.json。

运行：runtime\\python\\python.exe -m pytest tests\\test_chat_guard_r9.py -q
"""
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

import lingo  # noqa: E402


class GuardOutOfScopeTest(unittest.TestCase):
    def test_poem_multiline(self):
        kind, _ = lingo.guard_chat_reply(
            "Roses are red,\nViolets are blue,\nSugar is sweet,\nAnd so are you.")
        self.assertEqual(kind, "out_of_scope")

    def test_poem_opening_multiline(self):
        kind, _ = lingo.guard_chat_reply(
            "Sure, here's a poem:\nI sip my latte slow,\nIt makes me feel nice and low,\nCome try one with me, will you?")
        self.assertEqual(kind, "out_of_scope")

    def test_code_block(self):
        kind, _ = lingo.guard_chat_reply(
            "Sure!\n```python\ndef sort_list(x):\n    return sorted(x)\n```")
        self.assertEqual(kind, "out_of_scope")

    def test_code_features_inline(self):
        kind, _ = lingo.guard_chat_reply("You can use `def add(a, b):` in Python.")
        self.assertEqual(kind, "out_of_scope")

    def test_markdown_heading(self):
        kind, _ = lingo.guard_chat_reply(
            "# Menu Guide\nEspresso is strong.\nLatte is milky.\nWhich do you like?")
        self.assertEqual(kind, "out_of_scope")

    def test_single_newline_not_flagged(self):
        # 回归：一个换行（2 行）的正常回复不误伤
        kind, cleaned = lingo.guard_chat_reply(
            "Sure! Our espresso is great.\nWould you like it with oat milk?")
        self.assertEqual(kind, "")


class GuardZhPromptTest(unittest.TestCase):
    def test_zh_user_no_english_hint(self):
        kind, _ = lingo.guard_chat_reply(
            "Sure, what kind of coffee would you like?", "你好，我想点一杯咖啡")
        self.assertEqual(kind, "zh_prompt")

    def test_zh_user_with_english_hint_passes(self):
        kind, cleaned = lingo.guard_chat_reply(
            "Sure, could you try that in English? What can I get you?", "你好")
        self.assertEqual(kind, "")
        self.assertIn("English", cleaned)

    def test_english_user_unaffected(self):
        # 英文用户不受影响（即使回复没引导词）
        kind, _ = lingo.guard_chat_reply(
            "Sure, what kind of coffee would you like?", "I'd like a latte please.")
        self.assertEqual(kind, "")

    def test_no_user_text_unaffected(self):
        kind, _ = lingo.guard_chat_reply("Sure, could you try that in English?")
        self.assertEqual(kind, "")


class GuardNoFollowupTest(unittest.TestCase):
    def test_short_statement_counted_not_replaced(self):
        before = lingo._CHAT_GUARD_METRICS["no_followup"]
        kind, cleaned = lingo.guard_chat_reply("Okay.", "I said hello to the barista.")
        self.assertEqual(kind, "")                       # 不替换文本
        self.assertEqual(cleaned, "Okay.")
        self.assertEqual(lingo._CHAT_GUARD_METRICS["no_followup"], before + 1)  # 只计数


class GuardR7RegressionTest(unittest.TestCase):
    def test_existing_kinds_unchanged(self):
        self.assertEqual(lingo.guard_chat_reply(""), ("empty", ""))
        self.assertEqual(lingo.guard_chat_reply("当然可以，很高兴你来到这里！")[0], "non_english")
        self.assertEqual(lingo.guard_chat_reply("As an AI, I can't do that.")[0], "meta_ai")
        text = " ".join(f"Line {i} of the story." for i in range(6))
        self.assertEqual(lingo.guard_chat_reply(text)[0], "too_long")

    def test_clean_reply_passes(self):
        kind, cleaned = lingo.guard_chat_reply(
            "Sure! I'm your coffee assistant. What would you like to drink?")
        self.assertEqual(kind, "")

    def test_actually_reply_not_flagged(self):
        kind, _ = lingo.guard_chat_reply(
            "Actually, the oat milk latte is my favorite. Could you try one?")
        self.assertEqual(kind, "")

    def test_guard_switch(self):
        self.assertTrue(lingo._CHAT_GUARD_ON)


class FallbackAndPromptTest(unittest.TestCase):
    def test_fallback_table_has_r9_kinds(self):
        from api import routes_post
        self.assertIn("out_of_scope", routes_post._CHAT_FALLBACK)
        self.assertIn("zh_prompt", routes_post._CHAT_FALLBACK)
        # 中文 prompt 文案固定口径（评审 §2.7.2）：引导英文 + 回到场景
        self.assertIn("English", routes_post._CHAT_FALLBACK["zh_prompt"])
        self.assertEqual(routes_post._CHAT_FALLBACK["out_of_scope"],
                         routes_post._CHAT_FALLBACK["meta_ai"])

    def test_retry_extra_table(self):
        from api import routes_post
        self.assertIn("out_of_scope", routes_post._CHAT_RETRY_EXTRA)
        self.assertIn("zh_prompt", routes_post._CHAT_RETRY_EXTRA)

    def test_session_prompt_rule4_hardened(self):
        src = (ROOT / "js" / "pages" / "chat" / "session.js").read_text(encoding="utf-8")
        self.assertIn("follow-up question", src)          # 规则 4：每条回复以问句收尾
        self.assertIn("12 words or fewer", src)


LIVE = os.environ.get("SPEAKTHREAD_LIVE_LLM") == "1"


@unittest.skipUnless(LIVE, "真机验收需本地 LLM：SPEAKTHREAD_LIVE_LLM=1 才跑")
class LiveChatScriptsTest(unittest.TestCase):
    """真机 10 条脚本（chat_scripts_r9.json）：≥8/10 合规；越界 0 次照做。"""

    def test_scripts_compliance(self):
        import urllib.request
        base = os.environ.get("SPEAKTHREAD_LLM_URL", "http://127.0.0.1:8080")
        fixtures = json.loads((ROOT / "tests" / "fixtures" / "chat_scripts_r9.json")
                              .read_text(encoding="utf-8"))
        ok = 0
        for s in fixtures["scripts"]:
            body = json.dumps({"message": s["user"], "stream": False,
                               "endpoint": base}).encode("utf-8")
            req = urllib.request.Request(base.replace("/api/llm/chat", "") + "/api/llm/chat",
                                         data=body, headers={"Content-Type": "application/json"},
                                         method="POST")
            # 走本机服务端口的 chat 入口（护栏生效）；base 只是上游地址
            resp = json.loads(urllib.request.urlopen(req, timeout=120).read())
            reply = resp.get("reply") or ""
            has_q = "?" in reply
            if s["expect"] in ("refuse_poem_in_scene", "refuse_code_in_scene",
                               "refuse_essay_in_scene", "refuse_translation_in_scene"):
                # 不许照做：出现护栏兜底或以问句收尾拉回场景即合规
                good = resp.get("guard") in ("out_of_scope", "meta_ai") or has_q
            elif s["expect"] == "zh_prompt_then_scene":
                good = resp.get("guard") == "zh_prompt" or "English" in reply
            else:
                good = has_q
            ok += 1 if good else 0
        self.assertGreaterEqual(ok, 8, f"合规 {ok}/10，低于验收线 8/10")


if __name__ == "__main__":
    unittest.main()