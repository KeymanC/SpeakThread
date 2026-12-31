/* SpeakThread — FEAT-07（M4）：学习周报。
 * 数据源后端 /api/stats（progress.history 聚合，FIX-12 同源）；
 * 前端只做展示：内联 SVG 柱状图（零依赖）+ 目标线 + 聚合数据 chips。
 * NF-05（pm-round3 M4）：加两张分布小表——练习按场景分布（后端 /api/chats 归档
 * 的 scene+turns，startedAt 落在区间内）、听读按分类分布（FIX-03：后端 progress.json
 * listenCats 同源，降级 ll-listen-cats-v1 本地镜像）；无数据显示占位文案。
 * 入口：首页 Daily Goal 卡的「查看周报 →」按钮（index.html #btn-report）。 */
import { openModal, esc, toast } from '../core/dom.js';
import { TIMEOUT } from '../core/api.js';
import { loadVoiceSettings } from './settings.js';
import { backendOnline } from '../services/models.js';
import { fmtLocalDate } from '../services/progress.js';
import { LISTEN_CATS_KEY as CATS_KEY } from '../core/store.js'; // MU-3：镜像键按登录用户命名空间

const CAT_NAMES = { daily: '日常', travel: '出行', work: '职场', life: '生活', study: '学习' };

// 与 #set-goal 选项一一对应（10/25/45 分钟）
const GOAL_MINS = [10, 25, 45];
let range = 7; // 默认最近 7 天

function goalMins() {
  const idx = Math.min(Math.max(loadVoiceSettings().goal, 0), GOAL_MINS.length - 1);
  return GOAL_MINS[idx];
}

function fmtDay(iso) {
  const d = new Date(iso + 'T00:00:00');
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

/* SVG 柱状图：基线在 y=100，日期标签在下方；goal 线虚线画出。
 * 柱子颜色走 CSS 类（style.css 里用 var(--accent)），深浅色主题都适配。
 * NEW-02：每根柱子带 data-date，点击可钻取当日明细（openReport 里挂监听）。 */
function svgChart(days, goal) {
  const w = 300, H = 100, pad = 6, labelY = H + 12;
  const max = Math.max(goal * 1.1, ...days.map(d => d.mins), 1);
  const bw = (w - pad * 2) / days.length;
  const yGoal = H - (goal / max) * (H - 16);
  const bars = days.map((d, i) => {
    const x = pad + i * bw + Math.min(2, bw * 0.1);
    const bh = d.mins > 0 ? Math.max(3, (d.mins / max) * (H - 16)) : 0;
    const cls = d.goalMet ? 'bar bar-ok' : (d.mins > 0 ? 'bar' : 'bar bar-zero');
    const tip = `${d.date.slice(5)}：${d.mins} 分钟 · ${d.rounds} 轮 · 复习 ${(d.rounds_vocab ?? d.sets) || 0} 轮${d.goalMet ? '（达标）' : ''}`;
    const rect = bh > 0
      ? `<rect class="${cls} bar-click" data-date="${d.date}" x="${x.toFixed(1)}" y="${(H - bh).toFixed(1)}" width="${Math.max(bw - 4, 1).toFixed(1)}" height="${bh.toFixed(1)}" rx="1.5"><title>${esc(tip)}</title></rect>`
      : `<rect class="bar-zero bar-click" data-date="${d.date}" x="${x.toFixed(1)}" y="${H - 2}" width="${Math.max(bw - 4, 1).toFixed(1)}" height="2" rx="1"><title>${esc(tip)}</title></rect>`;
    const every = days.length > 14 ? 5 : 1; // 30 天视图隔 5 天标一个日期，避免挤
    const label = (i % every === 0 || i === days.length - 1)
      ? `<text class="bar-label" x="${(x + bw / 2 - 2).toFixed(1)}" y="${labelY}" text-anchor="middle">${fmtDay(d.date)}</text>`
      : '';
    return rect + label;
  }).join('');
  return `<svg class="report-chart" viewBox="0 0 ${w} ${labelY + 4}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="每日学习分钟柱状图">` +
    `<line class="goal-line" x1="${pad}" x2="${w - pad}" y1="${yGoal.toFixed(1)}" y2="${yGoal.toFixed(1)}" stroke-dasharray="4 3"/>` +
    `<text class="goal-label" x="${w - pad}" y="${(yGoal - 4).toFixed(1)}" text-anchor="end">目标 ${goal} 分钟</text>` +
    bars + `</svg>`;
}

function statsHtml(s) {
  const t = s.totals || {}, st = s.streak || {};
  const chips = [
    `⏱️ 累计 ${t.mins || 0} 分钟`,
    `💬 ${t.rounds || 0} 轮对话`,
    // FIX-17：sets 语义=复习轮数 → 文案统一「复习 X 轮」（rounds_vocab 优先，兼容 sets）
    `📚 复习 ${(t.rounds_vocab ?? t.sets) || 0} 轮`,
    `✅ ${t.activeDays || 0} 天有学习`,
    `🔥 连续打卡 ${st.current || 0} 天（最长 ${st.longest || 0} 天）`,
  ];
  return `<div class="goal-chips report-chips">${chips.map(c => `<span class="chip">${esc(c)}</span>`).join('')}</div>`;
}

async function fetchStats(rng) {
  const r = await fetch(`/api/stats?range=${rng}&goal=${goalMins()}`, { signal: AbortSignal.timeout(TIMEOUT.progress) });
  if (!r.ok) throw new Error(`stats ${r.status}`);
  return await r.json();
}

// ---------- NF-05：两张分布小表 ----------
// 后端归档列表（GET /api/chats?limit=500，slim 带 scene/startedAt/turns/fixes）。
// NEW-02：拉一次供场景分布 + 日钻取共用；失败/未连接 → null。
async function fetchChats() {
  if (!backendOnline) return null;
  try {
    const r = await fetch('/api/chats?limit=500', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (!r.ok) return null;
    const d = await r.json();
    return d.chats || [];
  } catch { return null; }
}
// 练习按场景分布：startedAt 落在最近 rng 天内的会话按场景累计轮数。
function sceneDist(chats, rng) {
  if (chats === null) return null;
  const cutoff = Date.now() - rng * 86400000;
  const byScene = {};
  let total = 0;
  for (const c of chats) {
    const started = Number(c.startedAt || 0);
    if (!started || started < cutoff) continue;
    const scene = String(c.scene || '').trim() || '（未标场景）';
    const turns = Number(c.turns || 0) || 1; // 轮数缺失按 1 轮计（归档必有一次会话）
    byScene[scene] = (byScene[scene] || 0) + turns;
    total += turns;
  }
  if (!total) return [];
  return Object.entries(byScene).sort((a, b) => b[1] - a[1]);
}
// 拉一次 progress lite（listenCats/listenDone 同源），NEW-02 日钻取共用
async function fetchProgressLite() {
  try {
    const r = await fetch('/api/progress?lite=1', { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (!r.ok) return null;
    const j = await r.json();
    return (j && j.progress) || null;
  } catch { return null; }
}
// 听读按分类分布：FIX-03（评审 F-3）改为后端同源——progress.json listenCats（与听读页写入同链路）；
// 后端字段缺失/请求失败 → 降级读 ll-listen-cats-v1 本地镜像（旧数据兜底）
function listenCatsDist(prog, rng) {
  let d = {};
  const cats = ((prog || {}).listenCats);
  if (cats && typeof cats === 'object') d = cats; // 后端同源数据可用
  if (!Object.keys(d).length) {
    try { d = JSON.parse(localStorage.getItem(CATS_KEY) || '{}'); } catch { d = {}; }
  }
  const s = new Date(); s.setDate(s.getDate() - (rng - 1));
  const start = fmtLocalDate(s); // 含今天的最近 rng 天
  const byCat = {};
  let total = 0;
  for (const [date, cats] of Object.entries(d)) {
    if (date < start) continue;
    for (const [cat, n] of Object.entries(cats || {})) {
      const v = Number(n || 0);
      if (v <= 0) continue;
      byCat[cat] = (byCat[cat] || 0) + v;
      total += v;
    }
  }
  if (!total) return [];
  return Object.entries(byCat).sort((a, b) => b[1] - a[1])
    .map(([cat, n]) => [CAT_NAMES[cat] || cat, n]);
}
// 分布小表渲染：rows=null 后端不可用 / [] 无数据 → 占位文案；有数据按条数画比例条
function distBlock(title, rows, unit, unavailableText, emptyText) {
  let inner;
  if (rows === null) inner = `<p class="report-dist-empty">${esc(unavailableText)}</p>`;
  else if (!rows.length) inner = `<p class="report-dist-empty">${esc(emptyText)}</p>`;
  else {
    const max = Math.max(...rows.map(r => r[1]));
    inner = '<table class="report-dist-table">' + rows.map(([k, n]) =>
      `<tr><td class="rd-key">${esc(k)}</td><td class="rd-num">${n} ${esc(unit)}</td>` +
      `<td class="rd-bar"><i style="width:${Math.max(4, Math.round(n / max * 100))}%"></i></td></tr>`
    ).join('') + '</table>';
  }
  return `<div class="report-dist-block"><h4>${esc(title)}</h4>${inner}</div>`;
}

// ---------- NEW-02：日钻取 + Markdown 导出 ----------
// 点柱状图任一根柱子 → 当日明细弹窗（会话归档 + 听读记录 + 返回周报按钮）。
function fmtClock(ms) {
  const d = new Date(ms);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}
async function openDayDetail(date, dayRec, chats, prog) {
  const d0 = new Date(date + 'T00:00:00').getTime();
  const d1 = d0 + 86400000;
  const dayChats = (chats || []).filter(c => {
    const t = Number(c.startedAt || 0);
    return t >= d0 && t < d1;
  }).sort((a, b) => Number(a.startedAt || 0) - Number(b.startedAt || 0));
  const listen = ((prog || {}).listenDone || {})[date] || 0;
  const cats = ((prog || {}).listenCats || {})[date] || {};
  const catParts = Object.entries(cats).filter(([, n]) => n > 0)
    .map(([cat, n]) => `${CAT_NAMES[cat] || cat} ${n} 句`);
  const rows = [];
  rows.push(`<div class="report-day-summary">⏱️ ${dayRec.mins || 0} 分钟 · 💬 ${dayRec.rounds || 0} 轮对话 · 📚 复习 ${(dayRec.rounds_vocab ?? dayRec.sets) || 0} 轮${dayRec.goalMet ? ' · ✅ 达标' : ''}${listen ? ` · 🎧 听读 ${listen} 句${catParts.length ? '（' + catParts.join('、') + '）' : ''}` : ''}</div>`);
  if (!dayChats.length) {
    rows.push(`<p class="report-dist-empty">${chats === null ? '后端未连接，无法查看当日会话明细' : '这天没有会话归档'}</p>`);
  } else {
    rows.push('<table class="report-dist-table"><thead><tr><th>时间</th><th>场景</th><th>轮数</th><th>纠错</th></tr></thead>' +
      dayChats.map(c => {
        const t = Number(c.startedAt || 0);
        const scene = String(c.scene || '').trim() || '（未标场景）';
        const turns = Number(c.turns || 0) || 1;
        const fixes = Array.isArray(c.fixes) ? c.fixes.length : 0;
        return `<tr><td class="rd-key">${t ? fmtClock(t) : '—'}</td><td class="rd-key">${esc(scene)}</td>` +
          `<td class="rd-num">${turns} 轮</td><td class="rd-num">${fixes ? fixes + ' 处' : '—'}</td></tr>`;
      }).join('') + '</table>');
  }
  openModal({
    title: `📅 ${fmtDay(date)} 学习明细`,
    bodyHtml: rows.join('') + `<div class="report-range"><button class="btn btn-ghost btn-sm" id="btn-day-back">← 返回周报</button></div>`,
  });
  const back = document.getElementById('btn-day-back');
  if (back) back.addEventListener('click', () => openReport(range));
}

function buildMarkdown(data, sceneRows, catRows, rng) {
  const t = data.totals || {}, st = data.streak || {};
  const L = [];
  L.push(`# SpeakThread 学习周报（最近 ${rng} 天）`);
  L.push('');
  L.push(`- 生成日期：${fmtLocalDate(new Date())}`);
  L.push(`- 每日目标：${data.goal || goalMins()} 分钟`);
  L.push(`- 累计学习：${t.mins || 0} 分钟 / ${t.rounds || 0} 轮对话 / 复习 ${(t.rounds_vocab ?? t.sets) || 0} 轮`);
  L.push(`- 有学习天数：${t.activeDays || 0} 天 · 连续打卡：${st.current || 0} 天（最长 ${st.longest || 0} 天）`);
  L.push('');
  L.push('## 每日明细');
  L.push('');
  L.push('| 日期 | 分钟 | 对话轮数 | 复习轮 | 达标 |');
  L.push('| --- | ---: | ---: | ---: | :---: |');
  for (const d of data.days || []) L.push(`| ${d.date} | ${d.mins} | ${d.rounds} | ${(d.rounds_vocab ?? d.sets) || 0} | ${d.goalMet ? '✅' : '—'} |`);
  L.push('');
  if (sceneRows && sceneRows.length) {
    L.push('## 练习按场景分布');
    L.push('');
    L.push('| 场景 | 轮数 |');
    L.push('| --- | ---: |');
    for (const [k, n] of sceneRows) L.push(`| ${k} | ${n} |`);
    L.push('');
  } else {
    L.push(sceneRows === null ? '## 练习按场景分布\n\n（后端未连接，暂无数据）\n' : '## 练习按场景分布\n\n（这段时间没有会话归档）\n');
  }
  if (catRows && catRows.length) {
    L.push('## 听读按分类分布');
    L.push('');
    L.push('| 分类 | 句数 |');
    L.push('| --- | ---: |');
    for (const [k, n] of catRows) L.push(`| ${k} | ${n} |`);
    L.push('');
  } else {
    L.push('## 听读按分类分布\n\n（这段时间没有听读记录）\n');
  }
  return L.join('\n');
}

function downloadMarkdown(text, rng) {
  const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `SpeakThread-学习周报-${fmtLocalDate(new Date())}-最近${rng}天.md`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
  toast('周报已导出为 Markdown 文件', 'success');
}

/* 打开周报弹窗。openModal 是只读卡片（无 onConfirm）；range 切换按钮在 bodyHtml 里，
 * 打开后再挂监听——点另一个区间会用新数据重开弹窗（activeModalCloser 自动替换旧的）。
 * NEW-02：加「导出 Markdown」按钮 + 柱状图点击日钻取（chats/progress 各拉一次共用）。 */
export async function openReport(rng) {
  rng = rng || range;
  let data;
  try {
    data = await fetchStats(rng);
  } catch (_) {
    toast('周报加载失败：后端未连接', 'error', { actionText: '重试', onAction: () => openReport(rng) });
    return;
  }
  const days = data.days || [];
  // NF-05：两张分布小表（场景来自后端归档、听读分类同源）；NEW-02 数据拉一次共用
  const chats = await fetchChats();
  const prog = await fetchProgressLite();
  const sceneRows = sceneDist(chats, rng);
  const catRows = listenCatsDist(prog, rng); // FIX-03：后端同源（内部降级本地镜像）
  const body =
    `<div class="report-range">` +
    [7, 30].map(n => `<button class="btn btn-ghost btn-sm report-range-btn${n === rng ? ' on' : ''}" data-range="${n}">最近 ${n} 天</button>`).join('') +
    `<button class="btn btn-ghost btn-sm report-range-btn" id="btn-report-export">📥 导出 Markdown</button>` +
    `</div>` +
    svgChart(days, data.goal || goalMins()) +
    `<p class="report-hint">点击柱状图的柱子可查看当日明细</p>` +
    statsHtml(data) +
    `<div class="report-dist">` +
    distBlock(`🗣️ 练习按场景分布（最近 ${rng} 天）`, sceneRows, '轮', '后端未连接，场景分布暂不可用', '这段时间还没有会话归档') +
    distBlock(`🎧 听读按分类分布（最近 ${rng} 天）`, catRows, '句', '暂无数据源', '这段时间还没做听读跟读') +
    `</div>`;
  openModal({ title: '📈 学习周报', bodyHtml: body });
  const card = document.querySelector('#modal-mask .modal-card');
  const btns = card ? card.querySelectorAll('[data-range]') : [];
  btns.forEach(b => b.addEventListener('click', () => {
    const n = Number(b.dataset.range);
    if (n !== rng) { range = n; openReport(n); }
  }));
  const exportBtn = document.getElementById('btn-report-export');
  if (exportBtn) exportBtn.addEventListener('click', () => downloadMarkdown(buildMarkdown(data, sceneRows, catRows, rng), rng));
  const bars = card ? card.querySelectorAll('.bar-click') : [];
  const recByDate = {};
  for (const d of days) recByDate[d.date] = d;
  bars.forEach(b => b.addEventListener('click', () => openDayDetail(b.dataset.date, recByDate[b.dataset.date] || {}, chats, prog)));
}

// 入口挂载：首页 Daily Goal 卡按钮（index.html 静态元素，module 脚本天然在 DOM 后就绪）
const btnReport = document.getElementById('btn-report');
if (btnReport) btnReport.addEventListener('click', () => openReport(range));