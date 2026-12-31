# -*- coding: utf-8 -*-
"""FIX-R6-02（v0.7.13）回放测试运行器：用录制的 LLM 原始回复重放 /api/llm/grammar，离线可跑。

用法：
  runtime\\python\\python.exe tests\\test_r6_replay.py          # 全部回放
  runtime\\python\\python.exe -m pytest tests\\test_r6_replay.py -q

用例在 tests/fixtures/llm_replay_r6/*.json（v0.7.12-4 文档第 4 天的 4 条真机坏例）：
  r6-08  why 自相矛盾（fix 是 -ing 却说不定式）→ 反向净化模板，改法仍透出
  r6-09  人称组翻转（suggested me → suggested that he）→ 后校验拒，宁缺毋错
  r6-13  完成时 + 过去时间点（went → have gone … ago）→ 后校验拒
  r6-33  过去分词改对（have went → have gone）→ 采纳，verified=true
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
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "llm_replay_r6"
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"
os.environ.setdefault("SPEAKTHREAD_DATA_DIR", __import__("tempfile").mkdtemp(prefix="st-replay-r6-"))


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

    eq("status", code)
    for k in ("verdict", "source", "verified", "confidence", "correct"):
        eq(k, data.get(k))
    if "corrected_equals" in expect and expect["corrected_equals"] != data.get("corrected"):
        fails.append(f"corrected: 期望 {expect['corrected_equals']!r} 实际 {data.get('corrected')!r}")
    contains("corrected_contains", data.get("corrected"))
    not_contains("corrected_not_contains", data.get("corrected"))
    # FIX-R6-08：detail 每条的 why 不得含指定词（反向净化验证）
    for sub in expect.get("detail_not_contains", []) or []:
        for d in data.get("detail") or []:
            blob = json.dumps(d, ensure_ascii=False)
            if sub in blob:
                fails.append(f"detail_not_contains: detail 条目含 {sub!r}：{blob}")
    if "llm_not_called" in expect and bool(expect["llm_not_called"]) != (len(calls) == 0):
        fails.append(f"llm_not_called: 期望 {expect['llm_not_called']} 实际调用 {len(calls)} 次")
    if "llm_calls" in expect and expect["llm_calls"] != len(calls):
        fails.append(f"llm_calls: 期望 {expect['llm_calls']} 实际 {len(calls)}")
    return fails


class R6ReplayTest(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None
    tmp_data = None

    @classmethod
    def setUpClass(cls):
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
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "LLM回放R6"})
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
        from unittest.mock import patch
        from api import routes_post
        files = sorted(glob.glob(str(FIXTURES / "*.json")))
        self.assertGreaterEqual(len(files), 4, "R6 回放用例应 ≥4 条")
        for fp in files:
            fx = json.loads(Path(fp).read_text(encoding="utf-8"))
            with self.subTest(case=fx["id"]):
                for name in ("chats.json",):
                    f = self.tmp_data / name
                    if f.exists():
                        f.unlink()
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
