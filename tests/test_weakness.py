# -*- coding: utf-8 -*-
"""FEAT-02（弱点画像 2.0）接口契约测试：
GET /api/weakness/profile 四路信号聚合 + POST /api/weakness/events 幂等/衰减
+ POST /api/weakness/recompute + export/restore 的 weakness 段 + 用户隔离。

隔离口径同 test_lesson_runs：import 前设 SPEAKTHREAD_DATA_DIR 到临时目录，
全程零接触真实 data/；结束删临时目录。
运行：runtime\\python\\python.exe tests\\test_weakness.py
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
os.environ["LINGOLEAP_WARMUP"] = "0"
_tmp_data = Path(tempfile.mkdtemp(prefix="ll-weakness-"))
os.environ["SPEAKTHREAD_DATA_DIR"] = str(_tmp_data)

from server import Server, Handler           # noqa: E402
import users                                  # noqa: E402
users.migrate_legacy()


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


def _seed_user(base, token):
    """给测试用户铺四路信号：错题×2类、遗忘词、低分目标句、低分听读句。"""
    # 1) 语法错题：过去式（同条合并 count=2）+ 冠词
    # R8 §2.3：分类兜底已移除，画像只认自带 cat 的错题 → 种子按新契约带 cat+catSource
    _req(base, "POST", "/api/mistakes",
         {"orig": "I goed home", "fixed": "I went home", "why": "应用过去式",
          "cat": "past_tense", "catSource": "rule"}, token=token)
    _req(base, "POST", "/api/mistakes",
         {"orig": "I goed home", "fixed": "I went home", "why": "应用过去式",
          "cat": "past_tense", "catSource": "rule"}, token=token)
    _req(base, "POST", "/api/mistakes",
         {"orig": "a apple", "fixed": "an apple", "why": "冠词用 an",
          "cat": "articles", "catSource": "rule"}, token=token)
    # 2) SRS 遗忘：答 dont（level=0、misses=1、due=今天 → 计入）
    _req(base, "POST", "/api/reviews", {"word": "barista", "result": "dont"}, token=token)
    # 3) 课时记录：目标句低分（bestScore 70 < 85，advisory=false）
    _req(base, "POST", "/api/lesson-runs", {
        "id": "wk_run_000001", "courseId": "coffee", "lessonIdx": 0,
        "startedAt": "2026-12-30T11:52:00+08:00", "endedAt": "2026-12-30T12:01:00+08:00",
        "realRounds": 3, "durationMins": 8,
        "targets": [{"text": "Could I have a latte, please?", "bestScore": 70, "advisory": False}]},
        token=token)
    # 4) 听读低分句（score 40 < 70）
    _req(base, "POST", "/api/progress", {"listen_best": {"id": "wk_l1", "score": 40}}, token=token)


class WeaknessTest(unittest.TestCase):
    server = None
    base = None
    uid_a = None
    token_a = None
    token_b = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "弱点测试A"})
        assert ca == 200, f"创建测试用户 A 失败：{ra}"
        cls.uid_a, cls.token_a = ra["id"], ra["token"]
        rb, cb = _req(cls.base, "POST", "/api/users", {"name": "弱点测试B"})
        assert cb == 200, f"创建测试用户 B 失败：{rb}"
        cls.token_b = rb["token"]
        _seed_user(cls.base, cls.token_a)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(_tmp_data, ignore_errors=True)

    # ---------------- profile：四路信号聚合 ----------------

    def test_01_profile_signals(self):
        j, c = _req(self.base, "GET", "/api/weakness/profile", token=self.token_a)
        self.assertEqual(c, 200)
        self.assertTrue(j.get("hasSignals"))
        items = j.get("items") or []
        self.assertTrue(0 < len(items) <= 3)
        tags = {x["id"] for x in items}
        # 铺了 5 路信号，top3 必含过去式与冠词（分数最高的两类）
        self.assertIn("past_tense", tags)
        self.assertIn("articles", tags)
        for x in items:
            self.assertTrue(x.get("label"))
            self.assertGreater(x.get("score", 0), 0)
            self.assertTrue(x.get("reason"))
            task = x.get("task") or {}
            self.assertIn((task.get("action") or {}).get("kind"),
                          ("mistake_review", "review_due", "lesson_target", "listen_one"))
            self.assertGreater(int(task.get("minutes") or 0), 0)
            self.assertIn(task.get("cta"), ("#vocab", "#courses", "#listening"))

    def test_02_requires_login(self):
        j, c = _req(self.base, "GET", "/api/weakness/profile")
        self.assertEqual(c, 401)

    def test_03_user_isolation(self):
        j, c = _req(self.base, "GET", "/api/weakness/profile", token=self.token_b)
        self.assertEqual(c, 200)
        self.assertFalse(j.get("hasSignals"))   # B 没铺信号 → 空画像
        self.assertEqual(j.get("items"), [])

    # ---------------- events：校验 / 幂等 / 衰减 ----------------

    def test_04_event_validation(self):
        # 缺 eventId → 400
        j, c = _req(self.base, "POST", "/api/weakness/events",
                    {"type": "drill_done", "weakness": "past_tense", "correct": True},
                    token=self.token_a)
        self.assertEqual(c, 400)
        # 非法 type → 400
        j, c = _req(self.base, "POST", "/api/weakness/events",
                    {"type": "whatever", "eventId": "wk_ev_002", "weakness": "past_tense"},
                    token=self.token_a)
        self.assertEqual(c, 400)
        # 未知标签 → 400
        j, c = _req(self.base, "POST", "/api/weakness/events",
                    {"type": "drill_done", "eventId": "wk_ev_003", "weakness": "no_such_tag"},
                    token=self.token_a)
        self.assertEqual(c, 400)

    def test_05_event_idempotent(self):
        p = {"type": "drill_done", "eventId": "wk_ev_010", "weakness": "articles",
             "correct": True, "source": "today_focus"}
        j, c = _req(self.base, "POST", "/api/weakness/events", p, token=self.token_a)
        self.assertEqual(c, 200)
        self.assertTrue(j.get("ok"))
        self.assertFalse(j.get("duplicate"))
        j2, c2 = _req(self.base, "POST", "/api/weakness/events", p, token=self.token_a)
        self.assertEqual(c2, 200)
        self.assertTrue(j2.get("duplicate"))

    def test_06_decay_after_three_correct(self):
        # 连续 3 次做对 past_tense → 第 3 次返回 decay=0.5、streak 归零
        for i in range(3):
            j, c = _req(self.base, "POST", "/api/weakness/events",
                        {"type": "drill_done", "eventId": f"wk_ev_02{i}",
                         "weakness": "past_tense", "correct": True, "source": "today_focus"},
                        token=self.token_a)
            self.assertEqual(c, 200)
        sc = j.get("scoreCache") or {}
        self.assertEqual(sc.get("decay"), 0.5)
        self.assertEqual(sc.get("streak"), 0)
        # 答错一次 → streak 归零、decay 不变
        j, c = _req(self.base, "POST", "/api/weakness/events",
                    {"type": "drill_done", "eventId": "wk_ev_029",
                     "weakness": "articles", "correct": False, "source": "today_focus"},
                    token=self.token_a)
        self.assertEqual(c, 200)
        self.assertEqual((j.get("scoreCache") or {}).get("streak"), 0)

    # ---------------- recompute / 日志 / export ----------------

    def test_07_recompute_and_log(self):
        j, c = _req(self.base, "POST", "/api/weakness/recompute", {}, token=self.token_a)
        self.assertEqual(c, 200)
        self.assertTrue(j.get("hasSignals"))
        # 衰减生效：past_tense 若仍在 top3，分数应为原始的一半（2.0 → 1.0）
        pt = next((x for x in j.get("items") or [] if x["id"] == "past_tense"), None)
        if pt:
            self.assertEqual(pt.get("score"), 1.0)
        # 事件日志（最近 50 条视图）
        j, c = _req(self.base, "GET", "/api/weakness/log", token=self.token_a)
        self.assertEqual(c, 200)
        self.assertGreaterEqual(j.get("total"), 5)   # wk_ev_010 + 3 连对 + 1 答错（400 不入账）
        self.assertTrue(any(e.get("eventId") == "wk_ev_010" for e in j.get("events") or []))

    def test_08_export_contains_weakness(self):
        j, c = _req(self.base, "GET", "/api/export", token=self.token_a)
        self.assertEqual(c, 200)
        d = j.get("data") or {}
        self.assertIn("weakness", d)
        self.assertIn("weaknessLog", d)
        self.assertEqual((d["weakness"].get("scoreCache") or {}).get("past_tense", {}).get("decay"), 0.5)

    def test_09_restore_old_backup_ok(self):
        # 旧备份（无 weakness 段）→ 按空骨架落盘，不报 422
        j, c = _req(self.base, "POST", "/api/restore", {
            "format": "lingoleap-backup", "schemaVersion": 1,
            "data": {"progress": {}, "reviews": {}, "chats": []}}, token=self.token_a)
        self.assertEqual(c, 200)
        self.assertTrue(j.get("ok"))
        # 恢复后画像重算仍可用（信号被清 → 空画像不炸）
        j, c = _req(self.base, "GET", "/api/weakness/profile", token=self.token_a)
        self.assertEqual(c, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)