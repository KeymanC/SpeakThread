/* SpeakThread — js/pages/backend.js（2026-12-29 用户要求）：「后台」页。
 * 背景：start.bat 已改为隐藏窗口启动 llama-server 与 Python 后端，
 * 用户看不到启动过程 → 这里汇总展示本地服务的加载情况与日志尾部。
 * 数据源（全部走同源后端，避免跨域误判）：
 *   - /api/health                Python 后端在线状态 + STT/TTS 预热状态
 *   - /api/llm/tags?backend=llama.cpp   llama-server(8080) 在线 + 已加载模型（后端代理）
 *   - /api/models                模型库安装状态（installed / incomplete / disk_bytes）
 *   - /api/backend/logs          日志尾部（新接口，name=backend|llm）
 */
import { TIMEOUT } from './../core/api.js';
import { esc } from './../core/dom.js';

const KIND_LABEL = { llm: 'LLM', stt: 'STT（语音识别）', tts: 'TTS（语音合成）' };
let currentLog = 'backend';   // 当前日志 tab
let autoTimer = null;         // 自动刷新定时器（5 秒）

// ---------- 小工具 ----------
function fmtBytes(n) {
  if (!n) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0, v = n;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return (i === 0 ? v : v.toFixed(1)) + ' ' + units[i];
}
function stateChip(ok, text) {
  return `<span class="chip ${ok ? 'ok' : 'warn'}">${ok ? '✅' : '⚠️'} ${esc(text)}</span>`;
}

// ---------- 服务状态 ----------
async function renderMainCard() {
  const el = document.getElementById('backend-main-body');
  if (!el) return;
  try {
    const h = await fetch('/api/health', { signal: AbortSignal.timeout(TIMEOUT.health) }).then(r => r.json());
    const w = h.warm || {};
    const warmLine = k => {
      const s = (w[k] || {}).state || '';
      if (s === 'ready') return `${esc(KIND_LABEL[k] || k)}：引擎已预热 ✅`;
      if (s === 'warming') return `${esc(KIND_LABEL[k] || k)}：预热中…`;
      if (s === 'failed') {
        // FIX-R5-09（v0.7.12）：STT 未装 Whisper 时不再吓人的「预热失败」——说清「没装、不影响打字、装好自动预热」
        const det = String((w[k] || {}).detail || '');
        if (k === 'stt' && /未找到可用的本地语音识别模型|未安装|not installed|No such file/i.test(det)) {
          return `${esc(KIND_LABEL[k] || k)}：未安装 Whisper 模型（不影响打字对话；装好后自动预热）`;
        }
        return `${esc(KIND_LABEL[k] || k)}：预热失败（用时会自动重试加载）`;
      }
      return `${esc(KIND_LABEL[k] || k)}：未预热（首次使用时自动加载）`;
    };
    const gm = (h.metrics && h.metrics.grammar) || {};
    const gline = `纠错引擎：clean ${Number(gm.clean || 0)} / issue ${Number(gm.issue || 0)} / unverified ${Number(gm.unverified || 0)}` +
      (Number(gm.llm_error || 0) ? `（异常 ${Number(gm.llm_error || 0)}）` : '') +
      (Number(gm.verify_rejected || 0) ? ` · 核验拦下 ${Number(gm.verify_rejected || 0)}` : '') + // FIX-R5-02：二段核验拦截计数
      (Number(((h.metrics || {}).dict_feedback || {}).marked || 0) ? ` · 查词反馈：已标记 ${Number(((h.metrics || {}).dict_feedback || {}).marked || 0)} 个词释义不对` : ''); // FEAT-R6-02：只报数量
    el.innerHTML = [
      stateChip(true, '在线 · v' + esc(String(h.version || '')) + ' · 端口 ' + esc(String(h.port || ''))),
      `<span class="chip">${esc('Python ' + String(h.python || ''))}</span>`,
      `<span class="chip">${warmLine('stt')}</span>`,
      `<span class="chip">${warmLine('tts')}</span>`,
      `<span class="chip" title="本次后端进程启动以来的语法纠错判定计数">${esc(gline)}</span>`,
    ].join('');
  } catch (_) {
    el.innerHTML = stateChip(false, '未连接——请双击 start.bat 启动后端');
  }
}

async function renderLlmCard() {
  const el = document.getElementById('backend-llm-body');
  if (!el) return;
  try {
    // 不带 model 参数 → 后端只做 /v1/models 清单探测（秒级，不拉起模型加载）
    const d = await fetch('/api/llm/tags?endpoint=' + encodeURIComponent('http://127.0.0.1:8080') +
      '&backend=llama.cpp', { signal: AbortSignal.timeout(TIMEOUT.stt) }).then(r => r.json());
    if (d.error) {
      el.innerHTML = stateChip(false, '未连接：' + esc(d.error || '服务未启动或端口不可达'));
      return;
    }
    const ids = (d.models || []).map(m => m.id || m.alias || '?');
    el.innerHTML = stateChip(true, '在线 · 端口 8080') +
      (ids.length ? ids.map(x => `<span class="chip">已加载：${esc(x)}</span>`).join('')
                  : '<span class="chip">暂无已加载模型</span>');
  } catch (e) {
    const isTimeout = e && (e.name === 'TimeoutError' || e.name === 'AbortError');
    el.innerHTML = stateChip(false, isTimeout ? '探测超时，请稍后刷新' : '未连接（llama-server 可能未启动）');
  }
}

async function renderModelsCard() {
  const el = document.getElementById('backend-models-body');
  if (!el) return;
  try {
    const d = await fetch('/api/models', { signal: AbortSignal.timeout(TIMEOUT.modelsStatus) }).then(r => r.json());
    // 评审BUG-12：后台页只展示本地可加载模型（channel=local）；Ollama 外部服务
    // 走设置页的「AI 部署」连接测试，不在这里列
    const models = (d.models || []).filter(m => (m.channel || 'local') !== 'ollama');
    // 已安装在前、推荐位最前，未下载在后
    models.sort((a, b) => (b.recommended ? 1 : 0) - (a.recommended ? 1 : 0) || (b.installed ? 1 : 0) - (a.installed ? 1 : 0));
    if (!models.length) { el.innerHTML = '<span class="chip">暂无本地模型</span>'; return; }
    el.innerHTML = models.map(m => {
      const kind = esc(KIND_LABEL[m.kind] || String(m.kind || ''));
      if (m.installed) {
        const partial = m.incomplete ? '（文件不完整，缺配套文件）' : '';
        return `<span class="chip ok">✅ ${kind} · ${esc(m.name)} · ${fmtBytes(m.disk_bytes || 0)}${partial}</span>`;
      }
      return `<span class="chip">⬜ ${kind} · ${esc(m.name)} · 未下载</span>`;
    }).join('');
  } catch (_) {
    el.innerHTML = stateChip(false, '后端未连接，无法读取模型库');
  }
}

// ---------- 日志面板 ----------
async function loadLog(name) {
  const view = document.getElementById('backend-log-view');
  const meta = document.getElementById('backend-log-meta');
  if (!view) return;
  currentLog = name;
  view.textContent = '加载中…';
  try {
    const d = await fetch('/api/backend/logs?name=' + encodeURIComponent(name) + '&lines=200',
      { signal: AbortSignal.timeout(TIMEOUT.progress) }).then(r => r.json());
    if (!d.exists) {
      view.textContent = '（日志文件不存在：' + name + '）';
      meta.textContent = '';
      return;
    }
    view.textContent = (d.lines || []).join('\n') || '（日志为空）';
    meta.textContent = `${fmtBytes(d.size || 0)} · 更新于 ${d.mtime || '?'}`;
    // 日志长到底部时保持滚到底（tail 视角）
    view.scrollTop = view.scrollHeight;
  } catch (e) {
    view.textContent = '读取失败：' + (e && e.message ? e.message : String(e));
    meta.textContent = '';
  }
}

function refreshAll() {
  renderMainCard();
  renderLlmCard();
  renderModelsCard();
  loadLog(currentLog);
}

export function renderBackendPage() {
  refreshAll();
  // 日志 tab 切换
  // 修复（2027-01-02 bug 狩猎）：旧版每次进后台页都重新 addEventListener——箭头函数
  // 每次是新引用，监听器会随进页次数线性堆积（进 3 次页后点一次 tab 发 3 个并发
  // /api/backend/logs 请求，旧响应晚到还会覆盖新结果）。tab-chip 与下方按钮一致，
  // 用一次性 _bound 标记防止重复绑定。
  document.querySelectorAll('#page-backend .backend-log-tabs .tab-chip').forEach(b => {
    if (b._bound) return;
    b._bound = true;
    b.addEventListener('click', () => {
      document.querySelectorAll('#page-backend .backend-log-tabs .tab-chip').forEach(c => c.classList.remove('active'));
      b.classList.add('active');
      loadLog(b.dataset.log);
    });
  });
  // 手动刷新按钮（重复绑定无碍：同一 handler 引用不会叠加，但这里每次进页都重新绑——
  // 用一次性标记防止监听器堆积）
  const btn = document.getElementById('btn-backend-refresh');
  if (btn && !btn._bound) { btn._bound = true; btn.addEventListener('click', refreshAll); }
  // 自动刷新开关
  const chk = document.getElementById('chk-backend-auto');
  if (chk && !chk._bound) {
    chk._bound = true;
    chk.addEventListener('change', () => {
      clearInterval(autoTimer);
      autoTimer = null;
      if (chk.checked) {
        autoTimer = setInterval(refreshAll, 5000);
      }
    });
  }
}

// ---------- F4（2026-12-30，docs/04 阶段 F4）：页面自注册进入钩子 ----------
// 内容 = main.js goto() 原 backend 块逐字搬运（错误隔离口径不变）
export const pageHook = {
  id: 'backend',
  // 2026-12-29：进后台页时刷新服务状态与日志（启动窗口已隐藏，排障靠这里）
  enter() { try { renderBackendPage(); } catch (e) { console.error(e); } },
};