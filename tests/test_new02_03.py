# -*- coding: utf-8 -*-
"""NEW-02 / NEW-03 验收测试（2026-12-30）。

NEW-02 首跑体检向导：
  - GET /api/onboarding/check 契约：items 含 llm/tts/stt 三项，每项有
    id/title/state/detail/action 字段，state ∈ {ok, warn, fail}
NEW-03 模型下载可靠性：
  - TTS 半截文件（体积 < min_bytes）→ /api/models/status 判 incomplete + 提示重新下载
  - /api/models/selfcheck/{id}：已装音色 → ok=true；截断音色 → ok=false 且指出问题；
    未知 id → 404；LLM 条目 → 沿用 _status_one 口径
  - 下载状态条目带 stage 字段（main/config/verify 之一或 None）——进程内单测
    _download 相关纯逻辑不便起真实下载，改为直接验证 MODELS 表与 _status_one 联动。

运行：runtime\\python\\python.exe tests\\test_new02_03.py
（pytest 兼容：python -m pytest tests/test_new02_03.py -q）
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
import models as models_mod                  # noqa: E402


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


class New02OnboardingTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        # 自愈：清上次被强杀残留的「体检测试」用户，防 USERNAME_TAKEN
        if users_mod.REGISTRY_FILE.exists():
            reg = json.loads(users_mod.REGISTRY_FILE.read_text(encoding="utf-8"))
            leftovers = [u for u in reg["users"] if str(u.get("name", "")).startswith("体检测试")]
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
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "体检测试"})
        assert ca == 200, f"创建测试用户失败：{ra}"
        cls.uid, cls.token = ra["id"], ra["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        reg_file = users_mod.REGISTRY_FILE
        if reg_file.exists():
            reg = json.loads(reg_file.read_text(encoding="utf-8"))
            reg["users"] = [u for u in reg["users"] if u.get("id") != cls.uid]
            users_mod.save_registry(reg)
        d = users_mod.USERS_DIR / cls.uid
        if d.exists():
            shutil.rmtree(d)

    def test_onboarding_check_contract(self):
        j, c = _get(self.base, "/api/onboarding/check", token=self.token)
        self.assertEqual(c, 200)
        items = j.get("items")
        self.assertIsInstance(items, list)
        ids = [x.get("id") for x in items]
        self.assertEqual(sorted(ids), ["llm", "stt", "tts"], f"体检项不齐：{ids}")
        for it in items:
            self.assertIn(it.get("id"), ("llm", "stt", "tts"))
            self.assertIsInstance(it.get("title"), str)
            self.assertIn(it.get("state"), ("ok", "warn", "fail"))
            self.assertIsInstance(it.get("detail"), str)
            self.assertIn("action", it)          # None 或 "models"
        # action 只允许 None 或 models（前端按它跳模型库）
        for it in items:
            self.assertIn(it.get("action"), (None, "models"))
        # NEW-R2-04「状态 × 动作」矩阵：actionLabel 口径——
        # ok 项不得标「去修复 →」；warn/fail 且有 action 的项给「去修复 →」
        for it in items:
            if it.get("action") == "models":
                label = it.get("actionLabel")
                self.assertIsInstance(label, str, f"{it['id']} 缺 actionLabel")
                if it["state"] == "ok":
                    self.assertNotEqual(label, "去修复 →", f"ok 项 {it['id']} 文案应是「查看模型库」")
                else:
                    self.assertEqual(label, "去修复 →")


class New03ModelsReliabilityTest(unittest.TestCase):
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

    # ---------------- _status_one：TTS 截断文件 ----------------

    def test_tts_truncated_file_incomplete(self):
        """验收口径：下载中断留下半截 onnx（有 json 但体积不足）→ incomplete。"""
        tmp = ROOT / "runtime" / "_test_models_new03"
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True, exist_ok=True)
        old_dir = models_mod.MODELS_DIR
        models_mod.MODELS_DIR = tmp
        try:
            mid = "en_US-lessac-medium"
            m = next(x for x in models_mod.MODELS if x["id"] == mid)
            p = models_mod.model_local_path(mid)
            # ① 半截文件 + 配套 json → incomplete，reason 提示重新下载
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x" * 1024)                      # 1 KB << min_bytes
            p.with_suffix(".onnx.json").write_text("{}", encoding="utf-8")
            st = models_mod._status_one(m, {})
            self.assertFalse(st["installed"])
            self.assertTrue(st["incomplete"])
            self.assertIn("重新下载", st.get("reason", ""))
            # ② 体积达标 → installed（用 min_bytes 边界值模拟完整文件）
            p.write_bytes(b"y" * int(m["min_bytes"]))
            st2 = models_mod._status_one(m, {})
            self.assertTrue(st2["installed"])
            self.assertFalse(st2["incomplete"])
            # ③ 缺 json → 维持原口径 incomplete
            p.write_bytes(b"y" * int(m["min_bytes"]))
            meta = p.with_suffix(".onnx.json")
            meta.unlink()
            st3 = models_mod._status_one(m, {})
            self.assertTrue(st3["incomplete"])
            self.assertIn(".onnx.json", st3.get("reason", ""))
        finally:
            models_mod.MODELS_DIR = old_dir
            shutil.rmtree(tmp, ignore_errors=True)

    # ---------------- selfcheck 端点 ----------------

    def test_selfcheck_unknown_id_404(self):
        j, c = _get(self.base, "/api/models/selfcheck/__no_such_model__")
        self.assertEqual(c, 404)
        self.assertEqual(j.get("code"), "NOT_FOUND")

    def test_selfcheck_contract(self):
        """已装/未装的音色都返回契约结构：id/kind/ok/checks[]。"""
        for mid in ("en_US-lessac-medium", "qwen2.5-3b-gguf"):
            j, c = _get(self.base, f"/api/models/selfcheck/{mid}")
            self.assertEqual(c, 200, f"selfcheck {mid} 失败：{j}")
            self.assertEqual(j.get("id"), mid)
            self.assertIsInstance(j.get("kind"), str)
            self.assertIsInstance(j.get("ok"), bool)
            checks = j.get("checks")
            self.assertIsInstance(checks, list)
            self.assertGreater(len(checks), 0)
            for ch in checks:
                self.assertIsInstance(ch.get("name"), str)
                self.assertIsInstance(ch.get("ok"), bool)
                self.assertIsInstance(ch.get("detail"), str)

    def test_selfcheck_tts_truncated(self):
        """截断音色 → selfcheck ok=false，checks 里指出 main 不完整。"""
        tmp = ROOT / "runtime" / "_test_models_new03b"
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True, exist_ok=True)
        old_dir = models_mod.MODELS_DIR
        models_mod.MODELS_DIR = tmp
        try:
            mid = "en_US-lessac-medium"
            p = models_mod.model_local_path(mid)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x" * 2048)
            p.with_suffix(".onnx.json").write_text(
                json.dumps({"model_name": "test"}), encoding="utf-8")
            j, c = _get(self.base, f"/api/models/selfcheck/{mid}")
            self.assertEqual(c, 200)
            self.assertFalse(j["ok"])
            main_check = next(ch for ch in j["checks"] if ch["name"] == "main")
            self.assertFalse(main_check["ok"])
            self.assertIn("重新下载", main_check["detail"])
            # json 损坏 → config 项也不通过
            p.with_suffix(".onnx.json").write_text("{broken", encoding="utf-8")
            j2, _ = _get(self.base, f"/api/models/selfcheck/{mid}")
            cfg = next(ch for ch in j2["checks"] if ch["name"] == "config")
            self.assertFalse(cfg["ok"])
        finally:
            models_mod.MODELS_DIR = old_dir
            shutil.rmtree(tmp, ignore_errors=True)

    # ---------------- stage 字段：下载状态条目契约 ----------------

    def test_download_status_entry_shape(self):
        """FIX-R3-07：/api/models/download/status 已废弃 → 410 GONE（请改用 /api/models/download/tasks）。"""
        j, c = _get(self.base, "/api/models/download/status")
        self.assertEqual(c, 410)
        self.assertEqual(j.get("code"), "GONE")


if __name__ == "__main__":
    unittest.main(verbosity=2)