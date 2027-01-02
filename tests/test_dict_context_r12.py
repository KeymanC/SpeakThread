# -*- coding: utf-8 -*-
"""v0.7.22（审计 B1/B3/B5）：语境选义规则命中 + 人工审校抢先 + 习语离线 + 词数上限。

覆盖：
  1) sense_hints：无 LLM（不传 chooser）时 match colors / present meeting /
     mean word / bank river / spring hot 按句子关键词选中正确义项
  2) lookup_override_candidates：overrides 精确形优先 + 词形还原（ran→run），
     未收录词 → None；人工审校词条在 /api/llm/define 抢在 vocab/ECDICT 之前
  3) 习语离线小词典：a piece of cake / break the ice / let the cat out of the bag
     都是 offline_dict 命中（含「习语」字样），不再依赖 LLM
  4) 词数上限 10：let the cat out of the bag（7 词）→ 200；
     11 词 / >80 字符 → 400 INVALID_FIELD（define 与 feedback 同口径）

运行：runtime\\python\\python.exe -m pytest tests\\test_dict_context_r12.py -q
"""
import json
import os
import re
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

import dict_store as ds  # noqa: E402


# ---------------------------------------------------------------------------
# 1) 语境选义：规则命中（纯 dict_store 层，无 LLM）
# ---------------------------------------------------------------------------
class SenseHintTest(unittest.TestCase):
    """sense_hints 规则：句子小写后命中任一关键词 → 选中含 sense_contains 的义项。
    这些词的多义项来自 overrides.json（人工审校）或 gz 词典，测试只断言
    「选中了正确义项」，不绑定具体数据文件。"""

    CASES = [
        # (word, sentence, 期望义项包含)
        ("match", "I want to match colors for the two photos.", "相配"),
        ("present", "She will present the meeting agenda tomorrow.", "出席"),
        ("mean", "What does this word mean?", "意思是"),
        ("bank", "We sat on the river bank and watched the water.", "岸"),
        ("spring", "I love the hot spring here.", "温泉"),
    ]

    def test_rule_hit_selects_right_sense(self):
        for word, sentence, needle in self.CASES:
            hit = ds.lookup(word)
            self.assertIsNotNone(hit, f"{word} 应命中离线词典")
            # 义项按「；」拆分（与 _split_senses 口径一致）再走规则选义
            senses = [s.strip() for s in re.split(r"[；;]", hit.get("meaning", "") or "") if s.strip()]
            self.assertGreaterEqual(len(senses), 1, f"{word} 义项为空")
            idx = ds.pick_sense_index(word, senses, sentence, None)
            self.assertGreaterEqual(idx, 0)
            self.assertIn(needle, senses[idx],
                          f"{word}/{sentence} → senses[{idx}]={senses[idx]}")

    def test_mean_two_senses_disambiguate(self):
        # mean 的两个义项：「意思是」vs「刻薄」——语境句决定选哪个
        hit = ds.lookup("mean")
        self.assertIsNotNone(hit)
        senses = [s.strip() for s in re.split(r"[；;]", hit.get("meaning", "") or "") if s.strip()]
        self.assertGreaterEqual(len(senses), 2, f"mean 应至少两个义项：{senses}")
        idx1 = ds.pick_sense_index("mean", senses, "What does this word mean?", None)
        self.assertIn("意思", senses[idx1])
        idx2 = ds.pick_sense_index("mean", senses, "Don't be so mean to your sister.", None)
        self.assertIn("刻薄", senses[idx2])

    def test_sense_hints_file_loads(self):
        # 回归：_sense_hints 曾因 _hints_cache 局部赋值抛 UnboundLocalError
        # 被外层 except 吞掉、静默返回 {}——规则层整层失效。断言真的加载到了规则。
        hints = ds._sense_hints()
        self.assertGreater(len(hints), 0, "sense_hints.json 应被加载")
        for w in ("match", "present", "mean", "bank", "spring"):
            self.assertIn(w, hints, f"{w} 规则缺失")
            self.assertTrue(all(isinstance(h, dict) for h in hints[w]))

    def test_pick_sense_index_no_llm_fallback_zero(self):
        # chooser=None / 抛错 / 越界 → 0（第一义项），绝不接受候选之外的义项
        senses = ["v. 检查；核对", "n. 账单；支票"]
        self.assertEqual(ds.pick_sense_index("check", senses, "check the bill", None), 0)


# ---------------------------------------------------------------------------
# 2) 人工审校抢先（审计 B1）：lookup_override_candidates + define 端点
# ---------------------------------------------------------------------------
class OverridePrecedenceTest(unittest.TestCase):
    def test_lookup_override_candidates_exact_and_lemma(self):
        # 精确形：check/spring/light/left 直接命中
        for w in ("check", "spring", "light", "left"):
            hit = ds.lookup_override_candidates(w)
            self.assertIsNotNone(hit, w)
            self.assertEqual(hit["matchedWord"], w)
            self.assertTrue(hit["m"], w)
        # 词形还原：ran → run（overrides 收录 run 吗？收录的是 ran 本身；
        # 但 lookup_override_candidates 对 ran 走精确形①即命中）
        hit = ds.lookup_override_candidates("ran")
        self.assertIsNotNone(hit)
        self.assertIn("跑", hit["m"])
        # 未收录词 → None
        self.assertIsNone(ds.lookup_override_candidates("zzqqxx"))
        self.assertIsNone(ds.lookup_override_candidates(""))

    def test_lookup_override_legacy_shape(self):
        # 旧 lookup_override（v0.7.20 预备）仍可用：命中 → dict，未命中 → None
        hit = ds.lookup_override("check")
        self.assertIsNotNone(hit)
        self.assertIn("检查", hit["m"])
        self.assertIsNone(ds.lookup_override("zzqqxx"))


# ---------------------------------------------------------------------------
# 3) 习语离线小词典（审计 B3）：不再 llm_unavailable
# ---------------------------------------------------------------------------
class IdiomOfflineTest(unittest.TestCase):
    IDIOMS = {
        "a piece of cake": "小菜一碟",
        "break the ice": "打破僵局",
        "let the cat out of the bag": "泄露秘密",
        "hit the hay": "睡觉",
        "under the weather": "不舒服",
        "cost an arm and a leg": "昂贵",
        "on the same page": "一致",
        "in the loop": "知情",
        "cut corners": "捷径",
        "call it a day": "收工",
        "take it easy": "放松",
        "make sense": "有道理",
        "look forward to": "期待",
        "get used to": "习惯",
        "figure out": "弄清",
        "find out": "查明",
        "give up": "放弃",
        "pick up": "捡起",
        "set up": "建立",
        "turn down": "调低",
        "look up": "查阅",
        "wake up": "醒来",
        "get along with": "相处",
        "keep in touch": "联系",
        "in the end": "最后",
        "at the end of the day": "归根结底",
        "by the way": "顺便",
        "as soon as possible": "尽快",
        "as far as i know": "就我所知",
        "put up with": "忍受",
        "hang out": "闲逛",
        "on the house": "免费",
        "run into": "撞上",
        "in the long run": "长远",
    }

    def test_all_curated_idioms_hit_offline(self):
        for phrase, needle in self.IDIOMS.items():
            hit = ds.lookup(phrase)
            self.assertIsNotNone(hit, f"{phrase} 应离线命中")
            self.assertEqual(hit["source"], "offline_dict")
            self.assertIn(needle, hit["meaning"], f"{phrase} → {hit['meaning']}")

    def test_idiom_meaning_has_idiom_tag(self):
        # 含空格的习语：meaning 应带「习语」标注（_validate_idiom_meaning 口径）
        for phrase in ("a piece of cake", "break the ice", "let the cat out of the bag"):
            hit = ds.lookup(phrase)
            self.assertIsNotNone(hit)
            self.assertIn("习语", hit["meaning"], f"{phrase} → {hit['meaning']}")


# ---------------------------------------------------------------------------
# 4) 词数上限 10（审计 B3）：HTTP 端点契约
# ---------------------------------------------------------------------------
from server import Server, Handler  # noqa: E402
import users as users_mod  # noqa: E402


def _req(base, method, path, body=None, token=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token:
        headers["X-User-Token"] = token
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class WordLimitTenTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            leftovers = [u for u in reg["users"] if str(u.get("name", "")).startswith("词数上限v0722")]
            if leftovers:
                reg["users"] = [u for u in reg["users"] if u["id"] not in {x["id"] for x in leftovers}]
                users_mod.save_registry(reg)
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "词数上限v0722"})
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
            import shutil
            shutil.rmtree(d)

    def _define(self, body):
        return _req(self.base, "POST", "/api/llm/define", body, token=self.token)

    def test_seven_word_idiom_goes_through_offline(self):
        # let the cat out of the bag（7 词）→ 200 且 offline_dict 命中习语义项
        def boom(*a, **k):
            raise AssertionError("离线命中不得调用 LLM")
        with patch("api.routes_post.llm_chat", boom):
            d, c = self._define({"word": "let the cat out of the bag",
                                 "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 200, d)
        self.assertTrue(d.get("found"))
        self.assertEqual(d.get("source"), "offline_dict")
        self.assertIn("习语", d.get("meaning", ""))
        self.assertIn("泄露", d.get("meaning", ""))

    def test_eleven_words_400(self):
        d, c = self._define({"word": "a b c d e f g h i j k",
                             "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 400)
        self.assertEqual(d.get("code"), "INVALID_FIELD")
        self.assertIn("10", d.get("error") or "")

    def test_over_80_chars_400(self):
        # 90 个字母（无空格，9 词内但 >80 字符）→ 400
        d, c = self._define({"word": "w" * 90, "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 400)
        self.assertEqual(d.get("code"), "INVALID_FIELD")
        self.assertIn("80", d.get("error") or "")

    def test_feedback_same_limit(self):
        # feedback 与 define 同口径：11 词 → 400
        d, c = _req(self.base, "POST", "/api/llm/define/feedback",
                    {"word": "a b c d e f g h i j k", "verdict": "bad",
                     "endpoint": "http://127.0.0.1:8080"}, token=self.token)
        self.assertEqual(c, 400)
        self.assertIn("10", d.get("error") or "")

    def test_override_beats_vocab(self):
        # 人工审校词（check）在 define 端点抢在 vocab/ECDICT 之前：
        # overrides 的义项（含「核对」）必须出现在响应里
        def boom(*a, **k):
            raise AssertionError("人工审校命中不得调用 LLM")
        with patch("api.routes_post.llm_chat", boom):
            d, c = self._define({"word": "check", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 200, d)
        self.assertTrue(d.get("found"))
        self.assertEqual(d.get("source"), "offline_dict")
        self.assertIn("核对", d.get("meaning", ""), d)


if __name__ == "__main__":
    unittest.main()