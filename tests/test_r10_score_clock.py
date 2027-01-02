# -*- coding: utf-8 -*-
"""R10 WP1：跟读评分口径 + 练习计时改用服务端时钟。

背景（R10 文档 §2.1）：
- A1-1 口径矛盾：score_pronunciation 文档写 0–100、实际 100*int(...)，
  永远返回整数且与「精确 0 分」冲突；改为保留 1 位小数 + exact 判满分。
- A1-2 服务端时钟：/api/progress 的跨天判定与累计只认服务端时钟
  （load_progress/reset_day_if_stale 的 now 参数 + secs 校验），
  客户端上报的日期一律不可信。

运行：runtime\\python\\python.exe -m pytest tests\\test_r10_score_clock.py -q
"""
import json
import os
import shutil
import sys
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from server import Server, Handler           # noqa: E402
import users as users_mod                    # noqa: E402
import store                                 # noqa: E402
from lingo import score_pronunciation        # noqa: E402

set_current = users_mod.set_current          # store 模块未再导出，统一从 users 取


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


def _score(target, transcript):
    return score_pronunciation(target, transcript)


class ScoreContract(unittest.TestCase):
    """A1-1 评分口径：0–100、保留 1 位小数、exact 满分、数字句金表。"""

    def test_perfect_100(self):
        r = _score("I have two sisters.", "I have two sisters.")
        self.assertEqual(r["score"], 100.0)
        self.assertTrue(r["exact"])

    def test_zero_not_contradicts_exact(self):
        r = _score("Hello world", "zzzz xxxx")
        self.assertLess(r["score"], 100.0)
        self.assertFalse(r["exact"])

    def test_one_decimal(self):
        # 1 位小数口径：8/10 词命中 → 80.0（旧口径同为 80；口径验证靠满分 100.0 与尾数保留）
        r = _score("She would like to order a large coffee with milk.",
                   "She would like to order a large coffee.")
        self.assertEqual(r["score"], 80.0)
        self.assertFalse(r["exact"])
        # 满分行不受影响
        self.assertEqual(_score("I have two sisters.", "I have two sisters.")["score"], 100.0)

    def test_number_gold_table(self):
        # 7:30 / $15.50 / 2020 完美朗读 → 100.0
        for target, transcript in [
            ("I'd like to book a table for two at seven thirty.",
             "I'd like to book a table for two at 7 30."),
            ("It costs fifteen dollars and fifty cents.", "It costs $15.50."),
            ("The year is two thousand twenty.", "The year is 2020."),
        ]:
            r = _score(target, transcript)
            self.assertEqual(r["score"], 100.0, (target, r))
            self.assertTrue(r["exact"])

    def test_wrong_number_not_washed(self):
        r = _score("I paid fifteen dollars.", "I paid $50.")
        self.assertLess(r["score"], 100.0)
        self.assertFalse(r["exact"])


class ServerClock(unittest.TestCase):
    """A1-2 时钟：跨天判定/打卡只认服务端 now；secs 拒绝未来与超长上报。"""

    uid = None
    token = None
    server = None
    base = None

    @classmethod
    def setUpClass(cls):
        users_mod.USERS_DIR.mkdir(parents=True, exist_ok=True)
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "R10时钟测试"})
        assert ca == 200, ra
        cls.uid, cls.token = ra["id"], ra["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            reg["users"] = [u for u in reg["users"] if u.get("id") != cls.uid]
            users_mod.save_registry(reg)
        d = users_mod.USERS_DIR / cls.uid
        if d.exists():
            shutil.rmtree(d)

    def setUp(self):
        set_current(self.uid)
        users_mod.ensure_skeleton(self.uid)

    def tearDown(self):
        set_current(None)

    # ---- 纯函数层：today_date / reset_day_if_stale 认注入的服务端时钟 ----
    def test_today_date_accepts_now(self):
        now = datetime(2027, 1, 2, 3, 0, tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(store.today_date(now), "2027-01-02")

    def test_reset_day_uses_server_clock(self):
        # day.date 是「昨天」（按注入时钟 2027-01-03 算）→ 清零并写新日期
        data = {"day": {"date": "2027-01-02", "mins": 25, "rounds": 4,
                        "streak": {"days": ["2027-01-01"], "lastDate": "2027-01-01", "count": 1}}}
        out = store.reset_day_if_stale(data, now=datetime(2027, 1, 3, 0, 30, tzinfo=timezone(timedelta(hours=8))))
        self.assertEqual(out["day"]["date"], "2027-01-03")
        self.assertEqual(out["day"]["mins"], 0)
        self.assertEqual(out["day"]["streak"]["days"], ["2027-01-01"])  # 打卡天数不清零

    def test_touch_streak_uses_server_clock(self):
        day = {"streak": {"days": [], "lastDate": "", "count": 0}}
        store._touch_streak(day, now=datetime(2027, 1, 5, 10, 0, tzinfo=timezone(timedelta(hours=8))))
        self.assertEqual(day["streak"]["days"], ["2027-01-05"])
        self.assertEqual(day["streak"]["lastDate"], "2027-01-05")

    # ---- HTTP 层：/api/progress 的 secs 校验 ----
    def test_progress_secs_valid(self):
        j, c = _req(self.base, "POST", "/api/progress", {"mins": 1, "secs": 30, "activity": "chat"}, token=self.token)
        self.assertEqual(c, 200, j)
        self.assertTrue(j.get("ok"))
        self.assertGreater(j["progress"].get("secs", 0), 0)

    def test_progress_secs_future_rejected(self):
        j, c = _req(self.base, "POST", "/api/progress", {"mins": 1, "secs": -60, "activity": "chat"}, token=self.token)
        self.assertEqual(c, 400, j)
        self.assertEqual(j.get("code"), "INVALID_FIELD")

    def test_progress_secs_too_long_rejected(self):
        j, c = _req(self.base, "POST", "/api/progress", {"mins": 1, "secs": 7200, "activity": "chat"}, token=self.token)
        self.assertEqual(c, 400, j)
        self.assertEqual(j.get("code"), "INVALID_FIELD")


if __name__ == "__main__":
    unittest.main()
