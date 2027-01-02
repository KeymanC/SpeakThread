/**
 * SpeakThread — js/pages/numbers.js（v0.7.25，低分项提升方案 §N1：数字读法专项）
 * 玩法：🔊 听句子（TTS）→ 🎤 朗读比对（复用跟读链路 recordAndScore → /api/score，
 *       分数只比 STT 转写，数字读法错在发音不看词形）→ 揭示句子 + 中文 + 朗读口径提示。
 * 掌握度：与听读同链路（listen_best 落分、id 前缀 num-；listen_done/listen_cat 计入今日任务与周报），
 *         另设本地「只看未掌握」开关（num-unmastered-v1，与听读页 onlyUnmastered 同思路）。
 * 无循环依赖：只被 main.js 引用（goto 钩子 + 顶层接线），依赖 dom/api/practice/tts/progress。
 */
import { TIMEOUT } from '../core/api.js';
import { esc, toast } from '../core/dom.js';
import { recordAndScore, attachScorePanel } from '../services/practice.js';
import { reportProgress } from '../services/progress.js';
import { ttsSpeak, ttsSpeakBtn } from '../services/tts.js';
import { slowPlaybackRate, voiceSettings } from '../services/settings/voice.js';
import { backendOnline } from '../services/models.js';

const MASTER_PASS = 85; // 与评分面板 good 档一致：≥85 分算掌握（同听读页口径）
const NUM_KEY = 'lingoleap:num-unmastered-v1'; // 只看未掌握开关（全局键：题库是公开数据，成绩按用户隔离在服务端）

let items = [];          // 题库全量
let loadPromise = null;  // 首次加载 promise（成功才缓存；失败置 null 以便重试）
let loaded = false;
let cur = null;
let lastId = null;
let best = {};           // {id: 最高分}（本用户）
let onlyUnmastered = localStorage.getItem(NUM_KEY) === '1';
let pickT0 = 0;

const $ = id => document.getElementById(id);
const metaEl = $('num-meta'), sentenceEl = $('num-sentence'), zhEl = $('num-zh'),
  tipEl = $('num-tip'), scoreWrap = $('num-score'), emptyEl = $('num-empty'),
  countEl = $('num-count'), btnPlay = $('btn-num-play'), btnSlow = $('btn-num-slow'),
  btnShadow = $('btn-num-shadow'), btnReveal = $('btn-num-reveal'), btnNext = $('btn-num-next'),
  btnUnm = $('btn-num-unmastered'), btnRetry = $('btn-num-retry'),
  bigPlay = $('btn-num-bigplay'), phHint = $('num-placeholder-hint');

function showLoadFail(msg) {
  emptyEl.hidden = false; emptyEl.textContent = msg;
  if (btnRetry) btnRetry.hidden = false;
}

// ---------- 题库加载（失败可重试，同听读页口径） ----------
async function loadItems() {
  if (loaded) return;
  if (loadPromise) return loadPromise;
  loadPromise = (async () => {
    try {
      const r = await fetch('/data/numbers.json', { signal: AbortSignal.timeout(TIMEOUT.health) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const j = await r.json();
      items = Array.isArray(j.items) ? j.items : [];
      loaded = true;
      loadPromise = null;
    } catch (e) {
      loadPromise = null; // 失败允许下次进页重试
      throw e;
    }
  })();
  return loadPromise;
}

// ---------- 掌握度：从 /api/progress 读 listenBest 里 num- 前缀条目 ----------
async function refreshBest() {
  const r = await fetch('/api/progress?lite=1', { signal: AbortSignal.timeout(TIMEOUT.progress) });
  const j = await r.json().catch(() => null);
  const data = (j && j.progress) || {};
  const b = data.listenBest || {};
  best = {};
  for (const [id, v] of Object.entries(b)) {
    if (!String(id).startsWith('num-')) continue;
    const sc = (v && typeof v === 'object') ? v.score : v;
    if (typeof sc === 'number') best[id] = Math.max(0, Math.min(100, Math.round(sc)));
  }
}

function readBestOf(id) { return Number(best[id] || 0); }

function poolFor() {
  return items.filter(it => !onlyUnmastered || readBestOf(it.id) < MASTER_PASS);
}

// ---------- 出题（未掌握优先，环回；同听读页 pickNextSentence 思路，独立实现避免循环依赖） ----------
function pickNext() {
  const pool = poolFor();
  if (!pool.length) { cur = null; renderEmpty(); return; }
  const mastered = pool.filter(it => readBestOf(it.id) >= MASTER_PASS);
  const candidates = mastered.length ? mastered : pool; // 全掌握 → 在全部里挑
  let pick = null;
  for (let i = 0; i < candidates.length; i++) {
    const idx = Math.floor(Math.random() * candidates.length);
    const it = candidates[(lastId ? -1 : 0) + idx] || candidates[idx];
    if (!lastId || it.id !== lastId) { pick = it; break; }
  }
  if (!pick) pick = candidates[0];
  selectItem(pick);
}

function selectItem(it) {
  cur = it;
  lastId = it.id;
  pickT0 = Date.now();
  sentenceEl.hidden = true; sentenceEl.textContent = '';
  zhEl.hidden = true; zhEl.textContent = '';
  tipEl.hidden = true; tipEl.textContent = '';
  scoreWrap.innerHTML = '';
  btnShadow.hidden = true;
  btnReveal.hidden = false;
  if (bigPlay) bigPlay.hidden = false; // 大播放按钮常驻到揭示（同听读页空态口径）
  emptyEl.hidden = true;
  renderMeta();
  renderCount();
}

function renderEmpty() {
  const pool = poolFor();
  if (pool.length) { emptyEl.hidden = true; if (countEl) countEl.textContent = `${pool.length} 句可练`; return; }
  emptyEl.hidden = false;
  if (bigPlay) bigPlay.hidden = true;
  if (phHint) phHint.hidden = true;
  const hasItems = items.length > 0;
  emptyEl.textContent = hasItems
    ? (onlyUnmastered ? '🎉 数字读法专项已全部掌握！关掉「只看未掌握」可以再巩固。' : '题库还没加载出来，请点重试。')
    : '题库加载中…';
}

function renderMeta() {
  if (!cur) return;
  const bs = readBestOf(cur.id);
  const tag = bs >= MASTER_PASS ? `<span class="listen-tag mastered">✓ 已掌握 ${bs} 分</span>` : '';
  metaEl.innerHTML = `<span class="listen-tag">数字专项</span>` + tag;
}

function renderCount() {
  const total = items.length;
  const done = items.filter(it => readBestOf(it.id) >= MASTER_PASS).length;
  const pool = poolFor();
  countEl.textContent = `${done} / ${total} 已掌握 · 当前题池 ${pool.length} 句`;
}

function reveal() {
  if (!cur) return;
  if (bigPlay) bigPlay.hidden = true; // 已揭示答案，收起大播放按钮
  sentenceEl.hidden = false; sentenceEl.textContent = cur.text;
  zhEl.hidden = false; zhEl.textContent = cur.hint || '';
  tipEl.hidden = false; tipEl.textContent = cur.answer ? '💡 ' + cur.answer : '';
  btnReveal.hidden = true;
}

// ---------- 跟读比对（复用跟读链路；分数进听读同口径） ----------
function doShadow() {
  if (!cur) return;
  if (!backendOnline) { toast('⚠️ 朗读比对需要后端运行，请先启动 start.bat', 'error'); return; }
  const secs = +((Math.max(1000, Date.now() - pickT0) / 1000).toFixed(2));
  recordAndScore(btnShadow, cur.text, d => {
    attachScorePanel(scoreWrap, d, {
      rewrite: () => { scoreWrap.innerHTML = ''; },
      onNext: () => { btnNext.click(); },
    });
    const sid = 'num-' + cur.id;
    reportProgress('listen', {
      mins: +(secs / 60 + 0.1).toFixed(2), secs,
      dictation_rounds: 0, listen_rounds: 1,
      listen_best: { id: sid, score: d.score ?? 0 },
      listen_done: 1, listen_cat: '数字专项',
    }).catch(() => {});
    // 掌握度：服务端 listenBest 是源（只升不降），就地同步本地副本
    if ((d.score ?? 0) > readBestOf(cur.id)) best[cur.id] = Math.round(d.score ?? 0);
    renderMeta(); renderCount();
    reveal();
    btnShadow.hidden = false; // 判分后可再跟读巩固
  });
}

// ---------- 按钮接线 ----------
if (btnPlay) btnPlay.addEventListener('click', () => {
  if (!cur) return;
  ttsSpeakBtn(btnPlay, cur.text, {});
});
if (bigPlay) bigPlay.addEventListener('click', () => { if (cur) ttsSpeak(cur.text); }); // 大播放按钮（空态期）
if (btnSlow) btnSlow.addEventListener('click', () => {
  if (!cur) return;
  if (voiceSettings.tts === false) { toast('⚠️ TTS 已关闭', 'info'); return; }
  ttsSpeakBtn(btnSlow, cur.text, { rate: slowPlaybackRate() });
});
if (btnShadow) btnShadow.addEventListener('click', doShadow);
if (btnReveal) btnReveal.addEventListener('click', () => { reveal(); });
if (btnNext) btnNext.addEventListener('click', () => { pickNext(); btnPlay && cur && ttsSpeakBtn(btnPlay, cur.text, {}); });
if (btnUnm) btnUnm.addEventListener('click', () => {
  onlyUnmastered = !onlyUnmastered;
  try { localStorage.setItem(NUM_KEY, onlyUnmastered ? '1' : ''); } catch (_) {}
  btnUnm.classList.toggle('active', onlyUnmastered);
  btnUnm.textContent = onlyUnmastered ? '🚫 只看未掌握 · 开' : '🚫 只看未掌握';
  refreshBest().then(() => { renderCount(); pickNext(); }).catch(() => {});
});
if (btnRetry) btnRetry.addEventListener('click', () => { initNumbersPage().catch(e => console.error(e)); });

export function numbersKeyAction(e) {
  if (!cur) return false;
  if (e.key === 'r' || e.key === 'R') { btnPlay.click(); return true; }
  if (e.key === 'n' || e.key === 'N') { btnNext.click(); return true; }
  return false;
}

// ---------- 进页钩子（F4：PAGE_HOOKS 查表分发） ----------
export async function initNumbersPage() {
  if (btnUnm) { btnUnm.classList.toggle('active', onlyUnmastered); btnUnm.textContent = onlyUnmastered ? '🚫 只看未掌握 · 开' : '🚫 只看未掌握'; }
  try { await loadItems(); } catch (e) {
    console.error('numbers.json 加载失败：', e);
    showLoadFail('⚠️ 数字题库加载失败，请点重试。');
    return;
  }
  if (btnRetry) btnRetry.hidden = true;
  try { await refreshBest(); } catch (_) { best = {}; } // 后端离线 → 掌握度按 0 显示
  renderCount();
  pickNext();
  if (cur && voiceSettings.tts !== false) ttsSpeak(cur.text); // 进页自动朗读看「自动朗读」开关（同听读页）
}

export const pageHook = {
  id: 'numbers',
  enter() { initNumbersPage().catch(e => console.error(e)); },
};
