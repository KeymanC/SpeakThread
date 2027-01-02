# -*- coding: utf-8 -*-
"""R12（v0.7.24，审计 §3.24.1/§3.24.2）数据可靠性契约测试：
① GET/POST /api/state：学习状态服务端为源——往返一致 / 白名单过滤（白名单外
   字段不落盘）/ 512KB 上限拒绝 / 未登录 401（私有路由）；
② GET /api/backups：列出当前用户 backups/ 条目（每日备份 + 现场目录）；
③ POST /api/backups/restore：现场恢复往返成功（先留 pre-restore 现场）/
   路径穿越与不存在条目拒绝 / 未登录 401；
④ 损坏自愈：chats.json / reviews.json / progress.json 截断损坏后读接口仍能
   返回，且从 backups 里最新可解析副本回退；/api/recovery 报告恢复事件。

隔离口径（与 test_backup_v3.py 一致）：import 前设 SPEAKTHREAD_DATA_DIR 到
临时目录，全程零接触真实 data/；结束删临时目录。
运行：runtime\\python\\python.exe -m pytest tests\\test_state_sync_r12.py -q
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
_tmp_data = Path(tempfile.mkdtemp(prefix="ll-state-sync-"))
os.environ["SPEAKTHREAD_DATA_DIR"] = str(_tmp_data)

from server import Server, Handler           # noqa: E402
import users                                  # noqa: E402
import store                                  # noqa: E402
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


def _write_user_file(uid, name, obj):
    p = users.user_file(name, uid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _corrupt_user_file(uid, name):
    """把用户私有文件截断成非法 JSON（模拟磁盘损坏）。"""
    p = users.user_file(name, uid)
    p.parent.mkdir(parents=True, exist_ok=True)
    raw = p.read_text(encoding="utf-8") if p.exists() else "{}"
    p.write_text(raw[: max(1, len(raw) // 2)] + "{corrupt", encoding="utf-8")


def _user_backups(uid):
    return users.user_dir(uid) / "backups"


class StateSyncTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        r, c = _req(cls.base, "POST", "/api/users", {"name": "状态同步契约"})
        assert c == 200, f"创建测试用户失败：{r}"
        cls.uid, cls.token = r["id"], r["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(_tmp_data, ignore_errors=True)

    # ---------------- §3.24.1：GET/POST /api/state ----------------

    def test_01_state_roundtrip(self):
        state = {"wordbook": {"items": ["apple", "banana"]},
                 "favorites": ["c_1"], "streak": {"days": 3},
                 "srsQueue": [{"word": "apple", "result": "ok"}],
                 "progressPending": [], "draft": {"messages": ["hi"]},
                 "settings": {"voice": {"accent": 0.5}}}
        j, c = _req(self.base, "POST", "/api/state",
                    {"state": state, "updatedAt": 1700000000000}, token=self.token)
        self.assertEqual(c, 200)
        self.assertTrue(j.get("ok"))
        g, c = _req(self.base, "GET", "/api/state", token=self.token)
        self.assertEqual(c, 200)
        self.assertEqual(g.get("updatedAt"), 1700000000000)
        self.assertEqual(g.get("state"), state)   # 往返一致

    def test_02_state_whitelist_filter(self):
        # 白名单外字段（如 token / 任意键）一律不落盘——服务端只收学习状态
        _write_user_file(self.uid, "state.json", {"schemaVersion": 1, "updatedAt": 1, "data": {}})
        state = {"wordbook": {"items": ["x"]}, "evil": "should-not-persist"}
        j, c = _req(self.base, "POST", "/api/state", {"state": state}, token=self.token)
        self.assertEqual(c, 200)
        g, _ = _req(self.base, "GET", "/api/state", token=self.token)
        self.assertNotIn("evil", g["state"])
        self.assertIn("wordbook", g["state"])

    def test_03_state_size_limit(self):
        # >512KB 的 state 拒绝写入（防失控撑盘），错误契约 {error, code}
        big = {"wordbook": {"items": ["x" * 1024] * 600}}
        j, c = _req(self.base, "POST", "/api/state", {"state": big}, token=self.token)
        self.assertEqual(c, 400)
        self.assertEqual(j.get("code"), "INVALID_STATE")

    def test_04_state_requires_auth(self):
        # 未登录 → 401 NOT_LOGIN（state/backups/recovery 触及用户私有数据）
        _, c = _req(self.base, "GET", "/api/state")
        self.assertEqual(c, 401)
        _, c = _req(self.base, "POST", "/api/state", {"state": {}})
        self.assertEqual(c, 401)
        _, c = _req(self.base, "GET", "/api/backups")
        self.assertEqual(c, 401)
        _, c = _req(self.base, "POST", "/api/backups/restore", {"name": "x"})
        self.assertEqual(c, 401)

    # ---------------- §3.24.2：备份列表 / 恢复 ----------------

    def test_05_backups_list(self):
        bdir = _user_backups(self.uid)
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "progress-2026-01-01.json").write_text('{"day": {}}', encoding="utf-8")
        snap = bdir / "pre-restore-20260102"
        snap.mkdir(exist_ok=True)
        (snap / "progress.json").write_text('{"day": {}}', encoding="utf-8")
        j, c = _req(self.base, "GET", "/api/backups", token=self.token)
        self.assertEqual(c, 200)
        names = {b["name"] for b in j["backups"]}
        self.assertIn("progress-2026-01-01.json", names)
        self.assertIn("pre-restore-20260102/", names)   # 现场目录带 / 后缀

    def test_06_restore_roundtrip(self):
        # 现场恢复：backups/<name>/progress.json 拷回 live，先留 pre-backup-restore 现场
        bdir = _user_backups(self.uid)
        snap = bdir / "snap-roundtrip"
        snap.mkdir(parents=True, exist_ok=True)
        (snap / "progress.json").write_text(json.dumps({"schemaVersion": 2, "day": {"date": "2026-01-01", "mins": 42}}), encoding="utf-8")
        _write_user_file(self.uid, "progress.json", {"schemaVersion": 2, "day": {"date": "2026-01-02", "mins": 1}})
        j, c = _req(self.base, "POST", "/api/backups/restore", {"name": "snap-roundtrip"}, token=self.token)
        self.assertEqual(c, 200)
        self.assertTrue(j.get("ok"))
        self.assertIn("progress.json", j.get("restored") or [])
        # live 文件已被拷回
        d = json.loads(users.user_file("progress.json", self.uid).read_text(encoding="utf-8"))
        self.assertEqual(d["day"]["mins"], 42)
        # 恢复前留了现场（出错还能退回去）
        self.assertTrue(any(p.name.startswith("pre-backup-restore-") for p in bdir.iterdir()))

    def test_07_restore_rejects_traversal(self):
        # 防路径穿越：含 / \ .. 或以 . 开头的条目名一律 400；不存在的 404
        _, c = _req(self.base, "POST", "/api/backups/restore", {"name": "../users.json"}, token=self.token)
        self.assertEqual(c, 400)
        _, c = _req(self.base, "POST", "/api/backups/restore", {"name": "..\\x"}, token=self.token)
        self.assertEqual(c, 400)
        _, c = _req(self.base, "POST", "/api/backups/restore", {"name": ".hidden"}, token=self.token)
        self.assertEqual(c, 400)
        _, c = _req(self.base, "POST", "/api/backups/restore", {"name": "no-such-snap"}, token=self.token)
        self.assertEqual(c, 404)

    # ---------------- §3.24.2：损坏自愈 ----------------

    def _seed_backup(self, name, obj):
        """在用户 backups/ 放一份可解析的每日备份副本（自愈源）。"""
        bdir = _user_backups(self.uid)
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / f"{name.split('.')[0]}-2026-01-01.json").write_text(
            json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def test_08_chats_selfheal(self):
        # 先写一份真实归档，再截断损坏 → GET /api/chats 仍能返回并从备份回退
        good = {"schemaVersion": 1, "chats": [{"id": "c_heal", "startedAt": 1,
                                               "messages": [{"text": "hello", "time": "10:00"}]}]}
        _write_user_file(self.uid, "chats.json", good)
        self._seed_backup("chats.json", good)
        _corrupt_user_file(self.uid, "chats.json")
        j, c = _req(self.base, "GET", "/api/chats", token=self.token)
        self.assertEqual(c, 200)
        ids = [x["id"] for x in j.get("chats") or []]
        self.assertIn("c_heal", ids)
        # 仅服务端条目也应有摘要（§3.24.3 preview）
        rec = next(x for x in j["chats"] if x["id"] == "c_heal")
        self.assertEqual(rec.get("preview"), "hello")
        self.assertEqual(rec.get("lastTime"), "10:00")
        # /api/recovery 报告了这次自愈
        r, c = _req(self.base, "GET", "/api/recovery", token=self.token)
        self.assertEqual(c, 200)
        files = {e["file"] for e in r.get("recovery") or []}
        self.assertIn("chats.json", files)

    def test_09_reviews_selfheal(self):
        good = {"apple": {"level": 1, "due": "2026-01-02"}}
        _write_user_file(self.uid, "reviews.json", good)
        self._seed_backup("reviews.json", good)
        _corrupt_user_file(self.uid, "reviews.json")
        j, c = _req(self.base, "GET", "/api/reviews", token=self.token)
        self.assertEqual(c, 200)
        self.assertIn("apple", j.get("reviews") or {})

    def test_10_progress_selfheal(self):
        good = {"schemaVersion": 2, "day": {"date": store.today_date(), "mins": 7,
                                            "rounds": 1, "sets": 0, "streak": {"days": 2}},
                "history": {}}
        _write_user_file(self.uid, "progress.json", good)
        self._seed_backup("progress.json", good)
        _corrupt_user_file(self.uid, "progress.json")
        j, c = _req(self.base, "GET", "/api/progress", token=self.token)
        self.assertEqual(c, 200)
        self.assertEqual(j["progress"]["day"]["mins"], 7)

    def test_11_backup_keep_14(self):
        # 保留天数 7→14（§3.24.2）：常量口径守卫
        self.assertEqual(store.BACKUP_KEEP, 14)


if __name__ == "__main__":
    unittest.main()