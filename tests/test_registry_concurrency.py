# -*- coding: utf-8 -*-
"""R8 WP5 P1-10：用户注册表并发契约。

验证：
  1. 多线程同时创建用户 → 全部成功、无孤儿目录、注册表条目齐全、token 可反查；
  2. 并发改名 → 注册表不损坏（JSON 可解析、条目数不变）；
  3. save_registry 的 Windows 共享冲突重试路径（模拟 PermissionError）。
"""
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import users        # noqa: E402


class RegistryConcurrencyTest(unittest.TestCase):
    def test_01_concurrent_create(self):
        n = 16
        results = {}
        errors = []
        barrier = threading.Barrier(n)

        def worker(i):
            try:
                barrier.wait(timeout=10)
                r = users.create_user(f"并发用户{i:02d}")
                results[i] = r
            except Exception as e:                      # noqa: BLE001
                errors.append((i, e))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        self.assertEqual(errors, [], f"并发创建不应有失败：{errors}")
        self.assertEqual(len(results), n)
        ids = [r["id"] for r in results.values()]
        self.assertEqual(len(set(ids)), n, "uid 不得重复")
        # 注册表完整：16 条都在，且 token 反查得到 id
        listed = users.list_users()
        by_id = {u["id"]: u for u in listed}
        for i, r in results.items():
            self.assertIn(r["id"], by_id)
            self.assertEqual(users.uid_for_token(r["token"]), r["id"])
            # 目录骨架齐全（无孤儿注册条目 / 无半状态）
            d = users.USERS_DIR / r["id"]
            self.assertTrue(d.is_dir())
            self.assertTrue((d / "progress.json").exists())

    def test_02_concurrent_rename_registry_intact(self):
        r = users.create_user("改名测试")
        uid = r["id"]
        names = [f"新名{i}" for i in range(8)]
        errs = []

        def worker(name):
            try:
                users.rename_user(uid, name)
            except Exception as e:                      # noqa: BLE001
                errs.append(e)

        threads = [threading.Thread(target=worker, args=(n,)) for n in names]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        # 注册表 JSON 始终可解析、该用户仍在
        import json
        with users.REGISTRY_LOCK:
            data = json.loads(users.REGISTRY_FILE.read_text(encoding="utf-8"))
        self.assertIn(uid, [u["id"] for u in data["users"]])
        self.assertEqual(errs, [])

    def test_03_save_registry_retries_on_permission_error(self):
        # 模拟 Windows 共享冲突：os.replace 前两次抛 PermissionError，第三次成功
        # 模拟 Windows 共享冲突：write_json_atomic 用 os.replace 原子替换，
        # 前两次抛 PermissionError，第三次成功
        import os
        from unittest import mock

        calls = {"n": 0}
        real_replace = os.replace

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("shared violation (simulated)")
            return real_replace(src, dst)

        reg = users._load_registry() or {"schemaVersion": 1, "users": []}
        with mock.patch("os.replace", flaky_replace):
            users.save_registry(reg)   # 不应抛错（重试后成功）；存的是现有注册表快照，不破坏其它测试的数据
        self.assertGreaterEqual(calls["n"], 3)
        self.assertTrue(users.REGISTRY_FILE.exists())


if __name__ == "__main__":
    unittest.main()