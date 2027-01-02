#!/usr/bin/env python3
"""claim_audit.py — 发布声明台账审计（v0.7.20，审计 E1/E2/A8 落地）。

规矩（见 RELEASE_CLAIMS.md）：
  1. README 的「更新」条目（v0.7.20 起的版本节）必须与 RELEASE_CLAIMS.md 台账
     对应版本小节逐条对应（条数一致）。
  2. 台账里所有 verified 条目至少带一份测试证据（文件路径::名称），
     且证据文件真实存在、其中能找到该测试名/断言说明。
  3. pending 条目不校验证据，但必须写明去向（含「排入 v0.7.x」或「无独立证据」说明）。

退出码：0 = 通过；1 = 有违规（发布门禁 4.9 节要求 0）。
用法：python tools/claim_audit.py [--json]
仅依赖标准库。
"""
import json
import re
import sys
from pathlib import Path

# Windows 控制台默认 GBK，避免中文/符号输出崩（统一 UTF-8 输出）
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        pass

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
CLAIMS = ROOT / "RELEASE_CLAIMS.md"

# ---------- 读 README 更新条目 ----------
def read_readme_claims():
    """返回 {版本号: [条目正文, ...]}，只取「## vX.Y.Z」小节里的编号列表条目。"""
    text = README.read_text(encoding="utf-8")
    out = {}
    cur = None
    # README 版本节形如：## v0.7.20（…）
    ver_re = re.compile(r"^##\s+v(\d+\.\d+\.\d+)")
    # 列表条目：「- 正文」或「1. 正文」都算一条更新声明
    item_re = re.compile(r"^\s*(?:[-*]|\d+[\.、])\s+(.*)$")
    for line in text.splitlines():
        m = ver_re.match(line)
        if m:
            cur = m.group(1)
            out.setdefault(cur, [])
            continue
        if cur is not None:
            m2 = item_re.match(line)
            if m2:
                out[cur].append(m2.group(1).strip())
            elif line.startswith("#"):  # 下一个非列表标题，结束当前版本节
                cur = None
    return out

# ---------- 读台账 ----------
def read_claims():
    """返回 {版本号: [(序号, 声明, 状态, 证据串), ...]}。"""
    text = CLAIMS.read_text(encoding="utf-8")
    out = {}
    cur = None
    ver_re = re.compile(r"^##\s+v(\d+\.\d+\.\d+)")
    # 表格行：| 1 | 声明 | 状态 | 证据 |
    row_re = re.compile(r"^\|\s*(\d+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*$")
    for line in text.splitlines():
        m = ver_re.match(line)
        if m:
            cur = m.group(1)
            out.setdefault(cur, [])
            continue
        if cur is not None and line.startswith("|"):
            m2 = row_re.match(line)
            if m2 and m2.group(1).isdigit():
                out[cur].append((int(m2.group(1)), m2.group(2), m2.group(3), m2.group(4)))
            elif line.startswith("|") and ("---" in line or "#" in line):
                continue  # 表头/分隔行
    return out

# ---------- 证据校验 ----------
def check_evidence(evidence: str):
    """证据串形如 'tests/test_x.py::test_name'，可多份（；分隔）。
    返回 (ok: bool, reasons: list[str])。"""
    if not evidence.strip():
        return False, ["证据为空"]
    parts = [p.strip() for p in re.split(r"[；;]", evidence) if p.strip()]
    if not parts:
        return False, ["证据为空"]
    for part in parts:
        if "::" not in part:
            return False, [f"证据缺少 '::' 定界：{part}"]
        fpath, name = part.split("::", 1)
        fpath = fpath.strip()
        name = name.strip()
        target = ROOT / fpath
        if not target.exists():
            return False, [f"证据文件不存在：{fpath}"]
        try:
            content = target.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return False, [f"证据文件读取失败：{e}"]
        if name not in content:
            return False, [f"证据文件 {fpath} 中找不到「{name}」"]
    return True, []

# ---------- 主流程 ----------
def audit(verbose: bool = True):
    problems = []
    readme = read_readme_claims()
    claims = read_claims()
    # 台账必须覆盖 README 中所有出现过的版本节（v0.7.19 起）
    def parse_ver(v):
        return tuple(int(x) for x in v.split("."))
    covered = {v for v in readme if parse_ver(v) >= (0, 7, 19)}
    for v in sorted(covered, key=parse_ver):
        if v not in claims:
            problems.append(f"README 版本 {v} 在 RELEASE_CLAIMS.md 中没有台账小节")
            continue
        rows = claims[v]
        n_readme = len(readme.get(v, []))
        if len(rows) != n_readme:
            problems.append(
                f"v{v}：README 条目 {n_readme} 条，台账 {len(rows)} 条，数量不一致"
            )
        for idx, claim_text, status, ev in rows:
            if status not in ("verified", "pending"):
                problems.append(f"v{v} #{idx}：非法状态「{status}」")
                continue
            if status == "verified":
                ok, reasons = check_evidence(ev)
                if not ok:
                    problems.extend(f"v{v} #{idx}（{claim_text[:30]}…）：{r}" for r in reasons)
            else:
                # pending 必须写明去向或说明
                if not ev.strip():
                    problems.append(f"v{v} #{idx}：pending 条目证据栏为空（应写明去向）")
    if verbose:
        for p in problems:
            print("  ✗", p)
        if not problems:
            print("  ✓ 台账与 README 条目对应；verified 证据全部通过")
    return problems

def main(argv):
    as_json = "--json" in argv
    problems = audit(verbose=not as_json)
    if as_json:
        print(json.dumps({"ok": not problems, "problems": problems}, ensure_ascii=False))
    return 1 if problems else 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))