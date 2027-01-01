# -*- coding: utf-8 -*-
"""test_content_truth_r8.py — WP1 内容真值门禁契约测试（AC-WP1-01/02/04/06）。

覆盖：
  - AC-WP1-02：content_truth_audit.py 对仓库数据退出码 0；
    人为注入任一已知错误（half caf 旧译 / 英式音标 / Q2=Q3 同答案 / 词条旧释义）→ 非 0
  - AC-WP1-01：fixture 中全部 P0 反例不再命中（由默认审计通过隐含 + 显式逐条复核）
  - AC-WP1-04：324 题结构校验（答案唯一性/可追溯/Q2≠Q3）+ quizRechecks 黄金键
  - AC-WP1-06：13 条确证音标已修 + 默认美音模式无英式记音
  - P1-04：weather/cash/the/a 发牌位置（前 200）、前 100 无 B2+
"""
import json
import os
import shutil
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import content_truth_audit as audit  # noqa: E402

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "content_truth_r8.json")


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="module")
def fx():
    return _load(FIXTURE)


@pytest.fixture()
def tmp_data():
    """仓库数据的临时副本（注入测试用，不动真实数据）。"""
    src = os.path.join(ROOT, "data")
    tmp = tempfile.mkdtemp(prefix="r8_content_")
    for fn in ("courses.json", "vocab.json", "listening.json"):
        shutil.copy(os.path.join(src, fn), os.path.join(tmp, fn))
    yield tmp
    shutil.rmtree(tmp, ignore_errors=True)


# ---------- AC-WP1-02：仓库数据通过 ----------
def test_audit_passes_on_repo():
    code, errors, _ = audit.run_audit(verbose=False)
    assert code == 0, f"仓库数据审计失败: {errors[:5]}"


# ---------- AC-WP1-02：注入已知错误 → 非 0 ----------
def test_inject_half_caf_old_translation(tmp_data):
    p = os.path.join(tmp_data, "courses.json")
    doc = _load(p)
    coffee = next(c for c in doc["courses"] if c["id"] == "coffee")
    coffee["lessons"][1]["sentences_zh"][4] = "半奶半咖啡对我来说正合适。"  # 旧硬错译
    with open(p, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    code, errors, _ = audit.run_audit(tmp_data, verbose=False)
    assert code != 0
    assert any("C01-01" in e for e in errors)


def test_inject_uk_ipa(tmp_data):
    p = os.path.join(tmp_data, "vocab.json")
    doc = _load(p)
    ent = next(e for e in doc["words"] if e["w"] == "coffee")
    ent["p"] = "/ˈkɒfi/"  # 英式记音（默认美音模式禁止）
    with open(p, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    code, errors, _ = audit.run_audit(tmp_data, verbose=False)
    assert code != 0
    assert any("IPA-UK" in e for e in errors)


def test_inject_old_vocab_sense(tmp_data):
    p = os.path.join(tmp_data, "vocab.json")
    doc = _load(p)
    ent = next(e for e in doc["words"] if e["w"] == "half caf")
    ent["m"] = "n. 半浓缩咖啡（half caffeine 的口语缩写）"  # 旧硬错义
    with open(p, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    code, errors, _ = audit.run_audit(tmp_data, verbose=False)
    assert code != 0
    assert any("C01-02" in e for e in errors)


def test_inject_quiz_q2q3_duplicate(tmp_data):
    p = os.path.join(tmp_data, "courses.json")
    doc = _load(p)
    l = doc["courses"][0]["lessons"][0]
    q1, q3 = l["quiz"][1], l["quiz"][2]
    q3["options"][q3["answer"]] = q1["options"][q1["answer"]]  # 制造同答案
    with open(p, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    code, errors, _ = audit.run_audit(tmp_data, verbose=False)
    assert code != 0
    assert any("QUIZ-Q2Q3" in e for e in errors)


def test_inject_bad_listening_tip(tmp_data):
    p = os.path.join(tmp_data, "listening.json")
    doc = _load(p)
    items = doc["items"] if isinstance(doc, dict) else doc
    it = next(i for i in items if i.get("id") == "s08")
    it["tip"] = "extension 重音在 -TEN-，deadline 重音在 -LINE。"  # 旧错误口径
    with open(p, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    code, errors, _ = audit.run_audit(tmp_data, verbose=False)
    assert code != 0
    assert any(("C07-05" in e) or ("TIP-REGRESS" in e) for e in errors)


# ---------- AC-WP1-01/06：13 条确证音标 + 硬错义已修 ----------
def test_known_ipa_errors_fixed():
    vocab = _load(os.path.join(ROOT, "data", "vocab.json"))["words"]
    by_w = {e["w"]: e for e in vocab}
    expected = {
        "appreciate": "/əˈpriːʃieɪt/", "commute": "/kəˈmjuːt/",
        "qualifications": "/ˌkwɑːlɪfɪˈkeɪʃənz/", "furnished": "/ˈfɜːrnɪʃt/",
        "genuine": "/ˈdʒenjuɪn/", "Q&A": "/ˌkjuː ən ˈeɪ/",
        "for a living": "/fər ə ˈlɪvɪŋ/", "hands-on": "/ˌhændz ˈɑːn/",
        "ribeye": "/ˈrɪbaɪ/", "security check": "/sɪˈkjʊrəti tʃek/",
        "security deposit": "/sɪˈkjʊrəti dɪˈpɑːzɪt/", "standby": "/ˈstændbaɪ/",
        "unauthorized charge": "/ʌnˈɔːθəraɪzd tʃɑːrdʒ/",
    }
    for w, ipa in expected.items():
        assert w in by_w, f"词库缺少 {w}"
        assert by_w[w]["p"] == ipa, f"{w} 音标未修: {by_w[w]['p']}"


def test_hard_sense_errors_fixed():
    vocab = _load(os.path.join(ROOT, "data", "vocab.json"))["words"]
    by_w = {e["w"]: e for e in vocab}
    assert "半低因咖啡" in by_w["half caf"]["m"]
    assert "半浓缩" not in by_w["half caf"]["m"]
    assert "店内余额" in by_w["store credit"]["m"]
    assert "结冰" in by_w["freeze"]["m"]
    assert "存款" in by_w["deposit"]["m"] and "押金" in by_w["deposit"]["m"]
    assert "磅" in by_w["fifty pounds"]["m"] and "英镑" in by_w["fifty pounds"]["m"]


def test_no_uk_ipa_in_default_us_mode():
    vocab = _load(os.path.join(ROOT, "data", "vocab.json"))["words"]
    bad = [e["w"] for e in vocab if "əʊ" in e.get("p", "") or "ɒ" in e.get("p", "")]
    assert not bad, f"英式记音残留: {bad[:10]}"


# ---------- AC-WP1-04：小测结构与黄金键 ----------
def test_quiz_structure_all_lessons():
    courses = _load(os.path.join(ROOT, "data", "courses.json"))["courses"]
    total = 0
    for c in courses:
        for l in c["lessons"]:
            assert len(l["quiz"]) == 3, f"{c['id']} L? 题数≠3"
            sents = l["sentences"]
            keys = []
            for item in l["quiz"]:
                assert 0 <= item["answer"] < len(item["options"])
                assert len(set(item["options"])) == len(item["options"])
                assert all(o.strip() for o in item["options"])
                keys.append(item["options"][item["answer"]])
            assert keys[0] in sents, f"{c['id']} Q1 答案不可追溯"
            assert keys[1] in sents, f"{c['id']} Q2 答案不可追溯"
            assert keys[1] != keys[2], f"{c['id']} Q2=Q3 同答案"
            total += 3
    assert total == 324, f"小测总数 {total} ≠ 324"


def test_quiz_rechecks_match_fixture(fx):
    courses = _load(os.path.join(ROOT, "data", "courses.json"))["courses"]
    cw = {c["id"]: c for c in courses}
    for rc in fx["quizRechecks"]:
        l = cw[rc["courseId"]]["lessons"][rc["lessonIdx"]]
        item = l["quiz"][rc["quizIdx"]]
        assert item["options"][item["answer"]] == rc["expectKey"], f"{rc['courseId']} 复核失败"


# ---------- P1-04：发牌顺序 ----------
def test_dealing_order_core_words():
    vocab = _load(os.path.join(ROOT, "data", "vocab.json"))["words"]
    R = {"A1": 0, "A2": 1, "B1": 2, "B2": 3, "C1": 4, "C2": 5}
    order = sorted(vocab, key=lambda e: (int(e.get("freq") or 9),
                                         R.get(str(e.get("cefr", "")).upper(), 3)))
    pos = {e["w"].lower(): i for i, e in enumerate(order)}
    for w in ("weather", "cash", "the", "a"):
        assert pos[w] < 200, f"{w} 发牌位置 {pos[w]+1} 超出前 200"
    assert not any(R.get(str(e.get("cefr", "")).upper(), 3) >= 3 for e in order[:100]), \
        "前 100 发牌含 B2+ 词"


# ---------- fixture 自身完整性 ----------
def test_fixture_integrity(fx):
    ids = [item["id"] for item in fx["forbidden"]]
    assert len(ids) == len(set(ids)), "forbidden id 重复"
    for item in fx["forbidden"]:
        assert os.path.exists(os.path.join(ROOT, item["file"])), f"禁止值指向不存在的 {item['file']}"
    assert fx["coverageBaseline"]["targetSentenceTotal"] == 540
    assert fx["coverageBaseline"]["vocabSlotTotal"] == 709
    assert fx["dealingCheck"]["maxPosition"] == 200