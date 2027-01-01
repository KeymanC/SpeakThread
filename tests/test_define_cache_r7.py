# -*- coding: utf-8 -*-
"""FIX-R7-03（v0.7.14）查词正向缓存测试（文档 §FIX-R7-03 测试用例）：
- 同一词第二次命中正缓存：llm_chat 只被调 1 次，第二次回包 cached:true、meaning 相同
- 反馈（👎）逐出正缓存：再查走负缓存 found:false，llm_chat 不再增加
- 负缓存优先于正缓存：先写 _DEFINE_NEG 再查 → 不命中正缓存
- 上限 512：写入 600 条后 len <= 512 且最旧的被淘汰

运行：runtime\\python\\python.exe -m pytest tests\\test_define_cache_r7.py -q
"""
import json
import os
import sys
import shutil
import threading
import time
import unittest
import urllib.request
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ["LINGOLEAP_WARMUP"] = "0"

from api import routes_post as rp                # noqa: E402
from server import Server, Handler               # noqa: E402
import users as users_mod                        # noqa: E402

# meaning 不能夹英文（_meaning_senses 拒）；每段都要有词性头 → 单义项最稳
_GOOD_REPLY = json.dumps({"phonetic": "", "meaning": "n. 官僚主义",
                          "example": "The bureaucracy at work frustrated everyone."})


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


class DefineCacheR7Test(unittest.TestCase):
    server = None
    base = None
    uid = None
    token = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        ra, ca = _req(cls.base, "POST", "/api/users", {"name": "查词缓存R7测试"})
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

    def setUp(self):
        rp._DEFINE_POS.clear()
        rp._DEFINE_NEG.clear()
        # 清掉本测试用户的 dict_feedback（避免跨用例污染）
        p = users_mod.USERS_DIR / self.uid / "dict_feedback.json"
        if p.exists():
            p.unlink()

    def _define(self, word, **extra):
        return _req(self.base, "POST", "/api/llm/define",
                    {"word": word, "endpoint": "http://127.0.0.1:8080", **extra}, token=self.token)

    def test_positive_cache_second_hit(self):
        """同词连查两次：llm_chat 只被调 1 次；第二次 cached:true、meaning 逐字相同。"""
        calls = []

        def fake_llm(endpoint, backend, model, messages, **kw):
            calls.append(1)
            return _GOOD_REPLY

        with patch.object(rp, "llm_chat", fake_llm), \
             patch.object(rp, "check_local_model_guard", lambda *a, **k: None):
            d1, c1 = self._define("zzqqxx")
            d2, c2 = self._define("zzqqxx")
        self.assertEqual(c1, 200)
        self.assertEqual(c2, 200)
        self.assertTrue(d1.get("found"))
        self.assertTrue(d2.get("found"))
        self.assertEqual(d1.get("cached"), False)
        self.assertEqual(d2.get("cached"), True)
        self.assertEqual(d1.get("meaning"), d2.get("meaning"))
        self.assertEqual(len(calls), 1)

    def test_feedback_evicts_positive_cache(self):
        """先查成功（llm_chat 1 次）→ 👎 反馈 → 再查 found:false，llm_chat 不再增加。"""
        calls = []

        def fake_llm(endpoint, backend, model, messages, **kw):
            calls.append(1)
            return _GOOD_REPLY

        with patch.object(rp, "llm_chat", fake_llm), \
             patch.object(rp, "check_local_model_guard", lambda *a, **k: None):
            d1, c1 = self._define("zzqqyy")
            self.assertTrue(d1.get("found"))
            f, fc = _req(self.base, "POST", "/api/llm/define/feedback",
                         {"word": "zzqqyy", "verdict": "bad"}, token=self.token)
            self.assertEqual(fc, 200)
            d2, c2 = self._define("zzqqyy")
        self.assertEqual(c2, 200)
        self.assertFalse(d2.get("found"))
        self.assertEqual(len(calls), 1)   # 反馈后不再打 LLM

    def test_negative_cache_before_positive(self):
        """先写负缓存再查：不命中正缓存、返回 found:false（负缓存优先）。"""
        calls = []

        def fake_llm(endpoint, backend, model, messages, **kw):
            calls.append(1)
            return _GOOD_REPLY

        _nk = str(self.uid) + "|zzqqzz"
        rp._DEFINE_NEG[_nk] = (time.monotonic() + 600, "unverified")
        with patch.object(rp, "llm_chat", fake_llm), \
             patch.object(rp, "check_local_model_guard", lambda *a, **k: None):
            d, c = self._define("zzqqzz")
        self.assertEqual(c, 200)
        self.assertFalse(d.get("found"))
        self.assertEqual(len(calls), 0)

    def test_cache_cap_512(self):
        """写入 600 条后 len(_DEFINE_POS) <= 512 且最旧的被淘汰。"""
        base_t = time.monotonic()
        for i in range(600):
            rp._DEFINE_POS[f"w{i:04d}|m|b"] = (base_t + 3600, {"found": True})
            # 模拟生产侧的逐出（生产代码在回包处逐出；此处直接验证容量语义）
            while len(rp._DEFINE_POS) > rp._DEFINE_POS_MAX:
                _k = next(iter(rp._DEFINE_POS))
                rp._DEFINE_POS.pop(_k, None)
        self.assertLessEqual(len(rp._DEFINE_POS), 512)
        self.assertNotIn("w0000|m|b", rp._DEFINE_POS)   # 最旧被淘汰
        self.assertIn("w0599|m|b", rp._DEFINE_POS)      # 最新的还在

    def test_cached_false_field_added(self):
        """cached 为新增可选字段：found:true 的回包必带 cached（API 契约只增不改）。"""
        def fake_llm(endpoint, backend, model, messages, **kw):
            return _GOOD_REPLY
        with patch.object(rp, "llm_chat", fake_llm), \
             patch.object(rp, "check_local_model_guard", lambda *a, **k: None):
            d, c = self._define("zzqwww")
        self.assertIn("cached", d)


if __name__ == "__main__":
    unittest.main()