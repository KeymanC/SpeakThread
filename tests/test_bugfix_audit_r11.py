# -*- coding: utf-8 -*-
r"""审查轮（models.py / ai.py / weakness.py / model_integrity.py）bug 修复回归测试。

修复清单（每条对应一个 test_*）：
  1) ai.get_whisper 的 _STT_CACHE「命中移到队尾」失效——dict 对已存在键赋值不改顺序，
     LRU 名存实亡（2 槽缓存退化为 FIFO）→ 修复为 pop + 重新插入。
     test_stt_cache_hit_reorders_lru
  2) ai.reset_warm / ai.rearm_model 清空 _TTS_WAV_CACHE 但没清零 _TTS_WAV_BYTES——
     残留计数 > 32MB 上限时，之后每次 tts_cache_put 都立刻淘汰到只剩 1 条。
     test_reset_warm_zeroes_tts_wav_bytes / test_rearm_model_zeroes_tts_wav_bytes
  3) models.expected_download_bytes 的 HEAD 请求不带 User-Agent——hf-mirror 对无 UA
     请求回 403（download_file 注释实测记录），TTS 条目（无 bytes 字段）期望字节数
     永远为 None，精确校验被静默跳过。
     test_expected_download_bytes_sends_user_agent
  4) model_integrity.expected_llm_bytes 首次 HEAD 失败后缓存 (ttl, None)，TTL 内后续
     调用直接 return None，绕过「回落标称 size」链 → expected_bytes=None，
     90% 完整性校验被禁用（半截文件误判 usable）。
     test_expected_llm_bytes_head_failure_falls_back_to_size
  5) model_integrity.assess_model 的 TTS 分支先 main.with_name() 再判 main is None——
     model_local_path 返回 None 时 AttributeError（判空形同虚设）。
     test_assess_model_tts_unknown_id_returns_missing
  6) weakness.record_event 在 cache 缺 scoreCache 键时把更新写进临时字典即丢
     （drills/streak/decay 不落盘）；scoreCache 为非 dict 时 .setdefault 抛
     AttributeError → 500。
     test_record_event_persists_into_missing_scorecache

运行：runtime\python\python.exe -m pytest tests\test_bugfix_audit_r11.py -q
"""
import os
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("LINGOLEAP_WARMUP", "0")

import ai            # noqa: E402
import models        # noqa: E402
import model_integrity  # noqa: E402
import weakness      # noqa: E402


# ---------- 1) STT 缓存 LRU：命中必须真的移到队尾 ----------

def _fake_stt_dir(model_id):
    """在隔离的临时 models 目录里造一个布局完整的假 STT 目录。"""
    d = models.stt_dir(model_id)
    d.mkdir(parents=True, exist_ok=True)
    for fn, payload in (("model.bin", b"x" * 2048), ("config.json", b"{}"),
                        ("tokenizer.json", b"{}"), ("vocabulary.txt", b"v\n")):
        (d / fn).write_bytes(payload)
    return d


def _install_fake_faster_whisper(monkeypatch):
    mod = types.ModuleType("faster_whisper")

    class FakeModel:
        def __init__(self, *a, **k):
            pass

        def transcribe(self, *a, **k):
            return iter(()), None

    mod.WhisperModel = FakeModel
    monkeypatch.setitem(sys.modules, "faster_whisper", mod)


def test_stt_cache_hit_reorders_lru(tmp_path, monkeypatch):
    """命中缓存后 key 必须移到队尾：否则 2 槽 LRU 实为 FIFO，
    常用模型会被「最早插入」淘汰、每次都要重新加载数 GB 模型。"""
    _install_fake_faster_whisper(monkeypatch)
    p1 = _fake_stt_dir("whisper-tiny")
    p2 = _fake_stt_dir("whisper-small")
    ai._STT_CACHE.clear()
    ai.reset_warm("stt")

    ai.get_whisper("whisper-tiny")     # 加载 → [tiny]
    ai.get_whisper("whisper-small")    # 加载 → [tiny, small]
    assert list(ai._STT_CACHE) == [str(p1), str(p2)]

    ai.get_whisper("whisper-tiny")     # 命中 → 必须移到队尾 [small, tiny]
    assert list(ai._STT_CACHE)[-1] == str(p1), \
        f"命中未移到队尾（LRU 失效）：{list(ai._STT_CACHE)}"

    # 再加载第三个目录 → 淘汰的应是队首（small），tiny 因刚被命中而保住
    p3 = _fake_stt_dir("whisper-large-v3-turbo")
    ai.get_whisper("whisper-large-v3-turbo")
    assert str(p2) not in ai._STT_CACHE, "淘汰对象错误（应淘汰最久未用的 small）"
    assert str(p1) in ai._STT_CACHE, "刚命中的模型被误淘汰（LRU 语义破坏）"

    ai._STT_CACHE.clear()
    ai.reset_warm("stt")


# ---------- 2) reset_warm / rearm_model 必须同步清零 _TTS_WAV_BYTES ----------

def _fill_tts_wav_cache(n_entries):
    """直接塞 n 条 1MB 的假 wav（绕过锁外逻辑，纯记账验证）。"""
    ai._TTS_WAV_CACHE.clear()
    ai._TTS_WAV_BYTES = 0
    for i in range(n_entries):
        ai.tts_cache_put(f"fill-{i}", b"z" * (1024 * 1024))


def test_reset_warm_zeroes_tts_wav_bytes():
    """清空 wav 缓存后字节计数必须归零：残留计数 > 32MB 上限时，
    后续每次 put 都触发淘汰循环把缓存压到 1 条，TTS 缓存形同虚设。"""
    _fill_tts_wav_cache(40)   # 40MB，超 32MB 上限 → 已触发过字节淘汰
    assert ai._TTS_WAV_BYTES > ai._TTS_WAV_CACHE_BYTES_MAX - 40 * 1024 * 1024

    ai.reset_warm("tts")
    assert ai._TTS_WAV_BYTES == 0, f"reset_warm 后字节计数未清零：{ai._TTS_WAV_BYTES}"
    assert len(ai._TTS_WAV_CACHE) == 0

    # 计数清零后，新 put 的多条缓存应全部保留（不再被旧计数立刻淘汰）
    ai.tts_cache_put("fresh-a", b"a" * 1024)
    ai.tts_cache_put("fresh-b", b"b" * 1024)
    ai.tts_cache_put("fresh-c", b"c" * 1024)
    assert {"fresh-a", "fresh-b", "fresh-c"} <= set(ai._TTS_WAV_CACHE)
    assert ai._TTS_WAV_BYTES == 3 * 1024


def test_rearm_model_zeroes_tts_wav_bytes(monkeypatch):
    """rearm_model('tts')（下载完成后重预热）同样要清零字节计数；
    warm_tts_async 打桩避免起线程读真实声库。"""
    monkeypatch.setattr(ai, "warm_tts_async", lambda: None)
    _fill_tts_wav_cache(40)

    ai.rearm_model("tts")
    assert ai._TTS_WAV_BYTES == 0, f"rearm_model 后字节计数未清零：{ai._TTS_WAV_BYTES}"
    assert len(ai._TTS_WAV_CACHE) == 0


# ---------- 3) expected_download_bytes 的 HEAD 必须带 UA ----------

def test_expected_download_bytes_sends_user_agent(monkeypatch):
    """hf-mirror 对无 UA 请求回 403（models.download_file 注释实测记录）——
    HEAD 不带 UA 会让所有无 bytes 字段的条目（TTS 声库等）期望字节数恒为 None，
    下载后的精确完整性校验被静默跳过。"""
    captured = {}

    class FakeResp:
        headers = {"Content-Length": "12345"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        captured["headers"] = dict(req.headers)
        return FakeResp()

    monkeypatch.setattr(models.urllib.request, "urlopen", fake_urlopen)
    m = {"id": "fake-tts", "kind": "tts", "file_url": "https://hf-mirror.com/x.onnx"}
    assert models.expected_download_bytes(m) == 12345
    # urllib 会把 header 名规范化为 User-agent
    assert captured["headers"].get("User-agent"), f"HEAD 请求缺少 UA：{captured['headers']}"


# ---------- 4) expected_llm_bytes：HEAD 失败后不得缓存 None 短路回落链 ----------

def test_expected_llm_bytes_head_failure_falls_back_to_size(monkeypatch):
    """首次 HEAD 失败 → 缓存 (ttl, None)；TTL 内第二次调用原实现直接 return None，
    绕过「标称 size 回落」→ expected_bytes=None → 90% 完整性校验被禁用。
    修复后：失败探测的缓存值 = 标称 size 解析结果，两次调用口径一致。"""
    model_integrity._HEAD_CACHE.clear()

    def boom(req, timeout=None):
        raise OSError("network down")

    monkeypatch.setattr(model_integrity.urllib.request, "urlopen", boom)
    m = {"id": "fake-llm-audit", "kind": "llm",
         "file_url": "https://hf-mirror.com/x.gguf", "size": "2.0 GB"}

    n1 = model_integrity.expected_llm_bytes(m)
    assert n1 == models.parse_size_bytes("2.0 GB"), f"首次调用应回落标称 size：{n1}"

    n2 = model_integrity.expected_llm_bytes(m)   # TTL 内命中缓存
    assert n2 == n1, f"缓存命中绕过了标称回落（{n2}），90% 校验将被静默禁用"

    model_integrity._HEAD_CACHE.clear()


# ---------- 5) assess_model TTS：未知 id（路径为 None）不得 AttributeError ----------

def test_assess_model_tts_unknown_id_returns_missing():
    """原实现 meta = main.with_name(...) 先于 `if main is None` 执行——
    model_local_path 返回 None 时直接 AttributeError（判空形同虚设）。"""
    m = {"id": "not-in-manifest-tts", "kind": "tts"}
    a = model_integrity.assess_model(m)
    assert a.status == "missing" and a.usable is False
    assert a.modelId == "not-in-manifest-tts"


# ---------- 6) record_event：cache 缺 scoreCache 时更新必须落进 cache ----------

def test_record_event_persists_into_missing_scorecache():
    """原实现 (cache.get("scoreCache") or {}).setdefault(...) 在缺键时
    把 drills/streak/decay 写进临时字典即丢——事件入账了但画像永不衰减/累计。
    （recompute 显式容忍无 scoreCache 的 cache，说明该形态真实可达。）"""
    rules = weakness.load_rules()
    tag = "past_tense"   # 内置默认规则表里必有的标签
    assert tag in {r["id"] for r in rules["rules"]}

    cache = {}   # 无 scoreCache 键
    log = {"schemaVersion": 1, "events": []}
    resp, status = weakness.record_event(
        rules, {"type": "drill_done", "eventId": "evt-audit-1",
                "weakness": tag, "correct": True}, cache, log)
    assert status == 200 and resp.get("ok") is True

    sc = cache.get("scoreCache")
    assert isinstance(sc, dict) and tag in sc, "更新写进了临时字典，cache 里丢失"
    assert sc[tag]["drills"] == 1 and sc[tag]["streak"] == 1
    # 响应里的 scoreCache 与实际 cache 一致
    assert resp["scoreCache"] == sc[tag]


def test_record_event_scorecache_non_dict_no_crash():
    """scoreCache 值为非 dict（损坏/手改）时不得 AttributeError → 500，
    应归一化成 dict 后正常入账。"""
    rules = weakness.load_rules()
    tag = "past_tense"
    cache = {"scoreCache": ["broken"]}
    log = {"schemaVersion": 1, "events": []}
    resp, status = weakness.record_event(
        rules, {"type": "drill_done", "eventId": "evt-audit-2",
                "weakness": tag, "correct": False}, cache, log)
    assert status == 200 and resp.get("ok") is True
    assert cache["scoreCache"][tag]["drills"] == 1
    assert cache["scoreCache"][tag]["streak"] == 0


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
