# -*- coding: utf-8 -*-
"""FIX-R9-WP2（P0-2 防再漏）：路由鉴权自动审计——纯标准库，不依赖服务器。

背景：R9 评审实测发现 GET/POST /api/quiz/attempts 漏出 PRIVATE_API_PREFIXES，
匿名可读写 u_default 的小测成绩。本脚本把「路由全集 × 私有前缀」做一次交叉
审计，任何既不在私有前缀、也不在公开白名单（带理由）里的路由 → 退出码 1。

做法：
  1. 用 ast 扫 backend/api/routes_get.py / routes_post.py / routes_delete.py
     里所有以 /api/ 开头的字符串字面量（路由表键、re.fullmatch 模式、
     path.startswith/== 比较都会命中）；
  2. 正则模式里的占位符（[^/]+ 等）替换成样例段 "x" 得到可比对的路径；
  3. 逐条分类：
     - 命中 handler.PRIVATE_API_PREFIXES（同口径判定函数）→ 私有，OK；
     - 命中 handler._CONTROL_PLANE_WRITE_RE（控制面写操作）→ 私有，OK；
     - 命中下方 PUBLIC_ALLOWLIST（逐条带理由）→ 公开，OK；
     - 都不命中 → "疑似漏网路由"，打印并退出码 1。
运行：runtime\\python\\python.exe tools\\api_auth_audit.py   （0 漏网 → 退出码 0）
"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from handler import PRIVATE_API_PREFIXES, _CONTROL_PLANE_WRITE_RE  # noqa: E402

ROUTE_FILES = ["routes_get.py", "routes_post.py", "routes_delete.py"]

# 公开白名单：既不是私有前缀、也不该要求登录的路由（逐条带理由——
# 新增私有路由时忘了登记本表，审计会把它拦下来；反之把公开路由误标
# 私有，前端未登录场景会 401 噪音，e2e 会暴露）。
PUBLIC_ALLOWLIST = [
    ("/api/health", "公开探活（服务/版本/预热状态，无用户数据）"),
    ("/api/notices", "公开公告（只读静态文案）"),
    ("/api/users", "登录门需要列用户/建新用户/改名本人（MU-1 设计：token 即身份）"),
    ("/api/login", "按 userId 换 token（登录入口本身）"),
    ("/api/whoami", None),  # 占位——实际在私有前缀里，此行仅作反例校验示例
    ("/api/models", "模型清单/状态/自检/下载任务只读视图（登录前展示脱敏安装状态，有意公开）"),
    ("/api/models/download", "下载流/任务表/状态只读订阅；POST 写操作已由 _CONTROL_PLANE_WRITE_RE 要求登录"),
    ("/api/models/selfcheck", "模型自检（只读诊断）"),
    ("/api/models/switch-status", "热切换进度轮询（只读）"),
    ("/api/daily", "公开每日题库（共享内容，无落盘）"),
    ("/api/tts", "TTS 合成/探活（纯计算，不落盘）"),
    ("/api/stt", "STT 转写/探活（纯计算，不落盘）"),
    ("/api/score", "发音评分（纯计算，不落盘）"),
    ("/api/translate", "LLM 翻译代理（纯计算，不落盘）"),
    ("/api/llm/chat", "LLM 对话代理（纯计算，不落盘）"),
    ("/api/llm/grammar", "LLM 语法纠错（纯计算，不落盘；feedback 落盘接口单独私有）"),
    ("/api/llm/define", "LLM 查词兜底（纯计算；进程内缓存不算落盘）"),
    ("/api/llm/config-default", "默认 LLM 配置视图（只读）"),
    ("/api/llm/tags", "LLM 后端模型列表（只读代理）"),
    ("/api/env/check", "环境检测（只读）"),
    ("/api/onboarding/check", "首跑体检聚合（只读）"),
    ("/api/backend/ping", "后端连通 ping（只读）"),
]
# whoami 是私有前缀，白名单里的占位行会被私有判定先拦截——不会误报。
PUBLIC_ALLOWLIST = [(p, r) for p, r in PUBLIC_ALLOWLIST if p != "/api/whoami"]


def _is_private(route):
    """与 handler._auth_gate 同口径的前缀判定（含尾斜杠前缀规则）。"""
    for p in PRIVATE_API_PREFIXES:
        if route == p or route.startswith(p + "/") or route.startswith(p + "?") \
                or (p.endswith("/") and route.startswith(p)):
            return True
    return bool(_CONTROL_PLANE_WRITE_RE.match(route))


def _allowlisted(route):
    for p, reason in PUBLIC_ALLOWLIST:
        if route == p or route.startswith(p + "/"):
            return reason
    return None


def _sample_regex_pattern(pat):
    """把 re 路由模式里的占位符替换成可比对样例段：'x'。
    '/api/custom/(scene)/([^/]+)' → '/api/custom/scene/x'
    '/api/models/download/([^/]+)' → '/api/models/download/x'
    非正则字面量原样返回。"""
    if not re.search(r"[\(\[\]\|\+\*\?\$\\\{]", pat):
        return pat
    out = re.sub(r"\(\?:(?:[^)]*)\)", "x", pat)          # (?:...) 组 → x
    out = re.sub(r"\([^)]*\)", "x", out)                 # (...) 捕获组 → x
    out = re.sub(r"\[\^[^\]]*\]\+?", "x", out)           # [^...]+ → x
    out = re.sub(r"\[[^\]]*\]\*?", "x", out)             # [...] → x
    out = re.sub(r"[\\\$\?\*\+\|\{\}\^]", "", out)       # 残余元字符
    return out.rstrip("/")


# 拼接给【上游 LLM 后端】的 URL 片段（不是本服务的路由，豁免）：
#   routes_get.py: endpoint + "/api/tags"（Ollama 模型列表）
#   routes_post.py: endpoint + "/api/chat"（Ollama 对话）
UPSTREAM_URL_FRAGMENTS = {"/api/tags", "/api/chat"}


def _extract_routes():
    """ast 扫三个路由文件里所有 /api/ 开头的字符串字面量。"""
    found = {}
    for name in ROUTE_FILES:
        f = ROOT / "backend" / "api" / name
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                v = node.value
                if v.startswith("/api/") and v not in UPSTREAM_URL_FRAGMENTS:
                    found.setdefault(v, []).append((name, node.lineno))
    return found


def main():
    routes = _extract_routes()
    missed = []
    for route, locs in sorted(routes.items()):
        sample = _sample_regex_pattern(route)
        if _is_private(sample):
            continue
        reason = _allowlisted(sample)
        if reason:
            continue
        missed.append((route, locs))
    if missed:
        print("疑似漏网路由（既不在 PRIVATE_API_PREFIXES，也不在 PUBLIC_ALLOWLIST）：")
        for route, locs in missed:
            loc = ", ".join(f"{f}:{ln}" for f, ln in locs[:3])
            print(f"  {route}   （出现于 {loc}）")
        print(f"共 {len(missed)} 条。要么加进 handler.py 的 PRIVATE_API_PREFIXES，"
              "要么在 tools/api_auth_audit.py 的 PUBLIC_ALLOWLIST 里带理由登记。")
        return 1
    print(f"路由审计通过：共扫描 {len(routes)} 条 /api/ 路由字面量，"
          f"全部命中私有前缀或公开白名单（0 漏网）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())