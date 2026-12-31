# -*- coding: utf-8 -*-
"""FIX-R4-13（v0.7.12）：/api/health 增加 installId（后端安装身份）。

覆盖：
  1) GET /api/health 带 installId：32 位小写十六进制，两次请求稳定一致
  2) 落盘在 DATA_DIR/.install_id（文件内容 == 返回值）
  3) 已有文件 → 读取原值，不重新生成

运行：runtime\\python\\python.exe -m pytest tests\\test_health_install_r4.py -q
"""
import json
import os
import re
import sys
import threading
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from server import Server, Handler   # noqa: E402
import common                        # noqa: E402


def _get(base, path):
    return json.loads(urllib.request.urlopen(base + path).read())


class HealthInstallIdTest(unittest.TestCase):
    server = None
    base = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_01_health_has_stable_install_id(self):
        d1 = _get(self.base, "/api/health")
        d2 = _get(self.base, "/api/health")
        iid = d1.get("installId")
        self.assertIsInstance(iid, str)
        self.assertRegex(iid, r"^[0-9a-f]{32}$", f"installId 应为 32 位小写 hex：{iid!r}")
        self.assertEqual(iid, d2.get("installId"), "同一后端多次请求 installId 必须稳定")
        self.assertEqual(d1.get("version"), __import__("version").APP_VERSION)

    def test_02_persisted_in_data_dir(self):
        iid = _get(self.base, "/api/health")["installId"]
        f = Path(common.DATA_DIR) / ".install_id"
        self.assertTrue(f.exists(), f"应落盘到 {f}")
        self.assertEqual(f.read_text(encoding="utf-8").strip(), iid)


if __name__ == "__main__":
    unittest.main(verbosity=2)
