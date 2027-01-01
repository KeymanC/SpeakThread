# -*- coding: utf-8 -*-
"""FIX-R6-03 / FEAT-R6-02（v0.7.13）查词链路测试：
- _meaning_senses 校验器 v2（去重 / 词性名堆砌拒 / 英文夹带拒 / 长度上限）
- _extract_first_json_obj 宽容 JSON 提取（旧贪婪 \\{.*\\} 拼两对象 → Extra data → 502 的回归护栏）
- 502 文案固定中文、不暴露上游异常原文
- /api/llm/define/feedback 反馈闭环：落盘 3 字段、负命中不打 LLM、按用户隔离

运行：runtime\\python\\python.exe -m pytest tests\\test_r6_define.py -q
"""
import json
import os
import sys
import shutil
import threading
import unittest
import urllib.request
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from api import routes_post as rp                # noqa: E402
from server import Server, Handler               # noqa: E402
import users as users_mod                        # noqa: E402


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


class TestMeaningSenses(unittest.TestCase):
    """校验器 v2 表驱动（routes_post._meaning_senses）。"""

    def test_dedupe_repeat_senses(self):
        """drink 型输出「n. 饮料；v. 喝」重复两遍 → 归一为一遍。"""
        self.assertEqual(rp._meaning_senses("n. 饮料；v. 喝；n. 饮料；v. 喝"),
                         "n. 饮料；v. 喝")

    def test_pos_name_dump_rejected(self):
        """「v. 动词；n. 名词」——去掉词性名后无实义 → 拒（宁缺毋错）。"""
        self.assertIsNone(rp._meaning_senses("v. 动词；n. 名词"))

    def test_single_pos_name_rejected(self):
        self.assertIsNone(rp._meaning_senses("v. 动词"))

    def test_english_leak_rejected(self):
        """释义里夹英文解释（[A-Za-z]{2,}）→ 不可信 → 拒。"""
        self.assertIsNone(rp._meaning_senses("n. 饮料 drink"))

    def test_overlong_sense_rejected(self):
        self.assertIsNone(rp._meaning_senses("n. " + "咖啡" * 20))

    def test_too_many_senses_rejected(self):
        self.assertIsNone(rp._meaning_senses(
            "n. 一杯；v. 喝；adj. 快乐的；adv. 经常地"))

    def test_total_length_rejected(self):
        s = "；".join(f"{p}. " + "今天天气不错适合出门散步去见朋友吃晚饭" for p in ("n", "v", "adj"))
        self.assertIsNone(rp._meaning_senses(s))

    def test_no_pos_head_rejected(self):
        self.assertIsNone(rp._meaning_senses("饮料"))

    def test_empty_rejected(self):
        self.assertIsNone(rp._meaning_senses(""))
        self.assertIsNone(rp._meaning_senses(None))

    def test_valid_normalized(self):
        """合格输出归一化：空白折叠、词性+实义保留。"""
        self.assertEqual(rp._meaning_senses("n.  灯 ； v.  点灯 "), "n. 灯；v. 点灯")

    def test_valid_multi_pos(self):
        self.assertEqual(rp._meaning_senses("n. 灯；adj. 轻的"), "n. 灯；adj. 轻的")


class TestExtractFirstJson(unittest.TestCase):
    def test_object_with_surrounding_text(self):
        self.assertEqual(rp._extract_first_json_obj('Sure! {"a": 1} 希望有帮助'), {"a": 1})

    def test_two_concatenated_objects_takes_first(self):
        """旧版 re.search(r"\\{.*\\}") 贪婪拼接两对象 → json.loads Extra data → 502 的护栏。"""
        self.assertEqual(rp._extract_first_json_obj('{"a": 1}{"b": 2}'), {"a": 1})

    def test_nested_braces(self):
        self.assertEqual(rp._extract_first_json_obj('prefix {"a": {"b": [1, 2]}} tail'),
                         {"a": {"b": [1, 2]}})

    def test_no_json_returns_none(self):
        self.assertIsNone(rp._extract_first_json_obj("完全不是 JSON 的回复"))
        self.assertIsNone(rp._extract_first_json_obj(""))


class DefineFeedbackR6Test(unittest.TestCase):
    """FEAT-R6-02 HTTP 闭环 + FIX-R6-03 502 文案（进程内起真实服务）。"""
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "查词R6反馈测试"})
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

    def _define(self, body, token=None):
        return _req(self.base, "POST", "/api/llm/define", body, token=token or self.token)

    def _boom(self, *a, **k):
        raise AssertionError("不应调用 LLM")

    def test_01_feedback_writes_three_fields(self):
        d, c = _req(self.base, "POST", "/api/llm/define/feedback",
                    {"word": "zzqqxx", "verdict": "bad", "meaning": "n. 乱码"}, self.token)
        self.assertEqual(c, 200, d)
        self.assertIs(d.get("ok"), True)
        p = users_mod.USERS_DIR / self.uid / "dict_feedback.json"
        self.assertTrue(p.exists())
        entries = json.loads(p.read_text(encoding="utf-8"))["entries"]
        self.assertEqual(len(entries), 1)
        # 只存 3 个字段——不存句子上下文（隐私口径）
        self.assertEqual(set(entries[0].keys()), {"word", "meaning", "at"})

    def test_02_same_word_feedback_no_duplicate(self):
        _req(self.base, "POST", "/api/llm/define/feedback",
             {"word": "zzqqww", "verdict": "bad"}, self.token)
        d, c = _req(self.base, "POST", "/api/llm/define/feedback",
                    {"word": "ZZQQWW", "verdict": "bad"}, self.token)   # 大小写折叠 → 替换
        self.assertEqual(c, 200)
        self.assertEqual(d.get("count"), 2, "zzqqxx + zzqqww，重复反馈应替换不追加")

    def test_03_feedback_word_not_redefined_via_llm(self):
        """反馈过的词再查 → found:false，不打 LLM（3B 不再重弹错义）。"""
        d, c = self._define({"word": "zzqqxx", "endpoint": "http://127.0.0.1:8080"})
        with patch("api.routes_post.llm_chat", self._boom):
            d, c = self._define({"word": "zzqqxx", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 200)
        self.assertIs(d.get("found"), False)
        self.assertEqual(d.get("reason"), "unverified")
        self.assertNotIn("meaning", d)

    def test_04_invalid_feedback_rejected(self):
        d, c = _req(self.base, "POST", "/api/llm/define/feedback",
                    {"word": "zzqqxx", "verdict": "good"}, self.token)
        self.assertEqual(c, 400, d)
        self.assertEqual(d.get("code"), "INVALID_FIELD")
        d, c = _req(self.base, "POST", "/api/llm/define/feedback",
                    {"word": "谢谢"}, self.token)
        self.assertEqual(c, 400)

    def test_05_upstream_502_fixed_wording(self):
        """FIX-R6-03：502 文案固定中文，上游异常原文只进日志。"""
        def boom(*a, **k):
            raise RuntimeError("connection refused: internal://10.0.0.9:8080/secret")
        with patch("api.routes_post.llm_chat", boom):
            d, c = self._define({"word": "qqzzvv", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 502)
        self.assertEqual(d.get("code"), "UPSTREAM_ERROR")
        self.assertEqual(d.get("error"), "查词服务暂时不可用，请稍后再试")
        self.assertNotIn("connection refused", json.dumps(d, ensure_ascii=False))

    def test_06_tolerant_json_and_dedupe_via_llm(self):
        """宽容提取 + 校验器归一化在真实链路里生效。"""
        def fake(*a, **k):
            return ('Sure, here you go: {"phonetic": "/x/", "meaning": "n. 灯；adj. 轻的；'
                    'n. 灯；adj. 轻的", "example": "I keep an xxqqzz on my desk."}  hope this helps!')
        with patch("api.routes_post.llm_chat", fake):
            d, c = self._define({"word": "xxqqzz", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(c, 200)
        self.assertIs(d.get("found"), True)
        self.assertEqual(d.get("meaning"), "n. 灯；adj. 轻的")
        self.assertEqual(d.get("source"), "llm")
        self.assertIn("xxqqzz", d.get("example", ""))

    def test_07_feedback_isolated_per_user(self):
        """别的用户没点过 👎 → 同一词照常走 LLM（反馈按 uid 隔离）。"""
        # FIX-R9-WP4（v0.7.16）：gadget 已收录离线词典 → 改用未收录的 quaxo 走 LLM 路径
        # （各测试文件用不同未收录词，避免进程内查词缓存串扰）
        rb, cb = _req(self.base, "POST", "/api/users", {"name": "查词R6隔离用户B"})
        assert cb == 200, rb
        def fake(*a, **k):
            return '{"phonetic": "", "meaning": "n. 小部件；n. 装置", "example": "This quaxo works well."}'
        with patch("api.routes_post.llm_chat", fake):
            d, c = self._define({"word": "quaxo", "endpoint": "http://127.0.0.1:8080"},
                                token=rb["token"])
        self.assertEqual(c, 200)
        self.assertIs(d.get("found"), True)
        self.assertEqual(d.get("meaning"), "n. 小部件；n. 装置")
        # 清理用户 B
        reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
        reg["users"] = [u for u in reg["users"] if u.get("id") != rb["id"]]
        users_mod.save_registry(reg)
        shutil.rmtree(users_mod.USERS_DIR / rb["id"], ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)