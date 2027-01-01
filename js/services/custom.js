/* SpeakThread — services/custom.js（FEAT-08，M4）：自定义场景。
 * 2026-12-29：角色概念整体移除（需求原文第19行）——自定义角色（persona）下线，
 * 只保留自定义场景（scene）。后端 data/custom_agents.json + GET/POST/DELETE /api/custom。
 * 追加的 DOM 复用 chat/scene.js 的 selectSceneEl（选中/归档/恢复会话同一套流程）。
 * 无循环依赖：本模块只被 main.js 引用（初始化），依赖 chat/scene/history/api/dom。 */
import { TIMEOUT } from '../core/api.js';
import { esc, openModal, toast } from '../core/dom.js';
// F3（2026-12-30）：chat.js 拆为 js/pages/chat/ 子模块——scenes 直指 scene.js（权威定义处）。
import { scenes, sceneChips, selectSceneEl } from '../pages/chat/scene.js';

const CUSTOM_FIELD_MAX = 500; // 与后端 CUSTOM_TEXT_MAX 一致，先本地校验
// 内置项数量：ESM 模块图保证本模块求值前 scene.js 已完整求值（import 即求值依赖），
// 不再依赖 main.js 里「chat.js 先于 custom.js」的 import 顺序——此刻数组里只有内置项
const BUILTIN_SCENES = scenes.length;

let customLoaded = false;

// ---------- 渲染 ----------
// 评审BUG-13（P2-3）：chip 悬停「⋯」菜单——重命名 / 复制 / 删除（删除前 confirm）。
// 同一时刻只开一个菜单；点外部 / Esc / 页面切换都会收起。
let chipMenuEl = null;
function closeChipMenu() {
  if (!chipMenuEl) return;
  chipMenuEl.remove();
  chipMenuEl = null;
}
document.addEventListener('click', (e) => {
  if (chipMenuEl && !chipMenuEl.contains(e.target) && !e.target.closest('.chip-more')) closeChipMenu();
}, true);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeChipMenu(); });

function openChipMenu(chip, item) {
  closeChipMenu();
  const menu = document.createElement('div');
  menu.className = 'chip-menu';
  menu.innerHTML =
    `<button data-act="rename">✏️ 重命名</button>` +
    `<button data-act="copy">📄 复制一份</button>` +
    `<button data-act="del">🗑️ 删除</button>`;
  chip.insertAdjacentElement('afterend', menu);
  chipMenuEl = menu;
  menu.querySelector('[data-act="rename"]').addEventListener('click', () => {
    closeChipMenu(); openSceneForm(item);
  });
  menu.querySelector('[data-act="copy"]').addEventListener('click', async () => {
    closeChipMenu();
    const id = 's-' + Date.now().toString(36);
    const ok = await postCustom('scene', { id, name: item.name + ' 副本', prompt: item.prompt || undefined });
    if (ok) { await reloadCustomUI(); toast('已复制场景'); }
  });
  menu.querySelector('[data-act="del"]').addEventListener('click', async () => {
    closeChipMenu();
    if (!window.confirm(`删除自定义场景「${item.name}」？已归档的会话不受影响。`)) return;
    // 删除的是当前选中场景 → 先切回第一个内置场景，避免会话悬空
    if (chip.classList.contains('active')) {
      const first = sceneChips.querySelector('.scene-chip:not(.custom):not(.add-chip)');
      if (first) selectSceneEl(first);
    }
    try {
      const r = await fetch(`/api/custom/scene/${encodeURIComponent(item.id)}`, {
        method: 'DELETE', signal: AbortSignal.timeout(TIMEOUT.health),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.error) { toast(d.error || '删除失败', 'error'); return; }
      await reloadCustomUI();
      toast('场景已删除');
    } catch (_) { toast('删除失败：无法连接本地服务', 'error'); }
  });
}

function renderCustomScene(item) {
  // R8 WP4（§6.1-D）：chip 内含「⋯」子按钮——不能 button 套 button（非法嵌套），
  // 用 role=button + tabindex=0 + Enter/Space 键盘可达（文档允许的第二方案）
  const chip = document.createElement('span');
  chip.className = 'scene-chip custom' + (item.selected ? ' active' : '');
  chip.setAttribute('role', 'button');
  chip.setAttribute('tabindex', '0');
  chip.setAttribute('aria-pressed', item.selected ? 'true' : 'false');
  chip.dataset.id = item.id;
  if (item.prompt) chip.dataset.prompt = item.prompt; // systemPrompt() 从这里取场景自定义指令
  chip.textContent = item.name;
  chip.addEventListener('click', () => selectSceneEl(chip));
  chip.addEventListener('keydown', e => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectSceneEl(chip); }
  });
  chip.addEventListener('contextmenu', (e) => { e.preventDefault(); openSceneForm(item); });
  // 评审BUG-13（P2-3）：悬停显示「⋯」按钮 → 重命名/复制/删除菜单（右键仍可直开编辑表单）；
  // R8 WP4：focus-within 也可出（键盘 Tab 到 chip 时菜单可见，触屏可点）
  const more = document.createElement('button');
  more.className = 'chip-more';
  more.type = 'button';
  more.textContent = '⋯';
  more.title = '重命名 / 复制 / 删除';
  more.addEventListener('click', (e) => { e.stopPropagation(); openChipMenu(chip, item); });
  chip.appendChild(more);
  sceneChips.appendChild(chip);
  scenes.push(item.name);
}

function appendAddCards() {
  const addS = document.createElement('button');
  addS.type = 'button';
  addS.className = 'scene-chip add-chip';
  addS.textContent = '＋ 新建场景';
  addS.addEventListener('click', () => openSceneForm(null));
  sceneChips.appendChild(addS);
}

// ---------- 表单 ----------
function fieldHtml(label, value, id, hint) {
  return `<div class="form-field"><label for="${id}">${label}</label>
    <input id="${id}" type="text" value="${esc(value || '')}" maxlength="${CUSTOM_FIELD_MAX}" placeholder="${esc(hint || '')}" />
    <span class="field-hint">${esc(hint || '')}</span></div>`;
}

function openSceneForm(item) {
  const isNew = !item;
  const html = `<div class="custom-form">
    ${fieldHtml('场景名（必填）', item ? item.name : '', 'cs-name', '如：Airport Check-in')}
    ${fieldHtml('场景指令（prompt）', item ? item.prompt : '', 'cs-prompt', '可选，注入到对话系统提示词，指导 AI 扮演这个场景')}
  </div>`;
  openModal({
    title: isNew ? '新建场景' : `编辑场景 · ${item.name}`,
    bodyHtml: html,
    okText: isNew ? '创建' : '保存',
    invalidMsg: false,
    onConfirm: async () => {
      const name = document.getElementById('cs-name').value.trim();
      if (!name) { toast('场景名为必填项', 'error'); return false; }
      const v = document.getElementById('cs-prompt').value;
      if (v.length > CUSTOM_FIELD_MAX) { toast(`「场景指令」超过 ${CUSTOM_FIELD_MAX} 字`, 'error'); return false; }
      const id = item ? item.id : 's-' + Date.now().toString(36);
      const ok = await postCustom('scene', { id, name, prompt: v.trim() || undefined });
      if (!ok) return false;
      await reloadCustomUI();
      toast(isNew ? '场景已创建' : '场景已更新');
      return true;
    }
  });
}

// ---------- 后端读写 ----------
async function postCustom(kind, payload) {
  try {
    const r = await fetch(`/api/custom/${kind}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      signal: AbortSignal.timeout(TIMEOUT.llm)
    });
    const d = await r.json();
    if (!r.ok || d.error) { toast(d.error || '保存失败', 'error'); return false; }
    return true;
  } catch (_) { toast('保存失败：无法连接本地服务', 'error'); return false; }
}

// ---------- 清单加载 / 重载 ----------
async function loadCustom() {
  try {
    const r = await fetch('/api/custom', { signal: AbortSignal.timeout(TIMEOUT.health) });
    if (!r.ok) return null;
    return await r.json();
  } catch { return null; } // 后端离线：静默跳过，只用内置项
}

function clearCustomNodes() {
  // 只清自定义节点 + 追加卡片，内置项不动
  sceneChips.querySelectorAll('.scene-chip.custom, .scene-chip.add-chip').forEach(n => n.remove());
  // 数组里对应的自定义项也要摘掉（按 import 时记录的内置数量截断）
  scenes.length = BUILTIN_SCENES;
}

async function reloadCustomUI() {
  const d = await loadCustom();
  clearCustomNodes();
  if (!d) return;
  (d.scenes || []).forEach(renderCustomScene); // 后端返回的 personas 忽略（角色概念已移除）
  appendAddCards();
  customLoaded = true;
}

export async function initCustomUI() {
  await reloadCustomUI();
}

export function isCustomLoaded() { return customLoaded; }
