# -*- coding: utf-8 -*-
"""bug 修复轮回归：dict_store.py 已确认 bug。

1) _strip/_lemma_candidates 无条件剥 -es：makes→mak、takes→tak
   （docstring 承诺的 "takes care of→take care of" 实际产出 "tak care of"）。
2) load_dict 不捕获 UnicodeDecodeError：损坏 gz（合法 gzip、非法 UTF-8 字节）
   违反「文件损坏 → 空词典、不抛异常」契约，查词链路崩。
3) 发布顺序竞态：旧版先赋 _dict 再装 _overrides，并发首查的快路径线程
   可能看到 _dict 已就绪但 _overrides 仍为 None → 人工覆盖被静默丢掉。

运行：runtime\\python\\python.exe -m pytest tests\\test_dict_store_bugfix.py -q
"""
import gzip
import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import dict_store  # noqa: E402


class EsStripTest(unittest.TestCase):
    """-es 只在词干以嘶音结尾时剥离；makes/takes 类只剥 -s。"""

    def test_phrase_variants(self):
        self.assertIn("make up", dict_store._phrase_variants("makes up"))
        self.assertNotIn("mak up", dict_store._phrase_variants("makes up"))
        self.assertIn("go off", dict_store._phrase_variants("goes off"),
                      "goes（o+es）仍须剥 -es → go off")
        self.assertIn("watch tv", dict_store._phrase_variants("watches tv"))

    def test_lookup_makes_up(self):
        r = dict_store.lookup("makes up")
        self.assertIsNotNone(r, "makes up 应经短语变体命中 make up 词条")
        self.assertEqual(r["matchedWord"], "make up")

    def test_lemma_candidates_no_garbage(self):
        self.assertIn("make", dict_store._lemma_candidates("makes"))
        self.assertNotIn("mak", dict_store._lemma_candidates("makes"),
                         "垃圾候选不得进还原列表")
        self.assertIn("go", dict_store._lemma_candidates("goes"))
        self.assertIn("study", dict_store._lemma_candidates("studies"))


class _DictStoreStateTestBase(unittest.TestCase):
    """临时词典/覆盖文件 + 模块全局状态隔离（tearDown 原样恢复）。"""

    def setUp(self):
        self._saved = (dict_store._dict, dict_store._meta, dict_store._overrides,
                       dict_store.DICT_PATH, dict_store.OVERRIDES_PATH)
        self.tmp = Path(tempfile.mkdtemp(prefix="dictstore-bugfix-"))

    def tearDown(self):
        (dict_store._dict, dict_store._meta, dict_store._overrides,
         dict_store.DICT_PATH, dict_store.OVERRIDES_PATH) = self._saved

    def _reset(self):
        dict_store._dict = None
        dict_store._meta = None
        dict_store._overrides = None


class CorruptDictTest(_DictStoreStateTestBase):
    """损坏 gz（合法 gzip、非法 UTF-8）不得抛异常 → 空词典兜底。"""

    def test_bad_utf8_gz_no_raise(self):
        raw = b'{"entries": {"x": "\xff\xfe"}, "meta": {}}'
        p = self.tmp / "bad.json.gz"
        p.write_bytes(gzip.compress(raw))
        dict_store.DICT_PATH = p
        dict_store.OVERRIDES_PATH = self.tmp / "absent_overrides.json"
        self._reset()
        d = dict_store.load_dict()          # 旧版：UnicodeDecodeError 直接崩
        self.assertEqual(d, {})
        self.assertIsNone(dict_store.lookup("x"))


class OverridesPublishTest(_DictStoreStateTestBase):
    """overrides.json 在主词典装载后仍须生效；并发首查不得丢覆盖。"""

    def _setup_overrides(self):
        ov = self.tmp / "overrides.json"
        ov.write_text(json.dumps({"overrides": {"glorp": {"p": "", "m": "v. 测试覆盖", "e": ""}}}),
                      encoding="utf-8")
        # 主词典给最小合法 gz（lookup 在主词典为空时按设计提前返回 None，
        # 覆盖层依附主词典——竞态窗口只在「主词典已发布、覆盖未装好」时出现）
        main = self.tmp / "mini.json.gz"
        main.write_bytes(gzip.compress(json.dumps(
            {"entries": {"admire": {"p": "/ədˈmaɪə/", "m": "v. 钦佩", "e": ""}},
             "meta": {"source": "test"}}).encode("utf-8")))
        dict_store.DICT_PATH = main
        dict_store.OVERRIDES_PATH = ov
        self._reset()

    def test_overrides_applied_after_load(self):
        self._setup_overrides()
        r = dict_store.lookup("glorp")
        self.assertIsNotNone(r, "人工覆盖层必须在主词典装载后生效")
        self.assertEqual(r["meaning"], "v. 测试覆盖")
        self.assertEqual(r["source"], "offline_dict")

    def test_concurrent_first_load_never_drops_overrides(self):
        # 旧版竞态：快路径线程可能看到 _dict 已发布而 _overrides=None → 覆盖丢失。
        # 修复后 _dict 最后发布：任何看到 _dict 的线程必能看到 _overrides。
        self._setup_overrides()
        barrier = threading.Barrier(16)
        misses = []

        def worker():
            barrier.wait()
            if dict_store.lookup("glorp") is None:
                misses.append(threading.current_thread().name)

        threads = [threading.Thread(target=worker, name=f"w{i}") for i in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(misses, [], f"并发首查丢失人工覆盖：{misses}")


if __name__ == "__main__":
    unittest.main()
