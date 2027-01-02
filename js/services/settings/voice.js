/* SpeakThread — F2 拆分（2026-12-30）：语音设置组，从 js/pages/settings.js 原样搬运。
   职责：语音识别自动发送 / 实时中间结果 / 口音-语速-每日目标-自动朗读设置（FEAT-03、SET-01~07、SET-02）。
   纯结构搬运：逻辑逐字等价。voiceSettings 是 export let live binding——cleanVoiceSettings/
   saveVoiceSettings/resetVoiceSettings 与它同在本模块，薄壳只 re-export（消费方只读，语义不变）。
   applySettingsToUI 横跨语音+AI（读 aiConfig），按「主要使用者」（语音控件回填）归本模块。 */
import { VOICE_KEY } from '../../core/store.js';
import { notifyStateWrite } from '../../core/stateSync.js'; // R12（v0.7.24）：写后防抖推服务端
import { setNotice } from '../../core/dom.js';
import { SPEED_VALS } from '../tts.js';
import { refreshHomeProgress } from '../progress.js';
import { recog } from '../stt.js';
import { aiConfig } from './ai-config.js'; // toggleSttInterim/applySettingsToUI 读 STT 后端表单值——只在函数体内延迟读取，ESM 循环 import 安全

// 开关（tts 开关联动语音设置，其余仅切换样式）
document.querySelectorAll('.switch').forEach(s =>
  s.addEventListener('click', () => {
    if (s.id === 'sw-tts') return; // 由下方专门逻辑处理（ai-config.js 的 setTts 接线）

    if (s.id === 'sw-voice-autosend') { toggleVoiceAutoSend(); return; } // FEAT-03：识别后自动发送
    if (s.dataset.switch === 'stt-interim') { toggleSttInterim(); return; } // 实时中间结果
    s.classList.toggle('on');
  }));

// FIX-26（无障碍）：.switch 已是 <button role="switch">——所有切换路径（本文件通用 toggle /
// toggleVoiceAutoSend / toggleSttInterim / applySettingsToUI / ai-config.js setTts）都只改
// class 'on'，用一个 MutationObserver 集中把 aria-checked 同步到位（单点维护，不再逐处手写）。
const syncSwitchAria = s => s.setAttribute('aria-checked', String(s.classList.contains('on')));
document.querySelectorAll('.switch').forEach(s => {
  syncSwitchAria(s);
  new MutationObserver(() => syncSwitchAria(s)).observe(s, { attributes: true, attributeFilter: ['class'] });
});

// 2026-12-29 用户要求：「学习提醒」功能整体移除——设置页 UI、Notification API 定时器
// （scheduleReminder/toggleReminder/reminderTimer/VOICE_DEFAULTS.reminder）均已删除。
//（更早的 FEAT-11「桌面提醒任务」也已按用户要求移除，勿再引入。）

// ---------- FEAT-03（M3）：「语音识别后自动发送」开关（存 ll-voice.autoSend，默认关）----------
export function toggleVoiceAutoSend() {
  const sw = document.getElementById('sw-voice-autosend');
  const on = !(voiceSettings.autoSend === true);
  voiceSettings.autoSend = on; saveVoiceSettings();
  sw.classList.toggle('on', on);
  setNotice(on
    ? '✅ 已开启：识别完成 8 秒后自动发送（倒计时期间可在输入框修改，修改后取消自动发送）。'
    : '已关闭：识别完成后先显示确认条，由你决定发送 / 重录 / 取消。');
}

// ---------- 「实时中间结果」（接 Web Speech 的 interimResults；浏览器内置 STT 才生效）----------
// SET-03 同源修复：改为直接写全局 voiceSettings 再保存
export function toggleSttInterim() {
  const sw = document.querySelector('[data-switch="stt-interim"]');
  const be = aiConfig('stt-backend').trim(); // S-03：统一取值（表单优先，合并默认）
  const cur = voiceSettings.sttInterim !== false;
  const on = !cur;
  if (be !== '浏览器内置' || !recog) {
    voiceSettings.sttInterim = false; saveVoiceSettings();
    sw.classList.remove('on');
    setNotice('⚠️ 实时中间结果仅在「浏览器内置」STT（Web Speech API）下可用；当前后端未开放该选项。');
    return;
  }
  voiceSettings.sttInterim = on; saveVoiceSettings();
  sw.classList.toggle('on', on);
  // 浏览器内置识别本来已开 interimResults（onresult 里实时回显到输入框），
  // 关掉时改回只取最终结果，行为随开关变化
  recog.interimResults = on;
}
// SET-07：STT 后端改变时立即刷新开关的可用/置灰状态（aiConfig 表单值优先）
export const sttBeEl = document.getElementById('stt-backend');
if (sttBeEl) sttBeEl.addEventListener('change', () => applySettingsToUI());

// ---------- 语音设置（口音 / 语速 / 自动朗读），存在 localStorage ----------
// SET-02：voiceSettings 从 const 改为 let——「恢复默认设置」曾对 const 赋值抛 TypeError，
// 导致后续 applySettingsToUI/提示文案全部不执行。VOICE_DEFAULTS 统一默认值。
// 读时清洗迁移（不改写旧 key 格式）：SET-01 无英文界面 → lang 强制 0；
// SET-04 已移除澳洲选项 → 旧 accent=2 回落到美式（0）。
export const VOICE_DEFAULTS = { accent: 0, speed: 1, lang: 0, goal: 1, tts: true, sttInterim: true, autoSend: false, slowRate: 1 }; // FEAT-03：识别后自动发送默认关（reminder 已随学习提醒功能移除）；slowRate=慢速播放挡位下标（2026-12-30 用户要求默认 1=0.5×）
// 2026-12-30 用户要求：所有 🐢 慢速播放统一走「慢速播放速度」设置——两挡 0.75× / 0.5×（原聊天页 0.75、课程/听读 0.7 口径不一）
export const SLOW_VALS = [0.75, 0.5];
export function slowPlaybackRate() { return SLOW_VALS[voiceSettings.slowRate ?? VOICE_DEFAULTS.slowRate] ?? 0.75; }
export function cleanVoiceSettings() {
  let v = {};
  try { v = JSON.parse(localStorage.getItem(VOICE_KEY) || '{}'); } catch (_) {}
  const accent = (typeof v.accent === 'number' && v.accent >= 0 && v.accent <= 1) ? v.accent : 0;
  return { ...VOICE_DEFAULTS, ...v, accent, lang: 0 };
}
export let voiceSettings = cleanVoiceSettings();
export function loadVoiceSettings() { return { ...VOICE_DEFAULTS, ...voiceSettings }; }
export function saveVoiceSettings() {
  localStorage.setItem(VOICE_KEY, JSON.stringify(voiceSettings));
  notifyStateWrite(); // R12（v0.7.24）：语音设置入 /api/state 的 settings 段
}
// F2 拆分新增（最小胶水）：P1-11「恢复默认设置」按钮在薄壳里，但 voiceSettings 是本模块的
// export let live binding，薄壳无法直接重赋值——重赋值收敛到本函数，逐字等价于原来的
// voiceSettings = { ...VOICE_DEFAULTS }（SET-02：已是 let，赋值合法）。
export function resetVoiceSettings() { voiceSettings = { ...VOICE_DEFAULTS }; }
// SET-02：按默认值补齐再应用——下拉/开关不再依赖「是否保存过设置」
export function applySettingsToUI() {
  const vs = { ...VOICE_DEFAULTS, ...voiceSettings };
  const accentSel = document.querySelector('#set-accent');
  const speedSel = document.querySelector('#set-speed');
  const langSel = document.querySelector('#set-lang');
  const goalSel = document.querySelector('#set-goal');
  // clamp 到选项范围内（旧数据 accent=2 澳洲已移除、lang=1 英文已移除）
  if (accentSel) accentSel.selectedIndex = Math.min(Math.max(vs.accent, 0), accentSel.options.length - 1);
  if (speedSel) speedSel.selectedIndex = Math.min(Math.max(vs.speed, 0), speedSel.options.length - 1);
  if (langSel) langSel.selectedIndex = Math.min(Math.max(vs.lang, 0), langSel.options.length - 1);
  if (goalSel) goalSel.selectedIndex = Math.min(Math.max(vs.goal, 0), goalSel.options.length - 1);
  const slowSel = document.querySelector('#set-slow-rate');
  if (slowSel) slowSel.selectedIndex = Math.min(Math.max(vs.slowRate ?? VOICE_DEFAULTS.slowRate, 0), slowSel.options.length - 1);
  document.getElementById('sw-tts').classList.toggle('on', vs.tts !== false);
  document.querySelector('[data-switch="tts"]').classList.toggle('on', vs.tts !== false);
  // FEAT-03（M3）：「识别后自动发送」开关回填（默认关——识别完先显示确认条）
  const autoSw = document.getElementById('sw-voice-autosend');
  if (autoSw) autoSw.classList.toggle('on', vs.autoSend === true);
  // SET-07：stt-backend 不是「浏览器内置」时，实时中间结果开关置灰且显示关闭态
  const interimSw = document.querySelector('[data-switch="stt-interim"]');
  const interimOk = aiConfig('stt-backend').trim() === '浏览器内置';
  if (interimSw) {
    interimSw.classList.toggle('on', interimOk && vs.sttInterim !== false);
    interimSw.classList.toggle('disabled', !interimOk);
  }
}
// 设置面板联动（按控件语义写值：口音/语速/每日目标，不再按序号串值）
// SET-01：#set-lang 只留「简体中文」且已 disabled，不再参与写值；
// 旧数据 ll-voice.lang=1 由 cleanVoiceSettings() 读时强制清为 0。
export const SET_BIND = { 'set-accent': 'accent', 'set-speed': 'speed', 'set-goal': 'goal', 'set-slow-rate': 'slowRate' };
document.querySelectorAll('#voice-settings-card .select').forEach(sel => {
  const key = SET_BIND[sel.id];
  if (!key) return; // 无绑定 id 的控件不写值（防串值）
  sel.addEventListener('change', () => {
    voiceSettings[key] = sel.selectedIndex;
    saveVoiceSettings();
    if (key === 'goal') refreshHomeProgress(); // 每日目标联动首页进度条/达标判定
    // SET-04：语速下拉是 rate 的唯一来源，同步「语速（倍率）」高级输入框展示
    if (key === 'speed') {
      const rateEl = document.getElementById('tts-rate');
      if (rateEl) rateEl.value = String(SPEED_VALS[sel.selectedIndex] ?? 1);
    }
  });
});
// SET-04：口音 ↔ 音色联动——改口音自动切到映射音色；改音色反推口音
// （Piper 可用音色：lessac/amy→美式、alan→英式；澳洲选项已移除）
export const VOICE_ACCENT = { 'en_US-lessac-medium': 0, 'en_US-amy-medium': 0, 'en_GB-alan-medium': 1 };
