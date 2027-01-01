/* SpeakThread — js/pages/chat/lessonDebrief.js（FEAT-01，每课一卡 Lesson Debrief）。
 *
 * 文档《修复与新增功能开发文档》FEAT-01：课时结束后立即展示一张可回看的成果卡
 * （目标句最佳匹配 / 本轮纠正 / 新词 / 用时 / 下一步入口），并 POST /api/lesson-runs
 * 落库（幂等：同 id 不重复；保存失败不阻断结束流程，只提示可重试）。
 *
 * 依赖纪律（防 ESM 环）：本模块只 import core/*（dom/api），不 import 任何页面模块——
 * buildLessonRun 的数据全部由调用方（session.js）传进来；卡片动作（再练本课/下一课/
 * 回课程页）由调用方注入回调。courses.js 只借用 noteLessonScore/clearScoreTrack/
 * fetchLessonRuns/showLessonDebrief（均为函数声明，环上安全）。
 */
import { esc, openModal, closeTopModal, toast } from '../../core/dom.js';
import { TIMEOUT } from '../../core/api.js';

// ---------- 目标句评分跟踪（跟读打分结果 → targets）----------
// key = 归一化句子（小写去标点）；value = {attempts, bestScore, advisory}
// 只记「本课」练过的句子，结束课时后 clearScoreTrack() 清零；上限 60 防膨胀。
const SCORE_TRACK_MAX = 60;
const scoreTrack = new Map();

const normKey = s => String(s || '').toLowerCase().replace(/[^a-z0-9']+/g, '');

// 跟读/听写评分回调（courses.js 的 data-l-shadow render 里调用）：
// 记尝试次数 + 最佳匹配分；advisory 取「最近一次」口径（最后一次是否建议核对）。
export function noteLessonScore(text, d) {
  const k = normKey(text);
  if (!k) return;
  const cur = scoreTrack.get(k) || { attempts: 0, bestScore: null, advisory: false };
  cur.attempts += 1;
  const score = Number(d && d.score);
  if (Number.isFinite(score)) cur.bestScore = Math.max(cur.bestScore == null ? 0 : cur.bestScore, Math.round(score));
  cur.advisory = !!(d && (d.advisory || (d.score < 85 && d.confidence !== 'high')));
  if (scoreTrack.size >= SCORE_TRACK_MAX) {
    const oldest = scoreTrack.keys().next().value; // Map 迭代序 = 插入序 → 删最旧
    if (oldest != null) scoreTrack.delete(oldest);
  }
  scoreTrack.set(k, cur);
}
export function clearScoreTrack() { scoreTrack.clear(); }

// 课时目标句 → targets 数组（未练过的句子 attempts:0/bestScore:null，卡片显示「未跟读」）
function targetsFrom(sentences) {
  return (Array.isArray(sentences) ? sentences : []).slice(0, 8).map(s => {
    const hit = scoreTrack.get(normKey(s));
    return hit
      ? { text: String(s).trim(), attempts: hit.attempts, bestScore: hit.bestScore, advisory: hit.advisory }
      : { text: String(s).trim(), attempts: 0, bestScore: null };
  });
}

// R8 WP2（§2.4 结课证据）：本课目标句中「练过且达标」的句子数——
// 跟读/听写尝试 ≥1 次且最佳分 ≥ minScore（默认 60，与后端 LESSON_COMPLETION_CRITERIA
// 口语路径 targetAttempts 同口径）。结束课时按钮组 evidence.target_attempts 用。
export function countTargetAttempts(sentences, minScore = 60) {
  return targetsFrom(sentences).filter(t => t.attempts > 0 && (t.bestScore || 0) >= minScore).length;
}

// ---------- ISO 时间（带本地偏移，后端 _ISO_RE 校验口径）----------
function toLocalIso(d) {
  const off = -d.getTimezoneOffset();
  const sign = off >= 0 ? '+' : '-';
  const abs = Math.abs(off);
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}${sign}${p(Math.floor(abs / 60))}:${p(abs % 60)}`;
}

// ---------- 组建一条课时记录（payload 与后端 /api/lesson-runs 契约对齐）----------
// opts: { stats:{realReplies,...}, startedMs, fixes:[{before,after,why}], newWords:[...], now:Date }
export function buildLessonRun(course, lesson, opts = {}) {
  const now = opts.now || new Date();
  const stats = opts.stats || {};
  const startedMs = opts.startedMs || now.getTime();
  const d = new Date(now);
  const p = n => String(n).padStart(2, '0');
  const id = `lr_${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}_${Math.random().toString(36).slice(2, 6)}`;
  const lessons = course && Array.isArray(course.lessons) ? course.lessons : [];
  const idx = lesson && Number.isInteger(lesson.idx) ? lesson.idx : null;
  const next = (idx != null && idx + 1 < lessons.length) ? idx + 1 : null;
  const fixes = (Array.isArray(opts.fixes) ? opts.fixes : [])
    .filter(f => f && (String(f.before || '').trim() || String(f.after || '').trim()))
    .slice(0, 20)
    .map(f => ({ orig: String(f.before || '').trim(), fix: String(f.after || '').trim(), why: String(f.why || '').trim() }));
  const elapsedMs = Math.max(0, now.getTime() - startedMs);
  return {
    id,
    courseId: course && course.id != null ? String(course.id) : String((course && course.idx) || ''),
    courseTitle: String((course && course.title) || '').slice(0, 200),
    lessonIdx: idx == null ? 0 : idx,
    lessonTitle: String((lesson && lesson.title) || '').slice(0, 200),
    startedAt: toLocalIso(new Date(startedMs)),
    endedAt: toLocalIso(d),
    // FIX-R5-14（v0.7.12）：分钟口径 Math.max(1, Math.round(ms/60000))（<1 分钟记 1 分钟并标 underOneMin，
    // 展示为「<1 分钟」而不是「0 分钟」）；realRounds 口径 =「真实回复轮数」（stats.realReplies，仅真实 LLM 回复计数，
    // 演示回复/系统消息不计——与 send() 的 noteSessionRealRound 同源）
    durationMins: elapsedMs < 60000 ? 1 : Math.max(1, Math.round(elapsedMs / 60000)),
    underOneMin: elapsedMs < 60000,
    realRounds: Math.max(0, Math.round(stats.realReplies || 0)),
    targets: targetsFrom(lesson && lesson.sentences),
    mistakes: fixes,
    newWords: (Array.isArray(opts.newWords) ? opts.newWords : []).slice(0, 12),
    nextLessonIdx: next,
  };
}

// ---------- 落库（失败不阻断：调用方 catch 后提示「记录保存失败，可重试」）----------
export async function saveLessonRun(run) {
  const r = await fetch('/api/lesson-runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(run),
    signal: AbortSignal.timeout(TIMEOUT.report),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(d.error || `保存失败（HTTP ${r.status}）`), { code: d.code });
  return d; // {ok, duplicate, total}
}

// ---------- 查询（课程详情「最近一次」徽章 / 回看卡片用）----------
export async function fetchLessonRuns(params = {}) {
  const q = new URLSearchParams();
  if (params.courseId != null && params.courseId !== '') q.set('courseId', String(params.courseId));
  if (params.limit) q.set('limit', String(params.limit));
  const qs = q.toString();
  const r = await fetch(`/api/lesson-runs${qs ? '?' + qs : ''}`, { signal: AbortSignal.timeout(TIMEOUT.progress) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `查询失败（HTTP ${r.status}）`);
  return Array.isArray(d.runs) ? d.runs : [];
}
export async function fetchLatestRun(courseId, lessonIdx) {
  const r = await fetch(`/api/lesson-runs/latest?courseId=${encodeURIComponent(courseId)}&lessonIdx=${lessonIdx}`,
    { signal: AbortSignal.timeout(TIMEOUT.progress) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `查询失败（HTTP ${r.status}）`);
  return d.run || null;
}

// ---------- 日期展示（12-30 口径，与徽章一致；courses.js 徽章也用它）----------
export function shortDate(iso) {
  const m = String(iso || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  return m ? `${m[2]}-${m[3]}` : '';
}

// ---------- Debrief 成果卡（openModal 只读卡片 + 内嵌三个动作按钮）----------
// actions: { onRetry?, onNext?, onBack? } —— 均为「先关卡片再执行」的回调（可省略）。
export function showLessonDebrief(run, actions = {}) {
  if (!run) return;
  const targetsHtml = (run.targets || []).map(t => {
    const line = t.attempts > 0
      ? (t.advisory ? '建议重录核对' : `最佳匹配 ${t.bestScore == null ? '—' : t.bestScore}%（${t.attempts} 次尝试）`)
      : '未跟读打分';
    return `<div class="debrief-row"><span class="debrief-target">${esc(t.text)}</span><span class="debrief-match ${t.attempts > 0 && !t.advisory && (t.bestScore || 0) >= 85 ? 'good' : 'soft'}">${esc(line)}</span></div>`;
  }).join('') || '<div class="debrief-row"><span class="debrief-sub">本课句型未跟读打分</span></div>';
  const fixes = (run.mistakes || []).slice(0, 5);
  const fixesHtml = fixes.length
    ? `<div class="debrief-sub">本轮纠正 ${ (run.mistakes || []).length } 处：</div>` +
      fixes.map(m => `<div class="debrief-row"><span class="debrief-fix">${esc(m.orig || '—')} → ${esc(m.fix || '—')}</span>${m.why ? `<span class="debrief-sub">${esc(m.why)}</span>` : ''}</div>`).join('')
    : '<div class="debrief-sub">本轮没有语法纠正 🎉</div>';
  const wordsHtml = (run.newWords || []).length
    ? `<div class="debrief-chips">${(run.newWords || []).map(w => `<span class="debrief-chip">${esc(w)}</span>`).join('')}</div>`
    : '<div class="debrief-sub">本轮没有新词</div>';
  const bodyHtml =
    `<div class="debrief-card">` +
    `<div class="debrief-stats">⏱ ${run.underOneMin ? '<1 分钟' : (run.durationMins || 0) + ' 分钟'} · ${run.realRounds || 0} 轮真实回复</div>` +
    `<div class="debrief-block-title">🎯 本课目标句</div>${targetsHtml}` +
    `<div class="debrief-block-title">🔧 本轮纠正</div>${fixesHtml}` +
    `<div class="debrief-block-title">🌱 新词</div>${wordsHtml}` +
    `<div class="debrief-actions">` +
    `<button class="btn btn-ghost btn-sm" data-debrief="retry">🔁 再练本课</button>` +
    (run.nextLessonIdx != null ? '<button class="btn btn-ghost btn-sm" data-debrief="next">⏭ 下一课</button>' : '') +
    '<button class="btn btn-ghost btn-sm" data-debrief="back">📚 回课程页</button>' +
    '</div></div>';
  openModal({ title: `📋 ${run.courseTitle || ''}${run.lessonTitle ? ' · ' + esc(run.lessonTitle) : ''} 已完成`, bodyHtml });
  // 动作按钮挂进刚打开的卡片（openModal 同步建 DOM，可直接 querySelector）
  const card = document.getElementById('modal-mask') && document.getElementById('modal-mask').querySelector('.modal-card');
  if (!card) return;
  const act = name => { closeTopModal(); const fn = actions[name]; if (typeof fn === 'function') fn(); };
  const rb = card.querySelector('[data-debrief="retry"]');
  if (rb) rb.addEventListener('click', () => act('retry'));
  const nb = card.querySelector('[data-debrief="next"]');
  if (nb) nb.addEventListener('click', () => act('next'));
  const bb = card.querySelector('[data-debrief="back"]');
  if (bb) bb.addEventListener('click', () => act('back'));
}

// 保存成功后统一 Toast（文档体验流程第 4 点：关闭后提示可在课程详情回看）
export function debriefSavedToast(ok, duplicate) {
  toast(duplicate ? '本课记录已存在（未重复保存）✓' : '本课记录已保存，可在课程详情回看 ✓', 'success');
}
export function debriefSaveFailedToast(e) {
  toast(`⚠️ 课时记录保存失败（${e.message || '网络错误'}），不影响本次收尾`, 'error');
}