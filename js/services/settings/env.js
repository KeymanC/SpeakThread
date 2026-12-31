/* SpeakThread — 环境检测与自动修复（2026-12-30 新增）。
   职责：设置页独立「🩺 环境检测」Tab 的体检卡片——
   ① 进入 Tab 自动 GET /api/env/check 渲染体检报告（Python / 依赖 / CUDA / llama.cpp / 模型）；
   ② 「重新检测」手动刷新；③ 有缺失项时显示「一键修复」按钮，POST /api/env/repair
   （后端走清华镜像 pip 安装缺失依赖，超时 300s），完成后自动重检并刷新报告。
   设计约束：只读展示 + 修复走后端，前端不拼 pip 命令；报告文案全部来自后端 JSON。 */
import { toast, setNotice } from '../../core/dom.js';
import { TIMEOUT } from '../../core/api.js';

let lastReport = null; // 最近一次体检报告（repair 后重检用同一渲染路径）

// ---------- 小工具 ----------
const esc = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const ok = s => `<span style="color:#2e7d32;">${s}</span>`;
const bad = s => `<span style="color:#c62828;font-weight:600;">${s}</span>`;
const warn = s => `<span style="color:#b26a00;">${s}</span>`;

function row(label, stateHtml, detail) {
  // FIX-R2-16：标签不缩、状态值不逐字折行（「已装」曾被拆成两行）；
  // FIX-R3-11：长路径/说明单行省略（原来 CUDA 路径被竖排折成 5 行），悬浮 title 看全文
  return `<div style="display:flex;gap:8px;align-items:baseline;">`
    + `<span style="min-width:110px;color:#888;flex-shrink:0;">${esc(label)}</span>`
    + `<span style="flex-shrink:0;white-space:nowrap;">${stateHtml}</span>`
    + (detail ? `<span title="${esc(detail)}" style="color:#aaa;font-size:12px;min-width:0;flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(detail)}</span>` : '')
    + `</div>`;
}

// ---------- 渲染体检报告 ----------
function renderReport(r) {
  const lines = [];
  const missing = [];

  // 1. Python
  if (r.python?.exists) {
    const ver = (r.python.version || '').replace('Python ', '');
    const verOk = /^3\.13\./.test(ver);
    lines.push(row('Python', verOk ? ok(`✓ ${ver}`) : warn(`⚠ ${ver || '版本未知'}`), verOk ? '' : '建议 3.13.x'));
  } else {
    lines.push(row('Python', bad('✗ 未找到'), '请先运行 env/setup.ps1'));
    missing.push('python');
  }

  // 2. 核心依赖
  const core = r.packages?.core || [];
  const coreBad = core.filter(p => !p.importable);
  lines.push(row('核心依赖',
    coreBad.length === 0 ? ok(`✓ ${core.length}/${core.length} 可加载`)
      : bad(`✗ 缺 ${coreBad.length} 个`),
    coreBad.length ? coreBad.map(p => p.name).join('、') : ''));
  core.forEach(p => {
    if (!p.importable) lines.push(row(`　${p.name}`, bad('✗ 无法加载'), p.error ? p.error.slice(0, 60) : ''));
    else lines.push(row(`　${p.name}`, ok(p.version ? `✓ ${esc(p.version)}` : '✓ 已安装（版本未知）')));
  });

  // 3. CUDA（nvidia pip wheels + 系统 Toolkit / GPU）
  // optionalBad 须在分支外统一定义（healthy 判断与修复按钮显隐在 if/else 之外也要用）
  const optionalBad = (r.packages?.optional || []).filter(p => !p.installed);
  const c = r.cuda || {};
  if (!c.nvidia_smi) {
    lines.push(row('GPU/CUDA', warn('⚠ 未检测到 NVIDIA 显卡'), '将自动使用 CPU 模式（语音识别稍慢）'));
  } else {
    const gpuMem = c.gpu_memory_mb ? `${(c.gpu_memory_mb / 1024).toFixed(1)}GB` : '';
    lines.push(row('显卡', ok(`✓ ${esc(c.gpu_name || 'NVIDIA GPU')}${gpuMem ? '（' + gpuMem + '）' : ''}`)));
    const pipState = optionalBad.length === 0
      ? ok('✓ cuBLAS/cuDNN 已装')
      : bad(`✗ 缺 ${optionalBad.map(p => p.name).join('、')}`);
    lines.push(row('CUDA 运行库', pipState, c.message || ''));
    lines.push(row('GPU 可用性', c.cuda_ready ? ok('✓ 就绪') : warn('⚠ 未就绪'), ''));
  }

  // 4. llama.cpp 可执行文件
  const l = r.llama_cpp || {};
  const llamaState = (l.cuda_exists || l.cpu_exists)
    ? ok(`✓ ${l.cuda_exists ? 'CUDA 版' : 'CPU 版'}`)
    : bad('✗ 未找到');
  lines.push(row('llama.cpp', llamaState, l.cuda_exists || l.cpu_exists ? '' : '重新解压 llama.cpp 目录'));
  if (!l.cuda_exists && !l.cpu_exists) missing.push('llama_cpp');

  // 5. 模型文件
  // 2026-12-31（P2-3）：只把「必装缺失」算 ⚠；可选模型（whisper-tiny / amy / alan 等）未下载只灰字提示
  const m = r.models || {};
  const label = { llm: '大语言模型', stt: '语音识别', tts: '语音合成' };
  ['llm', 'stt', 'tts'].forEach(k => {
    const info = m[k] || {};
    const miss = info.missing || [];
    const optMiss = info.optional_missing || [];
    // 2026-12-31（P2 口径统一）：missing_reasons 带每个缺失项的原因
    // （未下载 / 文件不完整请重新下载 / 缺配套文件等），灰字里展示
    const state = miss.length === 0 ? ok(`✓ 齐全（${(info.present || []).length} 个）`) : warn(`⚠ 缺 ${miss.length} 个`);
    const detail = miss.length ? miss.map(x => `${x}${info.missing_reasons?.[x] ? `（${info.missing_reasons[x]}）` : ''}`).join('、')
      : (optMiss.length ? `可选未下载：${optMiss.join('、')}（不影响使用）` : '');
    lines.push(row(label[k], state, detail));
    if (k === 'llm' && miss.length) {
      // 2GB 大模型不自动修复：提示走模型库
      lines.push(row('　修复方式', warn('⬇ 请到「模型库」Tab 下载'), ''));
    }
  });

  // 汇总
  const depMissing = (r.missing_packages || []).length > 0 || missing.some(x => ['python', 'llama_cpp'].includes(x));
  const html = lines.join('');
  const reportEl = document.getElementById('env-report');
  const statusEl = document.getElementById('env-status');
  const repairBtn = document.getElementById('env-repair-btn');
  if (reportEl) reportEl.innerHTML = html;
  if (statusEl) {
    const healthy = !depMissing && !coreBad.length && (!c.nvidia_smi || optionalBad.length === 0);
    statusEl.innerHTML = healthy
      ? '<span class="dot" style="background:#2e7d32;"></span>环境正常'
      : '<span class="dot" style="background:#c62828;"></span>有缺失项';
  }
  // 依赖缺失才显示一键修复按钮（模型缺失走模型库，不在这里修）
  if (repairBtn) repairBtn.style.display = (coreBad.length || (c.nvidia_smi && optionalBad.length)) ? '' : 'none';
}

// ---------- 检测 ----------
// force=true 走 ?force=1 绕过 60s 后端缓存（FIX-R2-20）：「重新检测」按钮必须实时，
// Tab 首次进入用缓存口径（第二次进入 <50ms）
export async function checkEnv(force = false) {
  const statusEl = document.getElementById('env-status');
  const reportEl = document.getElementById('env-report');
  if (statusEl) statusEl.innerHTML = '<span class="dot"></span>检测中…';
  try {
    const url = force ? '/api/env/check?force=1' : '/api/env/check';
    const r = await fetch(url, { signal: AbortSignal.timeout(TIMEOUT.envCheck) });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    lastReport = data;
    renderReport(data);
  } catch (e) {
    if (statusEl) statusEl.innerHTML = '<span class="dot" style="background:#c62828;"></span>检测失败';
    if (reportEl) reportEl.innerHTML = `检测失败：${esc(e.message)}（后端未运行？先运行 start.bat）`;
  }
}

// ---------- 一键修复（pip 安装缺失依赖，可能耗时几分钟） ----------
export async function repairEnv() {
  const btn = document.getElementById('env-repair-btn');
  const reportEl = document.getElementById('env-report');
  if (btn) { btn.disabled = true; btn.textContent = '🔧 修复中…（可能需要几分钟）'; }
  setNotice('正在安装缺失的依赖（清华镜像源），期间请勿关闭页面…');
  try {
    const r = await fetch('/api/env/repair', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
      signal: AbortSignal.timeout(TIMEOUT.envRepair),
    });
    const d = await r.json();
    if (!r.ok) {
      toast(`修复失败：${d.error || `HTTP ${r.status}`}`, 'error');
      return;
    }
    if (d.repaired) {
      toast('✅ 依赖修复完成', 'success');
      await checkEnv(); // 修复后自动重检
      setNotice('');
    } else {
      toast(d.message || '所有依赖已齐全，无需修复', 'info');
      await checkEnv();
    }
  } catch (e) {
    toast(`修复请求失败：${e.message}`, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔧 一键修复'; }
  }
}

// ---------- 模块求值即接线（按钮监听，照 voice.js/fold.js 的模块模式） ----------
const checkBtn = document.getElementById('env-check-btn');
if (checkBtn) checkBtn.addEventListener('click', () => checkEnv(true)); // FIX-R2-20：手动重检绕过 60s 缓存
const repairBtn = document.getElementById('env-repair-btn');
if (repairBtn) repairBtn.addEventListener('click', () => repairEnv());

// 首次加载：若当前设置页就在「环境检测」Tab 且有报告缓存则直接渲染，
// 否则等 onSettingsTab 触发（见 pages/settings.js）。