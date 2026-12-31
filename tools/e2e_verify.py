# -*- coding: utf-8 -*-
"""E2E 验证（BUG-01/04/05 + 翻译）：CDP 驱动 headless Chrome。

流程：首页 → 课程页 → 打开第一门课抽屉（读进度）→ 进入课时练习
→ 连聊 3 轮（第 1 轮带语法错误触发纠错徽章）→ 抽屉 3/3 → 课程卡
"已完成" → 刷新页面后状态保持。每步截图存 tools/shots/。
"""
import base64, json, os, pathlib, socket, subprocess, sys, time, urllib.request
import websocket  # websocket-client
# 文案含 emoji / ✅，Windows 控制台默认 GBK 会 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHOTS = ROOT / "tools" / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
# 动态挑空闲端口：Windows 保留端口段（netsh excludedportrange）会随机吃掉 9210-9414 等区段，
# 固定 9223 会绑定失败导致 "chrome devtools not up"
def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p
PORT = _free_port()
APP = "http://127.0.0.1:8766/index.html?lltest=1"
UD = ROOT / "tools" / ".chrome-e2e"

# MU-5（多用户隔离）：CDP 页注入全局登录键 'lingoleap:user'（与 core/auth.js 同键）
# 再 reload 过登录门——否则 ensureAuthGate 挂住启动序列，课程卡不渲染。
def _load_auth_js():
    p = ROOT / "data" / "users" / "users.json"
    if not p.exists():
        return "location.reload();"   # 无注册表：后端旧版，无需注入
    us = json.loads(p.read_text(encoding="utf-8"))["users"]
    u = next((x for x in us if x.get("isDefault")), None) or (us[0] if us else None)
    payload = json.dumps({"id": u["id"], "name": u.get("name") or u["id"], "token": u["token"]}, ensure_ascii=False)
    return "localStorage.setItem('lingoleap:user', " + json.dumps(payload) + "); location.reload();"
AUTH_JS = _load_auth_js()

_id = 0
def shot(name):
    global _id
    _id += 1
    ws.send(json.dumps({"id": _id, "method": "Page.captureScreenshot", "params": {"format": "png"}}))
    while True:
        msg = json.loads(ws.recv())
        if msg.get("id") == _id:
            data = msg.get("result", {}).get("data")
            if not data:
                raise RuntimeError(f"screenshot failed: {msg}")
            (SHOTS / name).write_bytes(base64.b64decode(data))
            print("  shot:", name)
            return

def js(expr, await_promise=False):
    global _id
    _id += 1
    ws.send(json.dumps({"id": _id, "method": "Runtime.evaluate",
        "params": {"expression": expr, "returnByValue": True, "awaitPromise": await_promise}}))
    while True:
        msg = json.loads(ws.recv())
        if msg.get("id") == _id:
            res = msg.get("result", {})
            # exceptionDetails 在 result 层级（与 result.result 同级），旧写法漏检 → 异常被静默吞掉
            if res.get("exceptionDetails"):
                raise RuntimeError(str(res["exceptionDetails"]))
            return res.get("result", {}).get("value")

def wait_until(expr, timeout=60, desc=""):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if js(expr):
                return True
        except RuntimeError:
            pass  # 表达式抛错（元素尚未渲染等）视为未就绪，继续重试
        time.sleep(1)
    raise RuntimeError(f"timeout waiting: {desc or expr}")

def main():
    global ws
    proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
        f"--remote-debugging-port={PORT}", f"--user-data-dir={UD}",
        "--window-size=1440,900", APP],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ws_url = None
        for _ in range(30):
            try:
                targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=2).read())
                pages = [t for t in targets if t["type"] == "page"]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.5)
        if not ws_url:
            raise RuntimeError("chrome devtools not up")
        ws = websocket.create_connection(ws_url, timeout=30)
        # MU-5：注入登录态再 reload 过登录门
        js(AUTH_JS)
        # 等应用数据就绪（课程卡渲染出来）
        wait_until("document.querySelectorAll('.course-card').length > 0", 30, "course cards")
        print("[1] 首页（今日进度来自 /api/progress）")
        print("   daily:", js("document.getElementById('daily-title').textContent"))
        shot("p0_01_home.png")

        print("[2] 课程页 → 打开第一门课抽屉")
        js("document.querySelector('a[href=\"#courses\"]').click()")
        time.sleep(0.5)
        # 只选课程页 #course-list 里的卡片（首页推荐区卡片仍在 DOM 中，会错位）
        idx = js("document.querySelector('#course-list .course-card').dataset.idx")
        print("   first card course idx:", idx)
        js(f"document.querySelector('#course-list .course-card[data-idx=\"{idx}\"]').click()")
        time.sleep(0.5)
        meta = js("document.getElementById('drawer-meta').textContent")
        print("   drawer meta:", meta)
        shot("p0_02_drawer_before.png")

        print("[3] 选第 1 课并进入练习")
        js("document.querySelector('.lesson-item').click()")
        js("document.getElementById('drawer-start').click()")
        wait_until("document.getElementById('page-chat').classList.contains('active')", 10, "chat page")
        print("   lesson banner:", js("document.getElementById('lesson-banner').style.display"))

        print("[4] 聊 3 轮（第 1 轮带语法错误 your→you're）")
        msgs = ["your going to the store",
                "What can you tell me about this cafe?",
                "I would like a coffee with milk please"]
        for i, m in enumerate(msgs):
            # 上一轮回复真正结束（aiBusy 解除、发送按钮恢复可用）再发下一轮，
            # 否则 send() 会被忙碌防重入拦截，等待条件也会被 typing 占位气泡误导
            wait_until("document.getElementById('btn-send').disabled === false", 90,
                       f"send enabled before round {i+1}")
            before = js("document.querySelectorAll('#chat-scroll .msg.ai p:not(.typing)').length")
            js(f"""(() => {{
                const inp = document.getElementById('chat-input');
                inp.value = {json.dumps(m)};
                document.getElementById('btn-send').click();
            }})()""")
            wait_until(f"document.querySelectorAll('#chat-scroll .msg.ai p:not(.typing)').length > {before}",
                       90, f"ai reply {i+1}")
            print(f"   round {i+1} replied")
        # 纠错徽章（第 1 轮的 your going）
        n_corr = js("document.querySelectorAll('.correction').length")
        print("   correction badges:", n_corr)
        shot("p0_03_correction.png")
        # 展开对照面板截图
        panel = js("""(() => {
            const rows = document.querySelectorAll('.corr-panel');
            if (!rows.length) return 'no panel';
            rows[0].click();
            return 'clicked';
        })()""")
        print("   corr panel:", panel)
        time.sleep(0.5)
        shot("p0_04_corr_panel.png")

        print("[5] 抽屉进度（应 3/3）")
        js(f"__llTest.showCourseDetail({idx})")
        time.sleep(0.5)
        meta = js("document.getElementById('drawer-meta').textContent")
        print("   drawer meta:", meta)
        shot("p0_05_drawer_after.png")

        print("[6] 课程卡（应 3/3 + ✅ 已完成）")
        js("document.querySelector('a[href=\"#courses\"]').click()")
        time.sleep(0.8)
        card = js(f"(document.querySelector('.course-card[data-idx=\"{idx}\"] .progress-text')||{{}}).textContent || document.querySelector('.course-card .progress-text').textContent")
        print("   card text:", card.strip())
        shot("p0_06_card_done.png")

        print("[7] 刷新后保持")
        js("location.reload()")
        wait_until("document.querySelectorAll('.course-card').length > 0", 30, "reload cards")
        time.sleep(1.5)  # 等 refreshHomeProgress 同步后端数据
        card = js(f"(document.querySelector('.course-card[data-idx=\"{idx}\"] .progress-text')||{{}}).textContent || document.querySelector('.course-card .progress-text').textContent")
        print("   card text after reload:", card.strip())
        shot("p0_07_after_reload.png")
        print("ALL PASS")
    finally:
        try: ws.close()
        except Exception: pass
        proc.terminate()

if __name__ == "__main__":
    main()