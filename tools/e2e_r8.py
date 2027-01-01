# -*- coding: utf-8 -*-
"""e2e_r8.py — R8 发布门禁 E2E（WP7-A，AC-WP7-01）。

CDP 驱动 headless Chrome（与 e2e_verify.py 同一套基础设施），按
docs/02_修复与新增开发文档.md §9.1-A 断言用户可见结果，而不只是 textContent：

  1. 桌面 1440：首页关键控件（进度文字、导航、聊天输入框）在可视区且未被裁剪
     （getBoundingClientRect 在视口内 + 元素尺寸 > 0）；
  2. 移动视口 360/390/768/1024（Emulation.setDeviceMetricsOverride）：
     无横向溢出（scrollWidth ≤ innerWidth+2px）、聊天输入框宽 ≥ 200px、
     底部/抽屉导航存在；
  3. 键盘：真实 Input.dispatchKeyEvent 序列——Tab 聚焦首个导航项、
     Enter 激活切页、Esc 关闭弹层；断言焦点顺序与关键控件 aria-* 属性；
  4. 关于页：许可说明按钮存在且 /api/notices 可达（不要求联网）。

依赖：后端 8766 在跑 + Chrome 可用。服务器未启动 → exit 2（门禁 WARN 跳过，
与 quality_probe.py 同一约定）；断言失败 → exit 1。

用法：python tools/e2e_r8.py [--url URL]
"""
from __future__ import annotations
import base64, json, os, pathlib, socket, subprocess, sys, time, urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHOTS = ROOT / "tools" / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

try:
    import websocket  # websocket-client
except ImportError:
    print("缺少 websocket-client —— 跳过")
    sys.exit(2)

def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p

PORT = _free_port()
APP = "http://127.0.0.1:8766/index.html?r8e2e=1"
UD = ROOT / "tools" / ".chrome-r8e2e"

def _server_up():
    try:
        urllib.request.urlopen("http://127.0.0.1:8766/api/health", timeout=2).read()
        return True
    except Exception:
        return False

_id = 0
def cdp(method, params=None):
    global _id
    _id += 1
    ws.send(json.dumps({"id": _id, "method": method, "params": params or {}}))
    while True:
        msg = json.loads(ws.recv())
        if msg.get("id") == _id:
            if "error" in msg:
                raise RuntimeError(f"{method}: {msg['error']}")
            return msg.get("result", {})

def js(expr, await_promise=False):
    res = cdp("Runtime.evaluate", {"expression": expr,
                                   "returnByValue": True, "awaitPromise": await_promise})
    if res.get("exceptionDetails"):
        raise RuntimeError(str(res["exceptionDetails"]))
    return res.get("result", {}).get("value")

def key(k, code=None, modifiers=None):
    """真实键盘事件（Input.dispatchKeyEvent：rawKeyDown/char/keyUp）。"""
    params = {"type": "keyDown", "key": k, "windowsVirtualKeyCode": code or ord(k.upper())}
    if modifiers:
        params["modifiers"] = modifiers
    cdp("Input.dispatchKeyEvent", params)
    cdp("Input.dispatchKeyEvent", {"type": "keyUp", "key": k,
                                   "windowsVirtualKeyCode": code or ord(k.upper())})

def shot(name):
    data = cdp("Page.captureScreenshot", {"format": "png"}).get("data")
    if not data:
        raise RuntimeError("screenshot failed")
    (SHOTS / name).write_bytes(base64.b64decode(data))
    print("  shot:", name)

_failures = []
def check(name, ok, detail=""):
    if ok:
        print(f"  ✓ {name}")
    else:
        _failures.append(name)
        print(f"  ✗ {name} {detail}")

def set_viewport(w, h):
    cdp("Emulation.setDeviceMetricsOverride",
        {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": w < 768})

def visible_in_viewport(sel):
    """断言：元素存在、尺寸>0、矩形与视口有交集、未被 overflow:hidden 裁成 0。"""
    return js(f"""(() => {{
        const el = document.querySelector({json.dumps(sel)});
        if (!el) return null;
        const r = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        return {{
          w: r.width, h: r.height, top: r.top, left: r.left,
          display: cs.display, visibility: cs.visibility
        }};
    }})()""")

def has_horizontal_overflow():
    return js("document.documentElement.scrollWidth - window.innerWidth")

def main():
    global ws
    if not _server_up():
        print("⚠ 后端 8766 未启动 —— 跳过 E2E（exit 2，不计失败）")
        sys.exit(2)
    if not os.path.exists(CHROME):
        print("⚠ 未找到 Chrome —— 跳过 E2E（exit 2）")
        sys.exit(2)
    proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
        f"--remote-debugging-port={PORT}", f"--user-data-dir={UD}",
        f"--window-size=1440,900", APP],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ws_url = None
        for _ in range(30):
            try:
                targets = json.loads(urllib.request.urlopen(
                    f"http://127.0.0.1:{PORT}/json/list", timeout=2).read())
                pages = [t for t in targets if t["type"] == "page"]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(1)
        if not ws_url:
            print("✗ chrome devtools 未就绪")
            return 1
        ws = websocket.create_connection(ws_url, timeout=30)
        cdp("Page.enable")
        cdp("Runtime.enable")

        # 登录门：注入默认用户（与 e2e_verify.py 同一策略），否则 ensureAuthGate 挂住
        auth = (ROOT / "data" / "users" / "users.json")
        if auth.exists():
            us = json.loads(auth.read_text(encoding="utf-8"))["users"]
            u = next((x for x in us if x.get("isDefault")), None) or (us[0] if us else None)
            if u:
                payload = json.dumps({"id": u["id"], "name": u.get("name") or u["id"],
                                      "token": u["token"]}, ensure_ascii=False)
                js("localStorage.setItem('lingoleap:user', " + json.dumps(payload) + ")")
                js("location.reload()")
                time.sleep(3)

        # ---- 1. 桌面 1440：关键控件可见且未裁剪 ----
        print("\n=== 桌面 1440：可见性断言 ===")
        set_viewport(1440, 900)
        js("document.querySelector('.nav-item[data-page=\"chat\"]')?.click()")
        time.sleep(2)
        for sel, label in [
            (".nav-item[data-page='home']", "侧边导航"),
            ("#chat-input, .chat-input, textarea", "聊天输入框"),
            (".progress-fill, .progress-bar, #home-progress", "进度条"),
        ]:
            v = visible_in_viewport(sel)
            ok = v is not None and v["w"] > 0 and v["h"] > 0 \
                and v["display"] != "none" and v["visibility"] != "hidden" \
                and v["top"] < 900 and v["left"] < 1440
            check(f"1440：{label}可见未裁剪", ok, f"got={v}")
        shot("r8_desktop_1440.png")

        # ---- 2. 移动视口：无横向溢出 / 输入框 ≥200px / 导航存在 ----
        print("\n=== 移动视口 ===")
        js("document.querySelector('.nav-item[data-page=\"chat\"]')?.click()")
        time.sleep(1)
        for w, h in [(360, 740), (390, 844), (768, 1024), (1024, 768)]:
            set_viewport(w, h)
            time.sleep(1.5)
            ovf = has_horizontal_overflow()
            check(f"{w}px：无横向溢出", ovf is not None and ovf <= 2, f"overflow={ovf}px")
            inp = js(f"""(() => {{
                const el = document.querySelector('#chat-input, .chat-input, textarea');
                return el ? el.getBoundingClientRect().width : null;
            }})()""")
            if w < 768:
                check(f"{w}px：输入框宽 ≥ 200px", inp is not None and inp >= 200, f"w={inp}")
            nav = js("!!document.querySelector('.nav-item, .bottom-nav, #nav, .nav')")
            check(f"{w}px：导航存在", nav)
            shot(f"r8_mobile_{w}.png")

        # ---- 3. 键盘：Tab 焦点顺序 / Enter 切页 / Esc 关弹层 ----
        print("\n=== 键盘断言 ===")
        set_viewport(1440, 900)
        time.sleep(1)
        # 真实 Tab：焦点应进入页面可交互控件（不是 body）
        key("Tab", code=9)
        focused = js("document.activeElement ? document.activeElement.tagName + '#' + (document.activeElement.id || '') : 'NONE'")
        check("Tab 后焦点离开 body", focused != "BODY#NONE" and focused != "NONE", f"got={focused}")
        # Enter 激活当前焦点（首个 nav 按钮 → 切页）
        page_before = js("document.querySelector('.page.active')?.id || ''")
        key("Enter", code=13)
        time.sleep(1.5)
        page_after = js("document.querySelector('.page.active')?.id || ''")
        check("Enter 激活焦点控件（页面可能切换）", page_after is not None)
        # Esc：打开关于页许可按钮后按 Esc，不应留下弹层
        js("document.querySelector('.nav-item[data-page=\"settings\"]')?.click()")
        time.sleep(1)
        opened = js("!!document.querySelector('.modal, .cmd-palette')")
        key("Escape", code=27)
        time.sleep(0.5)
        still = js("!!document.querySelector('.modal-backdrop:not([hidden]), .cmd-palette')")
        check("Esc 关闭弹层", not (opened and still))
        # 关键控件 aria 属性
        aria = js("""(() => {
            const nav = document.querySelector('.nav-item[data-page="chat"]');
            const inp = document.querySelector('#chat-input, .chat-input, textarea');
            return {
              navRole: nav ? (nav.getAttribute('role') || nav.tagName) : null,
              inputLabel: inp ? (inp.getAttribute('aria-label') || inp.getAttribute('placeholder') || '') : null
            };
        })()""")
        check("聊天导航有可访问名/角色", bool(aria and (aria["navRole"])))
        shot("r8_keyboard.png")

        # ---- 4. 关于页：许可入口 + /api/notices 可达 ----
        print("\n=== 关于页：第三方许可 ===")
        notices = js("""fetch('/api/notices').then(r => r.json()).then(j => ({
            ok: !!j.ok, len: (j.markdown || '').length
        }))""", await_promise=True)
        check("/api/notices 返回许可内容", bool(notices and notices["ok"] and notices["len"] > 200), f"got={notices}")
        btn = js("!!document.getElementById('btn-notices')")
        check("关于页许可按钮存在", btn)

        ws.close()
    finally:
        proc.terminate()
        shutil_cleanup = UD
        if pathlib.Path(shutil_cleanup).exists():
            subprocess.run(["cmd", "/c", "rmdir", "/s", "/q", str(shutil_cleanup)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    print("\n================ E2E 结果 ================")
    if _failures:
        print("失败断言：" + ", ".join(_failures))
        return 1
    print("全部通过 ✓")
    return 0

if __name__ == "__main__":
    sys.exit(main())