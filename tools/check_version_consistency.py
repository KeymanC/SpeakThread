# -*- coding: utf-8 -*-
"""R10-WP5（§6.4）：轻量发布检查——「当前版本」只有一处且与 version.py 一致。

检查项：
  1. backend/version.py 的 APP_VERSION（唯一来源）存在且格式为 x.y.z；
  2. index.html 关于页版本 chip 为 v<APP_VERSION>；
  3. README.md「当前版本」为 <APP_VERSION>（历史更新日志允许保留旧版本号，
     但 README 头部「当前版本」只能有一处）；
  4. README 目录树不得残留旧版本字面量目录名（如 "SpeakThread 0.7.15/"），
     统一为 SpeakThread-<version>/ 占位写法；
  5. （可选）服务运行时核对 /api/health 的 version——--check-health 时启用，
     服务未启动则跳过（不算失败）。

用法：
  runtime\\python\\python.exe tools\\check_version_consistency.py          # 静态检查
  runtime\\python\\python.exe tools\\check_version_consistency.py --check-health
退出码：0 = 全部通过；1 = 有不一致（逐条打印）。
"""
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_PY = ROOT / "backend" / "version.py"
INDEX_HTML = ROOT / "index.html"
README = ROOT / "README.md"


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def main() -> int:
    errors = []

    m = re.search(r'APP_VERSION = "(\d+\.\d+\.\d+)"', read(VERSION_PY))
    if not m:
        print("FAIL: backend/version.py 缺少 APP_VERSION = \"x.y.z\"")
        return 1
    ver = m.group(1)

    html = read(INDEX_HTML)
    if f"v{ver}" not in html:
        errors.append(f"index.html 关于页版本 chip 不是 v{ver}")

    readme = read(README)
    cur = re.findall(r"当前版本：\*\*([0-9.]+)\*\*", readme)
    if len(cur) == 0:
        errors.append("README 缺少「当前版本：**x.y.z**」")
    elif len(cur) > 1:
        errors.append(f"README「当前版本」出现 {len(cur)} 处（只允许一处）：{cur}")
    elif cur[0] != ver:
        errors.append(f"README 当前版本 {cur[0]} != version.py {ver}")

    # 目录树/说明里的旧版本字面量（历史更新日志标题 "## vX.Y.Z 更新内容" 允许保留）
    stale = [t for t in re.findall(r"SpeakThread[ -](\d+\.\d+\.\d+)/", readme)
             if t != ver]
    if stale:
        errors.append(f"README 目录树残留旧版本字面量：{stale}（应写 SpeakThread-<version>/ 占位）")
    if f'APP_VERSION = "{ver}"' not in readme and 'APP_VERSION' in readme and '0.7.1' in readme:
        # README 里若硬编码了旧版本示例（非当前版本），提示
        hardcoded = [t for t in re.findall(r'APP_VERSION = "(\d+\.\d+\.\d+)"', readme) if t != ver]
        if hardcoded:
            errors.append(f"README 硬编码旧版本示例：{hardcoded}")

    if "--check-health" in sys.argv:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8766/api/health", timeout=2) as r:
                import json
                h = json.loads(r.read().decode("utf-8"))
            if h.get("version") != ver:
                errors.append(f"/api/health version {h.get('version')} != {ver}")
        except OSError:
            print("INFO: 后端未启动，跳过 /api/health 核对")

    if errors:
        for e in errors:
            print("FAIL:", e)
        return 1
    print(f"OK: 版本号 {ver} 一致（version.py / index.html chip / README 当前版本）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
