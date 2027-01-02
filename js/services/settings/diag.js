/* SpeakThread — js/services/settings/diag.js（v0.7.25，审计 N4，§3.25）：诊断面板。
 * 职责：设置页「📊 诊断」Tab——进 Tab 自动拉 /api/health 的 metrics 并渲染：
 *   ① grammar：纠错引擎健康度（clean/issue/unverified/llm_error/guard_dropped/…）
 *   ② report_tips：复盘建议降级次数 + 按原因分布
 *   ③ dict_sentenceSense：语境选义来源分布（离线规则 / 模型选义 / 兜底）
 *   ④ dict_feedback：用户标记「释义不对」计数
 * 「一键重试」= 对最近一次降级复盘重跑（POST /api/chats/{id}/report，force:true）。
 * 设计约束：只展示计数（不泄露内部路径/内容）；文案全部由前端生成。
 * 接线：js/pages/settings.js 的 onSettingsTab('diag') 调 renderDiag()。 */
import { toast } from '../../core/dom.js';
import { TIMEOUT } from '../../core/api.js';
import { llmConfig } from '../llm.js';

const esc = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

// 降级原因 → 用户可读文案（枚举与后端 report_tips.py 的 TIPS_DEGRADE_REASONS 对齐）
const REASON_LABEL = {
  LLM_UNAVAILABLE: '本地模型不可用或超时',
  LLM_OUTPUT_UNPARSEABLE: '模型输出不是合法 JSON',
  LLM_TIPS_REJECTED: '建议没通过校验（编造或空话被丢弃）',
  UNKNOWN: '未知原因',
};

function n(v) { return Number(v) || 0; }

function grammarBlock(gm) {
  const since = gm.since ? `（自 ${esc(gm.since)} 起）` : '';
  const rows = [
    ['正常通过', n(gm.clean)],
    ['发现并修正', n(gm.issue)],
    ['没把握（不纠）', n(gm.unverified)],
    ['模型调用失败', n(gm.llm_error)],
    ['护栏拦截', n(gm.guard_dropped)],
    ['核验拒绝', n(gm.verify_rejected) + n(gm.postcheck_rejected)],
  ];
  return rows.map(([k, v]) => `<div class="diag-row"><span>${esc(k)}</span><b>${v}</b></div>`).join('')
    + `<div class="diag-note">${since} 计数自本次后端启动起累计。</div>`;
}

function tipsBlock(rt) {
  const by = rt.byReason || {};
  const keys = Object.keys(by);
  const head = `<div class="diag-row"><span>降级次数</span><b>${n(rt.degraded)}</b></div>`;
  if (!keys.length) return head + '<div class="diag-note">还没有发生降级（或后端刚重启）。</div>';
  return head + keys.map(k =>
    `<div class="diag-row"><span>${esc(REASON_LABEL[k] || k)}</span><b>${n(by[k])}</b></div>`).join('');
}

function senseBlock(ds) {
  const rows = [['离线规则命中', n(ds.hint)], ['模型选义', n(ds.llm)], ['兜底第一义项', n(ds.default)]];
  return rows.map(([k, v]) => `<div class="diag-row"><span>${esc(k)}</span><b>${v}</b></div>`).join('');
}

// 「一键重试」：找最近一条降级复盘 → force 重跑；成功/失败都回 toast 并刷新面板
async function retryLatestDegraded(btn) {
  if (!btn) return;
  btn.disabled = true; btn.textContent = '⏳ 重跑中…';
  try {
    const r = await fetch('/api/chats?limit=50', { signal: AbortSignal.timeout(TIMEOUT.reviews) });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const d = await r.json();
    const chats = Array.isArray(d.chats) ? d.chats : [];
    const target = chats.find(c => c.report && c.report.degraded);
    if (!target) { toast('没有降级复盘可重试（或历史里已无降级记录）', 'info'); return; }
    const cfg = await llmConfig();
    const r2 = await fetch(`/api/chats/${encodeURIComponent(target.id)}/report`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: cfg.endpoint, backend: cfg.backend, model: cfg.model, force: true }),
      signal: AbortSignal.timeout(TIMEOUT.llm),
    });
    const d2 = await r2.json().catch(() => ({}));
    if (r2.ok && d2.report && !d2.report.degraded) {
      toast('✅ 已重跑复盘，这次没有降级', 'success');
    } else if (r2.ok && d2.report && d2.report.degraded) {
      toast(`⚠️ 重跑后仍降级：${REASON_LABEL[d2.report.reason] || d2.report.reason || '未知原因'}`, 'warn');
    } else {
      toast('⚠️ 重跑失败：' + (d2.error || `HTTP ${r2.status}`), 'error');
    }
  } catch (e) {
    toast('⚠️ ' + e.message, 'error');
  } finally {
    btn.disabled = false; btn.textContent = '🔁 重试最近一次降级复盘';
    renderDiag(); // 计数已变化 → 刷新面板
  }
}

export function renderDiag() {
  const box = document.getElementById('diag-report');
  if (!box) return;
  box.innerHTML = '加载中…';
  fetch('/api/health', { signal: AbortSignal.timeout(TIMEOUT.health) })
    .then(r => r.ok ? r.json() : null)
    .then(h => {
      if (!h) { box.innerHTML = '<div class="diag-note">后端未连接，无法读取诊断数据。请先启动后端再进本页。</div>'; return; }
      const m = h.metrics || {};
      box.innerHTML =
        `<div class="diag-group"><h4>🔧 纠错引擎健康度</h4>${grammarBlock(m.grammar || {})}</div>` +
        `<div class="diag-group"><h4>💡 复盘建议</h4>${tipsBlock(m.report_tips || {})}</div>` +
        `<div class="diag-group"><h4>📖 语境选义</h4>${senseBlock(m.dict_sentenceSense || {})}</div>` +
        `<div class="diag-group"><h4>👎 查词反馈</h4>` +
        `<div class="diag-row"><span>已标记「释义不对」的词</span><b>${n((m.dict_feedback || {}).marked)}</b></div></div>`;
    })
    .catch(() => { box.innerHTML = '<div class="diag-note">读取诊断数据失败，请稍后再试。</div>'; });
}

// 手动刷新 + 一键重试（监听只挂一次；DOM 由 index.html 静态提供）
let _bound = false;
function bindDiag() {
  if (_bound) return;
  _bound = true;
  const refresh = document.getElementById('diag-refresh-btn');
  const retry = document.getElementById('diag-retry-btn');
  if (refresh) refresh.addEventListener('click', () => renderDiag());
  if (retry) retry.addEventListener('click', () => retryLatestDegraded(retry));
}
bindDiag();