# -*- coding: utf-8 -*-
"""FIX-R9-WP3（P1-1）：跟读评分的数字/金额/号码读法归一化——纯函数测试。

背景：Whisper 把口语数字规范化成 7 30、$15.50、138-0013-8000，目标句是
拼写词形（seven thirty / fifteen dollars and fifty cents / 逐位号码），
完美朗读因此只得 82 / 29 / 27 分。修复：lingo.py 两侧展开读法词序列后
在对齐空间比较，映回原词；新增 numberNormalized 字段。

用例来自开发文档 §2.3.4 金表；不含数字的句子走原路径（回归用例 10/11）。
运行：runtime\\python\\python.exe -m pytest tests\\test_score_number_norm_r9.py -q
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from lingo import score_pronunciation, normalize_spoken_numbers  # noqa: E402


def _score(target, transcript):
    return score_pronunciation(target, transcript)


# ---------- 1~7：数字句完美朗读 → 100 / exact ----------
def test_time_730():
    r = _score("I'd like to book a table for two at seven thirty.",
               "I'd like to book a table for two at 7 30.")
    assert r["score"] == 100 and r["exact"] is True, r
    assert r["numberNormalized"] is True


def test_currency_1550():
    r = _score("It costs fifteen dollars and fifty cents.", "It costs $15.50.")
    assert r["score"] == 100 and r["exact"] is True, r


def test_phone_number():
    r = _score("My phone number is one three eight, zero zero one three, eight zero zero zero.",
               "My phone number is 138-0013-8000.")
    assert r["score"] == 100 and r["exact"] is True, r


def test_degrees():
    r = _score("It's twenty degrees today.", "It's 20 degrees today.")
    assert r["score"] == 100, r


def test_two_sisters():
    r = _score("I have two sisters.", "I have 2 sisters.")
    assert r["score"] == 100, r


def test_dollar_integer():
    r = _score("I paid fifteen dollars.", "I paid $15.")
    assert r["score"] == 100, r


def test_decimal():
    r = _score("The answer is three point five.", "The answer is 3.5.")
    assert r["score"] == 100, r


# ---------- 8~9：读错数字 → 必须判错（归一化不得洗白） ----------
def test_wrong_number_sisters():
    r = _score("I have two sisters.", "I have three sisters.")
    assert r["exact"] is False and r["score"] < 100, r
    assert any(w["w"] == "two" and w["status"] == "wrong" for w in r["words"]), r


def test_wrong_amount():
    r = _score("I paid fifteen dollars.", "I paid $50.")
    assert r["exact"] is False and r["score"] < 100, r
    assert any(w["w"] == "fifteen" and w["status"] == "wrong" for w in r["words"]), r


# ---------- 10~11：不含数字的句子零行为变化（回归） ----------
def test_no_numbers_regression():
    r = _score("Hello, would you like a flat white with oat milk?",
               "Hello, would you like a flat white with oat milk.")
    assert r["score"] == 100 and r["exact"] is True
    assert r["numberNormalized"] is False


def test_punctuation_tolerance():
    r = _score("I want a latte please.", "I want a latte, please!")
    assert r["score"] == 100, r


# ---------- 12：含数字但读错/漏读 → 不复归为满分 ----------
def test_number_wrong_not_washed():
    r = _score("I need 3 tickets.", "I need three ticket.")
    assert r["score"] < 100 and r["exact"] is False, r


# ---------- 展开函数本身的抽查（附录 A 金表） ----------
def test_normalize_gold_table():
    assert normalize_spoken_numbers("7") == ["seven"]
    assert normalize_spoken_numbers("30") == ["thirty"]
    assert normalize_spoken_numbers("$15.50") == ["fifteen", "dollars", "fifty", "cents"]
    assert normalize_spoken_numbers("$1") == ["one", "dollar"]
    assert normalize_spoken_numbers("50%") == ["fifty", "percent"]
    assert normalize_spoken_numbers("3.5") == ["three", "point", "five"]
    assert normalize_spoken_numbers("21st") == ["twenty", "first"]
    assert normalize_spoken_numbers("100") == ["one", "hundred"]
    assert normalize_spoken_numbers("2020") == ["twenty", "twenty"]
    assert normalize_spoken_numbers("138-0013-8000") == [
        "one", "three", "eight", "zero", "zero", "one", "three", "eight",
        "zero", "zero", "zero"]


def test_year_two_readings_accepted():
    """目标 two thousand twenty、转写 2020 → 双候选重试命中基数读法。"""
    r = _score("The year is two thousand twenty.", "The year is 2020.")
    assert r["score"] == 100 and r["exact"] is True, r


def test_optional_and_dropped():
    """fifteen dollars and fifty cents ≡ $15.50（and 在数字语境中可丢）。"""
    assert normalize_spoken_numbers("fifteen dollars and fifty cents") == \
        ["fifteen", "dollars", "fifty", "cents"]