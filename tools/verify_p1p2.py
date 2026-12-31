# -*- coding: utf-8 -*-
"""P1/P2 工单回归验证（A11Y-01 / POLISH-01 / POLISH-03 / BUG-07 / BUG-08 /
FEAT-01~04）：CDP 驱动 headless Chrome，逐步断言 + 截图存 tools/shots/。"""
import base64, collections, json, os, pathlib, socket, subprocess, threading, time
import urllib.error, urllib.request
import urllib.parse
import websocket

import sys
# 提示条等文案含 emoji / ⚠️，Windows 控制台默认 GBK 会 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHOTS = ROOT / "tools" / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
# 动态挑空闲端口（Windows 保留端口段会随机排除 9210-9414 等区段，固定端口可能绑定失败）
def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p
PORT = _free_port()
# FIX-08：ST_BASE_URL 可指向隔离后端（precommit 临时 8877）；不设 → 默认 8766
BASE = os.environ.get("ST_BASE_URL") or "http://127.0.0.1:8766"
APP = BASE + "/index.html?lltest=1"
UD = ROOT / "tools" / ".chrome-e2e"

# MU-5（多用户隔离）：回归脚本以迁移后的默认用户登录——
#   ① CDP 页注入全局登录键 'lingoleap:user'（与 core/auth.js 同键）再 reload，过登录门；
#   ② 直连私有 API（progress/reviews）带 X-User-Token 头；
#   ③ localStorage 业务键进 'lingoleap:<uid>:' 命名空间（core/store.js 的 NS 口径）。
def _load_user():
    # FIX-08：ST_DATA_DIR 指向隔离数据目录；ST_UID/ST_TOKEN 显式传身份（优先于注册表）
    p = pathlib.Path(os.environ.get("ST_DATA_DIR") or (ROOT / "data")) / "users" / "users.json"
    us = json.loads(p.read_text(encoding="utf-8"))["users"]
    return next((u for u in us if u.get("isDefault")), None) or (us[0] if us else None)
USER = _load_user() or {}
UID_ = os.environ.get("ST_UID") or USER.get("id") or "u_default"
NSK = f"lingoleap:{UID_}:"                      # 与 store.js 的 NS 前缀同口径
AUTH_PAYLOAD = json.dumps({"id": UID_, "name": UID_,
                           "token": os.environ.get("ST_TOKEN") or USER.get("token") or ""},
                          ensure_ascii=False)
AUTH_JS = "localStorage.setItem('lingoleap:user', " + json.dumps(AUTH_PAYLOAD) + "); location.reload();"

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

def wait_until(expr, timeout=30, desc=""):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if js(expr):
                return True
        except RuntimeError:
            pass  # 表达式抛错（元素尚未渲染等）视为未就绪，继续重试
        time.sleep(1)
    raise RuntimeError(f"timeout waiting: {desc or expr}")

PASS, FAIL = [], []
def check(name, ok, detail=""):
    PASS.append(name) if ok else FAIL.append((name, detail))
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + str(detail) if detail else ""))

def main():
    global ws
    # --autoplay-policy：headless 里 JS click() 不算用户手势，play() 会被
    # 自动播放策略拦截；加此标志让测试能验证真实播放链路（真实用户路径不变，
    # 被拦截时前端仍有优雅降级提示）
    proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
        "--autoplay-policy=no-user-gesture-required",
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

        # 等页面真正加载到 index.html：headless 刚连上 CDP 时页面可能还是
        # about:blank，此时读 localStorage 会抛 SecurityError（CDP evaluate
        # 把异常透出后 js() 直接 raise，之前的脚本靠静默吞异常躲过了这个竞态）。
        for _ in range(60):
            try:
                href = js("location.href")
                if href and "index.html" in href and js("document.readyState") == "complete":
                    break
            except RuntimeError:
                pass
            time.sleep(0.5)

        # ---- MU-5：未登录 → 登录门；注入登录态 → 放行（课程卡渲染、门消失）----
        # 先清掉可能残留的登录态（user-data-dir 跨次复用），再 reload → ensureAuthGate 应弹出门
        js("localStorage.removeItem('lingoleap:user'); location.reload();")
        wait_until("!!document.getElementById('auth-gate')", 20, "auth gate shown")
        check("MU-5 未登录 → 登录门出现（#auth-gate）", True)
        # 私有 API 无 token → 401 NOT_LOGIN（沿用 FIX-09 错误契约）
        try:
            urllib.request.urlopen(urllib.request.Request(
                BASE + "/api/progress",
                headers={"Content-Type": "application/json"}), timeout=5)
            not_login = False
        except urllib.error.HTTPError as e:
            not_login = e.code == 401 and json.loads(e.read()).get("code") == "NOT_LOGIN"
        check("MU-5 私有 API 无 token → 401 NOT_LOGIN", bool(not_login), not_login)
        # 注入登录态 → 放行
        js(AUTH_JS)
        wait_until("document.querySelectorAll('.course-card').length > 0", 30, "course cards")
        print("[0] 页面加载正常（ESM 入口 main.js 无致命错误）")
        gate_gone = js("!document.getElementById('auth-gate')")
        check("MU-5 登录态注入后登录门消失、页面放行", bool(gate_gone), gate_gone)

        # ---- POLISH-01：全站无「高级」难度标签，筛选按钮为「挑战」----
        adv = js("[...document.querySelectorAll('.course-card .tag')].map(t => t.textContent)")
        check("POLISH-01 卡片难度标签无「高级」", "高级" not in (adv or []), adv)
        chip = js("document.querySelector('#course-tag-filter .fchip[data-tag=\\\"advanced\\\"]').textContent")
        check("POLISH-01 难度筛选按钮=挑战", chip == "挑战", chip)

        # ---- A11Y-01：课程卡键盘可达 ----
        card = js("""(() => { const c = document.querySelector('#course-list .course-card');
            return c ? {tabindex: c.getAttribute('tabindex'), role: c.getAttribute('role'), aria: c.getAttribute('aria-label')} : null; })()""")
        check("A11Y-01 课程卡 tabindex/role/aria", bool(card and card.get("tabindex") == "0" and card.get("role") == "button" and card.get("aria")), card)
        fchip = js("document.querySelectorAll('#course-filter .fchip[tabindex]').length")
        check("A11Y-01 分类筛选按钮 tabindex", fchip == 5, fchip)  # 2026-12-28 内容扩充后新增 life 分类
        # 键盘 Enter 打开抽屉
        js("document.querySelector('#course-filter .fchip[data-cat=\\\"all\\\"]').click()")
        time.sleep(0.3)
        js("""(() => { const c = document.querySelector('#course-list .course-card');
            c.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true})); return 1; })()""")
        time.sleep(0.6)
        meta = js("document.getElementById('drawer-meta').textContent")
        check("A11Y-01 Enter 键打开课程抽屉", bool(meta), meta)
        shot("p1_a11y_drawer.png")
        js("document.querySelector('#course-filter .fchip[data-cat=\\\"all\\\"]').click()")

        # ---- FEAT-04：搜索命中词高亮 ----
        js("""(() => { const s = document.getElementById('course-search');
            s.value = 'interview'; s.dispatchEvent(new Event('input')); return 1; })()""")
        time.sleep(0.4)
        marks = js("document.querySelectorAll('mark.search-hl').length")
        check("FEAT-04 搜索命中词高亮", marks > 0, marks)
        shot("p2_search_highlight.png")
        js("""(() => { const s = document.getElementById('course-search');
            s.value = ''; s.dispatchEvent(new Event('input')); return 1; })()""")

        # ---- BUG-08：streak 以后端为准 ----
        streak_txt = js("document.getElementById('streak-num').textContent")
        # FIX-08 护栏要求：显式 Content-Type + 合法 Host（urllib 自动带 Host: 127.0.0.1:8766）
        # MU-5：progress 是私有接口，须带 X-User-Token
        prog = urllib.request.urlopen(urllib.request.Request(
            BASE + "/api/progress",
            headers={"Content-Type": "application/json",
                     "X-User-Token": os.environ.get("ST_TOKEN") or USER.get("token") or ""}), timeout=5).read()
        backend_count = json.loads(prog)["progress"]["day"].get("streak", {}).get("count")
        check("BUG-08 streak 与后端一致", f"{backend_count}" in (streak_txt or ""), f"ui={streak_txt} backend={backend_count}")

        # ---- BUG-07：录音失败兜底条 ----
        hid = js("document.getElementById('mic-fallback').hidden")
        check("BUG-07 兜底条默认隐藏", hid is True, hid)
        js("__llTest.showMicFallback(true)")
        shown = js("document.getElementById('mic-fallback').hidden === false && !!document.getElementById('btn-mic-retry') && !!document.getElementById('btn-mic-text')")
        check("BUG-07 失败时出现重试/文字按钮", bool(shown), shown)
        js("__llTest.goto('chat')"); time.sleep(0.3); shot("p1_mic_fallback.png")
        js("__llTest.showMicFallback(false)")

        # ---- FEAT-01：SRS 队列表已加载 + 复习可启动 ----
        srs = js("typeof __llTest.srsTable === 'object' && typeof __llTest.srsRecord === 'function'")
        check("FEAT-01 SRS 表/上报函数就绪", bool(srs), srs)
        js("__llTest.goto('vocab')"); time.sleep(0.3)
        js("__llTest.startReview()"); time.sleep(0.4)
        panel = js("document.getElementById('review-panel') ? document.getElementById('review-panel').style.display : null")
        check("FEAT-01 复习面板可启动", panel == "block", panel)
        # 先翻卡（btn-know 翻卡后才可见/生效），再点「认识」→ srsRecord 上报后端
        js("""(() => { document.getElementById('btn-reveal').click();
            document.getElementById('btn-know').click(); return 1; })()""")
        time.sleep(1.0)
        # FIX-08：走 ST_BASE_URL（隔离后端）+ ST_TOKEN，不再硬编码 8766 真实后端
        ok = urllib.request.Request(BASE + "/api/reviews",
            headers={"Content-Type": "application/json",
                     "X-User-Token": os.environ.get("ST_TOKEN") or USER.get("token") or ""})
        reviews = json.loads(urllib.request.urlopen(ok, timeout=5).read()).get("reviews", {})
        check("FEAT-01 答「认识」已写回后端", len(reviews) > 0, list(reviews)[:3])
        shot("p1_review.png")
        js("document.getElementById('review-panel').style.display='none'; __llTest.restoreReviewBtn();")

        # ---- FEAT-02：归档导出（键走 core/store.js 命名空间 CHAT_KEY=NS+'chats'，MU-3 起） ----
        # 2026-12-29：角色概念移除——归档键 = 场景，buildArchive* 签名为 (scene, msgs)
        js("(() => { const obj = JSON.parse(localStorage.getItem('" + NSK + "chats') || '{}'); "
           "obj['💼 面试'] = ["
           "  {role:'assistant', text:'Good to meet you. Tell me about yourself.', time:'2026-12-27 09:10', ts: 1766826600000},"
           "  {role:'user', text:'I have five years of experience.', extra:'翻译：我有五年经验。', time:'2026-12-27 09:11', ts: 1766826660000}];"
           "localStorage.setItem('" + NSK + "chats', JSON.stringify(obj)); return 1; })()")
        js("__llTest.goto('history')"); time.sleep(0.4)
        btns = js("document.querySelectorAll('#history-list [data-action=\\\"export-json\\\"], #history-list [data-action=\\\"export-md\\\"], #history-list [data-action=\\\"export-md\\\"]')")
        has_btn = js("!!document.querySelector('#history-list [data-action=\\\"export-json\\\"]') && !!document.querySelector('#history-list [data-action=\\\"export-md\\\"]')")
        check("FEAT-02 历史卡有导出按钮", bool(has_btn), btns)
        md = js("__llTest.buildArchiveMd('💼 面试', JSON.parse(localStorage.getItem('" + NSK + "chats'))['💼 面试'])")
        check("FEAT-02 Markdown 内容正确", "Good to meet you" in (md or "") and "五年经验" in (md or ""), (md or "")[:60])
        j = js("__llTest.buildArchiveJson('💼 面试', JSON.parse(localStorage.getItem('" + NSK + "chats'))['💼 面试'])")
        check("FEAT-02 JSON 内容可解析", bool(j and json.loads(j)["messageCount"] == 2))
        shot("p2_history_export.png")
        # 清理注入的测试归档
        js("(() => { const obj = JSON.parse(localStorage.getItem('" + NSK + "chats') || '{}'); "
           "delete obj['💼 面试']; localStorage.setItem('" + NSK + "chats', JSON.stringify(obj)); return 1; })()")

        # ---- FEAT-03：设置页 ----
        js("__llTest.goto('settings')"); time.sleep(0.4)
        # POLISH-03「提醒局限说明」已随「学习提醒」功能整体移除（2026-12-29 用户要求），
        # 反向校验：设置页不应再出现提醒相关 UI（提醒局限说明行）
        note = js("!!document.querySelector('.set-limit-note')")
        check("POLISH-03 提醒 UI 已随功能移除（无 set-limit-note）", not note, note)
        vbtn = js("!!document.getElementById('tts-voice-test')")
        check("FEAT-03 音色试听按钮存在", bool(vbtn), vbtn)
        # 真点一次试听。注意：失败提示文案里也含「试听」二字，
        # 所以不能只看按钮文案回到原样——必须断言提示条出现「正在试听」且不含「失败」。
        js("document.getElementById('tts-voice-test').click()")
        back = wait_until("document.getElementById('tts-voice-test').textContent.includes('试听该音色')", 60, "tts preview done")
        notice = js("((document.getElementById('notice-bar')||{}).textContent || '')")
        print("  [FEAT-03] notice-bar =", repr(notice), "btn =",
              js("document.getElementById('tts-voice-test').textContent"))
        ok = back and "正在试听" in notice and "失败" not in notice
        check("FEAT-03 试听成功（有播放提示、无失败提示）", bool(ok), notice[:80])
        shot("p2_settings.png")

        # ---- NF-01：模型下载取消（纯 API 级：空闲 409 / 下载中 200 / 取消后再下载不卡死 / .part 清理）----
        MID = "qwen2.5-7b-gguf"  # 未安装的模型，下载源不可达时线程处于重试等待——两种状态下 cancel 都该 200
        def _post(path, read=True):
            req = urllib.request.Request(BASE + path,  # FIX-08：指向隔离后端，不再硬编码 8766
                data=b"{}", method="POST", headers={"Content-Type": "application/json"})  # FIX-08 护栏
            try:
                r = urllib.request.urlopen(req, timeout=10)
                body = json.loads(r.read()) if read else {}
                st = r.status
                r.close()
            except urllib.error.HTTPError as e:
                st = e.code
                try: body = json.loads(e.read() or b"{}")
                except Exception: body = {}
            return st, body
        st, d = _post(f"/api/models/download/{MID}/cancel")
        check("NF-01 空闲取消回 409 NOT_DOWNLOADING", st == 409 and d.get("code") == "NOT_DOWNLOADING", (st, d))
        # 发起下载后立刻取消；下载源若快速失败（如 404 秒回），重试窗口可能短于轮询间隔，
        # 遇 409 就重新发起再取消，直到抓到「下载中」窗口
        got = None
        for _ in range(5):
            threading.Thread(target=_post, args=(f"/api/models/download/{MID}",),
                kwargs={"read": False}, daemon=True).start()
            time.sleep(0.4)
            st, d = _post(f"/api/models/download/{MID}/cancel")
            if st == 200 and d.get("ok") is True:
                got = (st, d)
                break
        check("NF-01 下载中取消回 200 且 ok=true", got is not None, got or (st, d))
        # 取消后再次下载：不得 409（409 = 取消状态没清干净，会卡死）
        # 确定性口径（与下方 .part 检查同源）：cancel 标志只在下载线程读到下一个
        # chunk 时生效——线程阻塞在连接/读取（urlopen 超时最长 60s）时固定等 2 秒
        # 会误判 409（实测 flaky：done=0 卡在建连）。先轮询任务终态（最多 90s
        # 覆盖最坏超时），再发起重下载断言非 409。
        # 注意：必须查 /api/models/download/tasks（DownloadManager 真任务表）——
        # /api/models/download/status 是旧版 DOWNLOADS 内存表，LLM 下载不写入它，
        # 用它轮询恒为空 = 假通过。
        def _task_state():
            try:
                r = urllib.request.urlopen(BASE + "/api/models/download/tasks", timeout=5)
                d = json.loads(r.read()); r.close()
                t = next((x for x in (d.get("tasks") or []) if x.get("modelId") == MID), None)
                return (t or {}).get("state")
            except Exception:
                return None
        cancel_done = False
        for _ in range(180):  # 180 x 0.5s = 90s
            time.sleep(0.5)
            stt = _task_state()
            if stt is None or stt in ("done", "failed", "cancelled"):
                cancel_done = True
                break
        res = []
        threading.Thread(target=lambda: res.append(_post(f"/api/models/download/{MID}", read=False)),
            daemon=True).start()
        time.sleep(2)
        check("NF-01 取消后再次下载不 409 卡死", not res or res[0][0] != 409, (res, "取消终态等待" + ("完成" if cancel_done else "超时")))
        # 收尾：再取消一次清掉条目，确认磁盘无 .part 残留。
        # cancel 标志只在下载线程读到下一个 chunk 时生效：若线程正阻塞在
        # 连接/读取（urlopen timeout 最长 60 秒），固定等待会误判残留（实测
        # flaky）。download-status 的条目在 .part 清理完毕后才 pop，故轮询
        # 「条目消失」（最多 75 秒覆盖最坏读取超时）再查磁盘才是确定性的。
        _post(f"/api/models/download/{MID}/cancel")
        # 同上：查 DownloadManager 任务终态（旧 status 端点对 LLM 下载恒空，轮询空转）
        gone = False
        for _ in range(150):  # 150 x 0.5s = 75s
            time.sleep(0.5)
            stt = _task_state()
            if stt is None or stt in ("done", "failed", "cancelled"):
                gone = True
                break
        parts = list((ROOT / "models").rglob("*.part"))
        check("NF-01 取消后无 .part 临时文件残留", gone and not parts,
              (parts, "条目消失" if gone else "超时：下载条目仍在"))

        # ---- NF-02：听读「只看未掌握」筛选计数 + 重置掌握度 ----
        js("__llTest.goto('listening')")
        wait_until("document.getElementById('listen-filter-count') && /\\d/.test(document.getElementById('listen-filter-count').textContent)", 30, "listen filter bar")
        off_n = js("+document.getElementById('listen-filter-count').textContent.match(/(\\d+)/)[1]")
        # 注入 3 句「已掌握」（>=85 分）→ 开「只看未掌握」后题池应少 3 句
        # MU-3：掌握度键进用户命名空间（store.js LISTEN_BEST_KEY = NS+'ll-listen-best-v1'）
        js("(() => { localStorage.setItem('" + NSK + "ll-listen-best-v1', "
           "JSON.stringify({d01: 92, d02: 90, d03: 88})); return 1; })()")
        js("document.getElementById('btn-listen-unmastered').click()")
        time.sleep(0.4)
        on_n = js("+document.getElementById('listen-filter-count').textContent.match(/(\\d+)/)[1]")
        check("NF-02 只看未掌握筛选计数随开关变化", on_n == off_n - 3, f"off={off_n} on={on_n}")
        js("document.getElementById('btn-listen-unmastered').click()")  # 关掉开关，还原题池
        # 重置掌握度：stub confirm 后直接点击（按钮即便 hidden 也能触发 handler）
        js("(() => { window.confirm = () => true; document.getElementById('btn-listen-best-reset').click(); return 1; })()")
        time.sleep(0.5)
        left = js("Object.keys(JSON.parse(localStorage.getItem('" + NSK + "ll-listen-best-v1') || '{}')).length")
        check("NF-02 重置后 BEST_KEY 清空", left == 0, left)
        foot = js("document.getElementById('listen-mastered').textContent")
        check("NF-02 重置后掌握数归 0", "已掌握" not in (foot or ""), foot)

        # ---- NF-03：听读题库扩入口径（>=120 句 / 各分类 >=20 / hard >=30 / 字段齐全 / 无重复）----
        doc = json.loads((ROOT / "data" / "listening.json").read_text(encoding="utf-8"))
        items = doc["items"]
        cats = collections.Counter(i["cat"] for i in items)
        lv = collections.Counter(i["level"] for i in items)
        ids = [i["id"] for i in items]
        ens = [i["en"].strip().lower() for i in items]
        check("NF-03 题库总数 >=120", len(items) >= 120, len(items))
        check("NF-03 五分类各 >=20", all(v >= 20 for v in cats.values()), dict(cats))
        check("NF-03 hard 档 >=30", lv["hard"] >= 30, dict(lv))
        check("NF-03 无重复 id / 句子", len(set(ids)) == len(ids) == len(set(ens)), "")
        check("NF-03 字段齐全且 en 纯 ASCII / tip 非空",
            all(i.get("tip", "").strip() and all(ord(c) < 128 for c in i["en"])
                for i in items), "")

        print(f"\n结果：PASS {len(PASS)} / FAIL {len(FAIL)}")
        for f in FAIL:
            print("  FAIL:", f)
        ws.close()
    finally:
        proc.kill()

if __name__ == "__main__":
    main()
    # 卫生修复：FAIL 时退出码 1（与 verify_round2.py 同口径）——此前恒 0，
    # precommit.ps1 的 $LASTEXITCODE 门禁被架空，FAIL 会被静默放行。
    import sys
    sys.exit(1 if FAIL else 0)