/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { esc, openModal, toast } from './../core/dom.js';
import { TIMEOUT, apiPost } from './../core/api.js';
import { backendOnline } from './../services/models.js';
import { FALLBACK_VOCAB } from './../data/fallback-vocab.js';
import { input } from '././chat.js';
import { loadWb, saveWb } from '././wordbook.js';
import { reportProgress } from './../services/progress.js';
import { reportDrillDone, markFocusDone } from '../services/learnerProfile.js'; // FEAT-R5-03：错题重练完成上报 drill_done；R8 WP2：成功后自动点亮今日重点
import { buildReviewDeck, loadReview, refreshSrsDue, reviewSmartCounts, saveReview, srsRecord, replaySrsQueue, reviewEntry } from './../services/srs.js'; // F4：replaySrsQueue 随 vocab 页钩子走；FIX-17：reviewEntry 判新词
import { micHint } from './../services/stt.js';
import { userStorageKey } from './../core/store.js'; // FIX-04：用户作用域键（切用户现取）
import { ttsSpeak } from './../services/tts.js';
import { buildMistakesView } from './chat/fixbook.js'; // FIX-R6-08：错题本筛选态视图（纯函数，node 可测）

export let vocab = FALLBACK_VOCAB.slice();
// ESM import 绑定只读：courses.js 不能直接写 vocab，走这个 setter（顺带重建索引）
export function setVocabList(words) { vocab = words; rebuildVocabIdx(); }
// 审查修复（中-6）：词表索引——生词本/复习队列里 vocab.find 是 O(生词×词库) 线性扫，
// 词量涨后明显；Map 按小写词键 O(1) 查找。vocab 在 vocab.json 加载后会整体替换，
// 所以提供重建函数，加载完成处调用。
export let vocabIdx = new Map();
export function rebuildVocabIdx() {
  vocabIdx = new Map();
  for (const v of vocab) vocabIdx.set(String(v.w).toLowerCase(), v);
}
// 审查修复（细节）：updateVocabSub 在复习进行中不应重置按钮文案，
// 但 reviewRunning 声明在文件下方，用 typeof 守卫避免顶层执行期 TDZ 报错
export let reviewRunning = false; // 复习进行中状态位（防误触重启 / 文案防闪烁）
export function findVocab(w) { return vocabIdx.get(String(w).toLowerCase()); }

export const reviewPanel = document.getElementById('review-panel');
export const vocabBtn = document.getElementById('btn-review');
// 评审BUG-08：「加载更多」把已渲染张数扩大一页后重渲染
const vocabMoreBtn = document.getElementById('btn-vocab-more');
if (vocabMoreBtn) vocabMoreBtn.addEventListener('click', () => {
  vocabShown += VOCAB_PAGE_SIZE;
  renderVocab();
});
export const reviewWord = document.getElementById('review-word');
export const reviewPhonetic = document.getElementById('review-phonetic');
export const reviewMeaning = document.getElementById('review-meaning');
export const reviewExample = document.getElementById('review-example');
export const reviewProgress = document.getElementById('review-progress');
export const reviewUnfamiliar = document.getElementById('review-unfamiliar');
// F-02（Sprint 1）：复习进度条（fill 宽度 + 百分比 + aria-valuenow）
const reviewBarFill = document.getElementById('review-bar-fill');
const reviewBarPct = document.getElementById('review-bar-pct');
const reviewBar = document.getElementById('review-bar');
export function setReviewBar(done, total) {
  const pct = total ? Math.round((done / total) * 100) : 0;
  if (reviewBarFill) reviewBarFill.style.width = pct + '%';
  if (reviewBarPct) reviewBarPct.textContent = pct + '%';
  if (reviewBar) reviewBar.setAttribute('aria-valuenow', String(pct));
}

export let reviewDeck = [];   // 当前复习队列（含不认识的重排词）
export let reviewDeckMeta = null; // FIX-03：本轮队列构成（到期/新词计数），复习小结用
export let reviewIdx = 0;     // 队列指针
export let revealed = false;  // 当前卡是否已翻面
export let reviewStartAt = 0; // D-01：本轮复习开始时间戳（ms），用于按真实耗时上报学习分钟
export let reviewKnown = 0;   // 本轮「认识」计数（复习小结用）
export let reviewUnknown = 0; // 本轮「不认识」计数

// ---------- FIX-17 词汇任务口径与中途退出丢进度 ----------
// 每张卡评分后立即按词上报（words_reviewed/words_new），不再等一轮结束按组上报——
// 旧口径中途关标签页会丢掉全部已看词的进度（finishReview 才上报）。
// quiet=true 跳过首页重渲染（每卡上报会连环触发 GET+重渲染，只在小结时刷一次）。
// reviewUnsentDelta：最近一条请求未返回的 delta——beforeunload 时 sendBeacon 补报
// （请求已返回=成功或已落本地暂存队列，标记清空，不会双计）。
let reviewUnsentDelta = null;
// FIX-04：复习会话键按当前用户命名空间动态取（不再是全局字面量——切用户不再串提示）
function reviewSessionKey() { return userStorageKey('review-session'); } // 未完成复习会话标记（中途退出恢复用）

function markReviewSession() {
  try {
    const key = reviewSessionKey();
    if (!reviewRunning || reviewIdx <= 0) { localStorage.removeItem(key); return; }
    localStorage.setItem(key, JSON.stringify({
      startedAt: reviewStartAt, graded: reviewIdx, total: reviewDeck.length,
      known: reviewKnown, unknown: reviewUnknown, at: Date.now(),
    }));
  } catch (_) {}
}

function reportCardWord(w, isNew) {
  const delta = { activity: 'vocab', mins: 0, words_reviewed: 1, ...(isNew ? { words_new: 1 } : {}) };
  reviewUnsentDelta = delta;
  reportProgress('vocab', { ...delta, quiet: true })
    .finally(() => { reviewUnsentDelta = null; }); // 已返回（成功/本地降级已落）→ 无需补报
}

window.addEventListener('beforeunload', () => {
  // FIX-17：中途退出补报——按词上报请求仍在途时关页，sendBeacon 一次性补发
  if (reviewUnsentDelta && backendOnline) {
    try { navigator.sendBeacon('/api/progress', new Blob([JSON.stringify(reviewUnsentDelta)], { type: 'application/json' })); } catch (_) {}
  }
});

// 产品建议 2.2：SRS 复习调度——「认识/不认识」上报后端 /api/reviews（轻量 SM-2），
// 开始复习时优先复习到期词；后端离线时自动回落旧全量逻辑
export let vocabCat = 'all';
export let vocabQuery = '';
export const vocabFilterEl = document.getElementById('vocab-cat-filter');
if (vocabFilterEl) vocabFilterEl.querySelectorAll('.fchip').forEach(el =>
  el.addEventListener('click', () => {
    vocabFilterEl.querySelectorAll('.fchip').forEach(c => c.classList.remove('active'));
    el.classList.add('active');
    vocabCat = el.dataset.cat;
    vocabShown = VOCAB_PAGE_SIZE; // 评审BUG-08：筛选变化回到第一页
    renderVocab();
  }));
export const vocabSearchEl = document.getElementById('vocab-search');
if (vocabSearchEl) vocabSearchEl.addEventListener('input', () => {
  vocabQuery = vocabSearchEl.value.trim().toLowerCase();
  renderVocab();
});

export function updateVocabSub(shown) {
  const sub = document.getElementById('vocab-sub');
  if (sub) sub.textContent = (shown != null && shown !== vocab.length)
    ? `筛出 ${shown} / ${vocab.length} 个单词 · 点击卡片翻转查看释义。`
    : `共 ${vocab.length} 个单词 · 点击卡片翻转查看释义。`;
  // 审查修复（细节）：复习进行中按钮显示「复习进行中」，重渲染不应把它重置回
  // 「开始复习」文案（disabled 状态不变，只修文案闪烁）
  // FIX-03：文案改为「到期 x + 新词 y」口径；无到期无新词 → 「今日复习已清空 ✓」并禁用
  if (!reviewRunning) refreshReviewBtnLabel();
}

// 渲染词汇卡列表（按分类 + 搜索过滤；每张卡带 🔊 发音按钮，V-02）
// 评审BUG-08：首屏只渲染 48 张卡 + 「加载更多」按钮（643 卡全量 DOM 曾导致
// ~3200 个可访问节点、切页明显卡顿）；事件改为列表级委托，不再逐卡绑定监听。
const VOCAB_PAGE_SIZE = 48;
let vocabShown = VOCAB_PAGE_SIZE; // 当前已渲染张数（筛选变化时重置）
let vocabBound = false; // 事件委托只绑一次（绑在容器上）
export function renderVocab() {
  const list = vocab.filter(v =>
    (vocabCat === 'all' || v.cat === vocabCat) &&
    (!vocabQuery || v.w.toLowerCase().includes(vocabQuery) || (v.m || '').toLowerCase().includes(vocabQuery)));
  // 筛选/搜索变化后重新从第一页渲染
  const el = document.getElementById('vocab-list');
  const slice = list.slice(0, Math.min(vocabShown, list.length));
  el.innerHTML = list.length ? slice.map(v => `
    <div class="vocab-card" data-word="${esc(v.w)}">
      <div class="vocab-inner">
        <div class="vocab-face vocab-front">
          <span class="word">${esc(v.w)}</span><span class="phonetic">${esc(v.p)}</span>
          <button class="speak-btn" data-word="${esc(v.w)}" title="朗读">🔊</button>
        </div>
        <div class="vocab-face vocab-back">
          <span class="meaning">${esc(v.m)}</span><span class="example">${esc(v.e)}</span>
        </div>
      </div>
    </div>`).join('')
    : '<div class="empty-tip">没有匹配的单词，换个分类或清空搜索试试 🐾</div>';
  // 「加载更多」按钮：还有未渲染的卡才显示
  const moreBtn = document.getElementById('btn-vocab-more');
  if (moreBtn) {
    const rest = list.length - slice.length;
    moreBtn.hidden = rest <= 0;
    if (rest > 0) moreBtn.textContent = `加载更多（还有 ${rest} 张）`;
  }
  // 事件委托：只绑一次。卡片点击=翻面；.speak-btn 点击=只发音不翻面
  if (!vocabBound) {
    vocabBound = true;
    el.addEventListener('click', e => {
      const speak = e.target.closest('.speak-btn');
      if (speak) { e.stopPropagation(); ttsSpeak(speak.dataset.word); return; }
      const card = e.target.closest('.vocab-card');
      if (card) card.classList.toggle('flipped');
    });
  }
  updateVocabSub(list.length);
}

// reviewRunning 已提前到文件头部声明（updateVocabSub 的文案防闪烁要用），此处不再重复声明

// FIX-03：按钮文案统一维护一处——「开始复习（到期 x + 新词 y）」；
// 无到期也无新词 → 「今日复习已清空 ✓」并禁用（想全量练走「加练全部」）
export function refreshReviewBtnLabel() {
  const { due, fresh } = reviewSmartCounts();
  const hasUnfamiliar = (loadReview().unfamiliar || []).length > 0;
  // 「加练全部（N）」的 N 随词库异步加载刷新（脚本解析时 vocab 还是空的）
  const allBtn = document.getElementById('btn-review-all');
  if (allBtn && vocab.length) allBtn.textContent = `加练全部（${vocab.length}）`;
  if (!due && !fresh && !hasUnfamiliar) {
    vocabBtn.textContent = '今日复习已清空 ✓';
    vocabBtn.disabled = true;
    vocabBtn.classList.replace('btn-primary', 'btn-ghost');
    return;
  }
  vocabBtn.disabled = false;
  vocabBtn.textContent = `开始复习（到期 ${due}${fresh ? ` + 新词 ${fresh}` : ''}）`;
  vocabBtn.classList.replace('btn-ghost', 'btn-primary');
}
export function restoreReviewBtn() { refreshReviewBtnLabel(); }

export function startReview(deck, opts = {}) {
  // 复习进行中再点按钮 → confirm 防误触（避免从第一个词重来打断当前复习）
  if (reviewRunning) {
    if (!confirm('复习正在进行中，确定要重新开始吗？')) return;
    reviewRunning = false;
    reviewPanel.style.display = 'none';
    restoreReviewBtn();
  }
  if (Array.isArray(deck) && deck.length) {
    // W-03：外部队列（生词本复习入口）——只复习传入的词
    reviewDeck = deck.slice();
    reviewDeckMeta = null;
  } else {
    // FIX-03（BUG-03）：SRS 智能队列——到期词（≤20）+ 新词（≤10）+ 上次不认识的重排词，
    // 不再拼接整个词库；「加练全部」走 {mode:'all'} 回到旧全量口径
    const mode = opts.mode || 'smart';
    reviewDeckMeta = mode === 'smart' ? reviewSmartCounts() : { due: 0, fresh: 0, all: vocab.length };
    reviewDeck = buildReviewDeck(mode);
    if (!reviewDeck.length) { toast('今天没有到期的单词，明天再来～', 'info'); restoreReviewBtn(); return; }
  }
  reviewStartAt = Date.now(); // D-01：记录开始时间，finishReview 按真实耗时上报
  reviewIdx = 0;
  reviewKnown = 0;
  reviewUnknown = 0;
  revealed = false;
  reviewRunning = true;
  markReviewSession(); // FIX-17：新一轮开始 → 清上一轮的残留会话标记（idx=0 即清除）
  reviewPanel.style.display = 'block';
  setReviewBar(0, reviewDeck.length); // F-02：新一轮复习进度条归零
  vocabBtn.textContent = '复习进行中';
  vocabBtn.classList.replace('btn-primary', 'btn-ghost');
  vocabBtn.disabled = true; // 进行中禁用按钮，防误触重启
  showCard();
}

export function showCard() {
  const v = reviewDeck[reviewIdx];
  if (!v) { finishReview(); return; }
  reviewWord.textContent = v.w;
  reviewPhonetic.textContent = v.p || '';
  reviewMeaning.style.display = 'none';
  reviewExample.style.display = 'none';
  document.getElementById('btn-reveal').style.display = 'inline-block';
  document.getElementById('btn-know').style.display = 'none';
  document.getElementById('btn-dont-know').style.display = 'none';
  ttsSpeak(v.w); // 朗读单词发音
  updateReviewProgress();
}

export function updateReviewProgress() {
  const total = reviewDeck.length;
  const done = reviewIdx;
  const un = (loadReview().unfamiliar || []).length;
  // 不再用 innerHTML 重建容器（会丢 #review-unfamiliar 节点引用）；只更新文案
  const chips = reviewProgress.querySelectorAll('.chip');
  if (chips[0]) chips[0].textContent = `已完成 ${done} / ${total}`;
  setReviewBar(done, total); // F-02：进度条同步
  reviewUnfamiliar.textContent = `${un} 个待重排`;
  reviewUnfamiliar.classList.toggle('warn', !!un);
}

document.getElementById('btn-reveal').addEventListener('click', () => {
  const v = reviewDeck[reviewIdx];
  if (!v) return;
  revealed = true;
  reviewMeaning.style.display = 'block';
  // 课程词库扩充的词暂缺释义时给提示，不留空白
  reviewMeaning.textContent = v.m || '（释义待补充 · 稍后可在词库数据里补齐）';
  reviewExample.style.display = 'block';
  reviewExample.textContent = v.e || '';
  document.getElementById('btn-reveal').style.display = 'none';
  document.getElementById('btn-know').style.display = 'inline-block';
  document.getElementById('btn-dont-know').style.display = 'inline-block';
});

document.getElementById('btn-know').addEventListener('click', () => {
  // 认识 → 从待重排里移除该词并保存（否则待重排永不清零），跳过进入下一张
  const prev = loadReview();
  const un = prev.unfamiliar || [];
  const w = reviewDeck[reviewIdx].w;
  const idx2 = un.indexOf(w);
  if (idx2 >= 0) un.splice(idx2, 1);
  prev.unfamiliar = un;
  saveReview(prev);
  // 产品建议 2.2：上报后端 SRS（间隔逐级拉长）+ 本轮小结计数
  reviewKnown++;
  srsRecord(w, 'know');
  // FIX-17：评分即按词上报（isNew=尚无 SRS 记录 → 计入「新学单词」任务）；会话标记同步
  reportCardWord(w, !reviewEntry(w));
  markReviewSession();
  reviewIdx++;
  revealed = false;
  showCard();
});

document.getElementById('btn-dont-know').addEventListener('click', () => {
  // 不认识 → 记入生词本 + 待重排队列，并进入下一张
  const prev = loadReview();
  const un = prev.unfamiliar || [];
  const w = reviewDeck[reviewIdx].w;
  if (!un.includes(w)) un.push(w);
  // 产品建议 2.2：上报后端 SRS（该词归零、当天再出现）+ 本轮小结计数
  reviewUnknown++;
  srsRecord(w, 'dont');
  // FIX-17：评分即按词上报 + 会话标记（中途关页进度保留到上一张卡）
  reportCardWord(w, !reviewEntry(w));
  markReviewSession();
  // F-4 生词本：把词记进生词本（与待重排独立，保存时合并）
  const wb = loadWb();
  const wbItems = wb.items || [];
  const wbIdx = wbItems.findIndex(i => i.w === w);
  if (wbIdx >= 0) {
    // 已存在 → 累加次数（同一词可多次不认识）
    // FIX-R7-11：主动收藏词（count:0）首次答错 → 1（原 `||1` 会把收藏词直接跳到 2）
    wbItems[wbIdx].count = (Number(wbItems[wbIdx].count) || 0) + 1;
    wbItems[wbIdx].src = wbItems[wbIdx].src || 'unknown';
    // W-01：旧条目缺释义/分类时按 vocab.json 补齐
    const vb = findVocab(w); // 审查修复（中-6）：Map 索引替代线性 find
    if (vb) {
      wbItems[wbIdx].c = wbItems[wbIdx].c || vb.m || '';
      wbItems[wbIdx].cat = wbItems[wbIdx].cat || vb.cat || 'daily';
    }
  } else {
    // 新词 → 加入生词本（W-01：释义字段是 vocab 的 m，旧版写 newW.c 永远空串；
    // W-02：记录真实分类 cat，否则全部归 daily）
    const newW = reviewDeck[reviewIdx];
    wbItems.push({ w: newW.w, c: newW.m || '', p: newW.p || '', e: newW.e || '', cat: newW.cat || 'daily', count: 1, src: 'unknown' }); // FIX-R7-11：复习答「不认识」入本
  }
  wb.items = wbItems;
  saveWb(wb);
  prev.unfamiliar = un;
  saveReview(prev);
  reviewIdx++;
  revealed = false;
  showCard();
});

export function finishReview() {
  // V-01：复习结束必须复位 reviewRunning——否则再点「开始复习」命中防误触分支，
  // 弹出原生 confirm「复习正在进行中」打断用户
  reviewRunning = false;
  // FIX-17：复习正常结束 → 清「未完成会话」标记（中途退出时保留，进页提示用）
  markReviewSession();
  // D-01：学习分钟按真实耗时上报（不再按每词 0.5 分钟虚估）
  // 评审BUG-07：起点缺失时按卡片数折算（每词 ≈0.3 分钟），不再固定 +1 分钟
  const cards = (reviewDeck || []).length;
  const secs = reviewStartAt
    ? Math.max(30, +((Date.now() - reviewStartAt) / 1000).toFixed(2)) // 复习真实耗时（秒，R10 起计时口径）
    : Math.max(60, +(cards * 18).toFixed(2)); // 起点缺失：按词折算秒数（每词 ≈0.3 分钟）
  const mins = reviewStartAt
    ? Math.max(0.5, +(secs / 60).toFixed(2))
    : Math.max(1, +(cards * 0.3).toFixed(2));
  // F-01：本轮过卡词数已按词即时上报（FIX-17：每卡评分即 words_reviewed/words_new +1），
  // 这里只上报轮数 sets 与真实耗时——不再重复报 reviewed（避免与按词口径双计）
  // R10 WP1（A1-2）：secs 与 mins 同源上报，后端校验后并入累计
  reportProgress('vocab', { sets: 1, mins, secs });
  // R8 WP2（评审 P1-02 / AC-WP2-05）：完成一组真实复习 → drill_done(vocab_lapse) 入账 +
  // 自动点亮今日重点「复习到期单词」（eventId 按日+序号幂等，重复入账不重复计）
  try {
    const key = 'lingoleap:focus-seq:' + fmtTodayStr();
    const n = (Number(localStorage.getItem(key)) || 0) + 1;
    localStorage.setItem(key, String(n));
    const accNow = Math.round((reviewKnown / Math.max(1, reviewKnown + reviewUnknown)) * 100);
    reportDrillDone('vocab_lapse', accNow >= 60, `review:${fmtTodayStr().replace(/-/g, '')}:${n}`, 'review')
      .then(() => markFocusDone('vocab_lapse'))
      .catch(() => {});
  } catch (_) {}
  reviewPanel.style.display = 'none';
  restoreReviewBtn(); // 复习完成后恢复按钮文案与样式
  // 复习完成记录写 localStorage
  const prev = loadReview();
  prev.lastSet = Date.now();
  prev.setsDone = (prev.setsDone || 0) + 1;
  saveReview(prev);
  micHint.textContent = '';
  // 产品建议 2.2：复习结束给小结（本轮词数 / 认识 / 不认识），SRS 到期数随之刷新
  // FIX-03：智能队列时补「到期 a · 新词 b」构成
  const meta = reviewDeckMeta;
  const mix = meta && meta.due !== undefined
    ? `${meta.due ? `到期 ${meta.due}` : ''}${meta.due && meta.fresh ? ' · ' : ''}${meta.fresh ? `新词 ${meta.fresh}` : ''}${meta.due || meta.fresh ? ' · ' : ''}`
    : '';
  // 评审BUG-13（P2-7）：小结补「用时 / 正确率」，并滚动到复习区让用户看到小结
  const total = reviewDeck.length || (reviewKnown + reviewUnknown) || 1;
  const acc = Math.round((reviewKnown / total) * 100);
  const dur = reviewStartAt ? `${Math.max(1, Math.round((Date.now() - reviewStartAt) / 1000))} 秒` : `${Math.round(mins * 60)} 秒（估算）`;
  const sub = document.getElementById('vocab-sub');
  sub.textContent =
    `复习完成 · 用时 ${dur} · 本轮 ${reviewDeck.length} 词：${mix}正确率 ${acc}%（认识 ${reviewKnown} / 不认识 ${reviewUnknown}） · 累计 ${prev.setsDone} 组`;
  // 面板已收起 → 滚到复习区顶部（副标题小结处），避免小结在视口外看不见
  if (sub && sub.scrollIntoView) sub.scrollIntoView({ block: 'center' });
  refreshSrsDue(); // 到期状态已被本轮更新，侧边栏词汇卡角标跟随刷新
}

// F-02（Sprint 1）：重播当前复习卡的单词发音
const replayBtn = document.getElementById('btn-review-replay');
if (replayBtn) replayBtn.addEventListener('click', () => {
  const v = reviewDeck[reviewIdx];
  if (v) ttsSpeak(v.w);
});

vocabBtn.addEventListener('click', () => startReview());
// FIX-03：次级链接「加练全部（N）」——不做 SRS 筛选，全量复习词库
export const reviewAllBtn = document.getElementById('btn-review-all');
if (reviewAllBtn) {
  reviewAllBtn.textContent = `加练全部（${vocab.length}）`;
  reviewAllBtn.addEventListener('click', () => startReview(null, { mode: 'all' }));
}

// ---------- 错题本（F-03，评审文档；FIX-R2-19 更名「错题本」+ 条目类型标签）----------
// 数据源：聊天页开「实时纠正语法」后，每次纠错自动归档到后端 /api/mistakes。
// 2.0：卡片列表带 SRS 状态——到期待巩固优先排序、每条可「重练」（输入正确句子
// 提交 POST /api/mistakes/retry 判分）、答对升级 / 连续 2 次对即「已掌握」🎉；
// 顶部统计「待巩固 N · 已掌握 M」。清空仍在底部二次确认。
// FIX-R2-19：标题「语法错题本 2.0」→「错题本」（听写/句子错题也在里面，名字要相符）；
// 每条加类型标签——kind 优先（NEW-R2-03 后端字段），旧数据按启发式：
// why 以「听写练习：」开头 → 听写；整句 orig 含空格 → 句子；否则 → 语法。
function mistakeKindOf(it) {
  if (it.kind === 'dictation' || it.kind === 'sentence' || it.kind === 'grammar') return it.kind;
  if (String(it.why || '').startsWith('听写练习：')) return 'dictation';
  if (String(it.orig || '').includes(' ')) return 'sentence';
  return 'grammar';
}
const MISTAKE_KIND_LABEL = { grammar: '语法', sentence: '句子', dictation: '听写' };
function mistakeCardHtml(it) {
  const mastered = !!it.masteredAt;
  const badge = mastered ? '<span class="mistake-badge ok">✓ 已掌握</span>'
    : `<span class="mistake-badge ${String(it.due || '') <= fmtTodayStr() ? 'due' : 'wait'}">待巩固</span>`;
  const kindChip = `<span class="mistake-kind">${MISTAKE_KIND_LABEL[mistakeKindOf(it)] || '语法'}</span>`;
  const retry = mastered ? '' :
    `<div class="mistake-retry">` +
    `<input class="mistake-input" type="text" placeholder="凭记忆写出正确句子，提交判分" aria-label="重练答案">` +
    `<button class="btn btn-ghost btn-sm" data-retry-id="${esc(it.id || '')}">重练</button>` +
    `<span class="mistake-fb" hidden></span></div>`;
  // NEW-R2-03：data-kind 供顶部筛选 chips 显隐（后端 kind 优先，旧数据走启发式）
  return `<div class="mistake-item" data-id="${esc(it.id || '')}" data-kind="${mistakeKindOf(it)}">` +
    `<div class="mistake-line">${kindChip}「${esc(it.orig)}」 → 「${esc(it.fixed)}」` +
    `<span class="mistake-count">×${it.count || 1}</span>${badge}</div>` +
    `<div class="score-sub">${it.scene ? esc(it.scene) + ' · ' : ''}${esc(it.why || '')}` +
    `${it.due ? ' · 复习日 ' + esc(it.due) : ''}</div>` + retry + `</div>`;
}
function fmtTodayStr() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
// FEAT-R5-03（v0.7.12）：首页「今日重点」一键开练——按弱点 tag（错误类目 cat）筛选待巩固错题并打开错题本
// （没有带 cat 的旧错题 / 该 tag 暂无错题时提示并展示全部待巩固，不让按钮点了没反应）
// FIX-R6-08：tag → 中文标签映射（与 backend/weakness.py 的 id 同口径；未知 tag 原样显示）
const WEAKNESS_LABELS = {
  past_tense: '一般过去时', articles: '冠词', agreement: '主谓一致', prepositions: '介词搭配',
  sentence_pattern: '句型 / 语序', verb_pattern: '动词搭配', modal_aux: '情态 / 助动词',
  tense: '时态', comparison: '比较级', negation: '否定句', word_choice: '易混词',
  redundancy: '冗余表达', vocab_lapse: '词汇遗忘', listening: '听读失分句', spelling: '拼写',
};
export async function startMistakeReview(tag) {
  await openMistakesModal({ tag: String(tag || '') });
}
export async function openMistakesModal(opts = {}) {
  if (!backendOnline) { toast('⚠️ 错题本需要后端运行，请先启动 start.bat', 'error'); return; }
  try {
    const r = await fetch('/api/mistakes', { signal: AbortSignal.timeout(TIMEOUT.reviews) });
    if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(d.error || `读取失败（HTTP ${r.status}）`); }
    const d = await r.json();
    // FIX-R6-08（v0.7.13）：视图构建走纯函数 buildMistakesView——筛选态标题/统计同口径、
    // 不提供任何清空入口（原实现在筛选态仍显示「清空」按钮，一键开练进来的用户能清掉全部错题）
    const view = buildMistakesView({ items: d.items || [], tag: String(opts && opts.tag || '').trim(),
      pendingAll: d.pending ?? null, labels: WEAKNESS_LABELS });
    const items = view.items;
    const focusTag = String(opts && opts.tag || '').trim();
    if (focusTag && !view.filtered && items.length) {
      toast('这个重点暂时没有对应的错题记录——先展示全部待巩固错题', 'info');
    }
    // NEW-R2-03：按类型计数（后端 kind 优先，旧数据启发式兜底）→ 顶部筛选 chips
    const kindCounts = { grammar: 0, sentence: 0, dictation: 0 };
    for (const it of items) kindCounts[mistakeKindOf(it)]++;
    const filterRow = `<div class="mistakes-filter report-chips">` +
      `<button class="fchip active" data-kind="all">全部 ${items.length}</button>` +
      `<button class="fchip" data-kind="grammar"${kindCounts.grammar ? '' : ' disabled'}>语法 ${kindCounts.grammar}</button>` +
      `<button class="fchip" data-kind="sentence"${kindCounts.sentence ? '' : ' disabled'}>句子 ${kindCounts.sentence}</button>` +
      `<button class="fchip" data-kind="dictation"${kindCounts.dictation ? '' : ' disabled'}>听写 ${kindCounts.dictation}</button>` +
      `</div>`;
    const body = items.length
      ? view.stats + filterRow + items.map(mistakeCardHtml).join('') +
        `<div class="mistake-empty">${esc(view.footer)}</div>`
      : '<div class="mistake-empty">还没有易错点——在聊天页打开「实时纠正语法」，被纠正的句子会自动归档到这里 📝</div>';
    if (view.canClear) {
      openModal({
        title: view.title, // FIX-R2-19：去掉「语法…2.0」——听写/句子错题也在里面
        bodyHtml: body,
        okText: '清空',
        danger: true,
        onConfirm: async () => {
          if (!items.length) return true; // 空表：直接关闭
          const c = await apiPost('/api/mistakes/clear', { confirm: '清空' }, TIMEOUT.reviews);
          toast('🗑 错题本已清空', 'success');
          return !!c.ok;
        },
        invalidMsg: '清空失败，请重试',
      });
    } else {
      // 筛选态（或空表）：只读弹窗——「关闭」按钮，没有任何清空入口
      openModal({ title: view.title, bodyHtml: body, okText: '关闭' });
    }
    // 重练按钮：弹窗渲染后按卡片委托绑定（openModal 不暴露卡片引用，从遮罩取）
    const mask = document.getElementById('modal-mask');
    const statsEl = mask.querySelector('.mistakes-stats');
    // NEW-R2-03：筛选 chips——按 data-kind 显隐卡片（全部=不过滤）
    const fchips = mask.querySelectorAll('.mistakes-filter .fchip');
    fchips.forEach(c => c.addEventListener('click', () => {
      if (c.disabled) return;
      fchips.forEach(x => x.classList.toggle('active', x === c));
      const k = c.dataset.kind;
      mask.querySelectorAll('.mistake-item').forEach(row => {
        row.hidden = k !== 'all' && row.dataset.kind !== k;
      });
    }));
    mask.querySelectorAll('[data-retry-id]').forEach(btn => btn.addEventListener('click', async () => {
      const id = btn.dataset.retryId;
      if (!id) { toast('这条错题缺少 id（旧数据请刷新后重试）', 'error'); return; }
      const row = mask.querySelector(`.mistake-item[data-id="${CSS.escape(id)}"]`);
      if (!row) return;
      const inputEl = row.querySelector('.mistake-input');
      const fb = row.querySelector('.mistake-fb');
      const answer = (inputEl ? inputEl.value : '').trim();
      if (!answer) { toast('先写出你的答案再提交', 'info'); return; }
      btn.disabled = true;
      try {
        const res = await apiPost('/api/mistakes/retry', { id, answer }, TIMEOUT.reviews);
        if (fb) {
          fb.hidden = false;
          // FIX-R3-06：答错时 score 封顶 60（相似度），文案显示「还差一点 · 相似度 N%」
          fb.textContent = res.correct
            ? (res.mastered ? '✓ 正确 · 已掌握 🎉' : `✓ 正确（第 ${res.streak} 次连续答对，复习日推到 ${res.due}）`)
            : `❌ 还差一点 · 相似度 ${res.score}%——正确答案：${res.expected}`;
          fb.className = 'mistake-fb ' + (res.correct ? 'ok' : 'no');
          if (res.correct && res.mastered) {
            const badge = row.querySelector('.mistake-badge');
            if (badge) { badge.className = 'mistake-badge ok'; badge.textContent = '✓ 已掌握'; }
            const retryRow = row.querySelector('.mistake-retry');
            if (retryRow) retryRow.hidden = true;
          }
        }
        // 统计行同步（本地推算，不必重新拉列表）
        // 修复（2027-01-02 bug 狩猎）：旧版只取「已掌握」一个数，把「待巩固」也按它推算
        // （待巩固 = 已掌握-1）——待巩固与已掌握不等时统计行必错（如 待巩固5/已掌握2 →
        // 答对后显示「待巩固 1 条」，实为 4 条）。现两个数都取：待巩固-1（该条已掌握移出）、已掌握+1。
        if (statsEl && res.mastered) {
          const m = statsEl.textContent.match(/待巩固 (\d+) 条 · 已掌握 (\d+) 条/);
          if (m) statsEl.textContent = statsEl.textContent.replace(
            /待巩固 \d+ 条 · 已掌握 \d+ 条/,
            `待巩固 ${Math.max(0, Number(m[1]) - 1)} 条 · 已掌握 ${Number(m[2]) + 1} 条`);
        }
        toast(res.correct ? (res.mastered ? '🎉 这条错题已掌握' : '✓ 答对了，SRS 升级') : '✗ 没答对，今天再练一次', res.correct ? 'success' : 'error');
        // FEAT-R5-03：完成一次错题重练 → drill_done 事件（弱点画像降权；eventId 按 天+tag+条数 幂等）
        if (res.correct) {
          const it = items.find(x => x.id === id) || {};
          const tag = String(it.cat || '').trim();
          if (tag) {
            try {
              const key = 'lingoleap:drill-seq:' + fmtTodayStr();
              const n = (Number(localStorage.getItem(key)) || 0) + 1;
              localStorage.setItem(key, String(n));
              reportDrillDone(tag, true, `drill:${tag}:${fmtTodayStr().replace(/-/g, '')}:${n}`, 'mistake_review')
                .then(() => markFocusDone(tag)) // R8 WP2（AC-WP2-05）：真实重练完成 → 自动点亮今日重点
                .catch(() => {});
            } catch (_) {}
          }
        }
      } catch (e) { toast('⚠️ ' + e.message, 'error'); }
      btn.disabled = false;
    }));
  } catch (e) { toast('⚠️ ' + e.message, 'error'); }
}
const btnMistakes = document.getElementById('btn-mistakes');
if (btnMistakes) btnMistakes.addEventListener('click', () => openMistakesModal());

// ---------- F-4 生词本页渲染（按 cat 筛选，点击走 /api/tts/speak 发音）----------

// ---------- F4（2026-12-30，docs/04 阶段 F4）：页面自注册进入钩子 ----------
// 内容 = main.js goto() 原 vocab 块逐字搬运（错误隔离口径不变）
export const pageHook = {
  id: 'vocab',
  // FIX-11：进词汇页时重放 SRS 上报失败队列（后端离线时攒着，恢复后自动同步）
  // FIX-17：上次复习会话未结束（中途退出）→ 提示进度已按词记录，可一键继续；只提示一次
  enter() {
    try { replaySrsQueue(); } catch (e) { console.error(e); }
    try {
      const key = reviewSessionKey();
      const raw = localStorage.getItem(key);
      if (raw) {
        const s = JSON.parse(raw);
        localStorage.removeItem(key);
        if (s && s.graded > 0 && !reviewRunning) {
          toast(`⏸ 上次复习中断了（已过 ${s.graded}/${s.total} 词，进度已记录），可继续复习。`, 'info',
            { actionText: '继续复习', onAction: () => startReview(null, { mode: 'smart' }) });
        }
      }
    } catch (_) {}
  },
};