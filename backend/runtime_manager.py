# -*- coding: utf-8 -*-
"""SpeakThread 后端模块：runtime_manager（文档 02 §5.2~§5.3，2026-12-31）。

模型切换的单一状态机（FIX-M01/M02/M03）：
- activate / deactivate / rollback 全部走 RuntimeManager.start_switch()；
- LlamaTarget 是唯一的目标结构（一个结构、一个来源），不再有裸 entry["id"]；
- model_config.json 只在 commit_switch()（探活通过之后）才写——失败路径
  配置天然停留在旧值（修 M-06「失败后配置指向不存在的模型」）；
- 任何异常都被 _worker 捕获 → 统一 _recover()（拉起上一版本）→ 终态
  ready / rolled_back / degraded，绝不让线程裸死、绝不留 switching 中间态
  （修 M-01 崩溃、M-02 谎报 rolled_back、M-03 探活超时无终态）；
- pending_switch.json 记录切换意图，server 启动时 reconcile_on_boot() 对账
  （修 M-08「文件说 running 实际没进程」）；
- 并发切换：_switch_lock 非阻塞 acquire，第二个请求 409 SWITCH_IN_PROGRESS +
  现有 jobId（修 M-03 双进程）。

依赖方向：本模块顶部 import model_runtime（基础设施工具）；model_runtime
反过来只在函数体内延迟 import 本模块（RUNTIME 单例），避免循环导入。
"""

import datetime
import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from common import ROOT, DATA_DIR, write_json_atomic  # noqa: F401
from model_runtime import (LLAMA_PORT, ACTIVATE_TIMEOUT, DEFAULT_MODEL_ID,
                           DEFAULT_ALIAS, MODEL_CONFIG_FILE, RUNTIME_DIR,
                           MODEL_STATE_FILE, LLAMA_PID_FILE, JOBS, JOBS_LOCK,
                           load_model_config, save_model_config,
                           model_state, save_model_state, job_state,
                           _probe_llama, running_alias, _app_llama_pids,
                           _port_listening, _kill_llama_all_and_wait,
                           _find_llama_exe, alias_of)
from models import MODELS, model_local_path  # noqa: F401
from model_integrity import assess_model_by_id  # noqa: F401

# ---------- 路径（全部派生自 DATA_DIR，测试注入 SPEAKTHREAD_DATA_DIR 即隔离） ----------
PENDING_FILE = DATA_DIR / "runtime" / "pending_switch.json"
LAST_JOB_FILE = DATA_DIR / "runtime" / "last_job.json"
EVENTS_FILE = DATA_DIR / "runtime" / "events.jsonl"
LLAMA_LOG = ROOT / "logs" / "llama-server.log"
LOG_MAX_BYTES = 5 * 1024 * 1024          # 超过 5MB 轮转 .1（§5.5）
MAX_JOBS_KEPT = 20                        # 内存任务表上限（防泄漏）


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


class SwitchError(Exception):
    """切换失败（统一终态触发器）。user_msg 中文可直接展示；phase 供诊断；
    log_tail 是失败时 llama-server 日志尾部（前端 <details> 展开用）。"""

    def __init__(self, user_msg, phase="", log_tail=""):
        super().__init__(user_msg)
        self.user_msg = user_msg
        self.phase = phase
        self.log_tail = log_tail


@dataclass(frozen=True)
class LlamaTarget:
    model_id: str
    alias: str
    file: str
    port: int = LLAMA_PORT

    @staticmethod
    def from_entry(e):
        """统一入口：兼容 {modelId|id, modelAlias, file, port} 各种来源。"""
        return LlamaTarget(str(e.get("modelId") or e.get("id") or ""),
                           str(e.get("modelAlias") or ""),
                           str(e.get("file") or ""),
                           int(e.get("port") or LLAMA_PORT))

    def as_dict(self):
        return {"modelId": self.model_id, "modelAlias": self.alias,
                "file": self.file, "port": self.port}


def entry_from_config(cfg_llm, models=None):
    """把 model_config.json 的 llm 段（或 pending 的 previous）规整成完整条目：
    能对上清单就用清单口径补全，对不上就按 cfg 字面量走。"""
    models = models if models is not None else MODELS
    mid = cfg_llm.get("modelId") or cfg_llm.get("id")
    m = next((x for x in models if x["id"] == mid), None)
    base = {"modelId": mid, "modelAlias": cfg_llm.get("modelAlias") or (alias_of(m) if m else mid),
            "file": cfg_llm.get("file"), "port": cfg_llm.get("port") or LLAMA_PORT,
            "backend": cfg_llm.get("backend") or "llama.cpp"}
    return base


def _rel_file(mid):
    p = model_local_path(mid)
    return str(p.relative_to(ROOT)).replace("\\", "/") if p else None


def _gpu_layers():
    """-ngl 档位：显存总量 ≥8GB → 99（全部卸载到 GPU）；更小/查不到 → 0（CPU）。
    nvidia-smi 结果缓存 60s，避免每次切换都起子进程。"""
    global _NGl_CACHE
    now = time.monotonic()
    if _NGl_CACHE[0] > now:
        return _NGl_CACHE[1]
    ngl = 99
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, timeout=8)
        if r.returncode == 0:
            mb = max([int(x.strip()) for x in r.stdout.decode("ascii", "replace").splitlines() if x.strip().isdigit()] or [0])
            if mb < 8 * 1024:
                ngl = 0
    except (OSError, subprocess.SubprocessError):
        ngl = 99   # 查不到 GPU：保持旧口径 -ngl 99（llama.cpp 显存不足会自行降级）
    _NGl_CACHE = (now + 60, ngl)
    return ngl


_NGl_CACHE = (0.0, 99)


def _ctx_size():
    cfg = load_model_config()
    return int((cfg.get("llm") or {}).get("ctx") or 4096)


def _rotate_log(p):
    """超过 5MB → 轮转为 .1（§5.5 日志治理）。"""
    try:
        if p.exists() and p.stat().st_size > LOG_MAX_BYTES:
            p.replace(p.with_suffix(".log.1"))
    except OSError:
        pass


def spawn_llama(t):
    """按 LlamaTarget 拉起 llama-server：日志追加落盘 logs/llama-server.log
    （带 launch 分隔行，超 5MB 轮转），写 pid 文件；失败抛 SwitchError。"""
    exe = _find_llama_exe()
    if not exe:
        raise SwitchError("未找到 llama-server.exe（请运行 env\\setup.ps1 安装 llama.cpp）", phase="launching")
    p = model_local_path(t.model_id)
    if not p or not p.exists():
        raise SwitchError(f"模型文件不存在：{p}", phase="launching")
    args = [str(exe), "-m", str(p), "--host", "127.0.0.1", "--port", str(t.port),
            "--alias", t.alias, "-ngl", str(_gpu_layers()), "-c", str(_ctx_size())]
    LLAMA_LOG.parent.mkdir(parents=True, exist_ok=True)
    _rotate_log(LLAMA_LOG)
    lf = open(LLAMA_LOG, "a", encoding="utf-8", buffering=1)
    lf.write(f"\n===== launch at {now_iso()} model={t.alias} port={t.port} =====\n")
    lf.flush()
    flags = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS) if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(args, cwd=str(ROOT), stdin=subprocess.DEVNULL,
                                stdout=lf, stderr=subprocess.STDOUT,
                                creationflags=flags, close_fds=True)
    except OSError as e:
        raise SwitchError(f"启动 llama-server 失败：{e}", phase="launching")
    try:
        LLAMA_PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        LLAMA_PID_FILE.write_text(str(proc.pid), encoding="ascii")
    except OSError as e:
        print(f"[runtime] llama.pid 写失败：{e}（_read_pid_file 将读不到本次 PID，"
              f"清理仍按可执行路径杀全部实例兜底）")   # D-6：不再静默
    return proc


def _read_pid_file():
    try:
        return int(LLAMA_PID_FILE.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def _probe_ready(alias):
    """/health 200 且运行别名 == 目标别名才算就绪（防旧模型残留在同端口答 200）。"""
    alive, _ = _probe_llama(timeout=3)
    return alive and running_alias() == alias


def wait_until(cond, timeout, interval=0.5, should_abort=None):
    """轮询 cond 直到 True 或超时；should_abort() 返回真值 → 抛 SwitchError。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        if should_abort:
            v = should_abort()
            if v:
                raise SwitchError(str(v), phase="probing")
        time.sleep(interval)
    return cond()


def tail_llama_log(n=20):
    """llama-server 日志尾部 n 行（失败诊断进 job.logTail / 前端展开）。"""
    try:
        if not LLAMA_LOG.exists():
            return ""
        size = LLAMA_LOG.stat().st_size
        with LLAMA_LOG.open("rb") as fp:
            fp.seek(max(0, size - 128 * 1024))
            tail = fp.read().decode("utf-8", errors="replace")
        return "\n".join(tail.splitlines()[-n:])
    except OSError:
        return ""


def log_event(event, **fields):
    """运行事件追加 data/runtime/events.jsonl（§5.5：后台页可见 switch.*）。"""
    try:
        EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with EVENTS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": now_iso(), "event": event, **fields}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _load_pending():
    try:
        d = json.loads(PENDING_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and d.get("jobId") else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_pending(pend):
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    write_json_atomic(PENDING_FILE, pend)


def _clear_pending():
    try:
        PENDING_FILE.unlink()
    except OSError:
        pass


def _save_last_job(job):
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    write_json_atomic(LAST_JOB_FILE, job)


def _load_last_job():
    try:
        d = json.loads(LAST_JOB_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


class RuntimeManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._switch_lock = threading.Lock()      # 非阻塞 acquire：同时只一个切换任务
        self.current_job_id = None

    # ---------- 任务表 ----------
    def _set_job(self, job_id, state=None, phase=None, message=None, logTail=None,
                 modelId=None, alias=None):
        with JOBS_LOCK:
            j = dict(JOBS.get(job_id) or {})
            if modelId is not None:
                j["modelId"] = modelId
            if alias is not None:
                j["alias"] = alias
            if state is not None:
                j["state"] = state
            if phase is not None:
                j["phase"] = phase
            if message is not None:
                j["message"] = message
            if logTail is not None:
                j["logTail"] = logTail
            j["updatedAt"] = now_iso()
            j.setdefault("startedAt", j.get("updatedAt"))
            JOBS[job_id] = j
            # 内存表只留最近 MAX_JOBS_KEPT 个（防长时间运行泄漏）
            while len(JOBS) > MAX_JOBS_KEPT:
                oldest = next(iter(JOBS))
                if oldest != job_id:
                    JOBS.pop(oldest)
        if state in ("ready", "failed", "rolled_back", "degraded"):
            _save_last_job(dict(j, jobId=job_id))

    # ---------- 切换入口（activate / deactivate / rollback 共用） ----------
    def start_switch(self, target, reason=""):
        t = LlamaTarget.from_entry(target)
        if not t.model_id:
            return 400, {"error": "缺少模型 id", "code": "INVALID_FIELD", "field": "modelId"}
        a = assess_model_by_id(t.model_id)
        if a is None:
            return 400, {"error": f"未知模型 {t.model_id}", "code": "INVALID_FIELD", "field": "modelId"}
        if not a.usable:
            return 409, {"error": f"模型不可用：{a.reason}", "code": "MODEL_NOT_USABLE",
                         "status": a.status, "reason": a.reason,
                         "actualBytes": a.actual_bytes, "expectedBytes": a.expected_bytes}
        if t.port == LLAMA_PORT and self._is_already_running(t):
            return 200, {"jobId": None, "modelId": t.model_id, "alias": t.alias, "state": "already_running"}
        if not self._switch_lock.acquire(blocking=False):
            return 409, {"error": "已有模型切换任务正在进行，请等待其完成",
                         "code": "SWITCH_IN_PROGRESS", "jobId": self.current_job_id}
        job_id = f"sw_{int(time.time() * 1000)}_{t.model_id.replace(':', '-')}"
        with self._lock:
            self.current_job_id = job_id
        # 防御：拿到 _switch_lock 之后的任何预检异常都必须释放锁，否则 switching 永久卡死
        try:
            self._set_job(job_id, state="switching", phase="preflight", message="正在切换模型…", modelId=t.model_id, alias=t.alias)
            cfg = load_model_config()
            prev = entry_from_config(cfg.get("llm") or {})
            _write_pending({"jobId": job_id, "phase": "switching", "target": t.as_dict(),
                            "previous": prev, "startedAt": now_iso(), "reason": reason,
                            "deadlineAt": now_iso()})
            log_event("switch.requested", jobId=job_id, modelId=t.model_id, alias=t.alias, reason=reason)
            threading.Thread(target=self._worker, args=(job_id, t, prev),
                              daemon=True, name=f"switch-{job_id}").start()
        except Exception:
            _clear_pending()
            with self._lock:
                self.current_job_id = None
            self._switch_lock.release()
            raise
        return 200, {"jobId": job_id, "modelId": t.model_id, "alias": t.alias, "state": "switching"}

    def _is_already_running(self, t):
        return _probe_ready(t.alias)

    def _worker(self, job_id, t, prev_entry):
        """切换线程：停旧 → 起新 → 探活 → commit；任何异常统一 _recover，
        最外层 BaseException 兜底——绝不让线程裸死、绝不留 switching 中间态。"""
        try:
            self._set_job(job_id, phase="stopping")
            if not _kill_llama_all_and_wait(wait_sec=15):
                raise SwitchError(f"无法停止旧模型进程（端口 {LLAMA_PORT} 仍被占用，可能有外部进程干扰）", phase="stopping")
            self._set_job(job_id, phase="launching")
            proc = spawn_llama(t)
            alive = wait_until(lambda: _probe_ready(t.alias), timeout=ACTIVATE_TIMEOUT,
                               should_abort=lambda: (f"llama-server 进程已退出（exit={proc.poll()}），详见日志"
                                                     if proc.poll() is not None else None))
            if not alive:
                raise SwitchError(f"模型加载超时（{int(ACTIVATE_TIMEOUT)} 秒内未探活通过）：可能加载慢或显存不足，建议换更小模型", phase="probing")
            pids = _app_llama_pids()
            if len(pids) != 1:
                raise SwitchError(f"检测到多个 llama-server 实例：{pids}，本次切换已中止", phase="probing")
            # ---- commit：先验证成功，再改配置（失败路径配置停留在旧值） ----
            self._set_job(job_id, phase="committing")
            self._commit_switch(t, prev_entry)
            self._set_job(job_id, state="ready", phase="done", message=f"已切换并探活通过：{t.alias}")
            log_event("switch.ready", jobId=job_id, modelId=t.model_id, alias=t.alias)
        except BaseException as e:                    # noqa: BLE001 —— 绝不让线程裸死
            reason = str(e) or e.__class__.__name__
            tail = tail_llama_log(20)
            self._set_job(job_id, state="failed", message=reason, logTail=tail)
            log_event("switch.failed", jobId=job_id, modelId=t.model_id, error=reason)
            self._recover(job_id, prev_entry, reason)
        finally:
            self._switch_lock.release()
            with self._lock:
                self.current_job_id = None

    def _commit_switch(self, t, prev_entry):
        cfg = load_model_config()
        cfg["schemaVersion"] = 2
        cfg["previous"] = prev_entry
        cfg["llm"] = {"backend": "llama.cpp", "modelId": t.model_id, "modelAlias": t.alias,
                      "file": t.file or _rel_file(t.model_id), "port": t.port, "ctx": _ctx_size()}
        save_model_config(cfg)
        save_model_state({"runningModelId": t.model_id, "alias": t.alias,
                          "pid": _read_pid_file(), "startedAt": now_iso(),
                          "status": "running", "runningAlias": t.alias,
                          "source": "hot_switch", "configured": cfg["llm"],
                          "message": ""})
        _clear_pending()

    def _recover(self, job_id, prev_entry, reason):
        """统一恢复（M-01/M-02 修复核心）：清干净 → 尝试拉起 previous →
        成功 rolled_back / 失败 degraded；配置本次从未写过，天然停留旧值。"""
        _kill_llama_all_and_wait(wait_sec=10)
        prev = LlamaTarget.from_entry(prev_entry)
        pa = assess_model_by_id(prev.model_id) if prev.model_id else None
        if pa and pa.usable:
            try:
                spawn_llama(prev)
                if wait_until(lambda: _probe_ready(prev.alias), timeout=ACTIVATE_TIMEOUT):
                    cfg = load_model_config()
                    save_model_state({"runningModelId": prev.model_id, "alias": prev.alias,
                                      "pid": _read_pid_file(), "startedAt": now_iso(),
                                      "status": "rolled_back", "runningAlias": prev.alias,
                                      "source": "recover", "configured": cfg.get("llm") or {},
                                      "message": f"切换失败已回滚到上一模型：{reason}"})
                    self._set_job(job_id, state="rolled_back",
                                  message=f"切换失败（{reason}），已回滚到 {prev.alias}")
                    _clear_pending()
                    log_event("switch.rolled_back", jobId=job_id, modelId=prev.model_id, reason=reason)
                    return
            except Exception as e2:
                reason = f"{reason}；回滚也失败：{e2}"
        cfg = load_model_config()
        save_model_state({"runningModelId": None, "alias": None, "pid": None,
                          "startedAt": now_iso(), "status": "degraded",
                          "source": "recover", "configured": cfg.get("llm") or {},
                          "message": f"切换失败且无法恢复：{reason}"})
        self._set_job(job_id, state="degraded", message=f"切换失败且无法恢复：{reason}")
        _clear_pending()
        log_event("switch.degraded", jobId=job_id, reason=reason)

    # ---------- 业务入口 ----------
    def activate(self, mid):
        m = next((x for x in MODELS if x["id"] == mid), None)
        if not m or m["kind"] != "llm" or m.get("backend") != "llama.cpp" or m.get("channel") == "ollama":
            return 400, {"error": f"只能切换本地 llama.cpp 模型：{mid}", "code": "INVALID_FIELD", "field": "modelId"}
        target = {"modelId": mid, "modelAlias": alias_of(m), "file": _rel_file(mid), "port": LLAMA_PORT}
        return self.start_switch(target, reason="activate")

    def deactivate(self):
        m = next((x for x in MODELS if x["id"] == DEFAULT_MODEL_ID), None)
        if not m:
            return 400, {"error": f"默认模型 {DEFAULT_MODEL_ID} 不在模型清单里", "code": "INVALID_FIELD", "field": "modelId"}
        target = {"modelId": DEFAULT_MODEL_ID, "modelAlias": alias_of(m) or DEFAULT_ALIAS,
                  "file": _rel_file(DEFAULT_MODEL_ID), "port": LLAMA_PORT}
        return self.start_switch(target, reason="deactivate")

    def rollback(self):
        cfg = load_model_config()
        prev = cfg.get("previous") or {}
        if not prev.get("modelId"):
            return 409, {"error": "没有可回滚的上一版本", "code": "NOTHING_TO_ROLL_BACK"}
        if prev.get("modelId") == (cfg.get("llm") or {}).get("modelId"):
            return 409, {"error": "上一版本与当前相同，无需回滚", "code": "NOTHING_TO_ROLL_BACK"}
        target = entry_from_config(prev)
        # commit 的 prev 取当前 cfg["llm"]（回滚前版本）→ 成功后 previous 互换，可逆
        return self.start_switch(target, reason="rollback")

    # ---------- 状态查询 ----------
    def is_switching(self):
        return self._switch_lock.locked() or self.current_job_id is not None

    def state_view(self, job_id=None):
        """GET /api/models/switch-status 数据源：无 jobId → 最近一次任务（重启可回查）。
        带 jobId 但内存任务表与 last_job 都查不到（后端重启过 / jobId 写错）→
        job=None 且 jobUnknown=True：前端据此立刻停止轮询并提示重试
        （原来拿回空对象被当成「还没到终态」，空转满 150 秒才超时）。"""
        job_unknown = False
        if job_id:
            job = job_state(job_id) or None
            if not job:
                lj = _load_last_job() or {}
                if lj.get("jobId") == job_id:
                    job = lj
                else:
                    job_unknown = True
        else:
            job = _load_last_job() or None
        return {"state": model_state() or {}, "job": job,
                "jobUnknown": job_unknown, "runningAlias": running_alias()}

    # ---------- 启动对账（§5.3，server.py main() 调） ----------
    def watch_boot_ready(self, timeout=150, interval=2.0):
        """冷启动补认（P2-1）：main() 先 reconcile_on_boot()，而 start.bat 是在后端起来
        之后才由 model_launcher 拉起 llama-server——对账那一刻 8080 还没就绪，
        model_state.json 被写成 not_running，后台页/状态接口一直显示「llama-server 未运行」。
        本方法在后台线程里轮询：配置里的模型真的探活通过 → 把 state 补写成 running。"""
        try:
            cfg = load_model_config()
            llm = cfg.get("llm") or {}
            want = llm.get("modelAlias")
            if not want:
                return
            deadline = time.time() + timeout
            while time.time() < deadline:
                st = model_state() or {}
                if st.get("status") in ("running", "rolled_back") and st.get("runningAlias") == want:
                    return                                    # 已由其他路径写好
                if self.is_switching() or _load_pending():
                    time.sleep(interval); continue            # 热切换进行中：交给状态机
                if _probe_ready(want):
                    save_model_state({"runningModelId": llm.get("modelId"), "alias": want,
                                      "pid": _read_pid_file(), "startedAt": now_iso(),
                                      "status": "running", "runningAlias": want,
                                      "source": "boot_probe", "configured": llm, "message": ""})
                    log_event("boot.ready", modelId=llm.get("modelId"), alias=want)
                    return
                time.sleep(interval)
        except Exception as e:      # 监视失败不影响任何功能
            print(f"[runtime] 启动就绪监视提前退出（不影响使用）：{e}")

    def reconcile_on_boot(self):
        pend = _load_pending()
        if pend:
            self._finish_interrupted(pend)
        cfg = load_model_config()
        alias = running_alias()
        want = (cfg.get("llm") or {}).get("modelAlias")
        if alias and alias == want:
            save_model_state({"runningModelId": (cfg.get("llm") or {}).get("modelId"),
                              "alias": alias, "pid": _read_pid_file(), "startedAt": now_iso(),
                              "status": "running", "runningAlias": alias, "source": "boot",
                              "configured": cfg.get("llm") or {}, "message": ""})
        elif alias:
            save_model_state({"runningModelId": None, "alias": alias, "pid": _read_pid_file(),
                              "startedAt": now_iso(), "status": "degraded",
                              "source": "boot", "configured": cfg.get("llm") or {},
                              "message": f"8080 上实际运行的模型（{alias}）与配置不一致（{want}）"})
        else:
            save_model_state({"runningModelId": None, "alias": None, "pid": None,
                              "startedAt": now_iso(), "status": "not_running",
                              "source": "boot", "configured": cfg.get("llm") or {},
                              "message": "llama-server 未运行"})

    def _finish_interrupted(self, pend):
        """上次进程被杀/崩溃留下的 pending 按 §5.3 规则收尾。"""
        target = LlamaTarget.from_entry(pend.get("target") or {})
        prev = LlamaTarget.from_entry(pend.get("previous") or {})
        job_id = pend.get("jobId") or "sw_boot_recover"
        alias = running_alias()
        pids = _app_llama_pids()
        # ① target 已就绪且进程唯一 → 上次其实成功了，补 commit
        if alias == target.alias and _probe_ready(target.alias) and len(pids) == 1:
            self._commit_switch(target, pend.get("previous") or {})
            self._set_job(job_id, state="ready", message=f"重启后补认完成：{target.alias}")
            _save_last_job({"jobId": job_id, "state": "ready",
                            "message": f"重启后补认完成：{target.alias}", "updatedAt": now_iso()})
            log_event("switch.ready", jobId=job_id, modelId=target.model_id, note="boot-reconcile")
            return
        # ② previous 在跑 → 上次失败但旧模型被拉起了
        if alias and alias == prev.alias:
            _clear_pending()
            cfg = load_model_config()
            save_model_state({"runningModelId": prev.model_id, "alias": prev.alias,
                              "pid": _read_pid_file(), "startedAt": now_iso(),
                              "status": "running", "runningAlias": prev.alias, "source": "boot",
                              "configured": cfg.get("llm") or {},
                              "message": "上次切换被中断，旧模型仍在运行"})
            _save_last_job({"jobId": job_id, "state": "rolled_back",
                            "message": "上次切换被中断，已保留旧模型", "updatedAt": now_iso()})
            return
        # ③ 无 llama-server → 统一恢复
        if not pids:
            self._recover(job_id, pend.get("previous") or {}, "上次切换被中断（进程被杀）")
            return
        # ④ 外部干扰：运行中的 alias 既不是 target 也不是 previous
        _clear_pending()
        cfg = load_model_config()
        save_model_state({"runningModelId": None, "alias": alias, "pid": _read_pid_file(),
                          "startedAt": now_iso(), "status": "degraded", "source": "boot",
                          "configured": cfg.get("llm") or {},
                          "message": f"检测到外部干扰：8080 上运行的是 {alias}（既非切换目标也非旧模型）"})
        _save_last_job({"jobId": job_id, "state": "degraded",
                        "message": f"检测到外部干扰：8080 上运行的是 {alias}", "updatedAt": now_iso()})


RUNTIME = RuntimeManager()


def runtime_config_view():
    """GET /api/runtime/model-config：当前运行模型 / 配置目标 / 文件完整性 / 是否一致。
    fileExists 用统一完整性判定（M00 口径），不再只看 stat().st_size>0。
    switching（M-18）：pending 存在或状态机进行中 → true，前端据此在切换窗口期
    提示「模型加载中」而不是直接给演示回复。"""
    cfg = load_model_config()
    llm = cfg.get("llm") or {}
    entry_id = llm.get("modelId")
    a = assess_model_by_id(entry_id) if entry_id else None
    got_alias = running_alias()
    want_alias = llm.get("modelAlias")
    state = model_state() or {}
    pend = _load_pending()
    return {
        "config": llm,
        "fileExists": bool(a and a.usable),
        "status": a.status if a else "missing",
        "reason": a.reason if a else None,
        "running": {"alias": got_alias, "configured": want_alias},
        "consistent": (got_alias == want_alias) if got_alias else None,  # None=8080 未起
        "switching": bool(pend) or RUNTIME.is_switching(),
        "lastSwitch": state,
        "defaultModelId": DEFAULT_MODEL_ID,
    }