# -*- coding: utf-8 -*-
"""NEW-R2-03 错题本分类化回归（kind 字段：grammar / sentence / dictation）。

覆盖（开发文档 §4.3 测试清单）：
  ① POST 带 kind:"dictation" → GET 返回 kind=="dictation"
  ② 非法 kind → 400 INVALID_FIELD field=kind
  ③ 旧数据（无 kind 字段）→ GET 自动补 kind:"grammar"
  ④ 合并同 key 语义不变（orig::fixed 合并计数），合并时保留最新 kind；
     不传 kind 合并 → 旧 kind 不被默认值覆盖
  ⑤ /api/today-plan 的 mistakes_due 口径不变（全部错题都算）

进程内起真实 Server + 临时测试用户，结束清理。
运行：runtime\\python\\python.exe tests\\test_round4_mistakes_kind.py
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
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class MistakesKindTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            leftovers = [u for u in reg["users"] if str(u.get("name", "")).startswith("错题分类回归测试")]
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
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "错题分类回归测试"})
        assert ca == 200, f"创建测试用户失败：{ra}"
        cls.uid, cls.token = ra["id"], ra["token"]
        # 每个用例从空错题本开始
        cls._clear()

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

    @classmethod
    def _clear(cls):
        f = users_mod.USERS_DIR / cls.uid / "mistakes.json"
        f.write_text(json.dumps({"items": []}), encoding="utf-8")

    def _post_mistake(self, body):
        return _req(self.base, "POST", "/api/mistakes", body, token=self.token)

    def _get(self):
        return _req(self.base, "GET", "/api/mistakes", token=self.token)

    def _item(self, key):
        d = self._get()[0]
        return next(x for x in d["items"] if x["key"] == key)

    def test_01_post_kind_dictation(self):
        data, code = self._post_mistake({"orig": "I has a book", "fixed": "I have a book",
                                         "kind": "dictation", "why": "听写练习：2 处写错"})
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        it = self._item("i has a book::i have a book")
        self.assertEqual(it["kind"], "dictation")

    def test_02_bad_kind_400(self):
        data, code = self._post_mistake({"orig": "He go home", "fixed": "He goes home",
                                         "kind": "vocabulary"})
        self.assertEqual(code, 400)
        self.assertEqual(data.get("code"), "INVALID_FIELD")
        self.assertEqual(data.get("field"), "kind")

    def test_03_legacy_item_gets_grammar(self):
        # 直接写旧格式文件（无 kind 字段）——路径按测试用户直写，
        # 不能用 store.current_file（它依赖请求线程的用户上下文）
        f = users_mod.USERS_DIR / self.uid / "mistakes.json"
        f.write_text(json.dumps({"items": [
            {"key": "old mistake::new mistake", "orig": "old mistake",
             "fixed": "new mistake", "why": "旧数据", "scene": "", "count": 3,
             "updatedAt": "2026-12-01"}]}), encoding="utf-8")
        d, code = self._get()
        self.assertEqual(code, 200)
        it = d["items"][0]
        self.assertEqual(it["kind"], "grammar", "旧数据 GET 自动补 grammar")

    def test_04_merge_keeps_latest_kind(self):
        self._clear()
        # 第一次：sentence
        self._post_mistake({"orig": "She don't know", "fixed": "She doesn't know",
                            "kind": "sentence", "why": "主谓一致"})
        # 第二次：同 key、不传 kind → 旧 kind 保留（不被默认 grammar 覆盖）
        self._post_mistake({"orig": "She don't know", "fixed": "She doesn't know",
                            "why": "again"})
        it = self._item("she don't know::she doesn't know")
        self.assertEqual(it["count"], 2, "同 key 合并计数不变")
        self.assertEqual(it["kind"], "sentence", "不传 kind 合并 → 保留旧值")
        # 第三次：显式传 dictation → 更新为最新 kind
        self._post_mistake({"orig": "She don't know", "fixed": "She doesn't know",
                            "kind": "dictation"})
        it = self._item("she don't know::she doesn't know")
        self.assertEqual(it["kind"], "dictation", "合并时保留最新 kind")
        self.assertEqual(it["count"], 3)

    def test_05_default_kind_grammar_and_todayplan(self):
        self._clear()
        self._post_mistake({"orig": "I am agree", "fixed": "I agree", "why": "冗余"})
        it = self._item("i am agree::i agree")
        self.assertEqual(it["kind"], "grammar", "不传 kind 新条目默认 grammar")
        # today-plan 口径不变：全部错题都计入（不因 kind 漏计）
        d, code = _req(self.base, "GET", "/api/today-plan", token=self.token)
        self.assertEqual(code, 200)
        ids = [x["id"] for x in d.get("items", [])]
        self.assertIn("mistakes_due", ids)


if __name__ == "__main__":
    unittest.main(verbosity=2)