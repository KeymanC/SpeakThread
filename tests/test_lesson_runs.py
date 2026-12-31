# -*- coding: utf-8 -*-
"""FEAT-01（Lesson Debrief）接口契约测试：/api/lesson-runs 写入/幂等/裁剪/查询/删除
+ /api/export、/api/restore、/api/data/reset 的 lessonRuns 段集成。

隔离口径（比 test_api_contracts 更严）：import 前设 SPEAKTHREAD_DATA_DIR 到临时目录，
全程零接触真实 data/；结束删临时目录。
运行：runtime\\python\\python.exe tests\\test_lesson_runs.py
（pytest 兼容：python -m pytest tests/test_lesson_runs.py -q）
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
_tmp_data = Path(tempfile.mkdtemp(prefix="ll-lesson-runs-"))
os.environ["SPEAKTHREAD_DATA_DIR"] = str(_tmp_data)

from server import Server, Handler           # noqa: E402  （import 时求值 DATA_DIR → 临时目录）
import users                                  # noqa: E402
# 正式启动入口会跑 migrate_legacy（建 data/users/ 注册表+骨架）；测试直接构造 Server 绕过了它，
# 这里补跑一次，否则 POST /api/users 写 users.json 时父目录不存在 → 500。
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


def _run(id_, **kw):
    """一条合法课时记录 payload（endedAt 可覆盖，便于排序断言）。"""
    p = {"id": id_, "courseId": "coffee", "courseTitle": "At the Coffee Shop",
         "lessonIdx": 0, "lessonTitle": "Lesson 1", "realRounds": 4, "durationMins": 8,
         "startedAt": "2026-12-30T11:52:00+08:00", "endedAt": "2026-12-30T12:01:02+08:00",
         "targets": [{"text": "Could I have a latte, please?", "attempts": 2,
                      "bestScore": 92, "advisory": False}],
         "mistakes": [{"orig": "goed", "fix": "went", "why": "过去式"}],
         "newWords": ["barista", "oat milk"], "nextLessonIdx": 1}
    p.update(kw)
    return p


class LessonRunsTest(unittest.TestCase):
    server = None
    base = None
    uid_a = None
    token_a = None
    uid_b = None
    token_b = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "课时记录测试A"})
        assert ca == 200, f"创建测试用户 A 失败：{ra}"
        cls.uid_a, cls.token_a = ra["id"], ra["token"]
        rb, cb = _req(cls.base, "POST", "/api/users", {"name": "课时记录测试B"})
        assert cb == 200, f"创建测试用户 B 失败：{rb}"
        cls.uid_b, cls.token_b = rb["id"], rb["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(_tmp_data, ignore_errors=True)

    # ---------------- 写入 / 幂等 / 字段校验 ----------------

    def test_01_write_and_idempotent(self):
        j, c = _req(self.base, "POST", "/api/lesson-runs", _run("lr_test_000001"), token=self.token_a)
        self.assertEqual(c, 200)
        self.assertTrue(j.get("ok"))
        self.assertFalse(j.get("duplicate"))
        self.assertEqual(j.get("total"), 1)
        # 同 id 重发 → 幂等：200 duplicate:true，不新增
        j2, c2 = _req(self.base, "POST", "/api/lesson-runs", _run("lr_test_000001"), token=self.token_a)
        self.assertEqual(c2, 200)
        self.assertTrue(j2.get("duplicate"))
        self.assertEqual(j2.get("total"), 1)

    def test_02_field_validation(self):
        # 非法 id → 400
        j, c = _req(self.base, "POST", "/api/lesson-runs", _run("bad id!"), token=self.token_a)
        self.assertEqual(c, 400)
        self.assertEqual(j.get("code"), "INVALID_FIELD")
        # 缺 courseId → 400
        j, c = _req(self.base, "POST", "/api/lesson-runs", _run("lr_test_000002", courseId=""), token=self.token_a)
        self.assertEqual(c, 400)
        # 缺 lessonIdx → 400
        p = _run("lr_test_000003"); p.pop("lessonIdx")
        j, c = _req(self.base, "POST", "/api/lesson-runs", p, token=self.token_a)
        self.assertEqual(c, 400)
        # startedAt 非 ISO → 400
        j, c = _req(self.base, "POST", "/api/lesson-runs", _run("lr_test_000004", startedAt="昨天下午"), token=self.token_a)
        self.assertEqual(c, 400)
        self.assertEqual(j.get("code"), "INVALID_FIELD")
        # 未登录 → 401
        j, c = _req(self.base, "POST", "/api/lesson-runs", _run("lr_test_000005"))
        self.assertEqual(c, 401)

    # ---------------- 查询 / latest ----------------

    def test_03_list_order_and_filter(self):
        # 再写两条（endedAt 更早 / 同课程不同课时）
        _req(self.base, "POST", "/api/lesson-runs",
             _run("lr_test_000006", endedAt="2026-12-29T09:00:00+08:00"), token=self.token_a)
        _req(self.base, "POST", "/api/lesson-runs",
             _run("lr_test_000007", courseId="restaurant", lessonIdx=2,
                  endedAt="2026-12-30T10:30:00+08:00"), token=self.token_a)
        j, c = _req(self.base, "GET", "/api/lesson-runs", token=self.token_a)
        self.assertEqual(c, 200)
        ids = [x["id"] for x in j["runs"]]
        self.assertEqual(ids[0], "lr_test_000001")  # endedAt 最晚在前
        self.assertEqual(j["total"], 3)
        # courseId 过滤
        j2, c2 = _req(self.base, "GET", "/api/lesson-runs?courseId=coffee", token=self.token_a)
        self.assertEqual(c2, 200)
        self.assertTrue(all(x["courseId"] == "coffee" for x in j2["runs"]))
        self.assertEqual(j2["total"], 2)
        # limit 边界：0 → 400
        j3, c3 = _req(self.base, "GET", "/api/lesson-runs?limit=0", token=self.token_a)
        self.assertEqual(c3, 400)

    def test_04_latest(self):
        j, c = _req(self.base, "GET", "/api/lesson-runs/latest?courseId=coffee&lessonIdx=0", token=self.token_a)
        self.assertEqual(c, 200)
        self.assertEqual(j["run"]["id"], "lr_test_000001")
        # 无匹配 → run:null
        j2, c2 = _req(self.base, "GET", "/api/lesson-runs/latest?courseId=ghost", token=self.token_a)
        self.assertEqual(c2, 200)
        self.assertIsNone(j2["run"])
        # lessonIdx 非法 → 400
        j3, c3 = _req(self.base, "GET", "/api/lesson-runs/latest?lessonIdx=abc", token=self.token_a)
        self.assertEqual(c3, 400)

    # ---------------- 用户隔离 ----------------

    def test_05_user_isolation(self):
        j, c = _req(self.base, "GET", "/api/lesson-runs", token=self.token_b)
        self.assertEqual(c, 200)
        self.assertEqual(j["total"], 0)
        self.assertEqual(j["runs"], [])

    # ---------------- 裁剪：第 51 条起只留最近 50 ----------------

    def test_06_trim_to_50(self):
        # 用户 B 写 55 条（endedAt 递增，追加序 = 时间序）
        for i in range(55):
            j, c = _req(self.base, "POST", "/api/lesson-runs",
                        _run(f"lr_b{i:04d}", endedAt=f"2026-12-30T{8 + i // 60:02d}:{i % 60:02d}:00+08:00"),
                        token=self.token_b)
            self.assertEqual(c, 200)
        j, c = _req(self.base, "GET", "/api/lesson-runs?limit=200", token=self.token_b)
        self.assertEqual(c, 200)
        self.assertEqual(j["total"], 50)          # 只留最近 50 条
        self.assertEqual(j["runs"][0]["id"], "lr_b0054")  # 最新在前
        self.assertNotIn("lr_b0000", [x["id"] for x in j["runs"]])  # 最旧已裁

    # ---------------- 导出 / 恢复 / 清空集成 ----------------

    def test_07_export_restore_reset(self):
        # 导出：data.lessonRuns 存在且含用户 A 的记录
        j, c = _req(self.base, "GET", "/api/export", token=self.token_a)
        self.assertEqual(c, 200)
        self.assertIsInstance(j["data"]["lessonRuns"], list)
        self.assertTrue(any(x["id"] == "lr_test_000001" for x in j["data"]["lessonRuns"]))
        # 恢复：换一份带 lessonRuns 的备份 → 列表被替换
        backup = {"format": "lingoleap-backup", "schemaVersion": 2,
                  "data": {"lessonRuns": [_run("lr_restore_0001"), _run("lr_restore_0002")]}}
        j2, c2 = _req(self.base, "POST", "/api/restore", backup, token=self.token_a)
        self.assertEqual(c2, 200)
        self.assertTrue(j2.get("restored"))
        j3, c3 = _req(self.base, "GET", "/api/lesson-runs", token=self.token_a)
        self.assertEqual(c3, 200)
        self.assertEqual({x["id"] for x in j3["runs"]}, {"lr_restore_0001", "lr_restore_0002"})
        # 旧备份（无 lessonRuns 字段）→ 按空骨架落盘（缺省视为空）
        j4, c4 = _req(self.base, "POST", "/api/restore",
                      {"format": "lingoleap-backup", "schemaVersion": 1, "data": {}}, token=self.token_a)
        self.assertEqual(c4, 200)
        j5, c5 = _req(self.base, "GET", "/api/lesson-runs", token=self.token_a)
        self.assertEqual(c5, 200)
        self.assertEqual(j5["total"], 0)
        # 清空全部 → lessonRuns 一并清（scope=all）
        j6, c6 = _req(self.base, "POST", "/api/data/reset", {"confirm": "清空", "scope": "all"}, token=self.token_a)
        self.assertEqual(c6, 200)
        j7, c7 = _req(self.base, "GET", "/api/lesson-runs", token=self.token_a)
        self.assertEqual(c7, 200)
        self.assertEqual(j7["total"], 0)

    # ---------------- 删除单条 ----------------

    def test_08_delete(self):
        _req(self.base, "POST", "/api/lesson-runs", _run("lr_del_0001"), token=self.token_b)
        j, c = _req(self.base, "DELETE", "/api/lesson-runs/lr_del_0001", token=self.token_b)
        self.assertEqual(c, 200)
        self.assertTrue(j.get("ok"))
        # 再删 → 404；非法 id → 400；删别人的（A 删 B 的记录）→ 404（隔离）
        j2, c2 = _req(self.base, "DELETE", "/api/lesson-runs/lr_del_0001", token=self.token_b)
        self.assertEqual(c2, 404)
        j3, c3 = _req(self.base, "DELETE", "/api/lesson-runs/lr_test_000001", token=self.token_a)
        self.assertEqual(c3, 404)  # A 看不到 B 的记录（且 A 自己的已被 restore/reset 清掉）


if __name__ == "__main__":
    unittest.main(verbosity=2)