# -*- coding: utf-8 -*-
"""FEAT-R5-01（v0.7.12）纠错二段核验 / 查词退化 / 翻译闸门 回放测试运行器：用录制的 LLM 原始回复重放接口，离线可跑（≤5 秒）。

用法：
  runtime\\python\\python.exe tests\\run_llm_replay.py            # 全部回放
  runtime\\python\\python.exe tests\\run_llm_replay.py -v         # 逐条打印
  runtime\\python\\python.exe -m pytest tests\\test_llm_replay.py -q

原理：tests/fixtures/llm_replay/*.json 每条记录一个接口请求 + 当时 3B/Qwen 模型返回的原始文本
（真实流量里出问题的样例：flat white flat white 复制粘贴、more taller、提示词泄漏、无出处改写、
查词编释义、字幕把 alligator 直译等）。运行器起一个进程内 Server，monkeypatch
api.routes_post.llm_chat 返回录制文本，再断言「校验/护栏之后」的响应必须满足期望。
"""
import glob
import json
import os
import shutil
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "llm_replay_r5"
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"
os.environ.setdefault("SPEAKTHREAD_DATA_DIR", __import__("tempfile").mkdtemp(prefix="st-replay-"))


def _req(base, method, path, body=None, token=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token:
        headers["X-User-Token"] = token
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        return json.loads(urllib.request.urlopen(req, timeout=20).read()), 200
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return json.loads(raw), e.code
        except Exception:
            return {"_raw": raw.decode("utf-8", "replace")}, e.code


def _check(expect, data, code, calls, captured):
    """按 expect 断言；返回失败原因列表（空 = 通过）。"""
    fails = []

    def eq(key, actual):
        if key in expect and expect[key] != actual:
            fails.append(f"{key}: 期望 {expect[key]!r} 实际 {actual!r}")

    def contains(key, text):
        for sub in expect.get(key, []) or []:
            if sub not in (text or ""):
                fails.append(f"{key}: 期望包含 {sub!r}，实际 {text!r}")

    def not_contains(key, text):
        for sub in expect.get(key, []) or []:
            if sub in (text or ""):
                fails.append(f"{key}: 期望不含 {sub!r}，实际 {text!r}")

    rep = data.get("report") or {}
    eq("status", code)
    for k in ("verdict", "correct", "applied", "source", "found", "reason", "direction", "verified", "confidence"):
        eq(k, data.get(k))
    if "tipsSource" in expect and expect["tipsSource"] != rep.get("tipsSource"):
        fails.append(f"tipsSource: 期望 {expect['tipsSource']!r} 实际 {rep.get('tipsSource')!r}")
    if "corrected_equals" in expect and expect["corrected_equals"] != data.get("corrected"):
        fails.append(f"corrected: 期望 {expect['corrected_equals']!r} 实际 {data.get('corrected')!r}")
    contains("corrected_contains", data.get("corrected"))
    not_contains("corrected_not_contains", data.get("corrected"))
    contains("meaning_contains", data.get("meaning"))
    contains("translation_contains", data.get("translation"))
    eq("translation_equals", data.get("translation"))
    eq("word_equals", data.get("word"))
    if "tips_equals" in expect and expect["tips_equals"] != rep.get("tips"):
        fails.append(f"tips: 期望 {expect['tips_equals']!r} 实际 {rep.get('tips')!r}")
    contains("factSummary_contains", rep.get("factSummary") or "")
    if "llm_not_called" in expect and bool(expect["llm_not_called"]) != (len(calls) == 0):
        fails.append(f"llm_not_called: 期望 {expect['llm_not_called']} 实际调用 {len(calls)} 次")
    if "llm_calls" in expect and expect["llm_calls"] != len(calls):
        fails.append(f"llm_calls: 期望 {expect['llm_calls']} 实际 {len(calls)}")
    prompt = "\n".join(m.get("content", "") for c in captured for m in c)
    for sub in expect.get("prompt_contains", []) or []:
        if sub not in prompt:
            fails.append(f"prompt_contains: 发给 LLM 的 prompt 缺少 {sub!r}")
    for sub in expect.get("prompt_not_contains", []) or []:
        if sub in prompt:
            fails.append(f"prompt_not_contains: 发给 LLM 的 prompt 不应含 {sub!r}")
    return fails


class LlmReplayTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None
    tmp_data = None

    @classmethod
    def setUpClass(cls):
        # 独立临时数据目录（回放会写 chats.json，不能污染真实 data/）
        import common
        import users as users_mod
        from server import Server, Handler
        cls.tmp_data = Path(common.DATA_DIR)
        users_mod.USERS_DIR.mkdir(parents=True, exist_ok=True)
        for name in ("courses.json", "vocab.json", "listening.json", "daily_sentences.json",
                     "weakness_rules.json", "glossary.json"):
            src = ROOT / "data" / name
            dst = cls.tmp_data / name
            if src.exists() and not dst.exists():
                shutil.copy2(src, dst)
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "LLM回放R5"})
        assert ca == 200, f"创建测试用户失败：{ra}"
        cls.uid, cls.token = ra["id"], ra["token"]

    @classmethod
    def tearDownClass(cls):
        import users as users_mod
        cls.server.shutdown()
        cls.server.server_close()
        users_mod.USERS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            rf = users_mod.REGISTRY_FILE
            if rf.exists():
                reg = json.loads(rf.read_text(encoding="utf-8"))
                reg["users"] = [u for u in reg["users"] if u.get("id") != cls.uid]
                users_mod.save_registry(reg)
            d = users_mod.USERS_DIR / cls.uid
            if d.exists():
                shutil.rmtree(d)
        except Exception:
            pass

    def test_fixtures(self):
        import common
        from unittest.mock import patch
        from api import routes_post
        files = sorted(glob.glob(str(FIXTURES / "*.json")))
        self.assertGreaterEqual(len(files), 11, "R5 回放用例应 ≥11 条")
        for fp in files:
            fx = json.loads(Path(fp).read_text(encoding="utf-8"))
            with self.subTest(case=fx["id"]):
                # 新数据目录：每条用例前清掉 chats.json，避免互相干扰
                for name in ("chats.json",):
                    f = self.tmp_data / name
                    if f.exists():
                        f.unlink()
                seed = fx.get("seed_chat")
                if seed:
                    sd, sc = _req(self.base, "POST", "/api/chats", seed, token=self.token)
                    self.assertEqual(sc, 200, f"seed_chat 失败：{sd}")
                calls, captured = [], []
                replies = fx.get("llm_replies")
                if replies is None:
                    replies = [fx.get("llm_reply", "")]

                def fake_llm(endpoint, backend, model, messages, **kw):
                    calls.append(1)
                    captured.append(messages)
                    i = min(len(calls) - 1, len(replies) - 1)
                    r = replies[i]
                    if isinstance(r, dict) and r.get("raise"):
                        raise RuntimeError(r["raise"])
                    return r

                with patch.object(routes_post, "llm_chat", fake_llm), \
                     patch.object(routes_post, "check_local_model_guard", lambda *a, **k: None):
                    data, code = _req(self.base, "POST", fx["endpoint"], fx["request"], token=self.token)
                fails = _check(fx.get("expect", {}), data, code, calls, captured)
                self.assertFalse(fails, f"[{fx['id']}] 回放断言失败：\n  " + "\n  ".join(fails) +
                                 f"\n  响应={json.dumps(data, ensure_ascii=False)[:500]}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
