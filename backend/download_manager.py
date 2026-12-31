# -*- coding: utf-8 -*-
"""下载管理器（文档 02 §5.6，FIX-M04，2026-12-31）。

修 M-10「下载是请求线程里的同步循环，没有任务实体与持久化」：
- DownloadTask 是持久化任务实体（data/downloads.json），重启后仍可回查；
  重启时残留的 downloading/verifying 任务标记为 failed(INTERRUPTED)，
  .part 保留 → 重新下载自动续传（models.download_file 的 Range 逻辑）；
- 真后台 worker 线程：POST /api/models/download/{id} 只负责「起任务 + 订阅」，
  浏览器断连/页面刷新不影响下载（GET …/stream 可重连接着看）；
- cancel 是真取消：置取消事件，download_file 每 chunk 检查 → 清 .part 退出；
  STT（faster_whisper.download_model 内部不可中断）在 worker 真正结束前
  保持 cancelling 中间态，禁止重起同模型下载；
- 回源链 download_urls()：file_url（hf-mirror）失败后切 url_original
  （huggingface.co 原站）；
- 运行事件写 data/runtime/events.jsonl（download.start/done/fail/cancel，
  复用 runtime_manager.log_event，后台页「切换事件」页签可见）。

依赖方向：本模块 import models / common / runtime_manager（log_event）；
routes_post / routes_get 延迟或平级 import 本模块拿 DOWNLOAD_MGR 单例。
"""

import datetime
import json
import os
import re
import threading
import time
from pathlib import Path

from common import DATA_DIR, safe_unlink, write_json_atomic, DownloadCancelledError, DownloadCorruptError  # noqa: F401
from models import (MODELS, hf_mirror, model_local_path, stt_dir, STT_FW_NAMES,
                    download_file, download_space_guard, expected_download_bytes)
from runtime_manager import log_event  # noqa: F401（复用 events.jsonl 写入）

TASKS_FILE = DATA_DIR / "downloads.json"
ACTIVE_STATES = ("queued", "downloading", "verifying", "cancelling")
TERMINAL_STATES = ("done", "failed", "cancelled")


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# FIX-R6-10（v0.7.13）：worker 线程的 run 序号（thread-local）——
# _update / 终态处理器据此判断「这次更新是不是我这一轮的」
_workerRun = threading.local()


class DownloadTask:
    """持久化任务实体（§5.6.1）。字段全量进 snapshot()，落盘 + SSE 共用。"""

    def __init__(self, mid, kind):
        self.modelId = mid
        self.kind = kind
        self.state = "queued"          # queued|downloading|verifying|cancelling|done|failed|cancelled
        self.phase = ""                # main|config|verify|stt
        self.done = 0
        self.total = None
        self.speedBps = 0.0
        self.etaSec = None
        self.attempt = 0
        self.maxAttempts = 3
        self.message = ""
        self.errorCode = None
        self.startedAt = now_iso()
        self.updatedAt = self.startedAt
        self.finishedAt = None
        self.cancel = threading.Event()   # 真取消标志（worker 各检查点轮询）
        # FIX-R6-10（v0.7.13）：run 序号——同一 mid 取消后立刻重开时，旧 worker 线程可能
        # 晚到一步调 _update；runId 不匹配就丢弃，防止把新任务改成 cancelled/failed。
        self.runId = 0

    def snapshot(self):
        return {"modelId": self.modelId, "kind": self.kind, "state": self.state,
                "phase": self.phase, "done": self.done, "total": self.total,
                "speedBps": round(self.speedBps, 1), "etaSec": self.etaSec,
                "attempt": self.attempt, "maxAttempts": self.maxAttempts,
                "message": self.message, "errorCode": self.errorCode,
                "startedAt": self.startedAt, "updatedAt": self.updatedAt,
                "finishedAt": self.finishedAt}


class DownloadManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._persist_lock = threading.Lock()   # 串行化落盘（两个下载线程并发写同一文件）
        self._tasks = {}
        self._subs = {}          # mid -> [queue.Queue]
        self._runSeq = 0         # FIX-R6-10：run 序号发号器（同一 mid 每次 start 递增）
        self._restore()

    # ---------- 持久化 ----------
    def _persist(self):
        # M-1 修复：改用 common.write_json_atomic（pid+tid 唯一临时名 → fsync →
        # 原子替换），两个下载线程并发落盘不再抢同一个 .tmp；失败不再静默。
        # 2026-12-31 修复（并发下载丢记录）：① 快照必须在 self._lock 内取（原来在锁外
        # 读 self._tasks，另一线程正在 add/del → RuntimeError）；② 写完才放锁，且用
        # 独立 _persist_lock 串行化——否则两个线程同时 os.replace 同一目标文件，
        # Windows 抛 [WinError 5] 拒绝访问 → downloads.json 丢任务记录。
        # 锁序固定：self._lock → self._persist_lock（不会反向获取）。
        with self._lock:
            snap = {"tasks": {mid: t.snapshot() for mid, t in self._tasks.items() if t.state != "queued"}}
            with self._persist_lock:
                try:
                    TASKS_FILE.parent.mkdir(parents=True, exist_ok=True)
                    write_json_atomic(TASKS_FILE, snap)
                except OSError as e:
                    print(f"[downloads] downloads.json 持久化失败：{e}")

    def _restore(self):
        """重启对账：残留的中间态任务 → failed(INTERRUPTED)，.part 保留可续传。"""
        try:
            d = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        for mid, rec in (d.get("tasks") or {}).items():
            if rec.get("state") in ACTIVE_STATES:
                self._tasks[mid] = DownloadTask(mid, rec.get("kind") or "")
                t = self._tasks[mid]
                t.state = "failed"
                t.errorCode = "INTERRUPTED"
                t.message = "下载中断（服务重启）。临时文件已保留，重新下载将从断点续传"
                t.finishedAt = rec.get("finishedAt") or now_iso()
                t.done = int(rec.get("done") or 0)
                t.total = rec.get("total")

    # ---------- 对外接口（§5.6.1） ----------
    def start(self, mid):
        """起下载任务。返回 (http_status, body)；200 表示任务已排队。"""
        m = next((x for x in MODELS if x["id"] == mid), None)
        if not m:
            return 404, {"error": f"未知模型 {mid}", "code": "NOT_FOUND"}
        kind = m.get("kind")
        if kind not in ("llm", "tts", "stt"):
            return 400, {"error": f"该模型类型暂不支持在线下载：{kind}", "code": "INVALID_FIELD", "field": "kind"}
        if kind == "stt" and mid not in STT_FW_NAMES:
            return 400, {"error": f"未知的 STT 模型 id：{mid}", "code": "INVALID_FIELD", "field": "id"}
        if kind in ("llm", "tts") and not m.get("file_url"):
            return 400, {"error": "该模型没有官方单文件直链，请复制安装命令手动安装：" + m.get("install", ""),
                         "code": "NO_FILE_URL"}
        # 磁盘空间护栏（NO_SPACE 409；need/free 单位字节）
        need, free, ok = download_space_guard(m)
        if not ok:
            return 409, {"error": f"磁盘空间不足：需要约 {need / 1e9:.1f} GB，可用 {free / 1e9:.1f} GB",
                         "code": "NO_SPACE"}
        with self._lock:
            t = self._tasks.get(mid)
            if t and t.state in ACTIVE_STATES:
                return 409, {"error": "该模型正在下载中", "code": "DOWNLOAD_IN_PROGRESS",
                             "task": t.snapshot()}
            task = DownloadTask(mid, kind)
            self._runSeq += 1                      # FIX-R6-10：新一轮下载的 run 序号
            task.runId = self._runSeq
            self._tasks[mid] = task
            self._persist()   # 持锁落盘：与 _update 同锁序，不会与另一个下载线程的落盘交错
        log_event("download.start", modelId=mid, kind=kind)
        threading.Thread(target=self._worker, args=(mid, task), daemon=True, name=f"dl-{mid}").start()
        return 200, {"taskId": mid, "modelId": mid, "state": "queued"}

    def cancel(self, mid):
        """真取消：置事件；LLM/TTS 在 chunk 间隙退出并清 .part；STT 等 worker 结束。"""
        with self._lock:
            t = self._tasks.get(mid)
            if not t or t.state not in ACTIVE_STATES:
                return 409, {"error": "没有进行中的下载任务", "code": "NO_ACTIVE_DOWNLOAD"}
            if t.kind == "stt":
                # download_model 内部不可中断：先置 cancelling，worker 结束时确认终态
                # FIX-R4-03（v0.7.12）：同时置 cancel 事件——退避等待（t.cancel.wait）可被立刻打断，
                # 否则在「429 限流等 30 秒再重试」的窗口里点取消，要白等完整个退避期才生效
                t.cancel.set()
                t.state = "cancelling"
                t.message = "正在取消…（已下载部分保留，结束后可重新下载续传）"
            else:
                t.cancel.set()
                t.message = "正在取消…"
            t.updatedAt = now_iso()
            self._persist()
        log_event("download.cancel", modelId=mid)
        self._notify(mid, {"type": "progress", **t.snapshot()})
        return 200, {"ok": True, "modelId": mid, "state": "cancelling"}

    def is_active(self, mid):
        with self._lock:
            t = self._tasks.get(mid)
            return bool(t and t.state in ACTIVE_STATES)

    def forget(self, mid):
        """模型文件被删除后联动清掉它的下载记录（downloads.json 不再留着幽灵任务）。
        返回 True=确实移除了一条；进行中的任务不动（调用方已先拦 409）。"""
        with self._lock:
            t = self._tasks.get(mid)
            if not t or t.state in ACTIVE_STATES:
                return False
            self._tasks.pop(mid, None)
            self._persist()
        log_event("download.forget", modelId=mid)
        return True

    def tasks(self):
        with self._lock:
            return [t.snapshot() for t in self._tasks.values()]

    # ---------- 订阅（SSE 用） ----------
    def subscribe(self, mid):
        """生成器：先回当前快照帧，再逐个推事件；15 秒无事件推心跳；终态后收尾。"""
        import queue as _q
        q = _q.Queue()
        with self._lock:
            self._subs.setdefault(mid, []).append(q)
            t = self._tasks.get(mid)
        try:
            if t:
                yield {"type": "snapshot", **t.snapshot()}
            idle = 0.0
            while True:
                try:
                    ev = q.get(timeout=15)
                except _q.Empty:
                    yield {"type": "heartbeat"}
                    idle += 15
                    if idle >= 300:      # 5 分钟无事件且任务已不在 → 断开
                        break
                    continue
                idle = 0.0
                yield ev
                if ev.get("state") in TERMINAL_STATES:
                    # 终态帧再补发一次快照（含 finishedAt/message），前端据此收尾
                    with self._lock:
                        t2 = self._tasks.get(mid)
                    if t2:
                        yield {"type": "snapshot", **t2.snapshot()}
                    break
        finally:
            with self._lock:
                lst = self._subs.get(mid) or []
                if q in lst:
                    lst.remove(q)

    def _notify(self, mid, frame):
        with self._lock:
            for q in list(self._subs.get(mid) or []):
                try:
                    q.put(frame)
                except Exception:
                    pass

    def _update(self, mid, **fields):
        # 2026-12-31 修复：状态变更与落盘在同一锁内完成（原来出锁才 _persist → 可能把
        # 旧快照写在新快照之后，把终态 done 覆盖回 downloading）
        with self._lock:
            t = self._tasks.get(mid)
            if not t:
                return
            # FIX-R6-10（v0.7.13）：worker 线程只允许更新自己那一轮的任务——
            # 取消后立刻重开同 mid，旧 worker 晚到的 _update 会把新任务改成 cancelled/failed
            mine = getattr(_workerRun, "runId", None)
            if mine is not None and getattr(t, "runId", None) != mine:
                return
            for k, v in fields.items():
                setattr(t, k, v)
            t.updatedAt = now_iso()
            snap = t.snapshot()
            self._persist()
        self._notify(mid, {"type": "progress", **snap})

    def _after_done(self, mid, kind):
        """下载成功后让新模型立刻生效：STT/TTS 重新预热（清旧 failed 状态并后台加载）。"""
        try:
            import ai as _ai
            _ai.rearm_model(kind)
        except Exception as e:   # 预热失败不影响下载结果（懒加载兜底仍在）
            print(f"[downloads] {kind} 重新预热触发失败（不影响下载）：{e}")

    # ---------- worker ----------
    # FIX-R6-10：worker 线程用 thread-local 记住自己那轮任务的 runId——
    # _update / 终态处理器据此拒绝「旧 worker 晚到一步」的更新
    def _worker(self, mid, task):
        _workerRun.runId = getattr(task, "runId", 0)
        m = next((x for x in MODELS if x["id"] == mid), None)
        try:
            if m["kind"] == "stt":
                self._worker_stt(mid, m)
            elif m["kind"] == "tts":
                self._worker_tts(mid, m)
            else:
                self._worker_llm(mid, m)
            if m["kind"] in ("stt", "tts"):
                self._after_done(mid, m["kind"])
        except DownloadCancelledError:
            with self._lock:
                t = self._tasks.get(mid)
                # FIX-R6-10：只认自己那一轮的任务（晚到的旧 worker 不得改新任务终态）
                if t and getattr(t, "runId", None) == getattr(_workerRun, "runId", None) and t.state != "cancelling":
                    t.state = "cancelled"
                    t.message = "下载已取消，临时文件已清理"
                    t.errorCode = "DOWNLOAD_CANCELLED"
                    t.finishedAt = now_iso()
                snap = t.snapshot() if t else {}
                self._persist()
            log_event("download.cancel", modelId=mid, reason="user")
            self._notify(mid, {"type": "progress", **snap})
        except Exception as e:
            code = getattr(e, "errorCode", None) or "DOWNLOAD_FAILED"
            msg = str(e)
            # FIX-R4-03：纯英文异常（requests/hf 底层报错）不直接上屏 → 换成中文可执行提示
            if code == "DOWNLOAD_FAILED" and not re.search(r"[\u4e00-\u9fff]", msg):
                msg = download_error_zh(code)
            with self._lock:
                t = self._tasks.get(mid)
                # FIX-R6-10：同上——旧 worker 的失败不得污染新一轮任务
                if t and getattr(t, "runId", None) == getattr(_workerRun, "runId", None):
                    t.state = "failed"
                    t.errorCode = code
                    t.message = msg
                    t.finishedAt = now_iso()
                snap = t.snapshot() if t else {}
                self._persist()
            log_event("download.fail", modelId=mid, errorCode=code, error=msg[:200])
            self._notify(mid, {"type": "progress", **snap})

    def _progress_cb(self, mid, m):
        """download_file 的进度回调 → 任务字段 + SSE 帧（含速度/ETA）。"""
        def cb(done, total):
            t = self._tasks.get(mid)
            if not t or t.cancel.is_set():
                if t and t.cancel.is_set():
                    raise DownloadCancelledError("下载已取消")
                return
            el = max(time.monotonic() - getattr(t, "_t0", time.monotonic()), 0.5)
            speed = done / el
            eta = int((total - done) / speed) if (total and speed > 0) else None
            self._update(mid, done=done, total=total or None, speedBps=speed, etaSec=eta,
                         state="downloading", phase="main")
        return cb

    def _worker_llm(self, mid, m):
        dest = model_local_path(mid)
        t = self._tasks[mid]
        t._t0 = time.monotonic()
        self._update(mid, state="downloading", phase="main")
        urls = download_urls(m)
        last_err = None
        for url in urls:
            if t.cancel.is_set():
                raise DownloadCancelledError("下载已取消")
            try:
                download_file(url, dest, self._progress_cb(mid, m), max_retries=t.maxAttempts,
                              cancel_check=lambda: t.cancel.is_set())
                break
            except DownloadCancelledError:
                raise
            except Exception as e:
                last_err = e
                if url == urls[-1]:
                    raise
        # verify 段：期望字节数校验（MODELS.bytes 字段；HEAD 兜底）
        self._update(mid, state="verifying", phase="verify")
        exp = expected_download_bytes(m)
        if exp and dest.exists() and dest.stat().st_size != exp:
            size = dest.stat().st_size   # D-2：先记下实际字节数（删除后 stat 恒为 0）
            safe_unlink(dest)
            e = DownloadCorruptError(f"下载文件大小 {size} 与期望 {exp} 不符，已删除，请重试")
            e.errorCode = "DOWNLOAD_CORRUPT"
            raise e
        t.attempt += 1
        self._update(mid, state="done", done=dest.stat().st_size, total=dest.stat().st_size,
                     finishedAt=now_iso(), message="下载完成，已通过完整性校验")
        log_event("download.done", modelId=mid, bytes=dest.stat().st_size)

    def _worker_tts(self, mid, m):
        dest = model_local_path(mid)
        json_dest = dest.with_suffix(".onnx.json")
        t = self._tasks[mid]
        t._t0 = time.monotonic()
        # 配套 .onnx.json 先下（缺它音色装不完整 → 前端下拉不可选）
        if not (json_dest.exists() and json_dest.stat().st_size > 0):
            self._update(mid, state="downloading", phase="config")
            json_url = m.get("json_url") or (m["file_url"] + ".json")
            ok = False
            last_err = None
            for u in dict.fromkeys((hf_mirror(json_url), json_url)):
                if t.cancel.is_set():
                    raise DownloadCancelledError("下载已取消")
                try:
                    download_file(u, json_dest, max_retries=2, cancel_check=lambda: t.cancel.is_set())
                    ok = json_dest.exists() and json_dest.stat().st_size > 0
                    if ok:
                        break
                except DownloadCancelledError:
                    raise
                except Exception as e:
                    last_err = e
            if not ok:
                raise RuntimeError("音色配套文件（.onnx.json）下载失败，请检查网络后重试"
                                   + (f"（{str(last_err)[:150]}）" if last_err else ""))
        self._update(mid, state="downloading", phase="main")
        urls = download_urls(m)
        last_err = None
        for url in urls:
            if t.cancel.is_set():
                raise DownloadCancelledError("下载已取消")
            try:
                download_file(url, dest, self._progress_cb(mid, m), max_retries=t.maxAttempts,
                              cancel_check=lambda: t.cancel.is_set())
                break
            except DownloadCancelledError:
                raise
            except Exception as e:
                last_err = e
                if url == urls[-1]:
                    raise
        self._update(mid, state="done", done=dest.stat().st_size, total=dest.stat().st_size,
                     finishedAt=now_iso(), message="音色下载完成")
        log_event("download.done", modelId=mid, kind="tts")

    def _worker_stt(self, mid, m):
        """faster_whisper.download_model 内部不可中断 → 嵌套线程跑下载，
        本 worker 轮询目录字节推进度；取消时等 worker 真正结束再定终态
        （cancelling 期间 start() 拒绝重起，修「取消后重复下载打架」）。
        FIX-R4-03（v0.7.12，评审 P0-4）：429 限流/网络错误自动退避重试（最多 3 次，
        尊重 Retry-After），期间 phase="retrying" + 中文提示；最终失败只给中文 message +
        errorCode（英文异常只进后端日志，不出现在界面上）。"""
        from faster_whisper import download_model
        dst = stt_dir(mid)
        dst.mkdir(parents=True, exist_ok=True)
        t = self._tasks[mid]
        self._update(mid, state="downloading", phase="stt")
        result = {}
        max_attempts = 3

        def inner():
            os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
            _quiet_download_loggers()
            last = None
            for attempt in range(1, max_attempts + 1):
                if t.cancel.is_set():
                    return
                try:
                    result["phase"] = "stt"
                    download_model(STT_FW_NAMES[mid], output_dir=str(dst))
                    result["ok"] = True
                    return
                except Exception as e:
                    last = e
                    code, wait = _classify_download_error(e, attempt)
                    result["code"] = code
                    if code not in _RETRYABLE or attempt >= max_attempts:
                        break
                    result["phase"] = "retrying"
                    result["msg"] = (
                        f"模型镜像限流（429），{wait} 秒后自动重试（第 {attempt + 1}/{max_attempts} 次）"
                        if code == "RATE_LIMITED" else
                        f"网络波动，{wait} 秒后自动重试（第 {attempt + 1}/{max_attempts} 次）")
                    if t.cancel.wait(wait):   # 退避等待期间可被「取消」立刻打断
                        return
            result["err"] = download_error_zh(result.get("code") or "DOWNLOAD_FAILED")
            result["raw"] = f"{type(last).__name__}: {last}"[:300] if last else ""

        th = threading.Thread(target=inner, daemon=True, name=f"stt-dl-{mid}")
        th.start()
        while th.is_alive():
            if t.cancel.is_set():
                break
            time.sleep(0.5)
            if result.get("phase") == "retrying":
                # 退避等待中：保留「限流重试」提示，不被进度帧覆盖
                self._update(mid, done=_dir_bytes(dst), phase="retrying",
                             message=result.get("msg") or t.message)
            else:
                self._update(mid, done=_dir_bytes(dst), phase="stt")
        th.join()
        if t.cancel.is_set() or result.get("err"):
            # 取消/失败：删本次新增的 .part 类残留，保留已完成的目录内容
            if t.cancel.is_set():
                with self._lock:
                    t.state = "cancelled"
                    t.message = "下载已取消（已下载部分保留，可重新下载续传）"
                    t.errorCode = "DOWNLOAD_CANCELLED"
                    t.finishedAt = now_iso()
                    self._persist()
                log_event("download.cancel", modelId=mid, reason="user-stt")
                raise DownloadCancelledError("下载已取消")
            if result.get("raw"):
                print(f"[downloads] STT 下载失败（{result.get('code')}）：{result['raw']}")
            e = RuntimeError(result.get("err") or download_error_zh("DOWNLOAD_FAILED"))
            e.errorCode = result.get("code") or "DOWNLOAD_FAILED"
            raise e
        self._update(mid, state="done", done=_dir_bytes(dst), finishedAt=now_iso(),
                     message="STT 模型下载完成")
        log_event("download.done", modelId=mid, kind="stt")


def _quiet_download_loggers():
    """FIX-R4-14：huggingface_hub/httpx 的重试与超时会往 stderr 打一堆无上下文英文行
    （Request timed out / Retrying in …），后台页日志噪音大；压到 ERROR，只保留我们自己的中文日志。"""
    import logging
    for name in ("httpx", "httpcore", "urllib3", "huggingface_hub", "filelock", "fsspec"):
        try:
            logging.getLogger(name).setLevel(logging.ERROR)
        except Exception:
            pass


def _dir_bytes(p):
    total = 0
    if p.is_dir():
        for f in p.rglob("*"):
            if f.is_file():
                try:
                    total += f.stat().st_size
                except OSError:
                    pass
    return total


# ---------- FIX-R4-03（v0.7.12，评审 P0-4）：STT 下载 429/网络错误 → 自动退避重试 + 中文报错 ----------
_RETRYABLE = ("RATE_LIMITED", "NETWORK")


def _classify_download_error(e, attempt=1):
    """把底层异常归类成前端可展示的错误码，并给出建议等待秒数。
    返回 (code, wait_seconds)。"""
    s = f"{type(e).__name__}: {e}"
    if re.search(r"\b429\b|too many requests|rate limit|retry after", s, re.IGNORECASE):
        m = re.search(r"retry after\s+(\d+)", s, re.IGNORECASE)
        wait = int(m.group(1)) if m else 25
        return "RATE_LIMITED", max(5, min(60, wait))
    if re.search(r"timed out|timeout|connection|getaddrinfo|name or service|ssl|proxy|max retries|"
                 r"temporarily|502|503|504", s, re.IGNORECASE):
        return "NETWORK", min(20, 3 * max(1, attempt))
    if isinstance(e, OSError) and getattr(e, "errno", None) == 28:
        return "DISK_FULL", 0
    return "DOWNLOAD_FAILED", 0


def download_error_zh(code, need_mb=None):
    """错误码 → 用户可见简体中文（禁止把英文异常堆栈甩到界面上）。"""
    if code == "RATE_LIMITED":
        return "模型镜像限流（429），已自动重试仍未成功，请稍后再试"
    if code == "NETWORK":
        return "网络连接失败或超时，请检查网络后重试"
    if code == "DISK_FULL":
        return f"磁盘空间不足，至少还需要 {need_mb} MB，请清理磁盘后重试" if need_mb else "磁盘空间不足，请清理磁盘后重试"
    if code == "DOWNLOAD_CORRUPT":
        return "下载文件不完整，请重试"
    return "下载失败，请重试；多次失败请到「后台」页查看日志"


def download_urls(m):
    """按优先级排列的候选 URL：清单 file_url（hf-mirror）优先，失败切
    url_original（huggingface.co 原站，§5.6.3 回源链）。"""
    urls = []
    fu = m.get("file_url") or ""
    if fu:
        urls.append(fu)
    orig = m.get("url_original") or ""
    if orig and orig not in urls:
        urls.append(orig)
    return urls


DOWNLOAD_MGR = DownloadManager()
