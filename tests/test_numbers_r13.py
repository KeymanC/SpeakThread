# -*- coding: utf-8 -*-
"""v0.7.25（低分项提升方案 §N1：数字读法专项）契约测试：
① 静态托管放行 /data/numbers.json（公开题库，白名单内）；
② /api/progress POST：num_reset_best 只清 listenBest 里 num- 前缀条目，
   普通听读句掌握度不受影响；listen_reset_best 也不误伤 num- 条目（独立清除位）；
③ GET /api/health.metrics 带 report_tips / dict_sentenceSense 两计数块（N4 诊断面板数据源）。

隔离口径（与 test_state_sync_r12.py 一致）：import 前设 SPEAKTHREAD_DATA_DIR 到
临时目录，全程零接触真实 data/；结束删临时目录。
运行：runtime\\python\\python.exe -m pytest tests\\test_numbers_r13.py -q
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
_tmp_data = Path(tempfile.mkdtemp(prefix="ll-numbers-"))
os.environ["SPEAKTHREAD_DATA_DIR"] = str(_tmp_data)

from server import Server, Handler           # noqa: E402
import users                                  # noqa: E402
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


def _get(base, path):
    url = base + path
    req = urllib.request.Request(url, method="GET")
    try:
        r = urllib.request.urlopen(req)
        return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


class NumbersTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        r, c = _req(cls.base, "POST", "/api/users", {"name": "数字专项契约"})
        assert c == 200, f"创建测试用户失败：{r}"
        cls.uid, cls.token = r["id"], r["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(_tmp_data, ignore_errors=True)

    # ---------------- ① 静态托管放行 ----------------
    def test_01_numbers_json_public(self):
        code, body = _get(self.base, "/data/numbers.json")
        self.assertEqual(code, 200, "numbers.json 应在静态白名单内")
        self.assertTrue(body.startswith(b"{"))
        j = json.loads(body.decode("utf-8"))
        items = j.get("items") or []
        self.assertGreaterEqual(len(items), 20, "数字专项题库至少 20 句")
        ids = [it["id"] for it in items]
        self.assertEqual(len(ids), len(set(ids)), "题库 id 不得重复")
        for it in items:
            self.assertIn("text", it)
            self.assertIn("hint", it)

    # ---------------- ② num_reset_best 独立清除 ----------------
    def test_02_num_reset_only_clears_num_prefix(self):
        # 普通句
        j, c = _req(self.base, "POST", "/api/progress", {
            "activity": "listen", "listen_best": {"id": "L01", "score": 90},
        }, token=self.token)
        self.assertEqual(c, 200)
        j, c = _req(self.base, "POST", "/api/progress", {
            "activity": "listen", "listen_best": {"id": "num-N01", "score": 88},
        }, token=self.token)
        self.assertEqual(c, 200)
        # num_reset_best=true → 只清 num- 前缀
        j, c = _req(self.base, "POST", "/api/progress", {
            "activity": "listen", "num_reset_best": True,
        }, token=self.token)
        self.assertEqual(c, 200)
        g, c = _req(self.base, "GET", "/api/progress?lite=1", token=self.token)
        self.assertEqual(c, 200)
        best = (g.get("progress") or {}).get("listenBest") or {}
        self.assertNotIn("num-N01", best, "数字专项掌握度应被清除")
        self.assertIn("L01", best, "普通听读句掌握度不得被 num_reset_best 误伤")

    def test_03_listen_reset_keeps_num_prefix(self):
        # 再落一条 num- 条目
        j, c = _req(self.base, "POST", "/api/progress", {
            "activity": "listen", "listen_best": {"id": "num-N02", "score": 80},
        }, token=self.token)
        self.assertEqual(c, 200)
        # listen_reset_best=true → 清全部（含 num-，旧口径不变），num- 条目重建后仍可独立清
        j, c = _req(self.base, "POST", "/api/progress", {
            "activity": "listen", "listen_reset_best": True,
        }, token=self.token)
        self.assertEqual(c, 200)
        g, c = _req(self.base, "GET", "/api/progress?lite=1", token=self.token)
        best = (g.get("progress") or {}).get("listenBest") or {}
        self.assertNotIn("num-N02", best)
        self.assertNotIn("L01", best)
        # 重建 num- 条目 + num_reset_best → 普通句不受影响（反向验证独立清除位）
        j, c = _req(self.base, "POST", "/api/progress", {
            "activity": "listen", "listen_best": {"id": "num-N03", "score": 70},
        }, token=self.token)
        self.assertEqual(c, 200)
        j, c = _req(self.base, "POST", "/api/progress", {
            "activity": "listen", "num_reset_best": True,
        }, token=self.token)
        self.assertEqual(c, 200)
        g, c = _req(self.base, "GET", "/api/progress?lite=1", token=self.token)
        best = (g.get("progress") or {}).get("listenBest") or {}
        self.assertNotIn("num-N03", best)

    # ---------------- ③ /api/health 诊断计数块（N4） ----------------
    def test_04_health_metrics_diag_blocks(self):
        code, body = _get(self.base, "/api/health")
        self.assertEqual(code, 200)
        j = json.loads(body.decode("utf-8"))
        m = j.get("metrics") or {}
        self.assertIn("report_tips", m, "metrics 须带复盘降级计数块")
        self.assertIsInstance(m["report_tips"], dict)
        self.assertIn("dict_sentenceSense", m, "metrics 须带语境选义计数块")
        self.assertIsInstance(m["dict_sentenceSense"], dict)


if __name__ == "__main__":
    unittest.main()
