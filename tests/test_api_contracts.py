# -*- coding: utf-8 -*-
"""NEW-07 接口契约测试（发布门禁核心）：覆盖文档 3.10-4 列出的接口面。

progress：course_idx/lesson_idx 解析、非法值 400、冷启动默认字段、多用户隔离
users：   创建 / 重名拒绝 / 登录换 token / 删他人需 confirmName / 删自己拒绝 / 默认用户不可删
reviews： POST 后队列 due 变化 / queue 参数边界
mistakes：POST 合并 / retry 判分升级 / clear 需确认
models：  /api/models 与 /api/models/status 字段契约
static：  /.git/HEAD 403、/env 403、/tests 403、/data/courses.json 200
daily：   非法日期 400 INVALID_FIELD、闰日 200

进程内起真实 Server + 临时测试用户，结束清理，不污染真实数据。
运行：runtime\\python\\python.exe tests\\test_api_contracts.py
（pytest 兼容：python -m pytest tests/test_api_contracts.py -q）
"""
import json
import os
import sys
import threading
import unittest
import urllib.request
import urllib.error
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from server import Server, Handler           # noqa: E402
import users as users_mod                    # noqa: E402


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


def _get(base, path, token=None):
    return _req(base, "GET", path, token=token)


def _post(base, path, body, token=None):
    return _req(base, "POST", path, body, token=token)


def _delete(base, path, body=None, token=None):
    return _req(base, "DELETE", path, body, token=token)


class ApiContractsTest(unittest.TestCase):
    server = None
    base = None
    uid_a = None
    token_a = None
    uid_b = None
    token_b = None

    @classmethod
    def setUpClass(cls):
        # 自愈：清掉上次运行被强杀（未走 tearDownClass）残留的「契约测试」用户，防 USERNAME_TAKEN
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            leftovers = [u for u in reg["users"] if str(u.get("name", "")).startswith("契约测试")]
            if leftovers:
                reg["users"] = [u for u in reg["users"] if u["id"] not in {x["id"] for x in leftovers}]
                users_mod.save_registry(reg)
                for u in leftovers:
                    d = users_mod.USERS_DIR / u["id"]
                    if d.exists():
                        shutil.rmtree(d)
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _post(cls.base, "/api/users", {"name": "契约测试A"})
        assert ca == 200, f"创建测试用户 A 失败：{ra}"
        cls.uid_a, cls.token_a = ra["id"], ra["token"]
        rb, cb = _post(cls.base, "/api/users", {"name": "契约测试B"})
        assert cb == 200, f"创建测试用户 B 失败：{rb}"
        cls.uid_b, cls.token_b = rb["id"], rb["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        reg_file = users_mod.REGISTRY_FILE
        if reg_file.exists():
            reg = json.loads(reg_file.read_text(encoding="utf-8"))
            reg["users"] = [u for u in reg["users"] if u.get("id") not in (cls.uid_a, cls.uid_b)]
            users_mod.save_registry(reg)
        for uid in (cls.uid_a, cls.uid_b):
            d = users_mod.USERS_DIR / uid
            if d.exists():
                shutil.rmtree(d)

    # ---------------- health / whoami / login ----------------

    def test_01_health_contract(self):
        j, c = _get(self.base, "/api/health")
        self.assertEqual(c, 200)
        self.assertTrue(j.get("ok"))
        for k in ("service", "version", "port", "warm"):
            self.assertIn(k, j)

    def test_02_login_and_whoami(self):
        j, c = _post(self.base, "/api/login", {"userId": self.uid_b})
        self.assertEqual(c, 200)
        self.assertEqual(j["userId"], self.uid_b)
        self.assertTrue(j.get("token"))
        j2, c2 = _get(self.base, "/api/whoami", token=self.token_a)
        self.assertEqual(c2, 200)
        self.assertEqual(j2["userId"], self.uid_a)
        j3, c3 = _get(self.base, "/api/whoami")
        self.assertEqual(c3, 401)
        self.assertEqual(j3.get("code"), "NOT_LOGIN")
        j4, c4 = _post(self.base, "/api/login", {"userId": "u_ghost"})
        self.assertEqual(c4, 404)
        self.assertEqual(j4.get("code"), "NOT_FOUND")

    def test_03_duplicate_name_rejected(self):
        j, c = _post(self.base, "/api/users", {"name": " 契约测试A "})  # 忽略空白仍重名
        self.assertEqual(c, 400)
        self.assertEqual(j.get("code"), "USERNAME_TAKEN")

    def test_04_delete_user_guards(self):
        # 未登录 → 401
        j, c = _delete(self.base, f"/api/users/{self.uid_b}")
        self.assertEqual(c, 401)
        # 删自己 → 拒绝
        j, c = _delete(self.base, f"/api/users/{self.uid_a}", token=self.token_a)
        self.assertEqual(c, 400)
        self.assertEqual(j.get("code"), "INVALID_FIELD")
        # 删他人：confirmName 不一致 → 400（用一次性用户 C，不影响后续用例）
        rc, cc = _post(self.base, "/api/users", {"name": "契约测试C"})
        self.assertEqual(cc, 200)
        j, c = _delete(self.base, f"/api/users/{rc['id']}",
                       body={"confirmName": "错的名字"}, token=self.token_a)
        self.assertEqual(c, 400)
        self.assertEqual(j.get("code"), "CONFIRM_REQUIRED")
        # 删他人：confirmName 一致 → 成功
        j, c = _delete(self.base, f"/api/users/{rc['id']}",
                       body={"confirmName": "契约测试C"}, token=self.token_a)
        self.assertEqual(c, 200)
        self.assertTrue(j.get("ok"))
        # 默认用户不可删（若注册表里存在）
        if users_mod.get_user(users_mod.DEFAULT_UID):
            users = json.loads(urllib.request.urlopen(self.base + "/api/users").read())["users"]
            if any(u["id"] == users_mod.DEFAULT_UID for u in users):
                j, c = _delete(self.base, f"/api/users/{users_mod.DEFAULT_UID}",
                               body={"confirmName": "默认用户"}, token=self.token_a)
                self.assertEqual(c, 403)
                self.assertEqual(j.get("code"), "FORBIDDEN")

    # ---------------- progress ----------------

    def test_10_progress_cold_start_fields(self):
        j, c = _get(self.base, "/api/progress", token=self.token_a)
        self.assertEqual(c, 200)
        day = j["progress"].get("day") or {}
        self.assertIsInstance(day.get("streak"), dict)
        self.assertIsInstance(day.get("streak", {}).get("days", []), list)
        self.assertIsInstance(day.get("streak", {}).get("count", 0), int)
        self.assertIsInstance(day.get("lessons", {}) or {}, dict)

    def test_11_progress_course_lesson_index(self):
        j, c = _post(self.base, "/api/progress",
                     {"activity": "course", "mins": 0.2, "course_idx": 1, "lesson_idx": 2},
                     token=self.token_a)
        self.assertEqual(c, 200)
        lessons = j["progress"]["day"].get("lessons") or {}
        self.assertEqual(lessons.get("1"), {"2": 1})

    def test_12_progress_invalid_index_400(self):
        for bad in (-1, 1000, "abc"):
            j, c = _post(self.base, "/api/progress", {"course_idx": bad}, token=self.token_a)
            self.assertEqual(c, 400, f"course_idx={bad!r} 应 400")
            self.assertEqual(j.get("code"), "INVALID_FIELD")

    def test_13_progress_multi_user_isolation(self):
        j, c = _get(self.base, "/api/progress", token=self.token_b)
        self.assertEqual(c, 200)
        self.assertNotIn("1", j["progress"]["day"].get("lessons") or {})

    # ---------------- reviews ----------------

    def test_20_reviews_post_and_queue(self):
        # timeline 是词表真实词条（642 词）——队列 due 匹配按词口径
        j, c = _post(self.base, "/api/reviews", {"word": "timeline", "result": "dont"},
                     token=self.token_a)
        self.assertEqual(c, 200)
        self.assertTrue(j.get("ok"))
        self.assertEqual(j["review"]["level"], 0)
        self.assertEqual(j["review"]["lastResult"], "dont")
        # 队列：dont → due=今天 → due_count ≥ 1（FIX-17 口径：按词匹配）
        q, cq = _get(self.base, "/api/reviews/queue?mode=smart&limit_due=20&limit_new=5",
                     token=self.token_a)
        self.assertEqual(cq, 200)
        self.assertGreaterEqual(q["due_count"], 1)
        # deck 元素是 vocab 词条字典（{w,p,m,...}），按 w 字段查
        self.assertTrue(any(str(x.get("w", "")).lower() == "timeline" for x in q["deck"]))

    def test_21_reviews_invalid_result_400(self):
        j, c = _post(self.base, "/api/reviews", {"word": "timeline", "result": "maybe"},
                     token=self.token_a)
        self.assertEqual(c, 400)
        self.assertEqual(j.get("code"), "INVALID_FIELD")

    def test_22_queue_param_bounds(self):
        j, c = _get(self.base, "/api/reviews/queue?mode=bogus", token=self.token_a)
        self.assertEqual(c, 400)
        self.assertEqual(j.get("code"), "INVALID_FIELD")
        j, c = _get(self.base, "/api/reviews/queue?limit_due=999", token=self.token_a)
        self.assertEqual(c, 400)
        self.assertEqual(j.get("code"), "INVALID_FIELD")

    # ---------------- mistakes ----------------

    def test_30_mistakes_merge_retry_clear(self):
        body = {"orig": "he want go to school", "fixed": "he wants to go to school",
                "why": "第三人称单数", "scene": "chat"}
        j1, c1 = _post(self.base, "/api/mistakes", body, token=self.token_a)
        self.assertEqual(c1, 200)
        j2, c2 = _post(self.base, "/api/mistakes", body, token=self.token_a)  # 同条合并
        self.assertEqual(c2, 200)
        g, cg = _get(self.base, "/api/mistakes", token=self.token_a)
        self.assertEqual(cg, 200)
        item = next(x for x in g["items"] if x.get("key") == "he want go to school::he wants to go to school")
        self.assertEqual(item["count"], 2)
        # retry：答对 → srsLevel+1（连续 2 次 → masteredAt）
        r1, cr1 = _post(self.base, "/api/mistakes/retry", {"id": item["id"],
                       "answer": "He wants to go to school."}, token=self.token_a)
        self.assertEqual(cr1, 200)
        self.assertEqual(r1.get("score"), 100)
        r2, cr2 = _post(self.base, "/api/mistakes/retry", {"id": item["id"],
                       "answer": "he wants to go to school"}, token=self.token_a)
        self.assertEqual(cr2, 200)
        g2, _ = _get(self.base, "/api/mistakes", token=self.token_a)
        it2 = next(x for x in g2["items"] if x.get("id") == item["id"])
        self.assertIsNotNone(it2.get("masteredAt"))
        self.assertEqual(it2["srsLevel"] >= 1 or it2.get("streak") >= 2, True)
        # retry 未知 id → 404；缺 answer → 400
        j3, c3 = _post(self.base, "/api/mistakes/retry", {"id": "m_ghost", "answer": "x"},
                       token=self.token_a)
        self.assertEqual(c3, 404)
        j4, c4 = _post(self.base, "/api/mistakes/retry", {"id": item["id"]}, token=self.token_a)
        self.assertEqual(c4, 400)
        # clear：无确认 → 400；确认 → 清空
        j5, c5 = _post(self.base, "/api/mistakes/clear", {}, token=self.token_a)
        self.assertEqual(c5, 400)
        j6, c6 = _post(self.base, "/api/mistakes/clear", {"confirm": "清空"}, token=self.token_a)
        self.assertEqual(c6, 200)
        g3, _ = _get(self.base, "/api/mistakes", token=self.token_a)
        self.assertEqual(g3["total"], 0)

    # ---------------- models ----------------

    def test_40_models_contract(self):
        j, c = _get(self.base, "/api/models")
        self.assertEqual(c, 200)
        models = j.get("models") or []
        self.assertTrue(models)
        for m in models:
            for k in ("id", "kind", "name"):
                self.assertIn(k, m)
        self.assertTrue(any(m["kind"] == "tts" for m in models))
        j2, c2 = _get(self.base, "/api/models/status")
        self.assertEqual(c2, 200)
        # M-20：status 剔除 Ollama 渠道条目（非本地可加载模型）——
        # 数量口径 = /api/models 里 channel != ollama 的条目数
        expected = sum(1 for m in models if m.get("channel") != "ollama")
        self.assertEqual(len(j2["models"]), expected)
        self.assertEqual({s["id"] for s in j2["models"]},
                         {m["id"] for m in models if m.get("channel") != "ollama"})
        for s in j2["models"]:
            self.assertIsInstance(s.get("installed"), bool)
            self.assertIsInstance(s.get("incomplete"), bool)

    # ---------------- static 安全 ----------------

    def test_50_static_blocked(self):
        for p in ("/.git/HEAD", "/env/manifest.json", "/tests/grammar_golden.jsonl"):
            req = urllib.request.Request(self.base + p)
            try:
                urllib.request.urlopen(req)
                self.fail(f"{p} 应被拦截")
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 403, f"{p} → {e.code}")
        # 公开数据放行
        req = urllib.request.Request(self.base + "/data/courses.json")
        try:
            r = urllib.request.urlopen(req)
            self.assertEqual(r.status, 200)
        except urllib.error.HTTPError as e:
            self.fail(f"/data/courses.json 应 200，实际 {e.code}")

    # ---------------- daily 日期健壮性 ----------------

    def test_60_daily_date_validation(self):
        j, c = _get(self.base, "/api/daily?date=2026-99-99")
        self.assertEqual(c, 400)
        self.assertEqual(j.get("code"), "INVALID_FIELD")
        j2, c2 = _get(self.base, "/api/daily?date=2026-02-30")
        self.assertEqual(c2, 400)
        j3, c3 = _get(self.base, "/api/daily?date=2024-02-29")
        self.assertEqual(c3, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
