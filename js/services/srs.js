/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { TIMEOUT } from './../core/api.js';
import { safeParse, REVIEW_KEY, SRS_QUEUE_KEY } from './../core/store.js';
import { refreshNavBadges } from './../main.js';
import { findVocab, refreshReviewBtnLabel, reviewRunning, vocab } from './../pages/vocab.js';
import { fmtLocalDate } from '././progress.js';

export { REVIEW_KEY }; // FE-01：lingoleap:review
export function loadReview() {
  try { return JSON.parse(localStorage.getItem(REVIEW_KEY) || '{}'); }
  catch (_) { return {}; }
}
export function saveReview(obj) { localStorage.setItem(REVIEW_KEY, JSON.stringify(obj)); }

export let srsTable = {};   // 词（小写）→ {level, misses, interval, due, lastResult, lastSeen}
export let srsDueCount = 0; // 词库中当前到期（due <= 今天）的词数
export async function refreshSrsDue() {
  try {
    const r = await fetch('/api/reviews', { signal: AbortSignal.timeout(TIMEOUT.reviews) });
    if (!r.ok) return;
    const j = await r.json();
    srsTable = j.reviews || {};
    const today = fmtLocalDate(new Date());
    srsDueCount = vocab.filter(v => {
      const e = srsTable[String(v.w).toLowerCase()];
      return e && e.due && e.due <= today;
    }).length;
    refreshNavBadges(); // P0-2：到期数变化后同步侧边栏角标
    // FIX-03：到期/新词计数变化后同步复习按钮文案（「到期 x + 新词 y」）
    if (!reviewRunning) refreshReviewBtnLabel();
  } catch (_) { /* 后端离线：保持旧全量复习逻辑，不打扰用户 */ }
}
// FIX-03（BUG-03）：SRS 复习队列限额——默认只复习「到期词 + 少量新词」，
// 不再把整个词库（296 张）塞进一轮复习。
export const REVIEW_DUE_LIMIT = 20;   // 单次复习到期词上限
export const REVIEW_NEW_LIMIT = 10;   // 单次复习新词上限
export function reviewEntry(w) { return srsTable[String(w).toLowerCase()] || null; }
export function isDueToday(w, today) { const e = reviewEntry(w); return !!(e && e.due && e.due <= today); }

export function buildReviewDeck(mode /* 'smart' | 'all' */) {
  const today = fmtLocalDate(new Date());
  if (mode === 'all') return [...vocab];
  const due = vocab.filter(v => isDueToday(v.w, today))
                   .sort((a, b) => ((reviewEntry(a.w) || {}).level || 0) - ((reviewEntry(b.w) || {}).level || 0))
                   .slice(0, REVIEW_DUE_LIMIT);
  const fresh = vocab.filter(v => !reviewEntry(v.w)).slice(0, REVIEW_NEW_LIMIT);
  const unfamiliar = (loadReview().unfamiliar || []).map(findVocab).filter(Boolean)
                   .filter(v => !due.includes(v) && !fresh.includes(v));
  return [...unfamiliar, ...due, ...fresh];
}
// 按钮文案用的计数：到期数（截断到限额）+ 新词数（截断到限额）
export function reviewSmartCounts() {
  const today = fmtLocalDate(new Date());
  const due = Math.min(vocab.filter(v => isDueToday(v.w, today)).length, REVIEW_DUE_LIMIT);
  const fresh = Math.min(vocab.filter(v => !reviewEntry(v.w)).length, REVIEW_NEW_LIMIT);
  return { due, fresh };
}

// FIX-11：SRS 上报改为 async——成功返回 true，失败入本地重试队列（下次进词汇页/首页重放，幂等）
export { SRS_QUEUE_KEY }; // FE-01：lingoleap:srs-queue
export async function srsRecord(w, result) {
  try {
    const r = await fetch('/api/reviews', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ word: w, result }),
      signal: AbortSignal.timeout(TIMEOUT.reviews),
    });
    if (!r.ok) { queueSrs(w, result); return false; }
    return true;
  } catch (_) { queueSrs(w, result); return false; }
}
export function queueSrs(w, result) {
  // 失败重试队列（同词同结果累加 attempts；重放成功后移除——后端 SM-2 重复 POST 幂等无副作用）
  const q = safeParse(SRS_QUEUE_KEY, []);
  const hit = q.find(x => x.word === w && x.result === result);
  if (hit) hit.attempts += 1; else q.push({ word: w, result, attempts: 1 });
  localStorage.setItem(SRS_QUEUE_KEY, JSON.stringify(q));
}
export async function replaySrsQueue() {
  const q = safeParse(SRS_QUEUE_KEY, []);
  if (!q.length) return;
  const remain = [];
  for (const item of q) {
    const ok = await srsRecord(item.word, item.result);
    if (!ok) { item.attempts -= 1; remain.push(item); } // srsRecord 失败会自动入队，这里减掉避免重复计数
  }
  localStorage.setItem(SRS_QUEUE_KEY, JSON.stringify(remain));
}
// srsReset(w)：删除该词的 SRS 记录（生词本「同时重置复习记录」用；后端 DELETE /api/reviews/{word}）
export async function srsReset(w) {
  try {
    const r = await fetch('/api/reviews/' + encodeURIComponent(w), { method: 'DELETE' });
    return r.ok;
  } catch (_) { return false; }
}

// V-02：分类筛选 + 搜索状态（vocab.json 的 cat 实际取值：daily/travel/work/study）