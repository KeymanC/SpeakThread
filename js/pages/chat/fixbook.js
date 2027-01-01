/* SpeakThread — js/pages/chat/fixbook.js（FIX-R6-04，v0.7.13）
 * 纠错记账 / 词形还原的纯函数模块：不 import 任何浏览器模块、无顶层副作用，
 * 浏览器与 node（node --test tests/r6-*.test.mjs）都能直接加载。 */

// 折词（去重音 + 小写）：与后端 _fold_word 同口径，café → cafe
// 必须先 NFD 拆出组合重音再剥离——NFC 的 é 是单字符 U+00E9，正则剥不掉（v0.7.13 修复）
export function foldWord(s) {
  return String(s || '').normalize('NFD').replace(/[̀-ͯ]/g, '')
    .trim().replace(/\s+/g, ' ').toLowerCase();   // 折叠空白 + 去首尾（与后端 _fold_word 同口径）
}

// 保守映射（FIX-R6-04）：采纳后的弱点归类；拿不准就返回 ''（画像不归类）
export function guessCatFromFix(orig, fixed) {
  const t = `${String(orig || '')} ${String(fixed || '')}`.toLowerCase();
  if (/\b(have|has|had)\s+\w+(ed|en|one|een)\b/.test(t)) return 'tense';
  if (/\b(want|need|like|suggest|enjoy|finish)\b/.test(t)) return 'verb_pattern';
  return '';
}

// 采纳记账（session.js acceptWith 抽出）：fixedText 与原文相同 → 不计（返回 null）；
// 返回 { before, after, why }；rows 里没有 why 时用 edited 标志兜底
export function recordAcceptedFix(f, fixedText, edited) {
  const before = String((f && f.original) || '').trim();
  const after = String(fixedText || '').trim();
  if (!before || after === before) return null;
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
