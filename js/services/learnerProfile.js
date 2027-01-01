/* SpeakThread — js/services/learnerProfile.js（FEAT-02，个人弱点画像与「今日重点 2.0」）。
 *
 * 文档《修复与新增功能开发文档》FEAT-02：首页在「今日任务」基础清单下方新增
 * 「今日重点」3 张紧凑卡（标签 + 依据一句 + 预计分钟 + 开始按钮），完成后置灰
 * 打勾并提示「明天会更新权重」；空状态（新用户/无信号）显示引导文案。
 *
 * 后端契约（backend/weakness.py + routes）：
 *   GET  /api/weakness/profile → {updatedAt, items:[{id,label,score,reason,task{title,minutes,action{kind,cta?}}}], hasSignals}
 *   POST /api/weakness/events  → {type:"drill_done", weakness, correct, source, eventId}（幂等 eventId）
 *
 * 依赖纪律（防 ESM 环）：只 import core/*；本地日期函数内联（不 import progress.js，
 * 因为 progress.js ↔ home.js 有环，home.js 又 import 本模块）。
 */
import { esc, toast } from '../core/dom.js';
import { TIMEOUT } from '../core/api.js';

const LS_DONE_KEY = 'lingoleap:focus-done'; // 当日打卡标记 {date, tags:[]}（渲染用；服务端幂等兜底）

function localDate(d) {
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

// 当日已打卡标签（跨天自动清空）
function loadDoneTags() {
  try {
    const d = JSON.parse(localStorage.getItem(LS_DONE_KEY) || '{}');
    return d.date === localDate(new Date()) && Array.isArray(d.tags) ? d.tags : [];
  } catch (_) { return []; }
}
function saveDoneTag(tag) {
  const today = localDate(new Date());
  const tags = loadDoneTags();
  if (!tags.includes(tag)) { tags.push(tag); localStorage.setItem(LS_DONE_KEY, JSON.stringify({ date: today, tags })); }
}
// R8 WP2（评审 P1-02 要求 4 / AC-WP2-05）：打卡不再由手动按钮触发——
// 真实演练（错题重练 / 课时目标句 / 到期复习 / 听读跟读）上报 drill_done 成功后
// 调本函数自动点亮；未做任何练习时不存在「完成打卡」入口。
let lastProfile = null, lastRounds = 0; // 最近一次渲染的画像（markFocusDone 重渲染用）
export function markFocusDone(tag) {
  const t = String(tag || '').trim();
  if (!t) return;
  saveDoneTag(t);
  const card = document.getElementById('focus-card');
  if (card && !card.hidden && lastProfile) renderFocus(lastProfile, lastRounds); // 立即置灰打勾
}

// ---------- 查询画像（失败静默：返回 null，卡片保持隐藏/上次内容）----------
export async function fetchWeaknessProfile() {
  try {
    const r = await fetch('/api/weakness/profile', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (!r.ok) return null;
    const d = await r.json();
    return Array.isArray(d.items) ? d : null;
  } catch (_) { return null; }
}

// ---------- 打卡上报（drill_done，幂等 eventId；duplicate 也视为已完成）----------
// eventId 口径由调用方给定（同一任务重复打卡不重复入账）
export async function reportDrillDone(tag, correct, eventId, source) {
  const r = await fetch('/api/weakness/events', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ type: 'drill_done', weakness: tag, correct: !!correct, source: source || 'focus', eventId }),
    signal: AbortSignal.timeout(TIMEOUT.report),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(d.error || `打卡失败（HTTP ${r.status}）`), { code: d.code });
  return d; // {ok, eventId, duplicate?, scoreCache?}
}

// FEAT-R5-03（v0.7.12，评审 P2-3）：「今日重点」一键开练——按 task.action.kind 直接进入对应练法
// （不是只跳到页面让用户自己找入口）。动作失败静默降级为原来的 hash 深链。
async function runFocusAction(kind, params, cta) {
  const p = params || {};
  const go = h => { try { if (h && location.hash !== h) location.hash = h; } catch (_) {} };
  try {
    if (kind === 'mistake_review') {
      go('#vocab');
      const m = await import('../pages/vocab.js');
      if (m && typeof m.startMistakeReview === 'function') await m.startMistakeReview(String(p.tag || ''));
      return;
    }
    if (kind === 'review_due') {
      go('#vocab');
      const m = await import('../pages/vocab.js');
      if (m && typeof m.startReview === 'function') m.startReview();
      return;
    }
    if (kind === 'listen_one') {
      go('#listening');
      // 进入听读页后自动切到「只看未掌握」
      setTimeout(() => {
        try {
          const b = document.getElementById('btn-listen-unmastered');
          if (b && !b.classList.contains('active')) b.click();
        } catch (_) {}
      }, 350);
      return;
    }
    if (kind === 'lesson_target') {
      go('#courses');
      setTimeout(async () => {
        try {
          const m = await import('../pages/courses.js');
          // R8 WP2（评审 P1-02）：有课程定位参数才打开对应课程抽屉；
          // 没有定位信息不再默认打开课程 0（旧版固定开咖啡馆第 1 课，与错题无关）
          if (p.courseIdx != null && m && typeof m.showCourseDetail === 'function') m.showCourseDetail(Number(p.courseIdx));
        } catch (_) {}
      }, 350);
      return;
    }
  } catch (_) { /* 动态模块加载失败 → 退化为下面的一般跳转 */ }
  if (cta) go('#' + String(cta).replace(/^#/, ''));
}

// ---------- 渲染「今日重点」卡片（container=#focus-items，card=#focus-card）----------
// rounds：今日已完成的真实对话轮数（today-plan 的 chat_3.done）——空态文案按轮次说话（FIX-R5-04）
export function renderFocus(profile, rounds) {
  const card = document.getElementById('focus-card');
  const list = document.getElementById('focus-items');
  if (!card || !list) return;
  lastProfile = profile; lastRounds = Number(rounds) || 0; // markFocusDone 重渲染用
  if (!profile || !profile.hasSignals || !profile.items.length) {
    // 验收 1：新用户不出现「弱点」——显示引导文案（文档 FEAT-02 前端·空状态）
    // FIX-R5-04（4）：旧版空态永远说「先聊 3 轮」，与上方今日任务「3/3 ✓」同屏打架 → 按轮次说话
    card.hidden = false;
    const n = Number(rounds) || 0;
    list.innerHTML = n === 0
      ? '<div class="focus-empty">💬 先聊 3 轮，我们再为你生成今日重点</div>'
      : `<div class="focus-empty">🧩 已有 ${n} 轮练习，还差一个「可归类」的错题信号：去做 1 句听写、或复习 1 个到期单词，今日重点就会出现</div>`;
    return;
  }
  const doneTags = loadDoneTags();
  const TASK_ICON = { mistake_review: '📝', review_due: '📖', lesson_target: '🎯', listen_one: '🎧' };
  card.hidden = false;
  list.innerHTML = profile.items.map(it => {
    const task = it.task || {};
    const done = doneTags.includes(it.id);
    const cta = String(task.cta || task.action && task.action.cta || '').replace(/^#/, '');
    const action = task.action || {};
    const kind = String(action.kind || '');
    const icon = TASK_ICON[kind] || '✅';
    return `<div class="focus-item${done ? ' done' : ''}" data-tag="${esc(it.id)}" data-kind="${esc(kind)}" role="group" aria-label="${esc(it.label)}">` +
      `<div class="focus-item-head"><span class="focus-label">${icon} ${esc(it.label)}</span>` +
      `<span class="focus-mins">约 ${Number(task.minutes) || 5} 分钟</span></div>` +
      `<div class="focus-reason">${esc(it.reason || '')}</div>` +
      `<div class="focus-foot">` +
      (cta || kind ? `<button class="btn btn-sm focus-start" data-cta="${esc(cta)}" data-kind="${esc(kind)}" data-tag-arg="${esc((action.params && action.params.tag) || '')}">▶ ${esc(task.title || '开始练习')}</button>` : '') +
      // R8 WP2（评审 P1-02 / AC-WP2-05）：不再有手动「完成打卡」按钮——未练习不能打卡；
      // 完成态由真实演练上报 drill_done 成功后 markFocusDone 自动点亮（下方监听负责刷新）
      (done ? '<span class="focus-check">✓ 已完成 · 明天会更新权重</span>' : '') +
      `</div></div>`;
  }).join('');
  // 开始练习 → FEAT-R5-03：按 action.kind 一键开练（错题重练 / 到期复习 / 未掌握听读 / 课程抽屉）
  list.querySelectorAll('.focus-start').forEach(btn => {
    btn.addEventListener('click', () => {
      const itemEl = btn.closest('.focus-item');
      const tag = itemEl && itemEl.dataset ? itemEl.dataset.tag : '';
      const item = profile.items.find(x => x.id === tag) || {};
      const action = (item.task && item.task.action) || {};
      const kind = String(btn.dataset.kind || action.kind || '');
      const cta = String(btn.dataset.cta || '');
      if (kind) runFocusAction(kind, action.params || {}, cta);
      else if (cta) location.hash = cta;
    });
  });
  // R8 WP2（评审 P1-02）：删除旧「完成打卡」按钮监听（手动打卡可在零练习下入账）；
  // 完成态改由真实演练上报 drill_done 成功后 markFocusDone() 点亮并自动重渲染
}

// 首页入口：拉画像并渲染（后端离线/失败时整卡隐藏，与首页其它后端依赖卡一致）
// FIX-R5-04（4）：无信号时再读一次 today-plan 的 chat_3.done（今日对话轮数），空态文案按轮次说话
async function fetchTodayChatRounds() {
  try {
    const r = await fetch('/api/today-plan', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (!r.ok) return 0;
    const d = await r.json();
    const it = (d.items || []).find(x => x && x.id === 'chat_3') || {};
    return Number(it.done) || 0;
  } catch (_) { return 0; }
}
export async function refreshFocus() {
  const card = document.getElementById('focus-card');
  if (!card) return;
  const profile = await fetchWeaknessProfile();
  if (!profile) { card.hidden = true; return; }
  const rounds = (!profile.hasSignals || !(profile.items || []).length) ? await fetchTodayChatRounds() : 0;
  renderFocus(profile, rounds);
}