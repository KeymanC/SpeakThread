/* SpeakThread — js/pages/chat/dict.js（F3 拆分，2026-12-30）：点词查词（FEAT-04 M3）。
 * 由 js/pages/chat.js 纯结构搬运而来：逻辑分支与文案一字未改。
 * 分词 → 词库（含 lemma 原形）→ 本地 LRU 缓存 → 后端 /api/llm/define → 弹出卡片；
 * 🔊 朗读按钮走 tts.js 的 ttsSpeakBtn 包装（FE-12 约定）。 */
import { TIMEOUT } from '../../core/api.js';
import { esc, toast } from '../../core/dom.js';
import { findVocab } from '../vocab.js'; // 2026-12-29：听写练习移出聊天页，vocab 不再使用
import { backendOnline } from '../../services/models.js';
import { llmConfig } from '../../services/llm.js';
import { loadWb, wbAddWord } from '../wordbook.js';
import { ttsSpeakBtn } from '../../services/tts.js';
import { userStorageKey } from '../../core/store.js'; // FIX-04：查词缓存按用户命名空间
// 注（F3）：点词委托监听的接线在 render.js（chatScroll 的定义处）——
// dict.js ↔ render.js 互为依赖，若在 dict.js 顶层绑定 chatScroll 会踩 TDZ。

// ---------- FEAT-04（M3）：点词查词 ----------
// 分词：把原文切成「单词 / 其他」两段，逐段 esc()，单词包成可点击的 <span class="token">
// FIX-21：字符类补 Latin-1 重音区（À-Ö Ø-ÿ，排除 ×/÷），café/résumé 不再被截成 caf/re sum
export function tokenizeWords(raw) {
  const re = /[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ’'-]*/g;
  let out = '', last = 0, m;
  while ((m = re.exec(raw))) {
    let w = m[0];
    const tail = w.match(/['’-]+$/); // 结尾的撇号/连字符不参与查词
    if (tail) w = w.slice(0, w.length - tail[0].length);
    if (!w) { out += esc(m[0]); last = m.index + m[0].length; continue; }
    // R8 补修（评审 P1-08）：tabindex 让 token 可 Tab 聚焦（配合 render.js 的 Enter/空格处理）
    out += esc(raw.slice(last, m.index)) + `<span class="token" tabindex="0" data-word="${esc(w)}">${esc(w)}</span>`;
    last = m.index + m[0].length;
  }
  return out + esc(raw.slice(last));
}
// 不规则动词表（屈折形式 → 原形），查词时先用原形再查词库
export const IRREGULAR_VERBS = {
  went: 'go', ate: 'eat', saw: 'see', came: 'come', took: 'take', made: 'make', got: 'get',
  found: 'find', said: 'say', told: 'tell', asked: 'ask', gave: 'give', knew: 'know',
  thought: 'think', bought: 'buy', brought: 'bring', caught: 'catch', taught: 'teach',
  held: 'hold', kept: 'keep', left: 'leave', felt: 'feel', met: 'meet', ran: 'run',
  sat: 'sit', stood: 'stand', lay: 'lie', rose: 'rise', bore: 'bear', beat: 'beat',
  became: 'become', began: 'begin', broke: 'break', chose: 'choose', did: 'do', drew: 'draw',
  drank: 'drink', fell: 'fall', flew: 'fly', forgot: 'forget', grew: 'grow', heard: 'hear',
  hid: 'hide', hurt: 'hurt', lost: 'lose', paid: 'pay', read: 'read', rang: 'ring',
  rode: 'ride', ran: 'run', shot: 'shoot', showed: 'show', shut: 'shut', sang: 'sing',
  sank: 'sink', spoke: 'speak', spent: 'spend', swam: 'swim', threw: 'throw', woke: 'wake',
  wore: 'wear', won: 'win', wrote: 'write',
};
// lemma：屈折变化 → 词原形（三单 -s/-es/-ies、过去式/进行时 -ed/-ing、不规则动词）
export function lemma(word) {
  const w = String(word || '').toLowerCase();
  if (!w) return w;
  if (IRREGULAR_VERBS[w]) return IRREGULAR_VERBS[w];
  if (/ies$/.test(w)) return w.replace(/ies$/, 'y');
  if (/(ches|shes|xes|zes|ses)$/.test(w)) return w.replace(/es$/, '');
  if (/(?<![s])s$/.test(w)) return w.replace(/s$/, '');
  if (/ying$/.test(w)) return w.replace(/ying$/, 'y');
  if (/ing$/.test(w)) { const b = w.slice(0, -3); return b.length >= 3 ? b : w; }
  if (/ed$/.test(w)) { const b = w.slice(0, -2); return b.length >= 2 ? b : w; }
  return w;
}
// FIX-R6-03（v0.7.13）：lemma 候选数组——一个屈折形式可能对应多个原形（running→run/runne、
// makes→make/make）；查词时把全部候选都过一遍词库，避免「3B 裸猜」面扩大
export function lemmaCandidates(w) {
  const out = new Set();
  const s = String(w || '').trim();
  if (!s) return [];
  out.add(s);
  if (IRREGULAR_VERBS[s]) out.add(IRREGULAR_VERBS[s]);
  if (s.endsWith('ing') && s.length > 4) {
    const b = s.slice(0, -3);
    out.add(b); out.add(b + 'e');
    if (/([b-df-hj-np-tv-z])\1$/.test(b)) out.add(b.slice(0, -1));  // running → run
  }
  if (s.endsWith('ies') && s.length > 4) out.add(s.slice(0, -3) + 'y');
  if (s.endsWith('ied') && s.length > 4) out.add(s.slice(0, -3) + 'y');
  if (s.endsWith('ed') && s.length > 3) { const b = s.slice(0, -2); out.add(b); out.add(b + 'e'); }
  if (s.endsWith('es') && s.length > 3) out.add(s.slice(0, -2));
  if (s.endsWith('s') && !s.endsWith('ss') && s.length > 3) out.add(s.slice(0, -1));
  return [...out];
}
// 查词缓存（localStorage，简单 LRU：满 200 条删最早写入的）
// FIX-04：键按当前用户命名空间动态取（切用户不再共用缓存——B 查词不会命中 A 的缓存）
// R10-WP3 §4.6：三阶段排序修复后必须升级缓存键版本——否则老用户浏览器里已缓存的
// relieve 抢占结果不会重新请求。旧版本键（dict-cache）首次用到时顺手清掉。
// R11-WP3 §4.5：补丁优先级/语境义项上线 → 再升级一级（r11-v1），老用户不再看旧缓存以为没修。
// v0.7.20（审计 F3/B5 准备）：音标规范化 + 语境缓存键改造前再升一级（r11-v2）。
export const DICT_CACHE_VERSION = 'r11-v2';
export function dictCacheKey() { return userStorageKey(`dict-cache-${DICT_CACHE_VERSION}`); }
try { localStorage.removeItem(userStorageKey('dict-cache')); } catch (_) {}
export const DICT_CACHE_MAX = 200;
export function dictCacheGet(word) {
  try { return JSON.parse(localStorage.getItem(dictCacheKey()) || '{}')[String(word).toLowerCase()] || null; }
  catch (_) { return null; }
}
// FEAT-R6-02（v0.7.13）：用户点「👎 释义不对」后把该词的缓存删掉（下次重查走后端负缓存）
export function dictCacheRemove(word) {
  try {
    const key = dictCacheKey();
    const c = JSON.parse(localStorage.getItem(key) || '{}');
    delete c[String(word).toLowerCase()];
    localStorage.setItem(key, JSON.stringify(c));
  } catch (_) {}
}
export function dictCacheSet(word, entry) {
  try {
    const key = dictCacheKey();
    const c = JSON.parse(localStorage.getItem(key) || '{}');
    c[String(word).toLowerCase()] = entry;
    const keys = Object.keys(c);
    while (keys.length > DICT_CACHE_MAX) delete c[keys.shift()];
    localStorage.setItem(key, JSON.stringify(c));
  } catch (_) {}
}
export let dictPopEl = null;
export function closeDictPop() { if (dictPopEl) { dictPopEl.remove(); dictPopEl = null; } }
// ---------- FIX-R5-01（v0.7.12，评审 P0-1）：查词可用性（前端部分） ----------
// ① 来源中文标签（glossary = 场景短语）；② 10s 超时 + 「取消」；③ 内存负缓存（5 分钟，unverified 不缓存，允许立即重试）
export function dictSourceLabel(s) {
  const k = String(s || '').toLowerCase();
  // FIX-R9-WP4：offline_dict → 离线词典（内置 ECDICT 裁剪词典，来源可信度高于 LLM 兜底）
  return ({ llm: 'AI', rule: '本地词典', vocab: '词库', glossary: '场景短语', daily: '每日一句', offline_dict: '离线词典' })[k] || s || '词库';
}
const DICT_NEG = new Map();           // word -> expireTs
export const DICT_NEG_TTL_MS = 5 * 60 * 1000;
const DICT_NEG_MAX = 200;
function dictNegGet(w) {
  const e = DICT_NEG.get(w);
  if (!e) return false;
  if (Date.now() > e) { DICT_NEG.delete(w); return false; }
  return true;
}
function dictNegSet(w) {
  if (DICT_NEG.size >= DICT_NEG_MAX) DICT_NEG.delete(DICT_NEG.keys().next().value);
  DICT_NEG.set(w, Date.now() + DICT_NEG_TTL_MS);
}
export function clearDictNeg() { DICT_NEG.clear(); }
function noteWordLookedUp(word) {
  try { document.dispatchEvent(new CustomEvent('speakthread:word-looked-up', { detail: { word } })); } catch (_) { /* 忽略 */ }
}
const DICT_TIMEOUT_MS = Math.min(10000, TIMEOUT.llm || 10000);
// 查词：词库（含 lemma 原形映射）→ 本地缓存 → 后端 /api/llm/define；结果弹卡片
export async function showDictPopover(word, sentence, rect) {
  closeDictPop();
  const clean = String(word || '').replace(/^[^\p{L}]+|[^\p{L}]+$/gu, ''); // FIX-R6-03（v0.7.13）：\p{L} 保留重音字母（café/résumé/fiancé 不再被剥成 caf）
  const lower = (clean || String(word || '')).toLowerCase();
  // R10-WP3 §4.2 三阶段排序（前端部分）：① 原词精确 → ③ lemma/词形还原候选。
  // 旧版把原词与全部 lemma 候选混在一个循环里，relieved 会先命中 relieve 的词库义；
  // 现在只有原词查不到才使用还原候选。（② 短语变体阶段由后端 /api/llm/define 承担——
  // tokenizeWords 只切单 token，前端拿不到多词短语。）
  const cands = [...new Set([lower, ...lemmaCandidates(lower), lemma(lower)])].filter(Boolean); // FIX-R6-03：多候选原形都过词库
  let entry = null;
  const v0 = findVocab(lower);
  if (v0) entry = { word: clean || lower, matchedWord: v0.w || lower, phonetic: v0.p || '', meaning: v0.m || '', example: v0.e || '', source: '词库' };
  if (!entry) {
    for (const c of cands.slice(1)) {
      const v = findVocab(c);
      if (v) {
        entry = { word: clean || lower, matchedWord: v.w || c, lemma: c !== lower ? c : '', phonetic: v.p || '', meaning: v.m || '', example: v.e || '', source: '词库' };
        break;
      }
    }
  }
  if (!entry) entry = dictCacheGet(lower);
  if (entry && entry.source !== '词库') {
    // FIX-R6-03/R6-10（v0.7.13）：缓存不再改写 source——AI 身份保留（显示「AI · 缓存」），
    // 老缓存里的 '缓存' 标签继续照原样显示；AI 音标不可信仍然清空
    if (entry.source !== '缓存') entry.cached = true;
    entry.phonetic = '';
  }
  if (!entry) {
    if (!backendOnline) { showDictMiss(clean || word, sentence, '后端未连接，无法在线查词', rect); return; }
    if (dictNegGet(lower)) { showDictMiss(clean || word, sentence, '刚才查过，本地小词典暂时没给出可靠释义', rect); return; }
    // 本地词典查询中…（首次可能较慢）+ 取消
    const loading = document.createElement('div');
    loading.className = 'dict-pop dict-loading';
    loading.innerHTML = `<div><span class="dict-word">${esc(clean || word)}</span><span class="dict-src">查询中…</span></div>
      <div class="dict-row dim">本地词典查询中…（首次可能较慢）</div>
      <div class="dict-actions"><button class="btn btn-ghost btn-sm" data-d-cancel>取消</button></div>`;
    document.body.appendChild(loading);
    dictPopEl = loading;
    placeDictPop(loading, rect);
    const ac = new AbortController();
    let cancelled = false;
    loading.querySelector('[data-d-cancel]').addEventListener('click', () => { cancelled = true; ac.abort(); closeDictPop(); });
    try {
      const cfg = await llmConfig();
      const timer = setTimeout(() => ac.abort(), DICT_TIMEOUT_MS);
      let r, d;
      try {
        r = await fetch('/api/llm/define', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ word: lower, sentence: String(sentence || '').slice(0, 300), endpoint: cfg.endpoint, backend: cfg.backend, model: cfg.model }),
          signal: ac.signal,
        });
        d = await r.json().catch(() => ({}));
      } finally { clearTimeout(timer); }
      if (cancelled) return;
      if (dictPopEl === loading) closeDictPop();
      // FIX-R4-05（v0.7.12）：契约 v2——后端校验不过/模型说不是词时返回 200 + found:false：
      //   · 不再把这种「查不到」当错误弹红色 502 toast；
      //   · 也不写进查词缓存（旧版把 AI 编的释义永久缓存，污染后续查询）；
      //   · 改为一张轻卡片：「暂时查不到可靠释义」+ 再试一次 / 先收藏到生词本。
      if (r.ok && d.found === false) {
        if (d.reason !== 'unverified') dictNegSet(lower);   // unverified 可立即重试，不进负缓存
        const why = d.reason === 'not_word'
          ? `没查到「${clean || word}」：它不是常用单词/短语，或本地小词典不认识它`
          // FIX-R9-WP4（v0.7.16）：离线词典上线后，unverified 多为「词库未收录且 AI 兜底失败」
          // → 文案改为可行动的引导（保留「再试一次/先收藏」按钮，showDictMiss 自带）
          : (d.reason === 'unverified' ? `词库暂未收录「${d.word || clean || lower}」——可点「再试一次」让 AI 试着解释，或先收藏到生词本。` : (d.error || '词库未收录'));
        if (d.reason !== 'not_word') showDictMiss(d.word || clean || lower, sentence, why, rect);
        else showDictMiss(d.word || clean || lower, sentence, '', rect, why);
        return;
      }
      if (r.ok && d.word) {
        entry = { ...d, source: dictSourceLabel(d.source) };  // glossary → 场景短语
        dictCacheSet(lower, entry);
      } else {
        dictNegSet(lower);
        // FIX-R6-03（v0.7.13）：不再拼 d.error（可能带上游异常原文）；固定中文 + 再试一次按钮
        showDictMiss(clean || lower, sentence, '查词服务暂时不可用（本地模型没有正常返回），请点「再试一次」', rect);
        return;
      }
    } catch (e) {
      if (dictPopEl === loading) closeDictPop();
      if (cancelled || (e && e.name === 'AbortError' && cancelled)) return;
      showDictMiss(clean || lower, sentence, '查词超时或本地模型未响应（可点「再试一次」）', rect);
      return;
    }
  }
  if (dictPopEl && dictPopEl.classList.contains('dict-loading')) closeDictPop();
  noteWordLookedUp(entry.word || lower); // FIX-R5-06：用户主动查到的词 → 计入本课「查过的生词」
  const pop = document.createElement('div');
  pop.className = 'dict-pop';
  // FE-14（pm-round3 M2）：加「📋 复制释义」；「加入生词本」防重复（已在生词本时预禁用）
  const inWb = (loadWb().items || []).some(i => String(i.w || '').toLowerCase() === lower || String(i.w || '').toLowerCase() === String(entry.word).toLowerCase());
  const copyText = [entry.word, entry.phonetic, entry.meaning, entry.example].filter(Boolean).join('\n');
  // FIX-14：source==='AI' 时音标/释义标注「AI 生成，仅供参考」；音标为空不渲染空 span；
  // 释义为空给出「未查到可靠释义」而不是空白行
  const aiNote = entry.source === 'AI' ? '<span class="dict-ai-note">（AI 生成，仅供参考）</span>' : '';
  // FIX-R6-03/R6-10（v0.7.13）：来源标签——AI 条目二查仍显示 AI 身份（「AI · 缓存」），不再变「缓存」
  const srcLabel = entry.source === 'AI' ? (entry.cached ? 'AI · 缓存' : 'AI') : (entry.source || '词库');
  // R10-WP3 §4.3：大标题始终显示用户点击的原词（entry.word 即查询词）；
  // 后端若返回 lemma 且与原词不同，加一行小字「原形：relieve」，
  // 释义按匹配词性展示——不把 relieve 的动词义伪装成 relieved 的唯一释义。
  const lemmaNote = entry.lemma && String(entry.lemma).toLowerCase() !== String(entry.word).toLowerCase()
    ? `<div class="dict-row dim">原形：${esc(entry.lemma)}</div>` : '';
  // R11-WP3 §4.3 Step B：senses 义项列表 + 语境选义高亮（后端离线词典多义项时才有；
  // 有 sentenceSense 则高亮第 index 条，其余照常列出——不丢义项）
  const sensesHtml = Array.isArray(entry.senses) && entry.senses.length > 1
    ? `<ul class="dict-senses">${entry.senses.map((s, i) =>
        `<li${entry.sentenceSense && entry.sentenceSense.index === i ? ' class="dict-sense-hit"' : ''}>${esc(s)}</li>`).join('')}</ul>`
    : '';
  // v0.7.20（审计 F3）：词典/词库来源的音标加「词典音标」小字标注（AI 来源音标已清空，不标注）
  const phLabel = entry.phonetic && entry.source !== 'AI' ? '<span class="dict-ph-label">词典音标</span>' : '';
  pop.innerHTML =
    `<div><span class="dict-word">${esc(entry.word)}</span>${entry.phonetic ? `<span class="dict-phonetic">${esc(entry.phonetic)}</span>${phLabel}` : ''}<span class="dict-src">来源：${esc(srcLabel)}</span>${aiNote}</div>` +
    (entry.meaning ? `<div class="dict-row">${esc(entry.meaning)}</div>` : '<div class="dict-row dim">未查到可靠释义</div>') +
    sensesHtml +
    lemmaNote +
    (entry.example ? `<div class="dict-row"><i>${esc(entry.example)}</i></div>` : '') +
    `<div class="dict-actions">
      <button class="btn btn-ghost btn-sm" data-d-copy title="复制这个词的释义到剪贴板">📋 复制释义</button>
      <button class="btn btn-ghost btn-sm" data-d-speak>🔊 朗读</button>
      <button class="btn btn-ghost btn-sm" data-d-add ${inWb ? 'disabled' : ''} title="${entry.source === 'AI' ? 'AI 释义，加入后可在生词本核对' : ''}">${inWb ? '✓ 已在生词本' : '＋ 加入生词本'}</button>${entry.source === 'AI' ? '\n      <button class="btn btn-ghost btn-sm" data-d-bad title="本地记住：这个释义不对，下次不再用它">👎 释义不对</button>' : ''}
    </div>`;
  document.body.appendChild(pop);
  // FE-14 ①：复制释义（clipboard API，失败退回 execCommand 兜底）
  pop.querySelector('[data-d-copy]').addEventListener('click', async () => {
    let ok = false;
    try { await navigator.clipboard.writeText(copyText); ok = true; }
    catch (_) {
      try {
        const ta = document.createElement('textarea');
        ta.value = copyText; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select();
        ok = document.execCommand('copy'); ta.remove();
      } catch (_) { ok = false; }
    }
    toast(ok ? `已复制「${entry.word}」的释义` : '⚠️ 复制失败，请手动选择文本', ok ? 'success' : 'error');
  });
  // FE-12：朗读按钮走 ttsSpeakBtn（合成中状态 + 失败回落）
  pop.querySelector('[data-d-speak]').addEventListener('click', e => ttsSpeakBtn(e.currentTarget, entry.word));
  // FE-14 ③：加入生词本后按钮变「✓ 已加入」并禁用（防重复添加），浮层保持打开可见状态
  const addBtn = pop.querySelector('[data-d-add]');
  addBtn.addEventListener('click', () => {
    if (addBtn.disabled) return;
    // FIX-R7-11：主动收藏计 count:0（生词本显示「主动收藏」而非「1 次不认识」）
    // v0.7.25（审计 N5）：把当前语境句一起存进词条（contextSentence），生词本卡可播该句
    wbAddWord({ w: entry.word, p: entry.phonetic, m: entry.meaning, c: entry.meaning, e: entry.example, cat: 'daily', count: 0, src: 'collect', contextSentence: String(sentence || '').trim().slice(0, 200) });
    addBtn.textContent = '✓ 已加入';
    addBtn.disabled = true;
    noteWordLookedUp(entry.word); // FIX-R5-06：收藏进生词本的词同样计入「查过的生词」
    toast(`已把「${entry.word}」加入生词本`, 'success');
  });
  // FEAT-R6-02（v0.7.13）：「👎 释义不对」本地反馈闭环——写后端 dict_feedback.json（按 uid 隔离），
  // 同时清本地缓存 + 进负缓存：下次查同一个词不再弹错义
  const badBtn = pop.querySelector('[data-d-bad]');
  if (badBtn) badBtn.addEventListener('click', async () => {
    if (badBtn.disabled) return;
    badBtn.disabled = true;
    try {
      const r = await fetch('/api/llm/define/feedback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ word: entry.word, meaning: entry.meaning || '', verdict: 'bad' }),
      });
      const d = await r.json().catch(() => ({}));
      if (r.ok && d.ok) {
        dictCacheRemove(lower);
        dictNegSet(lower);
        badBtn.textContent = '✓ 已记住';
        toast(`已记住：「${entry.word}」的这条释义不可靠，下次不再展示`, 'success');
      } else {
        badBtn.disabled = false;
        toast('反馈没保存成功，请稍后再试', 'error');
      }
    } catch (_) {
      badBtn.disabled = false;
      toast('反馈没保存成功，请检查后端是否在运行', 'error');
    }
  });
  dictPopEl = pop;
  placeDictPop(pop, rect);
}
// 浮层定位（原 showDictPopover 末尾逻辑抽出，查不到时的轻卡片复用）：
// 贴着被点的词，越界时翻转/收进视口；token 已被滚出视口（rect 越界）→ 浮层居中
function placeDictPop(pop, rect) {
  const pad = 8;
  const inView = rect && rect.top >= 0 && rect.left >= 0 &&
    rect.bottom <= window.innerHeight && rect.right <= window.innerWidth;
  const w = pop.offsetWidth, h = pop.offsetHeight;
  if (!rect || !inView) {
    pop.style.left = Math.max(pad, Math.round((window.innerWidth - w) / 2)) + 'px';
    pop.style.top = Math.max(pad, Math.round((window.innerHeight - h) / 2)) + 'px';
    return;
  }
  let left = rect.left;
  let top = rect.bottom + pad;
  if (left + w > window.innerWidth - pad) left = Math.max(pad, window.innerWidth - w - pad);
  if (top + h > window.innerHeight - pad) top = Math.max(pad, rect.top - h - pad);
  pop.style.left = left + 'px';
  pop.style.top = top + 'px';
}
// FIX-R4-05（v0.7.12）：查不到可靠释义时的轻卡片——不弹红色错误 toast、不编释义、不写缓存；
// 只给用户两条路：再试一次 / 先把这个词收进生词本（释义留空，之后查到了再补）。
function showDictMiss(word, sentence, reason, rect, friendly) {
  closeDictPop();
  const w = String(word || '').trim();
  const pop = document.createElement('div');
  pop.className = 'dict-pop dict-miss';
  const line = friendly || `暂时查不到「${esc(w)}」的可靠释义${reason ? `：${esc(reason)}` : ''}。`;
  pop.innerHTML =
    `<div><span class="dict-word">${esc(w)}</span><span class="dict-src">暂时查不到</span></div>` +
    `<div class="dict-row dim">${line}</div>` +
    `<div class="dict-actions">
      <button class="btn btn-ghost btn-sm" data-d-retry>🔄 再试一次</button>
      <button class="btn btn-ghost btn-sm" data-d-miss-add>＋ 先收藏到生词本</button>
    </div>`;
  document.body.appendChild(pop);
  pop.querySelector('[data-d-retry]').addEventListener('click', () => { clearDictNeg(); closeDictPop(); showDictPopover(w, sentence, rect); });
  pop.querySelector('[data-d-miss-add]').addEventListener('click', e => {
    const btn = e.currentTarget;
    if (btn.disabled) return;
    wbAddWord({ w, p: '', m: '', c: '', e: '', cat: 'daily', contextSentence: String(sentence || '').trim().slice(0, 200) }); // v0.7.25（审计 N5）：查不到的词也带上语境句
    noteWordLookedUp(w);
    btn.textContent = '✓ 已加入'; btn.disabled = true;
    toast(`已把「${esc(w)}」先收进生词本`, 'success');
  });
  dictPopEl = pop;
  placeDictPop(pop, rect);
}
// 点外面 / Esc 收起查词卡片
document.addEventListener('click', e => {
  if (dictPopEl && !dictPopEl.contains(e.target) && !e.target.classList.contains('token')) closeDictPop();
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDictPop(); });
