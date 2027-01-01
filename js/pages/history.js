/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { TIMEOUT, apiPost } from './../core/api.js';
import { esc, nowTime, openModal, setNotice, toast } from './../core/dom.js';
import { CHAT_KEY } from './../core/store.js';
import { goto } from './../main.js';
import { abortPendingReply, activeScene, addMsg, chatScroll, greetFor, history, resetLessonPrompt, sceneChips, syncPeerHeader, exitLessonMode } from '././chat.js';
import { llmConfig, resetReplyIdx } from './../services/llm.js';
import { dedupeFixes } from '././chat/fixbook.js'; // FIX-R7-07：归档前稳定去重（纯函数，无浏览器依赖）
import { backendOnline } from './../services/models.js';
import { fmtLocalDate } from './../services/progress.js';
import { setMicIdleHint } from './../services/stt.js'; // FIX-R6-05：恢复提示走 micIdleHint，不被 STT 状态提示覆盖

export { CHAT_KEY }; // FE-01：键统一走 core/store.js 命名空间（lingoleap:chats）
// C-03 老数据迁移：剔除曾被误归档的示例消息文本（旧版 index.html 的两条 data-dummy）
export const LEGACY_DUMMY_TEXTS = [
  'Hi there! Welcome to my café. What can I get you today?',
  "I'd like a cup of coffee with milk, please.",
];
export function loadChats() {
  try {
    const obj = JSON.parse(localStorage.getItem(CHAT_KEY) || '{}');
    let dirty = false;
    for (const k of Object.keys(obj)) {
      // C-03 之前的旧归档没过滤系统消息：迁移时清掉「本课目标 / Hint」这类提示
      const raw = obj[k] || [];
      const kept = raw.filter(m =>
        !LEGACY_DUMMY_TEXTS.includes((m.text || '').trim()) &&
        !/^(📖 本课目标：|👉 Hint:)/.test((m.text || '').trim()));
      // 修复：迁移后变空的归档键直接删除，不再留下「0 条消息 ·（无消息内容）」脏卡片
      if (!kept.length) { delete obj[k]; dirty = true; continue; }
      // BUG-06：旧归档缺 ts → 从 time 字符串补毫秒时间戳并落盘（排序统一口径）
      kept.forEach(m => { if (m && !m.ts && m.time) { m.ts = legacyTs(m); dirty = true; } });
      obj[k] = kept;
      if (kept.length !== raw.length) dirty = true;
    }
    if (dirty) saveChats(obj);
    return obj;
  }
  catch (_) { return {}; }
}
export function saveChats(obj) {
  localStorage.setItem(CHAT_KEY, JSON.stringify(obj));
}
export function chatKey() {
  const scene = (sceneChips.querySelector('.scene-chip.active') || {}).textContent || '';
  return scene; // 2026-12-29：角色概念移除，归档键 = 场景（旧键「persona::scene」仍能被历史页识别）
}
// 归档键解析：兼容旧「persona::scene」键（取场景段）与新「scene」键
export function keyScene(k) {
  return String(k).includes('::') ? String(k).split('::').slice(1).join('::') : String(k);
}
// ---------- FEAT-02（M3）：会话归档迁后端 data/chats.json ----------
// 会话统计：起点时间戳（首次发言时置位）+ 本会话纠错 + 本会话新词；归档 id = s_<startedAt>
export let sessionStartedAt = 0;
// ESM import 绑定只读：chat.js 不能直接写 sessionStartedAt，走这个 setter
export function setSessionStartedAt(ts) { sessionStartedAt = ts; }
export let sessionFixes = [];
export let sessionNewWords = [];
export let lastArchivedChatId = '';
// FIX-07（评审 ST-UX-10）：本会话真实轮次计数——结束会话按钮据此决定是否二次确认。
// ESM import 绑定是活值：session.js 里 import sessionRealRounds 读到的是最新计数。
export let sessionRealRounds = 0;
export function noteSessionRealRound() { sessionRealRounds += 1; }
// FIX-R6-05（草稿 v2）：恢复草稿时把轮数接回来——「结束会话」二次确认口径跨刷新正确
export function setSessionRealRounds(n) { sessionRealRounds = Math.max(0, Number(n) || 0); }
export const SESSION_STOPWORDS = new Set(['the', 'and', 'you', 'your', 'for', 'that', 'this', 'with', 'have', 'has', 'was', 'were', 'are', 'his', 'her', 'their', 'there', 'they', 'them', 'then', 'than', 'just', 'very', 'really', 'about', 'into', 'some', 'more', 'most', 'only', 'over', 'such', 'like', 'what', 'when', 'where', 'while', 'because', 'could', 'would', 'should', 'will', 'shall', 'might', 'can', 'cannot', 'does', 'did', 'done', 'been', 'being', 'want', 'need', 'think', 'know', 'sure', 'okay', 'ok', 'yes', 'yeah', 'no', 'not', 'nice', 'good', 'great', 'okay', 'please', 'actually', 'today', 'tomorrow', 'maybe', 'thing', 'things', 'time', 'way', 'going', 'come', 'coming', 'well', 'also', 'even', 'ever', 'never', 'always', 'here', 'how', 'why', 'who', 'let', 'lets', 'get', 'got', 'one', 'two', 'three', 'first', 'second', 'next', 'best', 'better', 'left', 'right', 'new', 'old', 'big', 'small', 'long', 'short', 'high', 'low', 'many', 'much', 'little', 'lot', 'really', 'okay', 'hello', 'hi', 'thanks', 'thank', 'sorry', 'bye']);
export function resetSessionTracking() {
  sessionStartedAt = 0;
  sessionFixes = [];
  sessionNewWords = [];
  sessionRealRounds = 0; // FIX-07：轮次随会话复位
}
// 旧 localStorage 归档一次性迁移到后端（成功后原 key 改名 .migrated，幂等）
export async function migrateChatsOnce() {
  try {
    if (!backendOnline) return;
    const flagKey = 'lingoleap-chats-migrated-v1';
    if (localStorage.getItem(flagKey)) return;
    const obj = loadChats();
    const keys = Object.keys(obj).filter(k => Array.isArray(obj[k]) && obj[k].length);
    if (!keys.length) {
      // FIX-R4-04（v0.7.12）：本地没有可迁移归档 → 也把旧键清走并置标记（否则每次启动都重复读一遍 loadChats）
      localStorage.removeItem(CHAT_KEY);
      localStorage.setItem(flagKey, '1');
      return;
    }
    const r = await fetch('/api/chats/migrate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chats: obj }),
      signal: AbortSignal.timeout(TIMEOUT.report),
    });
    const d = await r.json().catch(() => ({}));
    // FIX-R4-04：后端回 skipped（已有归档，不覆盖）也算迁移完成——旧键改名保留并置标记，
    // 不再每次启动都重复 POST /api/chats/migrate 赌一次
    if (r.ok && (d.ok || d.skipped)) {
      localStorage.setItem(CHAT_KEY + '.migrated', localStorage.getItem(CHAT_KEY) || '{}');
      localStorage.removeItem(CHAT_KEY);
      localStorage.setItem(flagKey, '1');
      if (d.ok && Number(d.migrated) > 0) toast(`📦 已把 ${d.migrated} 条旧会话归档迁移到服务端`, 'info');
    }
  } catch (_) { /* 迁移失败不阻塞：下次加载再试 */ }
}
// BUG-06：旧归档消息只有 time 字符串（"HH:mm" 或 "YYYY-MM-DD HH:mm"），
// 补成毫秒时间戳 ts —— renderHistory 统一按 ts 排序，跨天/跨月不再靠字符串比较碰运气
export function legacyTs(m) {
  const s = String((m && m.time) || '');
  if (!s) return 0;
  const dt = new Date(s); // "YYYY-MM-DD HH:mm(:ss)" 可被解析
  if (!isNaN(dt.getTime())) return dt.getTime();
  const hm = s.match(/^(\d{1,2}):(\d{2})/); // 纯 "HH:mm"：以当天日期为基准（旧数据一般在近几天内）
  if (hm) {
    const d = new Date();
    d.setHours(+hm[1], +hm[2], 0, 0);
    return d.getTime();
  }
  return 0;
}
export function restoreChat() {
  // FIX-R5-03（v0.7.12，评审 P0-3）：优先恢复「未结束会话的草稿」——旧版只在结束会话时才落盘，
  // 聊到一半刷新/关标签页/崩溃 → 对话全丢（3 轮只剩问候 1 条）
  let draft = null;
  try { draft = loadDraft(); } catch (_) { draft = null; }
  if (draft && draft.messages && draft.messages.length) {
    // FIX-R6-05（草稿 v2）：重放静音 + 不请求翻译；pending 建议交给 session.js 的
    // attachCorrectionPanel 重建可交互面板（与实时对话共用同一函数）
    const isV2 = Number(draft.v || 1) >= 2;
    const restoredPending = [];
    for (const m of draft.messages) {
      const node = replayArchivedMsg(m, isV2 ? { silent: true, noTrans: true } : {});
      if (isV2 && m.role === 'user' && m.sug) {
        if (m.sug.resolved === 'pending') restoredPending.push({ node, sug: m.sug });
        else if (m.sug.resolved === 'accepted' && node) {
          // 已采纳的建议：恢复静态徽章（不挂面板，不能再采纳）
          const ub = node.querySelector('.bubble');
          if (ub && !ub.querySelector('.correction')) ub.insertAdjacentHTML('beforeend',
            `<span class="correction" data-corr="1" title="上一会话已采纳的 AI 建议">✓ 已采纳 AI 建议</span>`);
        }
      }
      // v1 旧草稿：徽章文字曾被当 extra 存档 → 换成静态失效标签，不显示「点开确认」死文案
      if (!isV2 && m.role === 'user' && /^🤔\s*AI 建议/.test(String(m.extra || ''))) {
        const c = node && node.querySelector('.correction');
        if (c) c.textContent = '🤔 未保存的 AI 建议（已失效，无法确认）';
      }
    }
    sessionFixes.push(...(draft.fixes || []));
    sessionNewWords.push(...(draft.newWords || []));
    if (draft.startedAt) sessionStartedAt = draft.startedAt;
    if (draft.draftId) sessionDraftId = draft.draftId;
    if (isV2) setSessionRealRounds(Number(draft.realRounds || 0));
    if (restoredPending.length && typeof document !== 'undefined') {
      document.dispatchEvent(new CustomEvent('speakthread:draft-restored', { detail: { pending: restoredPending } }));
    }
    // FIX-R6-05：恢复提示走 setMicIdleHint——STT 预热/未安装提示不会把它覆盖掉
    setMicIdleHint(`已恢复未结束的对话（${draft.messages.length} 条）· 草稿自动保存`);
    return true;
  }
  const obj = loadChats();
  const msgs = obj[chatKey()] || [];
  if (msgs.length) {
    // 重放上次对话（含 AI 问候），并恢复 LLM 上下文
    // 归档消息里的 time 字段回放原始时间；noTrans 消息不触发翻译占位
    msgs.forEach(m => replayArchivedMsg(m));
    setMicIdleHint('已恢复上次对话（' + msgs.length + ' 条），点击麦克风继续。');
    return true;
  }
  return false;
}
// 回放一条归档/草稿消息（原 restoreChat 的 forEach 体，抽出供草稿与归档共用）
// FIX-R6-05：返回消息节点（草稿恢复要挂建议面板）；opts.silent/noTrans 控制重放行为
function replayArchivedMsg(m, opts = {}) {
  if (m.role === 'user') history.push({ role: 'user', content: m.text });
  else history.push({ role: 'assistant', content: m.text });
  // C-06：旧归档兼容清洗——「翻译中…」占位被当成正式翻译永久展示且不再请求。
  // 现在视为无翻译：extra 置空 → 走翻译占位重新请求 LLM 翻译。
  // demo 标记的演示回复：不翻译、不朗读（原样展示即可）。
  const extra = (m.extra && m.extra !== '翻译中…') ? m.extra : null;
  const div = addMsg(m.role === 'assistant' ? 'ai' : 'me', m.text, extra,
    { noTrans: !!opts.noTrans || !!m.noTrans || !!m.demo || !!extra, silent: !!opts.silent || !!m.silent || !!m.demo });
  // 回放时的时间戳（覆盖 addMsg 生成的当前时间）
  if (m.time && (div.querySelector('.msg-time'))) div.querySelector('.msg-time').textContent = m.time;
  return div;
}

// ---------- FIX-R5-03（v0.7.12）：会话草稿（进行中的对话自动保存，刷新/关页/崩溃不丢） ----------
// 键挂在 CHAT_KEY 命名空间下（lingoleap:<uid>:chats:draft）→ 多用户天然隔离；不进备份 v2（见 settings/data.js）
const DRAFT_KEY = CHAT_KEY + ':draft';
const DRAFT_TTL_MS = 7 * 864e5;
const DRAFT_MAX_MSGS = 200;
const DRAFT_MAX_CHARS = 180000;
export let sessionDraftId = '';
export function draftKey() { return DRAFT_KEY; }
export function clearDraft() { try { localStorage.removeItem(DRAFT_KEY); } catch (_) { /* 忽略 */ } }
export function loadDraft() {
  try {
    const d = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null');
    if (!d || !Array.isArray(d.messages) || !d.messages.length) return null;
    if (Date.now() - (d.savedAt || 0) > DRAFT_TTL_MS) { clearDraft(); return null; }
    return d;
  } catch (_) { return null; }
}
export function saveDraft(d) {
  try {
    let body = { ...d, savedAt: Date.now() };
    let s = JSON.stringify(body);
    if (s.length > DRAFT_MAX_CHARS || body.messages.length > DRAFT_MAX_MSGS) {
      body = { ...body, messages: body.messages.slice(-DRAFT_MAX_MSGS) };
      s = JSON.stringify(body);
    }
    localStorage.setItem(DRAFT_KEY, s);
    return true;
  } catch (_) { return false; }     // 配额满静默：绝不阻塞聊天
}
// 切场景时：先归档当前会话，再恢复该场景的历史
export function archiveCurrentSession() {
  // 逐条提取：正文 p、纠错/翻译气泡、时间戳，避免归档丢失信息
  // C-03：过滤示例消息（data-dummy）与系统消息（data-sys：本课目标/Hint），只归档真实对话
  const msgs = [...chatScroll.children]
    .filter(div => div.dataset.dummy !== 'true' && div.dataset.sys !== '1')
    .map(div => ({
      role: div.classList.contains('ai') ? 'assistant' : 'user',
      text: (div.querySelector('p') || {}).textContent || '',
      // FIX-R6-05（归档跟随草稿 v2 口径）：extra 只存翻译文本——徽章文字不再被当正文归档
      extra: (() => {
        const el = div.querySelector('.trans');
        const t = el ? el.textContent : null;
        return (!t || t === '翻译中…') ? null : t; // 未完成的翻译占位不归档
      })(),
      time: (div.querySelector('.msg-time') || {}).textContent || nowTime(),
      // 审查修复（中-4）：归档带完整时间戳 ms——renderHistory 按 ts 排序，
      // 只按 "HH:mm" 字符串排序跨天必然错序（昨天 23:00 排在今天 09:00 前面）
      ts: Number((div.querySelector('.msg-time') || {}).dataset?.ts) || undefined,
      // D-02：演示回复归档带 demo 标记（轮数统计 / 恢复展示用）
      demo: div.dataset.demo === '1' || undefined,
    }))
    .filter(m => m.text && m.text !== '…');
  // 「是否值得归档」：只剩 1 条问候语的面板不值得归档，不覆盖已有归档
  // FIX-R4-04（v0.7.12）：返回是否真的归档了——session.js 据此决定结束会话的 toast 文案
  // （没聊过 / 0 轮 → 「✨ 已开始新对话」，不再谎称「已归档到历史会话」）
  if (msgs.length === 1 && msgs[0].role === 'assistant' && msgs[0].text === greetFor(activeScene())) return false;
  if (msgs.length) {
    const obj = loadChats();
    obj[chatKey()] = msgs;
    saveChats(obj);
    // FEAT-02（M3）：同步归档到后端 data/chats.json（按 id upsert；失败静默，
    // localStorage 归档仍是兜底数据源）
    if (backendOnline && sessionStartedAt) {
      const payload = {
        id: 's_' + sessionStartedAt,
        persona: '', // 2026-12-29：角色概念移除，字段保留仅为兼容后端旧数据
        scene: activeScene(),
        startedAt: sessionStartedAt,
        endedAt: Date.now(),
        turns: msgs.filter(m => m.role === 'user').length,
        messages: msgs.map(m => ({
          role: m.role,
          text: m.text,
          extra: m.extra ? { text: m.extra } : null,
          time: m.time,
        })),
        fixes: dedupeFixes(sessionFixes).slice(0, 100), // FIX-R7-07：归档前稳定去重（草稿恢复场景兜底）
        newWords: sessionNewWords.slice(0, 50),
        report: null,
      };
      apiPost('/api/chats', payload, TIMEOUT.report, true).catch(() => {});
      lastArchivedChatId = payload.id; // 复盘弹窗用它调 /report（id 确定，不必等 POST 完成）
    }
    clearDraft();   // FIX-R5-03：已归档 → 清掉进行中草稿（否则下次进聊天页会恢复出「已结束」的对话）
    return true;
  }
  return false;
}

// 产品建议 2.2：左侧「角色/场景/偏好」面板折叠为窄栏（CSS .side-collapsed），点按钮展开/折叠
// ---- 评审BUG-01（P0-1，2026-12-29）：服务端归档精简列表（GET /api/chats 不含 messages）----
// 重构时丢失的定义在这里补回：renderHistory 曾在 227 行抛 ReferenceError，
// 导致其后全部按钮绑定不执行（整页交互瘫痪）
export let backendChats = [];
let backendChatsLoaded = false;
export async function refreshBackendChats() {
  if (!backendOnline) return false;
  try {
    const r = await fetch('/api/chats?limit=200', { signal: AbortSignal.timeout(TIMEOUT.reviews) });
    if (!r.ok) return false;
    const d = await r.json();
    backendChats = Array.isArray(d.chats) ? d.chats : [];
    backendChatsLoaded = true;
    return true;
  } catch (_) { return false; } // 失败静默：保留上次结果
}
export let historyList = null; // G-01：延迟获取（renderHistory 可能在本行解析前被调用，避免 TDZ）
// 评审BUG-10：本地归档卡片 ↔ 服务端归档 id 匹配（同场景且 startedAt 最接近本地
// 最后一条消息 ts 的那条）——复盘/查看/删除都按这个 id 走后端，不再按场景猜
function fillChatIds() {
  if (!backendChats.length || !historyList) return;
  const obj = loadChats();
  historyList.querySelectorAll('.history-card').forEach(card => {
    if (card.dataset.chatId) return;
    const key = decodeURIComponent(card.dataset.key);
    const scene = keyScene(key);
    const lastTs = Number(((obj[key] || []).slice(-1)[0] || {}).ts || 0);
    let best = null, bestDiff = Infinity;
    for (const c of backendChats) {
      if (c.scene !== scene) continue;
      const diff = Math.abs((c.startedAt || 0) - lastTs);
      if (diff < bestDiff) { best = c; bestDiff = diff; }
    }
    if (best) card.dataset.chatId = best.id;
  });
}
// 评审BUG-10：复盘弹窗——summary + strengths + tips 渲染成持久弹层（不再是 10 秒 notice）
// FIX-08：分层展示——📊 确定性实录（factSummary，旧归档回退 summary）永远先显示，
// 💡 LLM 建议单独一块；降级/空 tips 时明确提示"不影响上方实录"
function showReportModal(rep, scene) {
  const tips = (rep.tips || []).map(t => `<li>${esc(t)}</li>`).join('');
  const strengths = (rep.strengths || []).map(t => `<li>${esc(t)}</li>`).join('');
  const stamp = rep.generatedAt || rep.createdAt ? new Date(rep.generatedAt || rep.createdAt).toLocaleString() : '';
  const fact = esc(rep.factSummary || rep.summary || '');
  // FIX-R3-02：标题随 tipsSource 切换——模型失败时由本次纠错生成的「复习要点」不再冒充 AI 建议
  const isTpl = rep.tipsSource === 'template';
  const tipsHead = isTpl ? '💡 复习要点（来自本次纠错 · 模板生成）' : '💡 AI 建议（仅供参考）';
  const body = `<div class="report-modal">` +
    (fact ? `<p class="report-summary">📊 本次实录：${fact}</p>` : '') +
    (strengths ? `<h4>亮点</h4><ul class="help-list">${strengths}</ul>` : '') +
    (tips ? `<h4>${tipsHead}</h4><ul class="help-list">${tips}</ul>`
          : (rep.factSummary ? `<p class="score-note">本次没有可提炼的建议（不影响上方实录）</p>` : '')) +
    (stamp ? `<p class="score-note">生成时间：${esc(stamp)}</p>` : '') +
    `</div>`;
  openModal({ title: `📋 会话回顾 · ${scene}`, bodyHtml: body });
}
export function renderHistory() {
  if (!historyList) historyList = document.getElementById('history-list');
  const obj = loadChats();
  // 防御：即使 localStorage 里残留空数组归档键，也不渲染空卡片
  const keys = Object.keys(obj).filter(k => Array.isArray(obj[k]) && obj[k].length);
  if (!keys.length) {
    historyList.innerHTML = '<div class="empty-tip">暂无历史会话。结束一次会话后会自动归档到这里。</div>';
    return;
  }
  // P1-6：按最近时间排序——最后一条消息的时间戳大的排前面。
  // BUG-06：统一毫秒 ts 口径——loadChats 迁移已给旧归档补 ts；渲染时再兜底
  // legacyTs（防止迁移前渲染），不再回落 "HH:mm"/日期字符串比较（跨天/跨月不可靠）
  const sorted = keys.map(k => {
    const last = (obj[k] || []).slice(-1)[0] || {};
    return { k, msgs: obj[k], ts: last.ts || legacyTs(last) || 0, t: last.time || '' };
  }).sort((a, b) => (b.ts - a.ts) || b.t.localeCompare(a.t));
  historyList.innerHTML = sorted.map(({ k, msgs }) => {
    const scene = keyScene(k); // 2026-12-29：卡片按场景展示（旧 persona::scene 键取场景段）
    // FIX-R7-15（v0.7.14）：标题去前导 emoji（原整串输出 → 「☕ | ☕ 咖啡馆」重复图标）
    const sceneName = String(scene || '').replace(/^[^\p{L}\p{N}]+/u, '').trim() || '自由对话';
    const emoji = (String(scene || '').match(/^[^\p{L}\p{N}]+/) || ['💬'])[0].trim() || '💬';
    // 审查修复（XSS）：归档文本来自用户输入/LLM 回复，插入 innerHTML 前必须转义
    const preview = esc(msgs.slice(-2).map(m => m.text).join(' · '));
    const lastTime = esc(((msgs.slice(-1)[0] || {}).time || ''));
    return `<div class="history-card" data-key="${encodeURIComponent(k)}" data-last-time="${lastTime}">
      <div class="history-head">
        <span class="history-emoji">${esc(emoji)}</span>
        <div>
          <div class="history-title">${esc(sceneName)}</div>
          <div class="history-meta">${msgs.length} 条消息 · ${lastTime}</div>
        </div>
      </div>
      <p class="history-preview">${preview || '（无消息内容）'}</p>
      <div class="history-actions">
        <button class="btn btn-ghost btn-sm" data-action="resume">🔄 回到会话</button>
        <button class="btn btn-primary btn-sm" data-action="view">👀 查看完整对话</button>
        <!-- FEAT-02：对话导出（JSON / Markdown） -->
        <button class="btn btn-ghost btn-sm" data-action="export-json" title="导出为 JSON 文件">⬇️ JSON</button>
        <button class="btn btn-ghost btn-sm" data-action="export-md" title="导出为 Markdown 文件">⬇️ Markdown</button>
        <!-- FEAT-02（M3）：AI 复盘（后端 LLM，找同角色+场景的服务端归档） -->
        <button class="btn btn-ghost btn-sm" data-action="report" title="用 LLM 生成本会话复盘">🤖 复盘</button>
        <button class="btn btn-ghost btn-sm" data-action="delete">🗑️ 删除归档</button>
      </div>
    </div>`;
  }).join('');
  // 评审BUG-01：异步刷新挪到所有事件绑定之后——原先放在绑定前，
  // 一旦抛错（未定义函数）后面 querySelectorAll 绑定全部不执行
  historyList.querySelectorAll('[data-action="resume"]').forEach(btn =>
    btn.addEventListener('click', () => {
      const key = decodeURIComponent(btn.closest('.history-card').dataset.key);
      // P0-1：先在旧 chatKey() 下归档当前面板，再切换场景。
      // 原顺序（先切换再归档）时 chatKey() 已是目标场景，当前会话被写进目标
      // 归档 → 覆盖丢失用户想恢复的记录；且 greetFor(目标) 比对失效，旧问候也会覆盖。
      abortPendingReply();
      archiveCurrentSession();
      // 评审BUG-02：回到会话后当前面板将换新会话——复位统计起点，
      // 避免新会话沿用旧 startedAt 作归档 id 覆盖刚才归档的那条
      resetSessionTracking();
      // 回到聊天页并恢复该场景的会话
      goto('chat');
      const scene = keyScene(key);
      const chip = [...sceneChips.children].find(s => s.textContent === scene);
      if (chip) {
        sceneChips.querySelectorAll('.scene-chip').forEach(s => { s.classList.remove('active'); s.setAttribute('aria-pressed', 'false'); });
        chip.classList.add('active');
        chip.setAttribute('aria-pressed', 'true');
        syncPeerHeader(); // 聊天头部随场景同步
      }
      // 清面板并重置会话状态（归档已在切换前完成，见 P0-1）
      chatScroll.innerHTML = '';
      history.length = 0;
      resetReplyIdx();
      resetLessonPrompt();
      exitLessonMode(); // FIX-07：回到会话不属于课程练习，清课程态 + 收横幅/按钮
      restoreChat(); // P0-1：此时 chatKey() 已指向目标组合，读到的是未被污染的目标归档
    }));
  // FEAT-02（M3）：复盘——评审BUG-01/10：按归档 id 定位服务端记录；
  // 已有 report 直接渲染弹层（不重复调 LLM），新生成后同步更新缓存并弹层展示
  historyList.querySelectorAll('[data-action="report"]').forEach(btn =>
    btn.addEventListener('click', async () => {
      const card = btn.closest('.history-card');
      const key = decodeURIComponent(card.dataset.key);
      const scene = keyScene(key);
      // 服务端列表还没加载就先拉一次（离线失败 → 走下方提示）
      if (!backendChatsLoaded) await refreshBackendChats();
      fillChatIds();
      const id = card.dataset.chatId
        || (backendChats.find(c => c.scene === scene) || {}).id; // 过渡兜底：同场景最近归档
      if (!id) { setNotice('⚠️ 该会话尚未同步到服务端归档，请先结束一次会话再复盘'); return; }
      const rec = backendChats.find(c => c.id === id);
      // 评审BUG-10：复盘已存在 → 直接展示，不重复调 LLM
      if (rec && rec.report && rec.report.summary) { showReportModal(rec.report, scene); return; }
      const cfg = await llmConfig();
      btn.disabled = true; btn.textContent = '⏳ 生成中…';
      try {
        const r = await fetch(`/api/chats/${encodeURIComponent(id)}/report`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ endpoint: cfg.endpoint, backend: cfg.backend, model: cfg.model }),
          signal: AbortSignal.timeout(TIMEOUT.llm),
        });
        const d = await r.json().catch(() => ({}));
        if (d.report && d.report.summary) {
          if (rec) rec.report = d.report; // 缓存同步：下次直接展示
          showReportModal(d.report, scene);
        } else {
          setNotice(`⚠️ 复盘未生成${d.reason ? `：${d.reason}` : ''}`);
        }
      } catch (e) { setNotice('⚠️ 复盘生成失败'); }
      btn.disabled = false; btn.textContent = '🤖 复盘';
    }));
  // P1-6：删除加二次确认（confirm），查看完整对话弹层（逐条角色 + 时间 + 纠错/翻译）
  // 评审BUG-10：有服务端归档 id 时先 DELETE 后端，失败则不删本地并提示重试
  historyList.querySelectorAll('[data-action="delete"]').forEach(btn =>
    btn.addEventListener('click', async () => {
      const card = btn.closest('.history-card');
      const key = decodeURIComponent(card.dataset.key);
      const obj = loadChats();
      const scene = keyScene(key);
      if (!confirm(`确定删除这条归档吗？\n${scene}（${(obj[key] || []).length} 条消息）将永久消失。`)) return;
      const cid = card.dataset.chatId;
      if (cid && backendOnline) {
        btn.disabled = true; btn.textContent = '⏳ 删除中…';
        try {
          const r = await fetch(`/api/chats/${encodeURIComponent(cid)}`, {
            method: 'DELETE', signal: AbortSignal.timeout(TIMEOUT.reviews),
          });
          // 404 = 服务端已没有这条，视为成功继续删本地；其它失败不删本地
          if (!r.ok && r.status !== 404) throw new Error('server');
          backendChats = backendChats.filter(c => c.id !== cid);
        } catch (e) {
          btn.disabled = false; btn.textContent = '🗑️ 删除归档';
          setNotice('⚠️ 服务端删除失败，请重试（本地归档未删除）');
          return;
        }
        btn.disabled = false; btn.textContent = '🗑️ 删除归档';
      }
      delete obj[key];
      saveChats(obj);
      // 若当前聊天面板正显示这条归档，切场景时 archiveCurrentSession
      // 会把面板内容重新写回 obj[key]，刚删的归档立刻复活 —— 同步清掉面板
      if (chatKey() === key) {
        chatScroll.innerHTML = '';
        history.length = 0;
        resetReplyIdx();
        resetLessonPrompt();
        exitLessonMode(); // FIX-07：清课程态 + 收横幅/按钮
        addMsg('ai', greetFor(activeScene()), null, { silent: true }); // FIX：不朗读
      }
      renderHistory();
    }));
  // 评审BUG-10：查看完整对话优先 GET /api/chats/{id}（服务端为权威源），
  // 离线/失败再回退本地 localStorage 归档
  historyList.querySelectorAll('[data-action="view"]').forEach(btn =>
    btn.addEventListener('click', async () => {
      const card = btn.closest('.history-card');
      const key = decodeURIComponent(card.dataset.key);
      const obj = loadChats();
      let msgs = obj[key] || [];
      const cid = card.dataset.chatId;
      if (cid && backendOnline) {
        try {
          const r = await fetch(`/api/chats/${encodeURIComponent(cid)}`, {
            signal: AbortSignal.timeout(TIMEOUT.reviews),
          });
          if (r.ok) {
            const d = await r.json();
            const c = d.chat || {};
            // 服务端消息的 extra 可能是 {text} 包装或裸字符串，统一成字符串
            msgs = (c.messages || []).map(m => ({
              role: m.role, text: m.text || '',
              extra: (m.extra && (m.extra.text || m.extra)) || null,
              time: m.time || '',
            }));
          }
        } catch (_) { /* 回退本地归档 */ }
      }
      if (!msgs.length) { setNotice('⚠️ 这条归档里没有消息'); return; }
      // 审查修复（低-11）：先移除旧弹层——原实现每次点击都新建同名 id 叠层，
      // 不关闭再点一次会出现两个 #conv-overlay；样式抽到 style.css（.conv-*）
      document.querySelectorAll('#conv-overlay').forEach(el => el.remove());
      const overlay = document.createElement('div');
      overlay.id = 'conv-overlay';
      overlay.className = 'conv-overlay';
      overlay.innerHTML = `
        <div class="conv-head">
          <h2>完整对话回放</h2>
          <button class="btn btn-ghost btn-sm" id="conv-close">✕ 关闭</button>
        </div>
        <div id="conv-body" class="conv-body">
          ${msgs.map(m => {
            const role = m.role === 'assistant' ? 'AI' : '用户';
            const cls = m.role === 'assistant' ? 'ai' : 'me';
            const extra = esc(m.extra || ''); // 审查修复（XSS）：归档文本转义后再插入
            return `<div class="msg conv-msg ${cls}">
              <div class="bubble">
                <p>${esc(m.text)}</p>
                ${extra ? `<span class="${cls === 'me' ? 'correction' : 'trans'}">${extra}</span>` : ''}
              </div>
              <div class="msg-time conv-time">${esc(m.time || '')}</div>
            </div>`;
          }).join('')}
        </div>`;
      document.body.appendChild(overlay);
      document.getElementById('conv-close').addEventListener('click', () => overlay.remove());
      // 点击背景关闭弹层（不在内容区内时）
      overlay.addEventListener('click', e => {
        if (e.target === overlay) overlay.remove();
      });
    }));
  // FEAT-02：对话导出——JSON / Markdown 两种格式，Blob 下载
  historyList.querySelectorAll('[data-action="export-json"], [data-action="export-md"]').forEach(btn =>
    btn.addEventListener('click', () => {
      const key = decodeURIComponent(btn.closest('.history-card').dataset.key);
      const obj = loadChats();
      const msgs = obj[key] || [];
      if (!msgs.length) { setNotice('⚠️ 这条归档里没有消息'); return; }
      const scene = keyScene(key);
      const fmt = btn.dataset.action === 'export-json' ? 'json' : 'md';
      const content = fmt === 'json' ? buildArchiveJson(scene, msgs)
                                     : buildArchiveMd(scene, msgs);
      const ext = fmt === 'json' ? 'json' : 'md';
      const stamp = fmtLocalDate(new Date()).replace(/-/g, '');
      const fname = `lingoleap_${scene.replace(/\s+/g, '_')}_${stamp}.${ext}`;
      const blob = new Blob([content], { type: fmt === 'json' ? 'application/json' : 'text/markdown;charset=utf-8' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = fname;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 3000);
      setNotice(`✅ 已导出 ${fname}`);
    }));
  // 评审BUG-01：所有绑定完成后再异步拉服务端归档列表（复盘/查看/删除按 id 走后端）
  fillChatIds(); // 用已缓存的列表先填一轮
  if (backendOnline) refreshBackendChats().then(() => fillChatIds());
}
// FEAT-02：归档 → JSON（结构化，便于备份/分享）
export function buildArchiveJson(scene, msgs) {
  return JSON.stringify({
    scene,
    exportedAt: new Date().toISOString(),
    messageCount: msgs.length,
    messages: msgs.map(m => ({
      role: m.role, text: m.text, extra: m.extra || null,
      time: m.time || '', ts: m.ts || undefined, demo: !!m.demo,
    })),
  }, null, 2);
}
// FEAT-02：归档 → Markdown（人类可读，编辑器直接打开）
export function buildArchiveMd(scene, msgs) {
  const lines = [`# SpeakThread 对话归档：${scene}`, '',
    `> 导出时间：${fmtLocalDate(new Date())} · 共 ${msgs.length} 条消息`, ''];
  msgs.forEach(m => {
    const who = m.role === 'assistant' ? 'AI 对话伙伴' : '我（用户）';
    lines.push(`**${who}**${m.time ? `（${m.time}）` : ''}${m.demo ? '（演示回复）' : ''}`);
    lines.push('');
    lines.push(m.text);
    if (m.extra) {
      lines.push('');
      lines.push(m.role === 'user' ? `> 翻译：${m.extra}` : `> ${m.extra}`);
    }
    lines.push('');
  });
  return lines.join('\n');
}
document.getElementById('btn-history').addEventListener('click', () => {
  renderHistory();
  goto('history');
});

// ---------- P1-3 词汇卡：交互复习（翻卡 → 自评 → 不认识重排）----------
// 复习进度写 localStorage；一组词复习完成上报后端 progress

// ---------- F4（2026-12-30，docs/04 阶段 F4）：页面自注册进入钩子 ----------
// 内容 = main.js goto() 原 history 块逐字搬运（错误隔离口径不变）
export const pageHook = {
  id: 'history',
  enter() { try { renderHistory(); } catch (e) { console.error(e); } },
};