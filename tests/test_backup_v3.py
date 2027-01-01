# -*- coding: utf-8 -*-
"""R8 WP5（AC-WP5-01 / P1-10 / B-01）备份 v3 契约测试：
GET /api/export 的 v3 信封（kind 标识键 + appVersion + user 段不含 token +
mistakes/customAgents/dictFeedback/quizAttempts 真值入包）
+ POST /api/restore 全量校验零落盘 / 往返恢复 / v1 旧格式兼容 /
用户归属校验 / 版本不匹配只告警 / 未知段只告警 / 列表段归一化。

隔离口径（与 test_lesson_runs.py 一致）：import 前设 SPEAKTHREAD_DATA_DIR 到
临时目录，全程零接触真实 data/；结束删临时目录。
运行：runtime\\python\\python.exe -m pytest tests\\test_backup_v3.py -q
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
_tmp_data = Path(tempfile.mkdtemp(prefix="ll-backup-v3-"))
os.environ["SPEAKTHREAD_DATA_DIR"] = str(_tmp_data)

from server import Server, Handler           # noqa: E402
import users                                  # noqa: E402
from version import APP_VERSION               # noqa: E402
users.migrate_legacy()


def _req(base, method, path, body=None, token=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token:
        headers["X-User-Token"] = token
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


def _write_user_file(name, uid, obj):
    p = users.user_file(name, uid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _read_user_file(name, uid):
    p = users.user_file(name, uid)
    return json.loads(p.read_text(encoding="utf-8"))


# 真实 data 段清单（v3 信封 data 必须全部出现；缺任一段即失败）
_V3_SECTIONS = ("progress", "reviews", "chats", "lessonRuns", "weakness",
                "weaknessLog", "grammarFeedback", "mistakes", "customAgents",
                "dictFeedback", "quizAttempts")


class BackupV3Test(unittest.TestCase):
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
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "备份契约A"})
        assert ca == 200, f"创建测试用户 A 失败：{ra}"
        cls.uid_a, cls.token_a = ra["id"], ra["token"]
        rb, cb = _req(cls.base, "POST", "/api/users", {"name": "备份契约B"})
        assert cb == 200, f"创建测试用户 B 失败：{rb}"
        cls.uid_b, cls.token_b = rb["id"], rb["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(_tmp_data, ignore_errors=True)

    # ---------------- AC-WP5-01：导出信封 v3 ----------------

    def test_01_export_envelope_v3(self):
        j, c = _req(self.base, "GET", "/api/export", token=self.token_a)
        self.assertEqual(c, 200)
        self.assertEqual(j.get("kind"), "speakthread-backup")      # v3 标识键
        self.assertEqual(j.get("format"), "lingoleap-backup")      # 兼容键保留
        self.assertEqual(j.get("schemaVersion"), 3)
        self.assertEqual(j.get("version"), 3)
        self.assertEqual(j.get("appVersion"), APP_VERSION)
        self.assertEqual(j.get("app"), APP_VERSION)                # 兼容键与 health 同源
        self.assertIsInstance(j.get("exportedAt"), str)
        # user 段：只有 id/name，绝不带 token
        self.assertEqual(j.get("user"), {"id": self.uid_a, "name": "备份契约A"})
        self.assertEqual(set(j.get("user") or {}), {"id", "name"})
        data = j["data"]
        for k in _V3_SECTIONS:
            self.assertIn(k, data, f"data 缺 {k} 段")
        # 前端补齐段：后端只给占位
        self.assertEqual(data["wordbook"], [])
        self.assertEqual(data["favorites"], [])
        self.assertEqual(data["settings"], {})
        # 全响应不得出现任何 token 键或 token 值（AC-WP5-01 隐私红线）
        raw = json.dumps(j, ensure_ascii=False)
        self.assertNotIn(self.token_a, raw)
        self.assertNotIn(self.token_b, raw)
        self.assertNotIn('"token"', raw)

    def test_02_export_requires_auth(self):
        # 未登录导出 → 鉴权门禁 401（匿名拿不到任何用户数据，隐私红线）
        j, c = _req(self.base, "GET", "/api/export")
        self.assertEqual(c, 401)
        self.assertIn("code", j)
        self.assertNotIn("token", json.dumps(j))

    # ---------------- AC-WP5-01：真值入包 → 清空 → 恢复往返 ----------------

    def test_03_roundtrip_restores_truth(self):
        # 造真值：错题 2 条走 API；小测记录/查词反馈/自定义 Agent 直接落用户文件
        j1, c1 = _req(self.base, "POST", "/api/mistakes",
                      {"orig": "He go to school", "fixed": "He goes to school",
                       "why": "第三人称单数", "scene": "daily", "cat": "tense"},
                      token=self.token_a)
        self.assertEqual(c1, 200)
        j2, c2 = _req(self.base, "POST", "/api/mistakes",
                      {"orig": "I am agree", "fixed": "I agree",
                       "why": "agree 是动词，不加 be", "scene": "chat", "cat": "agreement"},
                      token=self.token_a)
        self.assertEqual(c2 == 200, True)
        _write_user_file("quiz_attempts.json", self.uid_a, {
            "schemaVersion": 1,
            "attempts": [
                {"id": "qa_r8_1", "courseId": "coffee", "lessonIdx": 0,
                 "questionId": "Q1", "choice": "B", "correct": True,
                 "at": "2026-12-30T10:00:00+08:00"},
                {"id": "qa_r8_2", "courseId": "coffee", "lessonIdx": 1,
                 "questionId": "Q2", "choice": "A", "correct": False,
                 "at": "2026-12-30T10:05:00+08:00"},
            ]})
        _write_user_file("dict_feedback.json", self.uid_a, {
            "entries": [{"word": "half caf", "verdict": "bad",
                         "meaning": "半低因咖啡", "at": "2026-12-30T10:10:00+08:00"}]})
        _write_user_file("custom_agents.json", self.uid_a, {
            "schemaVersion": 1,
            "scenes": [{"id": "sc_r8", "name": "R8测试Agent", "emoji": "🤖",
                        "desc": "契约测试用", "opener": "Hi", "prompt": "test"}]})
        # 导出 → 校验真值入包
        env, c = _req(self.base, "GET", "/api/export", token=self.token_a)
        self.assertEqual(c, 200)
        d = env["data"]
        self.assertGreaterEqual(len(d["mistakes"]["items"]), 2)
        self.assertEqual(len(d["quizAttempts"]["attempts"]), 2)
        self.assertEqual(len(d["dictFeedback"]["entries"]), 1)
        self.assertEqual(len(d["customAgents"]["scenes"]), 1)
        # 清空全部（reset 的 R8 口径：quiz/dictFeedback 一并清）
        j, c = _req(self.base, "POST", "/api/data/reset",
                    {"confirm": "清空", "scope": "all"}, token=self.token_a)
        self.assertEqual(c, 200)
        self.assertEqual(_read_user_file("mistakes.json", self.uid_a)["items"], [])
        self.assertEqual(_read_user_file("quiz_attempts.json", self.uid_a)["attempts"], [])
        # 恢复导出包
        jr, cr = _req(self.base, "POST", "/api/restore", env, token=self.token_a)
        self.assertEqual(cr, 200, f"恢复失败：{jr}")
        self.assertTrue(jr.get("ok"))
        self.assertTrue(jr.get("restored"))
        self.assertEqual(jr.get("schemaVersion"), 3)
        self.assertEqual(jr["counts"]["mistakes"], len(d["mistakes"]["items"]))
        self.assertEqual(jr["counts"]["quizAttempts"], 2)
        self.assertEqual(jr["counts"]["dictFeedback"], 1)
        self.assertEqual(jr["counts"]["customAgents"], 1)
        # 留现场：pre-restore 目录存在且含 progress.json
        bdir = Path(jr.get("backup") or "")
        self.assertTrue(bdir.exists())
        self.assertTrue((bdir / "progress.json").exists())
        # 真值回来了（文件级校验，不依赖 GET 响应形状）
        self.assertEqual(len(_read_user_file("mistakes.json", self.uid_a)["items"]),
                         len(d["mistakes"]["items"]))
        self.assertEqual(len(_read_user_file("quiz_attempts.json", self.uid_a)["attempts"]), 2)
        self.assertEqual(len(_read_user_file("dict_feedback.json", self.uid_a)["entries"]), 1)
        scenes = _read_user_file("custom_agents.json", self.uid_a)["scenes"]
        self.assertEqual([s["id"] for s in scenes], ["sc_r8"])
        # 前端视角：GET /api/custom 能看到恢复的场景
        jc, cc = _req(self.base, "GET", "/api/custom", token=self.token_a)
        self.assertEqual(cc, 200)
        self.assertEqual([s["id"] for s in jc.get("scenes") or []], ["sc_r8"])

    # ---------------- 旧格式 v1 兼容（format 键识别 + 新增段按空骨架落盘） ----------------

    def test_04_legacy_v1_still_restorable(self):
        payload = {
            "format": "lingoleap-backup", "schemaVersion": 1, "app": "0.7.10",
            "data": {"progress": {}, "reviews": {}, "chats": [],
                     "wordbook": [], "favorites": [], "settings": {}},
        }
        j, c = _req(self.base, "POST", "/api/restore", payload, token=self.token_a)
        self.assertEqual(c, 200, f"v1 旧备份应可恢复：{j}")
        self.assertTrue(j.get("restored"))
        self.assertEqual(j["schemaVersion"], 1)
        # R8 新增段缺失 → 按空骨架落盘（与 lessonRuns 同口径）
        self.assertEqual(j["counts"]["mistakes"], 0)
        self.assertEqual(j["counts"]["quizAttempts"], 0)
        self.assertEqual(j["counts"]["customAgents"], 0)
        self.assertEqual(j["counts"]["dictFeedback"], 0)
        self.assertEqual(_read_user_file("quiz_attempts.json", self.uid_a),
                         {"schemaVersion": 1, "attempts": []})
        self.assertEqual(_read_user_file("dict_feedback.json", self.uid_a), {"entries": []})
        # 旧包无 appVersion/user → 不做版本/归属校验（warnings 里最多只有结构告警）
        self.assertIsInstance(j.get("warnings"), list)

    # ---------------- 非法信封拒绝 + 校验失败零落盘 ----------------

    def test_05_bad_envelope_rejected_zero_write(self):
        before = users.user_file("mistakes.json", self.uid_a).read_text(encoding="utf-8")
        cases = [
            ({"kind": "not-a-backup", "data": {}}, "kind/format 都缺"),
            ({"format": "lingoleap-backup", "schemaVersion": 99, "data": {}}, "版本过新"),
            ({"kind": "speakthread-backup", "schemaVersion": "abc", "data": {}}, "schemaVersion 非法"),
            ({"kind": "speakthread-backup", "schemaVersion": 3}, "data 缺失"),
            ({"kind": "speakthread-backup", "schemaVersion": 3,
              "data": {"progress": [1], "chats": []}}, "progress 类型错"),
            ({"kind": "speakthread-backup", "schemaVersion": 3,
              "data": {"chats": {"x": 1}}}, "chats 类型错"),
            ({"kind": "speakthread-backup", "schemaVersion": 3,
              "data": {"mistakes": 123}}, "mistakes 既非对象也非数组"),
        ]
        for body, why in cases:
            j, c = _req(self.base, "POST", "/api/restore", body, token=self.token_a)
            self.assertEqual(c, 422, f"{why}：应 422，实际 {c}（{j}）")
            self.assertEqual(j.get("code"), "BAD_BACKUP", f"{why}：code 应为 BAD_BACKUP")
        # 零落盘：任何一次拒绝都没有改动 mistakes.json
        self.assertEqual(users.user_file("mistakes.json", self.uid_a).read_text(encoding="utf-8"),
                         before)

    # ---------------- 用户归属校验（MU-4 + v3 user.id） ----------------

    def test_06_user_mismatch_and_force(self):
        env, c = _req(self.base, "GET", "/api/export", token=self.token_a)
        self.assertEqual(c, 200)
        # A 的备份直接恢复到 B → 422 归属不符
        j, c = _req(self.base, "POST", "/api/restore", env, token=self.token_b)
        self.assertEqual(c, 422)
        self.assertEqual(j.get("code"), "BACKUP_USER_MISMATCH")
        # force=true → 允许跨账号恢复（用户明确确认后）
        jf, cf = _req(self.base, "POST", "/api/restore", {**env, "force": True}, token=self.token_b)
        self.assertEqual(cf, 200, f"force 恢复失败：{jf}")
        self.assertTrue(jf.get("restored"))
        # B 的文件已是 A 的数据
        self.assertEqual(len(_read_user_file("mistakes.json", self.uid_b)["items"]),
                         len(env["data"]["mistakes"]["items"]))

    # ---------------- 版本不匹配 / 未知段：只告警不拒绝 ----------------

    def test_07_version_mismatch_and_unknown_section_warn(self):
        env, c = _req(self.base, "GET", "/api/export", token=self.token_a)
        self.assertEqual(c, 200)
        env["appVersion"] = "0.0.0-ancient"
        env["data"]["futureSection"] = {"anything": 1}
        j, c = _req(self.base, "POST", "/api/restore", env, token=self.token_a)
        self.assertEqual(c, 200, f"跨版本恢复应允许：{j}")
        self.assertTrue(j.get("restored"))
        warns = " ".join(j.get("warnings") or [])
        self.assertIn("不一致", warns)
        self.assertIn("futureSection", warns)

    # ---------------- 列表段归一化：裸数组/缺数组/非对象条目 ----------------

    def test_08_wrap_list_normalization(self):
        payload = {
            "kind": "speakthread-backup", "schemaVersion": 3, "appVersion": APP_VERSION,
            "user": {"id": self.uid_a, "name": "备份契约A"},
            "data": {
                # mistakes 裸数组（含 1 条非对象 → 剔除）
                "mistakes": [{"key": "k1::v1"}, {"key": "k2::v2"}, "oops"],
                # customAgents 对象形态
                "customAgents": {"scenes": [{"id": "s1"}]},
                # dictFeedback 裸空数组
                "dictFeedback": [],
                # quizAttempts 对象形态含非对象条目
                "quizAttempts": {"attempts": [{"id": "q1"}, "oops"]},
            },
        }
        j, c = _req(self.base, "POST", "/api/restore", payload, token=self.token_a)
        self.assertEqual(c, 200, f"归一化恢复失败：{j}")
        self.assertTrue(j.get("restored"))
        self.assertEqual(j["counts"]["mistakes"], 2)
        self.assertEqual(j["counts"]["customAgents"], 1)
        self.assertEqual(j["counts"]["dictFeedback"], 0)
        self.assertEqual(j["counts"]["quizAttempts"], 1)
        warns = j.get("warnings") or []
        self.assertTrue(any("剔除了" in w for w in warns), f"非对象条目应告警：{warns}")
        # 落盘形态与各自 load 口径一致
        self.assertEqual(_read_user_file("mistakes.json", self.uid_a),
                         {"items": [{"key": "k1::v1"}, {"key": "k2::v2"}]})
        self.assertEqual(_read_user_file("dict_feedback.json", self.uid_a), {"entries": []})
        self.assertEqual(_read_user_file("quiz_attempts.json", self.uid_a)["attempts"],
                         [{"id": "q1"}])


if __name__ == "__main__":
    unittest.main(verbosity=2)