/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { TIMEOUT, apiPost } from './../core/api.js';
import { toast } from './../core/dom.js';
import { safeParse, PROGRESS_KEY, PENDING_KEY, STREAK_KEY, STREAK_NOTE_KEY } from './../core/store.js';
import { notifyStateWrite } from './../core/stateSync.js'; // R12（v0.7.24）：写后防抖推服务端
import { refreshNavBadges } from './../main.js';
import { history } from './../pages/chat.js';
import { courseProgressStats, renderCoursesPage } from './../pages/courses.js';
import { setHomeProgressData, initHome, refreshHomeTitle, renderHome, renderWeekDots } from './../pages/home.js';
import { backendOnline } from '././models.js';

// ---------- P1-4 学习进度上报（后端 /api/progress，data/progress.json）----------
// 各活动（聊天分钟/复习一组词/上一节课）上报后端；首页进度条/chips 动态渲染
// 后端未启动时降级回 localStorage，保证 UI 仍能渲染
export { PROGRESS_KEY }; // FE-01：lingoleap:progress
export function loadLocalProgress() {
  try { return JSON.parse(localStorage.getItem(PROGRESS_KEY) || '{}'); }
  catch (_) { return {}; }
}
export function saveLocalProgress(obj) { localStorage.setItem(PROGRESS_KEY, JSON.stringify(obj)); }
// 审查修复（中-12）：上报失败 → 暂存队列，等后端恢复后重发回后端。
// 队列存 'lingoleap-progress-pending'（与 progress.json 分开，不干扰 K-01 同步）；
// 重发成功后拉一次后端数据覆盖本地缓存，保证两边一致。
export { PENDING_KEY }; // FE-01：lingoleap:progress-pending
export function queuePendingProgress(item) {
  const q = safeParse(PENDING_KEY, []);
  if (!Array.isArray(q)) return;
  q.push(item);
  if (q.length > 50) q.splice(0, q.length - 50); // 上限防无限增长
  localStorage.setItem(PENDING_KEY, JSON.stringify(q));
  notifyStateWrite(); // R12（v0.7.24）：待同步进度入 /api/state 同步
}
export async function retryLocalProgress() {
  const q = safeParse(PENDING_KEY, []);
  if (!Array.isArray(q) || !q.length) { toast('没有待重发的进度记录。', 'info'); return; }
  const pending = q.slice();
  let ok = 0, fail = 0;
  for (const item of pending) {
    try {
      await apiPost('/api/progress', item, TIMEOUT.report, true); // 批量重发：逐条不弹 toast
      ok++;
    } catch (_) { fail++; }
  }
  if (ok === pending.length) {
    localStorage.removeItem(PENDING_KEY); // 全部重发成功：清队列
    toast(`✅ 已重发 ${ok} 条暂存进度到后端。`, 'success');
    refreshHomeProgress(); // 拉后端数据覆盖本地缓存，两边一致
  } else if (fail === 0) {
    toast('部分暂存进度已重发，其余仍保留。', 'info');
  } else {
    toast(`⚠️ 重发失败 ${fail} 条，已保留待下次重试。`, 'warn', { actionText: '再次重试', onAction: retryLocalProgress });
  }
}

// 每日目标：从设置读取（默认 25），不再用写死常量
export const DAILY_TARGET_MIN = 25; // 默认目标（与设置页默认「25 分钟」一致）
export const GOAL_VALS = { 0: 10, 1: 25, 2: 45 };
// 评审BUG-07（P1-2）：时长口径文案单一来源——daily-sub / 设置页说明都引用它，避免文案与实现漂移
export const MIN_RULES_TEXT = '已学时长 = 对话真实耗时 + 听读跟读 + 词汇复习 + 课时练习（估算，仅供激励参考）';
// 展示格式：整数不带小数点，小数保留一位（0.6 分钟 / 3 分钟）
export function fmtMins(v) {
  const n = Number(v) || 0;
  return Number.isInteger(Math.round(n)) && Math.abs(n - Math.round(n)) < 0.05 ? String(Math.round(n)) : String(+n.toFixed(1));
}
// 每日目标从设置读取（默认 25 分钟），不再用写死常量
export function dailyTarget() {
  const goalSel = document.getElementById('set-goal');
  return goalSel ? (GOAL_VALS[String(goalSel.selectedIndex)] ?? DAILY_TARGET_MIN) : DAILY_TARGET_MIN;
}

export async function reportProgress(activity, opts = {}) {
  // opts: {mins, rounds, sets, real_reply, reviewed, listen_rounds, words_reviewed, words_new, quiet, secs}
  // F-01：reviewed=今日复习词数、listen_rounds=今日听读跟读句数（今日任务清单数据源）
  // FIX-17：words_reviewed/words_new=按词口径（每卡评分即上报，今日任务 done 数据源）；
  //        quiet=true 跳过首页进度重渲染（复习中每卡上报会连环触发 GET+重渲染，只小结时刷）
  // FIX-03（评审 F-3）：listen_best/listen_done/listen_cat 透传后端（听读掌握度/日计数同源）
  // R10 WP1（A1-2）：secs=本次学习秒数（练习计时单一来源）——后端校验后并入
  //        progress.secs 累计；客户端不再自己折算分钟口径的秒数
  const mins = opts.mins || 0, rounds = opts.rounds || 0, sets = opts.sets || 0;
  const reviewed = opts.reviewed || 0, listen_rounds = opts.listen_rounds || 0;
  const dictation_rounds = opts.dictation_rounds || 0;
  const words_reviewed = opts.words_reviewed || 0, words_new = opts.words_new || 0;
  const real_reply = opts.real_reply || false;
  const quiet = !!opts.quiet;
  const secs = opts.secs || 0;
  // 约定：带 secs 时 mins 与 secs 同源且都带——只传 secs 的调用方在此折算 mins=secs/60，
  // 后端上报、暂存队列、本地降级三条路径统一用这个「有效 mins」（口径一致，不漂移）。
  const effMins = (secs > 0 && !opts.mins) ? +(secs / 60).toFixed(2) : mins;
  const listenPayload = {
    ...(opts.listen_best ? { listen_best: opts.listen_best } : {}),
    ...(opts.listen_best_map ? { listen_best_map: opts.listen_best_map } : {}),
    ...(opts.listen_done ? { listen_done: opts.listen_done } : {}),
    ...(opts.listen_cat ? { listen_cat: opts.listen_cat } : {}),
    ...(opts.listen_reset_best ? { listen_reset_best: true } : {}),
  };
  if (backendOnline) {
    // 走后端 /api/progress POST（累加到 data/progress.json）；FIX-09：统一 apiPost，
    // 后端字段校验失败（400 INVALID_FIELD 等）时 toast 服务端文案，不再静默吞掉
    try {
      await apiPost('/api/progress', {
        activity, mins, rounds, sets, real_reply,
        // F-01：复习词数 / 听读句数（后端 day.reviewed / day.listen_rounds）
        ...(reviewed ? { reviewed } : {}),
        ...(listen_rounds ? { listen_rounds } : {}),
        ...(dictation_rounds ? { dictation_rounds } : {}),
        // FIX-17：按词口径（后端 day.words_reviewed / day.words_new，今日任务 done 数据源）
        ...(words_reviewed ? { words_reviewed } : {}),
        ...(words_new ? { words_new } : {}),
        // FIX-03：听读掌握度/日计数/分类计数（后端 listenBest/listenDone/listenCats）
        ...listenPayload,
        // R10 WP1（A1-2）：本次学习秒数（服务端校验后并入 progress.secs 累计）
        // 修复（BUG-prog1·约定）：/api/progress 上报须 mins 与 secs 同源且都带——
        // 原来 secs>0 但调用方没传 mins（如复习只报 words_reviewed）时后端收不到 secs 的伴生 mins，
        // 口径漂移。这里统一用 effMins（只传 secs 时折算 mins=secs/60），且两者永远一起发。
        ...(secs > 0 ? { secs: Number(secs.toFixed(2)), ...(opts.mins ? {} : { mins: effMins }) } : {}),
        // K-02：带上 course_idx/lesson_idx（此前被丢掉，后端永远收不到课时下标）
        ...(opts.course_idx != null ? { course_idx: Number(opts.course_idx) } : {}),
        ...(opts.lesson_idx != null ? { lesson_idx: Number(opts.lesson_idx) } : {}),
      }, TIMEOUT.report);
      // 后端已累加：重新拉取今日数据渲染首页（quiet：复习中每卡上报不连环重渲染）
      if (!quiet) refreshHomeProgress();
      // F-5 打卡天数：每次学习上报后更新 streak
      updateStreakToday();
      return true; // 上报成功：不再落入下方本地降级
    } catch (_) {
      // A-2：后端在线但上报失败（超时/5xx）→ 落入下方本地降级并给用户提示，
      // 不再静默丢弃（原实现会让用户以为已记录，学习记录悄悄丢失）
    }
  }
  // 后端未启动、或上报失败时降级回 localStorage（保证 UI 仍能渲染）
  const obj = loadLocalProgress();
  const day = obj.day || { mins: 0, rounds: 0, sets: 0 };
  // 评审BUG-07：mins 可为小数（真实耗时折算），累计后保留两位
  // 修复（BUG-prog1·约定）：本地降级也用 effMins——与后端/暂存队列同口径（只传 secs 时不再记 0 分钟）
  day.mins = +((day.mins || 0) + effMins).toFixed(2);
  day.rounds = (day.rounds || 0) + rounds;
  day.sets = (day.sets || 0) + sets;
  // F-01 本地降级口径与后端一致：reviewed / listen_rounds 也累加
  day.reviewed = (day.reviewed || 0) + reviewed;
  day.listen_rounds = (day.listen_rounds || 0) + listen_rounds;
  day.dictation_rounds = (day.dictation_rounds || 0) + dictation_rounds; // FIX-R5-10：本地降级镜像
  // FIX-17：按词口径本地降级同样累加（后端恢复后由重发队列补齐）
  day.words_reviewed = (day.words_reviewed || 0) + words_reviewed;
  day.words_new = (day.words_new || 0) + words_new;
  day.activity = activity || day.activity || '';
  // K-02 本地降级：与后端口径一致——课时完成标记累加进 day.lessons
  if (activity === 'course' && opts.course_idx != null && opts.lesson_idx != null) {
    if (Array.isArray(day.lessons)) day.lessons = {}; // 兼容旧骨架（list → dict）
    day.lessons = day.lessons || {};
    const ck = String(opts.course_idx);
    const cm = day.lessons[ck] || {};
    const lk = String(opts.lesson_idx);
    cm[lk] = (cm[lk] || 0) + 1;
    day.lessons[ck] = cm;
  }
  obj.day = day;
  obj.mins = +((obj.mins || 0) + effMins).toFixed(2);
  obj.sets = (obj.sets || 0) + sets;
  obj.rounds = (obj.rounds || 0) + rounds;
  saveLocalProgress(obj);
  if (!quiet) refreshHomeProgress();
  updateStreakToday();
  // A-2：仅当「后端在线却上报失败」时才提示（后端本来就没启动属于正常降级，不打扰）
  if (backendOnline) {
    const hint = document.getElementById('mic-hint');
    if (hint) hint.textContent = '⚠️ 本次进度未能发送到后端，已暂存本地记录。';
  }
  // 审查修复（中-12）：「未能发送」提示只挂到麦克风提示位，用户容易忽略。
  // toast 提醒 + 暂存队列：下次重试成功后再清（每条都入队，避免丢记录）。
  if (backendOnline) {
    queuePendingProgress({
      activity, mins, rounds, sets, real_reply,
      ...(reviewed ? { reviewed } : {}),
      ...(listen_rounds ? { listen_rounds } : {}),
      ...(dictation_rounds ? { dictation_rounds } : {}),
      // FIX-17：按词口径字段也入暂存队列，重发时一并恢复
      ...(words_reviewed ? { words_reviewed } : {}),
      ...(words_new ? { words_new } : {}),
      // R10 WP1（A1-2）：secs 也入暂存队列，重发时一并恢复
      // 修复（BUG-prog1·约定）：与后端上报同口径——用 effMins，mins 与 secs 同源且都带
      ...(secs > 0 ? { secs: Number(secs.toFixed(2)), ...(opts.mins ? {} : { mins: effMins }) } : {}),
      ...listenPayload, // FIX-03：听读统计字段也入暂存队列，重发时一并恢复
      ...(opts.course_idx != null ? { course_idx: String(opts.course_idx) } : {}),
      ...(opts.lesson_idx != null ? { lesson_idx: String(opts.lesson_idx) } : {}),
    });
    toast('⚠️ 本次进度未能发送到后端，已暂存本地，可点「立即重试」重发。', 'warn',
      { actionText: '立即重试', onAction: retryLocalProgress });
    return false; // 未达后端（已入暂存队列）——调用方可据此决定是否补报
  }
  return true; // 后端未启动但已落本地（降级口径一致），视为已记录
}

// 首页进度卡动态渲染（每日进度条 + chips）
export async function refreshHomeProgress() {
  // 优先后端 /api/progress GET；失败回 localStorage
  let data = null;
  let streakDays = null;
  if (backendOnline) {
    try {
      const r = await fetch('/api/progress', { signal: AbortSignal.timeout(TIMEOUT.progress) });
      if (r.ok) {
        const j = await r.json();
        data = j.progress || {};
        // 后端 GET 口径：streak_days 直接给天数，首页打卡天数跟随后端
        if (typeof data.streak_days === 'number') streakDays = data.streak_days;
      }
    } catch (_) {}
  }
  if (!data) data = loadLocalProgress();
  // K-01：把后端进度同步进本地缓存，课程进度条（courseProgressStats 读 localStorage）才能跟随更新
  if (backendOnline && data) {
    saveLocalProgress(data);
    // P0-4：缓存同步后重渲染首页课程卡——initHome() 里的 renderHome() 先于本异步函数执行，
    // 读的是未同步的旧缓存，导致首页/课程页进度不一致（1/3 vs 0/3）；完成课时后也随刷新。
    renderHome();
    // BUG-01：课程页卡片与首页同源刷新（课时练习轮数写回后进度条/已完成徽章跟随更新）
    if (document.getElementById('course-grid')) renderCoursesPage();
  }
  const day = data.day || {};
  if (streakDays === null) {
    // 降级：用 day.streak.count 或 loadStreak().days 累加
    if (day.streak && typeof day.streak.count === 'number') streakDays = day.streak.count;
    else streakDays = (loadStreak().days || []).filter(Boolean).length || 0;
  }
  // 审查修复（中-5）：本次 GET 已拿到最新 streak 口径 → 写入 renderStreak 缓存，
  // 末尾的 refreshStreak() 直接复用，不再重复发 GET /api/progress
  if (backendOnline && typeof streakDays === 'number') {
    streakFetchCache = { ts: Date.now(), streak: streakDays };
  }
  const mins = day.mins || 0;
  const target = dailyTarget(); // 首页标题/进度条/达标判定随「每日学习目标」刷新
  const pct = Math.min(100, Math.round((mins / target) * 100));
  // 产品建议 2.1：横条改 conic-gradient 环形进度，环中心显示「分钟/目标」
  const ring = document.getElementById('daily-ring');
  if (ring) {
    const deg = Math.round(pct * 3.6);
    ring.style.background = `conic-gradient(var(--accent) ${deg}deg, var(--panel-2) ${deg}deg)`;
    const num = document.getElementById('ring-num');
    if (num) num.textContent = `${fmtMins(mins)}/${target}`; // 评审BUG-07：小数分钟统一展示格式
  }
  const title = document.getElementById('daily-title');
  if (title) title.textContent = `今日进度 ${fmtMins(mins)} / ${target} 分钟`;
  const sub = document.getElementById('daily-sub');
  // 评审BUG-07：口径文案引用 MIN_RULES_TEXT（单一来源），分钟展示走 fmtMins（小数不裸露）
  // FIX-17：sets 语义=完成复习轮数 → 文案统一「复习 X 轮」（读 rounds_vocab，兼容旧 sets 字段）
  const rv = day.rounds_vocab ?? day.sets ?? 0;
  if (sub) sub.textContent = `今日已学 ${fmtMins(day.mins)} 分钟 / 目标 ${target} 分钟 · ${day.rounds} 轮对话 · 复习 ${rv} 轮（${MIN_RULES_TEXT}；目标时长在设置页调整）`;
  const chips = document.getElementById('daily-chips');
  if (chips) chips.innerHTML = `
    <span class="chip">🕒 ${fmtMins(day.mins)} 分钟</span>
    <!-- FIX-04（评审 F-5）：「轮」口径区分——这里是 progress 累计轮数；FIX-R2-13：UI 文案去掉内部口径「当日归档」 -->
    <span class="chip" title="累计对话轮数（与今日任务清单的轮数口径不同）">💬 ${day.rounds} 轮对话</span>
    <!-- FIX-17：原「X 组词」口径失真（sets 实为复习轮数）→「复习 X 轮」 -->
    <span class="chip" title="今日完成的词汇复习轮数">🔤 复习 ${rv} 轮</span>
    <span class="chip ${pct >= 100 ? 'ok' : 'warn'}">${pct >= 100 ? '✅ 达标' : '⏳ 进行中'}</span>`;
  // FEAT-01（M3）：打卡周点阵随首页进度刷新（数据源：progress.history + 每日目标）
  setHomeProgressData(data);
  renderWeekDots(data, target);
  // H-02：打卡天数只由 #streak-row 展示（renderStreak），chips 里不再重复放 streak 项
  refreshHomeTitle(); // 改「每日学习目标」后首页问候语跟随刷新
  // 2026-12-29：「今日三件事」已删除，不再随首页进度重渲染任务卡
  // 角标一致性修复：本函数把后端进度同步进 localStorage 后重渲染了首页/课程页，
  // 但侧边栏角标（未学完课程数等）此前只在切页时刷新，导致首屏角标按旧缓存计算
  // （如 19）而同步后的页面口径为 18 —— 同步完成后立即重算角标保持一致
  refreshNavBadges();
  // F-5 打卡天数随首页刷新（每次学习活动上报后重渲染 streak）
  refreshStreak();
}
// F-5 打卡天数随首页刷新：跟随后端 GET /api/progress 返回的 streak_days（后端在线时优先）
export async function refreshStreak() { await renderStreak(); }
// 打卡数据确定已变化（如本地 streak 刚写入）时传 force 跳过缓存
export async function refreshStreakFresh() { await renderStreak(true); }
export { STREAK_KEY }; // FE-01：lingoleap:streak
export function loadStreak() {
  try { return JSON.parse(localStorage.getItem(STREAK_KEY) || '{}'); }
  catch (_) { return {}; }
}
export function saveStreak(obj) { localStorage.setItem(STREAK_KEY, JSON.stringify(obj)); notifyStateWrite(); } // R12（v0.7.24）：打卡入 /api/state 同步
// 连续打卡天数：优先跟随后端 GET /api/progress 的 day.streak.days 口径；跨天则清零重置
// 审查修复（中-5）：后端结果 15s 缓存——一次学习上报会连环触发
// refreshHomeProgress（GET）+ refreshStreak（再 GET），缓存避免重复请求与旧值闪现
export const STREAK_CACHE_MS = 15000;
export let streakFetchCache = { ts: 0, streak: null };
export async function renderStreak(force) {
  const st = loadStreak();
  const days = st.days || [];
  const lastDate = st.lastDate || '';
  // 后端在线时优先用后端 streak（day.streak.count / streak_days），否则用本地记录累加
  let streak = null;
  const fresh = Date.now() - streakFetchCache.ts < STREAK_CACHE_MS;
  if (backendOnline && !force && fresh && streakFetchCache.streak !== null) {
    streak = streakFetchCache.streak; // 命中缓存，不再发 GET
  } else if (backendOnline) {
    try {
      const r = await fetch('/api/progress', { signal: AbortSignal.timeout(TIMEOUT.streak) });
      if (r.ok) {
        const j = await r.json();
        const d = (j.progress || {}).day || {};
        if (d.streak && typeof d.streak.count === 'number') streak = d.streak.count;
        else if (typeof (j.progress || {}).streak_days === 'number') streak = j.progress.streak_days;
        streakFetchCache = { ts: Date.now(), streak };
        // BUG-08：单一数据源——后端在线时以 day.streak 为准，
        // 并把后端口径回写本地（本地仅作离线兜底，不再各记各的账）
        if (d.streak && Array.isArray(d.streak.days)) {
          saveStreak({ days: d.streak.days, lastDate: d.streak.lastDate || '' });
        }
      }
    } catch (_) {}
  }
  if (streak === null) streak = days.filter(Boolean).length || 0;
  const row = document.getElementById('streak-row');
  const numEl = document.getElementById('streak-num');
  if (row && numEl) {
    // FIX-27：断签且今天未学（lastDate 早于昨天）→ 不再显示旧「连续 N 天」，
    // 改「已断签 · 今天学习即可重新开始」+ 灰色火焰（.streak-broken）
    const today = fmtLocalDate(new Date());
    const yd = new Date(); yd.setDate(yd.getDate() - 1);
    const yesterday = fmtLocalDate(yd);
    const stale = st.lastDate && st.lastDate !== today && st.lastDate < yesterday;
    if (stale) {
      numEl.textContent = '已断签 · 今天学习即可重新开始';
      row.classList.add('streak-broken');
    } else {
      numEl.textContent = `连续打卡 ${streak} 天`;
      row.classList.remove('streak-broken');
    }
    row.style.display = 'block';
  }
  const sub = document.getElementById('streak-sub');
  if (sub) sub.textContent = backendOnline ? '后端已记录打卡天数' : '本地记录打卡天数';
  // S-3：跨天清零提示——昨天没学习但今天已打卡（连续中断）时，
  // 在 streak 区给一句轻提示；每天只提示一次（RESET_NOTE_KEY 记录已提示日期）
  try {
    const today = fmtLocalDate(new Date());
    const y = new Date(); y.setDate(y.getDate() - 1);
    const yesterday = fmtLocalDate(y);
    const brokenToday = st.lastDate && days.includes(today) && !days.includes(yesterday);
    const note = JSON.parse(localStorage.getItem(STREAK_NOTE_KEY) || '{}');
    if (brokenToday && note.date !== today) {
      localStorage.setItem(STREAK_NOTE_KEY, JSON.stringify({ date: today }));
      if (sub) sub.textContent = '昨天没学习，连续打卡重新计数，从今天继续 🌱';
    }
  } catch (_) {}
}
// 审查修复（细节）：refreshStreak 上方已声明，此处重复声明删除（后者覆盖前者，易误导）
// F-5 打卡写入：每次学习上报后把今天日期记入 streak（连续打卡累加）
// 审查修复：日期必须用「本地时区」——旧版 toISOString() 是 UTC，
// 北京时间 00:00–07:59 会算成「昨天」，与后端 today_date()（本地时间）口径分裂，
// 打卡天数错乱（重复计数 / 误判断档）。
export function fmtLocalDate(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
export function updateStreakToday() {
  const st = loadStreak();
  const today = fmtLocalDate(new Date()); // YYYY-MM-DD（本地时区）
  const lastDate = st.lastDate || '';
  const days = st.days || [];
  // 若今天未打卡 → 累加一条；若已打卡 → 不重复（同一天多次学习只算一次）
  if (lastDate !== today && !days.includes(today)) {
    st.lastDate = today;
    const y = new Date(); y.setDate(y.getDate() - 1); // 昨天（本地时区，跨年/月末安全）
    const yesterday = fmtLocalDate(y);
    // H-02：断档修正——上次打卡是昨天才算连续；隔了多天（断档）则天数重置从今天重新计
    if (lastDate === yesterday) days.push(today);
    else st.days = [today];
    st.days = st.days.filter(Boolean);
    saveStreak(st);
    refreshStreakFresh(); // 本地 streak 刚变 → 跳过缓存立即重渲染
  }
}