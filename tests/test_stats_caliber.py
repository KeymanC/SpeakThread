# -*- coding: utf-8 -*-
"""FIX-15 契约测试：统计与周报口径——mins 不截断、听读/复习计入活跃、longestStreak 固化。

运行： runtime\\python\\python.exe tests\\test_stats_caliber.py
（进程内起真实 Server + 临时测试用户，结束后清理，不污染真实数据）
"""
import datetime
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


class StatsCaliberTest(unittest.TestCase):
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
            cls.base + "/api/users", data=json.dumps({"name": "FIX15口径测试"}).encode(),
            headers={"Content-Type": "application/json"})).read())
        cls.uid, cls.token = rec["id"], rec["token"]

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

    def _progress_file(self):
        return users_mod.USERS_DIR / self.uid / "progress.json"

    def test_01_mins_not_truncated(self):
        """验收：day.mins=2.37 → totals.mins=2.37、days[0].mins=2.37（不再 int 截断）"""
        d, code = _post(self.base, "/api/progress",
                        {"activity": "chat", "mins": 2.37, "rounds": 0, "real_reply": False},
                        self.token)
        self.assertEqual(code, 200)
        s, code = _get(self.base, "/api/stats?range=1", self.token)
        self.assertEqual(code, 200)
        self.assertEqual(s["totals"]["mins"], 2.37)
        self.assertEqual(s["days"][-1]["mins"], 2.37)   # range=1 → 只有今天一条

    def test_02_listen_only_counts_active(self):
        """验收：仅有 listen_rounds=1 的日期 activeDays 计 1"""
        d, code = _post(self.base, "/api/progress", {"listen_rounds": 1}, self.token)
        self.assertEqual(code, 200)
        s, code = _get(self.base, "/api/stats?range=1", self.token)
        self.assertEqual(code, 200)
        self.assertEqual(s["totals"]["activeDays"], 1)
        self.assertEqual(s["days"][-1]["listenRounds"], 1)

    def test_03_history_has_new_fields(self):
        """history 条目补写 listen_rounds / reviewed（旧读取方 .get 缺省 0 兼容）"""
        d, code = _post(self.base, "/api/progress",
                        {"activity": "vocab", "reviewed": 2, "mins": 1}, self.token)
        self.assertEqual(code, 200)
        p = json.loads(self._progress_file().read_text(encoding="utf-8"))
        today = datetime.date.today().isoformat()
        rec = p["history"][today]
        self.assertIn("listen_rounds", rec)
        self.assertIn("reviewed", rec)
        self.assertEqual(rec["reviewed"], 2)

    def test_04_longest_streak_persisted(self):
        """验收：打卡 5 天→断签→再打 1 天，streak.longest 仍为 5。
        模拟断签后的文件状态：streak.days 只剩 [昨天]，但写入时固化的
        longestStreak=5 必须让 stats 仍报 5（旧实现只算当前序列 → 1）。"""
        today = datetime.date.today()
        yesterday = (today - datetime.timedelta(days=1)).isoformat()
        p = json.loads(self._progress_file().read_text(encoding="utf-8"))
        p.setdefault("day", {})["streak"] = {"days": [yesterday], "lastDate": yesterday, "count": 1}
        p["longestStreak"] = 5
        self._progress_file().write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
        s, code = _get(self.base, "/api/stats?range=7", self.token)
        self.assertEqual(code, 200)
        self.assertEqual(s["streak"]["longest"], 5)

    def test_05_longest_streak_updated_on_write(self):
        """写入侧：有学习行为的 POST 后 progress.json 固化 longestStreak（≥ 当前连续天数）"""
        today = datetime.date.today()
        yesterday = (today - datetime.timedelta(days=1)).isoformat()
        p = json.loads(self._progress_file().read_text(encoding="utf-8"))
        p["day"]["streak"] = {"days": [yesterday, today.isoformat()],
                              "lastDate": today.isoformat(), "count": 2}
        self._progress_file().write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
        _post(self.base, "/api/progress", {"activity": "chat", "mins": 1, "rounds": 1,
                                           "real_reply": True}, self.token)
        p2 = json.loads(self._progress_file().read_text(encoding="utf-8"))
        self.assertGreaterEqual(int(p2.get("longestStreak") or 0), 2)

    def test_06_goal_met_minutes_only(self):
        """FIX-R2-04：达标唯一定义 = 当日学习分钟 ≥ 目标（与首页环/热力图同源）。
        旧口径「≥3 轮也算达标」已废弃：0 分钟 3 轮 → goalMet False"""
        _post(self.base, "/api/progress", {"activity": "chat", "rounds": 3, "real_reply": True},
              self.token)
        s, code = _get(self.base, "/api/stats?range=1&goal=25", self.token)
        self.assertEqual(code, 200)
        self.assertFalse(s["days"][-1]["goalMet"])  # 0 分钟，轮数不再冒充达标


if __name__ == "__main__":
    unittest.main()