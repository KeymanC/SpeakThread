/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { esc, hl, setHlQuery, toast } from './../core/dom.js';
import { apiPost, TIMEOUT } from './../core/api.js'; // R8 WP2：小测提交/证据结课走统一 POST 封装
import { safeParse, setJSON, COURSES_CACHE_KEY, FAV_KEY } from './../core/store.js';
import { notifyStateWrite } from './../core/stateSync.js'; // R12（v0.7.24）：收藏写后防抖推服务端
import { FALLBACK_VOCAB } from './../data/fallback-vocab.js';
import { goto } from './../main.js';
import { abortPendingReply, activeScene, addMsg, chatScroll, ensureSceneTab, greetFor, history, input, resetLessonPrompt, sceneChips, setLessonPrompt, syncConfigBar, syncPeerHeader } from '././chat.js';
import { archiveCurrentSession, chatKey } from '././history.js';
import { initHome, renderHome } from '././home.js';
import { rebuildVocabIdx, renderVocab, setVocabList } from '././vocab.js';
import { renderWordbook, wbAddWord } from '././wordbook.js';
import { resetReplyIdx } from './../services/llm.js';
import { loadLocalProgress, refreshHomeProgress } from './../services/progress.js';
import { micHint, setMicIdleHint } from './../services/stt.js'; // FIX-22：进课时登记提示文案
import { attachScorePanel, recordAndScore } from './../services/practice.js';
import { ttsSpeakBtn } from './../services/tts.js';
import { slowPlaybackRate } from './../services/settings/voice.js'; // 2026-12-30：🐢 慢速倍率走「慢速播放速度」设置（0.75×/0.5×）
// FEAT-01：Lesson Debrief——跟读分数跟踪 / 课时记录查询 / 成果卡渲染（本模块只借函数，无求值依赖）
import { noteLessonScore, clearScoreTrack, fetchLessonRuns, showLessonDebrief, shortDate } from './chat/lessonDebrief.js';
import { noteGateTick } from './../services/lessonMode.js'; // R8 WP2：目标句跟读比对后刷新完成按钮门槛（lessonMode 零依赖，无环）

// 2026-12-29（用户要求）：课时改为折叠卡片——默认只显示「编号 + 标题」一行，
// 点展开图标后按「目标 / 核心句型（可朗读·可跟读比对）/ 生词（可朗读）/ 情景对话」分区呈现。
const openLessons = new Set();        // 已展开课时（courseKey:lessonIdx，跨重渲染保留）
let openCourseKey = null;             // 当前抽屉课程 key（课程 id 优先，退回下标）
let activeLessonEl = null;            // 当前选中的课时行（.selected 高亮）
export function courseKeyOf(c) { return c.id != null ? String(c.id) : String(c.idx); }


// FE-02（M4）：课程单一数据源——不再内嵌 FALLBACK_COURSES。
// 初始值 = 上次成功加载的缓存（lingoleap-courses-cache）；无缓存且加载失败时
// 课程页/首页显示「加载失败，重试」。
function normalizeCourses(rawList) {
  return (Array.isArray(rawList) ? rawList : []).map((c, i) => ({
    ...c,
    idx: i,
    lessons: (Array.isArray(c.lessons) ? c.lessons : []).map((l, j) => ({ ...l, idx: j })),
    lessonsCount: c.lessons ? c.lessons.length : 0,
    minsPer: c.lessons ? Math.round(c.lessons.reduce((a, l) => a + (l.mins || 0), 0) / c.lessons.length) : 0,
  }));
}
function readCoursesCache() {
  try { return normalizeCourses(JSON.parse(localStorage.getItem(COURSES_CACHE_KEY) || 'null')); }
  catch (_) { return []; }
}
export let courses = readCoursesCache();
let coursesLoadFailed = false; // 本次 /data/courses.json 加载失败且无缓存可用
export function retryLoadCourses() { // 「加载失败，重试」按钮入口
  dataPromise = null;
  coursesLoadFailed = false;
  loadData();
}
// H-01 loadData 去重：用「进行中的 Promise」替代布尔锁——
// 旧版 dataLoaded 先置 true 再 await，initHome 里的第二次 loadData() 立即返回，
// renderHome() 拿到的是兜底数据且真实数据回来后无人重渲染首页
export let dataPromise = null;
export function loadData() {
  if (dataPromise) return dataPromise;  // 已在加载/已加载 → 复用同一个 Promise
  dataPromise = (async () => {
    try {
      const r = await fetch('/data/courses.json');
      const d = await r.json();
      if (d.courses && d.courses.length) {
        courses = normalizeCourses(d.courses);
        setJSON(COURSES_CACHE_KEY, d); // 每次成功加载都更新缓存（下次启动/断网可回退）
      }
    } catch (_) {}
    if (!courses.length) coursesLoadFailed = true; // 无缓存且加载失败 → 渲染重试提示
    try {
      const r = await fetch('/data/vocab.json');
      const d = await r.json();
      if (d.words && d.words.length) { setVocabList(d.words); }
    } catch (_) {}
    rebuildVocabIdx(); // 兜底词表也建索引（加载失败时 vocab=FALLBACK_VOCAB）
    // 数据就绪后重渲染：词汇卡 + 生词本 + 首页推荐 + 课程页列表
    // （旧版只重渲染词汇卡，首页/课程页永远停在兜底数据上）
    renderVocab();
    renderWordbook(); // W-01：vocab.json 就绪后回填生词本旧条目的释义/分类并重渲染
    renderHome();
    renderCoursesPage();
  })();
  return dataPromise;
}
export const courseGrid = document.getElementById('course-list');
export const homeCourses = document.getElementById('home-courses');
export function courseCard(c, idx) {
  const totalLessons = c.lessons ? c.lessons.length : (c.lessonsCount || 0);
  const perMin = c.minsPer || (c.mins || 12);
  // K-01：进度用纯函数算好拼进模板（不再对字符串链式调用、不再按 DOM 反查）
  const st = courseProgressStats(c);
  // P0-2.3：收藏 ⭐ 角标（localStorage 'lingoleap-fav'，与生词本同款做法）
  const favOn = isFav(c) ? ' on' : '';
  // 审查修复（中）：动态文本经 esc() 转义；封面底色白名单校验（防注入）
  // P2 修复：原正则只放行 #hex，而 courses.json 全是 linear-gradient(...)
  // → 所有封面都退化为兜底色。现在放行「deg + 两个 hex 色」的标准渐变形态。
  const bgRaw = String(c.bg || '');
  const bg = /^#[0-9a-fA-F]{3,8}$/.test(bgRaw) ||
    /^linear-gradient\(\s*\d{1,3}deg\s*,\s*#[0-9a-fA-F]{3,8}\s*,\s*#[0-9a-fA-F]{3,8}\s*\)$/.test(bgRaw)
    ? bgRaw : 'var(--panel-2)';
  // R8 WP4（§6.1-D 课程卡去嵌套）：外层不再 role=button/tabindex——卡片内已有原生
  // 按钮（封面「查看详情」/收藏 ⭐），键盘用户 Tab 到封面按钮即可打开抽屉；
  // 「button 套 button」的非法嵌套与焦点陷阱一并消除。鼠标点击整卡仍走同一路径。
  return `<div class="course-card" data-idx="${idx}">
    <button class="fav-star${favOn}" data-fav="${idx}" title="${favOn ? '取消收藏' : '收藏'}" aria-label="${favOn ? '取消收藏' : '收藏'} ${esc(c.title)}">⭐</button>
    <button class="course-cover" data-open="${idx}" style="background:${bg}" title="查看详情" aria-label="查看 ${esc(c.title)} 的课程详情（共 ${totalLessons} 课）">
      <span class="course-cover-emoji">${esc(c.emoji)}</span>
      <span class="course-cover-more">查看详情 ⌄</span>
    </button>
    <div class="course-body">
      <div class="course-title">${hl(c.title)}</div>
      <div class="course-sub">${hl(c.sub)}</div>
      <div class="course-meta">
        <span class="tag ${esc(c.tag)}">${hl(c.tagText)}</span>
        <span>${totalLessons} 课 · ${perMin} 分钟/课</span>
      </div>
      <div class="course-progress" data-course="${idx}">
        <div class="progress-track"><div class="progress-bar" style="width:${st.pct}%"></div></div>
        <div class="progress-text">${st.done} / ${st.total} 课完成${st.finished ? ' <span class="course-done-badge">✅ 已完成</span>' : ''}</div>
      </div>
    </div></div>`;
}
export function renderCourses(list) {
  // data-idx 用课程在全量 courses 里的原始下标（筛选后下标会把详情错位，如旅行→咖啡馆）
  // K-01：courseCard 返回字符串，不能再链式 .withProgress()（此前 TypeError 导致课程页空白）
  let html;
  if (coursesLoadFailed && !list.length) {
    // FE-02：课程数据加载失败且无缓存 → 「加载失败，重试」（不再静默显示兜底课程）
    html = '<div class="empty-tip load-fail">课程数据加载失败 🐾 ' +
      '<button class="btn btn-ghost btn-sm" id="btn-courses-retry">重试</button></div>';
  } else if (list.length) {
    html = list.map(c => courseCard(c, courses.indexOf(c))).join('');
  } else {
    html = '<div class="empty-tip">该分类下暂无课程 🐾</div>';
  }
  courseGrid.innerHTML = html;
  const rb = document.getElementById('btn-courses-retry');
  if (rb) rb.addEventListener('click', retryLoadCourses);
  bindCourseClicks();
}
// K-03：按当前筛选分类渲染课程页列表（进课程页 / 数据就绪 / 完成课时后调用，进度条跟随最新 lessons）
// 产品建议 1.4：分类 + 难度双筛选（难度读 courses.json 现有 tag 字段）
export function renderCoursesPage() {
  const active = document.querySelector('#course-filter .fchip.active');
  const cat = active ? active.dataset.cat : 'all';
  const activeTag = document.querySelector('#course-tag-filter .fchip.active');
  const tag = activeTag ? activeTag.dataset.tag : 'all';
  // 产品建议 2.3：课程内搜索（课程名/简介/分类标签/课时标题，不区分大小写）
  // FEAT-04：渲染前设 hlQuery，命中词在卡片标题/简介/标签里以 <mark> 高亮
  setHlQuery(courseQuery);
  const list = courses.filter(c =>
    (cat === 'all' || c.cat === cat) && (tag === 'all' || c.tag === tag) &&
    (!courseQuery ||
      String(c.title).toLowerCase().includes(courseQuery) ||
      String(c.sub || '').toLowerCase().includes(courseQuery) ||
      String(c.tagText || '').toLowerCase().includes(courseQuery) ||
      (c.lessons || []).some(l => String(l.title || '').toLowerCase().includes(courseQuery))));
  renderCourses(list);
}

// F-2/K-01 课程进度统计（纯函数）：每门课课时完成数 → 进度条百分比。
// 口径：后端 day.lessons 按课程下标累加（dict {"0": {"2": 1}}）；读本地缓存
// （refreshHomeProgress 会把后端数据同步进 localStorage，保证进度条跟随更新）。
// 审查修复（中-6）：day 可外部传入复用——renderHome/renderCourses 每卡都调本函数，
// 原实现每卡都 loadLocalProgress() 全量 parse（12 卡 = 24 次 parse/轮渲染）
export function courseProgressStats(c, day) {
  day = day || (loadLocalProgress().day || {});
  const map = ((day.lessons || {})[String(c.idx)]) || {};
  const total = (c.lessons || []).length || c.lessonsCount || 0;
  // 评审BUG-06（P1-1）：完成度按「去重课时」统计——同一课时练 N 轮只算 1 课完成，
  // 不再把次数累加封顶（旧口径 31 轮 → 显示 6/6 假完成）；越界课时下标不计
  const done = total
    ? Object.keys(map).filter(k => {
        const i = Number(k);
        return Number.isInteger(i) && i >= 0 && i < total && (map[k] || 0) > 0;
      }).length
    : Object.keys(map).filter(k => (map[k] || 0) > 0).length;
  return { done, total, finished: total > 0 && done >= total, pct: total ? Math.min(100, Math.round((done / total) * 100)) : (done ? 100 : 0) };
}
export const courseFilter = document.getElementById('course-filter');
courseFilter.querySelectorAll('.fchip').forEach(el =>
  el.addEventListener('click', () => {
    courseFilter.querySelectorAll('.fchip').forEach(c => c.classList.remove('active'));
    el.classList.add('active');
    // 切分类时收起旧详情抽屉（避免残留错位详情）
    closeCourseDrawer();
    clearActiveLesson(); // FIX-05/06/07：口径统一——三个课程态一起清
    renderCoursesPage(); // 1.4：走统一双筛选（分类 + 难度）
  }));
// 产品建议 1.4：难度筛选 chips（全部难度/入门/进阶/挑战 → courses.json 的 tag 字段）
export const courseTagFilter = document.getElementById('course-tag-filter');
if (courseTagFilter) courseTagFilter.querySelectorAll('.fchip').forEach(el =>
  el.addEventListener('click', () => {
    courseTagFilter.querySelectorAll('.fchip').forEach(c => c.classList.remove('active'));
    el.classList.add('active');
    closeCourseDrawer();
    clearActiveLesson(); // FIX-05/06/07：口径统一——三个课程态一起清
    renderCoursesPage();
  }));
// A11Y-01：所有筛选 chips 键盘可达——聚焦后 Enter/空格触发 click（chips 是静态 HTML，一次性绑定）
document.querySelectorAll('.fchip').forEach(el => {
  if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '0'); // 动态渲染的 chips 兜底
  el.addEventListener('keydown', e => {
    if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar') { e.preventDefault(); el.click(); }
  });
});
// 产品建议 2.3：课程内搜索（匹配课程名/分类标签/课时标题，不区分大小写）
export let courseQuery = '';
export const courseSearch = document.getElementById('course-search');
if (courseSearch) courseSearch.addEventListener('input', () => {
  courseQuery = courseSearch.value.trim().toLowerCase();
  renderCoursesPage();
});
// 产品建议 2.3：课程收藏 ⭐（localStorage，与生词本同款做法）
export { FAV_KEY }; // FE-01：lingoleap:fav
export let favList = safeParse(FAV_KEY, []);
// 审查修复（中）：收藏以课程 id 为键（courses.json 增删/重排不再错位挂星）；
// 旧数字条目按课程下标兼容识别
export function favKeyOf(c) { return c.id != null ? String(c.id) : String(c.idx); }
export function isFav(c) { return favList.some(v => String(v) === favKeyOf(c) || String(v) === String(c.idx)); }
export function favToggle(idx) {
  const c = courses[idx];
  if (!c) return;
  const key = favKeyOf(c);
  const i = favList.findIndex(v => String(v) === key || String(v) === String(c.idx));
  if (i >= 0) favList.splice(i, 1); else favList.push(key);
  localStorage.setItem(FAV_KEY, JSON.stringify(favList));
  notifyStateWrite(); // R12（v0.7.24）：收藏入 /api/state 同步
  renderCoursesPage();
  // 审查修复（中）：首页推荐卡上的星同步刷新（原只刷课程页，首页星保持旧状态）
  const hc = document.getElementById('home-courses');
  if (hc && hc.children.length) renderHome();
}
// ---------- P0-4 课程详情：右侧抽屉（滑入，遮罩/✕/Esc 关闭；练习按钮常驻底部） ----------
export const drawer = document.getElementById('course-drawer');
export const drawerMask = document.getElementById('drawer-mask');
export let lastCourseTrigger = null; // FIX-06 §A：打开抽屉前的焦点元素，关闭时归还
export function openCourseDrawer() {
  lastCourseTrigger = document.activeElement;
  drawer.classList.add('open'); drawerMask.hidden = false;
  drawer.setAttribute('aria-modal', 'true');          // FIX-06 §A：抽屉按模态弹层处理
  drawer.setAttribute('aria-hidden', 'false');        // FIX-27：打开时恢复可访问性
  document.body.classList.add('drawer-open');
  const main = document.querySelector('.main');
  if (main) main.inert = true;                        // Tab 焦点不逃出抽屉（主区整块 inert）
  const closeBtn = document.getElementById('drawer-close');
  if (closeBtn && typeof closeBtn.focus === 'function') closeBtn.focus();
}
export function closeCourseDrawer() {
  drawer.classList.remove('open'); drawerMask.hidden = true;
  drawer.removeAttribute('aria-modal');
  drawer.setAttribute('aria-hidden', 'true');         // FIX-27：合上时对读屏隐藏
  document.body.classList.remove('drawer-open');
  const main = document.querySelector('.main');
  if (main) main.inert = false;
  // 焦点归还触发元素（若还在文档里，例如抽屉随筛选收起）
  if (lastCourseTrigger && document.contains(lastCourseTrigger)) {
    try { lastCourseTrigger.focus(); } catch (_) {}
  }
  lastCourseTrigger = null;
}
drawerMask.addEventListener('click', closeCourseDrawer);
document.getElementById('drawer-close').addEventListener('click', closeCourseDrawer);
document.addEventListener('keydown', e => { // Esc 关闭抽屉
  if (e.key === 'Escape' && drawer.classList.contains('open')) closeCourseDrawer();
});
export let activeLesson = null; // 当前选中的课时（进入聊天时注入 prompt）
// ESM import 绑定只读：chat.js 不能直接写 activeCourse/activeLesson，走这个 setter
// FIX-05/06/07：课程态唯一出口——activeCourse/activeLesson/lessonStartAt 三个一起清
export function clearActiveLesson() {
  activeCourse = null; activeLesson = null; lessonStartAt = 0;
  // NEW-01：状态机同步退出由 session.js 的 exitLessonMode 统一做（smExit('manual')），
  // 此处只清本地课程态——避免本模块 import 状态机成环
}
// K-03：课程完成闭环——记录当前课程与开始时间，「完成本课」时算真实用时上报
export let activeCourse = null;
export let lessonStartAt = 0;
// FIX-05/06/07：课程态唯一入口——三个变量必须同时写，杜绝「A 课的 course + B 课的 lesson」
// NEW-01：同时推 lessonMode 状态机（phase=lesson_active + startedAt）。
// enterLesson 由 main.js 启动序列注入（本模块不直接 import 状态机进入函数，避免循环依赖）。
let smEnter = null;
export function bindLessonMode(enterFn) { smEnter = enterFn; }
export function setActiveLesson(course, lesson) {
  activeCourse = course || null;
  activeLesson = lesson || null;
  lessonStartAt = Date.now();
  // NEW-01：状态机同步进入 lesson_active（归属校验由状态机再做一次，拒绝时记日志）
  if (smEnter && course && lesson) smEnter(course, lesson);
}
// FIX-05：归属校验——lesson 必须在 course.lessons 里才算「在课程练习中」
export function isLessonOfCourse(course, lesson) {
  return !!(course && lesson && Array.isArray(course.lessons) && course.lessons.includes(lesson));
}

// 2026-12-29（用户要求）：课时折叠卡片——默认只显示「编号 + 标题 + 时长 + 展开图标」一行，
// 点图标展开后按「学习目标 / 核心句型 / 生词 / 情景对话」分区呈现（含朗读与跟读比对按钮）。
export function lessonCardHtml(c, l, i, map, open) {
  const done = (map[String(i)] || 0) > 0;
  const key = `${courseKeyOf(c)}:${i}`;
  // 核心句型：每句一组「朗读 🔊 / 慢速 🐢 / 跟读比对 🎤」+ 中文翻译
  // 2026-12-30（用户要求）：courses.json 每课带 sentences_zh/words_zh/script_zh，句型/生词/对话附中文
  const sentZh = Array.isArray(l.sentences_zh) ? l.sentences_zh : [];
  const sentencesHtml = (l.sentences || []).map((s, si) =>
    `<div class="lesson-sent">
      <span class="lesson-sent-text">${esc(s)}${sentZh[si] ? `<span class="lesson-sent-zh">${esc(sentZh[si])}</span>` : ''}</span>
      <span class="lesson-sent-btns">
        <button class="btn btn-ghost btn-sm l-btn" data-l-speak data-text="${esc(s)}" title="朗读这句">🔊</button>
        <button class="btn btn-ghost btn-sm l-btn" data-l-speak data-slow="1" data-text="${esc(s)}" title="按「慢速播放速度」设置慢速朗读">🐢</button>
        <button class="btn btn-ghost btn-sm l-btn" data-l-shadow data-text="${esc(s)}" title="跟读并对齐转写">🎤</button>
      </span>
    </div>`).join('') || '<span class="lesson-empty">—</span>';
  const wordZh = Array.isArray(l.words_zh) ? l.words_zh : [];
  const wordsHtml = (l.words || []).map((w, wi) =>
    `<button class="lesson-word" data-l-word data-word="${esc(w)}" title="点击朗读${wordZh[wi] ? ' · ' + esc(wordZh[wi]) : ''}">${esc(w)}${wordZh[wi] ? ` <span class="lesson-word-zh">${esc(wordZh[wi])}</span>` : ''} <span class="lesson-word-ico">🔊</span></button>`).join('') || '<span class="lesson-empty">—</span>';
  // 情景对话：按说话人分行（脚本行形如 "Barista: xxx"），每行附中文翻译（script_zh 行对齐）
  const scriptZh = Array.isArray(l.script_zh) ? l.script_zh : [];
  const scriptHtml = String(l.script || '').split(/\r?\n/).map((line, li) => {
    const m = String(line).match(/^([^:]{1,24}):\s*(.+)$/);
    return m
      ? `<div class="lesson-script-line"><span class="lesson-script-who">${esc(m[1])}</span><span class="lesson-script-say">${esc(m[2])}${scriptZh[li] ? `<span class="lesson-script-zh">${esc(scriptZh[li].replace(/^[^：:]{1,24}[：:]\s*/, ''))}</span>` : ''}</span></div>`
      : `<div class="lesson-script-line"><span class="lesson-script-say">${esc(line)}</span></div>`;
  }).join('') || '<span class="lesson-empty">—</span>';
  return `<div class="lesson-item${done ? ' done' : ''}${open ? ' expanded' : ''}" data-lesson="${i}" tabindex="0" role="button" aria-pressed="false" aria-label="第 ${i + 1} 课：${esc(l.title)}（${l.mins || 12} 分钟），回车选中该课">
    <div class="lesson-head">
      <span class="lesson-num">${done ? '<span class="lesson-check">✓</span>' : ''}第 ${i + 1} 课</span>
      <div class="lesson-main">
        <div class="lesson-title">${esc(l.title)}</div>
        <!-- FEAT-01：「最近一次」徽章——showCourseDetail 异步回填（无记录保持 hidden） -->
        <button class="lesson-recap" data-recap="${i}" hidden title="查看最近一次课时记录"></button>
      </div>
      <span class="lesson-meta">${l.mins || 12} 分钟</span>
      <button class="lesson-expand" aria-expanded="${open ? 'true' : 'false'}" title="展开内容（目标 / 句型 / 生词 / 对话）">⌄</button>
    </div>
    <div class="lesson-body" ${open ? '' : 'hidden'}>
      <div class="lesson-block">
        <div class="lesson-block-title">🎯 学习目标</div>
        <div class="lesson-block-body">${esc(l.goal || '—')}</div>
      </div>
      <div class="lesson-block">
        <div class="lesson-block-title">💬 核心句型</div>
        <div class="lesson-block-body">${sentencesHtml}</div>
        <div class="shadow-score"></div>
      </div>
      <div class="lesson-block">
        <div class="lesson-block-title">🔤 生词</div>
        <div class="lesson-block-body lesson-words">${wordsHtml}</div>
      </div>
      <div class="lesson-block">
        <div class="lesson-block-title">📜 情景对话</div>
        <div class="lesson-block-body lesson-script">${scriptHtml}</div>
      </div>
      <div class="lesson-note">💡 点课时行 = 选中该课（右侧小测同步切换）；⌄ 展开 / 收起内容。</div>
    </div>
  </div>`;
}

export function showCourseDetail(idx) {
  const c = courses[idx];
  if (!c) return;
  // FIX-05：每次打开课程先清掉上一门课残留的课程态（activeCourse/activeLesson/lessonStartAt）
  clearActiveLesson();
  // P0-4：课时完成态绿勾——口径与 progress.json 一致（day.lessons 课程下标→课时下标→次数）
  const map = ((loadLocalProgress().day || {}).lessons || {})[String(c.idx)] || {};
  const st = courseProgressStats(c);
  openCourseKey = courseKeyOf(c);
  // 2026-12-29：课时折叠卡片——默认只一行标题，点展开图标看目标/句型/生词/对话分区
  const lessonsHtml = (c.lessons || []).map((l, i) => lessonCardHtml(c, l, i, map, openLessons.has(`${openCourseKey}:${i}`))).join('');
  // 抽屉头部（textContent 写入，天然免转义）
  document.getElementById('drawer-emoji').textContent = c.emoji;
  document.getElementById('drawer-title').textContent = c.title;
  document.getElementById('drawer-meta').textContent = `${c.tagText} · ${st.done} / ${(c.lessons || []).length} 课完成`;
  const drawerBody = document.getElementById('drawer-body');
  drawerBody.innerHTML = `
    <p class="drawer-intro">${esc(c.intro || '')}</p>
    <!-- 2026-12-29：课时列表与小测左右分栏（小测放右侧），窄屏 <1080px 退化为上下堆叠 -->
    <div class="drawer-split">
      <div class="drawer-split-lessons">
        <div class="lesson-list">${lessonsHtml || '<div class="empty-tip">暂无课时数据</div>'}</div>
      </div>
      <!-- K-03：课后句型选择题（选中课时后显示该课的 quiz，点选项即时判分） -->
      <div class="quiz-panel" id="lesson-quiz" style="display:none"></div>
    </div>`;
  // K-03：渲染选中考时的 quiz（默认第 1 课）
  const quizPanel = drawerBody.querySelector('#lesson-quiz');
  const renderQuiz = i => renderLessonQuiz(c, (c.lessons || [])[i], quizPanel);
  renderQuiz(0);
  // FIX-06：默认选中第 1 课（与右侧默认小测一致）——不点任何课时也能「开始练习」
  const lessons = c.lessons || [];
  if (lessons.length) {
    activeLesson = lessons[0];
    const firstEl = drawerBody.querySelector('.lesson-item[data-lesson="0"]');
    if (firstEl) { firstEl.classList.add('selected'); firstEl.setAttribute('aria-pressed', 'true'); } // 给用户「已选中」的视觉锚点
  }
  // 课时点击 → 选中该课（同时切换右侧小测）；展开图标单独切换展开/收起
  drawerBody.querySelectorAll('.lesson-item').forEach(el => {
    const i = +el.dataset.lesson;
    const sel = () => {
      drawerBody.querySelectorAll('.lesson-item').forEach(x => {
        x.classList.remove('selected');
        x.setAttribute('aria-pressed', 'false'); // R8 WP4：选中态同步到 aria-pressed
      });
      el.classList.add('selected');
      el.setAttribute('aria-pressed', 'true');
      activeLesson = (c.lessons || [])[i] || null;
      renderQuiz(i);
      // 2026-12-29：小测在右侧分栏常驻，不再 scrollIntoView（避免把课时列表滚出视线）
    };
    const toggle = () => {
      const key = `${openCourseKey}:${i}`;
      const body = el.querySelector('.lesson-body');
      if (openLessons.has(key)) { openLessons.delete(key); el.classList.remove('expanded'); }
      else { openLessons.add(key); el.classList.add('expanded'); }
      body.hidden = !openLessons.has(key);
      const btn = el.querySelector('.lesson-expand');
      btn.setAttribute('aria-expanded', String(openLessons.has(key)));
      btn.title = openLessons.has(key) ? '收起内容' : '展开内容（目标 / 句型 / 生词 / 对话）';
    };
    el.addEventListener('click', sel);
    // R8 WP4：键盘可达——Enter/Space 选中该课（与点击同一路径）
    el.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar') { e.preventDefault(); sel(); }
    });
    el.querySelector('.lesson-expand').addEventListener('click', e => {
      e.stopPropagation(); // 展开图标不触发选中逻辑
      toggle();
    });
    // 语音：句型逐句朗读/慢速/跟读比对；生词逐词朗读
    // FE-12/FE-13（pm-round3 M0/M1）：朗读按钮走 ttsSpeakBtn——
    // 合成中「合成中…」→ 播放时按钮内挂三根跳动条 → 播完/失败回落
    el.querySelectorAll('[data-l-speak]').forEach(b =>
      b.addEventListener('click', e => {
        e.stopPropagation();
        // 慢速按钮（data-slow）倍率点击时实时读取设置；普通朗读不传 rate
        ttsSpeakBtn(b, b.dataset.text, { rate: b.dataset.slow !== undefined ? slowPlaybackRate() : null });
      }));
    el.querySelectorAll('[data-l-shadow]').forEach(b =>
      b.addEventListener('click', e => {
        e.stopPropagation();
        const wrap = b.closest('.lesson-body').querySelector('.shadow-score');
        // FIX-01：重录按钮 → 同一按钮/句子重新走评分（不记负面记录）
        // FEAT-01：评分结果同时记入课时跟踪表（Debrief 卡的「目标句最佳匹配」数据源）
        const render = d => { noteLessonScore(b.dataset.text, d); attachScorePanel(wrap, d, { onRerecord: () => recordAndScore(b, b.dataset.text, render) }); };
        recordAndScore(b, b.dataset.text, render);
      }));
    el.querySelectorAll('[data-l-word]').forEach(b =>
      b.addEventListener('click', e => {
        e.stopPropagation();
        ttsSpeakBtn(b, b.dataset.word);
      }));
  });
  openCourseDrawer(); // P0-4：抽屉从右侧滑入
  // FEAT-01：每课时「最近一次」徽章——异步查 /api/lesson-runs 回填（失败静默，徽章保持隐藏）
  fillLessonRecapBadges(c, drawerBody);
  // onclick（非 addEventListener）：避免多次打开抽屉时重复叠加处理器
  document.getElementById('drawer-start').onclick = () => startLessonPractice(c, activeLesson);
}

// R8 WP2（§2.4）：课时横幅里的「本课目标句」条（可折叠）。
// 每句：英文 + 中文 + 🔊 朗读 + 🐢 慢速 + 🎤 跟读比对（recordAndScore + noteLessonScore——
// 评分记入课时跟踪表，结束课时按钮据此组结课证据 target_attempts）。
// 无句型数据时不渲染（返回 false）。
function renderLessonTargets(banner, lesson) {
  const old = banner && banner.querySelector('#lesson-targets');
  if (old) old.remove();
  const sents = (lesson && Array.isArray(lesson.sentences) ? lesson.sentences : []).slice(0, 8);
  if (!banner || !sents.length) return false;
  const zh = Array.isArray(lesson.sentences_zh) ? lesson.sentences_zh : [];
  const rows = sents.map((s, i) => `<div class="lesson-target-row">
      <span class="lt-en">${esc(String(s).trim())}</span>
      <span class="lt-zh">${esc(String(zh[i] || '').trim())}</span>
      <button class="btn btn-ghost btn-sm lt-btn" data-lt="speak" title="朗读">🔊</button>
      <button class="btn btn-ghost btn-sm lt-btn" data-lt="slow" title="慢速朗读">🐢</button>
      <button class="btn btn-ghost btn-sm lt-btn" data-lt="shadow" title="跟读比对">🎤</button>
      <span class="lt-score"></span>
    </div>`).join('');
  const wrap = document.createElement('div');
  wrap.id = 'lesson-targets';
  wrap.className = 'lesson-targets';
  wrap.innerHTML = `<button class="btn btn-ghost btn-sm lt-toggle" aria-expanded="false">🎯 本课目标句（${sents.length}）▾</button>
    <div class="lesson-targets-body" hidden>${rows}</div>`;
  const toggle = wrap.querySelector('.lt-toggle');
  const bodyEl = wrap.querySelector('.lesson-targets-body');
  toggle.addEventListener('click', () => {
    const open = bodyEl.hidden;
    bodyEl.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
    toggle.textContent = `🎯 本课目标句（${sents.length}）${open ? '▴' : '▾'}`;
  });
  wrap.querySelectorAll('.lt-btn').forEach(btn => {
    const row = btn.closest('.lesson-target-row');
    const en = row.querySelector('.lt-en').textContent.trim();
    const scoreEl = row.querySelector('.lt-score');
    if (btn.dataset.lt === 'speak') {
      btn.addEventListener('click', () => ttsSpeakBtn(btn, en));
    } else if (btn.dataset.lt === 'slow') {
      btn.addEventListener('click', () => ttsSpeakBtn(btn, en, { rate: slowPlaybackRate() }));
    } else {
      // 🎤 跟读比对：结果记入课时跟踪表（noteLessonScore）——结课证据数据源；
      // 比对后刷新完成按钮门槛（noteGateTick → session.js syncFinishGate）
      const render = d => {
        noteLessonScore(en, d);
        noteGateTick();
        attachScorePanel(scoreEl, d, { onRerecord: () => recordAndScore(btn, en, render) });
      };
      btn.addEventListener('click', () => recordAndScore(btn, en, render));
    }
  });
  banner.appendChild(wrap);
  return true;
}

// FEAT-01：「开始练习」入口抽出（原 drawer-start onclick 内容逐字搬运，逻辑一字未改）——
// Debrief 卡「再练本课 / 下一课」复用同一条流程。selLesson 可为 null（兜底第 1 课）。
export function startLessonPractice(c, selLesson) {
  closeCourseDrawer();
  // 进入聊天页，选中该课的场景，并注入课时 system prompt（2026-12-29：角色概念已移除）
  goto('chat');
  // 进入前清空上一个场景残留的消息与上下文，保证聊天区只有当前内容
  abortPendingReply();
  // C-04：先把当前聊天区（属于原 chatKey()）归档，再清空——否则旧对话被覆盖丢失
  archiveCurrentSession();
  chatScroll.innerHTML = '';
  history.length = 0;
  resetReplyIdx();
  resetLessonPrompt();
  clearScoreTrack(); // FEAT-01：进新课时清零跟读评分跟踪表（Debrief 只统计本课时的句子）
  if (c.scene) {
    const chip = [...sceneChips.children].find(s => s.textContent === c.scene);
    if (chip) {
      sceneChips.querySelectorAll('.scene-chip').forEach(s => { s.classList.remove('active'); s.setAttribute('aria-pressed', 'false'); });
      chip.classList.add('active');
      chip.setAttribute('aria-pressed', 'true');
    }
  }
  addMsg('ai', greetFor(activeScene()), null, { silent: true }); // 课程开场白随场景；FIX：开场白不朗读
  syncConfigBar(); // FIX-07A：课程注入后同步配置栏的场景文案
  syncPeerHeader();
  ensureSceneTab(activeScene()); // FIX-R2-06：课程场景同步进「已聊场景」标签（原只切了 chip，tab 还高亮旧场景）
  // FIX-22：登记课程提示（异步状态同步读它），不再被 pollWarm 覆盖回默认文案
  setMicIdleHint('课程已就绪，点击麦克风开始练习。');
  micHint.textContent = '课程已就绪，点击麦克风开始练习。';
  // FIX-05/06：进入前校验课时归属——上一门课的残留 lesson 不算数；没选课时则默认第 1 课
  const lesson = isLessonOfCourse(c, selLesson) ? selLesson : (c.lessons || [])[0] || null;
  if (lesson) {
    // 把课时目标/句型写进当前会话的 prompt 附加说明
    setActiveLesson(c, lesson); // ★ 同时写 activeCourse/activeLesson/lessonStartAt
    setLessonPrompt(buildLessonPrompt(c, lesson));
    // addMsg(who, text, extra, opts)：第三参是 extra，传 null 才不会把 opts 对象渲染成 [object Object]
    addMsg('ai', `📖 本课目标：${lesson.goal}。试试用这些句型：${(lesson.sentences || []).join(' / ')}`, null, { noTrans: true, sys: true }); // C-03：系统消息不归档
    // K-02/K-03：进入练习时不再直接上报「完成」——记录课程与开始时间，
    // 等聊天页点「✅ 完成本课」时才上报课时进度
    document.getElementById('btn-finish-lesson').style.display = '';
    // 产品建议 2.2：课时练习横幅——目标句放横幅、完成按钮跟着任务走
    const banner = document.getElementById('lesson-banner');
    const goalEl = document.getElementById('lesson-banner-goal');
    if (banner) banner.style.display = 'flex';
    if (goalEl) goalEl.textContent = `「${lesson.title}」目标：${lesson.goal} · 推荐句型：${(lesson.sentences || []).join(' / ') || '—'}`;
    // R8 WP2（§2.4 结课证据入口）：可折叠「本课目标句」条——每句 🔊 朗读 / 🐢 慢速 /
    // 🎤 跟读比对（复用 recordAndScore + noteLessonScore → 结课 evidence.target_attempts 数据源）。
    renderLessonTargets(banner, lesson);
    // FIX-22：课时级提示同样登记进 micIdleHint，异步同步不再覆盖
    const lessonHint = `课程已就绪：${c.title} · ${lesson.title}，点击麦克风开始练习（每轮真实回复记完成本课；完成后点「结束课时」收尾）`;
    setMicIdleHint(lessonHint);
    micHint.textContent = lessonHint;
  } else {
    // 课程没有课时数据：清干净课程态，不显示完成按钮与课时横幅
    clearActiveLesson();
    document.getElementById('btn-finish-lesson').style.display = 'none';
    const banner = document.getElementById('lesson-banner');
    if (banner) banner.style.display = 'none';
  }
}

// FEAT-01：课时行「最近一次：92% · 12-30」徽章回填（课程详情抽屉渲染后异步调）。
// 数据源 GET /api/lesson-runs?courseId=…（按 endedAt 倒序，取每课时第一条=最近）；
// 查询失败/无记录 → 静默，徽章保持 hidden（不弹错、不阻断抽屉）。
export function fillLessonRecapBadges(c, container) {
  const cid = courseKeyOf(c); // 与 buildLessonRun 的 courseId 口径一致（course.id 优先，退回下标）
  const lessons = c.lessons || [];
  (async () => {
    try {
      const runs = await fetchLessonRuns({ courseId: cid, limit: 50 });
      // BUGFIX(R12)：异步竞态守卫——fetch 期间用户又打开了另一门课的抽屉时，
      // drawerBody 已换成新课的课时行，旧课的 runs 会把「最近一次」徽章错挂到新课上。
      // openCourseKey 在 showCourseDetail 里同步写为 courseKeyOf(c)，不等则放弃回填。
      if (openCourseKey !== cid) return;
      if (!runs.length) return;
      const byIdx = new Map();
      for (const r of runs) {
        const i = Number(r.lessonIdx);
        if (Number.isInteger(i) && i >= 0 && i < lessons.length && !byIdx.has(i)) byIdx.set(i, r); // 倒序第一条 = 最近
      }
      container.querySelectorAll('.lesson-recap[data-recap]').forEach(el => {
        const run = byIdx.get(+el.dataset.recap);
        if (!run) return;
        const best = (run.targets || []).reduce((a, t) => Math.max(a, t.bestScore == null ? 0 : t.bestScore), 0);
        el.hidden = false;
        el.textContent = `最近一次：${best ? `${best}% · ` : ''}${shortDate(run.endedAt) || '—'}`;
        el.title = '点击回看这次课时的成果卡';
        el.addEventListener('click', e => {
          e.stopPropagation(); // 不触发课时选中逻辑
          const i = +el.dataset.recap;
          showLessonDebrief(run, {
            retry: lessons[i] ? () => startLessonPractice(c, lessons[i]) : undefined,
            next: lessons[i + 1] ? () => startLessonPractice(c, lessons[i + 1]) : undefined,
          });
        });
      });
    } catch (_) {}
  })();
}

export function buildLessonPrompt(course, lesson) {
  const sentences = (lesson.sentences || []).join(' / ');
  const words = (lesson.words || []).join(', ');
  return `Lesson focus: "${lesson.title}". Target goal: ${lesson.goal}.
Encourage the learner to use these target sentences: ${sentences || '—'}.
Weave in these new words naturally when possible: ${words || '—'}.
Reference dialogue script: ${lesson.script || '—'}.`;
}

// 产品建议 1.4：quiz 统一归一化——兼容旧单对象格式与 enrich_quizzes.py 的题库化数组格式
export function normalizeQuiz(raw) {
  if (!raw) return null;
  const arr = Array.isArray(raw) ? raw : [raw];
  const out = [];
  for (const item of arr) {
    if (item && item.q && Array.isArray(item.options) && item.options.length >= 2
        && Number.isInteger(item.answer) && item.answer >= 0 && item.answer < item.options.length) {
      out.push(item);
    }
  }
  return out.length ? out : null;
}

// R8 WP2（§2.4）：小测提交结果缓存——`${courseId}:${lessonIdx}` → {id, correct, total, perfect}。
// 结课证据 quiz_attempt_id 引用它（服务端权威判分，这里只是本机会话内的引用缓存）。
const lastQuizAttempt = new Map();
export function getLastQuizAttempt(courseId, lessonIdx) {
  return lastQuizAttempt.get(`${courseId}:${lessonIdx}`) || null;
}

// K-03 + R8 WP2（§2.4）：课后小测渲染——题序乱序展示但保留原题索引（服务端按
// courses.json 原表判分）；全部作答后 POST /api/quiz/attempts 服务端权威判分，
// 返回的 attempt 记入缓存供结课证据引用。
// AC-WP2-06：答错不再自动入生词本——只有用户显式点「加入生词本」才写入。
export function renderLessonQuiz(course, lesson, container) {
  if (!container) return;
  const qs = normalizeQuiz(lesson && lesson.quiz);
  // 审查修复（高）：normalizeQuiz 无有效题库时返回 null（兜底课程 / 缺 quiz 的课时）
  if (!qs || !qs.length) {
    container.style.display = 'none';
    container.innerHTML = '';
    return;
  }
  const lessonNo = course && Array.isArray(course.lessons) ? course.lessons.indexOf(lesson) + 1 : 0;
  const lessonIdx = course && Array.isArray(course.lessons) ? course.lessons.indexOf(lesson) : -1;
  // BUGFIX(R12)：courseId 口径与 courseKeyOf/syncFinishGate/buildLessonRun 统一——
  // 原「无 id 则空串」导致 submitQuizAttempt 直接 return（无 id 课程小测永不提交/永不入账），
  // 且与 syncFinishGate 的查找键 String(c.idx) 对不上（即使入账也查不到）。现退回课程下标。
  const courseId = course ? (course.id != null ? String(course.id) : String(course.idx)) : '';
  // R8 WP2：带原题索引再乱序渲染（NF-07 保留；answer 是题内选项下标，不受影响）
  const items = qs.map((q, i) => ({ q, oi: i }));
  if (items.length > 1) {
    for (let i = items.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [items[i], items[j]] = [items[j], items[i]];
    }
  }
  container.style.display = 'block';
  container.innerHTML = `<div class="quiz-card">
    <div class="quiz-title">📝 ${lessonNo ? 'Lesson ' + lessonNo + ' · ' : ''}课后小测 · ${esc(lesson.title || '')} <span class="quiz-count">共 ${items.length} 题</span></div>
    <div class="quiz-body"></div>
    <div class="quiz-submit" hidden></div>
    <!-- FE-17（pm-round3 M2）：底部「↻ 重做」——重置答题状态重新出题 -->
    <div class="quiz-foot"><button class="btn btn-ghost btn-sm quiz-redo" title="清空答题记录，重新出这一课的题">↻ 重做</button></div>
  </div>`;
  const body = container.querySelector('.quiz-body');
  const submitBar = container.querySelector('.quiz-submit');
  // 重做按钮：重新调用本函数 = 重建整个小测面板（答题状态全部复位）
  const redoBtn = container.querySelector('.quiz-redo');
  if (redoBtn) redoBtn.addEventListener('click', () => renderLessonQuiz(course, lesson, container));
  const startedAt = new Date().toISOString();
  const picked = {};          // 原题索引 oi → 所选选项下标
  let answeredCount = 0;
  items.forEach(({ q, oi }, i) => {
    const qEl = document.createElement('div');
    qEl.className = 'quiz-item';
    qEl.innerHTML = `<div class="quiz-question">${i + 1}. ${esc(q.q)}</div>
      <div class="quiz-options">${q.options.map((o, oi2) =>
        `<button class="quiz-opt" data-i="${oi2}">${esc(o)}</button>`).join('')}</div>
      <div class="quiz-feedback" hidden></div>`;
    const answered = { v: false };
    qEl.querySelectorAll('.quiz-opt').forEach(btn =>
      btn.addEventListener('click', () => {
        if (answered.v) return; // 每题只判一次分
        answered.v = true;
        const i2 = +btn.dataset.i;
        const ok = i2 === q.answer;
        qEl.querySelectorAll('.quiz-opt').forEach(b => {
          b.disabled = true;
          if (+b.dataset.i === q.answer) b.classList.add('right');
          else if (b === btn) b.classList.add('wrong');
        });
        const fb = qEl.querySelector('.quiz-feedback');
        fb.hidden = false;
        if (ok) {
          fb.textContent = `✅ 答对了！"${q.options[q.answer]}" —— 去聊天页练习说几遍吧。`;
        } else {
          fb.textContent = `❌ 正确答案是 "${q.options[q.answer]}"。多读几遍，记住这个句型。`;
          // AC-WP2-06：答错不再自动入生词本——提供显式「加入生词本」按钮（用户点了才写）
          const addBtn = document.createElement('button');
          addBtn.className = 'btn btn-ghost btn-sm quiz-addwb';
          addBtn.textContent = '➕ 加入生词本';
          addBtn.addEventListener('click', () => {
            const frag = String(q.options[q.answer]).trim();
            if (frag.length >= 3) { wbAddWord(frag); toast('已加入生词本，可稍后复习 ✓', 'success'); }
            addBtn.disabled = true;
            addBtn.textContent = '已加入 ✓';
          });
          fb.appendChild(document.createTextNode(' '));
          fb.appendChild(addBtn);
        }
        picked[oi] = i2;
        answeredCount += 1;
        if (answeredCount === items.length) submitQuizAttempt(courseId, lessonIdx, picked, items, submitBar);
      }));
    body.appendChild(qEl);
  });
}

// R8 WP2（§2.4）：全部作答 → 提交服务端权威判分（答案键来自 courses.json，不信任客户端）。
// 成功：缓存 attempt（供结课证据引用）+ 显示权威得分；失败：提示但不阻断本地判分展示。
function submitQuizAttempt(courseId, lessonIdx, picked, items, submitBar) {
  if (!submitBar || !courseId || lessonIdx < 0) return;
  const answers = Object.keys(picked).map(k => ({ qIndex: +k, choice: picked[+k] }));
  apiPost('/api/quiz/attempts', { courseId, lessonIdx, answers, startedAt }, TIMEOUT.report, true)
    .then(d => {
      const att = d.attempt || {};
      if (att.id) lastQuizAttempt.set(`${courseId}:${lessonIdx}`,
        { id: att.id, correct: att.correct, total: att.total, perfect: !!d.perfect });
      submitBar.hidden = false;
      submitBar.innerHTML = att.total
        ? `📊 已记录本次小测（服务端判分）：${att.correct}/${att.total}${d.perfect ? ' · 全对 🎉（结课打字路径可用）' : ''}`
        : '';
    })
    .catch(e => {
      submitBar.hidden = false;
      submitBar.innerHTML = `⚠️ 小测结果未能记录（${esc(e.message || '网络错误')}）——不影响本页判分，但结课证据可能缺小测记录。`;
    });
}

// 课程卡片点击 → 右侧抽屉详情（不再直接跳聊天）；首页推荐卡也走抽屉
export function bindCourseClicks() {
  // R8 WP4（§6.1-D）：卡片外层已去嵌套（无 tabindex/role）——键盘路径走封面原生按钮
  //（Enter/Space → click 冒泡到卡片 → open()），卡片级 keydown 监听随之移除。
  document.querySelectorAll('#course-list .course-card, #home-courses .course-card').forEach(el => {
    const open = () => {
      const c = courses[+el.dataset.idx];
      goto('courses');
      if (c) showCourseDetail(+el.dataset.idx); // P0-4：抽屉滑入，无需 scrollIntoView
    };
    el.addEventListener('click', open);
    // 评审BUG-13（P2-1）：封面按钮不再挂独立监听——点击冒泡到卡片走同一路径，
    // 保证 openCourseDrawer() 只触发一次（旧实现 cover 自身 + 冒泡各调一次 open）
  });
  // P0-2/2.3：收藏 ⭐ 角标切换（stopPropagation，不触发打开抽屉）
  document.querySelectorAll('.fav-star').forEach(b =>
    b.addEventListener('click', e => {
      e.stopPropagation();
      favToggle(+b.dataset.fav);
    }));
}

// ---------- F4（2026-12-30，docs/04 阶段 F4）：页面自注册进入钩子 ----------
// 内容 = main.js goto() 原 courses 块逐字搬运（错误隔离口径不变）
export const pageHook = {
  id: 'courses',
  // K-03：进课程页时按最新进度重渲染列表
  enter() { try { renderCoursesPage(); } catch (e) { console.error(e); } },
};