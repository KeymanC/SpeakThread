/* SpeakThread — js/services/lessonMode.js（NEW-01，文档 4.1 课程练习闭环单一状态机）。
 *
 * 背景（评审 2.5 节）：课程练习的「进行中」状态过去由散落变量拼出来
 * （courses.js 的 activeCourse/activeLesson/lessonStartAt、session.js 的 finishBtn、
 * render.js 的横幅各自为政）→ 串课 / 假入口 / 结束还在记。本模块把状态收成
 * 一个显式状态机，对外只暴露 5 个函数，渲染面全部由 getState() 派生。
 *
 * 状态流（文档 4.1）：
 *   idle → lesson_active(courseIdx, lessonIdx, startedAt) → lesson_completed
 *        → course_completed → idle
 *
 * 数据兼容（文档 4.1 第 5 点）：沿用现有 day.lessons{courseIdx:{lessonIdx:count}}
 * 结构不变；本模块额外记 startedAt 供「完成本课」算真实用时。
 *
 * 依赖方向：本模块不 import 任何页面模块（零循环依赖）。页面接线走回调注入
 * （lessonModeHooks，由 main.js 启动序列注入——ESM 求值顺序保证先于任何 goto）。
 */

// ---------- 状态 ----------
const S = {
  phase: 'idle',            // 'idle' | 'lesson_active' | 'lesson_completed' | 'course_completed'
  courseIdx: null,          // 课程在 courses[] 里的下标
  lessonIdx: null,          // 课时下标
  startedAt: 0,             // 进入 lesson_active 的时间戳（ms）
  exitReason: '',           // 最近一次退出原因（'manual'|'left-session'|'scene-switch'|'restore'|'completed'|''）
  lastTransitions: [],      // 状态切换日志（调试用，最多留 20 条）
  // FIX-03（文档 2026-12-30）：真实轮次计数 + 已上报分钟——
  // 完成只由真实轮次触发（lessonRoundDone），收尾按钮只补差值时长，防双计
  realReplies: 0,
  minsReported: 0,
};
const MAX_LOG = 20;

// ---------- 页面注入的回调（避免循环依赖；main.js 启动序列注入） ----------
const hooks = {
  courseAt: () => null,     // courseIdx → courses[courseIdx]
  renderPage: () => {},     // 刷新课程页列表
  showDetail: () => {},     // 刷新课程详情抽屉（开着时）
  exit: () => {},           // 退出课程模式（清 prompt/横幅/按钮/话筒提示——session.js 的 exitLessonMode）
  notify: () => {},         // toast/notice
  gate: () => {},           // FIX-03：进入课时后同步「完成本课」按钮门槛态（session.js syncFinishGate）
};
export function lessonModeHooks(h) { Object.assign(hooks, h || {}); }

// R8 WP2：旁路刷新完成按钮门槛（目标句跟读比对后调用——gate 回调由 main.js 注入）
export function noteGateTick() { if (typeof hooks.gate === 'function') hooks.gate(); }

function logTransition(from, to, extra) {
  S.lastTransitions.push({ from, to, at: Date.now(), ...(extra || {}) });
  if (S.lastTransitions.length > MAX_LOG) S.lastTransitions.shift();
}

// ---------- 对外 5 函数（文档 4.1） ----------

// 进入某课某课时：写 courseIdx/lessonIdx/startedAt，phase=lesson_active。
// 归属校验：lessonIdx 必须在课程课时范围内，否则拒绝进入（防串课/假入口）。
// course 传课程对象（需带 idx 与 lessons 数组）。
export function enterLesson(course, lesson) {
  const idx = course && Number.isInteger(course.idx) ? course.idx : null;
  const total = course && Array.isArray(course.lessons) ? course.lessons.length : 0;
  const lIdx = lesson && Number.isInteger(lesson.idx) ? lesson.idx : null;
  if (idx == null || lIdx == null || !(lIdx >= 0 && lIdx < total)) {
    // 归属校验失败 → 记一条拒绝日志，状态保持 idle（假入口消失）
    logTransition(S.phase, 'rejected', { courseIdx: idx, lessonIdx: lIdx });
    return false;
  }
  const prev = S.phase;
  S.phase = 'lesson_active';
  S.courseIdx = idx;
  S.lessonIdx = lIdx;
  S.startedAt = Date.now();
  S.exitReason = '';
  // FIX-03：进入课时清零真实轮次/已报分钟（上一课时的计数不延续）
  S.realReplies = 0;
  S.minsReported = 0;
  logTransition(prev, 'lesson_active', { courseIdx: idx, lessonIdx: lIdx });
  if (typeof hooks.gate === 'function') hooks.gate(); // 完成按钮回到「还需 1 轮对话」禁用态
  return true;
}

// 课时完成：phase=lesson_completed。
// 课程全部课时完成（dayMap 里该课每个课时都有完成标记）→ 连带推 course_completed
// 并通知退出（真实用时上报仍由 session.js 的既有口径做——本模块只管状态）。
// dayMap = day.lessons 的该课 map（{"0":1,...}），由调用方传入（同源检查不读缓存）。
export function completeLesson(courseIdx, lessonIdx, dayMap) {
  if (S.phase !== 'lesson_active' || S.courseIdx !== courseIdx || S.lessonIdx !== lessonIdx) return false;
  S.phase = 'lesson_completed';
  logTransition('lesson_active', 'lesson_completed', { courseIdx, lessonIdx });
  const map = dayMap || {};
  const c = hooks.courseAt(courseIdx);
  const total = c && Array.isArray(c.lessons) ? c.lessons.length : 0;
  const allDone = total > 0 && Array.from({ length: total }, (_, i) => (map[String(i)] || 0) > 0).every(Boolean);
  if (allDone) {
    S.phase = 'course_completed';
    logTransition('lesson_completed', 'course_completed', { courseIdx });
    hooks.notify(`🎉 「${(c && c.title) || ''}」全部课时完成！`);
    hooks.exit('completed');
    hooks.renderPage();
    hooks.showDetail();
    return true;
  }
  // FIX-R2-01：单课完成必须有正反馈（原来静默，UI 仍停在"练习中"，按钮点击反而报错）
  const l = c && Array.isArray(c.lessons) ? c.lessons[lessonIdx] : null;
  hooks.notify(`✅ 本课已完成：${(l && l.title) || ''}（可继续练习，点「结束课时」收尾）`);
  hooks.renderPage();
  hooks.showDetail();
  return false;
}

// 课程完成：phase=course_completed（计真实用时由 session.js finishBtn 路径做，
// 上报仍走既有 reportProgress 口径）。
export function completeCourse() {
  if (S.phase === 'idle') return false;
  const prev = S.phase;
  S.phase = 'course_completed';
  logTransition(prev, 'course_completed', { courseIdx: S.courseIdx });
  return true;
}

// 任意时刻安全退出：会话结束、切场景、恢复存档都调它（文档 4.1 第 3 点）。
// 幂等：idle 时调用是 no-op。退出后 phase 回 idle。
export function exitLesson(reason) {
  if (S.phase === 'idle') return false;
  const prev = S.phase;
  S.exitReason = String(reason || 'manual');
  S.phase = 'idle';
  S.courseIdx = null;
  S.lessonIdx = null;
  S.startedAt = 0;
  // FIX-03：退出清零轮次/已报分钟——重进课时 0 轮时按钮恢复禁用
  S.realReplies = 0;
  S.minsReported = 0;
  logTransition(prev, 'idle', { reason: S.exitReason });
  return true;
}

// 只读快照：渲染面（横幅/完成按钮/提示栏/场景切换入口）全部由它派生。
// send() 只读 isLessonActive() 判断是否在课程练习中（文档 4.1 第 4 点）。
export function getState() {
  return { phase: S.phase, courseIdx: S.courseIdx, lessonIdx: S.lessonIdx, startedAt: S.startedAt, exitReason: S.exitReason,
           realReplies: S.realReplies, minsReported: S.minsReported }; // FIX-03
}
export function isLessonActive() { return S.phase === 'lesson_active'; }
// FIX-R2-01：lesson_completed = 本课已记完成、会话尚未收尾——UI 必须消费这个态，不能当 idle
export function isLessonCompleted() { return S.phase === 'lesson_completed'; }
export function isLessonEngaged() { return S.phase === 'lesson_active' || S.phase === 'lesson_completed'; }

// FIX-03：真实轮次计数（每轮真实 LLM 回复 +1；进入/退出课时清零）
export function noteRealReply() { S.realReplies += 1; return S.realReplies; }
/** 本课时已上报的分钟数（首轮回复上报的 roundMins 累计进去，收尾只补差值） */
export function lessonStats() { return { realReplies: S.realReplies, minsReported: S.minsReported, startedAt: S.startedAt }; }
export function noteMinsReported(m) { S.minsReported = Math.max(S.minsReported, +(m || 0)); }

// 调试：状态切换日志（文档验收「状态切换日志可打印」）——main.js 测试桥挂出
export function printStateLog() {
  return S.lastTransitions.map(t => `${t.from} → ${t.to} @${new Date(t.at).toLocaleTimeString()} ${t.courseIdx != null ? `course=${t.courseIdx} lesson=${t.lessonIdx}` : ''}${t.reason ? ` reason=${t.reason}` : ''}`);
}

// 供测试桥：直接覆写状态（仅 __llTest 路径使用，生产不挂）
export function _setState(phase, courseIdx, lessonIdx, startedAt) {
  const prev = S.phase;
  S.phase = phase; S.courseIdx = courseIdx; S.lessonIdx = lessonIdx; S.startedAt = startedAt || 0;
  logTransition(prev, phase, { courseIdx, lessonIdx });
}