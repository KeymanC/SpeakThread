# -*- coding: utf-8 -*-
"""test_dict_store_r12.py — v0.7.20（审计 F3 / B1 预备）词典回归。

覆盖：
  1) _norm_phonetic：ECDICT 脏音标（ASCII 冒号长号 / 西里尔 ә / ASCII 撇号重音）
     归一为规范 IPA（ː / ə / ˈ）；空串保持 ""；已规范 IPA 原样通过。
  2) lookup 返回的 phonetic 字段经过 _norm_phonetic（运行时归一，不重建 gz）。
  3) lookup_override：只查人工审校覆盖（overrides.json），命中返回词条形状，
     未命中/空串/开关关闭 → None（v0.7.22 语境管线预备）。
运行：runtime\\python\\python.exe -m pytest tests\\test_dict_store_r12.py -q
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import dict_store  # noqa: E402


class NormPhoneticTest(unittest.TestCase):
    """_norm_phonetic 纯函数：保守归一，不动合法 IPA。"""

    def test_ascii_colon_length_to_ipa(self):
        # ECDICT 脏数据：/ri'li:vd/ → 长号 ː（ASCII 撇号同时归一为 ˈ）
        self.assertEqual(dict_store._norm_phonetic("/ri'li:vd/"), "/riˈliːvd/")

    def test_cyrillic_schwa_to_latin(self):
        # 西里尔 ә → 拉丁 ə（children 类脏音标）
        self.assertEqual(dict_store._norm_phonetic("/'tʃildrәn/"), "/ˈtʃildrən/")

    def test_ascii_apostrophe_stress(self):
        # ASCII 撇号重音 → ˈ（已有 ˈ 的不受影响）
        self.assertEqual(dict_store._norm_phonetic("/ri'liːvd/"), "/riˈliːvd/")
        self.assertEqual(dict_store._norm_phonetic("/ˈsiːk/"), "/ˈsiːk/")

    def test_combined_dirty_input(self):
        # 三种脏字符混在一起，一次归一
        self.assertEqual(dict_store._norm_phonetic("/ә'kwaɪk/"), "/əˈkwaɪk/")

    def test_empty_and_none(self):
        self.assertEqual(dict_store._norm_phonetic(""), "")
        self.assertEqual(dict_store._norm_phonetic(None), "")
        self.assertEqual(dict_store._norm_phonetic("   "), "")

    def test_legit_ipa_unchanged(self):
        # 已规范的 IPA 原样通过（含 ˈ ː ə 与常见符号）
        for p in ("/ˈsiːk/", "/wɜːrk/", "/əˈplaʊ/", "/bʊt/"):
            self.assertEqual(dict_store._norm_phonetic(p), p)


class LookupPhoneticTest(unittest.TestCase):
    """lookup 返回的 phonetic 必须经 _norm_phonetic（运行时归一）。
    注意：模块级懒加载缓存（_dict/_meta/_overrides）与 DICT_PATH 必须完整保存恢复，
    否则污染同会话其他测试（pytest 全套件下 test_dict_store_r9 依赖真实词典）。"""

    def setUp(self):
        self._saved = (dict_store._dict, dict_store._meta, dict_store._overrides,
                       dict_store.DICT_PATH, dict_store.OVERRIDES_PATH)
        dict_store._dict = None
        dict_store._meta = None
        dict_store._overrides = None

    def tearDown(self):
        (dict_store._dict, dict_store._meta, dict_store._overrides,
         dict_store.DICT_PATH, dict_store.OVERRIDES_PATH) = self._saved

    def test_lookup_phonetic_normalized(self):
        # 构造脏音标词条（模拟 ECDICT 裁剪数据），lookup 命中后 phonetic 已归一
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            import gzip
            p = Path(tmp) / "dict.json.gz"
            with gzip.open(p, "wt", encoding="utf-8") as f:
                json.dump({"entries": {"glorp": {"p": "/glɔ:p/", "m": "n. 测试词", "e": ""}},
                           "meta": {}}, f, ensure_ascii=False)
            dict_store.DICT_PATH = p
            dict_store.OVERRIDES_PATH = Path(tmp) / "absent.json"
            r = dict_store.lookup("glorp")
            self.assertIsNotNone(r)
            self.assertEqual(r["phonetic"], "/glɔːp/")
            self.assertNotIn(":", r["phonetic"])


class LookupOverrideTest(unittest.TestCase):
    """lookup_override：只查人工审校覆盖（overrides.json），不触发全表加载语义。"""

    def setUp(self):
        self._saved = (dict_store._dict, dict_store._meta, dict_store._overrides,
                       dict_store.DICT_PATH, dict_store.OVERRIDES_PATH)

    def tearDown(self):
        (dict_store._dict, dict_store._meta, dict_store._overrides,
         dict_store.DICT_PATH, dict_store.OVERRIDES_PATH) = self._saved
        dict_store._dict = None
        dict_store._meta = None
        dict_store._overrides = None

    def test_hit_returns_entry_shape(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            import gzip
            main = Path(tmp) / "dict.json.gz"
            with gzip.open(main, "wt", encoding="utf-8") as f:
                json.dump({"entries": {}, "meta": {}}, f, ensure_ascii=False)
            ov = Path(tmp) / "overrides.json"
            ov.write_text(json.dumps({"overrides": {
                "glorp": {"p": "/glɔːp/", "m": "n. 人工审校义项", "e": "Test."}}}),
                encoding="utf-8")
            dict_store.DICT_PATH = main
            dict_store.OVERRIDES_PATH = ov
            r = dict_store.lookup_override("glorp")
            self.assertIsNotNone(r)
            self.assertEqual(set(r.keys()), {"p", "m", "e"})
            self.assertEqual(r["m"], "n. 人工审校义项")

    def test_miss_returns_none(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            import gzip
            main = Path(tmp) / "dict.json.gz"
            with gzip.open(main, "wt", encoding="utf-8") as f:
                json.dump({"entries": {"other": {"p": "", "m": "x", "e": ""}}, "meta": {}}, f,
                          ensure_ascii=False)
            dict_store.DICT_PATH = main
            dict_store.OVERRIDES_PATH = Path(tmp) / "absent.json"
            self.assertIsNone(dict_store.lookup_override("glorp"))

    def test_empty_and_none_input(self):
        self.assertIsNone(dict_store.lookup_override(""))
        self.assertIsNone(dict_store.lookup_override(None))
        self.assertIsNone(dict_store.lookup_override("   "))

    def test_disabled_switch(self):
        orig = dict_store.DICT_STORE_ENABLED
        try:
            dict_store.DICT_STORE_ENABLED = False
            self.assertIsNone(dict_store.lookup_override("anything"))
        finally:
            dict_store.DICT_STORE_ENABLED = orig


if __name__ == "__main__":
    unittest.main()