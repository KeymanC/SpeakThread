# -*- coding: utf-8 -*-
"""R8 WP2 §2.3 错误分类契约测试（评审 P1-02 后端落地部分）。

覆盖：
  1. POST /api/mistakes：cat 必须过枚举（12 类）→ 非法 400；合法 cat + catSource
     入账后带 taxonomyVersion=2（推荐聚合只认 v2）；
  2. catSource 枚举校验（rule/llm/classifier/none）→ 非法 400；
  3. POST /api/weakness/events：事件统一盖 taxonomyVersion=2；
  4. tools/migrate_taxonomy_r8.py：旧条目补版本号 / 非法 cat 置空 / 幂等。

隔离口径同 test_weakness：import 前设 SPEAKTHREAD_DATA_DIR 到临时目录。
运行：runtime\\python\\python.exe -m pytest tests/test_taxonomy_r8_contract.py -q
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "tools"))
os.environ["LINGOLEAP_WARMUP"] = "0"
_tmp_data = Path(tempfile.mkdtemp(prefix="ll-taxonomy-"))
os.environ["SPEAKTHREAD_DATA_DIR"] = str(_tmp_data)

from server import Server, Handler           # noqa: E402
import users                                  # noqa: E402
import common                                 # noqa: E402
users.migrate_legacy()
# 注意：pytest 全套件下 DATA_DIR 由 conftest 统一绑定（会话级临时目录），
# 本文件顶层的 _tmp_data 只在单独运行时生效——读文件一律走 common.DATA_DIR。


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


class TaxonomyContractTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "契约测试"})
        assert ca == 200, f"创建测试用户失败：{ra}"
        cls.uid, cls.token = ra["id"], ra["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(_tmp_data, ignore_errors=True)

    def _user_file(self, name):
        return common.DATA_DIR / "users" / self.uid / name

    def _mistakes_file(self):
        return json.loads(self._user_file("mistakes.json").read_text(encoding="utf-8"))

    # ---------------- cat 枚举校验 ----------------

    def test_01_invalid_cat_rejected(self):
        j, c = _req(self.base, "POST", "/api/mistakes",
                    {"orig": "I goed home", "fixed": "I went home", "why": "x", "cat": "verb_collocation"},
                    token=self.token)
        self.assertEqual(c, 400)
        self.assertEqual(j.get("field"), "cat")

    def test_02_valid_cat_and_catSource_stored_v2(self):
        j, c = _req(self.base, "POST", "/api/mistakes",
                    {"orig": "I goed to the shop", "fixed": "I went to the shop",
                     "why": "过去式不正确", "cat": "past_tense", "catSource": "rule"},
                    token=self.token)
        self.assertEqual(c, 200)
        d = self._mistakes_file()
        it = next(x for x in d["items"] if x["key"].startswith("i goed"))
        self.assertEqual(it["cat"], "past_tense")
        self.assertEqual(it["catSource"], "rule")
        self.assertEqual(it["taxonomyVersion"], 2)

    def test_03_invalid_catSource_rejected(self):
        j, c = _req(self.base, "POST", "/api/mistakes",
                    {"orig": "a apple", "fixed": "an apple", "why": "x", "cat": "articles", "catSource": "guess"},
                    token=self.token)
        self.assertEqual(c, 400)
        self.assertEqual(j.get("field"), "catSource")

    def test_04_merge_keeps_v2(self):
        # 同条再错一次（带新 cat）→ 合并后仍是 v2
        _req(self.base, "POST", "/api/mistakes",
             {"orig": "I goed to the shop", "fixed": "I went to the shop",
              "why": "过去式不正确", "cat": "past_tense", "catSource": "rule"}, token=self.token)
        it = next(x for x in self._mistakes_file()["items"] if x["key"].startswith("i goed"))
        self.assertGreaterEqual(it["count"], 2)
        self.assertEqual(it["taxonomyVersion"], 2)

    # ---------------- 弱点事件盖 v2 ----------------

    def test_05_event_stamped_v2(self):
        j, c = _req(self.base, "POST", "/api/weakness/events",
                    {"type": "drill_done", "eventId": "tx_ev_001", "weakness": "past_tense", "correct": True},
                    token=self.token)
        self.assertEqual((c, j.get("ok")), (200, True))
        log = json.loads(self._user_file("weakness_log.json").read_text(encoding="utf-8"))
        ev = next(e for e in log["events"] if e["eventId"] == "tx_ev_001")
        self.assertEqual(ev.get("taxonomyVersion"), 2)


class MigrationScriptTest(unittest.TestCase):
    def test_migrate_stamps_and_nulls_idempotent(self):
        import migrate_taxonomy_r8 as mig
        tmp = Path(tempfile.mkdtemp(prefix="ll-mig-"))
        ud = tmp / "users" / "u_x"
        ud.mkdir(parents=True)
        legacy = {"items": [
            {"key": "a::b", "orig": "a", "fixed": "b", "cat": "past_tense"},          # 合法 cat → 保留+盖章
            {"key": "c::d", "orig": "c", "fixed": "d", "cat": "verb_collocation"},   # 非法 cat → 置空
            {"key": "e::f", "orig": "e", "fixed": "f"},                               # 无 cat → 盖章
            {"key": "g::h", "orig": "g", "fixed": "h", "cat": "articles", "taxonomyVersion": 2},  # 已是 v2 → 不动
        ]}
        (ud / "mistakes.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        (ud / "weakness.json").write_text(json.dumps(
            {"scoreCache": {"past_tense": {"score": 1}, "old_five_cat": {"score": 2}}}, ensure_ascii=False),
            encoding="utf-8")
        rc = mig.main(["--data-dir", str(tmp)])
        self.assertEqual(rc, 0)
        d = json.loads((ud / "mistakes.json").read_text(encoding="utf-8"))
        items = {x["key"]: x for x in d["items"]}
        self.assertEqual(items["a::b"]["taxonomyVersion"], 2)
        self.assertEqual(items["a::b"]["cat"], "past_tense")
        self.assertEqual(items["c::d"]["cat"], "")
        self.assertEqual(items["c::d"]["taxonomyVersion"], 2)
        self.assertEqual(items["e::f"]["taxonomyVersion"], 2)
        self.assertEqual(items["g::h"]["taxonomyVersion"], 2)
        sc = json.loads((ud / "weakness.json").read_text(encoding="utf-8"))["scoreCache"]
        self.assertNotIn("old_five_cat", sc)
        self.assertIn("past_tense", sc)
        # 幂等：再跑一次不改动（版本号已齐、无非法键）
        mig.main(["--data-dir", str(tmp)])
        d2 = json.loads((ud / "mistakes.json").read_text(encoding="utf-8"))
        self.assertEqual(d["items"], d2["items"])
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()