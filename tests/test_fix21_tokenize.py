# -*- coding: utf-8 -*-
"""FIX-21 契约测试：分词不再破坏带重音/特殊字符的词。

从 js/pages/chat/dict.js 源码里提取 tokenizeWords 的正则字面量（不复制实现），
用等价循环验证 café / naïve / résumé / co-op / it's 等词被完整成词。
node 直接 import 不可行（vocab.js ↔ dict.js 循环依赖 TDZ），故采用源码提取。

运行： runtime\\python\\python.exe tests\\test_fix21_tokenize.py
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DICT_JS = ROOT / "js" / "pages" / "chat" / "dict.js"


def _tokenizer_regex():
    """从源码提取 tokenizeWords 里 `const re = /.../g;` 的正则体"""
    src = DICT_JS.read_text(encoding="utf-8")
    fn = src[src.index("export function tokenizeWords"):src.index("// 不规则动词表")]
    m = re.search(r"const re = /(.+)/g;", fn)
    assert m, "dict.js 里找不到 tokenizeWords 的正则字面量"
    return m.group(1)


def tokenize_words(raw, pattern):
    """与 JS tokenizeWords 等价的 Python 模拟：finditer + 尾部撇号/连字符剥离"""
    tokens = []
    for m in re.finditer(pattern, raw):
        w = m.group(0)
        t = re.search(r"['\u2019-]+$", w)
        if t:
            w = w[: len(w) - len(t.group(0))]
        if w:
            tokens.append(w)
    return tokens


class Fix21TokenizeTest(unittest.TestCase):
    def setUp(self):
        self.pat = _tokenizer_regex()

    def test_01_accented_words_intact(self):
        """验收：café 不再被截成 caf + é."""
        self.assertEqual(tokenize_words("Welcome to my café.", self.pat),
                         ["Welcome", "to", "my", "café"])

    def test_02_more_accents(self):
        self.assertEqual(tokenize_words("She is naïve about résumé.", self.pat),
                         ["She", "is", "naïve", "about", "résumé"])

    def test_03_hyphen_kept(self):
        """co-op 整体成词（内部连字符保留，尾部剥离只处理结尾）"""
        self.assertEqual(tokenize_words("a co-op deal", self.pat),
                         ["a", "co-op", "deal"])

    def test_04_apostrophe_intact(self):
        self.assertEqual(tokenize_words("it's John's book", self.pat),
                         ["it's", "John's", "book"])

    def test_05_plain_regression(self):
        """普通句子行为不变（回归）"""
        self.assertEqual(tokenize_words("hello, world!", self.pat),
                         ["hello", "world"])

    def test_06_trailing_quote_stripped(self):
        """词尾撇号/连字符不参与查词（既有语义回归）：'cafés' 带引号写法"""
        self.assertEqual(tokenize_words('the cafés’', self.pat), ["the", "cafés"])


if __name__ == "__main__":
    unittest.main(verbosity=2)