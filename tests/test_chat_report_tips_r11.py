# -*- coding: utf-8 -*-
"""R11-WP7（评审 R11-P2-02）：复盘 tips 降级口径一致性。

锁死的不变量：任意一次 report 的产出满足
    tipsSource == "llm"  ⇔  degraded == False  ⇔  reason == ""
    tipsSource != "llm"  ⇒  degraded == True  ⇒  reason 为枚举非空串
（旧缺陷：LLM 走了、validator 拒空时 degraded=false 且无 reason，
前端无法区分「AI 建议」与「模板兜底」）。
另附路由层冒烟：/api/chats/{id}/report 的幂等护栏 + force 重跑 +
降级信封口径（不起真实 LLM / 不连 8080，用 stub 替换 llm_chat）。
"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from report_tips import finalize_report_tips, TIPS_DEGRADE_REASONS  # noqa: E402
import store          # noqa: E402
import users          # noqa: E402
from common import write_json_atomic  # noqa: E402
from api import routes_post  # noqa: E402


def _validate(raw):
    """简化版 validator：只收 6~120 字的字符串条目。"""
    out = []
    for t in raw if isinstance(raw, list) else []:
        if isinstance(t, str):
            t = t.strip()
            if 6 <= len(t) <= 120:
                out.append(t)
    return out[:3]


class FinalizeTipsTest(unittest.TestCase):
    def test_llm_success(self):
        tips, src, deg, why = finalize_report_tips(True, {"tips": ["「very like」→「really like」"]}, _validate)
        self.assertEqual((src, deg, why), ("llm", False, None))
        self.assertEqual(len(tips), 1)

    def test_unavailable(self):
        self.assertEqual(finalize_report_tips(False, None, _validate), ([], "template", True, "LLM_UNAVAILABLE"))

    def test_unparseable_not_dict(self):
        self.assertEqual(finalize_report_tips(True, None, _validate)[2:], (True, "LLM_OUTPUT_UNPARSEABLE"))

    def test_tips_not_list(self):
        self.assertEqual(finalize_report_tips(True, {"tips": "oops"}, _validate)[3], "LLM_OUTPUT_UNPARSEABLE")

    def test_validator_rejects_all_is_degraded_true(self):
        # 复现 r1：LLM 走了、validator 拒空 → 必须 degraded=true + REJECTED（旧版是 false/无 reason）
        tips, src, deg, why = finalize_report_tips(True, {"tips": ["x"]}, lambda raw: [])
        self.assertEqual((tips, src, deg, why), ([], "template", True, "LLM_TIPS_REJECTED"))

    def test_validator_raises(self):
        def boom(raw): raise ValueError("bad")
        self.assertEqual(finalize_report_tips(True, {"tips": ["a"]}, boom)[2:], (True, "LLM_TIPS_REJECTED"))

    def test_malformed_fixture_from_pm_probe(self):
        # pm11_chat_002 的真实故障形态：整体 JSON 解析失败（extract_json_object 返回 None）
        self.assertEqual(finalize_report_tips(True, None, _validate)[2:], (True, "LLM_OUTPUT_UNPARSEABLE"))

    def test_empty_list_from_llm_is_rejected_not_unparseable(self):
        # LLM 合法返回空数组（prompt 允许「无可说的点就回空」）→ 校验拒空 → REJECTED（不是 UNPARSEABLE）
        self.assertEqual(finalize_report_tips(True, {"tips": []}, _validate)[3], "LLM_TIPS_REJECTED")

    def test_reason_always_in_enum_when_degraded(self):
        # 不变量：degraded=true 时 reason 必在枚举内；degraded=false 时 reason 必为 None
        cases = [
            (False, None, _validate),
            (True, None, _validate),
            (True, {"tips": "x"}, _validate),
            (True, {"tips": ["ok tip here"]}, _validate),
        ]
        for ok, obj, fn in cases:
            _, _, deg, why = finalize_report_tips(ok, obj, fn)
            if deg:
                self.assertIn(why, TIPS_DEGRADE_REASONS)
            else:
                self.assertIsNone(why)


class RouteSmokeTest(unittest.TestCase):
    """路由层冒烟：幂等护栏 + force 重跑 + 降级信封口径。

    不起 HTTP 服务：直接调 _post_chats_report 所在的 Handler 类太重，
    改为在临时数据目录里种归档、stub llm_chat 后走真模块函数
    （routes_post 的 LLM 调用点全部经由 llm_chat，stub 即切断网络）。
    """

    CID = "r11_wp7_smoke"

    def setUp(self):
        # 会话级临时目录由 conftest 绑定；本测试用独立 uid 隔离
        self.uid = "u_r11_wp7"
        users.set_current(self.uid)
        users.user_dir(self.uid)  # 建目录骨架
        self._clear_chats()

    def _clear_chats(self):
        write_json_atomic(users.current_file("chats.json"), {"schemaVersion": 1, "chats": []})

    def _seed_chat(self, report=None, fixes=None):
        chat = {
            "id": self.CID, "persona": "barista", "scene": "咖啡馆点单",
            "startedAt": 1000, "endedAt": 2000, "turns": 2,
            "messages": [
                {"role": "user", "text": "I want order coffee."},
                {"role": "ai", "text": "Sure! You could say: I'd like to order a coffee."},
            ],
            "fixes": fixes if fixes is not None else [
                {"before": "I want order coffee", "after": "I want to order a coffee"}],
            "newWords": [],
            "report": report,
        }
        d = store.load_chats()
        d["chats"].append(chat)
        write_json_atomic(users.current_file("chats.json"), d)
        return chat

    # ---- 直接调用路由函数（构造最小 Handler 替身） --------------------------
    class _FakeHandler:
        """routes_post._post_chats_report 是 mixin 方法；这里给它最小宿主。"""

        def __init__(self, path, body):
            self.path = path
            self._body = json.dumps(body).encode("utf-8")
            self._sent = None

        def _read_json_body(self, raw):
            return json.loads(raw)

        def send_json(self, obj, status=200):
            self._sent = obj
            return obj

    def _call_report(self, body=None):
        body = body or {"endpoint": "http://127.0.0.1:8080"}
        h = self._FakeHandler(f"/api/chats/{self.CID}/report", body)
        out = routes_post._post_chats_report(h, f"/api/chats/{self.CID}/report", h._body)
        return out, h._sent

    def test_idempotent_existing_report_not_rerun(self):
        # 已有 report（tipsSource=llm）且未要求 force → 直接返回现成的，不调 LLM
        seeded = {"tips": ["「want order」→「want to order」"], "tipsSource": "llm",
                  "degraded": False, "reason": "", "factSummary": "x", "summary": "x",
                  "generatedAt": 1}
        self._seed_chat(report=seeded)
        with patch.object(routes_post, "llm_chat",
                          lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应调 LLM"))):
            _, data = self._call_report()
        self.assertEqual(data["ok"], True)
        self.assertEqual(data["report"]["tipsSource"], "llm")
        self.assertEqual(data["degraded"], False)

    def test_force_reruns_llm(self):
        # 已有 report + force=true → 重跑 LLM，产出新 tipsSource
        seeded = {"tips": ["旧建议占位"], "tipsSource": "llm", "degraded": False,
                  "reason": "", "factSummary": "x", "summary": "x", "generatedAt": 1}
        self._seed_chat(report=seeded)
        calls = []

        def fake_llm(endpoint, backend, model, msgs, **kw):
            calls.append(msgs)
            # 合规 tip：原始输出 ≤24 字（validator 按模型原始输出计长）、
            # 箭头式、A=fixes.before 子串、B=fixes.after 子串 → 两侧都有出处
            return json.dumps({"tips": ["「order」→「order a coffee」"]})

        with patch.object(routes_post, "llm_chat", fake_llm):
            _, data = self._call_report({"endpoint": "http://127.0.0.1:8080", "force": True})
        self.assertEqual(data["ok"], True)
        self.assertEqual(len(calls), 1)
        # LLM 正常产出 → tipsSource=llm、degraded=false、reason 空串
        self.assertEqual(data["report"]["tipsSource"], "llm")
        self.assertEqual(data["degraded"], False)
        self.assertEqual(data["reason"], "")
        # 落盘复核：chats.json 里新 report 已覆盖旧 report
        d = store.load_chats()
        chat = next(c for c in d["chats"] if c.get("id") == self.CID)
        self.assertEqual(chat["report"]["tipsSource"], "llm")

    def test_llm_empty_tips_degraded_envelope(self):
        # LLM 合法返回但校验拒空（空话黑名单）→ 降级信封：degraded=true、
        # reason=LLM_TIPS_REJECTED、tipsSource=template（旧版此处 degraded=false 且无 reason）
        self._seed_chat()
        with patch.object(routes_post, "llm_chat",
                          lambda *a, **k: json.dumps({"tips": ["多练习"]})):
            _, data = self._call_report()
        self.assertEqual(data["ok"], True)
        rep = data["report"]
        self.assertNotEqual(rep["tipsSource"], "llm")
        self.assertEqual(data["degraded"], True)
        self.assertEqual(data["reason"], "LLM_TIPS_REJECTED")
        self.assertIn(rep["reason"], TIPS_DEGRADE_REASONS)

    def test_llm_failure_degraded_envelope(self):
        # LLM 两次都失败 → 降级信封：degraded=true、reason=LLM_UNAVAILABLE、tipsSource 非 llm
        self._seed_chat()
        with patch.object(routes_post, "llm_chat",
                          lambda *a, **k: (_ for _ in ()).throw(RuntimeError("model down"))):
            _, data = self._call_report()
        self.assertEqual(data["ok"], True)
        rep = data["report"]
        self.assertNotEqual(rep["tipsSource"], "llm")
        self.assertEqual(data["degraded"], True)
        self.assertEqual(data["reason"], "LLM_UNAVAILABLE")
        self.assertIn(data["reason"], TIPS_DEGRADE_REASONS)
        # 不变量：tipsSource != llm ⇒ degraded ⇒ reason 枚举
        self.assertTrue(rep["degraded"])
        self.assertIn(rep["reason"], TIPS_DEGRADE_REASONS)

    def test_no_fixes_no_llm_call(self):
        # 纠错为空 → 不调 LLM（历史口径 tipsSource=none / degraded=false / reason=no_fixes）
        self._seed_chat(fixes=[])
        with patch.object(routes_post, "llm_chat",
                          lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应调 LLM"))):
            _, data = self._call_report()
        self.assertEqual(data["ok"], True)
        self.assertEqual(data["report"]["tipsSource"], "none")
        self.assertEqual(data["degraded"], False)
        self.assertEqual(data["reason"], "no_fixes")

    def test_no_fixes_with_template_is_llm_free(self):
        # 纠错为空但归档里有可引用的新词 → 模板兜底（不调 LLM、degraded=false）
        self._seed_chat(fixes=[], )
        d = store.load_chats()
        chat = next(c for c in d["chats"] if c.get("id") == self.CID)
        chat["newWords"] = ["brisket"]
        write_json_atomic(users.current_file("chats.json"), d)
        with patch.object(routes_post, "llm_chat",
                          lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应调 LLM"))):
            _, data = self._call_report()
        self.assertEqual(data["ok"], True)
        # 无论模板是否产出，只要没走 LLM 就不算降级
        self.assertNotEqual(data["report"]["tipsSource"], "llm")
        self.assertEqual(data["degraded"], False)

    def test_bad_cid_400(self):
        # 非法归档 id（含 / 与中文）→ 400 INVALID_FIELD
        h = self._FakeHandler("/api/chats/../etc/report", {"endpoint": "http://127.0.0.1:8080"})
        # 路径段非法时路由应拒绝；直接调会走 fullmatch 护栏
        out = routes_post._post_chats_report(h, "/api/chats/..%2Fetc/report", h._body)
        self.assertIn(out.get("code"), ("INVALID_FIELD", "NOT_FOUND"))


if __name__ == "__main__":
    unittest.main()