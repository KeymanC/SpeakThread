# -*- coding: utf-8 -*-
"""FIX-R9-WP4（P1-04）：内置离线词典数据层（data/dict/en_zh.mini.json.gz，ECDICT 裁剪版）。

背景：点词查词完全依赖本地 LLM，模型未加载/输出不可靠时用户只能看到
「未核实释义」的尴尬文案。修复：内置 ECDICT（MIT）裁剪质检词典（46004 词），
/api/llm/define 顺序 = vocab → glossary → 离线词典 → LLM（带词性护栏）→ unverified；
LLM 释义增加词性护栏（_pos_guard，不合规走重试而非直接采信）。

用例（文档 §4.3）：
  1) test_dict_data_shipped        数据文件随仓库发布、可加载、含 ECDICT/MIT 署名
  2) test_dict_license_files      许可登记：data/dict/LICENSE-ECDICT.txt + THIRD_PARTY_NOTICES
  3) test_single_word_hit         admire 命中：音标 + 中文释义 + source=offline_dict（LLM 不调用）
  4) test_lemma_and_phrase        屈折归一（studies→study）、短语（goes off→go off、jet lag）
  5) test_miss_returns_none       未收录词不命中（宁可漏检不可错给）
  6) test_pos_guard               词性护栏：curiosity 拒绝编造词性、基础形 v. 保留、全违规判不合格
  7) test_http_offline_dict_hits  HTTP 级：词典词 200 source=offline_dict 且不调 LLM
  8) test_http_rollback_switch    回滚开关：_DICT_STORE_ENABLED=False → 词典词回到 LLM 路径
  9) test_http_unverified_chain   未收录词 + LLM 失败 → unverified（v0.7.15 兜底语义不破坏）
运行：runtime\\python\\python.exe -m pytest tests\\test_offline_dict_r9.py -q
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

from server import Server, Handler              # noqa: E402
from api import routes_post                     # noqa: E402  走包路径（handler 同款 import），mock 才打到同一模块实例
import dict_store                               # noqa: E402


def _post_define(base, body):
    req = urllib.request.Request(base + "/api/llm/define",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


class DictDataTest(unittest.TestCase):
    def test_1_dict_data_shipped(self):
        p = ROOT / "data" / "dict" / "en_zh.mini.json.gz"
        self.assertTrue(p.exists(), "离线词典数据必须随仓库发布")
        entries, meta = dict_store.dict_stats()   # 返回 (条目数, 元信息)
        self.assertIn("ECDICT", meta["source"])
        self.assertIn("MIT", meta["source"])
        self.assertGreater(entries, 40000)

    def test_2_dict_license_files(self):
        lic = ROOT / "data" / "dict" / "LICENSE-ECDICT.txt"
        self.assertTrue(lic.exists())
        self.assertIn("MIT", lic.read_text(encoding="utf-8"))
        notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("ECDICT", notices)
        self.assertIn("en_zh.mini.json.gz", notices)

    def test_3_single_word_hit(self):
        d = dict_store.lookup("admire")
        self.assertIsNotNone(d)
        self.assertEqual(d["source"], "offline_dict")
        self.assertTrue(d["phonetic"].startswith("/"), "音标不能为空")
        self.assertRegex(d["meaning"], r"[\u4e00-\u9fff]", "释义必须有中文")

    def test_4_lemma_and_phrase(self):
        s = dict_store.lookup("studies")
        self.assertIsNotNone(s)
        # R10-WP3 §4.2：word 回显查询词、matchedWord 是实际命中词条（原词精确 > 还原）
        self.assertEqual(s["word"], "studies")
        self.assertEqual(s["matchedWord"], "study", "屈折变形必须归一到基础形")
        g = dict_store.lookup("goes off")
        self.assertIsNotNone(g)
        self.assertIn("phr.", g["meaning"])
        j = dict_store.lookup("jet lag")
        self.assertIsNotNone(j, "短语表要覆盖高频习语（词频裁剪曾漏掉 jet lag）")
        self.assertRegex(j["meaning"], r"[\u4e00-\u9fff]")

    def test_5_miss_returns_none(self):
        self.assertIsNone(dict_store.lookup("zizzle"))
        self.assertIsNone(dict_store.lookup("asdfghjkl"))
        self.assertIsNone(dict_store.lookup(""))
        self.assertIsNone(dict_store.lookup(None))

    def test_5b_data_size_bound(self):
        # docs §2.4.5：词条 ≥ 45000、gzip ≤ 8 MB
        entries, _ = dict_store.dict_stats()
        self.assertGreaterEqual(entries, 45000)
        size = (ROOT / "data" / "dict" / "en_zh.mini.json.gz").stat().st_size
        self.assertLess(size, 8 * 1024 * 1024, f"gz {size/1048576:.1f}MB 超过 8MB 上限")

    def test_5c_lookup_common(self):
        # docs §2.4.5：8 个评审常用词全部命中且词性前缀合法
        for w in ["admire", "resilience", "nevertheless", "overwhelmed",
                  "awkward", "ambition", "commute", "gratitude"]:
            r = dict_store.lookup(w)
            self.assertIsNotNone(r, f"{w} 未命中")
            self.assertRegex(r["meaning"], r"^(n|v|adj|adv|prep|pron|conj|phr)\. ", f"{w} 词性前缀不合法: {r['meaning']}")

    def test_5d_lookup_phrasal(self):
        # docs §2.4.5：8 个短语动词全命中；make up 含「编造/弥补/化妆」、run out of 含「用完」
        for w in ["go off", "make up", "run out of", "get over",
                  "pull off", "end up", "come up with", "put off"]:
            r = dict_store.lookup(w)
            self.assertIsNotNone(r, f"{w} 未命中")
        self.assertRegex(dict_store.lookup("make up")["meaning"], r"编造|弥补|化妆")
        self.assertIn("用完", dict_store.lookup("run out of")["meaning"])

    def test_5e_lookup_lemma(self):
        # docs §2.4.5：不规则/规则变形归一（R10-WP3：断言移到 matchedWord，word 回显查询词）
        self.assertEqual(dict_store.lookup("went")["matchedWord"], "go")
        self.assertEqual(dict_store.lookup("studies")["matchedWord"], "study")
        self.assertEqual(dict_store.lookup("running")["word"], "running")  # 原词本身收录，优先原词
        self.assertEqual(dict_store.lookup("took")["matchedWord"], "take")
        self.assertEqual(dict_store.lookup("children")["word"], "children")  # 原词收录，优先原词

    def test_5f_ed_word_prefers_direct_entry(self):
        # FIX-R9-WP4：-ed 词优先命中原词条（relieved=adj.「宽慰的」），不得还原成
        # relieve 的动词义（评审 R9-P1-2 实测错误）；且结果确定性（旧版 set 顺序抖动）
        for _ in range(3):
            r = dict_store.lookup("relieved")
            self.assertIsNotNone(r)
            self.assertTrue(r["meaning"].startswith("adj."), r["meaning"])
            self.assertEqual(r["matchedWord"], "relieved", "原词精确命中，不得走 lemma 还原")
            self.assertEqual(r["morphology"], "", "精确命中无词形标注")

    def test_5g_phrase_patch_fallback_r10(self):
        # R10-WP3 §4.4：gz 未收录的补丁短语走 _PHRASE_PATCHES（值是纯义项字符串，
        # 旧版直接 .get 会 AttributeError 崩溃）；overrides.json 缺失/坏文件不阻断
        r = dict_store.lookup("hit the sack")
        self.assertIsNotNone(r, "补丁短语未收录 gz 时必须由 _PHRASE_PATCHES 兜底")
        self.assertIn("睡觉", r["meaning"])
        self.assertEqual(r["matchedWord"], "hit the sack")
        # 短语变体阶段：goes off → go off（gz 收录），带词形标注
        g = dict_store.lookup("goes off")
        self.assertIsNotNone(g)
        self.assertEqual(g["matchedWord"], "go off")
        self.assertTrue(g["lemma"])
        # 人工覆盖层文件在位且结构合法（可为空）
        ov = json.loads((ROOT / "data" / "dict" / "overrides.json").read_text(encoding="utf-8"))
        self.assertIsInstance(ov.get("overrides"), dict)

    def test_6_pos_guard(self):
        # 名词词只允许 n./phr.——拒绝编造词性（宁缺毋错）
        self.assertEqual(routes_post._pos_guard("curiosity", "n. 好奇心；adj. 好奇的"), "n. 好奇心")
        # 动词词只允许 v./phr.
        self.assertEqual(routes_post._pos_guard("apologize", "v. 道歉；n. 道歉"), "v. 道歉")
        # 全部词性都不合规 → 整条判不合格（走重试/兜底），不半截返回
        self.assertIsNone(routes_post._pos_guard("frustrated", "v. 失望的；n. 失望"))
        # 合法多词性保留（-ed 词允许 adj./v.）
        self.assertEqual(routes_post._pos_guard("relieved", "adj. 宽慰的；v. 缓解"), "adj. 宽慰的；v. 缓解")
        # 基础形（词典词）允许 v./phr. 且重复释义去重
        self.assertEqual(routes_post._pos_guard("admire", "v. 钦佩；v. 钦佩；v. 赞赏"), "v. 钦佩；v. 赞赏")


class HttpTest(unittest.TestCase):
    server = None
    base = None
    _orig_llm = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        t = threading.Thread(target=cls.server.serve_forever, daemon=True)
        t.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        routes_post.llm_chat = cls._orig_llm

    def test_7_http_offline_dict_hits(self):
        # 词典词直接出卡：LLM 置为炸弹，证明完全不经 LLM
        def boom(*a, **k):
            raise AssertionError("离线词典命中时不得调用 LLM")
        routes_post.llm_chat = boom
        code, d = _post_define(self.base, {"word": "admire", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200)
        self.assertIs(d["found"], True)
        self.assertEqual(d["source"], "offline_dict")
        self.assertTrue(d["phonetic"])
        # 变形/短语同样命中
        code, d2 = _post_define(self.base, {"word": "goes off", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200)
        self.assertEqual(d2["source"], "offline_dict")
        self.assertIn("phr.", d2["meaning"])

    def test_8_http_rollback_switch(self):
        # 回滚开关：关掉后词典词回到旧路径（LLM），接口契约不变
        orig = routes_post._DICT_STORE_ENABLED
        routes_post.llm_chat = lambda *a, **k: '{"phonetic":"","meaning":"v. 钦佩","example":""}'
        try:
            routes_post._DICT_STORE_ENABLED = False
            code, d = _post_define(self.base, {"word": "admire", "endpoint": "http://127.0.0.1:8080"})
            self.assertEqual(code, 200)
            self.assertNotEqual(d.get("source"), "offline_dict")
        finally:
            routes_post._DICT_STORE_ENABLED = orig

    def test_9_http_unverified_chain(self):
        # 未收录词 + LLM 输出不可解析 → unverified 200（v0.7.15 兜底语义不破坏；
        # 真异常走 502 UPSTREAM_ERROR，那是 test_dict_quality 的既有契约，不在此重复）
        routes_post.llm_chat = lambda *a, **k: "sorry I cannot help"
        code, d = _post_define(self.base, {"word": "glorp", "endpoint": "http://127.0.0.1:8080"})
        self.assertEqual(code, 200)
        self.assertFalse(d["found"])
        self.assertEqual(d.get("reason"), "unverified")


if __name__ == "__main__":
    unittest.main()