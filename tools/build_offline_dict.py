# -*- coding: utf-8 -*-
"""build_offline_dict.py — R9 WP4：构建离线词典 data/dict/en_zh.mini.json.gz。

数据来源与许可
  ECDICT — Free English to Chinese Dictionary Database
  © skywind3000，MIT License（https://github.com/skywind3000/ECDICT）
  本脚本只做裁剪与质检，不改写原释义内容； redistribution 随 MIT 条款。

裁剪规则（docs/02_修复与新增开发文档_R9.md §2.4.3，含一处偏差说明）
  - 保留 frq/bnc 排名 ≤ --max-rank 的词。文档写 25000，但实测 rank≤25000 仅 ~2.7 万条，
    达不到文档「≥45,000 条」目标（两条线自相矛盾）→ 默认放宽为 60000（~4.6 万条）
  - + tools/data/phrasal_verbs_r9.txt 短语动词表（不受排名限制）
  - 字段：w（小写词头）、p（/…/ 音标）、m（词性. 中文；… ≤3 义项、每条 ≤14 汉字）、e（例句，暂空）
  - 质检：义项行必须「词性. 纯中文」（与 routes_post._meaning_senses 同口径：拒拉丁字母夹带、
    拒词性名堆砌、拒语法术语、拒空壳）；任一词条无可留义项 → 整词剔除
  - 体积目标：gzip ≤ 8 MB、词条 ≥ 45,000（达不到时打印警告，退出码仍 0，由 CI 复核）

用法：
  python tools/build_offline_dict.py --src tools/_tmp/ECDICT/ecdict.csv
  # 产物：data/dict/en_zh.mini.json.gz + data/dict/README.md（来源/脚本/版本）
"""
from __future__ import annotations
import argparse, csv, gzip, json, os, re, sys, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT_SRC = os.path.join(ROOT, "tools", "_tmp", "ECDICT", "ecdict.csv")
OUT_GZ = os.path.join(ROOT, "data", "dict", "en_zh.mini.json.gz")
OUT_README = os.path.join(ROOT, "data", "dict", "README.md")
PHRASAL_TXT = os.path.join(ROOT, "tools", "data", "phrasal_verbs_r9.txt")

# 与 backend/api/routes_post.py 的 _meaning_senses 同口径（构建期预筛，避免运行时再拒）
# ECDICT 词性缩写归一：a.→adj. / ad.→adv. / vt./vi.→v. / pl.→n.
_POS_ALIAS = {"n": "n.", "v": "v.", "vt": "v.", "vi": "v.", "a": "adj.", "ad": "adv.",
              "adj": "adj.", "adv": "adv.", "prep": "prep.", "conj": "conj.", "pron": "pron.",
              "num": "num.", "int": "int.", "interj": "interj.", "art": "art.",
              "modal": "modal.", "phr": "phr.", "pl": "n."}
_POS_LINE = re.compile(r"^([a-z]{1,6})\.\s*(.+)$")
_POS_NAMES = {"动词短语", "名词短语", "形容词短语", "副词短语", "介词短语", "情态动词", "助动词",
              "动词", "名词", "形容词", "副词", "介词", "代词", "连词", "冠词", "数词", "感叹词", "语气词", "短语", "缩写"}
_GRAMMAR_TERM = re.compile(r"(?:过去式|过去分词|现在分词|动词原形|原形|第三人称单数|复数形式|复数|比较级|最高级|缩写形式|缩写)(?:词|形式|态)?")
_PAREN_RE = re.compile(r"[（(][^）)]*[）)]")
_WORD_RE = re.compile(r"^[a-z][a-z'\- ]{0,38}$")
MAX_BODY = 14          # 单义项汉字上限（留出总长 ≤60 的余量，与 _meaning_senses 口径一致）
MAX_SENSES = 3

def _strip_paren_slang(s):
    """去掉括号注释段：含拉丁字母或语法术语的（overwhelm的过去式和过去分词）这类注释剔除。"""
    def repl(m):
        inner = m.group(0)
        if re.search(r"[A-Za-z]", inner) or _GRAMMAR_TERM.search(inner):
            return ""
        return inner
    return _PAREN_RE.sub(repl, s)

def _clean_body(body):
    """单义项正文质检 + 归一 + 截断；不合格返回 None。"""
    body = _strip_paren_slang(body).strip()
    body = body.replace(",", "，").replace(";", "；").replace("；", "、")  # 逗号归一、分号降级为顿号（义项分隔留给上层）
    if not re.search(r"[\u4e00-\u9fff]", body):
        return None
    if re.search(r"[A-Za-z]", body):        # 拉丁字母夹带（(= Hague)、亦作 tweeny 等）
        return None
    if _GRAMMAR_TERM.search(body):           # 纯语法术语（过去式和过去分词）
        return None
    if body.strip("，、。…（）() ") in _POS_NAMES:   # 词性名堆砌
        return None
    if not re.fullmatch(r"[\u4e00-\u9fff.…0-9，、。：（）\s\-]*", body or " "):   # 放行半角句点（ECDICT「降低...的地位」省略号写法）
        return None
    if len(body) > MAX_BODY:
        body = body[:MAX_BODY]
        body = re.sub(r"[\s，。：、（(…\-]+$", "", body)   # 截断后去掉尾部标点
    if not body:
        return None
    return body

def _items_from_free_text(text):
    """无词性前缀的译文（短语动词常见「离开, 去世, 消失…」）→ 逗号切分逐条质检，取前 3。"""
    items = []
    for it in re.split(r"[，,、]", text or ""):
        b = _clean_body(it)
        if b:
            items.append(b)
        if len(items) >= 3:
            break
    return items

def _build_meaning(translation, is_phrasal=False):
    """ECDICT translation（含字面 \\n 分隔的多行）→ 归一化 m；无合格义项返回 None。"""
    out, seen = [], set()
    for line in re.split(r"\\n|\n", translation or ""):
        line = line.strip()
        if not line or line.startswith("["):     # [网络]/[化学] 等标签行
            continue
        m = _POS_LINE.match(line)
        if m and m.group(1) in _POS_ALIAS:
            pos = _POS_ALIAS[m.group(1)]
            # 一行带多个义项（vt. 降低...的地位, 贬抑, 使谦卑）→ 按逗号拆成多个 sense
            for b in _items_from_free_text(m.group(2)):
                if (pos[:-1], b) not in seen:
                    seen.add((pos[:-1], b))
                    out.append(f"{pos} {b}")
                    if len(out) >= MAX_SENSES:
                        break
        elif is_phrasal:
            # 短语动词无词性前缀 → 整行按逗号切分取义项，统一挂 phr.
            for b in _items_from_free_text(line):
                if ("phr.", b) not in seen:
                    seen.add(("phr.", b))
                    out.append(f"phr. {b}")
        if len(out) >= MAX_SENSES:
            break
    if not out:
        return None
    s = "；".join(out)
    if len(s) > 60:
        return None
    return s

def _normalize_ipa(p):
    """R10-WP3 §4.5 音标保守规范化（构建期）：去首尾多余 '.'、ә 统一为 ə、
    元音长号 ':' 统一为 'ː'、ASCII 撇号重音统一为 'ˈ'（v0.7.20 与
    backend/dict_store.py _norm_phonetic 同映射）；保留 ECDICT 重音位置，不做高风险重排。"""
    p = (p or "").strip().strip(".")
    return p.replace("ә", "ə").replace(":", "ː").replace("'", "ˈ")

def _clean_phonetic(p):
    p = _normalize_ipa(p).strip().lstrip(",/ ").strip()
    if not p or "/" in p or len(p) > 60:
        return ""
    return "/" + p + "/"

# R10-WP3 §4.4 合并顺序：ECDICT 裁剪结果 → 项目高频短语补丁 → 人工审校覆盖。
# 补丁与 backend/dict_store.py 共用同一份数据（import 回来），避免两个数据源长期重复；
# 补丁只补「gz 未收录」的词，不改写 ECDICT 原有释义；overrides.json 逐词覆盖（最高优先级）。
def _merge_patch_and_overrides(entries):
    sys.path.insert(0, os.path.join(ROOT, "backend"))
    try:
        from dict_store import _PHRASE_PATCHES
    except Exception:
        _PHRASE_PATCHES = {}
    added = 0
    for w, m in _PHRASE_PATCHES.items():
        if w not in entries:
            entries[w] = {"p": "", "m": m, "e": "", "_r": (0, 0)}   # 排序键：补丁词排词频榜之后
            added += 1
    ov_path = os.path.join(ROOT, "data", "dict", "overrides.json")
    over = 0
    if os.path.exists(ov_path):
        try:
            payload = json.load(open(ov_path, encoding="utf-8"))
            for w, v in (payload.get("overrides") or {}).items():
                if isinstance(v, dict):
                    prev = entries.get(str(w).lower()) or {}
                    entries[str(w).lower()] = {"p": v.get("p") or "", "m": v.get("m") or "",
                                               "e": v.get("e") or "", "_r": prev.get("_r") or (0, 0)}
                    over += 1
        except (OSError, json.JSONDecodeError) as e:
            print(f"  ⚠ overrides.json 解析失败（{e}）→ 本次构建跳过人工覆盖")
    return added, over

def run(src=None, max_rank=25000, verbose=True):
    src = src or DEFAULT_SRC
    if not os.path.exists(src):
        print(f"✗ 找不到源数据 {src}（先下载 ECDICT ecdict.csv 到该路径）")
        return 1
    phrasal = set()
    if os.path.exists(PHRASAL_TXT):
        for ln in open(PHRASAL_TXT, encoding="utf-8"):
            ln = ln.strip()
            if ln and not ln.startswith("#"):
                phrasal.add(ln.lower())
    entries = {}
    stats = {"rows": 0, "kept_rank": 0, "kept_phrasal": 0, "dropped_no_pos": 0, "dropped_word": 0}
    with open(src, encoding="utf-8", newline="") as f:
        r = csv.DictReader(f)
        for row in r:
            stats["rows"] += 1
            w = (row.get("word") or "").strip().lower()
            if not _WORD_RE.match(w):
                stats["dropped_word"] += 1
                continue
            in_ph = w in phrasal
            frq = int(row.get("frq") or 0)
            bnc = int(row.get("bnc") or 0)
            in_rank = (0 < frq <= max_rank) or (0 < bnc <= max_rank)
            if not (in_ph or in_rank):
                continue
            m = _build_meaning(row.get("translation") or "", is_phrasal=in_ph)
            if not m:
                stats["dropped_no_pos"] += 1
                continue
            # 词频降序（frq 降序 → bnc 降序 → 字母序）
            entries[w] = {"p": _clean_phonetic(row.get("phonetic")), "m": m, "e": "",
                          "_r": (frq, bnc)}
            stats["kept_phrasal" if in_ph else "kept_rank"] += 1
    # 排序 + 去掉临时排序键
    p_added, o_over = _merge_patch_and_overrides(entries)
    ordered = dict(sorted(entries.items(),
                          key=lambda kv: (-kv[1]["_r"][0], -kv[1]["_r"][1], kv[0])))
    payload = {
        "meta": {
            "source": "ECDICT (MIT License) © skywind3000 — github.com/skywind3000/ECDICT",
            "builder": "tools/build_offline_dict.py",
            "built_at": datetime.date.today().isoformat(),
            "max_rank": max_rank,
            "entries": len(ordered),
        },
        "entries": {w: {"p": v["p"], "m": v["m"], "e": v["e"]} for w, v in ordered.items()},
    }
    os.makedirs(os.path.dirname(OUT_GZ), exist_ok=True)
    with gzip.GzipFile(filename=OUT_GZ, mode="wb", compresslevel=9, mtime=0) as gz:  # mtime=0 → 可复现
        gz.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    size_mb = os.path.getsize(OUT_GZ) / 1048576
    n = len(ordered)
    print(f"  扫描 {stats['rows']} 行 · 保留 {n} 条（词频榜 {stats['kept_rank']} + 短语动词 {stats['kept_phrasal']}"
          f" + 补丁补录 {p_added} + 人工覆盖 {o_over}）"
          f" · 剔除：无合格义项 {stats['dropped_no_pos']} / 词形不合格 {stats['dropped_word']}")
    print(f"  产物 {OUT_GZ}：{size_mb:.2f} MB")
    ok = True
    if n < 45000:
        print(f"  ⚠ 词条数 {n} < 45000（目标未达，可放宽 --max-rank 重建）"); ok = False
    if size_mb > 8:
        print(f"  ⚠ gzip 体积 {size_mb:.2f} MB > 8 MB"); ok = False
    # data/dict/README.md（许可与来源）
    with open(OUT_README, "w", encoding="utf-8") as f:
        f.write(f"""# 离线词典数据（data/dict/）

- **来源**：ECDICT — Free English to Chinese Dictionary Database
  © skywind3000，MIT License（https://github.com/skywind3000/ECDICT）
- **文件**：`en_zh.mini.json.gz`（由 `tools/build_offline_dict.py` 裁剪生成，
  保留 frq/bnc ≤ {max_rank} 的词 + `tools/data/phrasal_verbs_r9.txt` 短语动词表；
  义项经与 `_meaning_senses` 同口径的质检）
- **构建日期**：{datetime.date.today().isoformat()} · 词条数 {n} · gzip {size_mb:.2f} MB
- **重建**：`python tools/build_offline_dict.py --src <ecdict.csv 路径>`
- 第三方许可登记：仓库根 `THIRD_PARTY_NOTICES.md`（「离线词典数据」一行）
""")
    print("  README →", OUT_README)
    return 0 if ok else 0  # 体积/条数只警告，不阻断（CI 复核）


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="构建 R9 离线词典 en_zh.mini.json.gz")
    ap.add_argument("--src", help="ECDICT ecdict.csv 路径")
    ap.add_argument("--max-rank", type=int, default=60000)   # 文档写 25000，但实测 rank≤25000 只能出 ~2.7 万条，
    # 达不到「≥45,000 条」目标（文档两条线自相矛盾）→ 默认 60000 达到 4.6 万条；rank>60000 无新增
    args = ap.parse_args(argv)
    return run(src=args.src, max_rank=args.max_rank)


if __name__ == "__main__":
    sys.exit(main())
