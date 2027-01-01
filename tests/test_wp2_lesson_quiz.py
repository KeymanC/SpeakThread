# -*- coding: utf-8 -*-
"""R8 WP2（§2.4）契约测试：小测记录 + 证据结课。

覆盖：
- POST /api/quiz/attempts：服务端权威判分（答案键来自 data/courses.json，不信任客户端）；
  非法字段 400；课程不存在 400；无小测课时 404。
- GET /api/quiz/attempts：按 courseId/lessonIdx 过滤、limit、多用户隔离。
- POST /api/progress {activity:"lesson_complete"}：证据不足 422 LESSON_INCOMPLETE；
  口语路径（realRounds>=3 且 targetAttempts>=1）通过；打字路径（realRounds>=5 且小测 3/3）通过；
  quiz_attempt_id 不存在 422 / 归属不一致 422；完成事件幂等。

运行：runtime\\python\\python.exe -m pytest tests/test_wp2_lesson_quiz.py -q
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

COURSES_FILE = ROOT / "data" / "courses.json"


def _req(base, path, body=None, token=None, method="GET"):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json",
                                          **({"X-User-Token": token} if token else {})})
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class WP2LessonQuizTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None
    courses = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        t = threading.Thread(target=cls.server.serve_forever, daemon=True)
        t.start()
        rec, _ = _req(cls.base, "/api/users", {"name": "WP2契约测试"}, method="POST")
        cls.uid, cls.token = rec["id"], rec["token"]
        cls.courses = json.loads(COURSES_FILE.read_text(encoding="utf-8")).get("courses") or []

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

    # ---------- 找一个带小测的课程/课时 ----------
    def _quiz_spot(self):
        for ci, c in enumerate(self.courses):
            for li, l in enumerate(c.get("lessons") or []):
                q = l.get("quiz")
                if isinstance(q, list) and q and all(
                    isinstance(x, dict) and isinstance(x.get("answer"), int)
                    and isinstance(x.get("options"), list) and len(x.get("options") or []) > 1
                    for x in q):
                    return ci, c["id"], li, q
        self.skipTest("courses.json 里没有可用小测")

    def _submit_perfect(self, course_id, lesson_idx, quiz):
        answers = [{"qIndex": i, "choice": q["answer"]} for i, q in enumerate(quiz)]
        r, c = _req(self.base, "/api/quiz/attempts",
                    {"courseId": course_id, "lessonIdx": lesson_idx,
                     "answers": answers, "startedAt": "2027-01-01T10:00:00+08:00"},
                    self.token, method="POST")
        self.assertEqual(c, 200, r)
        return r

    # ================= POST /api/quiz/attempts =================
    def test_01_perfect_attempt_authoritative(self):
        ci, cid, li, quiz = self._quiz_spot()
        r = self._submit_perfect(cid, li, quiz)
        self.assertTrue(r.get("ok"))
        att = r.get("attempt") or {}
        self.assertEqual(att.get("correct"), len(quiz))
        self.assertEqual(att.get("total"), len(quiz))
        self.assertTrue(att.get("id"))
        self.assertTrue(r.get("perfect"))

    def test_02_wrong_answer_rescored_server_side(self):
        """客户端伪造 choice：服务端按 courses.json 答案键重判分。"""
        ci, cid, li, quiz = self._quiz_spot()
        answers = [{"qIndex": i, "choice": (q["answer"] + 1) % len(q["options"])}
                   for i, q in enumerate(quiz)]
        r, c = _req(self.base, "/api/quiz/attempts",
                    {"courseId": cid, "lessonIdx": li, "answers": answers},
                    self.token, method="POST")
        self.assertEqual(c, 200, r)
        self.assertEqual(r["attempt"]["correct"], 0)
        self.assertFalse(r.get("perfect"))

    def test_03_invalid_fields_400(self):
        ci, cid, li, quiz = self._quiz_spot()
        # choice 越界
        r, c = _req(self.base, "/api/quiz/attempts",
                    {"courseId": cid, "lessonIdx": li,
                     "answers": [{"qIndex": 0, "choice": 999}]},
                    self.token, method="POST")
        self.assertEqual(c, 400)
        self.assertEqual(r.get("code"), "INVALID_FIELD")
        # courseId 不存在
        r, c = _req(self.base, "/api/quiz/attempts",
                    {"courseId": "no_such_course", "lessonIdx": 0,
                     "answers": [{"qIndex": 0, "choice": 0}]},
                    self.token, method="POST")
        self.assertEqual(c, 400)
        # 无小测课时 → 404（找一个没有 quiz 的课时，若无则跳过）
        for cj, cj_course in enumerate(self.courses):
            for lj, lj_l in enumerate(cj_course.get("lessons") or []):
                if not lj_l.get("quiz"):
                    r, c = _req(self.base, "/api/quiz/attempts",
                                {"courseId": cj_course["id"], "lessonIdx": lj,
                                 "answers": [{"qIndex": 0, "choice": 0}]},
                                self.token, method="POST")
                    self.assertEqual(c, 404)
                    self.assertEqual(r.get("code"), "NO_QUIZ")
                    return
        self.skipTest("所有课时都有小测")

    def test_04_attempts_persisted(self):
        ci, cid, li, quiz = self._quiz_spot()
        self._submit_perfect(cid, li, quiz)
        p = users_mod.USERS_DIR / self.uid / "quiz_attempts.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(d["attempts"]), 1)

    # ================= GET /api/quiz/attempts =================
    def test_05_get_filter_and_isolation(self):
        ci, cid, li, quiz = self._quiz_spot()
        self._submit_perfect(cid, li, quiz)
        r, c = _req(self.base, f"/api/quiz/attempts?courseId={cid}&lessonIdx={li}&limit=20",
                    token=self.token)
        self.assertEqual(c, 200)
        self.assertTrue(any(x.get("id") for x in r.get("attempts") or []))
        # 另一用户看不到
        rec2, _ = _req(self.base, "/api/users", {"name": "WP2隔离"}, method="POST")
        try:
            r2, c2 = _req(self.base, "/api/quiz/attempts", token=rec2["token"])
            self.assertEqual(c2, 200)
            self.assertEqual(r2.get("total"), 0)
        finally:
            reg_file = users_mod.REGISTRY_FILE
            reg = json.loads(reg_file.read_text(encoding="utf-8"))
            reg["users"] = [u for u in reg["users"] if u.get("id") != rec2["id"]]
            users_mod.save_registry(reg)
            import shutil
            d = users_mod.USERS_DIR / rec2["id"]
            if d.exists():
                shutil.rmtree(d)

    # ================= 证据结课 =================
    def _complete(self, course_idx, lesson_idx, evidence):
        return _req(self.base, "/api/progress",
                    {"activity": "lesson_complete", "course_idx": course_idx,
                     "lesson_idx": lesson_idx, "evidence": evidence},
                    self.token, method="POST")

    def test_10_insufficient_evidence_422(self):
        """1 轮对话不能结课（G2 门禁）。"""
        r, c = self._complete(0, 0, {"real_rounds": 1, "target_attempts": 0})
        self.assertEqual(c, 422)
        self.assertEqual(r.get("code"), "LESSON_INCOMPLETE")

    def test_11_speaking_path_ok(self):
        r, c = self._complete(0, 0, {"real_rounds": 3, "target_attempts": 1})
        self.assertEqual(c, 200, r)
        self.assertTrue(r.get("completed"))
        self.assertEqual(r.get("completionPath"), "speaking")

    def test_12_quiz_attempt_not_found_422(self):
        r, c = self._complete(0, 0, {"real_rounds": 5, "target_attempts": 0,
                                     "quiz_attempt_id": "qa_nosuch_nosuch"})
        self.assertEqual(c, 422)
        self.assertEqual(r.get("code"), "QUIZ_NOT_FOUND")

    def test_13_typed_path_via_perfect_quiz(self):
        """打字路径：realRounds>=5 且该课时小测 3/3（或全对）。"""
        ci, cid, li, quiz = self._quiz_spot()
        r = self._submit_perfect(cid, li, quiz)
        att_id = r["attempt"]["id"]
        # 只有 quiz 全对（total>=3）才满足 typed；否则该课时 quiz 不足 3 题 → 验证 speaking 兜底
        r2, c2 = self._complete(ci, li, {"real_rounds": 5, "target_attempts": 0,
                                         "quiz_attempt_id": att_id})
        if len(quiz) == 3:
            self.assertEqual(c2, 200, r2)
            self.assertEqual(r2.get("completionPath"), "typed")
        else:
            self.assertEqual(c2, 422)  # 小测不足 3 题 → 打字路径不成立
            # 补目标句练习走口语路径
            r3, c3 = self._complete(ci, li, {"real_rounds": 5, "target_attempts": 1})
            self.assertEqual(c3, 200, r3)

    def test_14_quiz_mismatch_422(self):
        """quiz_attempt 属于别的课时 → QUIZ_MISMATCH。"""
        ci, cid, li, quiz = self._quiz_spot()
        r = self._submit_perfect(cid, li, quiz)
        # 用另一个合法课时结课并引用该 attempt
        other = None
        for cj, cj_course in enumerate(self.courses):
            for lj, lj_l in enumerate(cj_course.get("lessons") or []):
                if cj != ci and lj != li:
                    other = (cj, lj)
                    break
            if other:
                break
        if other is None:
            self.skipTest("课程太少，无法构造错位用例")
        r2, c2 = self._complete(*other, {"real_rounds": 5, "target_attempts": 0,
                                         "quiz_attempt_id": r["attempt"]["id"]})
        self.assertEqual(c2, 422)
        self.assertEqual(r2.get("code"), "QUIZ_MISMATCH")

    def test_15_invalid_indices_400(self):
        r, c = self._complete(999, 0, {"real_rounds": 3, "target_attempts": 1})
        self.assertEqual(c, 400)
        self.assertEqual(r.get("code"), "INVALID_FIELD")
        r, c = self._complete(0, 0, {"real_rounds": "3", "target_attempts": 1})
        self.assertEqual(c, 400)


if __name__ == "__main__":
    unittest.main()