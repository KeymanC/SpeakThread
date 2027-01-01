# -*- coding: utf-8 -*-
"""FEAT-R7-03（v0.7.14）契约测试：/api/stats topErrors 真正聚合。

覆盖文档 §FEAT-R7-03 指定的 4 条用例：
  test_top_errors_from_chats_and_mistakes —— chats 归档 fixes + mistakes 句子错题聚合、
    count 降序、同分按首次出现顺序、count 权重合并；
  test_top_errors_range_filter —— 区间外归档不计入；ms/s 时间戳兼容；
  test_top_errors_empty —— 无数据用户 → topErrors == []；
  test_top_errors_skip_empty_fix —— before/after 为空或超 80 字符的跳过。

口径（与 backend/api/routes_get.py::_top_errors 一致）：
  - chats.json 顶层 {"chats":[...]} 或 [...] 都兼容；endedAt 缺失回落 updatedAt；
  - 时间戳 >1e11 视为毫秒，否则秒（解析失败 → 该归档被区间过滤跳过）；
  - mistakes.json 只计 kind=="sentence"，键 before/after 与旧字段 orig/fixed 都试；
  - 同一 (before.lower(), after.lower()) 合并计数，显示用首次出现的原文；
  - Top5、count 降序、同分按首次出现顺序（order 字典记序号）。

测试隔离：沿用 tests/conftest.py 的会话级临时 DATA_DIR（SPEAKTHREAD_DATA_DIR），
本文件额外用独立 uid 目录，互不污染。
"""
import datetime
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import users as users_mod          # noqa: E402
from api.routes_get import _top_errors  # noqa: E402

UID = "u_toperrors_r7"


def _write_chats(fixes_by_day):
    """构造 data/users/<UID>/chats.json：{"chats":[{id, endedAt, fixes}]}。"""
    d = users_mod.user_dir(UID)
    d.mkdir(parents=True, exist_ok=True)
    chats = [{"id": f"c{i}", "endedAt": ts, "fixes": f} for i, (ts, f) in enumerate(fixes_by_day)]
    (d / "chats.json").write_text(json.dumps({"chats": chats}, ensure_ascii=False), encoding="utf-8")


def _write_mistakes(items):
    d = users_mod.user_dir(UID)
    d.mkdir(parents=True, exist_ok=True)
    (d / "mistakes.json").write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")


def _cleanup():
    import shutil
    d = users_mod.USERS_DIR / UID
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)


class TopErrorsR7Test(unittest.TestCase):
    def setUp(self):
        _cleanup()
        users_mod.set_current(UID)

    def tearDown(self):
        _cleanup()
        users_mod.set_current(users_mod.DEFAULT_UID)

    def _ts_today(self, hour=9):
        """今天 hour 点的毫秒时间戳（本地时区）。"""
        dt = datetime.datetime.now().replace(hour=hour, minute=0, second=0, microsecond=0)
        return int(dt.timestamp() * 1000)

    def test_top_errors_from_chats_and_mistakes(self):
        # chats：need help→need to help ×2；mistakes：同键 count=1 → 合并后 count=3 排第一
        _write_chats([(self._ts_today(), [{"before": "need help", "after": "need to help"},
                                          {"before": "more colder", "after": "colder"}]),
                      (self._ts_today(10), [{"before": "need help", "after": "need to help"}])])
        _write_mistakes([{"kind": "sentence", "before": "need help", "after": "need to help", "count": 1},
                         {"kind": "sentence", "before": "she go home", "after": "she goes home", "count": 2}])
        got = _top_errors(datetime.date.today(), 14)
        self.assertGreaterEqual(len(got), 3)
        # 第一：need help 合并 count=2(chats)+1(mistakes)=3
        self.assertEqual(got[0]["before"], "need help")
        self.assertEqual(got[0]["after"], "need to help")
        self.assertEqual(got[0]["count"], 3)
        # 第二：she go home count=2（mistakes 权重）
        self.assertEqual(got[1]["before"], "she go home")
        self.assertEqual(got[1]["count"], 2)
        # 第三：more colder count=1，且同分按首次出现顺序（more colder 在 need help 之后首次出现，
        # 但 she go 来自 mistakes 且 order 更大 → 顺序为 need help / she go / more colder）
        self.assertEqual(got[2]["before"], "more colder")
        self.assertEqual(got[2]["count"], 1)

    def test_top_errors_range_filter(self):
        # 只留 30 天前的归档与今天的一条 —— rng=14 时旧归档不计
        old_day = datetime.date.today() - datetime.timedelta(days=30)
        old = int(datetime.datetime(old_day.year, old_day.month, old_day.day, 8).timestamp() * 1000)
        _write_chats([(old, [{"before": "give up smoke", "after": "give up smoking"}]),
                      (self._ts_today(), [{"before": "I am agree", "after": "I agree"}])])
        _write_mistakes([])
        got = _top_errors(datetime.date.today(), 14)
        self.assertEqual([g["before"] for g in got], ["I am agree"])
        # rng=40 时旧归档重新计入
        got2 = _top_errors(datetime.date.today(), 40)
        self.assertGreaterEqual(len(got2), 2)
        # 秒级时间戳兼容（不乘 1000）
        _write_chats([(int(datetime.datetime.now().replace(hour=7).timestamp()),
                       [{"before": "sec ts fix", "after": "sec ts fix ok"}]),
                      (self._ts_today(11), [{"before": "I am agree", "after": "I agree"}])])
        got3 = _top_errors(datetime.date.today(), 14)
        self.assertIn("sec ts fix", [g["before"] for g in got3])

    def test_top_errors_empty(self):
        # 无 chats.json / mistakes.json → []
        self.assertEqual(_top_errors(datetime.date.today(), 14), [])
        # 有文件但空列表 → []
        _write_chats([])
        _write_mistakes([])
        self.assertEqual(_top_errors(datetime.date.today(), 14), [])
        # endedAt 缺失 → 回落 updatedAt（秒级时间戳兼容）
        d = users_mod.user_dir(UID)
        d.mkdir(parents=True, exist_ok=True)
        (d / "chats.json").write_text(json.dumps({"chats": [
            {"id": "c0", "updatedAt": int(datetime.datetime.now().replace(microsecond=0).timestamp()),
             "fixes": [{"before": "list top", "after": "list top ok"}]}]}, ensure_ascii=False),
            encoding="utf-8")
        got = _top_errors(datetime.date.today(), 14)
        self.assertEqual(got[0]["before"], "list top")

    def test_top_errors_skip_empty_fix(self):
        _write_chats([(self._ts_today(), [
            {"before": "", "after": "empty before"},          # before 空 → 跳过
            {"before": "has after", "after": ""},             # after 空 → 跳过
            {"before": "x " * 41 + "x", "after": "ok"},       # before 82 字符 > 80 → 跳过
            {"before": "  spaced  ", "after": "  tight "},    # 首尾空白 strip 后计入
            {"before": "need help", "after": "need to help"}, # 正常计入
        ])])
        _write_mistakes([])
        got = _top_errors(datetime.date.today(), 14)
        # 「spaced/tight」strip 后非空 → 计入；其余 4 条全被过滤
        self.assertEqual(len(got), 2)
        self.assertIn("spaced", [g["before"].strip().lower() for g in got])
        self.assertEqual(sorted(g["before"].strip() for g in got), ["need help", "spaced"])


if __name__ == "__main__":
    unittest.main()
