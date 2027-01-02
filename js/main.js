/* SpeakThread — js/main.js（FIX-16，M4）：ESM 入口。
 * 职责：① 复刻 app.js 的页面导航/路由/角标/设置 tab 绑定（app.js:22-111）；
 *       ② 按依赖顺序引入全部模块（各模块自带顶层接线）；
 *       ③ 末尾执行启动序列（与 app.js 顶层调用的顺序一致：674→794→1617→1619→1639→3667→3988→4406→4420→4421）。
 * index.html 用 <script type="module" src="js/main.js"> 加载（module 天然 defer，DOM 已就绪）。
 * F4（2026-12-30，docs/04 阶段 F4）：goto() 的 8 段页面专属刷新块已搬入各 pages/*.js 的
 * export pageHook（逐字搬运），goto() 改为 PAGE_HOOKS 查表分发。启动序列 10 行保持显式
 * 顺序不动（拆分方案原文想拆它，但拆会引入求值顺序风险，本阶段不拆——见交付报告偏差说明）。 */
// MU-3（2026-12-29 多用户隔离）：auth.js 必须最先求值——它在模块顶层包装 window.fetch
// （注入 X-User-Token + 401 兜底），先于任何页面模块的裸 fetch。
import { ensureAuthGate } from './core/auth.js';
// R12（v0.7.24，§3.24.1/G1）：学习状态服务端为源——登录门完成后 hydrate
//（服务端更新则覆盖本地；服务端空则首次上传迁移），并重放离线待同步队列。
import { hydrateStateFromServer, replayPendingState } from './core/stateSync.js';
import { srsDueCount, srsTable, srsRecord, buildReviewDeck, loadReview } from './services/srs.js'; // F4：replaySrsQueue 随 vocab/home 页钩子走
import { loadLocalProgress, refreshStreak } from './services/progress.js';
import { loadModels } from './services/models.js';
import { showMicFallback, applyMicReadyState, setWarmState, warmState, micBtn, micHint, resetMicUi } from './services/stt.js'; // F4：pollWarm 随 chat 页钩子走；FIX-06：录音 UI 收口
import { grammarFeedback } from './services/llm.js';
// FIX-R2-14：courseProgressStats 不再被角标使用，移出导入（courses.js 仍是唯一口径来源）
import { closeCourseDrawer, courses, showCourseDetail, isLessonOfCourse, activeCourse, activeLesson, lessonStartAt, renderCoursesPage, pageHook as coursesPageHook } from './pages/courses.js';
import { initChatSession, pageHook as chatPageHook, exitLessonMode, bindLessonMode, syncFinishGate, lessonRoundDone } from './pages/chat.js';
// NEW-01：课程练习单一状态机（js/services/lessonMode.js）——启动序列注入 hooks 接线
//（bindLessonMode 经 chat 壳转发，避免 main↔courses 直接成环）
import { enterLesson, getState as lessonState, isLessonActive, printStateLog, lessonModeHooks } from './services/lessonMode.js';
// F3（2026-12-30）：chat.js 已拆为 js/pages/chat/ 四子模块；custom.js 改为直接
// import scene.js 的 scenes——ESM 模块图保证求值顺序，不再依赖下面两行的先后
import { initCustomUI } from './services/custom.js';
import { buildArchiveMd, buildArchiveJson, pageHook as historyPageHook } from './pages/history.js'; // F4：renderHistory 随 history 页钩子走
import { renderWordbook, loadWb, pageHook as wordbookPageHook } from './pages/wordbook.js';
import { renderVocab, startReview, restoreReviewBtn, vocab, pageHook as vocabPageHook } from './pages/vocab.js';
import { applyUserToUI, initHome, pageHook as homePageHook } from './pages/home.js'; // F4：refreshDailySentence/refreshTodayPlan 随 home 页钩子走
import './pages/report.js'; // FEAT-07：周报入口在模块顶层自行挂载，此处只为求值副作用
import { applySettingsToUI, reloadAiSettings, onSettingsTab, pageHook as settingsPageHook } from './pages/settings.js'; // F4：页面钩子走 settings 壳；2026-12-30：页内切 Tab（数据/关于）由 onSettingsTab 刷新
import { initShortcuts } from './core/shortcuts.js';
// NEW-02（2026-12-30 首跑体检向导）：首次登录弹体检遮罩；已完成/后端离线静默跳过
// 2026-12-30 用户需求：首页「体检向导」按钮 = 手动重开向导（忽略已完成标记）
import { maybeShowOnboarding, openOnboardingNow } from './core/onboarding.js';

// ---------- 页面切换（app.js:22-52 原样迁移） ----------
import { pageHook as listeningPageHook } from './pages/listening.js'; // 2026-12-29：听读练习页（学习模块）；F4：initListeningPage 随钩子走
import { pageHook as numbersPageHook } from './pages/numbers.js';   // v0.7.25（N1）：数字读法专项页；F4：initNumbersPage 随钩子走
import { pageHook as backendPageHook } from './pages/backend.js';   // 2026-12-29：后台页（启动窗口隐藏后的排障入口）；F4：renderBackendPage 随钩子走
// F4：页面自注册表——各页面模块导出 pageHook（{ id, enter }），本文件只查表分发。
// 错误隔离口径与原 goto() 一致：单个钩子抛错只 console.error，不打断导航（G-01 双保险）。
const PAGE_HOOKS = {
  chat: chatPageHook,
  history: historyPageHook,
  wordbook: wordbookPageHook,
  vocab: vocabPageHook,
  home: homePageHook,
  courses: coursesPageHook,
  listening: listeningPageHook,
  numbers: numbersPageHook,   // v0.7.25（N1）
  backend: backendPageHook,
  settings: settingsPageHook,
};
const navItems = document.querySelectorAll('.nav-item');
const pages = document.querySelectorAll('.page');

export function goto(page) {
  // R8 补修（评审 P2-02）：切页把主内容区滚动归零——旧版残留上一页的 scrollTop，
  // 新页标题可能停在视口外（实测 scrollTop 640→640、标题 -612px）
  const mainEl = document.querySelector('main.main');
  if (mainEl) mainEl.scrollTop = 0;
  // FIX-06 §A：抽屉是「课程页的子状态」，换页必须收起
  closeCourseDrawer();
  navItems.forEach(n => {
    const on = n.dataset.page === page;
    n.classList.toggle('active', on);
    // R8 WP4（AC-WP4-05）：当前项 aria-current="page"——读屏可感知所在页
    if (on) n.setAttribute('aria-current', 'page'); else n.removeAttribute('aria-current');
  });
  pages.forEach(p => p.classList.toggle('active', p.id === 'page-' + page));
  // F4：查 PAGE_HOOKS 表分发进入钩子（原 8 段页面专属块已搬入各 pages/*.js，逐字搬运）。
  // 单个钩子抛错只记错误、不打断导航；钩子内部原有的 try/catch 口径不变（双层隔离）。
  const hook = PAGE_HOOKS[page];
  if (hook) { try { hook.enter(); } catch (e) { console.error(e); } }
  // P0-2：每次切页都刷新侧边栏数字角标
  try { refreshNavBadges(); } catch (e) { console.error(e); }
  location.hash = page;
}

// ---------- P0-2 侧边栏角标（app.js:54-86 原样迁移）：只读现有数据源，不新增存储 ----------
export function refreshNavBadges() {
  const vb = document.getElementById('nav-badge-vocab');
  const wb = document.getElementById('nav-badge-wordbook');
  const cd = document.getElementById('nav-badge-courses');
  if (vb) {
    if (typeof srsDueCount === 'number' && srsDueCount > 0) { vb.textContent = srsDueCount; vb.hidden = false; }
    else { vb.hidden = true; }
  }
  if (wb) {
    const n = (loadWb().items || []).length;
    if (n > 0) { wb.textContent = n; wb.hidden = false; } else { wb.hidden = true; }
  }
  // FIX-R2-14：课程角标不再显示「未学完课程数」（新用户一进来就是橙色 19，
  // 制造焦虑且口径是内部实现）——徽标隐藏；完成度看课程页卡片即可
  if (cd) { cd.hidden = true; }
}

// ---------- P0-3 设置页 4 tab 切换（app.js:88-94） ----------
document.querySelectorAll('#set-tabs .tab-chip').forEach(b =>
  b.addEventListener('click', () => {
    document.querySelectorAll('#set-tabs .tab-chip').forEach(c => c.classList.remove('active'));
    b.classList.add('active');
    document.querySelectorAll('#page-settings .settings-pane').forEach(p =>
      p.classList.toggle('active', p.dataset.pane === b.dataset.pane));
    // 2026-12-30 修复：切到「数据」Tab 时刷新概览/用户管理、切到「关于」时回填用户信息
    //（原先只在进入设置页时按当时激活的 pane 渲染一次，切 Tab 后一直停在「读取中…」）
    try { onSettingsTab(b.dataset.pane); } catch (e) { console.error(e); }
  }));
// ---------- 侧边栏 / hash 路由 / data-goto（app.js:95-111） ----------
navItems.forEach(n => n.addEventListener('click', e => {
  e.preventDefault();
  // FIX-01（评审 F-1）：课程抽屉打开时点侧边栏 = 一次点击完成「关抽屉 + 跳转」。
  // goto() 内部已调 closeCourseDrawer()，这里显式先关保证 inert/遮罩立即解除，
  // 即使后续有人改动 goto 的关抽屉时机，导航行为也不退化。
  const dr = document.getElementById('course-drawer');
  if (dr && dr.classList.contains('open')) closeCourseDrawer();
  // R8 WP4：从「⋯」sheet 选页时顺手收起 sheet（sheet 项也带 nav-item 类，走同一绑定）
  const ms = document.getElementById('more-sheet');
  if (ms && !ms.hidden) closeMoreSheet();
  goto(n.dataset.page);
}));
// ---------- R8 WP4（AC-WP4-02）：≤640 px「⋯」sheet——点击/键盘可开合 ----------
// 遮罩点击 / Esc / 选页关闭；打开时焦点进第一项（WP4 §6.1-B.4 触屏可开可关）。
const moreBtn = document.getElementById('btn-more-nav');
const moreSheet = document.getElementById('more-sheet');
const moreMask = document.getElementById('more-sheet-mask');
function closeMoreSheet() {
  if (!moreSheet) return;
  moreSheet.hidden = true;
  if (moreMask) moreMask.hidden = true;
  if (moreBtn) moreBtn.setAttribute('aria-expanded', 'false');
}
if (moreBtn && moreSheet) {
  moreBtn.addEventListener('click', () => {
    const opening = moreSheet.hidden;
    moreSheet.hidden = !opening;
    if (moreMask) moreMask.hidden = !opening;
    moreBtn.setAttribute('aria-expanded', String(opening));
    if (opening) { const first = moreSheet.querySelector('.more-item'); if (first) first.focus(); }
    else moreBtn.focus();
  });
  if (moreMask) moreMask.addEventListener('click', closeMoreSheet);
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && moreSheet && !moreSheet.hidden) closeMoreSheet();
  });
}
// ---------- R8 WP4：≤640 px 聊天输入占位文案缩短（读屏/软键盘空间有限） ----------
const mqNarrow = window.matchMedia('(max-width: 640px)');
function applyNarrowPlaceholder() {
  const inp = document.getElementById('chat-input');
  if (!inp) return;
  inp.placeholder = mqNarrow.matches ? '说英语或打字…' : '也可以打字输入（Enter 发送）';
}
if (mqNarrow.addEventListener) mqNarrow.addEventListener('change', applyNarrowPlaceholder);
applyNarrowPlaceholder();
window.addEventListener('hashchange', () => {
  const p = location.hash.replace('#', '');
  // pm-round3：goto() 会写 location.hash，触发 hashchange 再进一次 goto——
  // 从首页点课程卡时第二次 goto 会把刚打开的抽屉关掉（closeCourseDrawer）。
  // 已在该页时跳过，只保留「外部改 hash / 手动改 URL」的真路由职责。
  const active = document.querySelector('.page.active');
  if (document.getElementById('page-' + p) && (!active || active.id !== 'page-' + p)) goto(p);
});
function routeFromHash() {
  const p = location.hash.replace('#', '');
  if (p && document.getElementById('page-' + p)) goto(p);
}
document.querySelectorAll('[data-goto]').forEach(el =>
  el.addEventListener('click', () => goto(el.dataset.goto)));
// NEW-02 手动体检入口（首页 header「体检向导」按钮）：始终弹遮罩，与首跑自动弹共用渲染
const btnOnb = document.getElementById('btn-onboarding');
if (btnOnb) btnOnb.addEventListener('click', () => { openOnboardingNow().catch(e => console.error(e)); });

// ---------- FEAT-06（M4）：全局快捷键 + 命令面板 ----------
initShortcuts();

// ---------- MU-3 登录门（2026-12-29 多用户隔离）：后端离线→直接放行；
// 无登录态/token 失效→弹用户选择遮罩并挂住启动序列（登录成功 reload 后重新求值）。
// 顶层 await 在 ESM 模块里合法：后续启动序列在用户选定之前不会发任何业务请求。
await ensureAuthGate();
// R12（v0.7.24）：先做状态 hydrate（await——首屏渲染前完成，「清空 localStorage
// → 刷新」后生词本/收藏/打卡/草稿/SRS 队列能直接恢复），再重放离线队列。
// 后端离线两者都静默跳过（hydrate 返回 'none'，重放保留队列等 online）。
await hydrateStateFromServer().catch(() => {});
await replayPendingState().catch(() => {});
// R12（v0.7.24，§3.24.2）：损坏自愈报告——后端本进程内若有「从备份恢复」事件，
// 启动时 toast 告知（不泄露内部路径；/api/recovery 为私有接口，未登录不会走到这）。
try {
  const rr = await fetch('/api/recovery');
  if (rr.ok) {
    const rj = await rr.json();
    const ev = Array.isArray(rj.recovery) ? rj.recovery : [];
    if (ev.length) toast(`🛠 有 ${ev.length} 个数据文件已从备份自动恢复`, 'info');
  }
} catch (_) { /* 后端离线：静默 */ }

// ---------- 启动序列（顺序与 app.js 顶层调用一致；G-01：全部依赖求值完毕后再执行） ----------
import { toast } from './core/dom.js'; // NEW-01：hooks 的 notify 回调需要（ESM import 提升，位置无关）
// NEW-01：lessonMode 状态机接线——hooks 注入页面回调（courseAt/renderPage/showDetail/exit/notify），
// courses.js 经 bindLessonMode 拿到 enterLesson（避免 courses↔session 循环依赖）。
// 必须在任何 goto() 之前完成（下方 routeFromHash 才进页面）。
lessonModeHooks({
  courseAt: (i) => courses[i] || null,
  renderPage: () => renderCoursesPage(),
  showDetail: () => { const dr = document.getElementById('course-drawer'); if (dr && dr.classList.contains('open')) { const s = lessonState(); if (s.courseIdx != null) showCourseDetail(s.courseIdx); } },
  exit: () => exitLessonMode(),
  notify: (msg) => { toast(msg, 'success'); },
  gate: () => syncFinishGate(), // FIX-03：进入课时时把「完成本课」按钮拉回禁用门槛态
});
bindLessonMode(enterLesson);
applyUserToUI();     // app.js:674
initHome();          // app.js:794（async，不 await——首屏渲染完成后自行刷新）
applySettingsToUI(); // app.js:1617
reloadAiSettings();  // app.js:1639
initCustomUI().catch(() => {}); // FEAT-08：自定义场景拉取失败不阻断启动（后台完成）
renderVocab();       // app.js:3667
renderWordbook();    // app.js:3988
loadModels();        // app.js:4406（进设置页模型库不再是空列表）
initChatSession();   // app.js:4420（C-04：刷新后恢复当前会话）
routeFromHash();     // app.js:4421（首屏按 hash 直达）
// NEW-02：首跑体检向导（async 不 await——遮罩是增量提示，不能阻塞首屏交互）
maybeShowOnboarding().catch(() => {});

// ---------- FIX-16：回归测试桥（仅供 tools/verify_p1p2.py / verify_round2.py） ----------
// app.js 时代函数与变量都在 window 上，verify 脚本按裸名调用；ESM 拆分后模块内部不再挂 window。
// 此处把回归所需的函数与只读状态挂出（可变状态经各模块导出的 setter 写入，见 setWarmState）。
// 生产用户路径不依赖本对象；测试全部改为 DOM 驱动后可整体移除本节。
// FIX-25（工程治理）：正式包不挂测试桥——仅本机地址且 URL 带 ?lltest=1 时才暴露
// （回归脚本的打开 URL 均已带该参数；普通用户/未来部署到局域网地址拿不到本对象）。
if (location.hostname === '127.0.0.1' && location.search.includes('lltest=1')) {
window.__llTest = {
  goto, refreshNavBadges,
  showMicFallback, applyMicReadyState, setWarmState, micBtn, micHint,
  resetMicUi,   // FIX-06：录音 UI 统一收口（回归断言兜底条/确认条/提示复位）
  srsRecord, buildReviewDeck, loadReview,
  grammarFeedback,
  startReview, restoreReviewBtn,
  buildArchiveMd, buildArchiveJson,
  showCourseDetail, closeCourseDrawer,
  // FIX-05/06/07 回归（tests/test_lesson_state.py）：课程态只读快照 + 归属校验 + 退出函数
  isLessonOfCourse, exitLessonMode,
  // NEW-01 回归：lessonMode 状态机——只读快照 + 调试日志（文档验收「状态切换日志可打印」）
  lessonState: () => lessonState(),
  isLessonActive, printStateLog,
  enterLesson,
  // FIX-03 回归：模拟一轮真实 LLM 回复（完成只由真实轮次触发；后端离线时
  // progress 走 localStorage 兜底，课时完成链路仍可端到端验证）
  lessonRoundDone,
  refreshStreak,   // FIX-27 回归：断签/恢复文案验证需手动触发重渲染
  get activeCourse() { return activeCourse; },
  get activeLesson() { return activeLesson; },
  get lessonStartAt() { return lessonStartAt; },
  get srsTable() { return srsTable; },   // export let：会被 refreshSrsDue 重赋值，须 getter 取实时值
  get vocab() { return vocab; },
  get warmState() { return warmState; },
  get courses() { return courses; },     // export let：courses.json 异步加载后重赋值
};
}