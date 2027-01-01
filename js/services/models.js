/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { DELAY, TIMEOUT } from './../core/api.js';
import { esc, setNotice, toast } from './../core/dom.js';
import { KIND_META } from './../core/ui-icons.js';
import { isOllamaLike } from './../pages/settings.js';
import { syncInstallId } from './../core/store.js'; // FIX-R4-13：后端安装身份变化 → 清掉对不上的旧会话缓存

export let allModels = [];
export let modelFilter = 'all';
// 2026-12-31：当前运行的 LLM 别名（/api/runtime/model-config 的 running.alias）——
// 模型库卡片据此显示「● 当前使用」/「▶ 立即启用」三态
export let runningLlmAlias = '';
export function llmAliasOf(x) {
  const mo = /--alias\s+([A-Za-z0-9._\-]+)/.exec((x && x.install) || '');
  return mo ? mo[1] : ((x && x.id) || '');
}
export function isLlmLocal(x) { return !!x && x.kind === 'llm' && (x.channel || 'local') === 'local'; }
export function isRunningLlm(x) { return isLlmLocal(x) && !!runningLlmAlias && llmAliasOf(x) === runningLlmAlias; }
// app.js:481 —— checkBackend() 结果缓存，决定走后端还是 localStorage（home.js initHome 写入）
export let backendOnline = false;
export function setBackendOnline(v) { backendOnline = !!v; }
// ---------- FIX-R5-09（v0.7.12，评审 P1-6）：STT（Whisper）是否已安装 —— 跟读按钮按状态显隐 ----------
// 未安装 Whisper 时：AI 气泡不挂「🎤 跟读」、听读页跟读按钮与首页每日一句跟读隐藏（CSS body:not(.stt-ready) 兜底）。
export let sttInstalled = false;
export function sttReady() { return sttInstalled; }
export function setSttInstalled(v) {
  sttInstalled = !!v;
  try { document.body.classList.toggle('stt-ready', sttInstalled); } catch (_) { /* 忽略 */ }
}


export async function checkBackend() {
  const tip = document.getElementById('backend-tip');
  try {
    const r = await fetch('/api/health', { signal: AbortSignal.timeout(TIMEOUT.health) });
    if (!r.ok) throw new Error('bad status');
    const data = await r.json();
    // FIX-R4-13（v0.7.12）：后端 data/.install_id 标识「这一份后端数据目录」；换了后端/清空过 data/ 时
    // 本地遗留的会话归档缓存已经对不上，syncInstallId 会清掉聊天相关缓存（学习数据保留）
    try { if (data.installId) syncInstallId(data.installId); } catch (_) {}
    tip.className = 'backend-tip ok';
    tip.innerHTML = `<span class="dot"></span><span>Python 后端已连接 · v${data.version} · 端口 ${data.port}</span>`;
    return true;
  } catch (_) {
    tip.className = 'backend-tip bad';
    tip.innerHTML = '<span class="dot"></span><span>后端未连接：请双击 start.bat 启动 Python 后端，或手动运行 runtime\\python\\python.exe backend\\server.py --port 8766</span>';
    return false;
  }
}

export async function loadModels() {
  const grid = document.getElementById('model-grid');
  if (!(await checkBackend())) {
    grid.innerHTML = '<div class="empty-tip">⚠️ 后端未启动，模型列表无法加载。<br>请双击 <code>start.bat</code>，或运行：<code>runtime\\python\\python.exe backend\\server.py</code></div>';
    return;
  }
  grid.innerHTML = '<div class="empty-tip">加载模型列表…</div>';
  try {
    // 2026-12-31：与 /api/models 并行拉运行配置——卡片据此区分「● 当前使用 / ▶ 立即启用 / 未下载」
    const [r, rc] = await Promise.all([
      fetch('/api/models'),
      fetch('/api/runtime/model-config', { signal: AbortSignal.timeout(TIMEOUT.health) }).catch(() => null),
    ]);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const data = await r.json();
    allModels = data.models || [];
    if (rc && rc.ok) {
      try { const rcd = await rc.json(); runningLlmAlias = (rcd.running && rcd.running.alias) || ''; } catch (_) {}
    }
    renderModels();
    checkModelStatus(); // FIX-R5-09：顺带刷新 STT 安装态（body.stt-ready），聊天页/听读页据此显隐跟读按钮
    // FEAT-R3-03：通知设置页刷新口音下拉的安装状态标注
    try { window.dispatchEvent(new CustomEvent('lingoleap:models-loaded')); } catch (_) {}
  } catch (e) {
    grid.innerHTML = '<div class="empty-tip">加载失败：' + esc(e.message) + '</div>';
  }
}

// FEAT-R3-03：口音/音色一键安装——已安装直接返回 true；未安装则下载（SSE 进度）并轮询到可用。
// 供设置页口音下拉「选择未安装音色 → 自动下载 → 完成后切换；失败回滚」使用。
export async function ensureVoiceInstalled(voiceId, opts = {}) {
  const id = String(voiceId || '').trim();
  if (!id) return false;
  const isInstalled = () => {
    const m = (allModels || []).find(x => x.id === id && x.kind === 'tts');
    return !!(m && m.installed);
  };
  try {
    const r0 = await fetch('/api/models', { signal: AbortSignal.timeout(TIMEOUT.modelsStatus) });
    if (r0.ok) {
      const d0 = await r0.json();
      allModels = d0.models || allModels;
      if (isInstalled()) return true;
    }
  } catch (_) {}
  const r = await fetch(`/api/models/download/${encodeURIComponent(id)}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
  if (!r.ok) {
    const d = await r.json().catch(() => ({}));
    if (d.code !== 'DOWNLOAD_IN_PROGRESS') throw new Error(d.error || ('HTTP ' + r.status));
  } else {
    const reader = r.body.getReader();
    const decoder = new TextDecoder();
    let buf = '', finished = false;
    while (!finished) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value);
      const lines = buf.split('\n');
      buf = lines.pop() || '';
      for (const line of lines) {
        if (!line.startsWith('data:') || line === 'data: [DONE]') continue;
        let j;
        try { j = JSON.parse(line.slice(5).trim()); } catch (_) { continue; }
        if (typeof opts.onProgress === 'function' && j.percent != null) opts.onProgress(j.percent, j);
        if (j.error) throw new Error(j.error);
        if (j.done) { finished = true; break; }
      }
    }
    if (!finished) throw new Error('下载流提前结束（音色可能未安装完成）');
  }
  try {
    const r2 = await fetch('/api/models', { signal: AbortSignal.timeout(TIMEOUT.modelsStatus) });
    if (r2.ok) { const d2 = await r2.json(); allModels = d2.models || allModels; }
  } catch (_) {}
  return isInstalled();
}

export function renderModels() {
  const grid = document.getElementById('model-grid');
  // 评审BUG-12：Ollama 条目不是本地可加载模型 → 折叠成一条提示，不进卡片网格；
  // 卡片排序：推荐位在前，其次已安装，其余保持清单顺序
  const local = allModels.filter(m => (m.channel || 'local') !== 'ollama');
  const list = local.filter(m => modelFilter === 'all' || m.kind === modelFilter);
  const ranked = [...list].sort((a, b) => (b.recommended ? 1 : 0) - (a.recommended ? 1 : 0) || (b.installed ? 1 : 0) - (a.installed ? 1 : 0));
  if (!list.length) { grid.innerHTML = '<div class="empty-tip">暂无模型</div>'; return; }
  // FIX-R4-11（v0.7.12）：Ollama 说明折叠进 <details> 并挪到网格末尾——旧版是一大段常显提示，
  // 占了首屏最显眼的位置，用户第一眼看到的是「不在本页下载」的说明而不是可下载的模型卡。
  const ollamaNote = modelFilter === 'all' || modelFilter === 'llm'
    ? `<details class="model-ollama-note"><summary>💡 Ollama 系列模型不在本页下载（点开看说明）</summary><div class="empty-tip">本机已装 Ollama 的话，请在终端手动执行安装命令（设置页的模型下拉只管理 llama.cpp 本地模型）。</div></details>`
    : '';
  grid.innerHTML = ranked.map(m => {
    // 🟡5（审查修复）：kind 缺失/未知时不再 m.kind.toUpperCase() 崩溃（整个网格渲染中断）
    const meta = KIND_META[m.kind] || { icon: '📦', label: String(m.kind || '其他').toUpperCase() };
    const installed = !!m.installed;
    const canDownload = !!m.file_url || m.kind === 'stt';  // 评审BUG-04：STT 走专用 download_model 端点，无 file_url 也可下载
    // 2026-12-31（P0-3）：本地对话模型三态——未下载 / 已下载未启用（▶ 立即启用）/ 正在使用（● 当前使用）
    const running = isRunningLlm(m);
    const canActivate = installed && isLlmLocal(m) && !running;
    const hasUrl = /^https?:\/\/\S+$/i.test(m.url || '');
    // FIX-R4-11（v0.7.12）：安装命令 / 官方下载链接是「给排障和手动安装用」的次要信息——
    // 收进卡片底部的折叠区 <details class="model-advanced">，默认只露出体积/量化/下载按钮，卡片不再又长又吵
    const advanced = m.install
      ? `<details class="model-advanced"><summary>安装命令 / 手动下载</summary>
        <div class="model-install">
          ${isOllamaLike(m.backend || '') ? `<span class="model-install-note">需本机安装 Ollama 后执行：</span>` : ''}
          <code title="${esc(m.install)}">${esc(m.install)}</code>
          <button class="btn btn-ghost btn-sm" data-action="copy" data-cmd="${encodeURIComponent(m.install)}">📋 复制</button>
          ${hasUrl ? `<a class="btn btn-ghost btn-sm" href="${esc(m.url)}" target="_blank" rel="noopener">🔗 官方下载</a>` : ''}
        </div></details>`
      : '';
    return `
    <article class="model-card ${installed ? 'installed' : ''} ${running ? 'running' : ''}" data-id="${esc(m.id)}"${running ? ' data-running="1"' : ''}>
      <div class="model-card-head">
        <span class="model-kind">${meta.icon}</span>
        <div class="model-head-info"><div class="model-name">${esc(m.name)}</div><div class="model-id">${esc(m.id)}</div></div>
        ${installed ? (running ? '<span class="model-installed-tag running">● 当前使用</span>' : '<span class="model-installed-tag">✅ 已下载</span>') : ''}
        <!-- 2026-12-30 用户要求：卡片上的「⭐ 推荐」标签取消（推荐排序仍保留，只是不显示标签） -->
      </div>
      <p class="model-desc">${esc(m.description || '')}</p>
      ${installed && canActivate ? '<div class="model-install-hint">✅ 已下载，尚未启用——点下方「▶ 立即启用」把它加载为当前对话模型（约 5~30 秒，失败自动回滚）</div>' : ''}
      ${running ? '<div class="model-install-hint ok">● 正在用它对话 / 纠错 / 翻译</div>' : ''}
      <!-- NEW-03：不完整文件（缺配套 json / 断网截断）→ 卡片上直接提示重新下载 -->
      ${m.incomplete ? `<div class="model-install-hint err">⚠️ 文件不完整（缺配套文件或体积不足），请点击下方「重新下载」</div>` : ''}
      <div class="model-meta">
        <!-- P2-3：显示每个模型实际占用磁盘大小（已下载时取本地文件字节数） -->
        <span>📦 ${esc(m.size || '—')}${m.disk_bytes ? '（实际 ' + fmtDisk(m.disk_bytes) + '）' : ''}</span>
        <span>⚡ ${esc(m.quantization || '—')}</span>
        <span>${esc(meta.label)}</span>
      </div>
      ${advanced}
      <div class="model-progress"><i></i></div>
      <!-- M-14：速度/ETA/重试提示行（下载期间由 SSE 帧更新） -->
      <div class="model-progress-info"></div>
      <div class="model-actions">
        ${canDownload
          ? `<button class="btn btn-primary btn-sm" data-action="download" ${installed ? 'disabled' : ''}>⬇️ ${installed ? '已下载' : (m.incomplete ? '🔄 重新下载' : '下载')}</button>`
          : '<span class="model-install-hint">⚠️ 无官方直链，请展开下方「安装命令 / 手动下载」复制命令安装</span>'}
        ${canActivate ? `<button class="btn btn-primary btn-sm" data-action="activate" title="热加载这个模型为当前对话模型（停旧起新，失败自动回滚）">▶ 立即启用</button>` : ''}
        <!-- P2-3：已下载模型提供「🗑️ 删除」（走后端 DELETE /api/models/{id}） -->
        ${installed ? `<button class="btn btn-ghost btn-sm" data-action="delete-model">🗑️ 删除</button>` : ''}
        ${!m.install && hasUrl ? `<a class="btn btn-ghost btn-sm" href="${esc(m.url)}" target="_blank" rel="noopener">🔗 官方下载</a>` : ''}
      </div>
    </article>`;
  }).join('') + ollamaNote;
  grid.querySelectorAll('[data-action="download"]').forEach(btn =>
    btn.addEventListener('click', () => downloadModel(btn.closest('.model-card'))));
  // 2026-12-31：本地对话模型「▶ 立即启用」→ 热切换到该模型（与设置页「🔄 切换模型」同一实现）
  grid.querySelectorAll('[data-action="activate"]').forEach(btn =>
    btn.addEventListener('click', () => activateModelFromCard(btn.closest('.model-card'))));
  // P2-3：已下载模型的「🗑️ 删除」→ fetch DELETE /api/models/{id}，删完重拉列表
  grid.querySelectorAll('[data-action="delete-model"]').forEach(btn =>
    btn.addEventListener('click', () => deleteModel(btn.closest('.model-card'))));
  // P1-8：安装命令的「📋 复制」按钮 → 剪贴板
  grid.querySelectorAll('[data-action="copy"]').forEach(btn =>
    btn.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(decodeURIComponent(btn.dataset.cmd));
        btn.textContent = '✅ 已复制';
        setTimeout(() => { btn.textContent = '📋 复制'; }, DELAY.btnFeedback);
      } catch (_) {
        setNotice('⚠️ 复制失败：浏览器未授予剪贴板权限');
      }
    }));
  // 渲染后立即调 checkModelStatus()，把 .onnx.json 缺失等不完整状态更新到标签上
  checkModelStatus();
  // FIX-M04（M-14）：渲染后恢复进行中的下载卡片（页面刷新/切页后进度条不丢）
  restoreDownloads();
}

// ---------- M-14：下载进度恢复（/api/models/download/tasks 快照 + /stream 重连） ----------
let _dlTasks = [];   // 最近一次任务快照（downloadModel 起任务时也会更新，防竞态）

// M-14：速度/ETA 文案格式化
function fmtSpeed(bps) {
  if (!bps || bps <= 0) return '';
  return bps >= 1024 ** 2 ? (bps / 1024 ** 2).toFixed(1) + ' MB/s' : Math.round(bps / 1024) + ' KB/s';
}
function fmtEta(sec) {
  if (sec == null || sec <= 0) return '';
  return sec >= 60 ? Math.floor(sec / 60) + ' 分 ' + Math.round(sec % 60) + ' 秒' : Math.round(sec) + ' 秒';
}
// FIX-R4-03（v0.7.12）：把下载/重试错误统一转成用户能看懂的中文短句——
// 后端已经给中文 message（限流/网络/磁盘）；这里只兜底旧文案或英文异常（429、HfHub、Request timed out 等），
// 不让 "429 Too Many Requests ... HfHub" 这类英文异常原样糊到卡片上。
function dlErrorText(e) {
  const msg = String((e && e.message) || '').trim();
  const code = e && e.code;
  if (/[\u4e00-\u9fff]/.test(msg)) return msg;   // 后端中文文案直接采用
  if (code === 'RATE_LIMITED' || /\b429\b|rate limit|too many requests/i.test(msg)) {
    return '模型镜像限流（429）：稍等几分钟再试即可，下载会从断点续传';
  }
  if (code === 'DISK_FULL' || /no space|errno 28|disk full/i.test(msg)) {
    return '磁盘空间不足：清理空间后再点下载';
  }
  if (code === 'NETWORK' || /timed? ?out|timeout|network|connection|reset|refused|unreachable/i.test(msg)) {
    return '网络波动导致下载中断：请稍后重试，下载会从断点续传';
  }
  if (!msg) return '下载失败，请稍后重试';
  return '下载失败（' + msg.slice(0, 100) + '）';
}
// 把一帧的速度/ETA/重试信息写到卡片的 .model-progress-info 行
function updateDlInfo(card, json) {
  const info = card.querySelector('.model-progress-info');
  if (!info) return;
  const parts = [];
  // FIX-R4-03：phase=retrying 时后端带 message（"模型镜像限流（429），10 秒后自动重试（第 2/3 次）"）
  if (json.message) parts.push(String(json.message));
  const sp = fmtSpeed(json.speedBps);
  if (sp) parts.push(sp);
  const eta = fmtEta(json.etaSec);
  if (eta) parts.push('剩余约 ' + eta);
  if (json.attempt > 1 && !json.message) parts.push('第 ' + json.attempt + '/' + (json.maxAttempts || '?') + ' 次尝试');
  info.textContent = parts.join(' · ');
  info.classList.toggle('on', !!info.textContent);
}
// M-14（评审问题 5）：取消后由任务状态确认再 toast——轮询 tasks 快照最多 6 秒，
// 拿到终态才报「已取消/失败」，拿不到则报「取消请求已发出」（不再假装已清理）。
async function confirmCancel(id) {
  const deadline = Date.now() + 6000;
  while (Date.now() < deadline) {
    try {
      const r = await fetch('/api/models/download/tasks', { signal: AbortSignal.timeout(3000) });
      const d = await r.json().catch(() => ({}));
      const t = (d.tasks || []).find(x => x.modelId === id);
      if (t && (t.state === 'cancelled' || t.state === 'failed')) return t;
    } catch (_) { /* 后端瞬时不可达继续轮询 */ }
    await new Promise(res => setTimeout(res, 500));
  }
  return null;
}
// 下载结束（成功/失败收尾）清掉速度/ETA 行
function clearDlInfo(card) {
  const info = card.querySelector('.model-progress-info');
  if (info) { info.textContent = ''; info.classList.remove('on'); }
}
export async function restoreDownloads() {
  let tasks = [];
  try {
    const r = await fetch('/api/models/download/tasks', { signal: AbortSignal.timeout(TIMEOUT.modelsStatus) });
    if (r.ok) tasks = (await r.json()).tasks || [];
  } catch (_) { return; }
  _dlTasks = tasks;
  const grid = document.getElementById('model-grid');
  if (!grid) return;
  for (const t of tasks) {
    const card = grid.querySelector(`.model-card[data-id="${CSS.escape(t.modelId)}"]`);
    if (!card) continue;
    const btn = card.querySelector('[data-action="download"]');
    const bar = card.querySelector('.model-progress');
    const fill = bar && bar.querySelector('i');
    const ACTIVE = ['queued', 'downloading', 'verifying', 'cancelling'];
    const DONE = ['done', 'failed', 'cancelled'];
    if (ACTIVE.includes(t.state)) {
      // 进行中 → 恢复进度条 + 重连订阅进度流
      if (!btn || btn.disabled) btn && (btn.disabled = true, btn.textContent = '⬇️ 下载中…');
      if (bar && fill) {
        bar.classList.add('on');
        const total = t.total || null;
        const pct = total ? Math.min(99, Math.round((t.done || 0) * 100 / total)) : null;
        if (pct != null) fill.style.width = pct + '%';
      }
      if (btn) btn.disabled = true;
      // FIX-R4-03：重连时后端正处在退避重试（phase=retrying）→ 立刻把中文提示显示出来
      const info = card.querySelector('.model-progress-info');
      if (info && t.phase === 'retrying' && t.message) { info.textContent = t.message; info.classList.add('on'); }
      streamDownload(card, t);
    } else if (DONE.includes(t.state) && t.state !== 'done') {
      // failed/cancelled → 卡片显示上次原因（未下载的可重新点下载）
      const hint = card.querySelector('.model-install-hint.err');
      // FIX-R4-03：用 dlErrorText 兜底——旧任务记录里的英文异常（限流/超时）也能翻成中文短句
      const msg = t.state === 'cancelled' ? '⏹ 上次下载已取消'
        : '❌ 上次下载失败：' + dlErrorText({ message: t.message || '', code: t.errorCode });
      if (!hint) card.insertAdjacentHTML('beforeend', `<div class="model-install-hint err">${esc(msg)}</div>`);
    }
  }
}

// 订阅一个任务的 SSE 进度流（复用 downloadModel 的帧协议：percent/stage/done/error）。
// 页面刷新后恢复的卡片走这里；后端任务照常跑完，断连不影响下载（M-14 核心）。
function streamDownload(card, t) {
  const id = t.modelId;
  const btn = card.querySelector('[data-action="download"]');
  const bar = card.querySelector('.model-progress');
  const fill = bar && bar.querySelector('i');
  // 取消按钮：SSE 活跃期间存在（finally 里移除）——与 downloadModel 同款交互
  const cancelBtn = document.createElement('button');
  cancelBtn.className = 'btn btn-ghost btn-sm model-cancel-btn';
  cancelBtn.textContent = '✕ 取消';
  cancelBtn.title = '取消本次下载并清理临时文件';
  if (btn) btn.insertAdjacentElement('afterend', cancelBtn);
  const sseAc = new AbortController();
  cancelBtn.addEventListener('click', async () => {
    cancelBtn.disabled = true; cancelBtn.textContent = '取消中…';
    try {
      const r = await fetch(`/api/models/download/${encodeURIComponent(id)}/cancel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' }, // FIX-08 护栏
        signal: AbortSignal.timeout(TIMEOUT.modelDelete),
      });
      const d = await r.json().catch(() => ({}));
      if (r.ok) {
        // M-14：先确认任务终态再 toast（STT 取消要等 worker 结束）
        const t = await confirmCancel(id);
        toast(t ? (t.state === 'cancelled' ? '⏹ 下载已取消：' + (t.message || '临时文件已清理') : '⚠️ 下载已终止：' + (t.message || '请重试'))
                : '⏹ 取消请求已发出，正在收尾…', 'info');
        sseAc.abort();
      } else if (d.code === 'NOT_DOWNLOADING' || d.code === 'NO_ACTIVE_DOWNLOAD') {
        toast('该模型当前不在下载中', 'info');
        cancelBtn.disabled = false; cancelBtn.textContent = '✕ 取消';
      } else {
        throw new Error(d.error || ('HTTP ' + r.status));
      }
    } catch (e) {
      cancelBtn.disabled = false; cancelBtn.textContent = '✕ 取消';
      toast('⚠️ 取消失败：' + e.message, 'error');
    }
  });
  btn && (btn.disabled = true, btn.textContent = '⬇️ 下载中…');
  bar && bar.classList.add('on');
  // 不设超时：GB 级下载可能远超 2 分钟（同 downloadModel 口径）
  fetch(`/api/models/download/${encodeURIComponent(id)}/stream`, { signal: sseAc.signal })
    .then(async r => {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const reader = r.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      let done = false;
      while (!done) {
        const { value, done: streamDone } = await reader.read();
        if (streamDone) break;
        buf += decoder.decode(value);
        const lines = buf.split('\n');
        for (const line of lines) {
          if (line.startsWith('data:') && line !== 'data: [DONE]') {
            let json;
            try { json = JSON.parse(line.slice(5).trim()); } catch (_) { continue; }
            if (json.percent != null && fill) fill.style.width = Math.min(100, json.percent) + '%';
            if (json.stage && STAGE_LABEL[json.stage] && btn) btn.textContent = '⬇️ ' + STAGE_LABEL[json.stage] + '…';
            updateDlInfo(card, json);   // M-14：速度/ETA/重试行
            if (json.done) { done = true; break; }
            // FIX-R4-03：失败帧带 code（RATE_LIMITED/NETWORK/DISK_FULL…），挂到 Error 上给中文兜底用
            if (json.error) { const err = new Error(json.error); if (json.code) err.code = json.code; throw err; }
          }
        }
        buf = buf.split('\n').pop() || '';
      }
      if (!done) {
        // 流关闭但没收到 done 帧（后端终态收尾竞态）→ 当作完成处理，重拉列表校准
        done = true;
      }
      if (fill) fill.style.width = '100%';
      afterDownloadDone(card, id);
      setTimeout(() => { bar && bar.classList.remove('on'); clearDlInfo(card); loadModels(); refreshSettingsLlmDropdown(); }, DELAY.uiRefresh);
    })
    .catch(e => {
      if (e.name === 'AbortError') return;   // 用户主动取消（cancelBtn 已 toast）
      if (/取消/.test(e.message || '')) return;
      // 失败 → 卡片提示 + 恢复下载按钮
      if (btn) { btn.disabled = false; btn.textContent = '⬇️ 下载'; }
      bar && bar.classList.remove('on');
      const old = card.querySelector('.model-install-hint.err');
      if (old) old.remove();
      card.insertAdjacentHTML('beforeend', `<div class="model-install-hint err">❌ ${esc(dlErrorText(e))}</div>`);
    })
    .finally(() => { cancelBtn.remove(); });
}

// ---------- 设置页 LLM「模型」下拉联动 ----------
// 模型库下载/删除成功后刷新设置页下拉（只列已下载模型）。动态 import 避免
// models.js ↔ settings/ai-config.js 潜在循环依赖；刷新失败不影响模型库自身 UI。
function refreshSettingsLlmDropdown() {
  import('./settings/ai-config.js').then(m => m.refreshLlmModelOptions()).catch(() => {});
}

// ---------- 2026-12-31（P0-3）：模型库卡片「▶ 立即启用」 ----------
// 复用设置页 runActivate 同一实现（ai-config.activateModel）：停旧 → 起新 → 探活 → 失败回滚
export async function activateModelFromCard(card) {
  if (!card) return { ok: false };
  const id = card.dataset.id;
  const m = allModels.find(x => x.id === id);
  if (!m) return { ok: false };
  const btn = card.querySelector('[data-action="activate"]');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 启用中…（约 5~30 秒）'; }
  let res = { ok: false };
  try {
    const mod = await import('./settings/ai-config.js');
    res = await mod.activateModel(id, llmAliasOf(m), { quiet: false, btn: null });
  } catch (e) { res = { ok: false, error: e.message }; }
  if (res.ok) {
    toast('✅ 「' + m.name + '」已启用，聊天/纠错/翻译现在用它', 'success');
    loadModels();
    refreshSettingsLlmDropdown();
  } else if (btn) {
    btn.disabled = false; btn.textContent = '▶ 立即启用';
  }
  return res;
}

// 2026-12-31（P1-1 / P0-3）：下载完成后的联动——
//   · LLM：提示下一步「▶ 立即启用」（下载 ≠ 已加载）
//   · STT/TTS：后端已自动重新预热 → 前端重新拉 warm 状态并重启轮询（否则聊天页还挂着旧的预热失败提示）
function refreshWarmAfterDownload() {
  import('./stt.js').then(m => { if (m.kickWarmPoll) m.kickWarmPoll(); }).catch(() => {});
}
function afterDownloadDone(card, id) {
  const mm = allModels.find(x => x.id === id);
  if (!mm) return;
  if (mm.kind === 'llm') {
    toast('✅ 下载完成——点卡片上的「▶ 立即启用」把 ' + mm.name + ' 加载为对话模型', 'success');
  } else if (mm.kind === 'stt' || mm.kind === 'tts') {
    refreshWarmAfterDownload();
  }
}

// ---------- 删除模型（P2-3：DELETE /api/models/{id}，删除后卡片回到未下载可重新下载） ----------
export function fmtDisk(bytes) {
  // FIX-R9-WP9#3（v0.7.16）：统一十进制单位——标称 size（"486 MB"）与实测都按
  // 1000 进位标 MB/GB/KB（旧版 1024 进位却标 MB，实测 464 "MB" 与标称 486 MB 打架）
  if (bytes >= 1e9) return (bytes / 1e9).toFixed(1) + ' GB';
  if (bytes >= 1e6) return Math.round(bytes / 1e6) + ' MB';
  return Math.round(bytes / 1e3) + ' KB';
}
export async function deleteModel(card) {
  const id = card.dataset.id;
  const btn = card.querySelector('[data-action="delete-model"]');
  btn.disabled = true; btn.textContent = '🗑️ 删除中…';
  try {
    const r = await fetch(`/api/models/${encodeURIComponent(id)}`, { method: 'DELETE', signal: AbortSignal.timeout(TIMEOUT.modelDelete) });
    const d = await r.json().catch(() => ({}));
    // 评审 BUG-A 修复：先取后端具体错误文案再判 r.ok——原顺序 throw 提前发生，
    // d.error（MODEL_IN_USE/占用中 等）永远显示不出来。
    if (!r.ok && d.error) throw new Error(d.error); // FIX-16：把后端具体原因显示给用户，不再只显示 HTTP 状态码
    if (!r.ok) throw new Error('HTTP ' + r.status);
    // 删除成功 → 重新拉模型列表（该卡片回到未下载状态，可重新下载）
    btn.textContent = '✅ 已删除';
    // 2026-12-31（P2-7）：STT/TTS 被删 → 后端已重置预热状态，前端同步刷新话筒提示
    const _dm = allModels.find(x => x.id === id);
    if (_dm && (_dm.kind === 'stt' || _dm.kind === 'tts')) refreshWarmAfterDownload();
    setTimeout(() => { loadModels(); refreshSettingsLlmDropdown(); }, DELAY.uiRefresh);
  } catch (e) {
    btn.disabled = false; btn.textContent = '🗑️ 删除';
    card.insertAdjacentHTML('beforeend',
      `<div class="model-install-hint err">❌ 删除失败：${esc(e.message)}</div>`);
  }
}

// ---------- 下载模型（SSE 流式推送进度，替代轮询） ----------
// NEW-03：SSE 帧带 stage（main/config/verify）→ 按钮文案细分下载阶段，
// 大模型下载时用户能看出「还在下主文件」还是「在收尾校验」。
const STAGE_LABEL = { main: '下载主文件', config: '下载语音配置', verify: '校验文件', stt: '下载语音识别模型', retrying: '重试中' };
// NF-01（pm-round3）：SSE 活跃期间进度条旁显示「✕ 取消」——POST .../cancel 置后端
// 取消标志，下载线程每 chunk 检查并清理 .part；本地同时 abort SSE 读取收尾 UI。
export async function downloadModel(card) {
  const id = card.dataset.id;
  const btn = card.querySelector('[data-action="download"]');
  const bar = card.querySelector('.model-progress');
  const fill = bar.querySelector('i');
  // 取消按钮：仅本次 SSE 下载期间存在（finally 里移除）
  const cancelBtn = document.createElement('button');
  cancelBtn.className = 'btn btn-ghost btn-sm model-cancel-btn';
  cancelBtn.textContent = '✕ 取消';
  cancelBtn.title = '取消本次下载并清理临时文件';
  btn.insertAdjacentElement('afterend', cancelBtn);
  const sseAc = new AbortController(); // 取消时 abort 本地 SSE 读取
  cancelBtn.addEventListener('click', async () => {
    cancelBtn.disabled = true; cancelBtn.textContent = '取消中…';
    try {
      const r = await fetch(`/api/models/download/${encodeURIComponent(id)}/cancel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' }, // FIX-08 护栏
        signal: AbortSignal.timeout(TIMEOUT.modelDelete),
      });
      const d = await r.json().catch(() => ({}));
      if (r.ok) {
        toast('⏹ 已取消下载，临时文件已清理', 'info');
        sseAc.abort(); // 停止本地读取；后端线程按标志退出并清理 .part
      } else if (d.code === 'NOT_DOWNLOADING') {
        toast('该模型当前不在下载中', 'info');
        cancelBtn.disabled = false; cancelBtn.textContent = '✕ 取消';
      } else {
        throw new Error(d.error || ('HTTP ' + r.status));
      }
    } catch (e) {
      cancelBtn.disabled = false; cancelBtn.textContent = '✕ 取消';
      toast('⚠️ 取消失败：' + e.message, 'error');
    }
  });
  btn.disabled = true; btn.textContent = '⬇️ 下载中…';
  bar.classList.add('on');
  try {
    // FIX-M04（M-14）：后端下载改走 download_manager 后台任务——本 POST 只起任务，
    // 随后订阅 SSE 进度流；浏览器断连/页面刷新不再中断下载（/stream 可重连）。
    // 注意：下载请求不设超时（GB 级可能远超 2 分钟；取消走 cancel 接口 + abort）。
    const r = await fetch(`/api/models/download/${encodeURIComponent(id)}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: sseAc.signal });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      // M-14（评审问题 1）：已在下载中（如页面刷新后再点下载）→ 不再报红色错误，
      // 直接重连进度流；进度/取消交互交给 streamDownload 统一处理
      if (d.code === 'DOWNLOAD_IN_PROGRESS') {
        cancelBtn.remove();
        toast('⬇️ 该模型已在下载中，已重连进度显示', 'info');
        const t = d.task || {};
        _dlTasks.push({ modelId: id, state: 'downloading', total: t.total || null });
        streamDownload(card, { modelId: id, state: 'downloading', total: t.total || null });
        return;
      }
      const err = new Error(d.error || ('HTTP ' + r.status));
      if (d.code) err.code = d.code; // FIX-R4-03：带 code 走中文兜底
      throw err;
    }
    _dlTasks.push({ modelId: id, state: 'downloading', total: null });   // 防 restoreDownloads 竞态（后端任务先落盘）
    const reader = r.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    let done = false;
    while (!done) {
      const { value, done: streamDone } = await reader.read();
      if (streamDone) break;
      buf += decoder.decode(value);
      const lines = buf.split('\n');
      for (const line of lines) {
        if (line.startsWith('data:') && line !== 'data: [DONE]') {
          // 审查修复：坏帧/半包 JSON.parse 会抛异常打断整个下载循环，跳过即可
          let json;
          try { json = JSON.parse(line.slice(5).trim()); } catch (_) { continue; }
          if (json.percent != null) fill.style.width = Math.min(100, json.percent) + '%';
          if (json.stage && STAGE_LABEL[json.stage]) btn.textContent = '⬇️ ' + STAGE_LABEL[json.stage] + '…';
          updateDlInfo(card, json);   // M-14：速度/ETA/重试行
          if (json.done) { done = true; break; }
          // FIX-R4-03：失败帧带 code，挂到 Error 上给中文兜底用
          if (json.error) { const err = new Error(json.error); if (json.code) err.code = json.code; throw err; }
        }
      }
      buf = buf.split('\n').pop() || '';
    }
    fill.style.width = '100%';
    // NEW-03：TTS 下载完成后自动自检（文档口径二：/api/models/selfcheck/{id}）——
    // 缺配置/体积不足时提醒重新下载，而不是等用户点发音示范才发现装坏了
    const mm = allModels.find(x => x.id === id);
    if (mm && mm.kind === 'tts') {
      try {
        const rs = await fetch(`/api/models/selfcheck/${encodeURIComponent(id)}`, { signal: AbortSignal.timeout(TIMEOUT.modelsStatus) });
        const sd = await rs.json().catch(() => ({}));
        if (sd.ok) toast('✅ 音色自检通过，发音示范可正常播放', 'success');
        else toast('⚠️ 音色自检未通过：' + (sd.checks || []).filter(c => !c.ok).map(c => c.name + '：' + c.detail).join('；') + '，请重新下载', 'error');
      } catch (_) { /* 自检失败不阻断下载成功的提示 */ }
    }
    afterDownloadDone(card, id);
    setTimeout(() => { bar.classList.remove('on'); clearDlInfo(card); loadModels(); refreshSettingsLlmDropdown(); }, DELAY.uiRefresh);
  } catch (e) {
    if (e.name === 'AbortError') {
      // NF-01：用户主动取消（cancelBtn 已 toast）——卡片回落到「未下载」可重新下载
      bar.classList.remove('on');
      fill.style.width = '0%';
      btn.disabled = false; btn.textContent = '⬇️ 下载';
      return;
    }
    // 后端取消帧（DOWNLOAD_CANCELLED，SSE 未被本地 abort 时兜底）同样按取消处理
    if (/取消/.test(e.message || '')) {
      bar.classList.remove('on');
      fill.style.width = '0%';
      btn.disabled = false; btn.textContent = '⬇️ 下载';
      return;
    }
    bar.classList.remove('on');
    btn.disabled = false; btn.textContent = '⬇️ 下载';
    const errBox = card.querySelector('.model-install-hint.err');
    if (errBox) errBox.remove(); // FIX-R4-03：同一张卡只保留最新一条失败原因，不再叠几条旧错误
    btn.closest('.model-card').insertAdjacentHTML('beforeend',
      `<div class="model-install-hint err">❌ ${esc(dlErrorText(e))}</div>`);
  } finally {
    cancelBtn.remove(); // 无论完成/失败/取消，移除取消按钮
  }
}

// ---------- 模型状态查询（校验文件大小防半截文件） ----------
export async function checkModelStatus() {
  try {
    const r = await fetch('/api/models/status', { signal: AbortSignal.timeout(TIMEOUT.modelsStatus) });
    if (r.ok) {
      const d = await r.json();
      const statuses = (d.models || []).reduce((map, m) => { map[m.id] = m; return map; }, {});
      // FIX-R5-09：STT（Whisper）是否可用 —— /api/models/status 的每个模型条目给 runtime.{installed,downloaded,incomplete}；
      // 任一 stt 模型 installed/downloaded 且非 incomplete → stt-ready。后端不可达时保持 false（跟读按钮不出现，避免点了报错）。
      try {
        let ok = false;
        for (const m of (d.models || [])) {
          const meta = allModels.find(x => x.id === m.id) || {};
          const kind = m.kind || meta.kind || '';
          if (kind !== 'stt' && !/whisper|stt|sensevoice|paraformer/i.test(String(m.id || ''))) continue;
          const rt = m.runtime || m || {};
          const inst = m.installed === true || rt.installed === true || rt.downloaded === true;
          const bad = m.incomplete === true || rt.incomplete === true;
          if (inst && !bad) { ok = true; break; }
        }
        setSttInstalled(ok);
      } catch (_) { setSttInstalled(false); }
      // 口径统一：下拉/卡片都用 /api/models（含 kind/id/name/installed/incomplete）的口径，
      // status 接口只补充 reason——按 id 查表合并，不再按 m.kind 过滤（status 条目没有 kind 字段）
      const sttModels = allModels.filter(m => m.kind === 'stt');
      const ttsVoices = allModels.filter(m => m.kind === 'tts');
      const sttEl = document.getElementById('stt-model');
      const ttsEl = document.getElementById('tts-voice');
      if (sttEl) {
        const cur = sttEl.value;
        sttEl.innerHTML = sttModels.map(m => {
          const s = statuses[m.id] || {};
          // installed=false →「未下载」（置灰但可试选）；incomplete=true →「不完整」置灰不可选
          const label = m.name + (s.incomplete ? '（音色/文件不完整）' : (s.installed ? '' : '（未下载）'));
          const disabled = !!s.incomplete;
          return `<option value="${esc(m.id)}"${disabled ? ' disabled' : ''}>${esc(label)}</option>`;
        }).join('');
        // 保留用户当前选择：选中项存在且可用则还原，否则选第一个可用项
        const pick = [...sttEl.options].find(o => o.value === cur && !o.disabled);
        sttEl.value = pick ? pick.value : ([...sttEl.options].find(o => !o.disabled) || {}).value || '';
      }
      if (ttsEl) {
        const cur = ttsEl.value;
        ttsEl.innerHTML = ttsVoices.map(m => {
          const s = statuses[m.id] || {};
          const label = m.name + (s.incomplete ? '（音色文件不完整）' : (s.installed ? '' : '（未下载）'));
          const disabled = !!s.incomplete;
          // 🟡4（审查修复）：与 stt 分支对齐——id/label 经 esc() 再拼 innerHTML
          return `<option value="${esc(m.id)}"${disabled ? ' disabled' : ''}>${esc(label)}</option>`;
        }).join('');
        const pick = [...ttsEl.options].find(o => o.value === cur && !o.disabled);
        ttsEl.value = pick ? pick.value : ([...ttsEl.options].find(o => !o.disabled) || {}).value || '';
      }
      // 更新模型卡片标签：按 id 查 status 合并进卡片
      const grid = document.getElementById('model-grid');
      grid.querySelectorAll('.model-card').forEach(card => {
        const id = card.dataset.id;
        const s = statuses[id];
        const tag = card.querySelector('.model-installed-tag');
        // 2026-12-31：正在使用的 LLM 卡片标签是「● 当前使用」，不能被本函数改回「✅ 已下载」
        if (tag && s && !card.dataset.running && !tag.classList.contains('running')) {
          if (s.incomplete) tag.textContent = '⚠️ 不完整';
          else tag.textContent = s.installed ? '✅ 已下载' : '⏳ 未下载';
        }
      });
    }
  } catch (_) {}
}

document.querySelectorAll('.model-filter').forEach(b =>
  b.addEventListener('click', () => {
    document.querySelectorAll('.model-filter').forEach(x => x.classList.remove('active'));
    b.classList.add('active');
    modelFilter = b.dataset.kind;
    renderModels();
  }));
document.getElementById('btn-refresh-models').addEventListener('click', () => { loadModels(); checkModelStatus(); });
// 页面加载时自动拉模型库（之前只有刷新按钮才调 loadModels，
// 进设置页 #model-grid 一直是空的，看起来像下载页打不开）