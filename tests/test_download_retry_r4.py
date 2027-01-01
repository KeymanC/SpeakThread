# -*- coding: utf-8 -*-
"""FIX-R4-03（v0.7.12，评审 P0-4）：STT（Whisper）下载 429 限流/网络错误自动退避重试 + 中文报错。

覆盖：
  1) 错误分类纯函数 _classify_download_error：429/Retry-After、超时/连接、磁盘满、其它
  2) 中文文案 download_error_zh：每个码都有中文、无英文异常栈
  3) worker：429 两次后成功 → 共 3 次尝试、期间出现过 phase="retrying" 帧、终态 done
  4) worker：退避等待期间「取消」→ 立刻打断，终态 cancelled / DOWNLOAD_CANCELLED
  5) worker：连续 3 次 429 → 终态 failed、errorCode=RATE_LIMITED、message 是中文（不含 HfHub/英文异常原文）

用伪造的 faster_whisper 模块（monkeypatch sys.modules），不联网、不依赖真实模型；退避等待
用「假 Event.wait」压到 0.6 秒以内，整文件 < 10 秒。
运行：runtime\\python\\python.exe -m pytest tests\\test_download_retry_r4.py -q
"""
import os
import sys
import time
import types
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

import download_manager as dm   # noqa: E402

STT_ID = "whisper-small"


class ClassifyTest(unittest.TestCase):
    def test_429(self):
        e = RuntimeError("429 Too Many Requests: you have reached your 'api' rate limit. Retry after 24 seconds")
        self.assertEqual(dm._classify_download_error(e, 1), ("RATE_LIMITED", 24))
        e2 = RuntimeError("HTTP 429 for url https://hf-mirror.com/...")
        code, wait = dm._classify_download_error(e2, 1)
        self.assertEqual(code, "RATE_LIMITED")
        self.assertTrue(5 <= wait <= 60)
        # 极端 Retry-After 被夹在 5..60 秒
        e3 = RuntimeError("429 rate limit, Retry after 999 seconds")
        self.assertEqual(dm._classify_download_error(e3, 1), ("RATE_LIMITED", 60))

    def test_network(self):
        for msg in ("Request timed out.", "ConnectionError: Max retries exceeded",
                    "502 Bad Gateway", "Name or service not known"):
            code, wait = dm._classify_download_error(RuntimeError(msg), 1)
            self.assertEqual(code, "NETWORK", msg)
            self.assertTrue(1 <= wait <= 20)

    def test_disk_full_and_other(self):
        e = OSError(28, "No space left on device")
        self.assertEqual(dm._classify_download_error(e, 1), ("DISK_FULL", 0))
        self.assertEqual(dm._classify_download_error(ValueError("weird"), 1), ("DOWNLOAD_FAILED", 0))

    def test_zh_messages(self):
        for code in ("RATE_LIMITED", "NETWORK", "DISK_FULL", "DOWNLOAD_CORRUPT", "DOWNLOAD_FAILED", "WHATEVER"):
            msg = dm.download_error_zh(code)
            self.assertRegex(msg, r"[\u4e00-\u9fff]", f"{code} 文案应为中文")
            self.assertNotRegex(msg, r"429 Too Many|HfHub|Traceback|Retry after", f"{code} 不得含英文异常原文：{msg}")
        self.assertIn("限流", dm.download_error_zh("RATE_LIMITED"))
        self.assertIn("120 MB", dm.download_error_zh("DISK_FULL", 120))


def _fake_fw(download_model):
    mod = types.ModuleType("faster_whisper")
    mod.download_model = download_model
    return mod


class WorkerRetryTest(unittest.TestCase):
    def setUp(self):
        self._fw = sys.modules.get("faster_whisper")
        self._rearm = patch("ai.rearm_model", lambda kind: None)
        self._rearm.start()
        self._mid = STT_ID
        # 清理可能残留的任务记录
        dm.DOWNLOAD_MGR._tasks.pop(self._mid, None)

    def tearDown(self):
        # FIX-R6-10（v0.7.13）：先等本轮 worker 线程退出再摘任务记录——
        # 上一用例（如 test_cancel_during_backoff）的 worker 可能在 tearDown 弹出
        # _tasks[mid] 之后才走到取消/失败分支，晚到的 _update 会把下一用例新建的
        # 同 mid 任务改成 cancelled（产品层 run_id 护栏兜底，这里再堵住源头）。
        for th in threading.enumerate():
            if th.name == f"dl-{self._mid}" and th.is_alive():
                th.join(3)
        dm.DOWNLOAD_MGR._tasks.pop(self._mid, None)
        # 清掉本测试在临时目录里造的假模型文件（否则同会话后面的 sha256 校验用例会看到半成品）
        # FIX-R9-WP1（P0-1）：清理前必须确认路径落在隔离的临时 models 目录内——
        # 隔离失效时宁可不清理，也绝不能 rmtree 真实 models/（评审实测删掉了 483 MB 的 model.bin）。
        import shutil
        p = dm.stt_dir(self._mid)
        guard = os.environ.get("SPEAKTHREAD_MODELS_DIR")   # pytest 下由 conftest 保证已设置
        assert guard, "SPEAKTHREAD_MODELS_DIR 未设置——拒绝清理（可能指向真实 models/）"
        assert str(p).startswith(str(Path(guard))), f"拒绝清理临时目录之外的模型路径：{p}"
        shutil.rmtree(p, ignore_errors=True)
        if self._fw is None:
            sys.modules.pop("faster_whisper", None)
        else:
            sys.modules["faster_whisper"] = self._fw
        self._rearm.stop()

    def _fast_wait(self, task, secs=0.6):
        """把任务的退避等待换成「睡 0.6 秒后返回 False（未取消）」，让测试跑得快。"""
        task.cancel.wait = lambda timeout=None: (time.sleep(min(secs, timeout or secs)), False)[1]

    def test_429_twice_then_success(self):
        calls = {"n": 0}

        def fake_download(name, output_dir=None):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise RuntimeError("429 Too Many Requests: you have reached your 'api' rate limit. Retry after 24 seconds")
            # R9-WP1：写齐 stt_model_ready() 校验的 4 个文件（原来只写 model.bin，
            # 四条缺一不可的完整性校验实际只被验到 1/4）
            od = Path(output_dir)
            od.joinpath("model.bin").write_bytes(b"ok")
            od.joinpath("config.json").write_text("{}")
            od.joinpath("tokenizer.json").write_text("{}")
            od.joinpath("vocabulary.txt").write_text("a\nb\n")

        sys.modules["faster_whisper"] = _fake_fw(fake_download)
        snapshots = []
        orig_update = dm.DOWNLOAD_MGR._update

        def spy(mid, **fields):
            orig_update(mid, **fields)
            if mid == self._mid:
                snapshots.append(dm.DOWNLOAD_MGR._tasks[mid].snapshot())
        with patch.object(dm.DOWNLOAD_MGR, "_update", side_effect=spy):
            code, body = dm.DOWNLOAD_MGR.start(self._mid)
            self.assertEqual(code, 200, body)
            t = dm.DOWNLOAD_MGR._tasks[self._mid]
            self._fast_wait(t)
            deadline = time.time() + 15
            while time.time() < deadline:
                st = dm.DOWNLOAD_MGR._tasks[self._mid].state
                if st in ("done", "failed", "cancelled"):
                    break
                time.sleep(0.05)
        final = dm.DOWNLOAD_MGR._tasks[self._mid]
        self.assertEqual(final.state, "done", final.snapshot())
        self.assertEqual(calls["n"], 3, "429 两次 + 成功一次 = 3 次尝试")
        retry_snaps = [s for s in snapshots if s.get("phase") == "retrying"]
        self.assertTrue(retry_snaps, "退避期间应推过 phase=retrying")
        self.assertIn("限流", retry_snaps[0].get("message", ""))
        self.assertIn("秒后自动重试", retry_snaps[0].get("message", ""))

    def test_cancel_during_backoff(self):
        def fake_download(name, output_dir=None):
            raise RuntimeError("429 Too Many Requests ... Retry after 30 seconds")

        sys.modules["faster_whisper"] = _fake_fw(fake_download)
        code, body = dm.DOWNLOAD_MGR.start(self._mid)
        self.assertEqual(code, 200, body)
        # 不替换 wait：真等 30 秒，靠 cancel() 把等待打断
        time.sleep(0.4)
        ccode, cbody = dm.DOWNLOAD_MGR.cancel(self._mid)
        self.assertEqual(ccode, 200, cbody)
        deadline = time.time() + 8
        while time.time() < deadline:
            if dm.DOWNLOAD_MGR._tasks[self._mid].state in ("cancelled", "failed", "done"):
                break
            time.sleep(0.05)
        final = dm.DOWNLOAD_MGR._tasks[self._mid]
        self.assertEqual(final.state, "cancelled", final.snapshot())
        self.assertEqual(final.errorCode, "DOWNLOAD_CANCELLED")

    def test_three_429_fails_with_zh_message(self):
        def fake_download(name, output_dir=None):
            raise RuntimeError("429 Too Many Requests: you have reached your 'api' rate limit. Retry after 24 seconds (HfHub)")

        sys.modules["faster_whisper"] = _fake_fw(fake_download)
        code, body = dm.DOWNLOAD_MGR.start(self._mid)
        self.assertEqual(code, 200, body)
        t = dm.DOWNLOAD_MGR._tasks[self._mid]
        t.cancel.wait = lambda timeout=None: (time.sleep(0.15), False)[1]
        deadline = time.time() + 15
        while time.time() < deadline:
            if dm.DOWNLOAD_MGR._tasks[self._mid].state in ("failed", "done", "cancelled"):
                break
            time.sleep(0.05)
        final = dm.DOWNLOAD_MGR._tasks[self._mid]
        self.assertEqual(final.state, "failed", final.snapshot())
        self.assertEqual(final.errorCode, "RATE_LIMITED")
        self.assertIn("限流", final.message)
        self.assertNotIn("HfHub", final.message)
        self.assertNotIn("Too Many Requests", final.message)
        self.assertNotIn("Retry after", final.message)


if __name__ == "__main__":
    unittest.main(verbosity=2)
