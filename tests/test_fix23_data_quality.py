# -*- coding: utf-8 -*-
"""FIX-23 契约测试：内容数据质量守门。

1. tools/validate_content.py 对当前 data/ 全量通过（退出码 0）——
   任何新词条/新课进来先过这道门，音标格式错、例句不含词、
   quiz 下标越界、中英文长度不齐都会被拦下。
2. 抽查评审报告点名的两处修复仍在位：reservation / itinerary 音标。
3. 前端单源化口径：wordbook.js 的渲染优先取 vocab.json（vb 在前），
   listening.js 页脚按 dictMode 选「跟读/练」。

运行： runtime\\python\\python.exe tests\\test_fix23_data_quality.py
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VALIDATOR = ROOT / "tools" / "validate_content.py"
VOCAB = ROOT / "data" / "vocab.json"
WORDBOOK_JS = ROOT / "js" / "pages" / "wordbook.js"
LISTENING_JS = ROOT / "js" / "pages" / "listening.js"


class Fix23DataQualityTest(unittest.TestCase):
    def test_validator_passes_on_current_data(self):
        r = subprocess.run([sys.executable, str(VALIDATOR)],
                           capture_output=True, cwd=str(ROOT))
        out = r.stdout.decode("utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, f"validate_content.py 报异常:\n{out}")

    def test_known_ipa_fixes_in_place(self):
        words = {w["w"]: w for w in json.loads(VOCAB.read_text(encoding="utf-8"))["words"]}
        self.assertEqual(words["reservation"]["p"], "/ˌrezərˈveɪʃn/")
        self.assertEqual(words["itinerary"]["p"], "/aɪˈtɪnəreri/")

    def test_every_example_contains_its_word(self):
        # 不依赖校验脚本内部实现，独立复验：单词条 e 必含词（忽略大小写）
        data = json.loads(VOCAB.read_text(encoding="utf-8"))
        words = data["words"] if isinstance(data, dict) else data
        for w in words:
            word = w["w"]
            if " " in word or "-" in word:
                continue  # 短语/连写词条由 validate_content.py 按内容词口径校验
            self.assertIn(word.lower(), (w.get("e") or "").lower(),
                          f"{word} 的例句不含词本身")

    def test_wordbook_prefers_vocab_json(self):
        src = WORDBOOK_JS.read_text(encoding="utf-8")
        # 单源化：p 取值 vocab.json 在前、旧缓存兜底在后
        self.assertIn("p: (vb && vb.p) || i.p || ''", src)
        self.assertNotIn("p: i.p || (vb && vb.p)", src)

    def test_listening_foot_uses_dict_mode(self):
        src = LISTENING_JS.read_text(encoding="utf-8")
        self.assertIn("今日已${dictMode ? '练' : '跟读'}", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)