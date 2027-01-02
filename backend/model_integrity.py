# -*- coding: utf-8 -*-
"""SpeakThread 后端模块：model_integrity（文档 02 §4，2026-12-31）。

模型「完整性」的唯一判定来源（FIX-M00）：
- /api/models、/api/models/status、/api/models/selfcheck、模型切换 activate
  四者对同一模型目录的结论必须一致 → 全部委托这里的 assess_model()。

判定口径（与旧实现的差异）：
- LLM：期望字节优先取清单 bytes 字段 → HEAD 探测（10 分钟缓存）→ 标称 size 解析；
  实际 < 期望 90% → incomplete（旧口径用标称 size 的 90%，字节精确后不再低估）。
- TTS：主文件 < max(min_bytes, 1MB) 或配套 .onnx.json 缺失/损坏 → incomplete。
- STT：faster-whisper 目录 4 文件齐全且 model.bin ≥ 1MB；新下载目录带
  .complete.json 时优先按它校验（download_manager §5.6.4 写入）。
- Ollama 渠道条目：不归本应用管理 → missing（/api/models/status 不再谎报 installed）。

注意：models.py 只在本模块内被 import（顶部），反向调用（model_installed 等）
在 models.py 里用函数内延迟 import，避免循环导入。
"""

import json
import time
import urllib.request
from dataclasses import dataclass, asdict
from pathlib import Path

from models import (MODELS, model_local_path, stt_dir, stt_legacy_path,
                    parse_size_bytes)

# STT 必需文件（faster-whisper 目录布局，评审BUG-04 口径）
STT_REQUIRED_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
STT_COMPLETE_MARKER = ".complete.json"

# expected bytes 的 HEAD 探测缓存：modelId -> (expires_at, bytes|None)
_HEAD_CACHE = {}
_HEAD_CACHE_LOCK_TTL = 600  # 10 分钟


@dataclass
class ModelAssessment:
    modelId: str
    kind: str                      # llm | tts | stt
    status: str                    # "usable" | "incomplete" | "missing"
    usable: bool
    reason: str                    # 中文，直接可展示
    actual_bytes: int
    expected_bytes: int | None

    def to_dict(self):
        return asdict(self)


def expected_llm_bytes(m):
    """LLM 期望字节数：清单 bytes 优先；否则 HEAD 探测（缓存 10 分钟）；
    再回落标称 size 字符串解析（'2.0 GB'）。都拿不到 → None（跳过精确校验）。"""
    b = m.get("bytes")
    if b:
        return int(b)
    url = m.get("file_url") or ""
    if url:
        now = time.monotonic()
        hit = _HEAD_CACHE.get(m["id"])
        if hit and hit[0] > now:
            return hit[1]
        n = None
        try:
            req = urllib.request.Request(url, method="HEAD",
                                         headers={"User-Agent": "SpeakThread/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                n = int(resp.headers.get("Content-Length") or 0) or None
        except Exception:
            n = None
        if not n:
            # 修复：HEAD 失败/不给长度时回落标称 size 再入缓存——原实现缓存 None，
            # TTL 内后续调用 `return hit[1]` 直接返回 None，绕过标称回落链，
            # 90% 完整性校验被静默禁用（半截文件误判 usable）
            n = parse_size_bytes(m.get("size", "")) or None
        _HEAD_CACHE[m["id"]] = (now + _HEAD_CACHE_LOCK_TTL, n)
        return n
    n = parse_size_bytes(m.get("size", ""))
    return n or None


def _size(p):
    try:
        return p.stat().st_size if p.exists() else 0
    except OSError:
        return 0


def assess_model(m):
    """按 kind 给出唯一完整性结论。返回 ModelAssessment。"""
    kind = m["kind"]
    mid = m["id"]
    if m.get("channel") == "ollama":
        return ModelAssessment(mid, kind, "missing", False,
                               "Ollama 模型由外部服务管理，不在本应用下载/校验范围", 0, None)
    if kind == "llm":
        dest = model_local_path(mid)
        if dest is None:
            return ModelAssessment(mid, kind, "missing", False, "清单未定义下载路径", 0, None)
        part = dest.with_name(dest.name + ".part")
        actual_dest = _size(dest)
        exp = expected_llm_bytes(m)
        # 只有 .part（正式文件缺失/为空）→ 可续传的 incomplete
        if actual_dest == 0 and _size(part) > 0:
            return ModelAssessment(mid, kind, "incomplete", False,
                                   "上次下载未完成，可重新下载续传", _size(part), exp)
        if actual_dest == 0:
            return ModelAssessment(mid, kind, "missing", False, "未下载", 0, exp)
        if exp and actual_dest < int(exp * 0.90):
            return ModelAssessment(mid, kind, "incomplete", False,
                                   f"文件不完整（{actual_dest} / {exp} 字节），请重新下载",
                                   actual_dest, exp)
        return ModelAssessment(mid, kind, "usable", True, "", actual_dest, exp)
    if kind == "tts":
        main = model_local_path(mid)
        # 修复：先判空再派生 meta 路径——原实现 main.with_name() 在 None 检查之前
        # 执行，model_local_path 返回 None 时直接 AttributeError（判空形同虚设）
        if main is None or not main.exists() or _size(main) == 0:
            return ModelAssessment(mid, kind, "missing", False, "未下载", 0, None)
        meta = main.with_name(main.name + ".json")  # xxx.onnx.json
        floor = int(m.get("min_bytes", 0)) or 1024 * 1024
        size = _size(main)
        if size < floor:
            return ModelAssessment(mid, kind, "incomplete", False,
                                   f"文件过小（{size} 字节 < {floor}），请重新下载", size, None)
        if not meta.exists():
            return ModelAssessment(mid, kind, "incomplete", False,
                                   "缺少配套 voice 文件（.onnx.json），请重新下载", size, None)
        try:
            json.loads(meta.read_text(encoding="utf-8-sig"))
        except Exception:
            return ModelAssessment(mid, kind, "incomplete", False,
                                   "配套 voice 文件（.onnx.json）损坏，请重新下载", size, None)
        return ModelAssessment(mid, kind, "usable", True, "", size, None)
    # stt：faster-whisper 目录布局
    d = stt_dir(mid)
    miss = [fn for fn in STT_REQUIRED_FILES if not (d / fn).is_file()]
    # 新下载目录带 .complete.json → 按清单逐文件校验（download_manager 写入）
    if (d / STT_COMPLETE_MARKER).is_file() and not miss:
        try:
            man = json.loads((d / STT_COMPLETE_MARKER).read_text(encoding="utf-8"))
            for fn, n in (man.get("files") or {}).items():
                if _size(d / fn) != int(n):
                    return ModelAssessment(mid, kind, "incomplete", False,
                                           f"校验失败：{fn} 字节数与清单不符", _dir_bytes(d), None)
        except Exception:
            return ModelAssessment(mid, kind, "incomplete", False,
                                   ".complete.json 损坏，请重新下载", _dir_bytes(d), None)
    if len(miss) == len(STT_REQUIRED_FILES):
        # 旧版 ggml 平铺文件 → 提示重新下载（不判 legacy 字段，_status_one 保留）
        extra = ""
        if stt_legacy_path(mid):
            extra = "（检测到旧版 ggml 文件，不兼容新引擎）"
        return ModelAssessment(mid, kind, "missing", False, "未下载" + extra, 0, None)
    if miss:
        return ModelAssessment(mid, kind, "incomplete", False,
                               "缺少文件：" + "、".join(miss), _dir_bytes(d), None)
    if _size(d / "model.bin") < 1024 * 1024:
        return ModelAssessment(mid, kind, "incomplete", False,
                               "model.bin 过小，请重新下载", _dir_bytes(d), None)
    return ModelAssessment(mid, kind, "usable", True, "", _dir_bytes(d), None)


def _dir_bytes(p):
    total = 0
    if not p.is_dir():
        return 0
    for f in p.rglob("*"):
        try:
            if f.is_file():
                total += f.stat().st_size
        except OSError:
            pass
    return total


def assess_model_by_id(mid):
    m = next((x for x in MODELS if x["id"] == mid), None)
    if not m:
        return None
    return assess_model(m)


# ------------------------------------------------------------------
# FEAT-R3-02：模型文件 SHA-256 校验（清单可选 sha256 字段）
# ------------------------------------------------------------------
# 内存缓存: str(path) -> (size, mtime_ns, actual_hex)
_SHA_CACHE = {}
_SHA_DISK = None


def sha256_file(path, chunk=1 << 20):
    """分块计算文件 SHA-256（十六进制小写）；文件不存在/读失败返回 None。"""
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                b = f.read(chunk)
                if not b:
                    break
                h.update(b)
    except OSError:
        return None
    return h.hexdigest()


def _sha_disk_file():
    from common import ROOT
    return ROOT / "runtime" / "sha256_cache.json"


def _load_sha_disk():
    global _SHA_DISK
    if _SHA_DISK is not None:
        return _SHA_DISK
    try:
        _SHA_DISK = json.loads(_sha_disk_file().read_text(encoding="utf-8"))
        if not isinstance(_SHA_DISK, dict):
            _SHA_DISK = {}
    except Exception:
        _SHA_DISK = {}
    return _SHA_DISK


def _save_sha_disk():
    try:
        import os
        f = _sha_disk_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(_SHA_DISK or {}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, f)
    except Exception:
        pass


def _model_primary_file(m):
    """条目对应的被校验文件：LLM/TTS 主文件；STT 为 model.bin。"""
    try:
        if m.get("kind") == "stt":
            p = stt_dir(m["id"]) / "model.bin"
            return p if p.exists() else None
        p = model_local_path(m["id"])
        return p if (p is not None and p.exists()) else None
    except Exception:
        return None


def verify_sha256(model_or_id):
    """校验模型主文件 SHA-256。
    返回 True（匹配）/ False（不匹配，文件损坏或版本不对）/ None（清单无 sha256 或文件不存在）。
    结果按 (size, mtime_ns) 内存 + runtime/sha256_cache.json 缓存，命中不重算。"""
    m = model_or_id if isinstance(model_or_id, dict) else \
        next((x for x in MODELS if x["id"] == model_or_id), None)
    if not m or not m.get("sha256"):
        return None
    p = _model_primary_file(m)
    if p is None:
        return None
    try:
        st = p.stat()
        key = str(p)
        hit = _SHA_CACHE.get(key)
        if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
            actual = hit[2]
        else:
            disk = _load_sha_disk()
            dh = disk.get(key)
            if isinstance(dh, dict) and dh.get("size") == st.st_size and dh.get("mtime_ns") == st.st_mtime_ns:
                actual = dh.get("sha256")
            else:
                actual = sha256_file(p)
            if actual is None:
                return None
            _SHA_CACHE[key] = (st.st_size, st.st_mtime_ns, actual)
            disk = _load_sha_disk()
            disk[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": actual}
            _save_sha_disk()
    except OSError:
        return None
    if not actual:
        return None
    return actual.lower() == str(m.get("sha256")).lower()
