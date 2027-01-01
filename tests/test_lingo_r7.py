# -*- coding: utf-8 -*-
"""v0.7.14 回归门禁（R7 轮）——lingo.py 纯函数断言，不起服务。

覆盖（对应 docs/SpeakThread_修复与新增开发文档_v0.7.13-5.md）：
  · FIX-R7-02：词边界替换（to→too 不得把 town 改坏）/ 多处独立替换 / 撇号片段
  · FIX-R7-13：_filter_details 只留原文真出现的片段；close_rules 双否定收敛
  · FIX-R7-04：_post_check_v3 三类新拒绝（although…but / 不定代词一致 / 受保护搭配）
    + post_check_correction 完成时+过去时间点（含不规则过去分词 bought/gone）
    + canonical_why 英文残留白名单
  · FIX-R7-08：guard_chat_reply 对话护栏（empty / non_english / meta_ai / too_long / 放行）
  · FIX-R7-14：高频漏检 8 条规则正反例 + grammar_clean.jsonl 40 句零命中
  · FIX-R7-17：discuss about 全变形 / enter in 收窄（enter into 不再规则化）

运行：runtime\\python\\python.exe -m pytest tests\\test_lingo_r7.py -q
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import lingo  # noqa: E402

CLEAN_JSONL = ROOT / "tests" / "fixtures" / "quality_probe_r7" / "grammar_clean.jsonl"


class BoundaryR7Test(unittest.TestCase):
    """FIX-R7-02：词边界替换。"""

    def test_boundary_no_substring_damage(self):
        out = lingo.apply_grammar_fixes(
            "She goes to old town every Sunday.", [{"fragment": "to", "fix": "too"}])
        self.assertIn("old town", out)          # town 不被拆坏
        self.assertNotIn("toown", out)

    def test_boundary_multi_occurrence(self):
        src = "to old, to story, today"
        out = lingo.apply_grammar_fixes(src, [{"fragment": "to", "fix": "too"}])
        self.assertIn("old, too story", out)    # 两处独立 to 都被改
        self.assertIn("today", out)             # today 里的 to 不得被动
        self.assertNotIn("tooown", out)
        self.assertNotIn("too day", out)

    def test_boundary_apostrophe_fragment(self):
        out = lingo.apply_grammar_fixes("He don't like it. It's fine.",
                                        [{"fragment": "don't", "fix": "doesn't"},
                                         {"fragment": "It's", "fix": "It's"}])
        self.assertIn("doesn't", out)

    def test_normalize_sentence_kept(self):
        self.assertEqual(lingo.normalize_sentence("i go home"), "I go home")
        self.assertEqual(lingo.normalize_sentence("He goes."), "He goes.")


class FilterAndCloseR7Test(unittest.TestCase):
    """FIX-R7-13：明细过滤 + 规则收敛。"""

    def test_filter_details_drops_intermediate(self):
        det = [{"fragment": "doesn't have no", "fix": "doesn't have any"},   # 收敛中间态，原文没有
               {"fragment": "don't", "fix": "doesn't"},                      # 原文真有
               {"fragment": "zzz absent", "fix": "x"}]                       # 原文没有
        out = lingo._filter_details(det, "He don't have no idea.")
        frags = [d["fragment"] for d in out]
        self.assertEqual(frags, ["don't"])

    def test_filter_details_keeps_longer(self):
        det = [{"fragment": "don't", "fix": "doesn't"},
               {"fragment": "don't have no", "fix": "doesn't have any"}]
        out = lingo._filter_details(det, "He don't have no idea.")
        self.assertEqual(len(out), 1)
        self.assertIn("have no", out[0]["fragment"])

    def test_close_rules_double_negative(self):
        corrected, details, stable = lingo.close_rules("He don't have no idea.")
        self.assertEqual(corrected, "He doesn't have any idea.")
        self.assertTrue(stable)
        # 每条明细的 fragment 都必须在原文出现（FIX-R7-13 口径）
        for d in details:
            self.assertIn(d["fragment"].lower(), "he don't have no idea.")


class PostCheckV3R7Test(unittest.TestCase):
    """FIX-R7-04：后校验 v3 三类新拒绝 + 完成时/过去时间点。"""

    def test_although_but(self):
        o = "Although it was raining, but we went out."
        ok, why = lingo._post_check_v3(o, "Although it was raining, and we went out.")
        self.assertFalse(ok)
        self.assertEqual(why, "conj_pair_unresolved")
        # 正确改法（删 but 保留 although）必须放行
        ok2, _ = lingo._post_check_v3(o, "Although it was raining, we went out.")
        self.assertTrue(ok2)

    def test_indef_agreement(self):
        ok, why = lingo._post_check_v3("Everyone have their own opinion.",
                                       "Everyone have their own opinions.")
        self.assertFalse(ok)
        self.assertEqual(why, "agreement_unresolved")
        ok2, _ = lingo._post_check_v3("Everyone have their own opinion.",
                                      "Everyone has their own opinion.")
        self.assertTrue(ok2)

    def test_protected_collocation(self):
        ok, why = lingo._post_check_v3("He entered into a contract with the company.",
                                       "He entered a contract with the company.")
        self.assertFalse(ok)
        self.assertTrue(why.startswith("protected_collocation"))
        # 屈折变化允许：looking forward to 改 seeing 放行
        ok2, _ = lingo._post_check_v3("I am looking forward to see you.",
                                      "I am looking forward to seeing you.")
        self.assertTrue(ok2)

    def test_perfect_with_past_time(self):
        # 不规则过去分词表钉死（bought/gone 不靠 ed/en 后缀）
        ok, why = lingo.post_check_correction("I have went there yesterday.",
                                              "I have gone there yesterday.")
        self.assertFalse(ok)
        self.assertEqual(why, "perfect_with_past_time")
        ok2, why2 = lingo.post_check_correction("I bought it yesterday.",
                                                "I have bought it yesterday.")
        self.assertFalse(ok2)
        self.assertEqual(why2, "perfect_with_past_time")

    def test_canonical_why_english_residue(self):
        # 解释性英文残留 → 整条丢弃
        self.assertEqual(lingo.canonical_why("about the problem", "the problem",
                                             "介词 about 不适合于 this con"), "")
        # why 引用 fragment/fix 里的词 → 放行
        self.assertTrue(lingo.canonical_why("want order", "want to order",
                                            "want 后接动词要加 to"))
        # 纯英文 why（无中文）→ 拒
        self.assertEqual(lingo.canonical_why("a", "an", "article needed here"), "")


class ChatGuardR7Test(unittest.TestCase):
    """FIX-R7-08：对话回复护栏（纯函数）。"""

    def test_guard_non_english(self):
        kind, cleaned = lingo.guard_chat_reply("当然可以，很高兴你来到这里！")
        self.assertEqual(kind, "non_english")
        self.assertEqual(cleaned, "")
        # 少量中文 + 英文为主 → 放行
        kind2, cleaned2 = lingo.guard_chat_reply("Hello! 你好")
        self.assertEqual(kind2, "")
        self.assertEqual(cleaned2, "Hello! 你好")

    def test_guard_meta_ai(self):
        kind, _ = lingo.guard_chat_reply("As an AI, I can't order drinks for you.")
        self.assertEqual(kind, "meta_ai")
        kind2, _ = lingo.guard_chat_reply("I am a language model and I cannot drink.")
        self.assertEqual(kind2, "meta_ai")

    def test_guard_empty(self):
        self.assertEqual(lingo.guard_chat_reply("   "), ("empty", ""))

    def test_guard_too_long_truncates_on_sentence(self):
        text = " ".join(f"Sentence number {i} is fine." for i in range(1, 7))  # 6 句
        kind, cleaned = lingo.guard_chat_reply(text)
        self.assertEqual(kind, "too_long")
        # 前 3 句、句边界截断、不截半词
        self.assertTrue(cleaned.endswith("."))
        self.assertLessEqual(len(cleaned), 280)
        self.assertIn("Sentence number 3", cleaned)
        self.assertNotIn("number 4", cleaned)

    def test_guard_switch_exists(self):
        self.assertTrue(lingo._CHAT_GUARD_ON)   # 回滚口径：改 False 即透传


class R714RulePatchTest(unittest.TestCase):
    """FIX-R7-14：高频漏检补丁 8 条 + 干净语料零命中。"""

    def test_positive_controls(self):
        cases = [
            ("You had better to go now.", ["had better"]),
            ("That's a good news for us.", ["good news"]),
            ("I am living here since 2010.", ["have been living"]),
            ("The captain, together with his crew, are coming tonight.", ["is"]),
            ("I very like this coffee.", ["really like"]),
            ("She is good at swim.", ["good at swimming"]),
        ]
        for src, want in cases:
            rows = lingo.grammar_rules(src)
            self.assertTrue(rows, f"应命中：{src}")
            fixes = " ".join(r["fix"] for r in rows).lower()
            for w in want:
                self.assertIn(w, fixes, f"{src} 缺 {w}：{rows}")

    def test_guarded_negative(self):
        # Professor Smith 主语单数 → 该改 is（smith 不以 s 结尾，护栏放行）
        rows = lingo.grammar_rules("Professor Smith, together with his students, are coming.")
        self.assertTrue(rows)
        self.assertIn("is", rows[0]["fix"].lower())
        # 复数主语（以 s 结尾）→ 护栏跳过，不误改
        rows2 = lingo.grammar_rules("The students, together with the teacher, are coming.")
        self.assertFalse(any("is coming" in r["fix"] for r in rows2))
        # good at + 集合外名词（tennis）→ 不动
        rows3 = lingo.grammar_rules("He is good at tennis.")
        self.assertFalse(rows3)

    def test_gerund_helper(self):
        self.assertEqual(lingo._gerund("swim"), "swimming")
        self.assertEqual(lingo._gerund("live"), "living")
        self.assertEqual(lingo._gerund("lie"), "lying")
        self.assertEqual(lingo._gerund("play"), "playing")

    def test_clean_sentences_not_touched(self):
        """FEAT-R7-01 冻结语料：40 句干净句，规则层必须零命中（钉死误报）。"""
        self.assertTrue(CLEAN_JSONL.exists(), "grammar_clean.jsonl 应存在")
        lines = [json.loads(l) for l in CLEAN_JSONL.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertGreaterEqual(len(lines), 40)
        for row in lines:
            sent = row.get("text") or row.get("sentence") or ""
            self.assertEqual(lingo.grammar_rules(sent), [], f"干净句被误命中：{sent}")

    def test_ambig_noun_not_verb(self):
        """FIX-R7-01：need/want/like… 后的高频名词不得被当动词加 to。"""
        for w in ("help", "rest", "work", "sleep", "change", "check", "pay", "call"):
            for subj in ("I", "He"):
                rows = lingo.grammar_rules(f"{subj} need {w}.")
                self.assertFalse(any(r.get("cat") == "verb_pattern" and " to " in r["fix"]
                                     for r in rows), f"{subj} need {w} 误加 to")
        # 正对照：need to 结构不变
        self.assertEqual(lingo.grammar_rules("He needs to help me."), [])

    def test_irregular_past_not_third_person(self):
        """put/cut/set/read 不规则过去式不得被当成三单动词加 -s。"""
        for v in ("put", "cut", "set", "read"):
            for subj in ("He", "She", "It"):
                rows = lingo.grammar_rules(f"{subj} {v} a book yesterday.")
                self.assertFalse(any("books" in r["fix"] or f"{v}s" in r["fix"] for r in rows))
        # will read 后原形正确 → 零命中
        self.assertEqual(lingo.grammar_rules("He will read a book."), [])


class R717PrepositionTest(unittest.TestCase):
    """FIX-R7-17 / FIX-R7-04：介词类规则收窄与扩展。"""

    def test_discuss_about_all_forms(self):
        for form in ("discuss", "discusses", "discussed", "discussing"):
            rows = lingo.grammar_rules(f"They {form} about the plan.")
            self.assertTrue(rows, f"{form} about 应命中")
            self.assertNotIn("about", rows[0]["fix"])

    def test_enter_in_narrowed(self):
        # enter in → enter 保留（原形）
        rows = lingo.grammar_rules("He enter in the room.")
        self.assertTrue(rows)
        self.assertIn("enter", [r["fix"] for r in rows])
        # enter into 是正确搭配 → 不再规则化（后校验 v3 兜底）
        rows2 = lingo.grammar_rules("He entered into a contract.")
        self.assertFalse(any(r["fix"] == "enter" for r in rows2))

    def test_explain_person(self):
        rows = lingo.grammar_rules("Please explain me this word.")
        self.assertTrue(rows)
        self.assertIn("explain to", rows[0]["fix"])


if __name__ == "__main__":
    unittest.main()