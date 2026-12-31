# -*- coding: utf-8 -*-
"""round4 契约测试：FIX-R2-04（达标口径统一）+ FIX-R2-10（时长任务常驻）。

运行： runtime\\python\\python.exe tests\\test_round4_goal_todayplan.py
（进程内起真实 Server + 临时测试用户，结束后清理，不污染真实数据；
 直接改写 progress.json 的 day/history 造数，避免 POST 累加的副作用）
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


class GoalTodayPlanTest(unittest.TestCase):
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
            cls.base + "/api/users", data=json.dumps({"name": "R4达标口径测试"}).encode(),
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

    def _seed_today(self, mins=0.0, rounds=0):
        """造数：day.mins 与 history[今天] 同步写入（today-plan 读 day、stats 读 history）"""
        today = datetime.date.today().isoformat()
        # 先触发一次真实写入，保证 progress.json 存在且结构完整
        _post(self.base, "/api/progress", {"activity": "chat", "mins": 0, "rounds": 0,
                                           "real_reply": False}, self.token)
        p = json.loads(self._progress_file().read_text(encoding="utf-8"))
        p.setdefault("day", {})["mins"] = mins
        p.setdefault("history", {})[today] = {"mins": mins, "rounds": rounds}
        self._progress_file().write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")

    # ---------- FIX-R2-04：周报达标口径 = 只看分钟 ----------
    def test_01_rounds_no_longer_met(self):
        """mins=1.29 / rounds=23 / goal=45 → goalMet False（旧口径 ≥3 轮也算达标，已废弃）"""
        self._seed_today(mins=1.29, rounds=23)
        s, code = _get(self.base, "/api/stats?range=7&goal=45", self.token)
        self.assertEqual(code, 200)
        self.assertFalse(s["days"][-1]["goalMet"])

    def test_02_minutes_boundary(self):
        """mins=45 → True；mins=44.9 → False（goal=45，边界只看分钟）"""
        self._seed_today(mins=45.0, rounds=0)
        s, _ = _get(self.base, "/api/stats?range=1&goal=45", self.token)
        self.assertTrue(s["days"][-1]["goalMet"])
        self._seed_today(mins=44.9, rounds=0)
        s2, _ = _get(self.base, "/api/stats?range=1&goal=45", self.token)
        self.assertFalse(s2["days"][-1]["goalMet"])

    def test_03_totals_untouched(self):
        """totals 聚合不受口径改动影响（mins/rounds 照实返回）"""
        self._seed_today(mins=1.29, rounds=23)
        s, code = _get(self.base, "/api/stats?range=1&goal=45", self.token)
        self.assertEqual(code, 200)
        self.assertAlmostEqual(s["totals"]["mins"], 1.29, places=2)
        self.assertEqual(s["totals"]["rounds"], 23)

    # ---------- FIX-R2-10：时长任务常驻 ----------
    def test_04_goal_min_always_present(self):
        """新用户 mins=0 → today-plan?goal=25 含 goal_min（done=0, target=25），任务清单不再中途变项"""
        self._seed_today(mins=0.0, rounds=0)
        plan, code = _get(self.base, "/api/today-plan?goal=25", self.token)
        self.assertEqual(code, 200)
        g = next((it for it in plan["items"] if it["id"] == "goal_min"), None)
        self.assertIsNotNone(g, "FIX-R2-10：goal_min 常驻")
        self.assertEqual(g["target"], 25)
        self.assertEqual(g["done"], 0)

    def test_05_goal_min_partial_and_capped(self):
        """mins=1.29 goal=45 → done=1；mins=60 goal=45 → done=45（封顶，只变勾不新增行）"""
        self._seed_today(mins=1.29, rounds=0)
        plan, _ = _get(self.base, "/api/today-plan?goal=45", self.token)
        g = next(it for it in plan["items"] if it["id"] == "goal_min")
        self.assertEqual(g["done"], 1)
        self.assertEqual(g["target"], 45)
        self._seed_today(mins=60.0, rounds=0)
        plan2, _ = _get(self.base, "/api/today-plan?goal=45", self.token)
        g2 = next(it for it in plan2["items"] if it["id"] == "goal_min")
        self.assertEqual(g2["done"], 45)  # 封顶
        self.assertGreaterEqual(plan2["completed"], 1)


if __name__ == "__main__":
    unittest.main()