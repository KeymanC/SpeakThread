/* SpeakThread — F2 拆分（2026-12-30）：数据管理组，从 js/pages/settings.js 原样搬运。
   职责：导出备份 / 导入恢复 / 清空数据 / 数据概览图表 / 用户管理（FIX-12、评审BUG-05、MU-4、F-05）。
   纯结构搬运：逻辑逐字等价；BACKUP_LOCAL_KEYS（备份 v2 前端白名单）随本模块走（方案 F2 约定）。
   公开面（BACKUP_LOCAL_KEYS/dataExport/importFileEl/btnImportEl/SCOPE_LABELS/
   renderUserMgr/renderDataChart/renderDataOverview）由 pages/settings.js 薄壳统一 re-export。 */
import { TIMEOUT } from '../../core/api.js';
import { WORDBOOK_KEY, FAV_KEY, CHAT_KEY, REVIEW_KEY, SRS_QUEUE_KEY, STREAK_KEY, STREAK_NOTE_KEY,
  PROGRESS_KEY, PENDING_KEY, VOICE_KEY, AI_KEY, APPEARANCE_KEY, USER_KEY, VISITED_KEY, NS,
  LISTEN_MODE_KEY, LISTEN_BEST_KEY, LISTEN_DONE_KEY, LISTEN_CATS_KEY } from '../../core/store.js';
import { getAuth, saveAuth, authUid, clearAuth, createUserAndLogin } from '../../core/auth.js'; // MU-4：用户管理 + 备份归属；v0.7.20（审计 F1）：共用创建链路
import { notifyStateWrite } from '../../core/stateSync.js'; // R12（v0.7.24）：恢复成功后刷新服务端 state
import { purgeLocalUser } from '../../core/store.js'; // FIX-04：删除用户后清本浏览器该用户命名空间
import { esc, openModal, toast } from '../../core/dom.js';
import { backendOnline } from '../models.js';
import { fmtLocalDate } from '../progress.js';
import { voiceSettings } from './voice.js'; // renderDataChart 读每日目标——只在函数体内延迟读取，ESM 循环 import 安全

// ---------- FIX-12（M3）数据管理：概览 / 导出备份 / 导入恢复 / 清空 ----------
// 整包走后端：GET /api/export（v1 结构 = progress+reviews+chats）；
// POST /api/restore（校验失败 422 BAD_BACKUP，恢复前后端自动留 pre-restore 备份）；
// POST /api/data/reset（confirm 必须为「清空」）。旧版 progress.json 单机导出已由整包备份取代。
//
// 评审BUG-05（P0-5，2026-12-29）：升级为备份 v2 ——
//   导出文件 = 后端 v1 整包 + schemaVersion:2 + frontend 段（下列白名单键的原始字符串）。
//   导入时先后端恢复 progress/reviews/chats，再回填 frontend 段到 localStorage（白名单外一律不写），最后刷新。
//   清空时后端成功后按 scope 清对应本地键，避免「后端已清、前端仍是旧数据」。
export const BACKUP_LOCAL_KEYS = [
  WORDBOOK_KEY, FAV_KEY, CHAT_KEY, REVIEW_KEY, SRS_QUEUE_KEY,
  STREAK_KEY, STREAK_NOTE_KEY, PROGRESS_KEY, PENDING_KEY,
  VOICE_KEY, AI_KEY, APPEARANCE_KEY, USER_KEY, VISITED_KEY, NS + 'meta',
  // MU-4：听读键已是用户命名空间键（store.js 常量），白名单跟着走
  LISTEN_MODE_KEY, LISTEN_BEST_KEY, LISTEN_DONE_KEY, LISTEN_CATS_KEY,
]; // 不含 dict-cache / 课程缓存（可再生，不必备份）；
// 也不含「进行中会话草稿」（CHAT_KEY + ':draft'，FIX-R5-03）：草稿是临时状态，不进备份；
// 导入恢复/清空「会话归档」时会主动删掉当前用户的草稿，避免旧草稿叠到新导入的数据上。

function collectFrontendBackup() {
  const out = {};
  for (const k of BACKUP_LOCAL_KEYS) {
    const v = localStorage.getItem(k);
    if (v !== null) out[k] = v;
  }
  return out;
}
// 生词本/收藏/设置三块的解析值（导出时填进后端 data 的占位字段，保持 v1 工具兼容）
function rawParsed(key) {
  const v = localStorage.getItem(key);
  if (v === null) return null;
  try { return JSON.parse(v); } catch (_) { return null; }
}

export async function dataExport() {
  if (!backendOnline) { toast('后端未连接，请先启动 start.bat 再导出。', 'error'); return; }
  try {
    const r = await fetch('/api/export', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(d.error || `导出失败（${r.status}）`); }
    const d = await r.json();
    const data = d.data || {};
    const filled = {
      ...data,
      wordbook: rawParsed(WORDBOOK_KEY) || [],
      favorites: rawParsed(FAV_KEY) || [],
      settings: {
        voice: rawParsed(VOICE_KEY), localAi: rawParsed(AI_KEY), appearance: rawParsed(APPEARANCE_KEY),
      },
    };
    const backup = { ...d, schemaVersion: 2, version: 2,
      // MU-4：备份归属——导入时后端校验 userId 与当前登录用户一致，不一致需前端确认 force 重发
      userId: authUid(), data: filled, frontend: collectFrontendBackup() };
    const blob = new Blob([JSON.stringify(backup, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `lingoleap-backup-${fmtLocalDate(new Date())}.json`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { a.remove(); URL.revokeObjectURL(url); }, 500);
    toast('✅ 已导出完整备份 v2（进度 + 复习 + 会话归档 + 生词本/收藏/设置）', 'success');
  } catch (e) { toast('⚠️ ' + e.message, 'error'); }
}
document.getElementById('btn-export').addEventListener('click', () => dataExport());

// 导入恢复：选文件 → 前端先验 JSON → POST /api/restore → 成功后刷新页面
export const importFileEl = document.getElementById('import-file');
export const btnImportEl = document.getElementById('btn-import');
if (btnImportEl && importFileEl) btnImportEl.addEventListener('click', () => importFileEl.click());
if (importFileEl) importFileEl.addEventListener('change', async () => {
  const f = importFileEl.files && importFileEl.files[0];
  if (!f) return;
  if (!backendOnline) { toast('后端未连接，无法导入。', 'error'); importFileEl.value = ''; return; }
  let payload = null;
  try { payload = JSON.parse(await f.text()); }
  catch (_) { toast('⚠️ 文件不是合法 JSON，请选择 SpeakThread 导出的备份文件。', 'error'); importFileEl.value = ''; return; }
  await doRestore(payload, false);
  importFileEl.value = '';
});

// MU-4：恢复请求统一出口——后端 422 BACKUP_USER_MISMATCH（备份 userId 与当前登录用户不一致）
// 时弹确认框，确认后带 force:true 重发；老 v1 备份无 userId 字段，后端不校验。
async function doRestore(payload, force) {
  try {
    const r = await fetch('/api/restore', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(force ? { ...payload, force: true } : payload),
      signal: AbortSignal.timeout(TIMEOUT.progress),
    });
    const d = await r.json().catch(() => ({}));
    if (r.ok && d.ok) {
      // 评审BUG-05：后端恢复成功后回填前端段（白名单键才写）；
      // v2 备份但明确没有 frontend 段 → 清掉备份键，避免「后端旧数据、前端新数据」混杂
      const fe = payload.frontend;
      if (fe && typeof fe === 'object' && !Array.isArray(fe)) {
        for (const [k, v] of Object.entries(fe)) {
          if (BACKUP_LOCAL_KEYS.includes(k) && typeof v === 'string') localStorage.setItem(k, v);
        }
      } else if (Number(payload.schemaVersion ?? payload.version) >= 2) {
        BACKUP_LOCAL_KEYS.forEach(k => localStorage.removeItem(k));
      }
      try { localStorage.removeItem(CHAT_KEY + ':draft'); } catch (_) {} // FIX-R5-03：导入后清掉进行中草稿
      // R12（v0.7.24，§3.24.1）：恢复成功后刷新服务端 state——把当前本地白名单键
      // 推上去（300ms 防抖，reload 前完成 POST），保证 state.json 与恢复结果一致。
      notifyStateWrite();
      toast('✅ 导入恢复完成，正在刷新页面…', 'success');
      setTimeout(() => location.reload(), 1200);
    } else if (r.status === 422 && d.code === 'BACKUP_USER_MISMATCH' && !force) {
      openModal({
        title: '⚠️ 备份属于其他用户',
        bodyHtml: `这份备份属于用户 <b>${esc(String(payload.userId))}</b>，你当前登录的是 <b>${esc(authUid())}</b>。<br>`
          + '继续导入会用备份内容覆盖你当前的数据（导入前后端都会自动留备份）。',
        okText: '继续导入',
        onConfirm: () => { doRestore(payload, true); return true; },
      });
    } else {
      toast('⚠️ ' + (d.error || `导入失败（${r.status}）`), 'error');
    }
  } catch (e) { toast('⚠️ ' + e.message, 'error'); }
}

// 清空数据：弹窗要求输入「清空」两个字才执行（后端也会再校验 confirm）
// FIX-20：「清空全部」= 全部学习数据（进度+复习+归档+错题本+自定义场景+生词本/收藏/听读），
// 不再连坐外观/语音/AI 配置/昵称——那些走独立的「重置应用设置」按钮（下方）
export const SCOPE_LABELS = { all: '全部学习数据', progress: '学习进度', reviews: '复习记录',
  chats: '会话归档', mistakes: '错题本', custom: '自定义场景' };
// 评审BUG-05：清空范围 → 需同时清除的 localStorage 键（后端清成功后才清）
// FIX-20：all 只清学习数据键；VOICE/AI/APPEARANCE/USER/VISITED 是应用设置与登录态，
// 不该被「清空学习数据」连坐（旧实现用 BACKUP_LOCAL_KEYS 全清，外观和 AI 端点配置被重置）
const RESET_LOCAL_KEYS = {
  all: [PROGRESS_KEY, PENDING_KEY, STREAK_KEY, STREAK_NOTE_KEY,
    LISTEN_MODE_KEY, LISTEN_BEST_KEY, LISTEN_DONE_KEY, LISTEN_CATS_KEY,
    REVIEW_KEY, SRS_QUEUE_KEY, CHAT_KEY, WORDBOOK_KEY, FAV_KEY],
  progress: [PROGRESS_KEY, PENDING_KEY, STREAK_KEY, STREAK_NOTE_KEY,
    LISTEN_BEST_KEY, LISTEN_DONE_KEY, LISTEN_CATS_KEY], // MU-4：命名空间键
  reviews: [REVIEW_KEY, SRS_QUEUE_KEY],
  chats: [CHAT_KEY],
  mistakes: [], // 错题本纯后端存储（/api/mistakes），无本地键
  custom: [],   // 自定义场景纯后端存储（/api/custom/scene），无本地键
};
function clearLocalForScope(scope) {
  (RESET_LOCAL_KEYS[scope] || []).forEach(k => localStorage.removeItem(k));
  // FIX-R5-03：清「全部学习数据」或「会话归档」时，进行中会话草稿一并清掉
  if (scope === 'all' || scope === 'chats') { try { localStorage.removeItem(CHAT_KEY + ':draft'); } catch (_) {} }
}
// 评审修复（2026-12-30）：数据页清空按钮原 id 与模型服务页「恢复默认设置」重复（同为 btn-reset），
// getElementById 只命中第一个 → 清空监听挂错按钮、清空功能失效。改为专属 id btn-data-clear。
document.getElementById('btn-data-clear').addEventListener('click', () => {
  const scope = (document.getElementById('reset-scope') || {}).value || 'all';
  openModal({
    title: '🧹 清空数据',
    // 评审修复（2026-12-30）：原弹窗没有输入框——openModal 只在有 input 时才取值，
    // v 永远是 null，确认校验永远不通过，清空功能完全失效。现补上确认输入框。
    bodyHtml: `清空范围：<b>${esc(SCOPE_LABELS[scope] || scope)}</b>。<br>请输入「清空」两个字确认（清空前后端会自动留备份）。`
      + `<input class="text-input" id="clear-confirm" placeholder="输入：清空" maxlength="10">`,
    okText: '清空',
    invalidMsg: '请输入「清空」两个字',
    // 修复（BUG-data1·竞态）：原实现 fire-and-forget——onConfirm 立即返回 true，
    // 弹窗当场关闭；后端 /api/data/reset 还在途时用户可再次操作/页面被刷新，
    // reload 先于 clearLocalForScope 执行 → 后端已清、本地键残留，新旧数据混杂。
    // 改为 async：等后端成功 → 清本地键 → 再 reload；失败保持弹窗可重试。
    onConfirm: async v => {
      if (String(v || '').trim() !== '清空') return false;
      if (!backendOnline) { toast('后端未连接，无法清空。', 'error'); return false; }
      try {
        const r = await fetch('/api/data/reset', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ confirm: '清空', scope }),
          signal: AbortSignal.timeout(TIMEOUT.progress),
        });
        const d = await r.json().catch(() => ({}));
        if (r.ok && d.ok) {
          clearLocalForScope(scope); // 评审BUG-05：按范围清对应本地键，前后端口径一致
          toast(`✅ 已清空（${SCOPE_LABELS[scope] || scope}），正在刷新页面…`, 'success');
          setTimeout(() => location.reload(), 1200);
          return true;
        }
        toast('⚠️ ' + (d.error || `清空失败（${r.status}）`), 'error');
        return false; // 后端拒绝 → 弹窗保持打开，用户可重试
      } catch (e) { toast('⚠️ ' + e.message, 'error'); return false; }
    },
  });
});

// FIX-20：「重置应用设置」——与「清空学习数据」拆开的第二个动作：只清本机应用设置
//（语音 / AI 端点 / 外观主题），不动任何学习数据；纯前端操作，后端不参与
document.getElementById('btn-app-reset').addEventListener('click', () => {
  openModal({
    title: '⚙️ 重置应用设置',
    bodyHtml: '将重置为默认：<b>语音设置</b>、<b>AI 端点配置</b>、<b>外观主题</b>。<br>'
      + '学习数据（进度 / 复习 / 归档 / 错题本 / 自定义场景 / 生词本 / 收藏）不受影响。'
      + '<input class="text-input" id="app-reset-confirm" placeholder="输入：重置" maxlength="10">',
    okText: '重置',
    invalidMsg: '请输入「重置」两个字',
    onConfirm: v => {
      if (String(v || '').trim() !== '重置') return false;
      [VOICE_KEY, AI_KEY, APPEARANCE_KEY].forEach(k => localStorage.removeItem(k));
      toast('✅ 应用设置已重置，正在刷新页面…', 'success');
      setTimeout(() => location.reload(), 1200);
      return true;
    },
  });
});

// ---------- MU-4（2026-12-29 多用户隔离）：设置页「用户管理」 ----------
// 当前用户 chip + 用户列表（切换/删除）+ 新建用户；后端离线时显示提示不报错。
export async function renderUserMgr() {
  const st = document.getElementById('user-mgr-status');
  const list = document.getElementById('user-mgr-list');
  if (!st || !list) return;
  if (!backendOnline) {
    st.innerHTML = '<span class="chip warn">⚠️ 后端未连接，用户列表不可用（单机降级模式）</span>';
    list.innerHTML = '';
    return;
  }
  st.innerHTML = '<span class="chip">⬇ 读取中…</span>';
  let users = [];
  try {
    const r = await fetch('/api/users', { signal: AbortSignal.timeout(TIMEOUT.health) });
    if (r.ok) users = (await r.json()).users || [];
  } catch (_) { /* 读取失败 → 空列表 */ }
  const a = getAuth();
  const cur = a ? users.find(u => u.id === a.id) : null;
  const chips = [`✅ 当前用户：${esc(a ? (a.name || a.id) : '未登录')}`];
  if (a && cur) chips.push(`🆔 ${esc(cur.id)}`);
  chips.push(`👥 共 ${users.length} 个用户`);
  st.innerHTML = chips.map(c => `<span class="chip">${c}</span>`).join('');
  const rows = users.map(u => {
    const isCur = a && u.id === a.id;
    const nm = esc(u.name || u.id);
    const tag = u.isDefault ? ' <span class="chip">默认</span>' : '';
    const sub = esc(u.createdAt || '') + (isCur ? ' · 当前登录' : '');
    // FIX-R9-WP9#4（v0.7.16）：默认用户不渲染删除按钮——后端拒绝删除默认用户
    // （u_default 是旧数据归属，删了会丢数据），界面不提供做不到的操作
    const btns = isCur
      ? `<button class="btn btn-ghost btn-sm" data-act="logout" data-uid="${esc(u.id)}" data-name="${nm}">🔁 切换用户</button>`
      : `<button class="btn btn-ghost btn-sm" data-act="switch" data-uid="${esc(u.id)}" data-name="${nm}">切换</button>`
        + (u.isDefault ? '' : `<button class="btn btn-ghost btn-sm" data-act="delete" data-uid="${esc(u.id)}" data-name="${nm}">🗑️ 删除</button>`);
    return `<div class="set-row"><div><div class="set-name">${nm}${tag}</div><div class="set-sub">${sub}</div></div>${btns}</div>`;
  }).join('');
  list.innerHTML = rows || '<div class="empty-tip">还没有用户。</div>';
}
// 用户管理操作（事件委托——列表每次渲染重建，绑定在容器上）
const umgrList = document.getElementById('user-mgr-list');
if (umgrList) umgrList.addEventListener('click', e => {
  const btn = e.target.closest('button[data-act]');
  if (!btn) return;
  const uid = btn.dataset.uid, nm = btn.dataset.name;
  const act = btn.dataset.act;
  if (act === 'logout') {
    // 切换用户 = 清登录态 + 重载（登录门遮罩会列出所有用户供选择）
    openModal({
      title: '🔁 切换用户',
      bodyHtml: '退出当前登录，重新选择用户。<br>切换后页面会重新加载，显示新用户的独立数据。',
      okText: '切换',
      onConfirm: () => { clearAuth(); location.reload(); return true; },
    });
    return;
  }
  if (act === 'switch') {
    openModal({
      title: '🔁 切换用户',
      bodyHtml: `切换到用户 <b>${esc(nm)}</b>？<br>页面会重新加载，之后所有操作都在该用户的数据上进行。`,
      okText: '切换',
      onConfirm: async () => {
        try {
          const r = await fetch('/api/login', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ userId: uid }), signal: AbortSignal.timeout(TIMEOUT.health),
          });
          const d = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(d.error || `登录失败（${r.status}）`);
          saveAuth({ id: d.userId, name: d.name || d.userId, token: d.token });
          location.reload();
        } catch (err) { toast('⚠️ ' + err.message, 'error'); }
        return true;
      },
    });
    return;
  }
  if (act === 'delete') {
    openModal({
      title: '🗑️ 删除用户',
      // 同清空弹窗的修复（2026-12-30）：原弹窗没有输入框 → 永远无法确认，现补上
      bodyHtml: `将删除用户 <b>${esc(nm)}</b>（${esc(uid)}）及其全部学习数据，无法恢复。<br>请输入用户名「${esc(nm)}」确认。`
        + `<input class="text-input" id="del-user-confirm" placeholder="输入用户名：${esc(nm)}" maxlength="20">`,
      okText: '删除用户',
      invalidMsg: `请输入用户名「${nm}」确认`,
      onConfirm: v => {
        if (String(v || '').trim() !== nm) return false;
        // FIX-09：删除他人须带 confirmName（后端强校验，与目标原始 name 完全一致）
        fetch(`/api/users/${encodeURIComponent(uid)}`, {
          method: 'DELETE',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ confirmName: nm }),
          signal: AbortSignal.timeout(TIMEOUT.health),
        }).then(async r => {
          const d = await r.json().catch(() => ({}));
          if (r.ok && d.ok) {
            // FIX-04：本浏览器该用户的命名空间键一并清掉（其他设备/浏览器需各自清理）
            try { purgeLocalUser(uid); } catch (_) {}
            toast(`✅ 已删除用户 ${nm}`, 'success'); renderUserMgr();
          }
          else toast('⚠️ ' + (d.error || `删除失败（${r.status}）`), 'error');
        }).catch(e => toast('⚠️ ' + e.message, 'error'));
        return true;
      },
    });
  }
});
// 新建用户：创建成功后直接存登录态并重载（与登录门同一口径）
const btnUserCreate = document.getElementById('btn-user-create');
if (btnUserCreate) btnUserCreate.addEventListener('click', async () => {
  const name = (document.getElementById('user-mgr-name') || {}).value?.trim();
  if (!name) { toast('请输入用户名（1~20 字）', 'error'); return; }
  if (!backendOnline) { toast('后端未连接，无法新建用户。', 'error'); return; }
  try {
    // v0.7.20（审计 F1）：走 auth.js 共用 createUserAndLogin（与首页切换弹窗同一实现）
    const d = await createUserAndLogin(name);
    toast(`✅ 已创建并登录用户 ${d.name}，正在刷新页面…`, 'success');
    setTimeout(() => location.reload(), 1200);
  } catch (e) { toast('⚠️ ' + e.message, 'error'); }
});

// F-05（Sprint 1）：数据概览图表——近 14 天学习时长柱状图（纯 CSS，不引图表库）
// 目标线取「每日学习目标」（GOAL_VALS 与 #set-goal 选项顺序一致）；达标柱用绿色。
const GOAL_VALS = [10, 25, 45];
export function renderDataChart(history) {
  const el = document.getElementById('data-chart');
  if (!el) return;
  el.hidden = false;
  if (!history || !Object.keys(history).length) {
    el.innerHTML = '<div class="empty-tip">还没有学习记录——学习几天后这里会自动出现近 14 天的时长柱状图 🌱</div>';
    return;
  }
  const goal = GOAL_VALS[voiceSettings.goal] ?? 25;
  const days = [];
  const now = new Date();
  for (let i = 13; i >= 0; i--) {
    const d = new Date(now); d.setDate(now.getDate() - i);
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    const h = history[key];
    days.push({ key, label: `${d.getMonth() + 1}/${d.getDate()}`, mins: h ? (h.mins || 0) : 0, rounds: h ? (h.rounds || 0) : 0 });
  }
  const max = Math.max(goal, ...days.map(d => d.mins), 5);
  const bars = days.map(d => {
    const hPct = Math.max(2, Math.round((d.mins / max) * 100));
    const cls = d.mins >= goal ? 'met' : (d.mins ? '' : 'zero');
    const tip = `${d.key} · 学习 ${d.mins} 分钟 · 对话 ${d.rounds} 轮`;
    return `<div class="chart-bar ${cls}" style="height:${hPct}%" title="${esc(tip)}"></div>`;
  }).join('');
  const labels = days.map(d => `<span>${d.label}</span>`).join('');
  const goalPct = Math.min(100, Math.round((goal / max) * 100));
  el.innerHTML = `<div class="chart-wrap" role="img" aria-label="近 14 天每日学习时长柱状图，每日目标 ${goal} 分钟">
    <div class="chart-bars">${bars}<div class="chart-goal" style="bottom:${goalPct}%"><span>目标 ${goal} 分钟</span></div></div>
    <div class="chart-labels">${labels}</div>
    <div class="chart-hint">每天学习时长 · 绿色柱 = 达到当日目标 · 悬停柱可看分钟/轮次</div>
  </div>`;
}

// 数据概览：今日分钟 / 打卡记录天数 / 复习表词数 / 归档会话数（进设置页或点刷新时拉）
export async function renderDataOverview() {
  const el = document.getElementById('data-stats');
  if (!el) return;
  if (!backendOnline) { el.innerHTML = '<span class="chip warn">⚠️ 后端未连接，概览不可用</span>'; return; }
  el.innerHTML = '<span class="chip">⬇ 读取中…</span>';
  const chips = [];
  let history = null;
  try {
    const rp = await fetch('/api/progress', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (rp.ok) {
      const j = await rp.json();
      const prog = j.progress || {};
      const day = prog.day || {};
      history = prog.history || null;
      const histDays = Object.keys(prog.history || {}).length;
      chips.push(`🕒 今日 ${day.mins || 0} 分钟`);
      chips.push(`📅 打卡记录 ${histDays} 天`);
      const st = (day.streak || {}).count;
      if (typeof st === 'number') chips.push(`🔥 连续 ${st} 天`);
    }
  } catch (_) { chips.push('⚠️ 进度读取失败'); }
  try {
    const rr = await fetch('/api/reviews', { signal: AbortSignal.timeout(TIMEOUT.reviews) });
    if (rr.ok) { const d = await rr.json(); chips.push(`🔁 复习表 ${Object.keys(d.reviews || {}).length} 词`); }
  } catch (_) { chips.push('⚠️ 复习表读取失败'); }
  try {
    const rc = await fetch('/api/chats?limit=1', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (rc.ok) { const d = await rc.json(); chips.push(`💬 会话归档 ${d.total || 0} 条`); }
  } catch (_) { chips.push('⚠️ 归档读取失败'); }
  // FIX-20：概览补齐「清空全部」实际会清的两类——错题本 / 自定义场景
  try {
    const rm = await fetch('/api/mistakes', { signal: AbortSignal.timeout(TIMEOUT.reviews) });
    if (rm.ok) { const d = await rm.json(); chips.push(`📝 错题本 ${d.total || 0} 条`); }
  } catch (_) { chips.push('⚠️ 错题本读取失败'); }
  try {
    const rx = await fetch('/api/custom/scene', { signal: AbortSignal.timeout(TIMEOUT.health) });
    if (rx.ok) { const d = await rx.json(); chips.push(`🎭 自定义场景 ${(d.items || []).length} 个`); }
  } catch (_) { chips.push('⚠️ 自定义场景读取失败'); }
  // FEAT-R3-04：纠错反馈条数（随整包导出一起带出，字段 grammarFeedback）
  try {
    const ex = await fetch('/api/export', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (ex.ok) {
      const d = await ex.json();
      const gf = (d.data && d.data.grammarFeedback) || [];
      // FEAT-R5-02（v0.7.12）：纠错反馈分三类——采纳 accept / 忽略 reject / 有错 bad（旧数据 verdict=issue 归「有错」）
      const nAccept = gf.filter(x => x && x.verdict === 'accept').length;
      const nReject = gf.filter(x => x && x.verdict === 'reject').length;
      const nBad = gf.length - nAccept - nReject;
      chips.push(`纠错反馈 ${gf.length} 条（采纳 ${nAccept} / 忽略 ${nReject} / 有错 ${nBad}）`);
    }
  } catch (_) { /* 反馈统计失败不影响其它概览 */ }
  // FEAT-R7-03（v0.7.14）：最常出错 Top3（stats.topErrors 为空则整块不渲染）
  let topHtml = '';
  try {
    const rs = await fetch('/api/stats?range=14', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (rs.ok) {
      const st = await rs.json();
      const top = (st.topErrors || []).slice(0, 3);
      if (top.length) {
        topHtml += `<div class="data-top-errors"><div class="dte-title">🔁 最常出错 Top${top.length}</div>` +
          top.map(t => `<div class="dte-row"><span class="dte-b">${esc(t.before)}</span> → <span class="dte-a">${esc(t.after)}</span><span class="dte-n">×${t.count}</span></div>`).join('') + `</div>`;
      }
      // FIX-R7-09：stats 口径卡（新字段存在才显示，旧后端忽略）
      const tt = st.totals || {};
      if (tt.dictationRounds || tt.wordsNew || tt.wordsReviewed || tt.vocabRounds) {
        topHtml += `<div class="data-top-errors"><div class="dte-title">📊 近 14 天口径</div>` +
          `<div class="dte-row"><span class="chip">✍️ 听写 ${tt.dictationRounds || 0} 句</span><span class="chip">🆕 新学 ${tt.wordsNew || 0} 词</span><span class="chip">🔁 复习 ${tt.wordsReviewed || 0} 词</span><span class="chip">📚 背词 ${tt.vocabRounds || 0} 轮</span></div></div>`;
      }
    }
  } catch (_) { /* 统计读取失败不影响其它概览 */ }
  // 评审BUG-05：本地口径一并展示（生词本词条 / 课程收藏 / 听读掌握句数 ≥85 分）
  const wb = rawParsed(WORDBOOK_KEY);
  if (wb && Array.isArray(wb.items)) chips.push(`📖 生词本 ${wb.items.length} 词`);
  const fav = rawParsed(FAV_KEY);
  if (Array.isArray(fav)) chips.push(`⭐ 收藏课程 ${fav.length} 个`);
  const best = rawParsed(LISTEN_BEST_KEY); // MU-4：命名空间键（原扁平字面量已弃用）
  if (best && typeof best === 'object') {
    const mastered = Object.values(best).filter(s => Number(s) >= 85).length;
    chips.push(`🎧 听读掌握 ${mastered} 句`);
  }
  el.innerHTML = chips.map(c => `<span class="chip">${esc(c)}</span>`).join('') + topHtml;
  renderDataChart(history); // F-05：图表随概览一起刷新（读取失败时 history=null → 引导文案）
}
document.getElementById('btn-data-refresh').addEventListener('click', () => renderDataOverview());
