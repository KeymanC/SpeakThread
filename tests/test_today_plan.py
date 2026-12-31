# -*- coding: utf-8 -*-
"""FIX-16 契约测试：今日任务——错题重练 done 累计、goal 分钟参数化。

运行： runtime\\python\\python.exe tests\\test_today_plan.py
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


class TodayPlanTest(unittest.TestCase):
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
            cls.base + "/api/users", data=json.dumps({"name": "FIX16任务测试"}).encode(),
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

    def _item(self, plan, item_id):
        return next((it for it in plan["items"] if it["id"] == item_id), None)

    def test_01_mistakes_done_after_retry(self):
        """验收：重练 1 条错题后 /api/today-plan mistakes_due.done=1、completed 增加。
        （答错也算练过且错题当天仍到期；答对会把 due 推到未来、任务自然消失——SRS 既有语义）"""
        d, code = _post(self.base, "/api/mistakes",
                        {"orig": "he want go to school", "fixed": "he wants to go to school"},
                        self.token)
        self.assertEqual(code, 200)
        m, code = _get(self.base, "/api/mistakes", self.token)
        self.assertEqual(code, 200)
        mid = m["items"][0]["id"]
        # 重练前 done=0
        plan, code = _get(self.base, "/api/today-plan", self.token)
        self.assertEqual(code, 200)
        it = self._item(plan, "mistakes_due")
        self.assertIsNotNone(it)
        self.assertEqual(it["done"], 0)
        completed_before = plan["completed"]
        # 有效重练一次（答错——也算练过，错题当天仍到期，任务保留且 done+1）
        r, code = _post(self.base, "/api/mistakes/retry",
                        {"id": mid, "answer": "he wanted to go to school"}, self.token)
        self.assertEqual(code, 200)
        self.assertFalse(r["correct"])
        plan, code = _get(self.base, "/api/today-plan", self.token)
        self.assertEqual(code, 200)
        it = self._item(plan, "mistakes_due")
        self.assertIsNotNone(it, "答错后错题当天仍到期，任务应保留")
        self.assertEqual(it["done"], 1)
        self.assertEqual(plan["completed"], completed_before + 1)

    def test_01b_correct_answer_retires_task(self):
        """答对 → SRS 升级、due 推到未来 → 当日任务消失（既有语义回归）"""
        d, code = _post(self.base, "/api/mistakes",
                        {"orig": "i is happy", "fixed": "I am happy"}, self.token)
        self.assertEqual(code, 200)
        m, _ = _get(self.base, "/api/mistakes", self.token)
        mid = next(x["id"] for x in m["items"] if x["fixed"] == "I am happy")
        r, code = _post(self.base, "/api/mistakes/retry",
                        {"id": mid, "answer": "I am happy"}, self.token)
        self.assertEqual(code, 200)
        self.assertTrue(r["correct"])
        plan, _ = _get(self.base, "/api/today-plan", self.token)
        # 该条错题已不到期；done 仍被其它错题（test_01 的）计入
        it = self._item(plan, "mistakes_due")
        self.assertIsNotNone(it)
        self.assertGreaterEqual(it["done"], 1)

    def test_02_goal_param(self):
        """验收：学 12 分钟 + 目标 10 → goal_min 10/10；缺省 25 → 常驻该项（FIX-R2-10），done=12"""
        d, code = _post(self.base, "/api/progress", {"activity": "chat", "mins": 12}, self.token)
        self.assertEqual(code, 200)
        plan, code = _get(self.base, "/api/today-plan?goal=10", self.token)
        self.assertEqual(code, 200)
        it = self._item(plan, "goal_min")
        self.assertIsNotNone(it, "goal=10 时 12 分钟应出现达标项")
        self.assertEqual(it["target"], 10)
        self.assertEqual(it["done"], 10)
        self.assertIn("10 分钟", it["title"])
        # FIX-R2-10：时长任务常驻——缺省 25 未达标也出现该项（done=12，只变勾不新增行）
        plan, code = _get(self.base, "/api/today-plan", self.token)
        self.assertEqual(code, 200)
        it2 = self._item(plan, "goal_min")
        self.assertIsNotNone(it2, "FIX-R2-10：goal_min 常驻，不再只在达标后出现")
        self.assertEqual(it2["target"], 25)
        self.assertEqual(it2["done"], 12)

    def test_03_invalid_goal_fallback(self):
        """非法 goal（超范围/非数字）→ 静默回缺省 25，接口仍 200"""
        for bad in ("goal=999", "goal=abc", "goal="):
            plan, code = _get(self.base, f"/api/today-plan?{bad}", self.token)
            self.assertEqual(code, 200)
            self.assertIn("items", plan)

    def test_04_retry_counts_wrong_answer(self):
        """答错也算练过（mistakes_retried 累计，不要求答对）"""
        d, code = _post(self.base, "/api/mistakes",
                        {"orig": "i am agree", "fixed": "I agree"}, self.token)
        self.assertEqual(code, 200)
        m, _ = _get(self.base, "/api/mistakes", self.token)
        mid = next(x["id"] for x in m["items"] if x["fixed"] == "I agree")
        r, code = _post(self.base, "/api/mistakes/retry",
                        {"id": mid, "answer": "i agree too"}, self.token)
        self.assertEqual(code, 200)   # 答错也 200（判分参考分）
        self.assertFalse(r["correct"])
        plan, _ = _get(self.base, "/api/today-plan", self.token)
        it = self._item(plan, "mistakes_due")
        self.assertGreaterEqual(it["done"], 1)


if __name__ == "__main__":
    unittest.main()