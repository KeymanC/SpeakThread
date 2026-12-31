/* SpeakThread — F2 拆分（2026-12-30）：外观组（FEAT-10 M4），从 js/pages/settings.js 原样搬运。
   职责：主题 / 字号 / 减少动效（lingoleap:appearance 持久化 + 运行中即时应用 + 系统偏好跟随）。
   纯结构搬运：逻辑逐字等价。appearance 是 export let live binding——loadAppearance/toggleTheme
   与它同在本模块，薄壳只 re-export（消费方只读，语义不变）。
   首帧防闪烁由 index.html <head> 内联脚本负责，这里的监听器只负责「运行中」的即时应用。 */
import { APPEARANCE_KEY } from '../../core/store.js';

const THEME_VALS  = ['dark', 'light', 'system'];   // 与 #set-theme 选项顺序一致
const FONT_VALS   = ['standard', 'large', 'xl'];   // 与 #set-font 选项顺序一致
// 外观显示错误修复（2026-12-29）：#set-motion 的选项是「关闭 / 开启 / 跟随系统」，
// 旧映射 ['full','reduced','system'] 把「关闭」错映射成 full（动效全开），显示与实际相反。
// 按 HTML 选项顺序改为：0=关闭(reduced)、1=开启(full)、2=跟随系统(system)。
const MOTION_VALS = ['reduced', 'full', 'system']; // 与 #set-motion 选项顺序一致
export let appearance = { theme: 'dark', font: 'standard', motion: 'full' };
export function loadAppearance() {
  try {
    const raw = JSON.parse(localStorage.getItem(APPEARANCE_KEY) || 'null');
    if (raw && typeof raw === 'object') {
      appearance = {
        theme:  THEME_VALS.includes(raw.theme)  ? raw.theme  : 'dark',
        font:   FONT_VALS.includes(raw.font)   ? raw.font   : 'standard',
        motion: MOTION_VALS.includes(raw.motion) ? raw.motion : 'full',
      };
    }
  } catch (_) { /* 存储损坏 → 用默认，不让外观问题拖垮设置页 */ }
  return { ...appearance };
}
function saveAppearance() { localStorage.setItem(APPEARANCE_KEY, JSON.stringify(appearance)); }
export function applyAppearanceToDOM(ap) {
  const root = document.documentElement;
  const theme = ap.theme === 'system'
    ? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : ap.theme;
  const motion = ap.motion === 'system'
    ? (matchMedia('(prefers-reduced-motion: reduce)').matches ? 'reduced' : 'full') : ap.motion;
  root.setAttribute('data-theme', theme);
  root.setAttribute('data-font', ap.font);
  root.setAttribute('data-motion', motion);
}
export function applyAppearanceToUI() {
  const ap = loadAppearance();
  const bind = (id, key, vals) => {
    const el = document.getElementById(id);
    if (el) el.selectedIndex = Math.max(0, vals.indexOf(ap[key]));
  };
  bind('set-theme', 'theme', THEME_VALS);
  bind('set-font', 'font', FONT_VALS);
  bind('set-motion', 'motion', MOTION_VALS);
  applyAppearanceToDOM(ap);
}
// 评审BUG-13（P2-4）：命令面板「切换外观」用——深色 ⇄ 浅色 一键切换并持久化
export function toggleTheme() {
  const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
  appearance.theme = cur;
  saveAppearance();
  applyAppearanceToDOM(appearance);
  applyAppearanceToUI(); // 设置页下拉同步（若不在设置页则各控件不存在，无副作用）
}
// 下拉改动：写全局 appearance → 立即应用 + 持久化（与 SET-03 同源写法一致）
[['set-theme', 'theme', THEME_VALS], ['set-font', 'font', FONT_VALS], ['set-motion', 'motion', MOTION_VALS]]
  .forEach(([id, key, vals]) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('change', () => {
      appearance[key] = vals[el.selectedIndex] || vals[0];
      saveAppearance();
      applyAppearanceToDOM(appearance);
    });
  });
// 跟随系统：系统偏好在运行中变化时同步刷新属性（仅当该项选了「跟随系统」）
try {
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
    if (appearance.theme === 'system') applyAppearanceToDOM(appearance);
  });
  matchMedia('(prefers-reduced-motion: reduce)').addEventListener('change', () => {
    if (appearance.motion === 'system') applyAppearanceToDOM(appearance);
  });
} catch (_) { /* 老浏览器无 addEventListener on MediaQueryList → 只在启动时解析一次 */ }
applyAppearanceToUI(); // 模块加载即应用（与 head 内联脚本结果一致，作为二次兜底）
