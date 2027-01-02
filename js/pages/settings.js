/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。
 *
 * F2 拆分（2026-12-30，docs/04-结构化模块化方案.md 阶段 F2）：
 * 本文件原 872 行单体已拆成 js/services/settings/ 五个子模块——
 *   data.js（导出/导入/清空/图表/用户管理）、voice.js（语音设置）、
 *   ai-config.js（本地 AI 部署配置 + 连接检测）、appearance.js（外观主题）、fold.js（分区折叠）。
 * 本文件变成薄壳：① re-export 全部原有公开名字（8 个引用方的具名导入无需改动）；
 * ② 保留跨域接线（P1-11「恢复默认设置」按钮横跨 AI+语音两域，aiSettings/voiceSettings 是
 * 各自子模块的 export let live binding，重赋值收敛到子模块的 resetAiSettings/resetVoiceSettings）。
 * 公开面与拆分前一字不差；纯结构搬运，无行为/逻辑分支改动。 */

// 子模块按原文件块顺序接线（ESM 依赖深度优先求值；跨模块引用全部延迟在事件回调/函数体内，循环 import 安全）
import '../services/settings/data.js';        // FIX-12 / 评审BUG-05 / MU-4 / F-05：数据管理组
import '../services/settings/voice.js';       // FEAT-03 / SET-01~07：语音设置组
import '../services/settings/ai-config.js';   // S-03 / SET-02/04/06 / P1-2 / FIX-04：本地 AI 配置组
import '../services/settings/appearance.js';  // FEAT-10：外观组（模块求值即应用，作为 head 内联脚本二次兜底）
import '../services/settings/fold.js';        // BUG-10：分区折叠（模块求值即初始化）

import { checkEnv } from '../services/settings/env.js'; // 2026-12-30：环境检测卡片（独立「环境检测」Tab 自动体检）
import { renderDiag } from '../services/settings/diag.js'; // v0.7.25（审计 N4）：诊断面板（独立「诊断」Tab）

// ---------- 薄壳 glue：P1-11「恢复默认设置/重置」按钮（原 settings.js 645–659 行，横跨 AI+语音两域）----------
import { AI_KEY, VOICE_KEY } from '../core/store.js';
import { refreshHomeProgress } from '../services/progress.js';
import { resetAiSettings, aiFields, AI_DEFAULTS, setAiTip, autoTestConnections, refreshLlmModelOptions } from '../services/settings/ai-config.js'; // F4：autoTestConnections 随 settings 页钩子走；refreshLlmModelOptions：模型下拉按已下载清单刷新（2026-12-30 用户需求）
import { resetVoiceSettings, applySettingsToUI } from '../services/settings/voice.js';

import { renderDataOverview, renderUserMgr } from '../services/settings/data.js'; // F4：data pane 条件渲染随 settings 壳走
import { getAuth } from '../core/auth.js';
import { esc, toast } from '../core/dom.js'; // R8 WP7：关于页许可说明渲染 + 读取失败提示
import { userDataDir, userDataLabel } from '../core/paths.js'; // R10-WP4：关于页路径/标签统一走 paths.js

// 2026-12-30 修复（用户反馈）：设置页 Tab 切到「数据」时原先不触发渲染——
// user-mgr / data-stats 永远停在「⬇ 读取中…」，用户看不到用户管理（含切换用户）与数据概览。
// 现由 main.js 的 Tab 切换处理器调用这两个函数（见下方 onSettingsTab）。
// 「关于」页：回填当前用户 chip。
export function renderAboutInfo() {
  bindAboutExtras(); // R8 WP7：许可/快捷键入口只挂一次
  const a = getAuth();
  // R10-WP4：路径展示走 paths.js（稳定 UID），昵称只作标签；
  // 登录恢复后（每次进关于页）刷新，不再停留在 <你的用户名> 占位符
  const locEl = document.getElementById('about-data-loc');
  if (locEl) locEl.textContent = userDataDir(a);
  const chip = document.querySelector('#about-user-row .chip');
  if (!chip) return;
  chip.textContent = a ? userDataLabel(a) : '未登录（单机降级模式）';
  // FIX-R3-08：版本号单一来源——静态 chip 只是兜底，启动后用 /api/health.version 回填
  fetch('/api/health', { signal: AbortSignal.timeout(3000) }).then(r => r.ok ? r.json() : null).then(h => {
    const v = h && h.version;
    if (!v) return;
    const vc = document.getElementById('about-version');
    if (vc) vc.textContent = 'v' + String(v);
  }).catch(() => {});
}

// R8 WP7（§9.1C）：关于页「第三方许可」与「快捷键」入口——监听只挂一次。
let _aboutExtrasBound = false;
function bindAboutExtras() {
  if (_aboutExtrasBound) return;
  _aboutExtrasBound = true;
  // R10-WP4：「复制数据路径」——clipboard 失败时提示手动选择（离线/权限受限场景）
  const btnC = document.getElementById('btn-copy-data-loc');
  if (btnC) btnC.addEventListener('click', async () => {
    const p = userDataDir(getAuth());
    try {
      await navigator.clipboard.writeText(p);
      toast(`📋 已复制：${p}`, 'success');
    } catch (_) {
      toast(`⚠️ 复制失败，请手动选择路径：${p}`, 'warn');
    }
  });
  const btnN = document.getElementById('btn-notices');
  const body = document.getElementById('notices-body');
  if (btnN && body) btnN.addEventListener('click', async () => {
    if (!body.hidden) { body.hidden = true; btnN.textContent = '查看第三方许可说明'; return; }
    btnN.textContent = '⬇ 读取中…';
    try {
      const r = await fetch('/api/notices', { signal: AbortSignal.timeout(5000) });
      const j = await r.json();
      if (j && j.markdown) {
        // 无第三方 markdown 渲染库：整体转义后放进 <pre>，表格按原文显示（离线、零依赖）
        body.innerHTML = `<pre class="notices-pre">${esc(j.markdown)}</pre>`;
        body.hidden = false;
        btnN.textContent = '收起第三方许可说明';
      } else {
        throw new Error((j && j.code) || '读取失败');
      }
    } catch (e) {
      btnN.textContent = '查看第三方许可说明';
      toast(`⚠ 许可文件读取失败：${e.message || e}`, 'warn');
    }
  });
  const btnS = document.getElementById('btn-shortcuts');
  if (btnS) btnS.addEventListener('click', async () => {
    // 动态 import 避免与 shortcuts.js 的循环引用（shortcuts.js 顶层引本模块的 dataExport）
    const mod = await import('../core/shortcuts.js');
    mod.openHelp();
  });
}
export function onSettingsTab(pane) {
  if (pane === 'data') {
    try { renderDataOverview(); } catch (e) { console.error(e); }
    try { renderUserMgr(); } catch (e) { console.error(e); }
  } else if (pane === 'about') {
    try { renderAboutInfo(); } catch (e) { console.error(e); }
  } else if (pane === 'env') {
    try { checkEnv(); } catch (e) { console.error(e); } // 2026-12-30：环境检测随 Tab 自动体检
  } else if (pane === 'diag') {
    try { renderDiag(); } catch (e) { console.error(e); } // v0.7.25（审计 N4）：诊断随 Tab 自动拉取
  }
}

// P1-11：恢复默认设置按钮——清 lingoleap-local-ai、ll-voice 并回填默认值
// （2026-12-30 修复：原 #btn-reset 与数据页「清空…」按钮 id 重复导致监听错挂，
//   数据页按钮已改为 #btn-data-clear，两按钮职责彻底分离，见 index.html / data.js）
document.getElementById('btn-reset').addEventListener('click', () => {
  // 清 localStorage 键（lingoleap:local-ai + lingoleap:voice）
  localStorage.removeItem(AI_KEY);
  localStorage.removeItem(VOICE_KEY);
  resetAiSettings();    // 原 aiSettings = { ...AI_DEFAULTS }；S-03：恢复默认后 aiSettings 仍带完整默认值，运行时不依赖保存
  resetVoiceSettings(); // 原 voiceSettings = { ...VOICE_DEFAULTS }；SET-02：已是 let，赋值合法
  // 回填默认值到表单（llama.cpp 8080 / qwen2.5-3b / whisper-small / Piper / en_US-lessac）
  aiFields.forEach(id => { const el = document.getElementById(id); if (el && AI_DEFAULTS[id] !== undefined) el.value = AI_DEFAULTS[id]; });
  refreshLlmModelOptions(); // 模型下拉按已下载清单重建（默认值 3b 未必在清单里）
  applySettingsToUI();      // 语音下拉/开关立即回默认（按 VOICE_DEFAULTS 补齐）
  refreshHomeProgress();    // 首页每日目标/进度条立即随默认目标刷新
  // 提示文案（面向用户，不出现函数名）
  setAiTip('✅ 已恢复默认设置');
});

// ---------- re-export：全部原有公开名字（消费方 8 个文件的具名导入继续可用，公开面不变）----------
// data.js：数据管理（BACKUP_LOCAL_KEYS 备份 v2 白名单随 data.js 走）
export { BACKUP_LOCAL_KEYS, dataExport, importFileEl, btnImportEl, SCOPE_LABELS,
  renderUserMgr, renderDataChart, renderDataOverview } from '../services/settings/data.js';
// voice.js：语音设置（voiceSettings 为 export let live binding，再导出保持可变语义——消费方只读）
export { toggleVoiceAutoSend, toggleSttInterim, sttBeEl, VOICE_DEFAULTS, cleanVoiceSettings,
  voiceSettings, loadVoiceSettings, saveVoiceSettings, applySettingsToUI, SET_BIND, VOICE_ACCENT } from '../services/settings/voice.js';
// ai-config.js：本地 AI 部署配置 + 连接检测（aiSettings/tipTimer/_lastAutoTest 同上）
export { persistAiField, accentSelEl, voiceSelEl, setTts, ttsVoiceTestBtn, aiFields, AI_DEFAULTS,
  aiSettings, reloadAiSettings, aiConfig, LLAMA_CPP_ENDPOINT, LLAMA_CPP_MODELS,
  isOllamaLike, fillLlmModels, refreshLlmModelOptions, tipTimer, setAiTip, warmSuffix, testConnection,
  _lastAutoTest, autoTestConnections,
  // 2026-12-31：热切换入口抽成 activateModel（模型库「▶ 立即启用」/ 体检向导共用）+ 运行态同步
  activateModel, syncRunningModel, runningLlmAlias, getRunningLlmAlias, updateLlmSwitchHint, normalizeLlmEndpoint } from '../services/settings/ai-config.js';
// ↑ 2026-12-30 用户需求：后端只剩 llama.cpp，多后端映射表 BACKEND_DEFAULT_ENDPOINT 已删
// appearance.js：外观主题
export { appearance, loadAppearance, applyAppearanceToDOM, applyAppearanceToUI, toggleTheme } from '../services/settings/appearance.js';
// fold.js：分区折叠
export { initSettingsFold } from '../services/settings/fold.js';

// 注：子模块内部胶水导出 resetVoiceSettings/resetAiSettings 不对外再导出（薄壳专用，公开面与原来一致）。

// ---------- F4（2026-12-30，docs/04 阶段 F4）：页面自注册进入钩子 ----------
// 内容 = main.js goto() 原 settings 块逐字搬运（data pane 条件渲染随本壳走；公开面不变）
export const pageHook = {
  id: 'settings',
  enter() {
    // 2026-12-31 修复（P1-4）：先刷新模型下拉（按运行态选中 + 归一 127.0.0.1），再做自动连接测试——
    // 旧版顺序反了：测试用的还是 HTML 里占位的模型值，第一次测试常显示旧错文案
    Promise.resolve()
      .then(() => refreshLlmModelOptions())
      .catch(() => { /* 下拉刷新失败不挡连接测试 */ })
      .finally(() => { try { autoTestConnections(); } catch (e) { console.error(e); } });
    // FIX-12：进入设置页时若当前激活的是「数据」Tab，刷新数据概览（MU-4：用户管理一并刷新）；
    // 页内切 Tab 的刷新由 main.js 调 onSettingsTab()（2026-12-30 修复）
    const activePane = document.querySelector('#page-settings .settings-pane.active');
    if (activePane) onSettingsTab(activePane.dataset.pane);

  },
};
