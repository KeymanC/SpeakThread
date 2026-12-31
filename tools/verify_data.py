# tools/verify_data.py — 教学数据可信度校验（离线，不依赖后端/LLM）
# 校验对象：data/courses.json、data/listening.json、data/vocab.json、data/daily_sentences.json
# 目的：① 结构/字段完整性 ② 与前端场景表（js/pages/chat.js scenes）一致性
#       ③ quiz 答案自洽（正确答案必须在课时句子里）④ 重复/枚举/音标格式等静态检查
# 用法：runtime\python\python.exe tools\verify_data.py   （退出码 0=全部通过）
# 已接入 tools/precommit.ps1，改任何 data/*.json 后必须跑通。
import json
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 控制台 GBK 兜底

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

CATS = {"daily", "work", "travel", "life", "study"}
LEVELS = {"easy", "medium", "hard"}
CEFR = {"A1", "A2", "B1", "B2", "C1", "C2"}
# POS 前缀白名单：与后端释义校验 backend/api/routes_post.py::_MEANING_POS 保持同口径
# （v0.7.12 R5 扩充了 art / aux / det / int / phrase / pl；词库 800 词里有 the/a/an/do/does/did/some/any/many/much/all）
POS_PREFIX = re.compile(r"^(n|v|adj|adv|prep|conj|pron|num|interj|int|phr|phrase|vt|vi|abbr|modal|art|aux|det|pl)\.")

errors = []
warnings = []

def err(file, msg):
    errors.append(f"[{file}] {msg}")

def warn(file, msg):
    warnings.append(f"[{file}] {msg}")

def is_ascii_english(s):
    # 英文句子里不应混入 CJK；允许常见英文标点与撇号
    return not re.search(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]", s)

def has_cjk(s):
    return bool(re.search(r"[\u4e00-\u9fff]", s))

def chat_scenes():
    """从 js/pages/chat.js 解析场景 chip 表（前端与课程数据的唯一对齐口径）。"""
    src = (ROOT / "js" / "pages" / "chat.js").read_text(encoding="utf-8")
    m = re.search(r"export const scenes = \[(.*?)\];", src, re.S)
    if not m:
        err("js/pages/chat.js", "找不到 export const scenes 数组")
        return []
    return re.findall(r"'([^']+)'", m.group(1))

def check_courses():
    f = "courses.json"
    d = json.loads((DATA / f).read_text(encoding="utf-8"))
    scenes = chat_scenes()
    courses = d.get("courses")
    if not isinstance(courses, list) or not courses:
        err(f, "courses 应为非空数组"); return
    ids = [c.get("id") for c in courses]
    if len(ids) != len(set(ids)):
        dup = [i for i in set(ids) if ids.count(i) > 1]
        err(f, f"课程 id 重复：{dup}")
    for c in courses:
        cid = c.get("id", "?")
        for k in ("emoji", "title", "sub", "tag", "tagText", "cat", "scene", "intro", "lessons"):
            if k not in c:
                err(f, f"课程 {cid} 缺字段 {k}")
        if c.get("cat") not in CATS:
            err(f, f"课程 {cid} cat={c.get('cat')!r} 不在枚举 {sorted(CATS)}")
        if c.get("scene") not in scenes:
            err(f, f"课程 {cid} scene={c.get('scene')!r} 不在 chat.js 场景表（课程→场景匹配会失效）")
        lessons = c.get("lessons")
        if not isinstance(lessons, list) or not lessons:
            err(f, f"课程 {cid} lessons 应为非空数组"); continue
        for i, l in enumerate(lessons, 1):
            tag = f"课程 {cid} Lesson {i}"
            for k in ("title", "mins", "goal", "sentences", "words", "script", "quiz"):
                if k not in l:
                    err(f, f"{tag} 缺字段 {k}")
            if not (isinstance(l.get("mins"), int) and 0 < l["mins"] <= 120):
                err(f, f"{tag} mins={l.get('mins')!r} 应为 1~120 的整数")
            sents = l.get("sentences") or []
            if not sents or any(not isinstance(s, str) or not s.strip() for s in sents):
                err(f, f"{tag} sentences 应为非空句子数组")
            if len(set(s.lower() for s in sents)) != len(sents):
                warn(f, f"{tag} 句子有重复")
            words = l.get("words") or []
            if len(set(w.lower() for w in words)) != len(words):
                warn(f, f"{tag} 生词有重复")
            script = l.get("script") or ""
            if script.count("\n") + 1 < 4:
                warn(f, f"{tag} 情景对话不足 4 轮")
            # 对话行格式抽查：每行应为「说话人: 内容」
            bad_lines = [ln.strip() for ln in script.splitlines()
                         if ln.strip() and not re.match(r"^[A-Za-z][\w .'-]*:\s+\S", ln.strip())]
            if bad_lines:
                warn(f, f"{tag} 对话行格式异常：{bad_lines[:2]}")
            quiz = l.get("quiz") or []
            if len(quiz) < 3:
                err(f, f"{tag} 小测不足 3 题")
            for qi, q in enumerate(quiz, 1):
                for k in ("q", "options", "answer"):
                    if k not in q:
                        err(f, f"{tag} quiz{qi} 缺字段 {k}")
                opts = q.get("options") or []
                if len(opts) < 3 or len(set(opts)) != len(opts):
                    err(f, f"{tag} quiz{qi} 选项应 ≥3 且不重复（实际 {len(opts)} 个）")
                a = q.get("answer")
                if not (isinstance(a, int) and 0 <= a < len(opts)):
                    err(f, f"{tag} quiz{qi} answer={a!r} 越界（选项共 {len(opts)} 个）")
                # 「目标句型」类小测：正确答案必须出现在本课 sentences 里（数据自洽）
                if "目标句型" in q.get("q", ""):
                    correct = opts[a] if isinstance(a, int) and 0 <= a < len(opts) else None
                    if correct and correct not in sents:
                        err(f, f"{tag} quiz{qi} 声称的目标句型不在本课 sentences 里：{correct!r}")
                # 干扰项不应也是「正确」句型（避免出题歧义）
                for oi, o in enumerate(opts):
                    if oi != a and "目标句型" in q.get("q", "") and o in sents:
                        warn(f, f"{tag} quiz{qi} 干扰项也出现在本课句子里，可能产生歧义：{o!r}")

def check_listening():
    f = "listening.json"
    d = json.loads((DATA / f).read_text(encoding="utf-8"))
    scenes = chat_scenes()
    items = d.get("items")
    if not isinstance(items, list) or not items:
        err(f, "items 应为非空数组"); return
    ids = [it.get("id") for it in items]
    if len(ids) != len(set(ids)):
        dup = sorted({i for i in ids if ids.count(i) > 1})
        err(f, f"题目 id 重复：{dup}")
    seen_en = {}
    for it in items:
        iid = it.get("id", "?")
        for k in ("cat", "level", "scene", "en", "zh", "tip"):
            if k not in it:
                err(f, f"题目 {iid} 缺字段 {k}")
        if it.get("cat") not in CATS:
            err(f, f"题目 {iid} cat={it.get('cat')!r} 不在枚举")
        if it.get("level") not in LEVELS:
            err(f, f"题目 {iid} level={it.get('level')!r} 不在 {sorted(LEVELS)}")
        if it.get("scene") not in scenes:
            err(f, f"题目 {iid} scene={it.get('scene')!r} 不在 chat.js 场景表")
        en = it.get("en") or ""
        if not en.strip():
            err(f, f"题目 {iid} en 为空")
        elif not is_ascii_english(en):
            err(f, f"题目 {iid} en 混入 CJK/全角标点：{en!r}")
        if en.strip().lower() in seen_en:
            err(f, f"题目 {iid} 英文句与 {seen_en[en.strip().lower()]} 重复：{en!r}")
        else:
            seen_en[en.strip().lower()] = iid
        if not has_cjk(it.get("zh") or ""):
            err(f, f"题目 {iid} zh 应为中文对照")
        if not (it.get("tip") or "").strip():
            err(f, f"题目 {iid} tip 为空")

def check_vocab():
    f = "vocab.json"
    d = json.loads((DATA / f).read_text(encoding="utf-8"))
    words = d.get("words")
    if not isinstance(words, list) or not words:
        err(f, "words 应为非空数组"); return
    seen = {}
    for it in words:
        w = it.get("w") or "?"
        if w.lower() in seen:
            err(f, f"单词 {w!r} 与 {seen[w.lower()]} 重复收录")
        else:
            seen[w.lower()] = w
        p = it.get("p") or ""
        if not re.match(r"^/.+/$", p):
            err(f, f"单词 {w!r} 音标格式异常：{p!r}（应为 /…/）")
        m_def = it.get("m") or ""
        # 单词词条必须有词性前缀；短语词条（含空格/连字符，或标注「短语/口语」）豁免
        is_phrase = (" " in w) or ("-" in w) or ("短语" in m_def) or ("口语" in m_def)
        if not is_phrase and not POS_PREFIX.match(m_def):
            err(f, f"单词 {w!r} 释义缺词性前缀：{m_def!r}")
        e = it.get("e") or ""
        if not e.strip():
            err(f, f"单词 {w!r} 例句为空")
        elif not is_ascii_english(e):
            err(f, f"单词 {w!r} 例句混入 CJK：{e!r}")
        else:
            # 归一化比对：任一词元的词干（≥2 字符）出现在例句中即算包含（容忍词形变化/连字符拆分）
            raw = re.sub(r"[^a-z0-9]+", " ", e.lower())
            tokens = re.findall(r"[a-z0-9]+", w.lower())
            hit = any(t[:n] in raw for t in tokens for n in range(min(len(t), 6), 1, -1))
            if not hit:
                alt = re.sub(r"[^a-z0-9]+", " ", w.lower()).strip()  # 如 Q&A → "q a"
                hit = bool(alt) and alt in raw
            if not hit:
                warn(f, f"单词 {w!r} 例句未包含该词：{e!r}")
        if it.get("cat") not in CATS:
            err(f, f"单词 {w!r} cat={it.get('cat')!r} 不在枚举")
        if it.get("cefr") and it["cefr"] not in CEFR:
            err(f, f"单词 {w!r} cefr={it['cefr']!r} 不在 {sorted(CEFR)}")
        if not (isinstance(it.get("freq"), int) and it["freq"] >= 1):
            err(f, f"单词 {w!r} freq={it.get('freq')!r} 应为 ≥1 的整数")

def check_daily():
    f = "daily_sentences.json"
    d = json.loads((DATA / f).read_text(encoding="utf-8"))
    if not isinstance(d.get("schemaVersion"), int):
        err(f, "缺 schemaVersion（整数）")
    sents = d.get("sentences")
    if not isinstance(sents, list) or not sents:
        err(f, "sentences 应为非空数组"); return
    for i, s in enumerate(sents, 1):
        for k in ("scene", "en", "zh", "tip"):
            if not (s.get(k) or "").strip():
                err(f, f"第 {i} 句缺/空字段 {k}")
        en = s.get("en") or ""
        if en and not is_ascii_english(en):
            err(f, f"第 {i} 句 en 混入 CJK：{en!r}")

def main():
    check_courses()
    check_listening()
    check_vocab()
    check_daily()
    print(f"数据校验：errors={len(errors)} warnings={len(warnings)}")
    for e in errors[:40]:
        print("  ERROR " + e)
    for w in warnings[:20]:
        print("  warn  " + w)
    if errors:
        print("verify_data：FAIL ❌")
        return 1
    print("verify_data：全部通过 ✅")
    return 0

if __name__ == "__main__":
    sys.exit(main())