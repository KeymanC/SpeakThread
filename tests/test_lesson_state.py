# -*- coding: utf-8 -*-
r"""FIX-05/06/07 课程状态机回归（headless Chrome + CDP，无后端降级模式）。

覆盖（对应文档 2.5 验收用例的前端状态部分）：
  FIX-06  打开课程不点任何课时 → 默认选中第 1 课（.selected 高亮 + activeLesson=lessons[0]），
          点「开始练习」→ activeCourse/activeLesson/lessonStartAt 同时成立、横幅/完成按钮可见、
          micHint 含「课程已就绪」+ 课程名·课名、有「📖 本课目标」系统消息
  FIX-05  课程 A 选中第 2 课 → 切到课程 B 不点课时 → 上一门课残留被清（activeCourse=null），
          默认选中 B 第 1 课；开始练习后课时归属校验通过（横幅是 B 的课）
  FIX-07  课程练习中点「结束会话」→ 课程态全清（activeCourse/activeLesson=null、lessonStartAt=0、
          按钮/横幅收起）；切场景同样清；「完成本课」后清；不在课程时点完成按钮给出提示
  归属校验 isLessonOfCourse：跨课课时判 false

用法： runtime\python\python.exe tests\test_lesson_state.py
（无需后端：ensureAuthGate 后端离线直接放行；reportProgress 走 localStorage 兜底。
 课时轮数计入后端 progress 的端到端验证见文档第 5 节的 Playwright 冒烟，需后端+LLM。）
"""
import base64
import functools
import http.server
import json
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import shutil

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

PASS, FAIL = [], []

def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  PASS " if ok else "  FAIL ") + name + ("  " + str(detail) if detail else ""))

def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

def launch(site_port, devtools_port, ud):
    import websocket
    if not pathlib.Path(CHROME).exists():
        sys.exit("FAIL: 未找到 Chrome")
    proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
        "--autoplay-policy=no-user-gesture-required",
        f"--remote-debugging-port={devtools_port}", f"--user-data-dir={ud}",
        "--window-size=1458,1052", f"http://127.0.0.1:{site_port}/index.html?lltest=1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    state = {"id": 0, "ws": None}
    def js(expr, await_promise=False):
        state["id"] += 1
        state["ws"].send(json.dumps({"id": state["id"], "method": "Runtime.evaluate",
            "params": {"expression": expr, "returnByValue": True, "awaitPromise": await_promise}}))
        while True:
            msg = json.loads(state["ws"].recv())
            if msg.get("id") == state["id"]:
                res = msg.get("result", {})
                if res.get("exceptionDetails"):
                    raise RuntimeError(str(res["exceptionDetails"]))
                return res.get("result", {}).get("value")
    ws_url = None
    for _ in range(30):
        try:
            targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{devtools_port}/json/list", timeout=2).read())
            pages = [t for t in targets if t["type"] == "page" and "index.html" in t.get("url", "")]
            if pages:
                ws_url = pages[0]["webSocketDebuggerUrl"]
                break
        except Exception:
            time.sleep(0.5)
    if not ws_url:
        proc.kill()
        raise RuntimeError("chrome devtools not up")
    state["ws"] = websocket.create_connection(ws_url, timeout=30)
    return proc, js

def run_tests(js):
    # ---------- FIX-06：默认选中第 1 课 + 开始练习三态同时成立 ----------
    js("window.__llTest.goto('courses')")
    js("window.__llTest.showCourseDetail(0)")
    check("FIX-06 打开课程默认第 1 课高亮",
          js("!!document.querySelector('#drawer-body .lesson-item[data-lesson=\"0\"].selected')"))
    check("FIX-06 activeLesson=第1课（未点任何课时）",
          js("window.__llTest.activeLesson === window.__llTest.courses[0].lessons[0]"))
    check("FIX-06 打开课程时 activeCourse 尚未建立",
          js("window.__llTest.activeCourse === null"))
    js("document.getElementById('drawer-start').click()")
    time.sleep(0.5)
    check("FIX-06 开始练习后 activeCourse=当前课程",
          js("window.__llTest.activeCourse === window.__llTest.courses[0]"))
    check("FIX-06 lessonStartAt>0",
          js("window.__llTest.lessonStartAt > 0"))
    check("FIX-06 完成按钮可见",
          js("document.getElementById('btn-finish-lesson').style.display !== 'none'"))
    check("FIX-06 课时横幅可见",
          js("document.getElementById('lesson-banner').style.display !== 'none'"))
    check("FIX-06 提示栏含课程已就绪+课程名",
          js("document.getElementById('mic-hint').textContent.includes('课程已就绪') && document.getElementById('mic-hint').textContent.includes(window.__llTest.courses[0].title)"))
    check("FIX-06 有「本课目标」系统消息",
          js("document.getElementById('chat-scroll').textContent.includes('本课目标')"))

    # ---------- FIX-05：跨课程残留清除 + 归属校验 ----------
    js("window.__llTest.showCourseDetail(0)")
    js("document.querySelector('#drawer-body .lesson-item[data-lesson=\"1\"]').click()")  # 选 A 课第 2 课
    check("FIX-05 点课时后选中第 2 课",
          js("!!document.querySelector('#drawer-body .lesson-item[data-lesson=\"1\"].selected')"))
    js("window.__llTest.showCourseDetail(1)")  # 切到课程 B，不点任何课时
    check("FIX-05 换课程后上一门课残留已清（activeCourse=null）",
          js("window.__llTest.activeCourse === null"))
    check("FIX-05 课程 B 默认选中第 1 课",
          js("window.__llTest.activeLesson === window.__llTest.courses[1].lessons[0]"))
    js("document.getElementById('drawer-start').click()")
    time.sleep(0.5)
    check("FIX-05 开始练习后课时归属校验通过（B课）",
          js("window.__llTest.isLessonOfCourse(window.__llTest.activeCourse, window.__llTest.activeLesson) && window.__llTest.activeCourse === window.__llTest.courses[1]"))
    check("FIX-05 横幅显示的是课程 B 的课（非残留）",
          js("document.getElementById('lesson-banner-goal').textContent.includes(window.__llTest.courses[1].lessons[0].title)"))
    check("归属校验：跨课课时判 false",
          js("window.__llTest.isLessonOfCourse(window.__llTest.courses[0], window.__llTest.courses[1].lessons[0]) === false"))

    # ---------- FIX-07a：结束会话 = 退出课程模式 ----------
    js("document.getElementById('btn-end').click()")
    time.sleep(2.2)  # btn-end 内有 1500ms 延时清理
    check("FIX-07 结束会话后课程态全清",
          js("window.__llTest.activeCourse === null && window.__llTest.activeLesson === null && window.__llTest.lessonStartAt === 0"))
    check("FIX-07 结束会话后完成按钮收起",
          js("document.getElementById('btn-finish-lesson').style.display === 'none'"))

    # ---------- FIX-07b：切场景 = 退出课程模式 ----------
    js("window.__llTest.showCourseDetail(0)")
    js("document.getElementById('drawer-start').click()")
    time.sleep(0.5)
    js("(()=>{const cs=[...document.querySelectorAll('#scene-chips .scene-chip')];const t=cs.find(c=>!c.classList.contains('active'));if(t)t.click();return !!t;})()")
    time.sleep(0.5)
    check("FIX-07 切场景后课程态全清",
          js("window.__llTest.activeCourse === null && window.__llTest.activeLesson === null && window.__llTest.lessonStartAt === 0"))

    # ---------- FIX-07c：完成本课 → 清态；不在课程时点完成 → 提示 ----------
    # FIX-03 口径：课时完成只由真实轮次触发（lessonRoundDone）——0 轮时完成按钮
    # 禁用（点不动、状态不变）；一轮真实回复后推 lesson_completed；再点「结束课时」收尾清态。
    # NEW-01 口径不变：完成推态后抽屉开着时保留课程态供用户看结果。
    js("window.__llTest.showCourseDetail(0)")
    js("document.getElementById('drawer-start').click()")
    time.sleep(0.5)
    check("FIX-03 0 轮完成按钮禁用（文案：还需 1 轮对话）",
          js("document.getElementById('btn-finish-lesson').disabled === true && document.getElementById('btn-finish-lesson').textContent.includes('还需 1 轮对话')"))
    js("document.getElementById('btn-finish-lesson').click()")  # 禁用按钮：click 不触发处理器
    time.sleep(0.3)
    check("FIX-03 0 轮点完成 → 状态不变（仍 lesson_active，不记完成）",
          js("window.__llTest.lessonState().phase === 'lesson_active'"))
    # 模拟一轮真实 LLM 回复（后端离线时 progress 走 localStorage 兜底）→ 课时完成推态
    js("window.__llTest.lessonRoundDone(0.2)")
    time.sleep(0.5)
    check("NEW-01 完成本课 → 状态机已退出或保留 lesson_completed",
          js("window.__llTest.lessonState().phase === 'idle' || window.__llTest.isLessonActive() === false"))
    check("NEW-01 完成本课 → 提示栏显示完成",
          js("document.getElementById('mic-hint').textContent.includes('已完成')"))
    check("FIX-03 一轮后完成按钮解禁（文案切为「结束课时」）",
          js("document.getElementById('btn-finish-lesson').disabled === false && document.getElementById('btn-finish-lesson').textContent.includes('结束课时')"))
    js("document.getElementById('btn-finish-lesson').click()")
    time.sleep(0.3)
    # FIX-R2-01 + FIX-03：完成后再点 = 「结束课时」收尾（补差值时长、清课程态，不再报错）
    check("FIX-07 完成后再点 → 课时收尾（无错误提示、课程态已清）",
          js("!document.body.textContent.includes('当前不在课程练习中') && window.__llTest.activeCourse === null"))

    # ---------- NEW-01：lessonMode 状态机（文档 4.1 验收） ----------
    # 注：前一段 FIX-07c 结束时抽屉仍开着（完成本课保留课程态供查看），
    # 先关抽屉并退出课程模式，从干净 idle 状态开始验证
    js("window.__llTest.closeCourseDrawer()")
    js("window.__llTest.exitLessonMode()")
    time.sleep(0.2)
    # 进入练习 → phase=lesson_active（startedAt>0）
    js("window.__llTest.goto('courses')")
    js("window.__llTest.showCourseDetail(0)")
    check("NEW-01 初始 idle",
          js("window.__llTest.lessonState().phase === 'idle'"))
    js("document.getElementById('drawer-start').click()")
    time.sleep(0.5)
    check("NEW-01 进入练习后 lesson_active",
          js("window.__llTest.lessonState().phase === 'lesson_active'"))
    check("NEW-01 courseIdx/lessonIdx 与 activeCourse/activeLesson 一致",
          js("window.__llTest.lessonState().courseIdx === window.__llTest.activeCourse.idx && window.__llTest.lessonState().lessonIdx === window.__llTest.activeLesson.idx"))
    check("NEW-01 startedAt>0",
          js("window.__llTest.lessonState().startedAt > 0"))
    check("NEW-01 isLessonActive()=true",
          js("window.__llTest.isLessonActive() === true"))
    # 归属校验拒绝：越界课时下标 → enterLesson 拒绝（返回 false）——
    # 此时 phase 已是 lesson_active（本段正在练习中），拒绝日志记录但状态不变
    check("NEW-01 越界课时被状态机拒绝（enterLesson=false）",
          js("(()=>{const c=window.__llTest.courses[0];const bad={idx:c.lessons.length};return window.__llTest.enterLesson(c,bad)===false;})()"))
    # 完成本课：FIX-03 先模拟一轮真实回复 → lesson_completed（提示栏「已完成」、按钮切「结束课时」）；
    # 再点「结束课时」收尾 → idle
    js("window.__llTest.lessonRoundDone(0.2)")
    time.sleep(0.5)
    check("NEW-01 完成本课 → 状态机已退出或保留 lesson_completed",
          js("['idle','lesson_completed'].includes(window.__llTest.lessonState().phase)"))
    check("NEW-01 完成本课 → 提示栏显示完成",
          js("document.getElementById('mic-hint').textContent.includes('已完成')"))
    # 再点完成按钮：FIX-R2-01 口径——lesson_completed 是「待收尾」态，再点 = 结束课时收尾，
    # 不再报「不在课程练习中」；收尾后状态机回 idle、课程态清
    js("document.getElementById('btn-finish-lesson').click()")
    time.sleep(0.3)
    check("NEW-01 完成后再点 → 课时收尾（phase=idle、无错误提示）",
          js("!document.body.textContent.includes('当前不在课程练习中') && window.__llTest.lessonState().phase === 'idle'"))
    # 安全退出幂等：idle 时 exitLessonMode 不崩、phase 仍 idle
    js("window.__llTest.exitLessonMode()")
    time.sleep(0.2)
    check("NEW-01 idle 退出幂等（phase 仍 idle）",
          js("window.__llTest.lessonState().phase === 'idle'"))
    # 状态切换日志可打印（文档验收第 6 点）
    log = js("window.__llTest.printStateLog()")
    check("NEW-01 状态切换日志非空且含 lesson_active",
          isinstance(log, list) and len(log) > 0 and any('lesson_active' in str(x) for x in log))

def main():
    port = _free_port()
    devtools = _free_port()
    ud = pathlib.Path(tempfile.mkdtemp(prefix="chrome-lesson-", dir=str(ROOT / "tools")))
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.3)

    proc = None
    try:
        proc, js = launch(port, devtools, ud)
        # 等页面就绪：测试桥挂出 + courses.json 加载完成
        ready = False
        for _ in range(40):
            try:
                if js("!!window.__llTest && window.__llTest.courses.length > 1"):
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(1)
        if not ready:
            print("  FAIL 页面未就绪（__llTest / courses 未加载）")
            FAIL.append("page-ready")
        else:
            run_tests(js)
    finally:
        srv.shutdown()
        if proc and proc.poll() is None:
            proc.kill()
        shutil.rmtree(ud, ignore_errors=True)

    print(f"\nPASS={len(PASS)} FAIL={len(FAIL)}")
    print("OVERALL:", "PASS" if not FAIL else "FAIL")
    sys.exit(0 if not FAIL else 1)

if __name__ == "__main__":
    main()
