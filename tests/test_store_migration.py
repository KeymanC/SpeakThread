"""FIX-04 回归：js/core/store.js 迁移守卫（无 node 环境，用 headless Chrome 跑真实 ESM）。

三个场景（tests/store_migration.html）：
  new     —— 新用户登录：旧单用户键不得复制进新命名空间；purgePollutedNewUserNS 清污染且幂等
  default —— 默认用户：旧键照常迁移（老用户数据不丢）、重复调用不搬、purge 跳过
  flat    —— 旧扁平键：migrateToUserNS 复制进默认命名空间且保留旧键

用法： runtime\\python\\python.exe tests\\test_store_migration.py
"""
import http.server
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import functools
import socket

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # SpeakThread/
CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

def find_browser():
    for p in CHROME_CANDIDATES:
        if os.path.exists(p):
            return p
    sys.exit("FAIL: 未找到 Chrome/Edge，无法跑 JS 回归测试")

def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port

def main():
    browser = find_browser()
    port = free_port()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=ROOT)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    time.sleep(0.3)  # 等服务就绪

    results = {}
    for sc in ("new", "default", "flat"):
        url = f"http://127.0.0.1:{port}/tests/store_migration.html?sc={sc}"
        with tempfile.TemporaryDirectory() as profile:
            cmd = [browser, "--headless=new", "--disable-gpu", "--no-first-run",
                   "--no-default-browser-check", f"--user-data-dir={profile}",
                   "--virtual-time-budget=4000", "--dump-dom", url]
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                                     encoding="utf-8", errors="replace").stdout
            except subprocess.TimeoutExpired:
                out = ""
        m = re.search(r'<pre id="result">(.*?)</pre>', out, re.S)
        body = m.group(1) if m else ""
        fails = re.findall(r"FAIL (\S+)", body)
        overall = "OVERALL=PASS" in body
        results[sc] = (overall, fails, out)

    srv.shutdown()
    ok = True
    for sc, (overall, fails, out) in results.items():
        status = "PASS" if overall else "FAIL"
        print(f"[{status}] scenario={sc}" + (f" fails={fails}" if fails else ""))
        if not overall:
            ok = False
            # 打出 <pre> 里的内容便于排查
            m = re.search(r'<pre id="result">(.*?)</pre>', out, re.S)
            print("  page says:", (m.group(1)[:500] if m else "<无结果，页面可能没执行>"))
    print("OVERALL:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    main()
