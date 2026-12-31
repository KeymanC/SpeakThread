# -*- coding: utf-8 -*-
"""FIX-R6-07（v0.7.13）听写按句去重契约测试：
- 带 dictation_sentence_id → dictation_rounds = 今日不同句子数（同句重写不重复计）
- 不带 id（旧前端）→ 保持旧累加口径
- 返回体新增 dictation_ids（只增字段）
- sid 与 dictation_rounds 同报时 sid 口径优先

运行：runtime\\python\\python.exe -m pytest tests\\test_r6_progress.py -q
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


class ProgressR6DedupTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None
    uid2 = None
    token2 = None
    created = []

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        for name in ("DictDedupA", "DictDedupB"):
            r, c = _req(cls.base, "POST", "/api/users", {"name": name})
            assert c == 200, f"创建测试用户失败：{r}"
            cls.created.append((r["id"], r["token"]))
        cls.uid, cls.token = cls.created[0]
        cls.uid2, cls.token2 = cls.created[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        reg_file = users_mod.REGISTRY_FILE
        if reg_file.exists():
            reg = json.loads(reg_file.read_text(encoding="utf-8"))
            ids = {x[0] for x in cls.created}
            reg["users"] = [u for u in reg["users"] if u.get("id") not in ids]
            users_mod.save_registry(reg)
        for uid, _ in cls.created:
            shutil.rmtree(users_mod.USERS_DIR / uid, ignore_errors=True)

    def _progress(self, body, token=None):
        r, c = _req(self.base, "POST", "/api/progress", body, token or self.token)
        self.assertEqual(c, 200, f"预期 200，实际 {c}：{r}")
        return r

    def test_01_sid_counted_once(self):
        """同一句重写再提交 → 仍算 1 句；返回体带 dictation_ids。"""
        r1 = self._progress({"dictation_sentence_id": "s1", "dictation_rounds": 1})
        self.assertEqual(r1["dictation_ids"], ["s1"])
        self.assertEqual(r1["progress"]["day"]["dictation_rounds"], 1)
        r2 = self._progress({"dictation_sentence_id": "s1", "dictation_rounds": 1})
        self.assertEqual(r2["dictation_ids"], ["s1"], "同句重复提交不应新增")
        self.assertEqual(r2["progress"]["day"]["dictation_rounds"], 1)

    def test_02_new_sentence_counts(self):
        r = self._progress({"dictation_sentence_id": "s2", "dictation_rounds": 1})
        self.assertEqual(r["progress"]["day"]["dictation_rounds"], 2)
        self.assertEqual(sorted(r["dictation_ids"]), ["s1", "s2"])

    def test_03_legacy_no_sid_accumulates(self):
        """旧前端不带 id → 旧累加口径（B 用户独立计数）。"""
        r1 = self._progress({"dictation_rounds": 2}, token=self.token2)
        self.assertEqual(r1["progress"]["day"]["dictation_rounds"], 2)
        self.assertEqual(r1["dictation_ids"], [])
        r2 = self._progress({"dictation_rounds": 1}, token=self.token2)
        self.assertEqual(r2["progress"]["day"]["dictation_rounds"], 3)

    def test_04_sid_takes_precedence_over_rounds(self):
        """sid 与 dictation_rounds 同报 → sid 口径优先（A 用户当前已有 s1/s2）。"""
        r = self._progress({"dictation_sentence_id": "s1", "dictation_rounds": 9})
        self.assertEqual(r["progress"]["day"]["dictation_rounds"], 2,
                         "带 id 时不应再累加 dictation_rounds 数字")


if __name__ == "__main__":
    unittest.main(verbosity=2)