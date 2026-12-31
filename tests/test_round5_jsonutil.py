# -*- coding: utf-8 -*-
"""FIX-R3-01/02 公共组件：backend/jsonutil.extract_json_object 单测。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from jsonutil import extract_json_object  # noqa: E402


class ExtractJsonObjectTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(extract_json_object('{"correct": true, "issues": []}'),
                         {"correct": True, "issues": []})

    def test_fenced(self):
        s = '```json\n{"correct": false, "issues": [], "better": "She goes."}\n```'
        self.assertEqual(extract_json_object(s)["better"], "She goes.")

    def test_prefix_suffix_chatter(self):
        s = '好的，结果如下：{"tips": ["a"]} 希望有帮助。'
        self.assertEqual(extract_json_object(s), {"tips": ["a"]})

    def test_trailing_comma(self):
        self.assertEqual(extract_json_object('{"a": 1, "b": [1, 2,],}'), {"a": 1, "b": [1, 2]})

    def test_chinese_quotes_and_colon(self):
        self.assertEqual(extract_json_object('{“a”： 1}'), {"a": 1})

    def test_garbage_and_empty(self):
        for bad in ("我无法判断", "", None, "[1,2]", "not json at all"):
            self.assertIsNone(extract_json_object(bad))

    def test_brace_in_string(self):
        obj = extract_json_object('{"why": "use {x} here"}')
        self.assertEqual(obj, {"why": "use {x} here"})


if __name__ == "__main__":
    unittest.main()
