/* SpeakThread — core/auth.js（MU-3，2026-12-29 多用户隔离，见 docs/03-多用户数据隔离方案.md）。
 *
 * 职责：
 *  1) 登录态读写——全局键 'lingoleap:user'（不带用户命名空间，先于 store.js 求值）：
 *     { id, name, token }；后端 data/users/users.json 注册表发 token（本机场景非对抗凭证）。
 *  2) 全局 fetch 包装——所有 /api/ 请求自动注入 X-User-Token 头；
 *     收到 401 NOT_LOGIN → 清登录态 → 重新加载弹登录门（防「后端说没登录、前端还在用旧数据」）。
 *  3) 登录门遮罩——启动时 main.js `await ensureAuthGate()`：
 *     - 后端离线 → 直接放行（单机降级模式，uid 兜底 u_default，与后端迁移口径一致）；
 *     - 已有有效 token → 放行；
 *     - 无 token / token 失效 → 显示用户选择遮罩（列出用户 + 新建用户），
 *       选中/新建成功后存登录态并 location.reload()（命名空间换了 = 换了一套数据）。
 *
 * 本模块是叶子模块：只依赖浏览器 API，不 import 其他 core 模块（避免循环依赖）。
 */

export const AUTH_KEY = 'lingoleap:user';   // 全局登录态键（固定字面量，勿改）

/** 读登录态（无/损坏 → null） */
export function getAuth() {
  try {
    const a = JSON.parse(localStorage.getItem(AUTH_KEY) || 'null');
    return (a && a.id && a.token) ? a : null;
  } catch (_) { return null; }
}
/** 当前用户 id（现读，切用户不失效） */
export function currentUid() { const a = getAuth(); return a ? a.id : 'u_default'; }
/** FIX-04：用户作用域存储键（'lingoleap:<uid>:<name>'）——vocab/dict 等会话态键统一走它 */
export function userStorageKey(name) { return 'lingoleap:' + currentUid() + ':' + name; }
/** 存登录态 */
export function saveAuth(a) { localStorage.setItem(AUTH_KEY, JSON.stringify(a)); }
/** 清登录态（切换/失效用户时用） */
export function clearAuth() { localStorage.removeItem(AUTH_KEY); }
/** v0.7.20（审计 F1）：创建用户并写登录态——设置页「＋ 新建」与首页切换用户弹窗共用
 *  同一条链路（POST /api/users → saveAuth），避免两份逻辑漂移。
 *  不含 toast / location.reload——由调用方决定提示与重载时机。 */
export async function createUserAndLogin(name) {
  const n = String(name || '').trim();
  if (!n) throw new Error('请输入用户名（1~20 字）');
  const r = await window.fetch('/api/users', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: n }),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `创建失败（${r.status}）`);
  saveAuth({ id: d.id, name: d.name, token: d.token });
  return d;
}
/** 当前用户 id（未登录兜底 u_default——与后端迁移默认用户口径一致） */
export function authUid() { return currentUid(); }

// ------------------------------------------------------------------
// 1) 全局 fetch 包装：注入 token + 401 兜底
//    各页面散落着裸 fetch('/api/...')（backend/chat/history/home/settings 等），
//    统一在此注头，不必逐处收敛（方案 §7 风险 1 的对策）。
// ------------------------------------------------------------------
const _origFetch = window.fetch.bind(window);
// FIX-R3-10：私有接口前缀（与 backend/handler.py PRIVATE_API_PREFIXES 同口径）——
// 未登录（无 token）时不发这些请求：避免首屏一条 401 噪音，也避免触发下方 reload 兜底
// FIX-R9-WP2：与后端 handler.py PRIVATE_API_PREFIXES 完全一致（tests/test_quiz_auth_r9.py
// 的 test_frontend_private_prefix_parity 钉死）——后端新增私有前缀时两边必须同步。
const PRIVATE_API_PREFIXES = ['/api/progress', '/api/reviews', '/api/chats', '/api/mistakes',
  '/api/custom', '/api/export', '/api/restore', '/api/data/', '/api/today-plan',
  '/api/stats', '/api/whoami', '/api/lesson-runs', '/api/weakness', '/api/grammar/feedback',
  '/api/llm/define/feedback', '/api/backend', '/api/runtime', '/api/env/repair',
  '/api/quiz/attempts',
  // R12（v0.7.24）：与后端 handler.py PRIVATE_API_PREFIXES 同步——state/backups/recovery 须登录
  '/api/state', '/api/backups', '/api/recovery'];
window.fetch = async function (input, init) {
  let url = typeof input === 'string' ? input : (input && input.url) || '';
  const isApi = url.startsWith('/api/') || url.startsWith('/api') || /\/api\//.test(url);
  const a = getAuth();
  if (isApi) {
    const path = url.replace(/^https?:\/\/[^/]+/, '');
    const isPrivate = PRIVATE_API_PREFIXES.some(p => path === p || path.startsWith(p + '?') || path.startsWith(p + '/') || (p.endsWith('/') && path.startsWith(p)));
    if (isPrivate && !(a && a.token)) {
      return new Response(JSON.stringify({ error: '未登录或用户不存在，请重新选择用户', code: 'NOT_LOGIN' }),
        { status: 401, headers: { 'Content-Type': 'application/json' } });
    }
  }
  if (isApi && a && a.token && (!init || !init.headers || !init.headers['X-User-Token'])) {
    init = init ? { ...init } : {};
    init.headers = { ...(init.headers || {}), 'X-User-Token': a.token };
  }
  const resp = await _origFetch(input, init);
  if (resp.status === 401 && isApi && a && a.token) {
    let code = '';
    try { code = (await resp.clone().json()).code || ''; } catch (_) {}
    if (code === 'NOT_LOGIN' || !code) {
      clearAuth();
      // 重新加载 → 启动序列里 ensureAuthGate() 会弹登录门（不再拿旧身份继续跑）
      location.reload();
    }
  }
  return resp;
};

// ------------------------------------------------------------------
// 2) 登录门遮罩（动态生成，样式内联——CSP style-src 已放行 'unsafe-inline'）
//    2026-12-30 用户要求：首次打开的登录页重新设计——欢迎卡 + 头像用户列表 + 新建分区
//    （#auth-gate / #gate-name / #gate-create 等 id 保持——verify 脚本与内部接线依赖它们）
// ------------------------------------------------------------------
const GATE_CSS = `
#auth-gate{position:fixed;inset:0;z-index:2000;
  background:linear-gradient(160deg,var(--bg,#f5f6f8) 0%,rgba(108,140,255,.12) 100%);
  display:flex;align-items:center;justify-content:center;flex-direction:column;gap:14px}
#auth-gate .gate-card{background:var(--panel,#fff);border-radius:18px;padding:0 0 26px;
  box-shadow:0 18px 60px rgba(0,0,0,.18);max-width:440px;width:92%;overflow:hidden}
#auth-gate .gate-hero{padding:28px 32px 14px;text-align:center;
  background:linear-gradient(160deg,rgba(108,140,255,.10),rgba(236,64,122,.06))}
#auth-gate .gate-logo{width:64px;height:64px;margin:0 auto 10px;border-radius:16px;
  display:grid;place-items:center;box-shadow:0 6px 18px rgba(108,140,255,.35)}
#auth-gate .gate-logo svg{width:100%;height:100%;display:block}
#auth-gate h2{margin:0 0 4px;font-size:22px;letter-spacing:.5px}
#auth-gate .gate-sub{color:var(--muted,#666);font-size:13px;margin-bottom:0}
#auth-gate .gate-body{padding:16px 32px 0}
#auth-gate .gate-section{font-size:12px;color:var(--muted,#666);margin:10px 0 8px;letter-spacing:.5px}
#auth-gate .gate-user{display:flex;align-items:center;gap:12px;
  padding:10px 14px;border:1px solid var(--line,#ddd);border-radius:12px;margin-bottom:8px;cursor:pointer;
  transition:border-color .15s,background .15s,transform .15s;
  /* R8 补修（评审 P1-08）：行改为原生 button——补字体/背景/对齐复位，保证与旧 div 外观一致 */
  font:inherit;text-align:left;background:var(--panel,#fff);color:inherit;width:100%}
#auth-gate button.gate-user:focus-visible{outline:2px solid var(--accent,#4f79ff);outline-offset:2px}
#auth-gate .gate-user:hover{border-color:var(--accent,#2a7);background:rgba(108,140,255,.08);transform:translateY(-1px)}
#auth-gate .gate-avatar{width:34px;height:34px;border-radius:50%;flex:none;
  background:linear-gradient(135deg,#7c9bff,#4f79ff);display:grid;place-items:center;
  font-weight:700;font-size:15px;color:#fff}
#auth-gate .gate-user .gate-name{font-weight:600;font-size:14px}
#auth-gate .gate-user .gate-meta{font-size:11px;color:var(--muted,#888)}
#auth-gate .gate-tag{font-size:11px;padding:2px 8px;border-radius:99px;
  background:rgba(108,140,255,.14);color:var(--accent,#4f79ff)}
#auth-gate .gate-enter{margin-left:auto;font-size:12px;color:var(--muted,#888)}
#auth-gate .gate-user:hover .gate-enter{color:var(--accent,#4f79ff)}
#auth-gate .gate-divider{height:1px;background:var(--line,#ddd);margin:14px 0}
#auth-gate .gate-new{display:flex;gap:8px;margin-top:6px}
#auth-gate .gate-new input{flex:1}
#auth-gate .gate-err{color:#c33;font-size:13px;min-height:1em;margin-top:8px;text-align:center}
#auth-gate .gate-foot{margin-top:14px;font-size:11px;color:var(--muted,#999);text-align:center;padding:0 32px}
`;

// FIX-R3-10：欢迎层首帧即出——先建空壳（用户列表显示「读取中…」），/api/users 返回后
// 再填充列表；后端离线时把空壳撤掉并解除 inert（单机降级）。
let _gateBox = null;      // #gate-users（populate 用）
function ensureGateShell() {
  if (document.getElementById('auth-gate')) return document.getElementById('auth-gate');
  const gate = document.createElement('div');
  gate.id = 'auth-gate';
  // R8 补修（评审 P1-08/F-03）：登录门是模态对话框——补 dialog 语义
  gate.setAttribute('role', 'dialog');
  gate.setAttribute('aria-modal', 'true');
  gate.setAttribute('aria-label', '登录或创建用户');
  const style = document.createElement('style');
  style.textContent = GATE_CSS;
  gate.appendChild(style);
  const card = document.createElement('div');
  card.className = 'gate-card';
  card.innerHTML = `<div class="gate-hero">
      <div class="gate-logo" aria-hidden="true"><svg viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg" focusable="false">
        <defs><linearGradient id="gateLogoGrad" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stop-color="#6c8cff"/><stop offset="1" stop-color="#38d39f"/>
        </linearGradient></defs>
        <rect width="64" height="64" rx="16" fill="url(#gateLogoGrad)"/>
        <path d="M 45.5 17.5 C 29.5 13.5 19.5 25.5 33.5 33.5 C 47.5 41.5 45.5 53.5 21.5 49.5"
              fill="none" stroke="#0d2042" stroke-opacity=".38" stroke-width="5.5" stroke-linecap="round"/>
        <path d="M 44 16 C 28 12 18 24 32 32 C 46 40 44 52 20 48"
              fill="none" stroke="#fff" stroke-width="4.5" stroke-linecap="round"/>
        <circle cx="44" cy="16" r="3.2" fill="none" stroke="#fff" stroke-width="2"/>
      </svg></div>
      <h2>欢迎使用 SpeakThread</h2>
      <div class="gate-sub">本机多用户档案（无密码保护）：数据只保存在这台电脑上，选择或创建你的档案</div>
    </div>
    <div class="gate-body">
      <div class="gate-section">选择用户登录</div>
      <div id="gate-users"></div>
      <div class="gate-divider"></div>
      <div class="gate-section">或者创建新用户</div>
      <div class="gate-new">
        <input class="text-input" id="gate-name" maxlength="20" placeholder="用户名（1~20 字）">
        <button class="btn btn-primary btn-sm" id="gate-create">创建并登录</button>
      </div>
      <div class="gate-err" id="gate-err" role="alert"></div>
    </div>
    <div class="gate-foot">每个用户的学习数据独立保存，互不干扰。</div>`;
  gate.appendChild(card);
  const box = card.querySelector('#gate-users');
  const err = card.querySelector('#gate-err');
  const createBtn = card.querySelector('#gate-create');
  let busy = false;   // 登录/创建进行中：禁用所有入口防连点
  const setBusy = on => {
    busy = on;
    createBtn.disabled = on;
    createBtn.textContent = on ? '创建中…' : '创建并登录';
    box.querySelectorAll('.gate-user').forEach(x => { x.style.pointerEvents = on ? 'none' : ''; });
  };
  const loginAs = async (userId) => {
    if (busy) return;
    setBusy(true); err.textContent = '';
    try {
      const r = await _origFetch('/api/login', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ userId }), signal: AbortSignal.timeout(5000),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || `登录失败（${r.status}）`);
      saveAuth({ id: d.userId, name: d.name || d.userId, token: d.token });
      location.reload();   // 命名空间切换 → 整页重新求值
    } catch (e) { err.textContent = e.message; setBusy(false); }
  };
  box._loginAs = loginAs;
  const createUser = async () => {
    if (busy) return;
    const name = card.querySelector('#gate-name').value.trim();
    if (!name) { err.textContent = '请输入用户名（1~20 字）'; return; }
    setBusy(true); err.textContent = '';
    try {
      const r = await _origFetch('/api/users', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }), signal: AbortSignal.timeout(5000),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || `创建失败（${r.status}）`);
      saveAuth({ id: d.id, name: d.name, token: d.token });
      location.reload();
    } catch (e) { err.textContent = e.message; setBusy(false); }
  };
  box.innerHTML = '<div class="gate-sub">正在读取本机用户…</div>';
  _gateBox = box;
  createBtn.addEventListener('click', createUser);
  // 回车 = 创建（输入框聚焦状态下更顺手）
  card.querySelector('#gate-name').addEventListener('keydown', e => {
    if (e.key === 'Enter') createUser();
  });
  document.body.appendChild(gate);
  // 遮罩盖住主区：主容器 inert（键盘也进不去），与课程抽屉同一口径
  const app = document.querySelector('.app') || document.body;
  if ('inert' in app) app.inert = true;
  return gate;
}

const _escGate = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
  .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');

function populateGateUsers(users) {
  const box = _gateBox || document.querySelector('#auth-gate #gate-users');
  if (!box) return;
  box.innerHTML = '';
  (users || []).forEach(u => {
    // R8 补修（评审 P1-08/F-02）：改为原生 button——键盘 Tab 可达、读屏有按钮语义
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'gate-user';
    row.setAttribute('aria-label', `登录为 ${u.name || u.id}`);
    const nm = _escGate(u.name || u.id);
    const initial = _escGate((u.name || u.id || '?').charAt(0).toUpperCase());
    const tag = u.isDefault ? '<span class="gate-tag">默认</span>' : '';
    const meta = _escGate(u.createdAt || '');
    row.innerHTML = `<span class="gate-avatar">${initial}</span>
      <span><span class="gate-name">${nm}</span> ${tag}${meta ? `<span class="gate-meta"> · ${meta}</span>` : ''}</span>
      <span class="gate-enter">点击进入 →</span>`;
    row.addEventListener('click', () => {
      if (typeof box._loginAs === 'function') box._loginAs(u.id);
    });
    box.appendChild(row);
  });
  if (!users || !users.length) {
    const tip = document.createElement('div');
    tip.className = 'gate-sub';
    tip.textContent = '还没有用户——在下方输入用户名，创建并登录。';
    box.appendChild(tip);
  }
  // R8 补修（评审 P1-08）：门打开后焦点落到第一个用户行（没有用户则用户名输入框）；
  // 用户已在门内操作（聚焦输入框等）时不打断
  const active = document.activeElement;
  const inGate = active && document.getElementById('auth-gate') && document.getElementById('auth-gate').contains(active);
  if (!inGate) {
    const first = box.querySelector('button.gate-user') || document.getElementById('gate-name');
    if (first && typeof first.focus === 'function') first.focus();
  }
}

function removeGate() {
  const g = document.getElementById('auth-gate');
  if (g) g.remove();
  const app = document.querySelector('.app') || document.body;
  if ('inert' in app) app.inert = false;
}

// ------------------------------------------------------------------
// 3) 启动门：main.js 顶层 await —— 未登录时返回永不 resolve 的 Promise
//    （登录成功后 location.reload()，不会走到后续启动序列）
// ------------------------------------------------------------------
export async function ensureAuthGate() {
  // 修复「登录界面一闪而过」：旧版（FIX-R3-10）无条件首帧建门壳，已登录用户
  // whoami 校验通过后立刻撤掉——每次启动都看到登录门闪一下。现改为：
  // 仅无登录态时才首帧弹门（保留 FIX-R3-10 首帧即出口径）；已有登录态时
  // 静默校验，校验失败（401 token 失效）才弹门。
  const a0 = getAuth();
  let shellShown = false;
  if (!a0) { try { ensureGateShell(); shellShown = true; } catch (_) {} }
  let users = null;
  try {
    const r = await _origFetch('/api/users', { signal: AbortSignal.timeout(3000) });
    if (!r.ok) throw new Error(String(r.status));
    users = (await r.json()).users || [];
  } catch (_) {
    if (shellShown) removeGate();
    return 'offline';   // 后端不在线：单机降级模式，不做登录门
  }
  // FIX-04：用户确定后一次性清理旧全局键（review-session / dict-cache 归属模糊，直接丢弃）
  try { const s = await import('./store.js'); s.migrateLegacyKeys(); } catch (_) {}
  const a = getAuth();
  if (a) {
    try {
      const r2 = await _origFetch('/api/whoami', {
        headers: { 'X-User-Token': a.token }, signal: AbortSignal.timeout(3000),
      });
      if (r2.ok) { if (shellShown) removeGate(); return 'ok'; }
      if (r2.status === 401) clearAuth();   // token 失效（用户被删等）→ 重新选择
      else { if (shellShown) removeGate(); return 'offline'; }  // 其他错误 → 降级放行，不拦用户
    } catch (_) { if (shellShown) removeGate(); return 'offline'; }
  }
  if (!shellShown) ensureGateShell();
  populateGateUsers(users);
  return new Promise(() => {});   // 未登录：挂住启动序列，等用户选择后 reload
}
