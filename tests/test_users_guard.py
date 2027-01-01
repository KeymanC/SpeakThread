# -*- coding: utf-8 -*-
"""FIX-09 契约测试：多用户权限收紧——重名拒绝 / 删除保护 / 改名接口。

运行： runtime\\python\\python.exe tests\\test_users_guard.py
（进程内起真实 ThreadingHTTPServer + 临时测试用户，结束后按注册清理，不污染真实数据）

覆盖（对应文档 2.7 验收用例的后端部分）：
  1) 新建重名用户（大小写/首尾空白变体）→ 400 USERNAME_TAKEN
  2) 删 u_default → 403 FORBIDDEN；无 token → 401；删自己 → 400；
     删他人不带 confirmName → 400 CONFIRM_REQUIRED；带正确 confirmName → 200
     且注册表条目与数据目录都被移除
  3) PATCH /api/users/{id}：无 token → 401；他人 token → 403 FORBIDDEN；
     重名 → 400 USERNAME_TAKEN；本人改名 → 200 且列表/登录生效
"""
import json
import os
import secrets
import shutil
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
import users as users_mod                   # noqa: E402
from common import write_json_atomic        # noqa: E402

REGISTRY_FILE = users_mod.REGISTRY_FILE     # data/users/users.json
USERS_DIR = users_mod.USERS_DIR

SUF = secrets.token_hex(2)   # 每轮唯一后缀：避免历史残留导致重名误判


def _req(base, method, path, body=None, token=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json",
               **({"X-User-Token": token} if token else {})}
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        return json.loads(urllib.request.urlopen(req).read()), 200
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


class UsersGuardTest(unittest.TestCase):
    server = None
    base = None
    made = []    # 本测试类创建过的所有 uid（tearDown 逐一清理）

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        t = threading.Thread(target=cls.server.serve_forever, daemon=True)
        t.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        # 按注册表清理：只移除本类创建的 uid + 名字前缀 u_test09 的历史残留，
        # 其余用户（含 u_default / 真实用户）原样保留
        reg = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        drop = set(cls.made) | {u["id"] for u in reg["users"]
                                if str(u.get("name") or "").startswith("u_test09")}
        reg["users"] = [u for u in reg["users"] if u["id"] not in drop]
        write_json_atomic(REGISTRY_FILE, reg)
        for uid in drop:
            d = USERS_DIR / uid
            if d.exists():
                shutil.rmtree(d)

    def _new_user(self, name):
        body, code = _req(self.base, "POST", "/api/users", {"name": name})
        self.assertEqual(code, 200, f"创建用户失败：{body}")
        self.made.append(body["id"])
        return body

    def _actor(self):
        """一个用于『他人操作』的临时用户（返回 token）。名字每次唯一。
        注意：unittest 每个测试方法新建实例，计数器必须挂类上。"""
        cls = type(self)
        cls._actor_n = getattr(cls, "_actor_n", 0) + 1
        return self._new_user(f"actor{SUF}{cls._actor_n}")["token"]

    def test_01_duplicate_name_rejected(self):
        a = self._new_user(f"Alice{SUF}")
        # 大小写变体 → USERNAME_TAKEN
        body, code = _req(self.base, "POST", "/api/users", {"name": f"alice{SUF}".upper()})
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "USERNAME_TAKEN")
        # 首尾空白变体 → USERNAME_TAKEN
        body, code = _req(self.base, "POST", "/api/users", {"name": f"  Alice{SUF}  "})
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "USERNAME_TAKEN")
        # 超长/空 → INVALID_FIELD
        body, code = _req(self.base, "POST", "/api/users", {"name": ""})
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "INVALID_FIELD")

    def test_02_delete_default_forbidden(self):
        token = self._actor()
        # 无 token → 401
        body, code = _req(self.base, "DELETE", "/api/users/u_default",
                          {"confirmName": "默认用户"})
        self.assertEqual(code, 401)
        self.assertEqual(body.get("code"), "NOT_LOGIN")
        # 带 token 删默认用户 → 403 FORBIDDEN
        body, code = _req(self.base, "DELETE", "/api/users/u_default",
                          {"confirmName": "默认用户"}, token)
        self.assertEqual(code, 403)
        self.assertEqual(body.get("code"), "FORBIDDEN")

    def test_03_delete_confirm_required(self):
        actor_token = self._actor()
        victim = self._new_user(f"u_test09_victim{SUF}")
        # 不带 confirmName → 400 CONFIRM_REQUIRED
        body, code = _req(self.base, "DELETE", f"/api/users/{victim['id']}", None, actor_token)
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "CONFIRM_REQUIRED")
        # 错误名字 → 400 CONFIRM_REQUIRED
        body, code = _req(self.base, "DELETE", f"/api/users/{victim['id']}",
                          {"confirmName": "错的名字"}, actor_token)
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "CONFIRM_REQUIRED")
        # 正确 confirmName → 200，注册表条目 + 数据目录都移除
        body, code = _req(self.base, "DELETE", f"/api/users/{victim['id']}",
                          {"confirmName": victim["name"]}, actor_token)
        self.assertEqual(code, 200)
        self.assertTrue(body.get("ok"))
        reg = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        self.assertFalse(any(u["id"] == victim["id"] for u in reg["users"]))
        self.assertFalse((USERS_DIR / victim["id"]).exists())

    def test_04_delete_self_rejected(self):
        me = self._new_user(f"u_test09_self{SUF}")
        body, code = _req(self.base, "DELETE", f"/api/users/{me['id']}",
                          {"confirmName": me["name"]}, me["token"])
        self.assertEqual(code, 400)   # 删自己 → INVALID_FIELD（先于 confirm 检查）

    def test_05_patch_rename(self):
        me = self._new_user(f"u_test09_rename{SUF}")
        new_name = f"新名{SUF}"
        # 无 token → 401
        body, code = _req(self.base, "PATCH", f"/api/users/{me['id']}", {"name": new_name})
        self.assertEqual(code, 401)
        # 他人 token → 403 FORBIDDEN
        body, code = _req(self.base, "PATCH", f"/api/users/{me['id']}",
                          {"name": new_name}, self._actor())
        self.assertEqual(code, 403)
        self.assertEqual(body.get("code"), "FORBIDDEN")
        # 重名 → 400 USERNAME_TAKEN
        dup = self._new_user(f"dup{SUF}")
        body, code = _req(self.base, "PATCH", f"/api/users/{me['id']}",
                          {"name": dup["name"]}, me["token"])
        self.assertEqual(code, 400)
        self.assertEqual(body.get("code"), "USERNAME_TAKEN")
        # 本人改名（带首尾空白，后端应 strip）→ 200 且列表生效
        body, code = _req(self.base, "PATCH", f"/api/users/{me['id']}",
                          {"name": f"  {new_name}  "}, me["token"])
        self.assertEqual(code, 200)
        self.assertEqual(body.get("name"), new_name)
        listing, _ = _req(self.base, "GET", "/api/users")
        rec = next(u for u in listing["users"] if u["id"] == me["id"])
        self.assertEqual(rec["name"], new_name)
        # 改名后旧 token 仍可登录，登录返回新名字
        body, code = _req(self.base, "POST", "/api/login", {"userId": me["id"]})
        self.assertEqual(code, 200)
        self.assertEqual(body.get("name"), new_name)


if __name__ == "__main__":
    unittest.main()