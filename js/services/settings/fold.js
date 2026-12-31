/* SpeakThread — F2 拆分（2026-12-30）：设置页分区折叠（BUG-10 Sprint 1），从 js/pages/settings.js 原样搬运。
   纯结构搬运：逻辑逐字等价。折叠状态按卡（id 或标题文本）持久化到 localStorage，刷新后保持。 */
import { NS } from '../../core/store.js';
import { esc } from '../../core/dom.js';

// 每个 .settings-card 头部加「折叠/展开」按钮；无 .settings-head 的卡（语音卡/本地 AI 卡）
// 由 JS 补一个标题头。折叠状态按卡（id 或标题文本）持久化到 localStorage，刷新后保持。
const FOLD_KEY = NS + 'settings-fold';
const FOLD_TITLES = {
  'voice-settings-card': '🎧 语音与学习',
  'local-ai-card': '🖥️ 本地模型服务', // FIX-R2-15：同 index.html h3 口径
};
function loadFoldState() {
  try { return JSON.parse(localStorage.getItem(FOLD_KEY) || '{}'); } catch (_) { return {}; }
}
function saveFoldState(s) { localStorage.setItem(FOLD_KEY, JSON.stringify(s)); }
export function initSettingsFold() {
  const state = loadFoldState();
  document.querySelectorAll('#page-settings .settings-card').forEach((card, i) => {
    let head = card.querySelector('.settings-head');
    if (!head) {
      // 无标题头的卡（语音卡 / 本地 AI 卡）：补一个
      head = document.createElement('div');
      head.className = 'settings-head fold-head';
      head.innerHTML = `<h3>${esc(FOLD_TITLES[card.id] || '设置分区')}</h3>`;
      card.prepend(head);
    }
    const key = card.id || (head.querySelector('h3') || {}).textContent?.trim() || `card-${i}`;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-ghost btn-sm fold-btn';
    btn.setAttribute('aria-label', '折叠/展开此分区');
    const apply = collapsed => {
      card.classList.toggle('is-collapsed', collapsed);
      btn.textContent = collapsed ? '▸ 展开' : '▾ 折叠';
      btn.setAttribute('aria-expanded', String(!collapsed));
    };
    const start = !!state[key];
    apply(start);
    btn.addEventListener('click', () => {
      const collapsed = !card.classList.contains('is-collapsed');
      apply(collapsed);
      const s = loadFoldState();
      s[key] = collapsed;
      saveFoldState(s);
    });
    head.appendChild(btn);
  });
}
initSettingsFold(); // index.html 为静态 DOM，模块求值时即可绑定
