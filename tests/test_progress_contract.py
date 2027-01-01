# -*- coding: utf-8 -*-
"""FIX-01 契约测试：/api/progress 的 course_idx / lesson_idx 不再恒为 0。

运行：runtime\\python\\python.exe -m unittest tests.test_progress_contract -v
（进程内起真实 ThreadingHTTPServer + 临时测试用户，结束后清理，不污染真实数据）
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


def _post(base, path, body, token=None):
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 **({"X-User-Token": token} if token else {})})
    try:
        return json.loads(urllib.request.urlopen(req).read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class ProgressContractTest(unittest.TestCase):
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
            cls.base + "/api/users", data=json.dumps({"name": "FIX01契约测试"}).encode(),
            headers={"Content-Type": "application/json"})).read())
        cls.uid, cls.token = rec["id"], rec["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        # 清理测试用户：注册表条目 + 数据目录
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

    def _lessons(self, body):
        r = _post(self.base, "/api/progress", body, self.token)
        if isinstance(r, tuple):
            self.fail(f"预期 200，实际 {r}")
        return r["progress"]["day"].get("lessons") or {}

    def test_01_chat_round_no_longer_auto_completes(self):
        """R8 WP2（§2.4）：activity=chat + course_idx/lesson_idx 不再自动写 day.lessons
        （完成必须由 lesson_complete 带证据）；轮数/时长照常计入。"""
        lessons = self._lessons({"activity": "chat", "mins": 0.2, "rounds": 1,
                                 "real_reply": True, "course_idx": 1, "lesson_idx": 2})
        self.assertNotIn("1", lessons, f"chat 轮次不应再自动记完成：{lessons}")

    def test_01b_course_activity_still_marks(self):
        """course 口径保留：activity=course + course_idx/lesson_idx 仍写完成标记（旧客户端兼容）"""
        lessons = self._lessons({"activity": "course", "mins": 0.2,
                                 "course_idx": 1, "lesson_idx": 2})
        self.assertEqual(lessons.get("1"), {"2": 1}, f"course 口径丢失：{lessons}")

    def test_02_course_idx_without_lesson_idx(self):
        """只传 course_idx → 建空课时条目 {"3": {}}"""
        lessons = self._lessons({"activity": "course", "mins": 1, "course_idx": 3})
        self.assertIn("3", lessons)
        self.assertEqual(lessons["3"], {})

    def test_03_invalid_values_rejected(self):
        """非法值 → 400 INVALID_FIELD（不再被静默吞掉）"""
        for bad in (-1, 1000, "abc", True, 1000.0):
            r = _post(self.base, "/api/progress", {"course_idx": bad}, self.token)
            self.assertIsInstance(r, tuple, f"course_idx={bad!r} 应返回 400")
            self.assertEqual(r[1], 400)
            self.assertEqual(r[0].get("code"), "INVALID_FIELD")

    def test_04_legacy_list_lessons_preserved(self):
        """旧 list 结构 lessons 兼容：转换后保留原条目（FIX-01 第二处 bug）"""
        p = self._progress_file()
        d = json.loads(p.read_text(encoding="utf-8"))
        d.setdefault("day", {})["lessons"] = [{"1": 5}, {"2": 3}]   # 旧格式
        p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        lessons = self._lessons({"activity": "course", "real_reply": True,
                                 "course_idx": 0, "lesson_idx": 0})
        self.assertEqual(lessons.get("0", {}).get("1"), 5, f"旧数据丢失：{lessons}")
        self.assertEqual(lessons.get("1"), {"2": 3}, f"旧数据丢失：{lessons}")
        self.assertEqual(lessons.get("0", {}).get("0"), 1)

    def test_05_multi_user_isolation(self):
        """多用户隔离：另一个用户的 progress 看不到测试用户的 lessons"""
        rec2 = json.loads(urllib.request.urlopen(urllib.request.Request(
            self.base + "/api/users", data=json.dumps({"name": "FIX01隔离测试"}).encode(),
            headers={"Content-Type": "application/json"})).read())
        try:
            r = json.loads(urllib.request.urlopen(urllib.request.Request(
                self.base + "/api/progress", headers={"X-User-Token": rec2["token"]})).read())
            self.assertNotIn("1", r["progress"]["day"].get("lessons") or {})
        finally:
            reg_file = users_mod.REGISTRY_FILE
            reg = json.loads(reg_file.read_text(encoding="utf-8"))
            reg["users"] = [u for u in reg["users"] if u.get("id") != rec2["id"]]
            users_mod.save_registry(reg)
            import shutil
            d = users_mod.USERS_DIR / rec2["id"]
            if d.exists():
                shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()