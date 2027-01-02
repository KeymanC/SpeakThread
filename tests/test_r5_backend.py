# -*- coding: utf-8 -*-
"""v0.7.12 回归门禁（FIX-R5-01/02/04/05/06/07/08/10/13/14）——纯后端断言。

覆盖：
  · 查词释义校验器（_valid_meaning 9 条）/ glossary 直出 / 复读串两次 → found:false + 负缓存 / 词库命中不调 LLM
  · 规则层：4 条新规则真值表 / 重复句全局替换 / 口语缩音不再判错 / 每条规则带合法 cat / canonical_why 去英文
  · 语法接口：中文句 → 400；mock 二段核验 ok:false → unverified；ok:true → verified:true, confidence:medium
  · 翻译闸门：第一人称编故事 / 丢问号 → 拒；glossary 命中不走 LLM
  · 复盘 tips：fixes 为空不调 LLM；「去健身房」比「去 gym」编造比较 → 丢
  · 听读拆分：dictation_rounds 只加 dictation_rounds 不加 listen_rounds；today-plan listen_3 文案与合计
  · 错题 cat 透传 + weakness.classify_mistake 优先用 cat
  · TTS 1200 字符上限 → 413 TEXT_TOO_LONG

运行：runtime\\python\\python.exe -m pytest tests\\test_r5_backend.py -q
"""
import json
import os
import shutil
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from server import Server, Handler           # noqa: E402
import users as users_mod                    # noqa: E402


def _req(base, method, path, body=None, token=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token:
        headers["X-User-Token"] = token
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        return json.loads(urllib.request.urlopen(req, timeout=30).read()), 200
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return json.loads(raw), e.code
        except Exception:
            return {"_raw": raw.decode("utf-8", "replace")}, e.code


class PureRuleTest(unittest.TestCase):
    """不起服务：直接测 lingo / routes_post 的纯函数。"""

    def test_valid_meaning(self):
        from api.routes_post import _valid_meaning
        ok = [
            "n. 欢迎；adj. 欢迎的",
            "v. 吃",
            "art. 一个（用于辅音音素开头的词前）",
            "modal. 能、可能",   # FIX-R6-03（v0.7.13）：分号分句须各带词性，顿号并列仍可
            "pl. 人们",
            "n. 光；adj. 轻的；v. 点燃",
            "pron. 你、你们",
            "prep. 在……里面",
            "adv. 很、非常",
        ]
        for s in ok:
            self.assertTrue(_valid_meaning(s), f"应通过：{s}")
        bad = ["", "n.", "adjective resilient", "n. resilient 有韧性的", "中文没有词性",
               "n. " + "很长的释义" * 30, "v. eat 吃",
               "modal. 能；可能",   # FIX-R6-03（v0.7.13）：第二个分句缺词性前缀 → 拒
               "v. 动词；n. 名词",  # 词性名堆砌无实义 → 拒
               "v. 尝试；试图；试图做某事；试图达到某结果；试图完成某事"]  # >3 sense → 拒
        for s in bad:
            self.assertFalse(_valid_meaning(s), f"应被拒：{s}")

    def test_grammar_rules_new_four(self):
        from lingo import grammar_rules, apply_grammar_fixes
        cases = [
            ("Do you can help me?", "Can you help me?"),
            ("There is many books on the desk.", "There are many books on the desk."),
            ("It's rain now, so take an umbrella.", "It's raining now, so take an umbrella."),
            ("She said me that she was busy.", "She told me that she was busy."),
        ]
        for src, want in cases:
            rows = grammar_rules(src)
            self.assertTrue(rows, f"应命中规则：{src}")
            self.assertEqual(apply_grammar_fixes(src, rows), want, f"改法不符：{src}")
            for r in rows:
                self.assertIn("cat", r, f"规则行缺 cat：{r}")

    def test_colloquial_forms_not_flagged(self):
        from lingo import grammar_rules
        for s in ("I'm gonna call you tonight", "I wanna go home early",
                  "I shoulda known better", "Lemme check", "Gimme a sec"):
            self.assertEqual(grammar_rules(s), [], f"口语缩音不应再判错：{s}")

    def test_duplicate_sentence_replaced_everywhere(self):
        from lingo import grammar_rules, apply_grammar_fixes
        src = "I want order a flat white. I want order a flat white."
        rows = grammar_rules(src)
        fixed = apply_grammar_fixes(src, rows)
        self.assertEqual(fixed.count("want to order"), 2, f"重复句两处都要改：{fixed}")
        self.assertNotIn("I want order", fixed)

    def test_every_rule_has_valid_cat(self):
        from lingo import GRAMMAR_RULES
        import weakness
        ids = {r["id"] for r in weakness.load_rules()["rules"]}
        for pat, fix, why, *rest in GRAMMAR_RULES:
            self.assertTrue(rest, f"规则缺 cat：{why}")
            self.assertIn(rest[0], ids, f"cat 不在 weakness_rules：{rest[0]}（{why}）")

    def test_canonical_why_drops_english_or_wrong(self):
        from lingo import canonical_why
        self.assertEqual(canonical_why("help me", "help me out", "help me alone sounds incomplete"), "")
        # 中文夹 ≥4 个英文词 → 丢；纯中文短理由 → 保留
        self.assertEqual(canonical_why("x", "y", "因为 see 和 seeing 的用法不同 here we go again"), "")
        self.assertEqual(canonical_why("see", "seeing", "介词后接动词更自然"), "介词后接动词更自然")
        # FIX-R6-02（v0.7.13）：fix 是 -ing、why 却说「原形」→ 自相矛盾，改用固定模板
        self.assertEqual(canonical_why("see", "seeing", "直接用动词原形更自然"), "介词后接动名词，用 -ing 形式")
        self.assertTrue(canonical_why("want order", "want to order", "want 后接动词要加 to"))

    def test_translation_gate(self):
        from api.routes_post import _translation_ok_en2zh
        self.assertFalse(_translation_ok_en2zh(
            "What do you do for a living?", "哎呀，我这工作啊，挺杂的，每天忙得脚不沾地。"))
        self.assertFalse(_translation_ok_en2zh("Where is it?", "在哪"))
        self.assertTrue(_translation_ok_en2zh("Where is the boarding gate?", "登机口在哪？"))
        self.assertTrue(_translation_ok_en2zh("Would you like that for here or to go?", "你想要在这里吃还是带走？"))
        # 第一人称原文的译文以「我」开头 → 不误伤
        self.assertTrue(_translation_ok_en2zh("Could I get a flat white, please?", "我可以要一杯馥芮白吗？"))

    def test_validate_llm_tips_grounding(self):
        from api.routes_post import validate_llm_tips
        chat = {"messages": [{"role": "user", "text": "I want order a flat white."}],
                "fixes": [{"before": "want order", "after": "want to order", "why": "want 后接动词要加 to"}]}
        out = validate_llm_tips({"tips": ["「去健身房」比「去 gym」更地道"]}, chat)
        self.assertEqual(out, [], "无出处的比较式 → 丢")
        # 总长 ≤24 字才进校验（「want order→want to order」= 24 字）→ 有出处的箭头式保留，并规范成「」→「」
        out2 = validate_llm_tips({"tips": ["want order→want to order"]}, chat)
        self.assertEqual(out2, ["「want order」→「want to order」"], "有出处的箭头式 → 保留")

    def test_classify_mistake_prefers_cat(self):
        import weakness
        rules = weakness.load_rules()
        self.assertEqual(weakness.classify_mistake({"why": "随便写的理由", "cat": "verb_pattern"}, rules), "verb_pattern")
        # R8 WP2 §2.3（评审 P1-02）：整句关键词兜底已按契约移除——无合法 cat → 不推荐（宁可漏记不误记）
        self.assertIsNone(weakness.classify_mistake({"why": "第三人称单数：he/she/it 后动词加 -s"}, rules))
        self.assertIsNone(weakness.classify_mistake({"why": "x", "cat": "not_in_enum"}, rules))


class R5ServerTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            leftovers = [u for u in reg["users"] if str(u.get("name", "")).startswith("R5回归测试")]
            if leftovers:
                reg["users"] = [u for u in reg["users"] if u["id"] not in {x["id"] for x in leftovers}]
                users_mod.save_registry(reg)
                for u in leftovers:
                    d = users_mod.USERS_DIR / u["id"]
                    if d.exists():
                        shutil.rmtree(d)
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "R5回归测试"})
        assert ca == 200, f"创建测试用户失败：{ra}"
        cls.uid, cls.token = ra["id"], ra["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        reg_file = users_mod.REGISTRY_FILE
        if reg_file.exists():
            reg = json.loads(reg_file.read_text(encoding="utf-8"))
            reg["users"] = [u for u in reg["users"] if u.get("id") != cls.uid]
            users_mod.save_registry(reg)
        d = users_mod.USERS_DIR / cls.uid
        if d.exists():
            shutil.rmtree(d)

    def _post(self, path, body):
        return _req(self.base, "POST", path, body, token=self.token)

    def _get(self, path):
        return _req(self.base, "GET", path, token=self.token)

    # ---------- 查词 ----------
    def test_define_glossary_phrase(self):
        data, code = self._post("/api/llm/define", {"word": "for here", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200, data)
        self.assertTrue(data.get("found"))
        self.assertEqual(data.get("source"), "glossary")
        self.assertIn("场景短语", data.get("meaning") or "")

    def test_define_vocab_basics_no_llm(self):
        def boom(*a, **k):
            raise AssertionError("词库命中不得调用 LLM")
        for w in ("welcome", "light", "work", "used to"):
            with patch("api.routes_post.llm_chat", boom):
                data, code = self._post("/api/llm/define", {"word": w, "endpoint": "http://127.0.0.1:8080"})
            self.assertEqual(code, 200, f"{w}: {data}")
            self.assertTrue(data.get("found"), f"{w} 应命中词库：{data}")
            # v0.7.22（审计 B1）：人工审校抢先后，基础词可能来自 overrides（offline_dict）
            # 或 vocab；契约是「离线命中、不调 LLM」，两种 source 都算过
            self.assertIn(data.get("source"), ("vocab", "offline_dict"), data)

    def test_define_degenerate_reply_unverified_and_neg_cache(self):
        from api import routes_post
        routes_post._DEFINE_NEG.clear()
        calls = []
        reply = '{"meaning": "n. ' + ("光 " * 8) + '", "example": "' + ("a b c d " * 6) + '"}'  # 3B 复读死循环

        def fake(endpoint, backend, model, messages, **kw):
            calls.append(1)
            return reply
        with patch("api.routes_post.llm_chat", fake):
            d1, c1 = self._post("/api/llm/define", {"word": "zzzqqq", "endpoint": "http://127.0.0.1:8080"})
            n_after_first = len(calls)
            d2, c2 = self._post("/api/llm/define", {"word": "zzzqqq", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c1, 200)
        self.assertIs(d1.get("found"), False)
        self.assertEqual(d1.get("reason"), "unverified")
        self.assertEqual(c2, 200)
        self.assertIs(d2.get("found"), False)
        self.assertEqual(len(calls), n_after_first, "负缓存命中后第二次不得再调 LLM")

    # ---------- 语法接口 ----------
    def test_grammar_rejects_chinese(self):
        data, code = self._post("/api/llm/grammar", {"text": "我昨天去了公园玩得很开心", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 400, data)
        self.assertEqual(data.get("code"), "INVALID_FIELD")

    def test_grammar_rule_first_no_verify(self):
        # 规则命中 → 不需要二段核验（llm_chat 只被调 1 次：纠正本身）
        calls = []
        reply = json.dumps({"correct": False, "issues": [{"fragment": "Do you can", "fix": "Can you",
                                                           "why": "情态动词前不用 do"}], "better": "Can you help me?"})

        def fake(endpoint, backend, model, messages, **kw):
            calls.append(1)
            return reply
        with patch("api.routes_post.llm_chat", fake):
            data, code = self._post("/api/llm/grammar", {"text": "Do you can help me?", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200, data)
        self.assertEqual(data.get("source"), "rule")
        self.assertEqual(data.get("verdict"), "issue")
        self.assertEqual(data.get("confidence"), "high")
        self.assertTrue(data.get("verified"))
        self.assertEqual(data.get("corrected"), "Can you help me?")
        self.assertEqual(len(calls), 1, "规则命中不应再调模型做核验")

    def test_grammar_llm_verify_reject_then_accept(self):
        corr = json.dumps({"correct": False, "issues": [{"fragment": "help me", "fix": "help me out",
                                                         "why": "help me out 更自然"}], "better": "Do you can help me out?"})
        verify_no = json.dumps({"ok": False, "reason": "原句 Do you can 结构仍错"})
        verify_yes = json.dumps({"ok": True, "reason": "可以"})
        # ① 核验拒绝 → unverified，不给 corrected/applied
        with patch("api.routes_post.llm_chat", lambda *a, **k: corr if k.get("max_tokens") == 500 else verify_no):
            d1, c1 = self._post("/api/llm/grammar", {"text": "I really like it very much indeed today.",
                                                     "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c1, 200, d1)
        self.assertEqual(d1.get("verdict"), "unverified", d1)
        self.assertEqual(d1.get("corrected"), "")
        self.assertFalse(d1.get("applied"))
        self.assertFalse(d1.get("verified"))
        # ② 核验通过 → issue + verified + medium
        corr2 = json.dumps({"correct": False, "issues": [{"fragment": "more happer", "fix": "happier", "why": "happy 的比较级是 happier"}],
                            "better": ""})
        # 该句不命中任何确定性规则（无 more happier / more taller 模式）→ 走「LLM 单条 + 二段核验通过」
        vt = {"n": 0}
        def fake2(endpoint, backend, model, messages, **kw):
            if k_tok := kw.get("max_tokens"):
                if k_tok == 500:
                    return corr2
            vt["n"] += 1
            # 核验 prompt 只给「原句 / 改法 / ok」三问，确认不是纠正 prompt
            prompt = json.dumps(messages, ensure_ascii=False)
            return verify_yes if ("ok" in prompt and "max_tokens" not in prompt) else corr2
        with patch("api.routes_post.llm_chat", lambda *a, **k: corr2 if k.get("max_tokens") == 500 else verify_yes):
            d2, c2 = self._post("/api/llm/grammar", {"text": "He is much more happer than his brother.",
                                                     "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c2, 200, d2)
        self.assertEqual(d2.get("verdict"), "issue", d2)
        self.assertEqual(d2.get("source"), "llm", d2)
        self.assertTrue(d2.get("verified"), d2)
        self.assertEqual(d2.get("confidence"), "medium", d2)
        self.assertEqual(d2.get("corrected"), "He is much happier than his brother.")

    # ---------- 翻译 ----------
    def test_translate_glossary_direct(self):
        def boom(*a, **k):
            raise AssertionError("glossary 命中不得调用 LLM")
        with patch("api.routes_post.llm_chat", boom):
            d, c = self._post("/api/translate", {"text": "What do you do for a living?", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 200, d)
        self.assertEqual(d.get("source"), "glossary")
        self.assertEqual(d.get("translation"), "你是做什么工作的？")

    # ---------- 复盘 ----------
    def test_report_empty_fixes_no_llm(self):
        chat = {"id": "s_r5_empty", "scene": "☕ 咖啡馆", "startedAt": 1, "endedAt": 2,
                "messages": [{"role": "user", "text": "Hello there"}, {"role": "assistant", "text": "Hi!"}],
                "fixes": [], "newWords": []}
        self._post("/api/chats", chat)
        with patch("api.routes_post.llm_chat", lambda *a, **k: (_ for _ in ()).throw(AssertionError("空 fixes 不得调 LLM"))):
            d, c = self._post("/api/chats/s_r5_empty/report", {"endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 200, d)
        rep = d.get("report") or {}
        self.assertEqual(rep.get("tips") or [], [])
        self.assertEqual(rep.get("tipsSource"), "none")

    # ---------- 进度 / 今日任务 ----------
    def test_dictation_rounds_split(self):
        d, c = self._post("/api/progress", {"activity": "listen", "mins": 0.2, "dictation_rounds": 1, "listen_rounds": 0})
        self.assertEqual(c, 200, d)
        p, _ = self._get("/api/progress")
        day = (p.get("progress") or {}).get("day") or {}
        self.assertGreaterEqual(int(day.get("dictation_rounds") or 0), 1)
        self.assertEqual(int(day.get("listen_rounds") or 0), 0, "听写不得混进跟读句数")
        tp, _ = self._get("/api/today-plan?goal=25")
        item = next((x for x in (tp.get("items") or []) if x.get("id") == "listen_3"), None)
        self.assertIsNotNone(item, f"today-plan 应有 listen_3：{tp}")
        self.assertIn("听读", item.get("title") or "")
        self.assertGreaterEqual(int(item.get("done") or 0), 1)

    # ---------- 错题 cat ----------
    def test_mistake_cat_roundtrip(self):
        d, c = self._post("/api/mistakes", {"orig": "I want order a latte.", "fixed": "I want to order a latte.",
                                            "kind": "sentence", "why": "want 后接动词加 to", "cat": "verb_pattern"})
        self.assertEqual(c, 200, d)
        lst, _ = self._get("/api/mistakes")
        it = next((x for x in (lst.get("items") or []) if x.get("orig") == "I want order a latte."), None)
        self.assertIsNotNone(it)
        self.assertEqual(it.get("cat"), "verb_pattern")

    # ---------- STT 契约 ----------
    def test_stt_model_missing_503(self):
        import base64
        audio = base64.b64encode(b"\x1a\x45\xdf\xa3" + b"\x00" * 60).decode()
        with patch("api.routes_post.get_whisper", side_effect=FileNotFoundError("no whisper")):
            d, c = self._post("/api/stt/transcribe?endpoint=local", {"audio": audio, "format": "webm"})
        self.assertEqual(c, 503, d)
        self.assertEqual(d.get("code"), "STT_UNAVAILABLE")
        self.assertIn("模型库", d.get("error") or "")

    # ---------- TTS 上限 ----------
    def test_tts_text_too_long_413(self):
        d, c = self._post("/api/tts/speak", {"text": "hello " * 250, "endpoint": "local"})
        self.assertEqual(c, 413, d)
        self.assertEqual(d.get("code"), "TEXT_TOO_LONG")


if __name__ == "__main__":
    unittest.main(verbosity=2)
