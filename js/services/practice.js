/* SpeakThread — round2 新功能模块：转写比对评分（跟读比对）。
 * 链路：MediaRecorder 录音 → POST /api/score（后端 whisper 转写 + 逐词对齐打分）→ 结果面板。
 * 听写练习共用同一评分链路（出题端先 TTS 朗读句子，见 chat.js 的 startDictation）。
 * FIX-01（Step A，2026-12-30）：评分口径从「发音得分」改为「转写匹配」——
 * 徽章/词 chips 的文案按 d.dict 分模式；advisory/低置信时不用断言式「读错」；
 * 提供「重录一次 / 我读对了，忽略本次」，override 只记本地计数，不动 SRS。 */
import { TIMEOUT } from './../core/api.js';
import { esc, toast } from './../core/dom.js';
import { backendOnline } from './models.js';
import { blobToBase64, pickRecMime } from './stt.js';
import { aiConfig } from '../pages/settings.js';
import { ttsStop } from './tts.js';
import { safeParse, setJSON, NS } from '../core/store.js';
// v0.7.21（A8/N2）：文案统一为「跟读比对」（口径=转写匹配，非音素评估）；红词 chip 点读
import { pickWrongWords } from './scoreWords.js';
import { ttsSpeak } from './tts.js';

export const SCORE_MAX_MS = 15000; // 单次录音最长 15 秒，到时自动停

// FIX-01 Step A-3：本地 override 计数（离线评估 ASR 误判率用，不上报、不影响 SRS）
const SCORE_OVERRIDES_KEY = NS + 'score-overrides';
export function scoreOverridesMeta() {
  return safeParse(SCORE_OVERRIDES_KEY, { count: 0, items: [] });
}
export function recordScoreOverride(d) {
  const meta = scoreOverridesMeta();
  meta.count += 1;
  meta.items.push({ target: d.target || '', score: d.score, exact: !!d.exact, at: Date.now() });
  if (meta.items.length > 50) meta.items = meta.items.slice(-50); // 只留最近 50 条，防膨胀
  setJSON(SCORE_OVERRIDES_KEY, meta);
}

// 全局单例：同时只允许一个评分录音会话（防止多点 / 多入口并发）
let rec = null; // { btn, stream, mr, chunks, target, render, stopped, finish, timeoutId }

// ---------- 录音提示条（2026-12-29 用户要求：跟读比对要有明确的录音提示） ----------
// 录音开始时在触发按钮所在行下方插入一条红色提示（🔴 正在录音 + 目标句 + 剩余秒数），
// 录音停止/评分结束后移除。提示条常驻到评分结束，比 3.5s 就消失的 toast 更醒目。
const REC_HINT_ID = 'rec-hint';
function recHintEl() {
  let el = document.getElementById(REC_HINT_ID);
  if (!el) {
    el = document.createElement('div');
    el.id = REC_HINT_ID;
    el.className = 'rec-hint';
    document.body.appendChild(el); // position:fixed，挂哪都行
  }
  return el;
}
function showRecHint(btn, target, seconds) {
  const el = recHintEl();
  el.innerHTML = `<span class="rec-dot"></span><span>正在录音 · 请朗读：</span>` +
    `<span class="rec-target">${esc(target)}</span>` +
    `<span class="rec-left"></span>` +
    `<button class="rec-stop">⏹ 停止并打分</button>`;
  el.querySelector('.rec-stop').addEventListener('click', () => {
    const f = rec && rec.finish;
    if (f) f();
  });
  const left = el.querySelector('.rec-left');
  const tick = () => {
    // rec.deadline 是绝对时间戳，要减去当前时刻才是剩余秒数
    const remain = Math.max(0, Math.ceil(((rec ? rec.deadline : Date.now() + seconds * 1000) - Date.now()) / 1000));
    left.textContent = `${remain}s`;
  };
  tick();
  const timer = setInterval(tick, 500);
  el.dataset.timer = String(timer);
}
function hideRecHint() {
  const el = document.getElementById(REC_HINT_ID);
  if (el) { clearInterval(+el.dataset.timer || 0); el.remove(); }
}

// 评分结果 → HTML（FIX-01 Step A + FIX-07 文案口径）：
// - 徽章主语：朗读=「转写匹配 N%」/ 听写=「听写匹配 N%」，不再叫「得分/读对/读错」；
//   advisory 或 score<85 时追加「· 建议核对」，只有后端 confidence=high 才标「完美 🎯」。
// - 词 chips：wrong/missing 的 title 按 d.dict 分模式（写成了/漏写了 vs 未对齐/未识别到），
//   advisory 时一律不用断言式「读错/错误」。
// - 朗读模式附两个操作：重录一次 / 我读对了，忽略本次（本地 override，不动 SRS）。
// opts.override=true 时按「已忽略本次」中性渲染（无红词断言、无操作按钮）。
export function scorePanelHtml(d, opts = {}) {
  const dict = !!d.dict;
  // 置信度：后端新字段优先；旧响应/听写 diff 按同口径推导（与后端 _confidence 一致）
  const conf = d.confidence || ((d.exact && d.score >= 90) ? 'high' : (d.score >= 85 ? 'medium' : 'low'));
  const advisory = d.advisory === undefined ? (conf !== 'high' || d.score < 85) : !!d.advisory;
  const overridden = !!opts.override;
  const cls = d.score >= 85 ? 'good' : (d.score >= 60 ? 'mid' : 'bad');
  // v0.7.21（N2）：断言红词（sw-wrong/sw-missing）挂 data-word，可点击朗读标准读音
  const clickable = new Set(pickWrongWords(d, opts).map(x => x.index));
  const words = (d.words || []).map((w, i) => {
    const word = esc(w.w);
    if (w.status === 'ok') return `<span class="sw sw-ok">${word}</span>`;
    const clickableAttr = clickable.has(i) ? ` data-word="${word}" role="button" tabindex="0"` : '';
    if (w.status === 'wrong') {
      // FIX-R3-11③：标签语义明确——主语是「你写的词」，不再让读者误以为是原文词写成了别的
      const title = dict ? `你写：${esc(w.heard || '?')} ｜ 应为：${word}`
        : `未对齐（识别为「${esc(w.heard || '?')}」），可能是识别误差`;
      const c = (overridden || advisory) ? 'sw-soft' : 'sw-wrong';
      return `<span class="sw ${c}" title="${title}${clickable.has(i) ? ` ｜ 标准读音：${word}` : ''}"${clickableAttr}>${word}</span>`;
    }
    const title = dict ? '漏写了' : '未识别到（可能是识别误差）';
    const c = (overridden || advisory) ? 'sw-soft' : 'sw-missing';
    return `<span class="sw ${c}" title="${title}${clickable.has(i) ? ` ｜ 标准读音：${word}` : ''}"${clickableAttr}>${word}</span>`;
  }).join(' ');
  // FIX-R3-11③：听写整体相似度 < 40% 时不做逐词红字断言，只高亮命中词 + 列出你写的内容
  const lowMatch = dict && !!d.lowMatch;
  const wordsHtml = lowMatch
    ? (d.words || []).filter(w => w.status === 'ok').map(w => `<span class="sw sw-ok">${esc(w.w)}</span>`).join(' ') ||
      '<span class="score-sub">（没有命中任何词）</span>'
    : words;
  const extraLabel = dict ? '多写了' : '识别多出';
  const extra = (d.extra || []).length
    ? `<div class="score-sub">${extraLabel}：${esc((d.extra || []).join(' '))}${dict ? '' : '（会扣分）'}</div>` : '';
  const heard = d.transcript ? `<div class="score-sub">${dict ? '你写出的是' : '识别到'}：${esc(d.transcript)}</div>` : '';
  let badge;
  if (overridden) {
    badge = `<span class="score-badge good">已忽略本次核对 ✓</span>`;
  } else {
    const kind = dict ? '听写匹配' : '转写匹配';
    const tail = advisory ? ' · 建议核对' : (d.exact ? ' · 完美 🎯' : '');
    badge = `<span class="score-badge ${cls}">${kind} ${d.score}%${tail}</span>`;
  }
  // FIX-R5-11（v0.7.12，评审 P2-1）：听写面板补「✍️ 重写」按钮（文案里一直在说「写错可用「重写」再答一次」，但按钮从未存在）
  // FIX-R6-07（v0.7.13）：满分时按钮改「↻ 再写一遍」（练发音/下一句语境）；FEAT-R6-03：听写面板加「▶ 下一句」（有下一句才显示）
  const pct = Math.round(Number(d && d.score) || 0);
  const rwLabel = (dict && pct >= 100) ? '↻ 再写一遍' : '✍️ 重写';
  const nextBtn = (dict && !overridden && typeof opts.onNext === 'function')
    ? `<button class="score-next btn btn-ghost btn-sm" type="button">▶ 下一句</button>` : '';
  const actions = (!dict && !overridden)
    ? `<div class="score-actions"><button class="score-rerecord" type="button">🔁 重录一次</button>` +
      `<button class="score-override" type="button">✓ 我读对了，忽略本次</button></div>`
    : ((dict && !overridden && opts.rewrite) ? `<div class="score-actions"><button class="score-rewrite" type="button">${rwLabel}</button>${nextBtn}</div>` : '');
  const note = dict
    ? (pct >= 100
      ? '全部写对。可用「🎤 跟读」练发音，或进入下一句。'
      : '分数按你写出的文本与原文逐词比对；写错可用「重写」再答一次。')
    : '分数 = 朗读转写与目标文本的对齐匹配度，不是音素级发音评估——识别误差也会扣在这里，仅供参考。';
  return `<div class="score-panel">` +
    `${badge}${wordsHtml ? `<div>${wordsHtml}</div>` : ''}${heard}${extra}${actions}` +
    (lowMatch ? `<div class="score-sub">与原文差距较大，这里只高亮命中的词；请对照上面「你写出的是」逐词核对。</div>` : '') +
    `<div class="score-note">${note}</div></div>`;
}

// 把评分结果面板挂进容器（重复评分时先移除旧面板）。
// opts.onRerecord()：重录按钮回调（调用方用同一按钮/句子重新走 recordAndScore）；
// 缺省时退化为 toast 提示。override 点击：记本地计数 + 面板转中性渲染。
export function attachScorePanel(container, d, opts = {}) {
  const old = container.querySelector('.score-panel');
  if (old) old.remove();
  const wrap = document.createElement('div');
  wrap.innerHTML = scorePanelHtml(d, opts);
  const panel = wrap.firstChild;
  container.appendChild(panel);
  const rr = panel.querySelector('.score-rerecord');
  if (rr) rr.addEventListener('click', () => {
    if (typeof opts.onRerecord === 'function') opts.onRerecord();
    else toast('请点击「🎤 跟读比对」再录一次（不会记录为错误）', 'info');
  });
  const ov = panel.querySelector('.score-override');
  if (ov) ov.addEventListener('click', () => {
    recordScoreOverride(d); // 只记本地计数：不动 SRS、不计入错误统计
    toast('已忽略本次评分核对 ✓（仅本地记录，不影响复习等级）', 'success');
    attachScorePanel(container, d, { ...opts, override: true }); // 中性重渲染，撤掉红词断言
  });
  // FIX-R5-11：听写「✍️ 重写」——清空输入框与面板，焦点回输入框，再答一次
  const rw = panel.querySelector('.score-rewrite');
  if (rw) rw.addEventListener('click', () => {
    if (typeof opts.rewrite === 'function') opts.rewrite();
    else { panel.remove(); }
  });
  // FEAT-R6-03：听写「▶ 下一句」——直接换下一道未掌握题并播放（无下一句时按钮不出现）
  const nx = panel.querySelector('.score-next');
  if (nx) nx.addEventListener('click', () => {
    if (typeof opts.onNext === 'function') opts.onNext();
  });
  // v0.7.21（N2 红词点读）：sw-wrong / sw-missing chip（带 data-word）可点击/键盘
  // Enter/Space 触发 → /api/tts/speak 本地 Piper 朗读标准读音；播放中 chip 加 .playing。
  // 仅本地 Piper、无浏览器兜底（用户约定，与 tts.js 一致）。
  panel.querySelectorAll('.sw[data-word]').forEach(chip => {
    const speak = () => {
      chip.classList.add('playing');
      const done = () => chip.classList.remove('playing');
      ttsSpeak(chip.dataset.word, { force: true, onEnd: done, onFail: done });
    };
    chip.addEventListener('click', speak);
    chip.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); speak(); }
    });
  });
}

// ---------- NEW-01（评审 N-1）：听写判分——词级 diff ----------
// 大小写与标点宽容（忽略大小写、撇号、标点差异），仅词级比对（LCS 对齐）：
// 命中绿 / 写错红（悬停显示实际写的词）/ 漏词划线。extra 为多写的词。
// 返回与 /api/score 面板同形的结果对象，可直接走 attachScorePanel/scorePanelHtml 渲染。
export function diffSentence(target, typed) {
  const rawT = String(target).match(/[A-Za-z0-9']+/g) || [];
  const rawU = String(typed).match(/[A-Za-z0-9']+/g) || [];
  const key = w => w.toLowerCase().replace(/'/g, '');
  const t = rawT.map(key), u = rawU.map(key);
  const m = t.length, n = u.length;
  // FIX-R3-11③：两个词是否「像同一个词写错了」——只在真的拼写相近时才算替换，
  // 否则按「漏写 + 多写」处理，避免对齐错位把「would」标在 calling 头上
  const similar = (a, b) => {
    if (!a || !b) return false;
    if (a === b) return true;
    if (a.length >= 2 && b.length >= 2 && (a.startsWith(b) || b.startsWith(a))) return true;
    let common = 0;
    const lim = Math.min(a.length, b.length);
    while (common < lim && a[common] === b[common]) common++;
    return common >= 2 && common >= Math.min(a.length, b.length) * 0.6;
  };
  // LCS 动态规划（后缀表）
  const dp = Array.from({ length: m + 1 }, () => new Array(n + 1).fill(0));
  for (let i = m - 1; i >= 0; i--)
    for (let j = n - 1; j >= 0; j--)
      dp[i][j] = t[i] === u[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  const words = []; const extra = []; let hits = 0;
  let i = 0, j = 0;
  while (i < m || j < n) {
    if (i < m && j < n && t[i] === u[j]) {
      words.push({ w: rawT[i], status: 'ok' }); hits++; i++; j++;
    } else if (i < m && j < n && similar(t[i], u[j]) &&
               !(dp[i + 1][j] > dp[i][j + 1]) && !(dp[i][j + 1] > dp[i + 1][j])) {
      // 平局且两词拼写相近 → 该词写错了（你写 u[j] ｜ 应为 t[i]）
      words.push({ w: rawT[i], status: 'wrong', heard: rawU[j] }); i++; j++;
    } else if (i < m && (j >= n || dp[i + 1][j] >= dp[i][j + 1])) {
      words.push({ w: rawT[i], status: 'missing' }); i++;   // 漏词
    } else if (j < n && (i >= m || dp[i][j + 1] > dp[i + 1][j])) {
      extra.push(rawU[j]); j++;                              // 多写
    } else {
      // 剩余平局：保守按漏写处理
      words.push({ w: rawT[i], status: 'missing' }); i++;
    }
  }
  const denom = Math.max(m, n);
  const score = denom ? Math.round((100 * hits) / denom) : 0;
  return {
    score, words, extra,
    exact: hits === m && n === m && extra.length === 0,
    dict: true, // 听写口径标记（面板文案区分）
    lowMatch: denom > 0 && (hits / denom) < 0.4,   // FIX-R3-11③：相似度过低 → 不做逐词断言
    target,     // FIX-01：面板重录/重写按钮需要原句
    transcript: typed.trim() || undefined,
  };
}

// 录音 → POST /api/score。btn 为触发按钮（录音中再点它 = 停止并评分）；
// render(d) 负责展示结果，缺省时退化为 toast 报分。
export async function recordAndScore(btn, target, render) {
  if (!backendOnline) { toast('⚠️ 跟读比对需要后端运行，请先启动 start.bat', 'error'); return; }
  if (typeof MediaRecorder === 'undefined' || !navigator.mediaDevices) {
    toast('⚠️ 当前浏览器不支持录音评分', 'error'); return;
  }
  const t = String(target || '').trim();
  if (!t) { toast('⚠️ 没有可跟读的句子', 'info'); return; }
  if (rec) {
    if (rec.btn === btn) rec.finish();
    else toast('⏳ 另一段评分进行中，请先停止它', 'info');
    return;
  }
  ttsStop(); // 停掉上一句朗读，避免播放音串进录音
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const mime = pickRecMime();
    const mr = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    const chunks = [];
    rec = { btn, stream, mr, chunks, target: t, render, stopped: false, timeoutId: null, deadline: Date.now() + SCORE_MAX_MS };
    const finish = () => {
      if (rec.stopped) return;
      rec.stopped = true;
      clearTimeout(rec.timeoutId);
      btn.textContent = '🎤 跟读比对';
      btn.classList.remove('recording');
      btn.title = '录音跟读，按转写匹配度评分（非音素评估）';
      hideRecHint(); // 录音提示条随录音结束移除
      if (mr.state === 'recording') mr.stop();
    };
    rec.finish = finish;
    btn.textContent = '⏹ 停止并打分';
    btn.classList.add('recording'); // 录音中按钮红色脉冲态（所有入口统一）
    btn.title = '再点一下停止录音并评分';
    mr.ondataavailable = e => { if (e.data && e.data.size) chunks.push(e.data); };
    mr.onstop = async () => {
      stream.getTracks().forEach(tr => tr.stop());
      const mt = mr.mimeType || 'audio/webm';
      const fmt = mt.includes('mp4') ? 'mp4' : (mt.includes('ogg') ? 'ogg' : 'webm');
      const blob = new Blob(chunks, { type: mt });
      const b64 = await blobToBase64(blob);
      btn.textContent = '⏳ 评分中…';
      btn.classList.remove('recording'); // 不再录音：撤掉红色态，保留「评分中」文案
      try {
        const r = await fetch('/api/score', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ target: t, audio: b64, format: fmt, model: aiConfig('stt-model') }),
          signal: AbortSignal.timeout(TIMEOUT.sttCold), // 首次要加载 whisper，冷启动留足时间
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.error || `评分失败（HTTP ${r.status}）`);
        if (typeof render === 'function') render(d);
        else toast(`转写匹配 ${d.score}%${d.exact ? ' 🎯' : ''}${d.advisory ? ' · 建议核对' : ''}`, d.score >= 60 ? 'success' : 'info');
      } catch (e) {
        toast('⚠️ ' + e.message, 'error');
      } finally {
        rec = null;
        btn.textContent = '🎤 跟读比对';
      }
    };
    mr.start();
    rec.timeoutId = setTimeout(finish, SCORE_MAX_MS); // 到时自动停止
    // 录音提示：按钮行下方的常驻提示条（含目标句 + 剩余秒数 + 停止按钮）；toast 兜底提示
    showRecHint(btn, t, SCORE_MAX_MS / 1000);
    toast('🎙️ 开始录音——请朗读句子，再点一下按钮停止', 'info');
  } catch (e) {
    // 麦克风权限问题（拒绝 / 无设备）给可操作的引导，而不只是报错文本
    if (e.name === 'NotAllowedError') {
      toast('⚠️ 麦克风权限被拒绝——请在浏览器地址栏的锁图标里允许麦克风后重试', 'error');
    } else {
      toast('⚠️ 无法访问麦克风：' + e.message, 'error');
    }
  }
}