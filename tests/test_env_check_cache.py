# -*- coding: utf-8 -*-
"""FIX-R2-20 回归：/api/env/check 60s 缓存 + ?force=1 绕过 + cached 字段。

运行： runtime\\python\\python.exe tests\\test_env_check_cache.py

验收（文档 P3-11）：
  1) 首次 GET → cached:false（实时检测）
  2) 60s 内第二次 GET → cached:true 且不再触发检测（快）
  3) ?force=1 → cached:false 且重新检测
  4) env_repair 失效缓存 → 下一次 GET 重新检测
"""
import sys
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import env_check  # noqa: E402


class FakeSelf:
    """路由分发只用到 send_json——最小替身。"""
    def __init__(self):
        self.last = None

    def send_json(self, obj, status=200):
        self.last = obj


class EnvCheckCacheTest(unittest.TestCase):
    def setUp(self):
        # 每个用例从干净缓存开始
        env_check._ENV_CACHE["at"] = 0.0
        env_check._ENV_CACHE["data"] = None
        # _build_report 换成计数替身：不跑真实逐包探测，只验证调用次数与字段
        self.calls = 0
        def fake_build():
            self.calls += 1
            return {"python": {"exists": True}, "packages": {}, "cached": None}
        self._orig_build = env_check._build_report
        env_check._build_report = fake_build

    def tearDown(self):
        env_check._build_report = self._orig_build
        env_check._ENV_CACHE["at"] = 0.0
        env_check._ENV_CACHE["data"] = None

    def test_first_call_live(self):
        s = FakeSelf()
        env_check.env_check(s, "/api/env/check")
        self.assertFalse(s.last["cached"])       # 首次实时
        self.assertEqual(self.calls, 1)

    def test_second_call_cached(self):
        s1, s2 = FakeSelf(), FakeSelf()
        env_check.env_check(s1, "/api/env/check")
        t0 = time.time()
        env_check.env_check(s2, "/api/env/check")
        elapsed = time.time() - t0
        self.assertTrue(s2.last["cached"])       # 命中缓存
        self.assertEqual(self.calls, 1)          # 没有重新检测
        self.assertLess(elapsed, 0.05)           # <50ms
        # 缓存命中时不污染缓存里的原始报告（cached 字段不写回 _ENV_CACHE）
        self.assertFalse(env_check._ENV_CACHE["data"]["cached"])

    def test_force_bypasses(self):
        s1, s2 = FakeSelf(), FakeSelf()
        env_check.env_check(s1, "/api/env/check")
        env_check.env_check(s2, "/api/env/check?force=1")
        self.assertFalse(s2.last["cached"])
        self.assertEqual(self.calls, 2)          # 重新检测

    def test_repair_invalidates(self):
        s1 = FakeSelf()
        env_check.env_check(s1, "/api/env/check")
        # 模拟 repair 的失效逻辑（与 env_repair 开头一致）
        env_check._ENV_CACHE["at"] = 0.0
        env_check._ENV_CACHE["data"] = None
        s2 = FakeSelf()
        env_check.env_check(s2, "/api/env/check")
        self.assertFalse(s2.last["cached"])
        self.assertEqual(self.calls, 2)


if __name__ == "__main__":
    unittest.main()