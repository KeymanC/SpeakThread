/* SpeakThread — js/pages/chat/fixbook.js（FIX-R6-04，v0.7.13）
 * 纠错记账 / 词形还原的纯函数模块：不 import 任何浏览器模块、无顶层副作用，
 * 浏览器与 node（node --test tests/r6-*.test.mjs）都能直接加载。 */

// 折词（去重音 + 小写）：与后端 _fold_word 同口径，café → cafe
// 必须先 NFD 拆出组合重音再剥离——NFC 的 é 是单字符 U+00E9，正则剥不掉（v0.7.13 修复）
export function foldWord(s) {
  return String(s || '').normalize('NFD').replace(/[̀-ͯ]/g, '')
    .trim().replace(/\s+/g, ' ').toLowerCase();   // 折叠空白 + 去首尾（与后端 _fold_word 同口径）
}

// R8 WP2（评审 P1-02，v0.7.15 补修）：高置信差异分类——只看「原文→修正」的差异片段，
// 不做整句关键词匹配（旧版整句含 want 就判 verb_pattern，把 goed→went 归错类）。
// 拿不准一律返回 ''（不归类、不进推荐）——错判比不推荐更糟。
// 过度规则化的错误过去式 → 正确不规则过去式（差异片段精确对照 = 高置信）
const PAST_FIX_MAP = {
  goed: 'went', taked: 'took', gived: 'gave', sawed: 'saw', thinked: 'thought',
  buyed: 'bought', bringed: 'brought', catched: 'caught', teached: 'taught',
  holded: 'held', keeped: 'kept', finded: 'found', haved: 'had', breaked: 'broke',
  choosed: 'chose', speaked: 'spoke', spended: 'spent', swimmed: 'swam',
  throwed: 'threw', getted: 'got', writed: 'wrote', runned: 'ran', comeed: 'came',
  drinked: 'drank', sleeped: 'slept', makeed: 'made', fighted: 'fought',
  seeed: 'saw', telled: 'told', understanded: 'understood', wakeed: 'woke',
  wared: 'wore', understanded: 'understood', wakeed: 'woke',
};
const _BARE_AFTER_WANT = /\b(?:want|need|like|love|hate|prefer|enjoy|finish|suggest)\s+(?:go|come|do|eat|drink|order|buy|get|stay|play|work|sleep|smoke|sit|pay|run|speak|leave|make|take|see|find|tell|give|know|think|write|read|swim|shop|study|walk|drive|help|call|open|cook|listen)\b/i;
export function guessCatFromFix(orig, fixed) {
  const o = String(orig || ''), f = String(fixed || '');
  if (!o.trim() || !f.trim() || o.trim().toLowerCase() === f.trim().toLowerCase()) return '';
  const ow = o.toLowerCase().match(/[a-z]+/g) || [];
  const fw = f.toLowerCase().match(/[a-z]+/g) || [];
  // ① 词数相同、仅一处不同、且 (前→后) 在过度规则化对照表里 → past_tense
  if (ow.length === fw.length) {
    let diffs = [];
    for (let i = 0; i < ow.length; i++) if (ow[i] !== fw[i]) diffs.push([ow[i], fw[i]]);
    if (diffs.length === 1 && PAST_FIX_MAP[diffs[0][0]] === diffs[0][1]) return 'past_tense';
  }
  // ② 原文里出现「want/need/like… + 动词原形」（确定性语法错误模式，非关键词猜测）→ verb_pattern
  if (_BARE_AFTER_WANT.test(o)) return 'verb_pattern';
  // ③ have/has/had + 错误分词形式（have went / have goed 类）→ tense（保留 FIX-R6-04 口径）
  const t = `${o} ${f}`.toLowerCase();
  if (/\b(have|has|had)\s+(?:went|ate|saw|came|took|made|got|found|goed|writed|taked|boughted|thinked|speak(ed)?ed|drinked|swimmed|runned|breaked|choosed)\b/.test(t)) return 'tense';
  // ④ 其余：不归类（返回 ''，画像与今日重点不据此推荐）
  return '';
}

// 采纳记账（session.js acceptWith 抽出）：fixedText 与原文相同 → 不计（返回 null）；
// 返回 { before, after, why }；rows 里没有 why 时用 edited 标志兜底
// R11-WP2：「相同」按 trim + 大小写归并判断——大小写/首尾空白差异视为无实质改动
export function isNoChangeFix(f, fixedText) {
  const before = String((f && f.original) || '').trim().toLowerCase();
  const after = String(fixedText || '').trim().toLowerCase();
  return !!before && after === before;
}
export function recordAcceptedFix(f, fixedText, edited) {
  const before = String((f && f.original) || '').trim();
  const after = String(fixedText || '').trim();
  if (!before || isNoChangeFix(f, fixedText)) return null;
  const rowWhy = (Array.isArray(f && f.rows) ? f.rows.find(r => r && r.why) : null)?.why || '';
  const why = rowWhy || (edited ? '采纳 AI 建议（用户修改）' : '采纳 AI 建议');
  return { before, after, why };
}

// 会话小结口径（FIX-R6-04/06）：「语法纠错 N 处」只数已确认记账（sessionFixes.length），
// 不再扫 DOM 徽章；badges 参数仅为兼容调用方，不参与计数；newWords 去重 + 长度≥2 兜底
export function summarizeSession(state) {
  const s = state || {};
  const sessionFixes = Array.isArray(s.sessionFixes) ? s.sessionFixes : [];
  const nw = [...new Set((Array.isArray(s.newWords) ? s.newWords : []).filter(w => String(w || '').trim().length >= 2))];
  return { fixesCount: sessionFixes.length, newWords: nw };
}

// FIX-R7-07（v0.7.14）：纠错条目幂等 key —— (before, after) 小写归并（大小写差异视为同一条）
export function fixKeyOf(x) {
  return `${String((x && x.before) || '').toLowerCase()}\u0001${String((x && x.after) || '').toLowerCase()}`;
}
// 幂等入账（FIX-R7-07）：同 (before, after) 已在账本（草稿带回）则复用同一对象引用——
// 仍然算作「本面板负责的项」→ 忽略时可被 unpush 撤销，采纳时由 acceptWith 替换，账本永远只有一条。
// 纯函数版：state = { ledger: 账本数组, limit }，items = 本面板要入账的条目。
export function pushIdempotent(ledger, items, limit = 20) {
  const arr = Array.isArray(ledger) ? ledger : [];
  const pushed = [];
  for (const it of (Array.isArray(items) ? items : [])) {
    if (pushed.some(x => fixKeyOf(x) === fixKeyOf(it))) continue; // 同一建议内重复行
    const i = arr.findIndex(x => fixKeyOf(x) === fixKeyOf(it));
    if (i >= 0) { pushed.push(arr[i]); continue; }                // 账本已有：复用引用，不新增
    if (arr.length + pushed.length >= limit) break;
    arr.push(it); pushed.push(it);
  }
  return pushed;
}
// BUGFIX(R12)：会话级「按词去重」——session.js pushSessionFixes 原来调 dedupeFixes(map, list, 50)，
// 但 dedupeFixes 只认数组（Map 不是数组 → 恒返回 []），规则纠错永远进不了 sessionFixes（小结恒 0 处）。
// 新纯函数：同词只保留最新一条（后出现的替换先出现的），账本 map 记录每词最新条目，limit 封顶。
export function dedupeByWord(map, items, limit = 50) {
  const arr = Array.isArray(items) ? items : [];
  const out = [];
  const wordOf = x => String((x && x.before) || '').split(/\s+/)[0].toLowerCase();
  for (const it of arr) {
    if (!it) continue;
    const w = wordOf(it);
    const i = out.findIndex(x => wordOf(x) === w);
    if (i >= 0) out[i] = it; // 同词：更新为最新一条
    else out.push(it);
    if (map instanceof Map) map.set(w, it);
  }
  while (out.length > limit) out.shift();
  return out;
}
// 归档前稳定去重（FIX-R7-07 兜底）：保留首次出现顺序
export function dedupeFixes(list) {
  const seen = new Set(); const out = [];
  for (const f of (Array.isArray(list) ? list : [])) {
    const k = fixKeyOf(f);
    if (seen.has(k)) continue;
    seen.add(k); out.push(f);
  }
  return out;
}

// 词形还原候选（FIX-R6-03）：与后端 lemma_candidates 同口径，供查词降级链尝试
export function lemmaCandidates(word) {
  const w = foldWord(word);
  const out = [];
  const push = s => { const k = String(s || '').trim(); if (k && k !== w && !out.includes(k)) out.push(k); };
  if (w.endsWith('ies') && w.length > 3) push(w.slice(0, -3) + 'y');
  if (w.endsWith('es') && w.length > 2) push(w.slice(0, -2));
  if (w.endsWith('s') && w.length > 2) push(w.slice(0, -1));
  if (w.endsWith('ed') && w.length > 2) { push(w.slice(0, -2)); push(w.slice(0, -1)); }
  if (w.endsWith('ing') && w.length > 3) { push(w.slice(0, -3)); push(w.slice(0, -3) + 'e'); }
  if (w.endsWith('ves')) { push(w.slice(0, -3) + 'f'); push(w.slice(0, -3) + 'fe'); }  // knives → knif/knife
  if (w === 'were') { push('was'); push('be'); }
  return out;
}

// FEAT-R6-03（v0.7.13）：听写「下一句」选题——未掌握优先、环回；全掌握时回第一句。
// 纯函数（不读 localStorage）：调用方把「已掌握 id 列表」传进来，node 可单测。
export function pickNextSentence(list, curId, masteredIds) {
  const arr = Array.isArray(list) ? list.filter(x => x && String(x.id ?? '') !== '') : [];
  const n = arr.length;
  if (!n) return null;
  const idx = arr.findIndex(x => String(x.id) === String(curId));
  const start = idx < 0 ? 0 : (idx + 1) % n;
  const done = new Set((Array.isArray(masteredIds) ? masteredIds : []).map(String));
  for (let i = 0; i < n; i++) {
    const it = arr[(start + i) % n];
    if (!done.has(String(it.id))) return it; // 未掌握优先（环回找下一个）
  }
  return arr[0]; // 全部掌握 → 回第一句
}

// FIX-R6-08（v0.7.13）：错题本视图构建（纯函数，node 可单测）。
// 筛选态（tag 命中）：标题「当前 N / 共 M 条」、统计与展示列表同口径、canClear=false（禁止全量清空）；
// 非筛选态：保持原「清空」口径。pendingAll=后端全部待巩固数（筛选态统计里补一句用）。
export function buildMistakesView(opts = {}) {
  const all = Array.isArray(opts.items) ? opts.items : [];
  const tag = String(opts.tag || '').trim();
  const labels = opts.labels || {};
  let items = all;
  let filteredLabel = '';
  if (tag) {
    const hit = all.filter(x => String(x.cat || '') === tag);
    if (hit.length) { items = hit; filteredLabel = labels[tag] || tag; }
  }
  const isFiltered = !!filteredLabel;
  const total = all.length;
  const pending = items.filter(x => !x.masteredAt).length; // 与展示列表同口径
  const mastered = items.length - pending;
  const title = isFiltered
    ? `📝 错题本 · ${filteredLabel}（当前 ${items.length} / 共 ${total} 条）`
    : `📝 错题本（${total} 条）`;
  const stats = `<div class="mistakes-stats">待巩固 ${pending} 条 · 已掌握 ${mastered} 条` +
    (isFiltered && opts.pendingAll != null ? `（全部错题待巩固 ${opts.pendingAll} 条）` : '') +
    `${pending ? '（到期的优先练）' : ''}</div>`;
  const footer = isFiltered
    ? `已按「${filteredLabel}」筛选，共 ${items.length} 条。清空全部错题请到「词汇卡 → 错题本」总览。`
    : `共 ${items.length} 条易错点。清空可在下方二次确认。`;
  const canClear = !isFiltered && items.length > 0; // 筛选态不提供任何清空入口
  return { items, total, pending, mastered, title, stats, footer, canClear, filteredLabel, filtered: isFiltered };
}
