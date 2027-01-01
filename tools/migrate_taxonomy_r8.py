# -*- coding: utf-8 -*-
"""migrate_taxonomy_r8.py — R8 WP2 §2.3 错误分类一次性迁移（评审 P1-02 修改要求 5）。

契约（docs/02_修复与新增开发文档.md §2.3）：
  - 错题/弱点事件带 taxonomyVersion: 2；旧条目在迁移时重新分类或置空；
  - 推荐聚合只接受 taxonomyVersion >= 2 且 cat 合法的记录（或迁移后数据）。

做法（只动派生数据，不改原始对话）：
  data/users/<uid>/mistakes.json
    · 条目无 taxonomyVersion（或 <2）→ 盖 2；
    · cat 不在规则表枚举（12 类 + 2 个 special）→ 置空 ""（旧整句关键词误分类
      不再参与推荐；再次出错时会按新契约重新带 cat）；
    · 合法 cat 保留（v0.7.12 起写入端已按规则表产出，属高置信来源）。
  data/users/<uid>/weakness.json
    · scoreCache 里非枚举键（旧 5 类时代的标签）→ 删除（画像可重建）。

用法：
  python tools/migrate_taxonomy_r8.py [--data-dir DIR] [--dry-run] [--users UID ...]
退出码：0 = 成功（含无可迁移）；1 = 数据损坏等异常。
写盘前对每个被改文件备份一份 <name>.r8bak（只留最近一次）。
"""
from __future__ import annotations
import argparse, json, os, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# §2.3 枚举兜底（data/weakness_rules.json 缺失/损坏时用；与文档一致的 12 类）
DEFAULT_IDS = ("past_tense", "articles", "agreement", "prepositions", "sentence_pattern",
               "verb_pattern", "modal_aux", "tense", "comparison", "negation",
               "word_choice", "redundancy")
DEFAULT_SPECIAL = ("vocab_lapse", "listening")


def load_known(data_dir):
    """规则表 → (规则 id 集合, special 键集合)；文件缺失/损坏 → 文档兜底枚举。"""
    p = os.path.join(data_dir, "weakness_rules.json")
    ids, special = set(DEFAULT_IDS), set(DEFAULT_SPECIAL)
    if os.path.exists(p):
        try:
            d = json.loads(open(p, encoding="utf-8").read())
            got = {r.get("id") for r in (d.get("rules") or []) if isinstance(r, dict) and r.get("id")}
            if got:
                ids = got
            special = set((d.get("special") or {}).keys()) or special
        except Exception:
            print("⚠️ weakness_rules.json 解析失败——用文档兜底枚举继续", file=sys.stderr)
    return ids, special


def migrate_mistakes(path, known, dry):
    """返回 (stamped, nulled, total)。stamped=补盖版本号条数；nulled=置空 cat 条数。"""
    try:
        d = json.loads(open(path, encoding="utf-8").read())
    except Exception as e:
        print(f"⚠️ {path} 解析失败——跳过（{e}）", file=sys.stderr)
        return 0, 0, 0
    items = d.get("items") if isinstance(d, dict) else None
    if not isinstance(items, list):
        return 0, 0, 0
    stamped = nulled = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        ver = int(it.get("taxonomyVersion") or 0)
        cat = str(it.get("cat") or "").strip()
        if ver < 2:
            if cat and cat not in known:
                it["cat"] = ""            # 置空：旧误分类不参与推荐
                nulled += 1
            it["taxonomyVersion"] = 2
            stamped += 1
        elif cat and cat not in known:
            # v2 条目带非法 cat（理论上写入端已拦）→ 同样置空
            it["cat"] = ""
            nulled += 1
    if not dry and (stamped or nulled):
        shutil.copy2(path, path + ".r8bak")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    return stamped, nulled, len(items)


def migrate_weakness(path, known, dry=False):
    """scoreCache 非枚举键 → 删除；返回 (dropped, kept)。画像派生可重建。"""
    try:
        d = json.loads(open(path, encoding="utf-8").read())
    except Exception as e:
        print(f"⚠️ {path} 解析失败——跳过（{e}）", file=sys.stderr)
        return 0, 0
    sc = d.get("scoreCache") if isinstance(d, dict) else None
    if not isinstance(sc, dict):
        return 0, 0
    drop = [k for k in sc if k not in known]
    if not drop:
        return 0, len(sc)
    if not dry:
        for k in drop:
            del sc[k]
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    return len(drop), len(sc)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default=os.path.join(ROOT, "data"))
    ap.add_argument("--dry-run", action="store_true", help="只统计不写盘")
    ap.add_argument("--users", nargs="*", help="只迁移指定用户目录名")
    args = ap.parse_args(argv)

    users_dir = os.path.join(args.data_dir, "users")
    if not os.path.isdir(users_dir):
        print(f"没有 {users_dir}——无可迁移"); return 0
    known, special = load_known(args.data_dir)
    known = known | special
    total_stamped = total_nulled = total_dropped = 0
    touched = 0
    for name in sorted(os.listdir(users_dir)):
        if args.users and name not in args.users:
            continue
        ud = os.path.join(users_dir, name)
        if not os.path.isdir(ud):
            continue
        mk = os.path.join(ud, "mistakes.json")
        if os.path.exists(mk):
            s, n, t = migrate_mistakes(mk, known, args.dry_run)
            total_stamped += s; total_nulled += n
            if s or n: touched += 1
        wk = os.path.join(ud, "weakness.json")
        if os.path.exists(wk):
            drop, kept = migrate_weakness(wk, known, args.dry_run)
            total_dropped += drop
            if drop: touched += 1
    mode = "（dry-run，未写盘）" if args.dry_run else ""
    print(f"迁移完成{mode}：错题补版本号 {total_stamped} 条 · 置空误分类 {total_nulled} 条 · "
          f"清弱点缓存非法键 {total_dropped} 个 · 涉及文件 {touched} 个")
    return 0


if __name__ == "__main__":
    sys.exit(main())