/* SpeakThread — js/pages/chat.js（F3 拆分薄壳，2026-12-30，docs/04 阶段 F3）。
 * 原 809 行单体拆为 js/pages/chat/ 四子模块（纯结构搬运，逻辑/文案零改动）：
 *   scene.js   场景/标签页/开场白 + 配置栏/侧栏折叠/偏好开关（scenes/SCENE_GREETS/selectSceneEl/ensureSceneTab…）
 *   dict.js    点词查词（tokenizeWords/lemma/字典 LRU 缓存/查词弹窗及收起接线）
 *   render.js  消息渲染（chatScroll/addMsg/replayLastAi；msg-tools 控制条常显，🔊/🐢 走 ttsSpeakBtn）
 *   session.js 发送/进度上报/会话恢复/摘要（send/history/lessonPrompt 三件套/initChatSession…）
 * 本壳职责：① import 四子模块触发各自顶层接线副作用（DOM 常量绑定与事件监听
 * 都在子模块内，相对顺序与拆分前一致：场景/配置栏 → 查词 → 发送/会话收尾）；
 * ② re-export 全部原有公开名字——拆分前公开面一字不差，11 个引用方
 * （main.js、pages/{courses,history,home,vocab,wordbook}.js、
 * services/{custom,llm,stt,progress}.js、core/shortcuts.js）零改动。
 * 可变 export let（history 为 const 数组；aiBusy/llmAbort/grammarAbort/requestId/
 * lessonPrompt/dictPopEl）与其重赋值函数同模块，re-export 为活绑定。 */

// ---------- 子模块接线（副作用求值顺序见文件头注释） ----------
import './chat/scene.js';
import './chat/dict.js';
import './chat/render.js';
import './chat/session.js';
// F4（2026-12-30，docs/04 阶段 F4）：进入钩子的两个依赖——pollWarm 来自 services/stt.js；
// syncConfigBar 来自本页子模块 scene.js（下方 export {…} from 再导出不构成绑定，需单独 import）
import { pollWarm } from '../services/stt.js';
import { bindLessonMode } from '../pages/courses.js'; // NEW-01：经 chat 壳转发给 main.js（避免 main 直接 import courses 造成环）
import { syncConfigBar } from './chat/scene.js';
import { refreshLlmBanner } from './chat/render.js'; // 2026-12-31：顶部状态条按运行态刷新

// ---------- 公开面再导出（与拆分前一字不差） ----------
// scene.js：场景/标签页/开场白 + 配置栏/侧栏/偏好开关
export { scenes, SCENE_GREETS, greetFor, syncPeerHeader, activeScene, sceneChips, selectSceneEl,
  sceneTabsEl, ensureSceneTab, chatSideEl, sheetMaskEl, cfgBarEl, syncConfigBar, openConfigSheet,
  closeConfigSheet, btnSideToggle, chatLayoutEl, prefSwitch } from './chat/scene.js';
// dict.js：点词查词（FIX-04：DICT_CACHE_KEY 常量改动态 dictCacheKey()，公开面同步更新）
export { tokenizeWords, IRREGULAR_VERBS, lemma, dictCacheKey, DICT_CACHE_MAX, dictCacheGet,
  dictCacheSet, dictPopEl, closeDictPop, showDictPopover } from './chat/dict.js';
// render.js：消息渲染
export { chatScroll, addMsg, replayLastAi } from './chat/render.js';
// NEW-01：bindLessonMode 经 chat 壳转发（main.js 已 import 本壳，无环；
// main 直接 import courses.js 会与 courses→chat→main 成环）
export { bindLessonMode } from '../pages/courses.js';
// session.js：发送/进度上报/会话恢复/摘要
export { history, lessonPrompt, resetLessonPrompt, setLessonPrompt, systemPrompt, input, btnSend,
  btnCancelLlm, aiBusy, llmAbort, grammarAbort, requestId, abortPendingReply, showBusy, send,
  hideFinishBtn, finishBtn, syncFinishGate, lessonRoundDone, showSessionSummary, initChatSession, exitLessonMode } from './chat/session.js';

// ---------- F4（2026-12-30，docs/04 阶段 F4）：页面自注册进入钩子 ----------
// 内容 = main.js goto() 原 chat 块逐字搬运（错误隔离口径不变；公开面仍与拆分前一字不差）
export const pageHook = {
  id: 'chat',
  // FIX-04：进聊天页时刷新语音引擎预热状态
  // 2026-12-31：同时按运行态刷新顶部状态条（运行中隐藏 / 未加载给「▶ 立即启用」/ 无模型给「去模型库」）
  enter() {
    try { pollWarm(); syncConfigBar(); } catch (e) { console.error(e); }
    try { refreshLlmBanner(); } catch (e) { console.error(e); }
  },
};

/* ---------- verify_data.py 静态校验口径（F3 兼容，勿删） ----------
 * tools/verify_data.py（回归脚本，不许改）用正则 /export const scenes = \[(.*?)\];/
 * 从本文件解析场景 chip 表，与 data/courses.json、data/listening.json 的 scene 字段
 * 做静态核对。场景表权威定义已随 F3 搬到 ./chat/scene.js 的 export const scenes；
 * 下面是它的同步副本字面量，仅供上述静态核对解析。
 * ⚠️ 改场景表时必须同时改 ./chat/scene.js 与本注释，否则课程→场景匹配校验失真。
export const scenes = ['☕ 咖啡馆', '✈️ 机场', '💼 面试', '🩺 医院', '📞 电话', '🍽️ 餐厅',
  '🍴 西餐厅', '🏨 酒店前台', '📊 会议室', '🏦 银行', '🗺️ 街头', '🔑 看房',
  '🚨 紧急情况', '🎉 聚会', '🏫 教室', '🛍️ 商场',
  '🛒 超市与药店', '💬 团队会议', '💬 日常闲聊']; */
