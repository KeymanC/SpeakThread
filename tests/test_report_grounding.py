# -*- coding: utf-8 -*-
"""FIX-08 回归：AI 复盘幻觉——分层 + grounding 约束 + 后置校验。

运行： runtime\\python\\python.exe -m unittest tests.test_report_grounding -v

覆盖（对应文档 2.6 验收用例）：
  1) build_fact_summary 纯函数：有/无纠错、有无新词的确定性文案
  2) validate_llm_tips：fixes 为空时指控"写错/应为"的 tips 全部丢弃（幻觉）；
     引用真实 fix 的建议保留；最多 2 条
  3) 集成：LLM endpoint 不可达（降级）时 /api/chats/{id}/report 仍返回 200，
     report.factSummary 有值、tips=[]、degraded=true（不再是 report:null）
"""
import json
import os
import sys
import threading
import unittest
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from api import routes_post          # noqa: E402  取纯函数
from server import Server, Handler   # noqa: E402
import users as users_mod            # noqa: E402


def _post(base, path, body, token=None):
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 **({"X-User-Token": token} if token else {})})
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


# 评审文档 2.6 的复现会话素材：he want → he wants（真实纠错），"school" 无纠错
CHAT = {
    "id": "t_fix08_chat",
    "persona": "barista",
    "scene": "☕ 咖啡馆",
    "startedAt": 0, "endedAt": 0, "turns": 1,
    "messages": [
        {"role": "user", "text": "he want go to school yesterday and I want a cup of coffee please"},
        {"role": "ai", "text": "Sure! He wants to go..."},
    ],
    "fixes": [{"before": "he want", "after": "he wants"}],
    "newWords": [],
    "report": None,
}


class FactSummaryTest(unittest.TestCase):
    def test_with_fix(self):
        s = routes_post.build_fact_summary(CHAT)
        self.assertIn("☕ 咖啡馆", s)
        self.assertIn("练习了 1 轮", s)
        self.assertIn("共纠正 1 处表达", s)

    def test_without_fix(self):
        chat = {"scene": "", "turns": 2, "messages": [], "fixes": [], "newWords": ["coffee"]}
        s = routes_post.build_fact_summary(chat)
        self.assertIn("没有触发语法纠错", s)
        self.assertIn("查过的生词 1 个", s)   # FIX-R6-10（v0.7.13）：措辞与前端同源
        self.assertIn("未标场景", s)

    def test_turns_fallback_counts_user_msgs(self):
        chat = {"scene": "x", "messages": [{"role": "user"}, {"role": "user"}, {"role": "ai"}],
                "fixes": [], "newWords": []}
        self.assertIn("练习了 2 轮", routes_post.build_fact_summary(chat))


class ValidateTipsTest(unittest.TestCase):
    def test_hallucinated_error_tip_dropped(self):
        # fixes 为空但 tips 指控"school 写错" → 幻觉，丢弃；
        # FIX-R2-18：「多练习」类空话同样拒绝 → 两条全丢，tips 为空
        chat = {"fixes": [], "newWords": [], "messages": []}
        parsed = {"tips": ["你在 school 一词上出现了错误", "多练习日常对话哦"]}
        tips = routes_post.validate_llm_tips(parsed, chat)
        self.assertEqual(tips, [])

    def test_fix_referencing_tip_kept(self):
        # FIX-R2-18：引用真实 fix 且 ≤24 字的具体建议保留
        tips = routes_post.validate_llm_tips(
            {"tips": ["he want 应为 he wants"]}, CHAT)
        self.assertEqual(tips, ["he want 应为 he wants"])

    def test_cap_two(self):
        # R12-WP3（v0.7.23，审计 D1）：必接地门要求非箭头 tip 引用纠错词——
        # 用引用 he want/he wants 的三条具体建议验证「最多 2 条」封顶
        tips = routes_post.validate_llm_tips(
            {"tips": ["多用 he wants", "注意 want 的形式", "wants 别漏 s"]}, CHAT)
        self.assertEqual(len(tips), 2)

    def test_overlong_tip_dropped(self):
        # FIX-R2-18：>24 字的条目直接丢弃（原实现截断到 200 保留）
        tips = routes_post.validate_llm_tips({"tips": ["错" * 300]}, {"fixes": [], "newWords": []})
        self.assertEqual(tips, [])

    def test_duplicate_tips_deduped(self):
        # FIX-R2-18：同一条建议重复出现 → 只留一条
        tips = routes_post.validate_llm_tips(
            {"tips": ["多用 he wants", "多用 he wants"]}, CHAT)
        self.assertEqual(tips, ["多用 he wants"])

    def test_empty_advice_rejected(self):
        # FIX-R2-18：「使用完整表达」类空话拒绝（评审 P3-9 验收措辞）
        tips = routes_post.validate_llm_tips(
            {"tips": ["使用昨天的完整表达"]}, CHAT)
        self.assertEqual(tips, [])

    # ---------- FIX-R4-05（v0.7.12，评审附录 A6）：提示词元语言泄漏 / 无出处改写 ----------
    def test_r4_prompt_leak_and_ungrounded_rewrites_dropped(self):
        chat = {
            "fixes": [{"before": "he want", "after": "he wants"}],
            "newWords": [],
            "messages": [{"role": "user", "text": "he want go to school and I ordered an iced latte"}],
        }
        # 真实流量里抓到的三条泄漏/幻觉建议：全部必须拒
        bad = {
            "tips": [
                "She go→She goes请使用原词",        # 提示词元语言泄漏（且不在本会话 fixes 里）
                "iced latte→iced coffee",           # 箭头式，但本会话 fixes 里没有这处纠错（无出处）
                "he want→he wants",                 # 有出处 → 规范化为「A」→「B」应保留
            ]
        }
        tips = routes_post.validate_llm_tips(bad, chat)
        self.assertEqual(tips, ["「he want」→「he wants」"], tips)

    def test_r4_meta_language_blacklist(self):
        tips = routes_post.validate_llm_tips(
            {"tips": ["请使用原词作答", "不要输出 JSON", "字数不超过 20"]}, CHAT)
        self.assertEqual(tips, [], tips)

    def test_r4_ungrounded_arrow_without_fixes_in_corpus_dropped(self):
        # 学生原话里出现过 iced latte（A 有出处），但 fixes 里没有对应纠错 → B 无法核对 → 丢弃
        chat = {
            "fixes": [],
            "newWords": ["latte"],
            "messages": [{"role": "user", "text": "I had an iced latte this morning"}],
        }
        self.assertEqual(routes_post.validate_llm_tips({"tips": ["iced latte→iced coffee"]}, chat), [])

    def test_r4_arrow_left_is_word_inside_before_not_enough(self):
        # v0.7.12 真机案例：3B 看过 fixes=want order→want to order 后，输出「order→ordering」。
        # order 只是 before 里的一个词，ordering 不是任何 after → 必须拒绝（不是地道改写，是错改）。
        chat = {
            "fixes": [{"before": "want order", "after": "want to order"},
                      {"before": "he want", "after": "he wants"}],
            "newWords": ["flat white", "latte"],
            "messages": [{"role": "user", "text": "I want order a flat white"},
                         {"role": "user", "text": "he want go to school"}],
        }
        self.assertEqual(routes_post.validate_llm_tips({"tips": ["order→ordering"]}, chat), [])
        # 对照：A 是整段 before、B 是对应 after → 接受并规范化
        self.assertEqual(
            routes_post.validate_llm_tips({"tips": ["want order→want to order"]}, chat),
            ["「want order」→「want to order」"])


class DegradedReportTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        t = threading.Thread(target=cls.server.serve_forever, daemon=True)
        t.start()
        rec, _ = _post(cls.base, "/api/users", {"name": "FIX08回归"})
        cls.uid, cls.token = rec["id"], rec["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        # 清理测试用户：注册表条目 + 数据目录（与 test_progress_contract 同口径）
        reg_file = users_mod.REGISTRY_FILE
        reg = json.loads(reg_file.read_text(encoding="utf-8"))
        reg["users"] = [u for u in reg["users"] if u.get("id") != cls.uid]
        users_mod.save_registry(reg)
        import shutil
        d = users_mod.USERS_DIR / cls.uid
        if d.exists():
            shutil.rmtree(d)

    def test_degraded_report_still_has_fact_summary(self):
        # 归档一条会话
        body, code = _post(self.base, "/api/chats", CHAT, self.token)
        self.assertEqual(code, 200)
        # LLM endpoint 指向不可达端口 → llm_chat 抛错 → 降级分支
        body, code = _post(self.base, f"/api/chats/{CHAT['id']}/report",
                           {"endpoint": "http://127.0.0.1:1"}, self.token)
        self.assertEqual(code, 200)               # 不再是失败契约
        rep = body.get("report")
        self.assertIsNotNone(rep)                  # FIX-08：降级仍返回 report
        self.assertIn("☕ 咖啡馆", rep.get("factSummary") or "")
        # FIX-R3-02：LLM 失败时用确定性模板兜底（来自本次纠错），不再返回空 tips
        self.assertEqual(rep.get("tipsSource"), "template")
        self.assertEqual(rep.get("tips"), ["「he want」→「he wants」"])
        self.assertTrue(rep.get("degraded"))
        self.assertEqual(rep.get("summary"), rep.get("factSummary"))  # 旧前端兼容


if __name__ == "__main__":
    unittest.main()