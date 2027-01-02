/* SpeakThread — js/core/stateSync.js（R12 v0.7.24，审计 §3.24.1/G1）：
 * 学习状态「服务端为源」同步层——不再把学习数据只放在浏览器 localStorage。
 *
 * 口径（与后端 backend/store.py STATE_FIELDS 一一对应）：
 * - 白名单字段：wordbook / favorites / streak / srsQueue / progressPending /
 *   draft / settings（settings = {voice, localAi} 两个设置子对象，其余设置不同步）；
 * - 写操作仍先写 localStorage（离线可用），再由 notifyStateWrite() 以 300ms
 *   防抖 POST /api/state {state, updatedAt}；失败进 'lingoleap:pending-state'
 *   队列（上限 20 条），window 'online' 事件恢复后按 updatedAt 顺序重放；
 * - 启动/登录（main.js 在 ensureAuthGate 之后）调 hydrateStateFromServer()：
 *   服务端有且 updatedAt 比本地新 → 覆盖本地白名单键；服务端为空且本地非空
 *   → 首次上传（老用户迁移）；冲突一律「updatedAt 新者胜」。
 *
 * 本模块只依赖 store.js 的键构造口（userStorageKey），不碰任何业务模块状态；
 * 页面模块在「写白名单键」之后调 notifyStateWrite() 即可触发同步。 */
import { userStorageKey, safeParse } from './store.js';

// 全局待同步队列（文档口径：'lingoleap:pending-state'，不带用户前缀——
// 登录态丢失时也不能丢队列；重放走 /api/state 由后端按 token 落盘）
export const PENDING_STATE_KEY = 'lingoleap:pending-state';
// 每用户「上次同步水位」：{updatedAt}，用于冲突判定（updatedAt 新者胜）
const SYNC_META_SUFFIX = 'state-sync';
const DEBOUNCE_MS = 300;
const QUEUE_MAX = 20;

// 白名单字段 → localStorage 键后缀（与后端 STATE_FIELDS 同序同名）
const FIELD_SUFFIX = {
  wordbook: 'wordbook',
  favorites: 'fav',
  streak: 'streak',
  srsQueue: 'srs-queue',
  progressPending: 'progress-pending',
  draft: 'chats:draft',
};

/** 收集本地白名单键为 state 对象（解析失败/不存在的键跳过）。 */
export function collectLocalState() {
  const state = {};
  for (const [field, suffix] of Object.entries(FIELD_SUFFIX)) {
    const raw = localStorage.getItem(userStorageKey(suffix));
    if (raw === null) continue;
    try {
      const v = JSON.parse(raw);
      if (v !== null) state[field] = v;
    } catch (_) { /* 坏值跳过该字段，不阻塞整体同步 */ }
  }
  // settings = {voice, localAi}（两个设置子对象；其余设置属外观/会话态，不同步）
  const settings = {};
  const voice = safeParse(userStorageKey('voice'), null);
  const localAi = safeParse(userStorageKey('local-ai'), null);
  if (voice && typeof voice === 'object') settings.voice = voice;
  if (localAi && typeof localAi === 'object') settings.localAi = localAi;
  if (Object.keys(settings).length) state.settings = settings;
  return state;
}

/** 把服务端 state 覆盖写回本地白名单键（hydrate 用）。 */
export function applyServerState(state) {
  if (!state || typeof state !== 'object') return;
  for (const [field, suffix] of Object.entries(FIELD_SUFFIX)) {
    if (!(field in state)) continue;
    localStorage.setItem(userStorageKey(suffix), JSON.stringify(state[field]));
  }
  const s = state.settings;
  if (s && typeof s === 'object') {
    if (s.voice && typeof s.voice === 'object') localStorage.setItem(userStorageKey('voice'), JSON.stringify(s.voice));
    if (s.localAi && typeof s.localAi === 'object') localStorage.setItem(userStorageKey('local-ai'), JSON.stringify(s.localAi));
  }
}

function syncMeta() { return safeParse(userStorageKey(SYNC_META_SUFFIX), { updatedAt: 0 }); }
function setSyncMeta(ms) { localStorage.setItem(userStorageKey(SYNC_META_SUFFIX), JSON.stringify({ updatedAt: Number(ms) || Date.now() })); }

let _timer = null;
let _flushing = false;

/** 写白名单键后调用：300ms 防抖把最新本地 state 推给服务端。
 *  失败（后端离线/超限）入 pending 队列，等 online 重放。 */
export function notifyStateWrite() {
  if (_timer !== null) clearTimeout(_timer);
  _timer = setTimeout(() => { _timer = null; flushState(); }, DEBOUNCE_MS);
}

/** 立即把本地白名单 state POST /api/state（防抖到时/手动 flush 共用）。 */
export async function flushState() {
  const state = collectLocalState();
  const updatedAt = Date.now();
  try {
    const r = await fetch('/api/state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ state, updatedAt }),
    });
    if (!r.ok) { enqueuePending(state, updatedAt); return false; }
    setSyncMeta(updatedAt);
    return true;
  } catch (_) { enqueuePending(state, updatedAt); return false; }
}

function enqueuePending(state, updatedAt) {
  const q = safeParse(PENDING_STATE_KEY, []);
  if (!Array.isArray(q)) q.length = 0;
  q.push({ state, updatedAt });
  // 超限只留最新 QUEUE_MAX 条（快照语义：旧条目被新快照覆盖，不丢最后一笔）
  const out = q.slice(-QUEUE_MAX);
  localStorage.setItem(PENDING_STATE_KEY, JSON.stringify(out));
}

/** 重放离线期间的 pending 快照（online 事件 / 启动时调用；按 updatedAt 升序）。 */
export async function replayPendingState() {
  const q = safeParse(PENDING_STATE_KEY, []);
  if (!Array.isArray(q) || !q.length) return 0;
  const sorted = q.slice().sort((a, b) => (a.updatedAt || 0) - (b.updatedAt || 0));
  const remain = [];
  for (const item of sorted) {
    try {
      const r = await fetch('/api/state', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(item),
      });
      if (!r.ok) { remain.push(item); break; } // 4xx（超限等）也停下，避免毒丸刷屏
      if (item.updatedAt > syncMeta().updatedAt) setSyncMeta(item.updatedAt);
    } catch (_) { remain.push(item); break; } // 离线：整队保留，等下次 online
  }
  localStorage.setItem(PENDING_STATE_KEY, JSON.stringify(remain));
  return sorted.length - remain.length;
}

/** 启动/登录后的 hydrate：服务端为源判定 + 首次上传迁移。返回做了哪件事。
 *  - 'applied'  ：服务端更新 → 覆盖本地白名单键
 *  - 'uploaded'：服务端空、本地非空 → 首次上传（老用户迁移）
 *  - 'none'     ：无事可做（两边一致/都空/本地更新） */
export async function hydrateStateFromServer() {
  let j;
  try {
    const r = await fetch('/api/state');
    if (!r.ok) return 'none';
    j = await r.json();
  } catch (_) { return 'none'; } // 后端离线：保持本地，什么都不动
  const srvUpdated = Number(j.updatedAt) || 0;
  const localUpdated = Number(syncMeta().updatedAt) || 0;
  if (j.state && typeof j.state === 'object' && srvUpdated > localUpdated) {
    applyServerState(j.state);
    setSyncMeta(srvUpdated);
    return 'applied';
  }
  if (!j.state) {
    // 服务端为空：本地非空 → 首次上传（迁移老用户）；本地也空 → 无事
    if (Object.keys(collectLocalState()).length) { await flushState(); return 'uploaded'; }
    return 'none';
  }
  setSyncMeta(Math.max(srvUpdated, localUpdated)); // 本地更新/持平：只记水位，不上传覆盖服务端
  return 'none';
}

// online 事件：网络恢复自动补传离线期间的快照（文档 §3.24.1 验收）
if (typeof window !== 'undefined' && window.addEventListener) {
  window.addEventListener('online', () => {
    replayPendingState().catch(() => {});
    hydrateStateFromServer().catch(() => {});
  });
}