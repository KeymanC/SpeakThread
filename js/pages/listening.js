/* SpeakThread — js/pages/listening.js：听读练习页（2026-12-29 用户要求；同日完善）。
 * 原「听写练习」按钮从聊天页移除，改为学习模块里的独立页面（位于 AI 语音聊天与情景课程之间）。
 * 玩法：🔊 播放音频（Piper TTS）/ 🐢 慢速（倍率随「慢速播放速度」设置 0.75×/0.5×）→ 👀 揭示句子 → 🎤 盲听跟读比对（/api/score 同链路）。
 * （评审BUG-13 P2-2：跟读按钮揭示后才出现，副标题口径改为「听音→揭示→跟读」）
 * 题库 data/listening.json（120 句：日常/出行/职场/生活/学习 × 简单/中等/挑战）。
 * 完善项（2026-12-29）：
 *   ① 今日计数改用本地时区日期（原来用 UTC，早上 8 点前会记到昨天）；
 *   ② 题库加载失败后可重试（loadPromise 不再缓存失败结果）；
 *   ③ 慢速播放（倍率随设置，听连读弱读）；
 *   ④ 出题模式：随机（默认）/ 顺序（跟题库走，适合从头刷），模式持久化；
 *   ⑤ 掌握度记录：每句最高分存 localStorage，≥85 分标「✓ 已掌握」，页脚统计掌握句数；
 *   ⑥ 快捷键：听读页激活时 R=重播本句、N=下一题（与 shortcuts.js 协调）。
 * FIX-03（评审 F-3，2026-12-29）：掌握度/今日计数/分类计数迁移后端（progress.json
 *   listenBest/listenDone/listenCats，与 /api/progress 同链路、多标签页同源）；
 *   localStorage 旧键保留为镜像与离线兜底——写入时透传后端，进页拉后端合并（只升不降/取大），
 *   旧本地数据一次性迁移到后端（ll-listen-synced-v1 标记）。
 * 无循环依赖：只被 main.js 引用（goto 钩子 + 顶层接线），依赖 dom/api/practice/tts。 */
import { TIMEOUT } from '../core/api.js';
import { esc, toast } from '../core/dom.js';
import { attachScorePanel, recordAndScore, diffSentence } from '../services/practice.js';
import { reportDrillDone, markFocusDone } from '../services/learnerProfile.js'; // R8 WP2（AC-WP2-05）：跟读比对 → 自动点亮今日重点「听读」
import { reportProgress } from '../services/progress.js'; // 评审BUG-07：跟读耗时计入学习时长；FIX-03：听读统计透传后端
import { ttsSpeak, ttsSpeakBtn } from '../services/tts.js';
import { slowPlaybackRate, voiceSettings } from '../services/settings/voice.js'; // 2026-12-30：🐢 慢速倍率走「慢速播放速度」设置（0.75×/0.5×）；FIX-R9-WP9#9：进页自动朗读看「自动朗读」开关
import { backendOnline } from '../services/models.js';    // NEW-01：听写错题归档需要后端在线
import { pickNextSentence } from './chat/fixbook.js';    // FEAT-R6-03：下一句选题（纯函数，node 可测）
import { LISTEN_MODE_KEY as MODE_KEY, LISTEN_BEST_KEY as BEST_KEY, LISTEN_DONE_KEY as DONE_KEY,
         LISTEN_CATS_KEY as CATS_KEY, LISTEN_DICT_KEY as DICT_KEY } from '../core/store.js';
// MU-3（2026-12-29 多用户隔离）：听读页键改走 store.js 的用户命名空间常量
// （'lingoleap:<uid>:ll-listen-*-v1'），掌握度/计数不再跨用户串数据。
const MIG_KEY = 'll-listen-synced-v1';  // FIX-03：旧 localStorage 听读数据已迁移到后端的标记（全局一次性标记）

const CAT_NAMES = { daily: '日常', travel: '出行', work: '职场', life: '生活', study: '学习' };
const LEVEL_NAMES = { easy: '简单', medium: '中等', hard: '挑战' };
const CATS_KEEP_DAYS = 60;              // 分类计数最多保留 60 天（周报只用最近 30 天，留余量）
const MASTER_PASS = 85;                 // 与评分面板 good 档一致：≥85 分算掌握

let items = [];          // 题库全量
let loadPromise = null;  // 首次加载 promise（成功才缓存；失败置 null 以便重试）
let loaded = false;      // 题库是否已成功加载
let pool = [];           // 当前筛选后的题池
let cur = null;          // 当前题目
let lastId = null;       // 上一题 id（随机模式避免连续重复）
let seqIdx = 0;          // 顺序模式的指针
let cat = 'all', level = 'all';
let onlyUnmastered = false;  // FE-15（pm-round3 M2）：只看未掌握（ll-listen-best-v1 无记录或 <85 分）
let mode = localStorage.getItem(MODE_KEY) === 'seq' ? 'seq' : 'random';
let dictMode = localStorage.getItem(DICT_KEY) === '1'; // NEW-01：听写模式开关
let pickT0 = 0;              // NEW-01：当前题开始时间（听写耗时计入学习时长）

const $ = id => document.getElementById(id);
const metaEl = $('listen-meta'), sentenceEl = $('listen-sentence'), zhEl = $('listen-zh'),
  tipEl = $('listen-tip'), scoreWrap = $('listen-score'), emptyEl = $('listen-empty'),
  countEl = $('listen-count'), doneEl = $('listen-done'), masteredEl = $('listen-mastered'),
  btnPlay = $('btn-listen-play'), btnSlow = $('btn-listen-slow'), btnShadow = $('btn-listen-shadow'),
  btnReveal = $('btn-listen-reveal'), btnNext = $('btn-listen-next'), btnMode = $('btn-listen-mode'),
  btnRetry = $('btn-listen-retry'), btnBestReset = $('btn-listen-best-reset'),
  btnDict = $('btn-listen-dict'), dictWrap = $('listen-dict'), dictInput = $('listen-dict-input'),
  btnDictSubmit = $('btn-listen-dict-submit'), placeholderEl = $('listen-placeholder'); // FIX-R9-WP9#9

// ---------- 题库加载（失败可重试） ----------
async function loadItems() {
  if (loaded) return; // 已成功加载过：直接返回（重复进页不重拉）
  if (loadPromise) return loadPromise;
  loadPromise = (async () => {
    try {
      const r = await fetch('/data/listening.json', { signal: AbortSignal.timeout(TIMEOUT.health) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      items = (Array.isArray(d.items) ? d.items : []).filter(it =>
        it && String(it.en || '').trim() && CAT_NAMES[it.cat] && LEVEL_NAMES[it.level]);
      loaded = true;
      applyFilter();
      if (!pool.length) { showEmpty(false); refreshFoot(); return; }
      pickNext();
    } catch (e) {
      loadPromise = null; // 允许重试
      showEmpty(true);
      console.error('listening.json 加载失败：', e);
    }
  })();
  return loadPromise;
}
function showEmpty(failed) {
  if (placeholderEl) placeholderEl.hidden = true; // FIX-R9-WP9#9：空态时占位提示让位
  emptyEl.hidden = false;
  btnRetry.hidden = !failed;
  emptyEl.textContent = failed
    ? '题库加载失败——请确认后端服务在运行，然后点下面的重试。'
    : '没有符合条件的句子。';
}
// ---------- FIX-03：与后端同源（掌握度/今日计数）+ 旧数据一次性迁移 ----------
// 进页时拉后端 listenBest/listenDone，与本地镜像合并：掌握度只升不降、今日计数取大。
// 后端不可用 → 静默降级用本地镜像（离线练习不丢 UI 计数）。
async function syncFromServer() {
  try {
    const r = await fetch('/api/progress?lite=1', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (!r.ok) return;
    const j = await r.json();
    const data = (j && j.progress) || {};
    const all = readBest();
    let changed = false;
    for (const [id, v] of Object.entries(data.listenBest || {})) {
      const sc = (v && typeof v === 'object') ? v.score : v;
      if (typeof sc === 'number' && sc > (all[id] ?? 0)) { all[id] = sc; changed = true; }
    }
    if (changed) { try { localStorage.setItem(BEST_KEY, JSON.stringify(all)); } catch (_) {} }
    const serverDone = parseInt((data.listenDone || {})[todayStr()] || 0) || 0;
    if (serverDone > todayDone()) {
      try { localStorage.setItem(DONE_KEY, JSON.stringify({ date: todayStr(), done: serverDone })); } catch (_) {}
    }
  } catch (_) { /* 后端离线：用本地镜像 */ }
}
// 一次性迁移：旧的 localStorage 掌握度/今日计数/分类计数 → 后端（只在后端在线且未迁移过时执行）
async function migrateLegacyLocal() {
  try { if (localStorage.getItem(MIG_KEY)) return; } catch (_) { return; }
  const all = readBest();
  if (!Object.keys(all).length) { try { localStorage.setItem(MIG_KEY, '1'); } catch (_) {} return; }
  try {
    const r = await fetch('/api/progress?lite=1', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (!r.ok) return; // 后端不可用：保留标记位，下次进页再迁
    await reportProgress('listen', { listen_best_map: all }); // 批量掌握度（只升不降）
    const d = JSON.parse(localStorage.getItem(DONE_KEY) || 'null');
    const done = d && d.date === todayStr() ? (d.done || 0) : 0;
    const cats = JSON.parse(localStorage.getItem(CATS_KEY) || '{}');
    const dayCats = cats[todayStr()] || {};
    await reportProgress('listen', { ...(done ? { listen_done: done } : {}), ...(Object.keys(dayCats).length ? { listen_cat: dayCats } : {}) });
    try { localStorage.setItem(MIG_KEY, '1'); } catch (_) {}
  } catch (_) { /* 迁移失败：不标记，下次进页重试 */ }
}
// 进页钩子（main.js goto('listening') 调）：与后端同源 → 出第一题（失败时每次进页都会重试）
export async function initListeningPage() {
  await syncFromServer();
  await migrateLegacyLocal();
  await loadItems();
  // FIX-R9-WP9#9（v0.7.16）：进页后若「自动朗读」开着 → 自动播一次当前句
  // （ttsSpeak 内部：开关关→跳过；TTS 未就绪→走 60 秒节流提示，不刷屏）
  if (pool.length && cur && voiceSettings.tts !== false) ttsSpeak(cur.en);
}

// ---------- 筛选 ----------
function applyFilter() {
  // FE-15：「只看未掌握」叠加过滤——ll-listen-best-v1 无记录或最高分 <85 的句子才进题池
  const best = readBest();
  pool = items.filter(it => (cat === 'all' || it.cat === cat) && (level === 'all' || it.level === level) &&
    (!onlyUnmastered || (best[it.id] ?? 0) < MASTER_PASS));
  seqIdx = 0; // 筛选变了，顺序指针归零
  refreshFilterBar(); // 更新工具条：句数计数 + 清除筛选按钮显隐
  refreshFoot();
}
// 筛选工具条（2026-12-29 重设计）：实时显示当前筛选命中的句数；
// 任一筛选离开「全部」时显示「↺ 清除筛选」按钮（含「只看未掌握」开关）
function refreshFilterBar() {
  const count = $('listen-filter-count'), reset = $('btn-listen-reset');
  if (count) count.textContent = loaded ? `共 ${pool.length} 句` : '题库加载中…';
  if (reset) reset.hidden = !(cat !== 'all' || level !== 'all' || onlyUnmastered);
}
function wireFilter(containerId, attr, setVal) {
  const box = $(containerId);
  if (!box) return;
  box.querySelectorAll('.fchip').forEach(b => b.addEventListener('click', () => {
    box.querySelectorAll('.fchip').forEach(c => c.classList.remove('active'));
    b.classList.add('active');
    setVal(b.dataset[attr]);
    applyFilter();
    // 当前题不在新题池里 → 换一题；池空了 → 显示空提示
    if (!pool.length) { cur = null; showEmpty(false); return; }
    if (!cur || !pool.includes(cur)) { pickNext(); return; }
    refreshFoot();
  }));
}
wireFilter('listen-cat-filter', 'cat', v => { cat = v; });
wireFilter('listen-level-filter', 'level', v => { level = v; });
// 清除筛选：两组 chip 回到「全部」+「只看未掌握」关掉，重新出题
const btnReset = $('btn-listen-reset');
if (btnReset) btnReset.addEventListener('click', () => {
  ['listen-cat-filter', 'listen-level-filter'].forEach(id => {
    const box = $(id);
    if (!box) return;
    const attr = id === 'listen-cat-filter' ? 'cat' : 'level';
    box.querySelectorAll('.fchip').forEach(c => c.classList.toggle('active', c.dataset[attr] === 'all'));
  });
  cat = 'all'; level = 'all';
  onlyUnmastered = false;
  const un = $('btn-listen-unmastered');
  if (un) un.classList.remove('active');
  applyFilter();
  if (pool.length) pickNext(); // 清除筛选后重新出题，让标签与题池状态一致
});
// FE-15：「只看未掌握」开关 chip（与分类/难度同款交互；开关后当前题不在池里则换一题）
const btnUnmastered = $('btn-listen-unmastered');
if (btnUnmastered) btnUnmastered.addEventListener('click', () => {
  onlyUnmastered = !onlyUnmastered;
  btnUnmastered.classList.toggle('active', onlyUnmastered);
  applyFilter();
  if (!pool.length) { cur = null; showEmpty(false); return; }
  if (!cur || !pool.includes(cur)) pickNext();
});

// ---------- 出题 / 换题 ----------
function pickNext() {
  if (!pool.length) return;
  let it;
  if (mode === 'seq') {
    it = pool[seqIdx % pool.length];
    seqIdx += 1;
  } else {
    it = pool[Math.floor(Math.random() * pool.length)];
    if (pool.length > 1 && it.id === lastId) it = pool[(pool.indexOf(it) + 1) % pool.length];
  }
  selectSentence(it); // 锁定选定题目并走同一套 UI 重置
}
// FEAT-R6-03：选定某一道题并重置 UI（「下一句」按钮要指定题目，不能走随机/顺序选择）
function selectSentence(it) {
  cur = it;
  lastId = it.id;
  // 重置 UI：隐藏句子/提示/评分/空提示，收起跟读按钮；
  // NEW-01：听写模式隐藏「揭示」（防止提前看答案）、显示输入区；跟读模式相反
  // FIX-R9-WP9#9：句子未揭示 → 显示占位提示（避免首屏大面积空白）
  // R10-WP6 §7.1：每题重置时空态提示回默认文案（上一题播放失败的红字不残留）
  if (placeholderEl) placeholderEl.hidden = false;
  if (hintEl) hintEl.innerHTML = HINT_DEFAULT;
  emptyEl.hidden = true; btnRetry.hidden = true;
  sentenceEl.hidden = true; sentenceEl.textContent = '';
  zhEl.hidden = true; zhEl.textContent = '';
  tipEl.hidden = true; tipEl.textContent = '';
  scoreWrap.innerHTML = '';
  btnShadow.hidden = true;
  btnReveal.hidden = dictMode;
  dictWrap.hidden = !dictMode;
  if (dictInput) dictInput.value = '';
  pickT0 = Date.now(); // NEW-01：听写耗时从出题时刻起算
  renderMeta();
  refreshFoot();
}
// 题目元信息标签（分类/难度/场景/掌握度）——单独抽出供「重置掌握度」后就地刷新
function renderMeta() {
  if (!cur) return;
  const best = readBest()[cur.id];
  const tag = best >= MASTER_PASS ? `<span class="listen-tag mastered">✓ 已掌握 ${best} 分</span>` : '';
  metaEl.innerHTML =
    `<span class="listen-tag">${CAT_NAMES[cur.cat]}</span>` +
    `<span class="listen-tag">${LEVEL_NAMES[cur.level]}</span>` +
    (cur.scene ? `<span class="listen-tag scene">${esc(cur.scene)}</span>` : '') + tag;
}

// ---------- 出题模式切换 ----------
function refreshModeBtn() {
  btnMode.textContent = mode === 'seq' ? '📋 顺序出题' : '🔀 随机出题';
  btnMode.title = mode === 'seq' ? '按题库顺序出题，点一下切回随机' : '随机出题，点一下切换为按题库顺序刷';
}
if (btnMode) btnMode.addEventListener('click', () => {
  mode = mode === 'seq' ? 'random' : 'seq';
  try { localStorage.setItem(MODE_KEY, mode); } catch (_) {}
  refreshModeBtn();
  if (pool.length) { seqIdx = 0; pickNext(); btnPlay.click(); }
});

// ---------- NEW-01（评审 N-1）：听写模式 ----------
// 出题模式加「听写」：播放句子 → 输入框写出整句 → 提交后词级 diff 判分
// （diffSentence：大小写/标点宽容，命中绿/写错红/漏词划线），
// 分数与跟读同口径入后端（listen_best/listen_done/listen_cat，FIX-03 字段）；
// 不满分且后端在线时归档错题本（/api/mistakes：orig=听写原文 → fixed=正确句子）。
function refreshDictBtn() {
  btnDict.textContent = dictMode ? '✍️ 听写模式 · 开' : '✍️ 听写模式';
  btnDict.classList.toggle('active', dictMode);
  btnDict.title = dictMode
    ? '听写模式已开——听音写出整句，点一下切回跟读比对'
    : '切换到听写模式：听音写出整句并提交判分';
}
if (btnDict) btnDict.addEventListener('click', () => {
  dictMode = !dictMode;
  try { localStorage.setItem(DICT_KEY, dictMode ? '1' : ''); } catch (_) {}
  refreshDictBtn();
  refreshFoot(); // FIX-23：页脚口径随模式切换即时更新（跟读 ↔ 练）
  // FIX-R2-05：切听写不再无条件换题。
  // 当前句已"揭示"（答案已泄露）才换题并明确告知；未揭示则保持原句，避免用户对着旧题作答被判 0 分。
  const revealed = !sentenceEl.hidden && !!(cur && cur.en);
  if (dictMode) {
    if (revealed && pool.length) {
      seqIdx = 0; pickNext(); btnPlay.click();
      toast('已切换到听写模式，换一题并播放', 'info');
    } else {
      // 保持当前句，就地切 UI（与 pickNext 的隐藏逻辑一致）
      sentenceEl.hidden = true; sentenceEl.textContent = '';
      zhEl.hidden = true; zhEl.textContent = '';
      tipEl.hidden = true; tipEl.textContent = '';
      scoreWrap.innerHTML = '';
      btnShadow.hidden = true;
      btnReveal.hidden = true;
      dictWrap.hidden = false;
      if (dictInput) dictInput.value = '';
      pickT0 = Date.now();
    }
  } else {
    // 切回跟读：保持当前句；「揭示」入口无条件恢复（未揭示才能点，已揭示再点也只是重渲染对照）
    btnReveal.hidden = false;
    dictWrap.hidden = true;
    if (dictInput) dictInput.value = '';
  }
});
// 提交判分：词级 diff → 面板 + 揭示对照 + 后端同口径落分（听读掌握度/今日计数/分类）
function submitDictation() {
  if (!cur) { toast('没有可练的句子', 'info'); return; }
  const typed = dictInput.value.trim();
  if (!typed) { toast('请先写出你听到的句子再提交', 'info'); dictInput.focus(); return; }
  const d = diffSentence(cur.en, typed);
  const secs = +((Math.max(1000, Date.now() - pickT0) / 1000).toFixed(2)); // 听+写真实耗时（秒，R10 起计时口径）
  const mins = +(secs / 60 + 0.1).toFixed(2); // 听+写耗时折算分钟（mins/secs 同源，避免口径漂移）
  const sid = String(cur.id ?? cur.en ?? '').slice(0, 80); // FIX-R6-07：句子 id（与错题本 dictation_sentence_id 同值）
  // 与跟读同口径（FIX-R5-10，v0.7.12）：听写单独计 dictation_rounds（不再混进 listen_rounds「跟读句数」）；
  // 今日任务「完成 3 句听读练习（跟读或听写）」= listen_rounds + dictation_rounds。
  // FIX-R6-07：带 dictation_sentence_id——后端按句子聚合「反复错同一句」
  // R10 WP1（A1-2）：secs 与 mins 同源上报，后端校验后并入累计
  reportProgress('listen', { mins, secs, dictation_rounds: 1, listen_rounds: 0, dictation_sentence_id: sid,
    listen_best: { id: cur.id, score: d.score }, listen_done: 1, listen_cat: cur.cat });
  // 错题本归档：写错/漏词/多写（不满分）时，把听写原文→正确句子存进易错点
  // FIX-R5-12（v0.7.12）：0 命中（score==0）不收进错题本——多半是误触/噪声，只记一次失败（进度照旧上报）
  if (backendOnline && d.score < 100 && d.score > 0) {
    const wrongN = d.words.filter(w => w.status !== 'ok').length;
    fetch('/api/mistakes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ orig: typed, fixed: cur.en, kind: "dictation", // NEW-R2-03：听写错题标类型
        why: `听写练习：${wrongN} 处写错/漏词/多写（得分 ${d.score}）`, scene: cur.scene || '' }),
      signal: AbortSignal.timeout(TIMEOUT.report),
    }).catch(() => {}); // 静默失败不影响判分展示
  }
  reveal();               // 揭示句子 + 中文 + 提示做对照
  btnShadow.hidden = false; // 判分后可跟读巩固发音
  // FIX-R5-11（v0.7.12）：听写面板「✍️ 重写」——清空输入框与面板，焦点回输入框再答一次
  // FIX-R6-07（v0.7.13）：重写时必须把已揭示的答案藏回去，否则「不看原文再答一次」无从谈起；
  // 满分文案改口 + FEAT-R6-03「▶ 下一句」（未掌握优先选题，环回；全掌握回第一句）
  attachScorePanel(scoreWrap, d, {
    rewrite: () => {
      if (dictInput) { dictInput.value = ''; dictInput.focus(); }
      scoreWrap.innerHTML = '';
      // 关键：藏回句子/中文/提示（submitDictation 提交后还会再揭示）
      if (cur) {
        sentenceEl.hidden = true; sentenceEl.textContent = '';
        zhEl.hidden = true; zhEl.textContent = '';
        tipEl.hidden = true; tipEl.textContent = '';
        if (dictInput) dictInput.placeholder = '不看原文，再写一遍…';
        btnShadow.hidden = true; // 跟读按钮也一并收起（重写期间不展示答案语境）
      }
    },
    onNext: () => {
      const best = readBest();
      const masteredIds = Object.keys(best).filter(id => best[id] >= MASTER_PASS);
      const next = pickNextSentence(pool, cur && cur.id, masteredIds);
      if (!next || (pool.length <= 1 && cur && next.id === cur.id)) { toast('没有下一句了', 'info'); return; }
      selectSentence(next); // 锁定「下一句」题目并重置 UI（不走随机/顺序选择）
      btnPlay.click();
    },
  });
  markDone(); noteBest(cur.id, d.score); noteCats(cur.cat);
  refreshFoot();
}
if (btnDictSubmit) btnDictSubmit.addEventListener('click', submitDictation);
// 输入框：回车 = 提交判分（shortcuts.js 已排除输入框内的快捷键）
if (dictInput) dictInput.addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); submitDictation(); }
});

// ---------- 掌握度记录（每句最高分） ----------
function readBest() {
  try { return JSON.parse(localStorage.getItem(BEST_KEY) || '{}'); } catch { return {}; }
}
function noteBest(id, score) {
  const all = readBest();
  if (!(all[id] >= score)) { // 只升不降
    all[id] = Math.max(all[id] ?? 0, score);
    try { localStorage.setItem(BEST_KEY, JSON.stringify(all)); } catch (_) {}
  }
}
function masteredCount() {
  const all = readBest();
  return Object.values(all).filter(v => v >= MASTER_PASS).length;
}

// ---------- 今日完成计数（本地时区日期，跨天重置） ----------
function todayStr() {
  const d = new Date();
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
function todayDone() {
  try {
    const d = JSON.parse(localStorage.getItem(DONE_KEY) || 'null');
    return d && d.date === todayStr() ? d.done : 0;
  } catch { return 0; }
}
function markDone() {
  const today = todayStr();
  try {
    const d = JSON.parse(localStorage.getItem(DONE_KEY) || 'null');
    const done = (d && d.date === today ? d.done : 0) + 1;
    localStorage.setItem(DONE_KEY, JSON.stringify({ date: today, done }));
  } catch { /* 隐私模式等写入失败：计数丢了不影响练习 */ }
  refreshFoot();
}
// NF-05（pm-round3）：按分类记每日跟读计数——周报「听读按分类分布」的数据源。
// 结构 { 本地时区日期: {cat: 次数} }，沿用 done 键口径；最多保留 CATS_KEEP_DAYS 天。
function noteCats(cat) {
  const today = todayStr();
  try {
    const d = JSON.parse(localStorage.getItem(CATS_KEY) || '{}');
    const day = d[today] || {};
    day[cat] = (day[cat] || 0) + 1;
    d[today] = day;
    const dates = Object.keys(d).sort();
    while (dates.length > CATS_KEEP_DAYS) { delete d[dates.shift()]; }
    localStorage.setItem(CATS_KEY, JSON.stringify(d));
  } catch { /* 写入失败不影响练习 */ }
}
function refreshFoot() {
  countEl.textContent = pool.length ? `题池 ${pool.length} 句` : '';
  const done = todayDone();
  // FIX-23（评审）：听写模式下「跟读」口径失真——按当前模式选词（计数仍是同一份 listen_done）
  doneEl.textContent = done ? `今日已${dictMode ? '练' : '跟读'} ${done} 句` : '';
  const m = masteredCount();
  masteredEl.textContent = m ? `已掌握 ${m} 句` : '';
  // NF-02：有掌握度记录才显示「重置掌握度」按钮
  if (btnBestReset) btnBestReset.hidden = Object.keys(readBest()).length === 0;
}
// NF-02（pm-round3）：重置掌握度——confirm 后清 ll-listen-best-v1，
// 当前题仍在题池则就地刷新标签，否则重新出题；「只看未掌握」开启时题池扩大也要重算
if (btnBestReset) btnBestReset.addEventListener('click', () => {
  if (!window.confirm('清空所有句子的掌握度记录？此操作不可撤销。')) return;
  try { localStorage.removeItem(BEST_KEY); } catch (_) {}
  // FIX-03：后端 listenBest 一并清空（同源，多标签页一致）；后端离线时本地镜像已清
  try { reportProgress('listen', { listen_reset_best: true }); } catch (_) {}
  applyFilter();
  if (!pool.length) { cur = null; showEmpty(false); return; }
  if (cur && pool.includes(cur)) renderMeta();
  else pickNext();
  refreshFoot();
  toast('↻ 掌握度记录已重置', 'info');
});

// ---------- 按钮 ----------
// FE-12/FE-13（pm-round3 M0/M1）：播放/慢速走 ttsSpeakBtn——
// 合成中按钮显示「合成中…」，播放时挂 .speaking 三根跳动条，失败/被取代回落
// R10-WP6 §7.1：空态大播放按钮（btn-listen-bigplay）与 🔊 播放共用同一处理函数
const hintEl = $('listen-placeholder-hint');
const HINT_DEFAULT = '快捷键：<kbd>R</kbd> 重播 · <kbd>N</kbd> 换一题 · 听后可「👀 揭示句子」对照文本';
function playCurrent(btn) {
  if (!cur) { toast(loaded ? '没有可练的句子' : '题库还没加载好，稍后再试', 'info'); return; }
  ttsSpeakBtn(btn, cur.en, {
    onFail: (e, info) => {
      // R10-WP6 §7.1：播放失败/被浏览器拦截 → 空态提示给出可点的重新开始入口
      if (info && info.superseded) return;
      if (hintEl) hintEl.innerHTML = '⚠️ 播放未成功（语音引擎未就绪或被浏览器拦截）——点上面的 ▶ 按钮重新开始。';
    },
  });
}
if (btnPlay) btnPlay.addEventListener('click', () => playCurrent(btnPlay)); // 用户主动发起 → 强制播放，不受「AI 自动朗读」开关限制
const btnBigPlay = $('btn-listen-bigplay');
if (btnBigPlay) btnBigPlay.addEventListener('click', () => playCurrent(btnBigPlay));
if (btnSlow) btnSlow.addEventListener('click', () => {
  if (!cur) { toast(loaded ? '没有可练的句子' : '题库还没加载好，稍后再试', 'info'); return; }
  ttsSpeakBtn(btnSlow, cur.en, { rate: slowPlaybackRate() }); // 慢速：倍率随「慢速播放速度」设置（听清连读和弱读）
});
if (btnReveal) btnReveal.addEventListener('click', () => {
  if (!cur) { toast(loaded ? '没有可练的句子' : '题库还没加载好，稍后再试', 'info'); return; }
  reveal();
});
function reveal() {
  if (placeholderEl) placeholderEl.hidden = true; // FIX-R9-WP9#9：已揭示，占位提示让位
  sentenceEl.innerHTML = esc(cur.en);
  zhEl.textContent = cur.zh || '';
  tipEl.textContent = cur.tip ? `💡 ${cur.tip}` : '';
  sentenceEl.hidden = false; zhEl.hidden = false; tipEl.hidden = !cur.tip;
  btnShadow.hidden = false; // 揭示后可跟读比对
  btnReveal.hidden = true;  // 已揭示，避免重复点
}
if (btnShadow) btnShadow.addEventListener('click', () => {
  if (!cur) return;
  // 评审BUG-07（P1-2）：跟读真实耗时（录音+评分）折算分钟计入学习进度
  const t0 = Date.now();
  const shadowRender = d => {
    const secs = +((Math.max(1000, Date.now() - t0) / 1000).toFixed(2)); // 录音真实耗时（秒，R10 起计时口径）
    const mins = +((secs / 60) + 0.2).toFixed(2); // 录音耗时 + 0.2 基准折算分钟（mins/secs 同源）
    // F-01：听读跟读计 listen_rounds（今日任务清单口径），不再冒充「对话轮数」rounds
    // FIX-03：掌握度/今日计数/分类计数同一次上报透传后端（多标签页同源）；
    // 下方 noteBest/markDone/noteCats 仍写本地镜像，后端离线时兜底
    // R10 WP1（A1-2）：secs 与 mins 同源上报，后端校验后并入累计
    reportProgress('listen', { mins, secs, listen_rounds: 1,
      listen_best: { id: cur.id, score: d.score }, listen_done: 1, listen_cat: cur.cat });
    // 评分面板挂在卡片底部；顺带揭示句子对照 + 记今日完成数 + 记掌握度
    reveal();
    // R8 WP2（评审 P1-02 / AC-WP2-05）：完成一次真实跟读比对 → drill_done(listening) 入账
    // + 自动点亮今日重点；eventId 按句幂等（同句重复打分不重复入账）；≥85 分视为做对
    try {
      reportDrillDone('listening', d.score >= 85, `listen:${cur.id}`, 'listen')
        .then(() => markFocusDone('listening'))
        .catch(() => {});
    } catch (_) {}
    // FIX-01：重录按钮 → 同一按钮/句子重新走评分（不记负面记录）
    attachScorePanel(scoreWrap, d, { onRerecord: () => recordAndScore(btnShadow, cur.en, shadowRender) });
    markDone();
    noteBest(cur.id, d.score);
    noteCats(cur.cat); // NF-05：按分类记今日计数（周报分布兜底）
    refreshFoot();
  };
  recordAndScore(btnShadow, cur.en, shadowRender);
});
if (btnNext) btnNext.addEventListener('click', () => {
  if (!pool.length) { toast('没有可练的句子', 'info'); return; }
  pickNext();
  btnPlay.click(); // 换题后直接播新题，省一次点击（ttsSpeak 内部会先停上一条）
});
if (btnRetry) btnRetry.addEventListener('click', () => {
  btnRetry.disabled = true;
  loadItems().finally(() => { btnRetry.disabled = false; });
});

refreshModeBtn();
refreshDictBtn(); // NEW-01：按持久化状态初始化听写模式按钮

// ---------- 快捷键支持（shortcuts.js 在听读页激活时调用） ----------
// R = 重播本句音频；N = 换下一题。返回 true 表示已处理。
export function listeningKeyAction(e) {
  if (!cur || !loaded) return false;
  if (e.key === 'r' || e.key === 'R') { btnPlay.click(); return true; }
  if (e.key === 'n' || e.key === 'N') { btnNext.click(); return true; }
  return false;
}

// ---------- F4（2026-12-30，docs/04 阶段 F4）：页面自注册进入钩子 ----------
// 内容 = main.js goto() 原 listening 块逐字搬运（async + .catch 口径不变）
export const pageHook = {
  id: 'listening',
  // 2026-12-29：进听读练习页时懒加载题库并出第一题（后端离线显示提示）
  enter() { initListeningPage().catch(e => console.error(e)); },
};