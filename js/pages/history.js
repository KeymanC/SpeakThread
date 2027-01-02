/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { TIMEOUT, apiPost } from './../core/api.js';
import { esc, nowTime, openModal, setNotice, toast } from './../core/dom.js';
import { CHAT_KEY } from './../core/store.js';
import { notifyStateWrite } from './../core/stateSync.js'; // R12（v0.7.24）：草稿写后防抖推服务端
import { goto } from './../main.js';
import { abortPendingReply, activeScene, addMsg, chatScroll, greetFor, history, resetLessonPrompt, sceneChips, syncPeerHeader, exitLessonMode } from '././chat.js';
import { llmConfig, resetReplyIdx } from './../services/llm.js';
import { dedupeFixes } from '././chat/fixbook.js'; // FIX-R7-07：归档前稳定去重（纯函数，无浏览器依赖）
import { migrateLocalChats, mergeHistories, upsertLocalChat, LOCAL_SCHEMA_V, reportTipsView } from './historyModel.js'; // R11-WP7：复盘三态判定纯函数 // R11-WP4：历史合并纯函数
import { backendOnline } from './../services/models.js';
import { fmtLocalDate } from './../services/progress.js';
import { setMicIdleHint } from './../services/stt.js'; // FIX-R6-05：恢复提示走 micIdleHint，不被 STT 状态提示覆盖

export { CHAT_KEY }; // FE-01：键统一走 core/store.js 命名空间（lingoleap:chats）
// C-03 老数据迁移：剔除曾被误归档的示例消息文本（旧版 index.html 的两条 data-dummy）
export const LEGACY_DUMMY_TEXTS = [
  'Hi there! Welcome to my café. What can I get you today?',
  "I'd like a cup of coffee with milk, please.",
];
// ---------- R11-WP4（评审 R11-P1-03）：服务端 chats.json 为唯一事实来源 ----------
// 本地存储 v2：{ v: 2, chats: { id: { id, scene, updatedAt, msgs, report? } } }
// 同场景多条会话按 id 区分、不再互相覆盖；旧格式 {场景名: msgs[]} 首次读取自动迁移。
// 键名不变（CHAT_KEY）——老用户数据不丢；服务端不可用时 v2 仍是完整兜底数据源。
export function loadChatsV2() {
  let raw = null;
  try { raw = JSON.parse(localStorage.getItem(CHAT_KEY) || 'null'); } catch (_) { raw = null; }
  if (!raw) return { v: LOCAL_SCHEMA_V, chats: {} };
  if (raw.v === LOCAL_SCHEMA_V && raw.chats) return raw;
  // 旧格式 → 清洗（C-03 示例消息/系统消息剔除、BUG-06 ts 补全、空归档丢弃）→ 迁移并立即回写（幂等）
  const cleaned = {};
  for (const [scene, msgs] of Object.entries(raw)) {
    if (!Array.isArray(msgs)) continue;
    const kept = msgs.filter(m =>
      !LEGACY_DUMMY_TEXTS.includes((m.text || '').trim()) &&
      !/^(📖 本课目标：|👉 Hint:)/.test((m.text || '').trim()));
    kept.forEach(m => { if (m && !m.ts && m.time) m.ts = legacyTs(m); });
    if (kept.length) cleaned[scene] = kept;
  }
  const v2 = migrateLocalChats(cleaned);
  saveChatsV2(v2);
  return v2;
}
export function saveChatsV2(v2) {
  localStorage.setItem(CHAT_KEY, JSON.stringify(v2));
}
// 兼容视图（外部/调试用）：{ 场景: 该场景最近一条归档的 msgs }——v2 内部不再按场景存
export function loadChats() {
  const v2 = loadChatsV2();
  const out = {};
  for (const c of Object.values(v2.chats || {})) {
    const scene = keyScene(c.scene);
    const cur = out[scene];
    if (!cur || (c.updatedAt || 0) > cur.updatedAt) out[scene] = { msgs: c.msgs || [], updatedAt: c.updatedAt || 0 };
  }
  const res = {};
  for (const [k, v] of Object.entries(out)) res[k] = v.msgs;
  return res;
}
// 当前场景最近一条带正文的本地归档（restoreChat 兜底口径 = 旧版 obj[chatKey()]）
function latestSceneArchive(scene) {
  const v2 = loadChatsV2();
  const target = keyScene(scene);
  let best = null;
  for (const c of Object.values(v2.chats || {})) {
    if (!c.msgs || !c.msgs.length) continue;
    if (keyScene(c.scene) !== target) continue;
    if (!best || (c.updatedAt || 0) > (best.updatedAt || 0)) best = c;
  }
  return best;
}
// 服务端单条详情懒加载（瘦身列表不含 messages；点开时才取）——失败静默返回 null
async function fetchServerMsgs(id) {
  if (!backendOnline || !id) return null;
  try {
    const r = await fetch(`/api/chats/${encodeURIComponent(id)}`, { signal: AbortSignal.timeout(TIMEOUT.reviews) });
    if (!r.ok) return null;
    const d = await r.json();
    const c = d.chat || {};
    // 服务端消息的 extra 可能是 {text} 包装或裸字符串，统一成字符串
    return (c.messages || []).map(m => ({
      role: m.role, text: m.text || '',
      extra: (m.extra && (m.extra.text || m.extra)) || null,
      time: m.time || '',
    }));
  } catch (_) { return null; }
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
// R11-WP4：本地存储已是 v2（服务端为源、本地仅缓存）时不再做「旧归档一次性迁移」——
// 直接置标记跳过，避免误删 v2 缓存键
export async function migrateChatsOnce() {
  try {
    if (!backendOnline) return;
    const flagKey = 'lingoleap-chats-migrated-v1';
    if (localStorage.getItem(flagKey)) return;
    let raw = null;
    try { raw = JSON.parse(localStorage.getItem(CHAT_KEY) || 'null'); } catch (_) { raw = null; }
    if (!raw || raw.v === LOCAL_SCHEMA_V) {
      // 无本地归档 or 已是 v2 → 置标记即可
      localStorage.setItem(flagKey, '1');
      return;
    }
    // 旧格式 {场景名: msgs[]}：清洗后 POST /api/chats/migrate（后端按场景 upsert）
    const obj = {};
    for (const [scene, msgs] of Object.entries(raw)) {
      if (!Array.isArray(msgs)) continue;
      const kept = msgs.filter(m =>
        !LEGACY_DUMMY_TEXTS.includes((m.text || '').trim()) &&
        !/^(📖 本课目标：|👉 Hint:)/.test((m.text || '').trim()));
      kept.forEach(m => { if (m && !m.ts && m.time) m.ts = legacyTs(m); });
      if (kept.length) obj[scene] = kept;
    }
    const keys = Object.keys(obj);
    if (!keys.length) {
      // FIX-R4-04（v0.7.12）：本地没有可迁移归档 → 也把旧键清走并置标记（否则每次启动都重复读一遍）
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
  // R11-WP4：恢复口径 = 当前场景最近一条带正文的归档（v2 存储；旧版 obj[chatKey()] 的等价物）
  const rec = latestSceneArchive(chatKey());
  const msgs = (rec && rec.msgs) || [];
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
    notifyStateWrite(); // R12（v0.7.24）：草稿入 /api/state 同步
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
    // R11-WP4：归档 id = s_<startedAt>（与服务端记录同 id，merge 时 source=both）；
    // 未置 startedAt 时兜底最后消息 ts/当前时间——同场景多次会话各占一条，不再互相覆盖
    const lastTs = Number((msgs[msgs.length - 1] || {}).ts) || 0;
    const id = 's_' + (sessionStartedAt || lastTs || Date.now());
    saveChatsV2(upsertLocalChat(loadChatsV2(), {
      id, scene: chatKey(), msgs, updatedAt: lastTs || Date.now(),
    }));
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
export async function refreshBackendChats() {
  if (!backendOnline) return false;
  try {
    const r = await fetch('/api/chats?limit=200', { signal: AbortSignal.timeout(TIMEOUT.reviews) });
    if (!r.ok) return false;
    const d = await r.json();
    backendChats = Array.isArray(d.chats) ? d.chats : [];
    return true;
  } catch (_) { return false; } // 失败静默：保留上次结果
}
export let historyList = null; // G-01：延迟获取（renderHistory 可能在本行解析前被调用，避免 TDZ）
export let localCacheCount = 0; // 渲染时统计：v2 缓存里的记录数（空态文案用）
// R11-WP4：卡片↔记录按 id 定位（data-chat-id），不再按场景猜
// 评审BUG-10：复盘弹窗——summary + strengths + tips 渲染成持久弹层（不再是 10 秒 notice）
// FIX-08：分层展示——📊 确定性实录（factSummary，旧归档回退 summary）永远先显示，
// 💡 LLM 建议单独一块；降级/空 tips 时明确提示"不影响上方实录"
// R11-WP7（评审 R11-P2-02）：三态标题 + 降级时「🔁 再生成一次」（force:true 重调后端）
function showReportModal(rep, scene, onRetry) {
  const tips = (rep.tips || []).map(t => `<li>${esc(t)}</li>`).join('');
  const strengths = (rep.strengths || []).map(t => `<li>${esc(t)}</li>`).join('');
  const stamp = rep.generatedAt || rep.createdAt ? new Date(rep.generatedAt || rep.createdAt).toLocaleString() : '';
  const fact = esc(rep.factSummary || rep.summary || '');
  // FIX-R3-02 + R11-WP7：标题随 tipsSource/degraded 三态切换（判定收敛到 historyModel.reportTipsView 纯函数）
  const { head: tipsHead, showRetry } = reportTipsView(rep);
  // 仅 showRetry（template+degraded）且有 onRetry 回调时显示重试按钮（文档 8.2.5）
  const retryBtn = (showRetry && typeof onRetry === 'function')
    ? '<button class="btn btn-ghost btn-sm report-retry-btn" id="report-retry-btn">🔁 再生成一次</button>'
    : '';
  const body = `<div class="report-modal">` +
    (fact ? `<p class="report-summary">📊 本次实录：${fact}</p>` : '') +
    (strengths ? `<h4>亮点</h4><ul class="help-list">${strengths}</ul>` : '') +
    (tips ? `<h4>${tipsHead}</h4><ul class="help-list">${tips}</ul>`
          : (rep.factSummary ? `<p class="score-note">本次没有可提炼的建议（不影响上方实录）</p>` : '')) +
    (stamp ? `<p class="score-note">生成时间：${esc(stamp)}</p>` : '') +
    (retryBtn ? `<p class="score-note">${retryBtn}</p>` : '') +
    `</div>`;
  openModal({ title: `📋 会话回顾 · ${scene}`, bodyHtml: body });
  // 重试按钮挂接：点击后带 force:true 重调后端，成功后用新 report 刷新弹窗
  const retryBtnEl = document.getElementById('report-retry-btn');
  if (retryBtnEl && typeof onRetry === 'function') {
    retryBtnEl.addEventListener('click', () => {
      retryBtnEl.disabled = true;
      retryBtnEl.textContent = '⏳ 重新生成中…';
      Promise.resolve(onRetry()).then(ok => {
        if (ok) { retryBtnEl.disabled = false; retryBtnEl.textContent = '🔁 再生成一次'; }
      });
    });
  }
}
export function renderHistory() {
  if (!historyList) historyList = document.getElementById('history-list');
  // R11-WP4：渲染数据源 = 服务端记录 ∪ 本地缓存（同 id 合并，服务端优先；离线时本地兜底）
  const cache = loadChatsV2();
  const map = new Map();
  for (const rec of Object.values(cache.chats || {})) map.set(rec.id, { ...rec, source: 'local' });
  for (const rec of backendChats) {
    const prev = map.get(rec.id);
    map.set(rec.id, { ...rec, msgs: prev && prev.msgs ? prev.msgs : undefined, source: prev ? 'both' : 'server' });
  }
  // 按 updatedAt 倒序（服务端 startedAt/endedAt 兜底）
  const recs = [...map.values()].sort((a, b) => recUpdatedAtMs(b) - recUpdatedAtMs(a));
  localCacheCount = Object.keys(cache.chats || {}).length;
  if (!recs.length) {
    historyList.innerHTML = '<div class="empty-tip">暂无历史会话。结束一次会话后会自动归档到这里。</div>';
    return;
  }
  // BUG-06：统一毫秒 ts 口径——卡片时间统一 fmtTime，不再用字符串比较
  historyList.innerHTML = recs.map(rec => {
    const scene = String(rec.scene || '').replace(/^[^\p{L}\p{N}]+/u, '').trim() || '自由对话';
    const emoji = (String(rec.scene || '').match(/^[^\p{L}\p{N}]+/) || ['💬'])[0].trim() || '💬';
    // 审查修复（XSS）：归档文本来自用户输入/LLM 回复，插入 innerHTML 前必须转义
    // R12（v0.7.24，审计 §3.24.3/F2）：仅服务端条目（无本地 msgs）用服务端摘要
    // preview/lastTime 兜底——历史卡片不再出现「（无消息内容）」
    const preview = esc(rec.msgs
      ? (rec.msgs || []).slice(-2).map(m => m.text).join(' · ')
      : (rec.preview || ''));
    const nMsgs = Number(rec.turns) || (rec.msgs || []).length || 0;
    const lastTime = rec.msgs && rec.msgs.length
      ? esc(((rec.msgs.slice(-1)[0] || {}).time || ''))
      : (rec.lastTime ? esc(String(rec.lastTime)) : fmtMsTime(recUpdatedAtMs(rec)));
    const synced = rec.source !== 'local'; // 服务端有这条 → 删除/复盘走后端
    return `<div class="history-card" data-chat-id="${esc(rec.id)}" data-synced="${synced ? '1' : '0'}" data-last-time="${lastTime}">
      <div class="history-head">
        <span class="history-emoji">${esc(emoji)}</span>
        <div>
          <div class="history-title">${esc(scene)}</div>
          <div class="history-meta">${nMsgs} 条消息 · ${lastTime}${synced ? '' : ' · 仅本地'}</div>
        </div>
      </div>
      <p class="history-preview">${preview || '（无消息内容）'}</p>
      <div class="history-actions">
        <button class="btn btn-ghost btn-sm" data-action="resume">🔄 回到会话</button>
        <button class="btn btn-primary btn-sm" data-action="view">👀 查看完整对话</button>
        <!-- FEAT-02：对话导出（JSON / Markdown） -->
        <button class="btn btn-ghost btn-sm" data-action="export-json" title="导出为 JSON 文件">⬇️ JSON</button>
        <button class="btn btn-ghost btn-sm" data-action="export-md" title="导出为 Markdown 文件">⬇️ Markdown</button>
        <!-- FEAT-02（M3）：AI 复盘（后端 LLM，按归档 id 走后端） -->
        <button class="btn btn-ghost btn-sm" data-action="report" title="用 LLM 生成本会话复盘">🤖 复盘</button>
        <button class="btn btn-ghost btn-sm" data-action="delete">🗑️ 删除归档</button>
      </div>
    </div>`;
  }).join('');
  // 评审BUG-01：事件委托绑在容器上（一次绑定，重渲染不重复挂）；
  // 所有按钮按 data-chat-id 定位记录，不再按场景猜
  bindHistoryEvents();
  // 评审BUG-01：异步刷新挪到所有事件绑定之后
  if (backendOnline) refreshBackendChats().then(() => renderHistory());
}
function recUpdatedAtMs(rec) {
  return Number(rec.updatedAt) || Number(rec.endedAt) || Number(rec.startedAt) || 0;
}
// 毫秒时间戳 → "HH:mm"（当天）/ "M/D HH:mm"（跨天）——R11-WP4 服务端记录无 time 字符串时的兜底
function fmtMsTime(ms) {
  if (!ms) return '';
  const d = new Date(ms);
  const today = new Date();
  const sameDay = d.getFullYear() === today.getFullYear() && d.getMonth() === today.getMonth() && d.getDate() === today.getDate();
  const hh = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  return sameDay ? hh : `${d.getMonth() + 1}/${d.getDate()} ${hh}`;
}
let historyEventsBound = false;
function bindHistoryEvents() {
  if (historyEventsBound || !historyList) return;
  historyEventsBound = true;
  const recOf = btn => {
    const card = btn.closest('.history-card');
    const id = card && card.dataset.chatId;
    if (!id) return null;
    // 服务端列表里找这条记录（msgs 可能只在本地缓存里）
    const srv = backendChats.find(c => c.id === id);
    const loc = v2Loc(id);
    return { id, rec: srv || loc, hasServer: !!srv, hasLocal: !!loc };
  };
  // v2 缓存里按 id 取记录（chats 是 {id: rec} 对象）
  function v2Loc(id) {
    const v2 = loadChatsV2();
    return (v2.chats && v2.chats[id]) || null;
  }
  // 🔄 回到会话：先在旧场景下归档当前面板，再切到目标记录的场景并回放
  historyList.addEventListener('click', e => {
    const btn = e.target.closest('[data-action="resume"]');
    if (!btn) return;
    const { id, rec } = recOf(btn);
    if (!rec) return;
    const scene = rec.scene;
    abortPendingReply();
    archiveCurrentSession();
    resetSessionTracking(); // 评审BUG-02：新会话不复用旧 startedAt 作归档 id
    goto('chat');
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
    // R11-WP4：回放这条归档（服务端为源；离线时本地缓存兜底）
    const msgs = normalizeArchiveMsgs(rec.msgs);
    if (msgs.length) {
      msgs.forEach(m => replayArchivedMsg(m));
      setMicIdleHint('已恢复上次对话（' + msgs.length + ' 条），点击麦克风继续。');
    } else {
      setNotice('⚠️ 这条归档里没有消息');
    }
  });
  // 🤖 复盘：按归档 id 走后端；已有 report 直接展示；离线/未同步 → 提示
  // R11-WP7：抽出 requestReport（带 force 参数），降级时弹窗内「再生成一次」复用
  const requestReport = async (id, scene, force) => {
    const cfg = await llmConfig();
    const r = await fetch(`/api/chats/${encodeURIComponent(id)}/report`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: cfg.endpoint, backend: cfg.backend, model: cfg.model,
                             ...(force ? { force: true } : {}) }),
      signal: AbortSignal.timeout(TIMEOUT.llm),
    });
    const d = await r.json().catch(() => ({}));
    if (d.report && d.report.summary) {
      const srv = backendChats.find(c => c.id === id);
      if (srv) srv.report = d.report; // 缓存同步：下次直接展示
      showReportModal(d.report, scene, force ? () => requestReport(id, scene, true) : undefined);
      return true;
    }
    setNotice(`⚠️ 复盘未生成${d.reason ? `：${d.reason}` : ''}`);
    return false;
  };
  historyList.addEventListener('click', async e => {
    const btn = e.target.closest('[data-action="report"]');
    if (!btn) return;
    const { id, rec, hasServer } = recOf(btn);
    if (!rec || !hasServer) { setNotice('⚠️ 该会话尚未同步到服务端归档，请先结束一次会话再复盘'); return; }
    const scene = rec.scene;
    // 评审BUG-10：复盘已存在 → 直接展示，不重复调 LLM
    // R11-WP7：已存在但降级（template+degraded）→ 仍直接展示，弹窗内给「再生成一次」入口
    if (rec.report && rec.report.summary) { showReportModal(rec.report, scene, () => requestReport(id, scene, true)); return; }
    btn.disabled = true; btn.textContent = '⏳ 生成中…';
    try { await requestReport(id, scene, false); }
    catch (e2) { setNotice('⚠️ 复盘生成失败'); }
    btn.disabled = false; btn.textContent = '🤖 复盘';
  });
  // 🗑️ 删除：服务端为源——有服务端记录先 DELETE 后端，成功后本地同步删；仅本地记录直接删缓存
  historyList.addEventListener('click', async e => {
    const btn = e.target.closest('[data-action="delete"]');
    if (!btn) return;
    const { id, rec, hasServer, hasLocal } = recOf(btn);
    if (!rec) return;
    const nMsgs = Number(rec.turns) || (rec.msgs || []).length || 0;
    if (!confirm(`确定删除这条归档吗？\n${rec.scene || '自由对话'}（${nMsgs} 条消息）将永久消失。`)) return;
    if (hasServer && backendOnline) {
      btn.disabled = true; btn.textContent = '⏳ 删除中…';
      try {
        const r = await fetch(`/api/chats/${encodeURIComponent(id)}`, {
          method: 'DELETE', signal: AbortSignal.timeout(TIMEOUT.reviews),
        });
        // 404 = 服务端已没有这条，视为成功继续删本地；其它失败不删
        if (!r.ok && r.status !== 404) throw new Error('server');
        backendChats = backendChats.filter(c => c.id !== id);
      } catch (e2) {
        btn.disabled = false; btn.textContent = '🗑️ 删除归档';
        setNotice('⚠️ 服务端删除失败，请重试（归档未删除）');
        return;
      }
      btn.disabled = false; btn.textContent = '🗑️ 删除归档';
    }
    if (hasLocal) {
      const v2 = loadChatsV2();
      if (v2.chats && v2.chats[id]) {
        const chats = { ...v2.chats };
        delete chats[id];
        saveChatsV2({ v: LOCAL_SCHEMA_V, chats });
      }
    }
    // 若当前聊天面板正显示这条归档，切场景时 archiveCurrentSession
    // 会把面板内容重新写回本地缓存，刚删的归档立刻复活 —— 同步清掉面板
    const key = `☕ ${rec.scene || '自由对话'}`;
    if (chatKey() === key) {
      chatScroll.innerHTML = '';
      history.length = 0;
      resetReplyIdx();
      resetLessonPrompt();
      exitLessonMode(); // FIX-07：清课程态 + 收横幅/按钮
      addMsg('ai', greetFor(activeScene()), null, { silent: true }); // FIX：不朗读
    }
    renderHistory();
  });
  // 👀 查看完整对话：服务端为源（GET /api/chats/{id}）；离线/失败回退本地缓存
  historyList.addEventListener('click', async e => {
    const btn = e.target.closest('[data-action="view"]');
    if (!btn) return;
    const { id, rec, hasServer } = recOf(btn);
    if (!rec) return;
    let msgs = normalizeArchiveMsgs(rec.msgs);
    if (hasServer && backendOnline) {
      try {
        const r = await fetch(`/api/chats/${encodeURIComponent(id)}`, {
          signal: AbortSignal.timeout(TIMEOUT.reviews),
        });
        if (r.ok) {
          const d = await r.json();
          const c = d.chat || {};
          msgs = normalizeArchiveMsgs(c.messages); // 服务端消息 extra 可能是 {text} 包装或裸字符串
        }
      } catch (_) { /* 回退本地缓存 */ }
    }
    if (!msgs.length) { setNotice('⚠️ 这条归档里没有消息'); return; }
    // 审查修复（低-11）：先移除旧弹层——原实现每次点击都新建同名 id 叠层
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
    overlay.addEventListener('click', e2 => {
      if (e2.target === overlay) overlay.remove();
    });
  });
  // ⬇️ 导出：JSON / Markdown 两种格式，Blob 下载（服务端为源取 msgs，离线用本地）
  historyList.addEventListener('click', e => {
    const btn = e.target.closest('[data-action="export-json"], [data-action="export-md"]');
    if (!btn) return;
    const { id, rec } = recOf(btn);
    if (!rec) return;
    const msgs = normalizeArchiveMsgs(rec.msgs);
    if (!msgs.length) { setNotice('⚠️ 这条归档里没有消息'); return; }
    const scene = rec.scene;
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
  });
}
// 服务端/本地两种消息形状统一成前端消息（R11-WP4）
function normalizeArchiveMsgs(list) {
  return (Array.isArray(list) ? list : []).map(m => ({
    role: m.role, text: m.text || '',
    extra: (m.extra && (m.extra.text || m.extra)) || null,
    time: m.time || '', ts: Number(m.ts) || undefined, demo: !!m.demo,
  }));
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