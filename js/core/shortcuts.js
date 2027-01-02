/* SpeakThread — core/shortcuts.js（FEAT-06，M4）：全局快捷键 + 命令面板。
 * 单一 keydown 协调器（capture 阶段管 Esc 层级，bubble 阶段管其余键）：
 *   /        非输入框 → 聚焦聊天输入框或当前页搜索框
 *   Esc      关闭最上层弹层（drawer > sheet > modal > popover > notice）；
 *            无弹层且聊天生成中 → 取消生成
 *   Ctrl/⌘+K 命令面板（切页 / 切场景 / 开始复习 / 导出备份）
 *   Space/1/2 复习面板可见时：翻卡 / 认识 / 不认识（收编 M2 FIX-13.6 临时绑定）
 *   R        重播最后一条 AI 消息发音
 *   ?        快捷键帮助弹窗
 * 输入框（input/textarea/select/[contenteditable]）内除 Ctrl+K / Esc 外不响应。 */
import { closeTopModal, openModal } from './dom.js';
import { closeCourseDrawer } from '../pages/courses.js';
import {
  aiBusy, btnCancelLlm, chatSideEl, closeConfigSheet, closeDictPop, input as chatInput,
  replayLastAi, sceneChips,
} from '../pages/chat.js';
import { reviewPanel, reviewRunning } from '../pages/vocab.js';
import { dataExport, toggleTheme } from '../pages/settings.js';
import { listeningKeyAction } from '../pages/listening.js';
import { numbersKeyAction } from '../pages/numbers.js'; // v0.7.25（N1）：数字读法专项页专属键

const PAGES = [
  { id: 'home', label: '首页' }, { id: 'chat', label: 'AI 聊天' },
  { id: 'listening', label: '听读练习' },
  { id: 'courses', label: '情景课程' }, { id: 'vocab', label: '词汇卡' },
  { id: 'wordbook', label: '生词本' }, { id: 'history', label: '历史会话' },
  { id: 'settings', label: '设置' }, { id: 'backend', label: '后台' }, // 评审BUG-13（P2-4）
];

const inEditable = (e) => !!e.target.closest('input,textarea,select,[contenteditable]');
const activePage = () => {
  const p = document.querySelector('.page.active');
  return p ? p.id.replace('page-', '') : '';
};

// ---------- Esc：关闭最上层弹层（drawer > sheet > modal > popover > notice） ----------
function closeNoticeBar() {
  const bar = document.getElementById('notice-bar');
  if (!bar) return false;
  clearTimeout(bar._timer);
  bar.remove();
  return true;
}
function handleEsc() {
  // 1) 课程抽屉 2) 配置 sheet 3) 弹窗 4) 查词卡片 5) 顶部提示条
  const drawer = document.getElementById('course-drawer');
  if (drawer && drawer.classList.contains('open')) { closeCourseDrawer(); return true; }
  if (chatSideEl && chatSideEl.classList.contains('sheet-open')) { closeConfigSheet(); return true; }
  if (closeTopModal()) return true;
  if (document.querySelector('.dict-pop')) { closeDictPop(); return true; }
  if (closeNoticeBar()) return true;
  // 没有弹层：聊天生成中 = 取消生成
  if (activePage() === 'chat' && aiBusy) { btnCancelLlm.click(); return true; }
  return false;
}

// ---------- 命令面板 ----------
let paletteOpen = false;
let paletteItems = [];   // 当前过滤后可执行项
let paletteSel = 0;      // ↑↓ 选中下标
let paletteEl = null;

function allCommands() {
  const cmds = [];
  // 切页：点侧边栏 nav（goto 逻辑复用 main.js 的绑定，不直接引 main.js 避免循环）
  for (const p of PAGES) {
    cmds.push({ label: `跳到 · ${p.label}`, run: () => {
      const nav = document.querySelector(`.nav-item[data-page="${p.id}"]`);
      if (nav) nav.click();
    }});
  }
  // 切场景：按当前 DOM 里的（内置 + 自定义）chip 点击
  for (const chip of sceneChips.querySelectorAll('.scene-chip')) {
    cmds.push({ label: `切换到场景 · ${chip.textContent.trim()}`, run: () => chip.click() });
  }
  // 开始复习 / 导出备份
  cmds.push({ label: '开始词汇复习', run: () => {
    const nav = document.querySelector('.nav-item[data-page="vocab"]');
    if (nav) nav.click();
    const btn = document.getElementById('btn-review');
    if (btn && !btn.disabled) btn.click();
  }});
  cmds.push({ label: '导出完整备份（JSON）', run: () => dataExport() });
  // 评审BUG-13（P2-4）：结束会话 / 切换外观 两条命令
  cmds.push({ label: '结束当前会话（归档小结）', run: () => {
    const btn = document.getElementById('btn-end');
    if (btn) btn.click();
  }});
  cmds.push({ label: '切换深色 / 浅色主题', run: () => toggleTheme() });
  return cmds;
}

function closePalette() {
  if (!paletteEl) return;
  paletteOpen = false;
  paletteEl.remove();
  paletteEl = null;
}

function openPalette() {
  if (paletteOpen) { closePalette(); return; } // 再按一次 = 关闭
  paletteOpen = true;
  const wrap = document.createElement('div');
  wrap.id = 'cmd-palette';
  wrap.className = 'cmd-palette';
  wrap.innerHTML = `<div class="cmd-card">
    <input class="cmd-input" placeholder="输入关键词过滤命令…（↑↓ 选择，Enter 执行，Esc 关闭）" />
    <div class="cmd-list"></div>
    <div class="cmd-hint">Ctrl/⌘+K 打开 · 共 ${allCommands().length} 条命令</div>
  </div>`;
  document.body.appendChild(wrap);
  paletteEl = wrap;
  const inp = wrap.querySelector('.cmd-input');
  const list = wrap.querySelector('.cmd-list');
  const cmds = allCommands();
  const renderList = () => {
    const q = inp.value.trim().toLowerCase();
    paletteItems = q ? cmds.filter(c => c.label.toLowerCase().includes(q)) : cmds.slice();
    paletteSel = Math.min(paletteSel, Math.max(paletteItems.length - 1, 0));
    list.innerHTML = paletteItems.length
      ? paletteItems.map((c, i) => `<div class="cmd-item${i === paletteSel ? ' sel' : ''}" data-i="${i}">${c.label}</div>`).join('')
      : '<div class="cmd-empty">没有匹配的命令</div>';
  };
  const runSel = () => {
    const c = paletteItems[paletteSel];
    if (!c) return;
    closePalette();
    c.run();
  };
  renderList();
  inp.focus();
  inp.addEventListener('input', renderList);
  inp.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') { paletteSel = Math.min(paletteSel + 1, paletteItems.length - 1); renderList(); e.preventDefault(); }
    else if (e.key === 'ArrowUp') { paletteSel = Math.max(paletteSel - 1, 0); renderList(); e.preventDefault(); }
    else if (e.key === 'Enter') { runSel(); e.preventDefault(); }
  });
  list.addEventListener('click', e => {
    const item = e.target.closest('.cmd-item');
    if (!item) return;
    paletteSel = Number(item.dataset.i);
    runSel();
  });
  wrap.addEventListener('click', e => { if (e.target === wrap) closePalette(); });
}

// ---------- 快捷键帮助 ----------
const HELP_ROWS = [
  ['/', '聚焦聊天输入框 / 当前页搜索框'],
  ['Esc', '关闭最上层弹层；聊天生成中 = 取消生成'],
  ['Ctrl / ⌘ + K', '打开命令面板'],
  ['Space', '复习面板：翻卡'],
  ['1', '复习面板：认识'],
  ['2', '复习面板：不认识'],
  ['R', '重播最后一条 AI 消息发音；听读练习页 = 重播本句音频'],
  ['N', '听读练习页：换下一题'],
  ['?', '打开本帮助'],
];
export function openHelp() {
  const html = HELP_ROWS.map(([k, v]) => `<div class="help-row"><kbd>${k}</kbd><span>${v}</span></div>`).join('');
  openModal({ title: '快捷键', bodyHtml: `<div class="help-list">${html}</div>` });
}

// ---------- 主协调器 ----------
export function initShortcuts() {
  // Esc 用 capture 阶段统一协调——拦住冒泡，避免多个弹层监听同时触发
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      if (paletteOpen) { closePalette(); e.stopPropagation(); return; }
      const handled = handleEsc();
      if (handled) e.stopPropagation(); // 已协调关闭，阻止各弹层自己的 Esc 监听再关一层
    }
  }, true);

  document.addEventListener('keydown', e => {
    // Ctrl/⌘+K：命令面板（输入框内也生效）
    if ((e.ctrlKey || e.metaKey) && (e.key === 'k' || e.key === 'K')) {
      e.preventDefault();
      openPalette();
      return;
    }
    if (inEditable(e)) return; // 其余键在输入框内一律不响应
    // 复习面板可见：Space / 1 / 2
    if (reviewPanel && reviewPanel.style.display !== 'none' && reviewRunning) {
      const reveal = document.getElementById('btn-reveal');
      const know = document.getElementById('btn-know');
      const dont = document.getElementById('btn-dont-know');
      if (e.key === ' ' && reveal && reveal.style.display !== 'none') { e.preventDefault(); reveal.click(); return; }
      if (e.key === '1' && know && know.style.display !== 'none') { e.preventDefault(); know.click(); return; }
      if (e.key === '2' && dont && dont.style.display !== 'none') { e.preventDefault(); dont.click(); return; }
    }
    if (e.key === '/') {
      // 聊天页 → 聊天输入框；课程/词汇/生词本 → 各自搜索框
      const page = activePage();
      const target = page === 'chat' ? chatInput
        : page === 'courses' ? document.getElementById('course-search')
        : page === 'vocab' ? document.getElementById('vocab-search')
        : page === 'wordbook' ? document.getElementById('wb-search') : null;
      if (target) { e.preventDefault(); target.focus(); }
      return;
    }
    if (!e.ctrlKey && !e.metaKey && !e.altKey) {
      // 听读页专属键先处理：R = 重播本句音频 / N = 下一题（未加载/无题时放行给全局逻辑）
      if (activePage() === 'listening' && listeningKeyAction(e)) return;
      // v0.7.25（N1）：数字读法专项页同口径专属键
      if (activePage() === 'numbers' && numbersKeyAction(e)) return;
      if (e.key === 'r' || e.key === 'R') { replayLastAi(); return; }
    }
    if (e.key === '?') { e.preventDefault(); openHelp(); }
  });
}