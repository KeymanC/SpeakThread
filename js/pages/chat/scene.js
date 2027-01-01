/* SpeakThread — js/pages/chat/scene.js（F3 拆分，2026-12-30）：场景/标签页/开场白 + 配置栏/侧栏/偏好开关。
 * 由 js/pages/chat.js 纯结构搬运而来：逻辑分支与文案一字未改，仅 import 路径与
 * 跨模块可变量写入（lessonPrompt）改走 session.js 的 setter。 */
import { esc } from '../../core/dom.js';
import { archiveCurrentSession, resetSessionTracking, restoreChat } from '../history.js';
import { resetReplyIdx } from '../../services/llm.js';
import { abortPendingReply, resetLessonPrompt, history, exitLessonMode } from './session.js';
import { addMsg, chatScroll } from './render.js';

// ---------- AI 聊天 ----------
// 2026-12-29：角色概念整体移除（需求原文第19行），聊天只按「场景」组织；
// 开场白改为每场景一句固定问候。AI 回复由通用「对话伙伴」人设 + 场景指令驱动（见 systemPrompt()）
// 场景列表（与课程 JSON 的 scene 字段一致，保证课程 → 场景匹配）
// K-04：'🏨 酒店' 改名 '🏨 酒店前台'（课程数据用后者），并补 '🛍️ 商场'
// 2026-12-28：补齐 errands/meetings/dailytalk 三门课的 scene，
// 否则「开始练习」找不到 chip，AI 场景与开场白会停留在上一个场景
export const scenes = ['☕ 咖啡馆', '✈️ 机场', '💼 面试', '🩺 医院', '📞 电话', '🍽️ 餐厅',
  '🍴 西餐厅', '🏨 酒店前台', '📊 会议室', '🏦 银行', '🗺️ 街头', '🔑 看房',
  '🚨 紧急情况', '🎉 聚会', '🏫 教室', '🛍️ 商场',
  '🛒 超市与药店', '💬 团队会议', '💬 日常闲聊'];
// 场景问候表：每场景一句开场白；未覆盖的场景（含自定义场景）回落通用问候
export const SCENE_GREETS = {
  '☕ 咖啡馆': "Hi there! Welcome to my café. What can I get you today?",
  '✈️ 机场': "Welcome! Are you checking in today, or heading straight to your gate?",
  '💼 面试': "Good to meet you. Shall we practice a job interview? Tell me about yourself first.",
  '🩺 医院': "Hello! How are you feeling today? Can you describe your symptoms?",
  '📞 电话': "Hello, this is the front desk. How may I help you on the phone?",
  '🍽️ 餐厅': "Welcome! Can I start you off with something to drink?",
  '🍴 西餐厅': "Welcome to our restaurant. Would you like to see the menu?",
  '🏨 酒店前台': "Good day. Welcome to the hotel — do you have a reservation?",
  '📊 会议室': "Let's kick off the meeting. Could you give us a quick update first?",
  '🏦 银行': "Good day. Welcome to the bank. What service do you need today?",
  '🗺️ 街头': "Hi! Where are you headed today? I can help you ask the way around town.",
  '🔑 看房': "Welcome to the open house. Shall I walk you through the apartment?",
  '🚨 紧急情况': "It's okay — take a deep breath. What happened? Tell me clearly.",
  '🎉 聚会': "Hi! Great to see you here. How do you know the host?",
  '🏫 教室': "Welcome to class! Today let's practice asking and answering questions.",
  '🛍️ 商场': "Hi! Welcome in. Are you looking for anything special today?",
  '🛒 超市与药店': "Welcome to the store! Can I help you find anything today?",
  '💬 团队会议': "Let's start our standup. What's your progress today?",
  '💬 日常闲聊': "Hey! How's your day going so far?",
};
const DEFAULT_GREET = "Hi! Let's practice English together. What would you like to talk about?";
// 按场景取开场白；未覆盖场景回落通用问候
export function greetFor(scene) {
  return SCENE_GREETS[scene] || DEFAULT_GREET;
}
// 聊天头部随场景同步：头像=场景 emoji，名称=场景名（去 emoji）
export function syncPeerHeader() {
  const scene = activeScene();
  const avatar = document.getElementById('peer-avatar');
  const name = document.getElementById('peer-name');
  if (!avatar || !name) return;
  const m = scene.match(/^(\S+)\s*(.*)$/); // 「☕ 咖啡馆」→ emoji + 名称
  avatar.textContent = m ? m[1] : '💬';
  name.textContent = m ? m[2] : scene;
}
// 当前激活场景文案（sceneChips 未就绪时返回空串）
export function activeScene() {
  const el = document.querySelector('#scene-chips .scene-chip.active');
  return el ? el.textContent : '';
}
// FIX-R7-15（v0.7.14）：纯场景名（去前导 emoji）——配置栏等「已有图标」的位置用，
// 避免 syncConfigBar 把带 emoji 的整串写进 span → 「☕ ☕ 咖啡馆 ▾」
export const stripSceneEmoji = s => String(s || '').replace(/^[^\p{L}\p{N}]+/u, '').trim();
export function activeSceneName() {
  return stripSceneEmoji(activeScene());
}

// 2026-12-29：角色列表已移除——聊天页左侧只有「场景」选择块

export const sceneChips = document.getElementById('scene-chips');
// R8 WP4（§6.1-D 键盘化）：内置场景 chip 改原生 button——Tab 可达、Enter/Space 触发；
// aria-pressed 表示选中态（selectSceneEl / 课程页 / 历史页统一同步）
sceneChips.innerHTML = scenes.map((s, i) =>
  `<button type="button" class="scene-chip ${i === 0 ? 'active' : ''}" aria-pressed="${i === 0}">${s}</button>`).join('');
// 选择逻辑抽成函数，自定义场景 chip 复用同一流程
export function selectSceneEl(el) {
  // 切场景前：取消在途请求 + 归档当前会话
  abortPendingReply();
  archiveCurrentSession();
  // 评审BUG-02（P0-2）：复位会话统计——下一场景从新会话开始，
  // 否则新会话沿用旧 startedAt 作归档 id（后端 upsert 互相覆盖）、
  // fixes/newWords 串场（上一轮的纠错计进本轮小结）
  resetSessionTracking();
  sceneChips.querySelectorAll('.scene-chip').forEach(c => {
    c.classList.remove('active');
    c.setAttribute('aria-pressed', 'false');
  });
  el.classList.add('active');
  el.setAttribute('aria-pressed', 'true');
  // 恢复该场景的历史
  chatScroll.innerHTML = '';
  history.length = 0;
  resetReplyIdx();
  resetLessonPrompt(); // F3：lessonPrompt 归 session.js（export let 跨模块只读），setter 与原赋值等价
  exitLessonMode(); // FIX-07：切场景即退出课程模式（清课程态 + 收横幅/按钮）
  // FIX-07A §7.2：同步配置栏文案；≤1100 底部 sheet 开着则选完收起
  syncConfigBar();
  syncPeerHeader();
  ensureSceneTab(activeScene()); // 2026-12-29：点过的场景挂进聊天页标签页
  if (window.innerWidth <= 1100 && chatSideEl.classList.contains('sheet-open')) closeConfigSheet();
  if (restoreChat()) return;
  addMsg('ai', greetFor(activeScene()), null, { silent: true }); // 开场白随场景变化；FIX：不朗读
}
sceneChips.querySelectorAll('.scene-chip').forEach(el =>
  el.addEventListener('click', () => selectSceneEl(el)));

// ---------- FIX-07A §7.2：≤1100px 聊天配置栏 + 底部配置 sheet ----------
export const chatSideEl = document.getElementById('chat-side');
export const sheetMaskEl = document.getElementById('sheet-mask');
export const cfgBarEl = document.getElementById('chat-config-bar');
// 配置栏文案跟随当前场景（场景点击处理里调用）
export function syncConfigBar() {
  if (!cfgBarEl) return;
  const sChip = cfgBarEl.querySelector('#cfg-scene span');
  // FIX-R7-15：只写纯场景名（index.html 的图标 + ▾ 保留），不再整串覆盖
  if (sChip) sChip.textContent = activeSceneName();
}
export function openConfigSheet(which) {
  if (window.innerWidth > 1100 || !chatSideEl) return; // 桌面不需要 sheet（配置栏隐藏）
  chatSideEl.classList.add('sheet-open');
  if (sheetMaskEl) sheetMaskEl.hidden = false;
  // 2026-12-29：sheet 里只剩「场景」块（练习偏好已移到输入框下方横条常驻显示）
  const block = chatSideEl.querySelector('.side-block');
  if (block && typeof block.scrollIntoView === 'function') block.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
export function closeConfigSheet() {
  if (!chatSideEl) return;
  chatSideEl.classList.remove('sheet-open');
  if (sheetMaskEl) sheetMaskEl.hidden = true;
}
if (cfgBarEl) {
  const cS = cfgBarEl.querySelector('#cfg-scene');
  if (cS) cS.addEventListener('click', () => openConfigSheet('scene')); // 偏好 chip 已移除（偏好横条常驻）
}
if (sheetMaskEl) sheetMaskEl.addEventListener('click', closeConfigSheet); // 点遮罩关闭 sheet
document.addEventListener('keydown', e => { // Esc 关闭 sheet（抽屉的 Esc 在上方另管）
  if (e.key === 'Escape' && chatSideEl && chatSideEl.classList.contains('sheet-open')) closeConfigSheet();
});
syncConfigBar(); // 初始文案 = 第 1 个场景
syncPeerHeader();

// 偏好开关只读查询（输入框下方横条；render.js / session.js 引用）
export const prefSwitch = k => {
  const el = document.querySelector(`[data-switch="${k}"]`);
  return el && el.classList.contains('on');
};

// ---------- 左侧面板折叠（场景/配置栏侧栏） ----------
export const btnSideToggle = document.getElementById('btn-side-toggle');
export const chatLayoutEl = document.getElementById('chat-layout');
if (btnSideToggle && chatLayoutEl) btnSideToggle.addEventListener('click', () => {
  const collapsed = chatLayoutEl.classList.toggle('side-collapsed');
  btnSideToggle.textContent = collapsed ? '▶ 展开' : '◀ 折叠';
  btnSideToggle.title = collapsed ? '展开左侧面板' : '折叠左侧面板';
});

// ---------- 2026-12-29 用户要求：已聊过的场景做成标签页 ----------
// 点过（含自定义场景点开）的场景在此出现标签；点标签 = 点对应场景 chip，
// 走 selectSceneEl 同一套流程（归档当前会话 + 恢复/问候该场景），互不串场。
export const sceneTabsEl = document.getElementById('scene-tabs');
const openedScenes = []; // 按首次点开顺序记录的场景名
export function ensureSceneTab(sceneText) {
  if (!sceneTabsEl || !sceneText) return;
  if (!openedScenes.includes(sceneText)) openedScenes.push(sceneText);
  // 首个 emoji 作图标、其余作名字（与场景 chip 文本格式一致）
  sceneTabsEl.innerHTML = openedScenes.map(s => {
    const m = s.match(/^(\S+)\s+([\s\S]*)$/);
    const ico = m ? m[1] : '💬', name = m ? m[2] : s;
    const active = activeScene() === s ? ' active' : '';
    return `<button class="scene-tab${active}" data-scene="${esc(s)}" role="tab" title="切到「${name}」的对话">${esc(ico)} ${esc(name)}</button>`;
  }).join('');
  sceneTabsEl.querySelectorAll('.scene-tab').forEach(b => b.addEventListener('click', () => {
    const chip = [...sceneChips.children].find(c => c.textContent === b.dataset.scene);
    if (chip && !chip.classList.contains('active')) chip.click(); // 走 chip 同一套选中流程
    ensureSceneTab(b.dataset.scene); // 刷新高亮（点自己时 chip 不触发 click）
  }));
}
