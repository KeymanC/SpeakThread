# -*- coding: utf-8 -*-
"""FIX-17 契约测试：词汇任务「按词」口径。

验收映射：
- 复习 1 张卡点「认识」立即 day.words_reviewed=1（刷新不丢）→ test_01
- 首页「新学 10 个单词」进度 1/10 … 10/10 → test_02
- sets 语义对齐：rounds_vocab 与 sets 双写、history 同步 → test_03
- 非法字段拒绝（0~200 之外）→ test_04
- 旧数据兼容：只有 reviewed/sets 时 today-plan 回退旧口径 → test_05
（中途关标签页的 sendBeacon 补报属前端行为，此处验证后端按词累计不丢——
 每卡独立 POST 即「关页重开进度保留到上一张卡」的后端半边）

运行： runtime\\python\\python.exe tests\\test_fix17_words.py
（进程内起真实 Server + 临时测试用户，结束后清理，不污染真实数据）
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

from server import Server, Handler          # noqa: E402
import users as users_mod                    # noqa: E402
from store import today_date                 # noqa: E402


def _get(base, path, token=None):
    req = urllib.request.Request(base + path,
                                 headers={"X-User-Token": token} if token else {})
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


def _post(base, path, body, token=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          **({"X-User-Token": token} if token else {})})
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class Fix17WordsTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        t = threading.Thread(target=cls.server.serve_forever, daemon=True)
        t.start()
        rec = json.loads(urllib.request.urlopen(urllib.request.Request(
            cls.base + "/api/users", data=json.dumps({"name": "FIX17按词口径测试"}).encode(),
            headers={"Content-Type": "application/json"})).read())
        cls.uid, cls.token = rec["id"], rec["token"]
        # 共享词表前 2 个词标记为「到期」→ today-plan 出现 review_due 任务；
        # 其余 640 词无 SRS 记录 → learn_new 任务（target=10）
        vocab = json.loads((ROOT / "data" / "vocab.json").read_text(encoding="utf-8-sig"))["words"]
        udir = users_mod.USERS_DIR / cls.uid
        udir.mkdir(parents=True, exist_ok=True)
        reviews = {}
        for w in vocab[:2]:
            reviews[w["w"]] = {"level": 2, "misses": 0, "interval": 4,
                               "due": "2020-01-01", "lastResult": "know",
                               "lastSeen": "2020-01-01"}
        (udir / "reviews.json").write_text(json.dumps(reviews, ensure_ascii=False),
                                           encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        reg_file = users_mod.REGISTRY_FILE
        reg = json.loads(reg_file.read_text(encoding="utf-8"))
        reg["users"] = [u for u in reg["users"] if u.get("id") != cls.uid]
        users_mod.save_registry(reg)
        import shutil
        d = users_mod.USERS_DIR / cls.uid
        if d.exists():
            shutil.rmtree(d)

    def _item(self, plan, item_id):
        return next((it for it in plan["items"] if it["id"] == item_id), None)

    def test_01_words_reviewed_persisted(self):
        """验收：复习 1 张卡（按词上报 1）→ day.words_reviewed=1，刷新不丢；
        today-plan review_due.done=1；且纯按词上报也触发打卡（streak）"""
        d, code = _post(self.base, "/api/progress",
                        {"activity": "vocab", "words_reviewed": 1}, self.token)
        self.assertEqual(code, 200)
        # 「刷新」= 重新 GET：后端已持久化
        g, code = _get(self.base, "/api/progress?lite=1", self.token)
        self.assertEqual(code, 200)
        day = g["progress"]["day"]
        self.assertEqual(day.get("words_reviewed"), 1)
        self.assertIn(today_date(), (day.get("streak") or {}).get("days") or [])
        plan, code = _get(self.base, "/api/today-plan", self.token)
        self.assertEqual(code, 200)
        it = self._item(plan, "review_due")
        self.assertIsNotNone(it, "2 个到期词应生成 review_due 任务")
        self.assertEqual(it["target"], 2)
        self.assertEqual(it["done"], 1)

    def test_02_words_new_progress(self):
        """验收：首页「新学 10 个单词」进度 1/10 … 10/10（done 单位=词，封顶 target）"""
        for _ in range(3):
            d, code = _post(self.base, "/api/progress",
                            {"activity": "vocab", "words_new": 1}, self.token)
            self.assertEqual(code, 200)
        g, _ = _get(self.base, "/api/progress?lite=1", self.token)
        self.assertEqual(g["progress"]["day"].get("words_new"), 3)
        plan, code = _get(self.base, "/api/today-plan", self.token)
        self.assertEqual(code, 200)
        it = self._item(plan, "learn_new")
        self.assertIsNotNone(it)
        self.assertEqual(it["target"], 10)   # min(640 新词, 10)
        self.assertEqual(it["done"], 3)      # 1/10 口径
        # 再报 9 个 → 累计 12 → done 封顶 10（10/10 达标）
        d, code = _post(self.base, "/api/progress",
                        {"activity": "vocab", "words_new": 9}, self.token)
        self.assertEqual(code, 200)
        plan, _ = _get(self.base, "/api/today-plan", self.token)
        it = self._item(plan, "learn_new")
        self.assertEqual(it["done"], 10)

    def test_03_rounds_vocab_mirror(self):
        """sets（复习轮数）双写 rounds_vocab：day 与 history 都有新字段，sets 保留兼容"""
        d, code = _post(self.base, "/api/progress",
                        {"activity": "vocab", "sets": 1, "mins": 0.5}, self.token)
        self.assertEqual(code, 200)
        g, code = _get(self.base, "/api/progress", self.token)   # 不带 lite → 有 history
        self.assertEqual(code, 200)
        day = g["progress"]["day"]
        self.assertEqual(day.get("sets"), 1)
        self.assertEqual(day.get("rounds_vocab"), 1)
        hist = g["progress"].get("history", {}).get(today_date()) or {}
        self.assertEqual(hist.get("rounds_vocab"), 1)
        self.assertEqual(hist.get("sets"), 1)
        self.assertEqual(hist.get("words_reviewed"), 1)   # test_01 的值仍在
        self.assertEqual(hist.get("words_new"), 12)       # test_02 的值仍在

    def test_04_invalid_words_rejected(self):
        """words_reviewed / words_new 越界或非整数 → 400 INVALID_FIELD（不静默吞）"""
        d, code = _post(self.base, "/api/progress",
                        {"activity": "vocab", "words_reviewed": -1}, self.token)
        self.assertEqual(code, 400)
        self.assertEqual(d.get("code"), "INVALID_FIELD")
        d, code = _post(self.base, "/api/progress",
                        {"activity": "vocab", "words_new": 999}, self.token)
        self.assertEqual(code, 400)
        d, code = _post(self.base, "/api/progress",
                        {"activity": "vocab", "words_reviewed": "abc"}, self.token)
        self.assertEqual(code, 400)

    def test_05_legacy_fallback(self):
        """旧数据兼容：day 只有 reviewed/sets（无 words_*）→ today-plan 回退旧口径
        （review_due.done=reviewed、learn_new.done=sets），不显示 0"""
        udir = users_mod.USERS_DIR / self.uid
        legacy = {
            "day": {"date": today_date(), "mins": 1, "rounds": 0,
                    "sets": 3, "reviewed": 2, "listen_rounds": 0},
            "mins": 1, "sets": 3, "rounds": 0,
        }
        (udir / "progress.json").write_text(json.dumps(legacy, ensure_ascii=False),
                                            encoding="utf-8")
        plan, code = _get(self.base, "/api/today-plan", self.token)
        self.assertEqual(code, 200)
        it = self._item(plan, "review_due")
        self.assertIsNotNone(it)
        self.assertEqual(it["done"], 2)    # 回退 day.reviewed
        it = self._item(plan, "learn_new")
        self.assertIsNotNone(it)
        self.assertEqual(it["done"], 3)    # 回退 day.sets（旧口径）


if __name__ == "__main__":
    unittest.main(verbosity=2)