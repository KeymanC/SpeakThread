/* SpeakThread — core/onboarding.js（NEW-02，2026-12-30 首跑体检向导）。
 *
 * 职责：
 *  1) 首次登录触发：localStorage 无 `lingoleap:<uid>:onboarded` 标记时弹体检遮罩；
 *     后端离线（/api/onboarding/check 拿不到）→ 静默跳过，不打扰降级模式用户。
 *  2) 体检项 = 后端聚合 3 项（LLM 模型 / TTS 音色 / STT 模型，GET /api/onboarding/check）
 *     + 前端自测 2 项（后端连接 ping /api/health、麦克风权限 getUserMedia 按钮）。
 *  3) 每项可修复：模型类 action="models" → 关遮罩并跳「设置 → 模型库」页签
 *     （用既有导航 click 派发，避免本模块 ↔ main.js 循环依赖）。
 *  4) 完成/跳过都写 onboarded 标记，此后不再弹出；「重新体检」按钮可手动重跑。
 *
 * 样式内联（CSP style-src 已放行 'unsafe-inline'，与 auth.js 登录门同口径）。
 */
import { authUid } from './auth.js';
import { toast } from './dom.js';
import { TIMEOUT } from './api.js';

const ONBOARD_KEY = () => `lingoleap:${authUid()}:onboarded`;

/** 是否已完成首跑体检（跳过也算完成） */
export function isOnboarded() {
  try { return localStorage.getItem(ONBOARD_KEY()) === '1'; } catch (_) { return true; }
}
/** 标记完成（「开始使用」或「跳过」都调用） */
export function markOnboarded() {
  try { localStorage.setItem(ONBOARD_KEY(), '1'); } catch (_) {}
}

const CSS = `
#onb-overlay{position:fixed;inset:0;z-index:1900;display:flex;align-items:center;justify-content:center;
  background:rgba(15,23,42,.35);backdrop-filter:blur(2px)}
#onb-overlay[hidden]{display:none}
#onb-card{background:var(--panel,#fff);border-radius:18px;box-shadow:0 18px 60px rgba(0,0,0,.2);
  max-width:480px;width:92%;padding:24px 28px;max-height:86vh;overflow:auto}
#onb-card h3{margin:0 0 4px;font-size:18px}
#onb-card .onb-sub{color:var(--muted,#666);font-size:12px;margin:0 0 14px}
.onb-row{display:flex;gap:10px;align-items:flex-start;padding:10px 0;border-bottom:1px dashed var(--line,#eee)}
.onb-row:last-of-type{border-bottom:none}
.onb-ico{flex:none;font-size:16px;line-height:1.4}
.onb-main{flex:1;min-width:0}
.onb-title{font-weight:600;font-size:13px}
.onb-detail{font-size:12px;color:var(--muted,#666);margin-top:2px;word-break:break-all}
.onb-fix{flex:none;font-size:12px;color:var(--accent,#4f79ff);cursor:pointer;background:none;border:none;
  padding:4px 8px;border-radius:8px}
.onb-fix:hover{background:rgba(108,140,255,.1)}
.onb-foot{display:flex;gap:10px;justify-content:flex-end;margin-top:16px}
.onb-foot button{font-size:13px;padding:8px 16px;border-radius:10px;border:1px solid var(--line,#ddd);
  background:var(--panel,#fff);color:var(--text,#222);cursor:pointer}
.onb-foot .onb-primary{background:var(--accent,#4f79ff);border-color:var(--accent,#4f79ff);color:#fff}
.onb-foot button:hover{filter:brightness(1.05)}
`;

function iconFor(state) {
  return state === 'ok' ? '✅' : state === 'warn' ? '⚠️' : '❌';
}

function gotoModelLibrary() {
  // 用既有导航处理器派发点击（nav click → goto('settings')；#set-tabs 的 chip 点击 → 切 library 页签）
  const nav = document.querySelector('.nav-item[data-page="settings"]');
  if (nav) nav.click();
  const chip = document.querySelector('#set-tabs .tab-chip[data-pane="library"]');
  if (chip) chip.click();
}

function closeOverlay() {
  const el = document.getElementById('onb-overlay');
  if (el) { el.remove(); }
  const app = document.querySelector('.app');
  if (app && 'inert' in app) app.inert = false;
}

async function pingHealth() {
  try {
    const r = await fetch('/api/health', { signal: AbortSignal.timeout(2500) });
    return r.ok;
  } catch (_) { return false; }
}

async function micCheck() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return { state: 'warn', detail: '当前浏览器不支持麦克风检测（请用 Chrome/Edge 最新版）' };
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getTracks().forEach(t => t.stop());   // 只验证权限，立即释放设备
    return { state: 'ok', detail: '麦克风权限已授予，可以开始跟读练习' };
  } catch (e) {
    const name = (e && e.name) || '';
    if (name === 'NotAllowedError') return { state: 'fail', detail: '麦克风权限被拒绝——请在浏览器地址栏左侧 🔒 里改为「允许」后重试' };
    if (name === 'NotFoundError') return { state: 'warn', detail: '未检测到麦克风设备——无麦克风时可用键盘输入练习' };
    return { state: 'warn', detail: '麦克风检测失败：' + String(e.message || name).slice(0, 120) };
  }
}

/** 拉体检项并渲染遮罩（maybeShowOnboarding 与「重新体检」共用） */
async function renderWizard(items) {
  closeOverlay();
  const overlay = document.createElement('div');
  overlay.id = 'onb-overlay';
  overlay.innerHTML = `<style>${CSS}</style>
    <div id="onb-card" role="dialog" aria-label="首跑体检">
      <h3>👋 欢迎使用 SpeakThread</h3>
      <p class="onb-sub">花 10 秒做个体检，确认语音功能都就绪（可随时跳过）</p>
      <div id="onb-list"></div>
      <div class="onb-foot">
        <button id="onb-recheck">🔄 重新体检</button>
        <button id="onb-skip">跳过</button>
        <button id="onb-start" class="onb-primary">开始使用 →</button>
      </div>
    </div>`;
  document.body.appendChild(overlay);
  const app = document.querySelector('.app');
  if (app && 'inert' in app) app.inert = true;

  const list = overlay.querySelector('#onb-list');
  // ① 后端连接（前端 ping；后端在线才走到这里，但复检时可能已断开）
  const healthy = await pingHealth();
  const rows = [
    { id: 'backend', title: '后端服务', state: healthy ? 'ok' : 'fail',
      detail: healthy ? '后端连接正常' : '后端不在线——请检查 start.bat 是否运行', action: null },
    ...items,
    { id: 'mic', title: '麦克风权限', state: null, detail: '点右侧按钮实测一次（浏览器可能弹权限询问）',
      action: 'mic', actionLabel: '检测' },
  ];
  const esc = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  rows.forEach(r => {
    const row = document.createElement('div');
    row.className = 'onb-row';
    row.innerHTML = `<span class="onb-ico" data-ico>${r.state == null ? '🎤' : iconFor(r.state)}</span>
      <span class="onb-main"><span class="onb-title">${esc(r.title)}</span>
      <div class="onb-detail" data-detail>${esc(r.detail)}</div></span>
      ${r.action ? `<button class="onb-fix" data-fix>${esc(r.actionLabel || (r.state === 'ok' ? '查看模型库' : '去修复 →'))}</button>` : ''}`;
    const fixBtn = row.querySelector('[data-fix]');
    if (fixBtn) fixBtn.addEventListener('click', async () => {
      if (r.action === 'mic') {
        fixBtn.textContent = '检测中…';
        const res = await micCheck();
        row.querySelector('[data-ico]').textContent = iconFor(res.state);
        row.querySelector('[data-detail]').textContent = res.detail;
        fixBtn.textContent = '重测';
      } else if (String(r.action || '').startsWith('activate:')) {
        // 2026-12-31（P0-3）：已下载但没加载 → 体检向导里直接「▶ 立即启用」热加载（不用再去模型库翻）
        const mid = r.action.slice('activate:'.length);
        const orig = fixBtn.textContent;
        fixBtn.disabled = true; fixBtn.textContent = '⏳ 启用中…';
        row.querySelector('[data-detail]').textContent = '正在加载对话模型（停止旧模型 → 起新模型 → 探活），约 5~30 秒，请稍候…';
        let res = { ok: false };
        try {
          const m = await import('../services/settings/ai-config.js');
          res = await m.activateModel(mid, mid, { quiet: true });
        } catch (_) {}
        if (res && res.ok) {
          row.querySelector('[data-ico]').textContent = '✅';
          row.querySelector('[data-detail]').textContent = '对话模型已加载，可以开始真实对话';
          fixBtn.remove();
          toast('✅ 对话模型已启用', 'success');
        } else {
          row.querySelector('[data-ico]').textContent = '⚠️';
          row.querySelector('[data-detail]').textContent = (res && res.job && res.job.message)
            || (res && res.error) || '启用失败，请到「设置 → 📦 模型库」查看详情';
          fixBtn.disabled = false; fixBtn.textContent = orig;
        }
      } else if (r.action === 'models') {
        markOnboarded();   // 去修复 = 用户已知晓，不再打扰（下次可在模型库自行下载）
        closeOverlay();
        gotoModelLibrary();
      }
    });
    list.appendChild(row);
  });

  overlay.querySelector('#onb-start').addEventListener('click', () => { markOnboarded(); closeOverlay(); });
  overlay.querySelector('#onb-skip').addEventListener('click', () => { markOnboarded(); closeOverlay(); });
  overlay.querySelector('#onb-recheck').addEventListener('click', () => {
    renderLoadingOverlay();   // 复检也要有反馈（2027-01-02 体检慢的观感修复）
    fetchChecks().then(items2 => renderWizard(items2)).catch(e => {
      closeOverlay();
      toast('⚠️ 复检失败——请确认后端在线后重试', 'error');
    });
  });
}

/** 加载占位卡：手动体检点击后先立即可见地弹出「正在检查…」，
 *  避免 2027-01-02 用户反馈的「点了没反应/很慢」观感（体检聚合要 1~3 秒）。 */
function renderLoadingOverlay() {
  closeOverlay();
  const overlay = document.createElement('div');
  overlay.id = 'onb-overlay';
  overlay.innerHTML = `<style>${CSS}</style>
    <div id="onb-card" role="dialog" aria-label="体检加载中">
      <h3>🩺 体检</h3>
      <p class="onb-sub">⏳ 正在检查后端与模型状态，约 1~3 秒…</p>
    </div>`;
  document.body.appendChild(overlay);
  const app = document.querySelector('.app');
  if (app && 'inert' in app) app.inert = true;
}

/** 拉后端体检项（失败抛错——调用方自行决定静默或提示）。
 *  2027-01-02：超时 4s→TIMEOUT.onboarding(10s)——慢机器上 4s 判死会让首跑体检
 *  静默不弹、手动体检误报「后端不在线」。 */
async function fetchChecks() {
  const r = await fetch('/api/onboarding/check', { signal: AbortSignal.timeout(TIMEOUT.onboarding) });
  if (!r.ok) throw new Error(String(r.status));
  return (await r.json()).items || [];
}

/** 入口：main.js 启动序列末尾调用——已完成/后端离线都静默返回 */
export async function maybeShowOnboarding() {
  if (isOnboarded()) return;
  let items = null;
  try { items = await fetchChecks(); } catch (_) { return; }   // 后端离线 → 不弹（降级模式不打扰）
  // 修复（2027-01-02 bug 狩猎）：fetchChecks 可达 1~10 秒——期间用户可能已通过
  // 手动「体检向导」完成/跳过体检（markOnboarded 已写标记）。旧版只在 fetch 前查一次，
  // 迟到的自动弹窗会再次打扰已完成的体验。fetch 回来后须复检标记。
  if (isOnboarded()) return;
  if (!items.length) return;
  await renderWizard(items);
}

/** 手动入口（首页「体检向导」按钮）：始终弹出体检遮罩——忽略 onboarded 标记。
 *  与自动弹不同：用户主动点了就必须有反馈，后端离线时用 toast 明示而不是静默。 */
export async function openOnboardingNow() {
  const existing = document.getElementById('onb-overlay');
  if (existing) return;                                          // 已开着，不重复弹
  renderLoadingOverlay();                                        // 先弹加载占位，点击即刻有反馈
  let items = null;
  try { items = await fetchChecks(); } catch (e) {
    closeOverlay();
    const timedOut = e && (e.name === 'TimeoutError' || e.name === 'AbortError');
    toast(timedOut
      ? '⚠️ 体检请求超时——后端响应慢，请稍后再点一次重试'
      : '⚠️ 后端不在线，体检不可用——请先运行 start.bat', 'error',
      { actionText: '去后台看日志', onAction: () => gotoBackendPage() });
    return;
  }
  if (!items.length) { closeOverlay(); toast('后端没有可体检的项目', 'info'); return; }
  await renderWizard(items);
}

/** 跳「后台」页（toast 动作用；用既有导航 click 派发，避免循环依赖） */
function gotoBackendPage() {
  const nav = document.querySelector('.nav-item[data-page="backend"]');
  if (nav) nav.click();
}