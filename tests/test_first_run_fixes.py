# -*- coding: utf-8 -*-
"""2026-12-31 首次使用全流程修复（P0/P1/P2）回归测试。

运行： runtime\\python\\python.exe tests\\test_first_run_fixes.py

覆盖：
  1) models.normalize_local_url —— localhost / [::1] → 127.0.0.1（无模型时 5~7s 白等根因）
  2) models.recommend_llm_id —— 推荐口径统一（已装取最大 / 未装按 GPU / 兜底）
  3) runtime_manager.RUNTIME.state_view —— 未知 jobId → jobUnknown=True（前端不再空转 150s）
  4) download_manager —— forget 清记录 + 并发 _persist 不丢/不炸（P1-5）
  5) ai.rearm_model —— 下载完成后清缓存并重新预热（P1-1）
  6) 体检 /api/onboarding/check —— LLM 三态：运行中 / 已下载未启用(activate:X) / 未安装（P0-3）
  7) env_check._check_models —— any_of + required，可选模型只进 optional_missing（P2-3）
  8) env_check._check_models —— P2 口径统一（2026-12-31）：截断 gguf 报
     missing（不再 present）+ missing_reasons 带「重新下载」提示
"""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "api"))


class FakeSelf:
    def __init__(self):
        self.last = None

    def send_json(self, obj, status=200):
        self.last = obj


class NormalizeUrlTest(unittest.TestCase):
    def test_normalize(self):
        import models
        n = models.normalize_local_url
        self.assertEqual(n("http://localhost:8080/v1/chat/completions"), "http://127.0.0.1:8080/v1/chat/completions")
        self.assertEqual(n("http://[::1]:8080"), "http://127.0.0.1:8080")
        self.assertEqual(n("http://::1:8080/v1"), "http://127.0.0.1:8080/v1")
        self.assertEqual(n("http://127.0.0.1:8080"), "http://127.0.0.1:8080")
        self.assertEqual(n("https://api.openai.com/v1"), "https://api.openai.com/v1")
        self.assertEqual(n("http://localhost.example.com:8080"), "http://localhost.example.com:8080")
        self.assertEqual(n(""), "")


class RecommendLlmTest(unittest.TestCase):
    def setUp(self):
        import models
        self.models = models
        self._orig_gpu = models._hw_has_gpu

    def tearDown(self):
        self.models._hw_has_gpu = self._orig_gpu

    def test_installed_largest_wins(self):
        pubs = [
            {"id": "qwen2.5-3b-gguf", "kind": "llm", "channel": "local", "installed": True, "size": "2.0 GB"},
            {"id": "qwen2.5-7b-gguf", "kind": "llm", "channel": "local", "installed": True, "size": "2.9 GB"},
        ]
        self.assertEqual(self.models.recommend_llm_id(pubs), "qwen2.5-7b-gguf")

    def test_not_installed_by_gpu(self):
        pubs = [
            {"id": "qwen2.5-3b-gguf", "kind": "llm", "channel": "local", "installed": False, "size": "2.0 GB"},
            {"id": "qwen2.5-7b-gguf", "kind": "llm", "channel": "local", "installed": False, "size": "2.9 GB"},
        ]
        self.models._hw_has_gpu = lambda: True
        self.assertEqual(self.models.recommend_llm_id(pubs), "qwen2.5-7b-gguf")
        self.models._hw_has_gpu = lambda: False
        self.assertEqual(self.models.recommend_llm_id(pubs), "qwen2.5-3b-gguf")

    def test_only_incomplete_falls_back_to_hw(self):
        pubs = [
            {"id": "qwen2.5-7b-gguf", "kind": "llm", "channel": "local", "installed": True, "incomplete": True, "size": "2.9 GB"},
            {"id": "qwen2.5-3b-gguf", "kind": "llm", "channel": "local", "installed": False, "size": "2.0 GB"},
        ]
        self.models._hw_has_gpu = lambda: True
        self.assertEqual(self.models.recommend_llm_id(pubs), "qwen2.5-7b-gguf")  # 按硬件档位给候选，不算已装


class StateViewUnknownJobTest(unittest.TestCase):
    def test_unknown_job(self):
        import runtime_manager as rm
        with mock.patch.object(rm, "_load_last_job", return_value=None), \
             mock.patch.object(rm, "job_state", return_value=None), \
             mock.patch.object(rm, "model_state", return_value={}), \
             mock.patch.object(rm, "running_alias", return_value="qwen2.5-7b"):
            v = rm.RUNTIME.state_view("sw_never_existed")
        self.assertIsNone(v["job"])
        self.assertTrue(v["jobUnknown"])
        self.assertEqual(v["runningAlias"], "qwen2.5-7b")

    def test_no_job_id_not_unknown(self):
        import runtime_manager as rm
        with mock.patch.object(rm, "_load_last_job", return_value=None), \
             mock.patch.object(rm, "model_state", return_value={}), \
             mock.patch.object(rm, "running_alias", return_value=""):
            v = rm.RUNTIME.state_view()
        self.assertFalse(v["jobUnknown"])


class DownloadManagerForgetTest(unittest.TestCase):
    def setUp(self):
        import download_manager as dm
        self.dm = dm
        self._orig_file = dm.TASKS_FILE
        self.tmp = tempfile.TemporaryDirectory()
        dm.TASKS_FILE = Path(self.tmp.name) / "downloads.json"
        self.mgr = dm.DownloadManager()

    def tearDown(self):
        self.dm.TASKS_FILE = self._orig_file
        self.tmp.cleanup()

    def _add(self, mid, state):
        t = self.dm.DownloadTask(mid, "llm" if mid.startswith("qwen") else "stt")
        t.state = state
        self.mgr._tasks[mid] = t

    def test_forget_done_task(self):
        self._add("qwen2.5-7b-gguf", "done")
        self.mgr._persist()
        self.assertTrue(self.mgr.forget("qwen2.5-7b-gguf"))
        self.assertNotIn("qwen2.5-7b-gguf", json.loads(self.dm.TASKS_FILE.read_text(encoding="utf-8"))["tasks"])
        self.assertFalse(self.mgr.forget("qwen2.5-7b-gguf"))

    def test_forget_skips_active(self):
        self._add("qwen2.5-7b-gguf", "downloading")
        self.assertFalse(self.mgr.forget("qwen2.5-7b-gguf"))
        self.assertIn("qwen2.5-7b-gguf", self.mgr._tasks)

    def test_concurrent_persist(self):
        # P1-5：多个下载线程同时推进度/落盘，不得抛异常或写出半截 JSON
        for i in range(4):
            self._add(f"qwen2.5-3b-gguf" if i == 0 else f"stt-{i}", "downloading")
        errs = []

        def worker(mid):
            try:
                for n in range(40):
                    self.mgr._update(mid, done=n, total=100)
            except Exception as e:  # noqa: BLE001
                errs.append(repr(e))
        ts = [threading.Thread(target=worker, args=(m,)) for m in list(self.mgr._tasks)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errs, [])
        data = json.loads(self.dm.TASKS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(data.get("tasks") or {}), 4)


class RearmModelTest(unittest.TestCase):
    def test_rearm_stt(self):
        import ai
        called = []
        orig_stt, orig_tts = ai.warm_stt_async, ai.warm_tts_async
        ai.warm_stt_async = lambda: called.append("stt")
        ai.warm_tts_async = lambda: called.append("tts")
        try:
            with ai._STT_LOCK:
                ai._STT["model"] = object()
                ai._STT["path"] = "x"
            ai._STT_CACHE["a"] = 1
            ai.WARM["stt"] = {"state": "failed", "detail": "未找到可用的本地语音识别模型"}
            ai.rearm_model("stt")
            self.assertIsNone(ai._STT["model"])
            self.assertEqual(ai._STT_CACHE, {})
            self.assertEqual(ai.WARM["stt"]["state"], "idle")
            ai.WARM["tts"] = {"state": "failed", "detail": "x"}
            ai.rearm_model("tts")
            self.assertEqual(ai.WARM["tts"]["state"], "idle")
            self.assertEqual(called, ["stt", "tts"])
        finally:
            ai.warm_stt_async, ai.warm_tts_async = orig_stt, orig_tts
            ai.WARM["stt"] = {"state": "idle", "detail": "", "ms": 0}
            ai.WARM["tts"] = {"state": "idle", "detail": "", "ms": 0}
            ai.reset_warm()


class OnboardingThreeStatesTest(unittest.TestCase):
    def setUp(self):
        import routes_get as rg
        import model_runtime as mr
        import models
        self.rg, self.mr, self.models = rg, mr, models
        self.patches = [
            mock.patch.object(rg, "stt_installed_paths", return_value={rg.DEFAULT_STT_MODEL}),
            mock.patch.object(rg, "find_stt_model", return_value=None),
            mock.patch.object(rg, "_status_one", return_value={"installed": True, "reason": "已安装"}),
            mock.patch.object(mr, "alias_of", side_effect=lambda m: (__import__("re").search(r"--alias\s+(\S+)", m.get("install", "")) or [None, m["id"]])[1]),
        ]
        for p in self.patches:
            p.start()
        self.rg.WARM["stt"] = {"state": "ready", "detail": ""}
        # 2027-01-02：体检聚合改用 _guard_running_alias 后，下面各 test 直接赋值会
        # 污染模块属性（守卫守卫的缓存函数）——tearDown 必须还原，否则后续
        # grammar/guard 测试会被假「运行中」别名拦成 409。
        self._orig_guard = mr._guard_running_alias

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.mr._guard_running_alias = self._orig_guard
        self.rg.WARM["stt"] = {"state": "idle", "detail": "", "ms": 0}

    def _call(self):
        s = FakeSelf()
        self.rg._get_onboarding_check(s, "/api/onboarding/check")
        return {it["id"]: it for it in s.last["items"]}

    def test_running(self):
        # 2027-01-02：体检聚合改用带缓存的快速探活 _guard_running_alias（原 running_alias 裸探 3s）
        self.mr._guard_running_alias = lambda: "qwen2.5-7b"
        items = self._call()
        self.assertEqual(items["llm"]["state"], "ok")
        self.assertIn("qwen2.5-7b", items["llm"]["detail"])

    def test_installed_not_running(self):
        self.mr._guard_running_alias = lambda: None
        with mock.patch.object(self.rg, "model_installed", side_effect=lambda mid: mid == "qwen2.5-7b-gguf"), \
             mock.patch.object(self.models, "recommend_llm_id", return_value="qwen2.5-7b-gguf"):
            items = self._call()
        llm = items["llm"]
        self.assertEqual(llm["state"], "warn")
        self.assertEqual(llm["action"], "activate:qwen2.5-7b-gguf")
        self.assertEqual(llm["actionLabel"], "▶ 立即启用")
        self.assertIn("还没加载", llm["detail"])

    def test_none_installed(self):
        self.mr._guard_running_alias = lambda: None
        with mock.patch.object(self.rg, "model_installed", return_value=False), \
             mock.patch.object(self.models, "recommend_llm_id", return_value="qwen2.5-7b-gguf"):
            items = self._call()
        llm = items["llm"]
        self.assertEqual(llm["state"], "warn")
        self.assertEqual(llm["action"], "models")
        self.assertIn("推荐模型", llm["detail"])


class EnvCheckModelsTest(unittest.TestCase):
    def setUp(self):
        import env_check
        import common as _c
        self.ec = env_check
        self._c = _c
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._orig_root = env_check.PROJECT_ROOT
        self._orig_manifest = env_check._load_manifest
        self._orig_models_dir = _c.MODELS_DIR
        # P2 口径统一：assess 走 models.model_local_path / stt_dir，而 models.py 是
        # `from common import MODELS_DIR` 持有的**局部副本**——只改 common.MODELS_DIR
        # 不会波及 models 里的名字（见 2026-12-31 隔离实验）。所以 common 与 models
        # 两处都要指到临时目录，assess 才能量到测试造的假文件而不是真实 3GB 模型。
        # 体检（env_check._check_models）另按 env_check.PROJECT_ROOT 找目录 → 也指过来。
        import models as _m
        self._orig_models_models_dir = _m.MODELS_DIR
        env_check.PROJECT_ROOT = self.root
        _c.MODELS_DIR = self.root / "models"
        _m.MODELS_DIR = self.root / "models"

    def tearDown(self):
        self.ec.PROJECT_ROOT = self._orig_root
        self.ec._load_manifest = self._orig_manifest
        self._c.MODELS_DIR = self._orig_models_dir
        import models as _m
        _m.MODELS_DIR = self._orig_models_models_dir
        # 还原测试期间临时缩小的期望字节（见 test_any_llm_satisfies…）
        if getattr(self, "_bytes_patches", None):
            for m, key, orig in self._bytes_patches:
                if orig is None:
                    m.pop(key, None)
                else:
                    m[key] = orig
        self.tmp.cleanup()

    def _manifest(self, **extra):
        m = {"models": {
            "llm": {"dir": "models/llm", "files": ["qwen2.5-3b-gguf.gguf", "qwen2.5-7b-gguf.gguf"],
                    "required": ["qwen2.5-3b-gguf.gguf", "qwen2.5-7b-gguf.gguf"], "any_of": True},
            "stt": {"dir": "models/stt", "models": ["whisper-small", "whisper-tiny"], "required": ["whisper-small"]},
            "tts": {"dir": "models/tts", "voices": ["en_US-lessac-medium", "en_US-amy-medium"], "required": ["en_US-lessac-medium"]},
        }}
        m["models"].update(extra)
        return m

    def _touch(self, rel):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")

    def _write_size(self, rel, size):
        # 造指定字节数的文件。P2 口径统一后「已下载」按字节判定，
        # 1 字节的假文件会被判 incomplete，必须造到达标大小。
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)

    def _patch_bytes(self, mid, key, value):
        # 临时缩小 MODELS 条目的期望字节到可测试量级（避免造 GB 级文件），
        # tearDown 还原原值。
        import models as _m
        m = next(x for x in _m.MODELS if x["id"] == mid)
        self._bytes_patches.append((m, key, m.get(key)))
        m[key] = value

    def test_any_llm_satisfies_and_optional_not_missing(self):
        # P2 口径统一：假文件要按新口径造到「可用」——7B 达期望字节 90% 以上，
        # STT 4 文件齐全且 model.bin ≥ 1MB，TTS 达 min_bytes + 合法 .onnx.json。
        self._bytes_patches = []
        # 期望 200KB → 造 190KB（≥90%）；TTS 下限 100KB → 造 100KB+4K
        self._patch_bytes("qwen2.5-7b-gguf", "bytes", 200_000)
        self._patch_bytes("en_US-lessac-medium", "min_bytes", 100_000)
        self._write_size("models/llm/qwen2.5-7b-gguf.gguf", 190_000)
        for fn in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
            self._touch(f"models/stt/whisper-small/{fn}")
        self._write_size("models/stt/whisper-small/model.bin", 1024 * 1024)  # ≥1MB 硬下限
        self._write_size("models/tts/en_US-lessac-medium.onnx", 100_000 + 4096)
        jp = self.root / "models/tts/en_US-lessac-medium.onnx.json"
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text('{"voice": "lessac"}', encoding="utf-8")
        self.ec._load_manifest = lambda: self._manifest()
        r = self.ec._check_models()
        self.assertEqual(r["llm"]["missing"], [])
        self.assertEqual(r["stt"]["missing"], [])
        self.assertEqual(r["tts"]["missing"], [])
        self.assertIn("whisper-tiny", r["stt"]["optional_missing"])
        self.assertIn("en_US-amy-medium", r["tts"]["optional_missing"])

    def test_missing_required(self):
        self.ec._load_manifest = lambda: self._manifest()
        r = self.ec._check_models()
        self.assertEqual(len(r["llm"]["missing"]), 1)
        self.assertIn("whisper-small", r["stt"]["missing"])
        self.assertIn("en_US-lessac-medium", r["tts"]["missing"])

    def test_incomplete_gguf_now_missing_with_reason(self):
        # P2 口径统一回归：截断的 gguf（<90% 期望字节）旧口径报 present，
        # 新口径必须报 missing + missing_reasons 带「重新下载」提示
        self._touch("models/llm/qwen2.5-7b-gguf.gguf")
        self.ec._load_manifest = lambda: self._manifest()
        r = self.ec._check_models()
        self.assertNotIn("qwen2.5-7b-gguf.gguf", r["llm"]["present"])
        self.assertIn("qwen2.5-7b-gguf.gguf", r["llm"]["missing"])
        self.assertIn("重新下载", r["llm"]["missing_reasons"].get("qwen2.5-7b-gguf.gguf", ""))

    def test_missing_models_carry_reasons(self):
        # 未下载 → missing_reasons 给出「未下载」；assess 明细进 details
        self.ec._load_manifest = lambda: self._manifest()
        r = self.ec._check_models()
        self.assertEqual(r["llm"]["missing_reasons"].get("qwen2.5-3b-gguf.gguf"), "未下载")
        self.assertEqual(r["stt"]["missing_reasons"].get("whisper-small"), "未下载")
        self.assertEqual(r["tts"]["missing_reasons"].get("en_US-lessac-medium"), "未下载")


if __name__ == "__main__":
    unittest.main(verbosity=2)
