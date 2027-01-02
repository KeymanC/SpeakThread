/* SpeakThread — js/pages/chat/session.js（F3 拆分，2026-12-30）：发送/进度上报/会话恢复/摘要。
 * 由 js/pages/chat.js 纯结构搬运而来：逻辑分支与文案一字未改。
 * 可变状态（history/aiBusy/llmAbort/grammarAbort/requestId/lessonPrompt）与其
 * 重赋值函数全部收在本模块——ESM import 绑定只读，跨模块写入走导出的 setter。 */
import { TIMEOUT, apiPost } from '../../core/api.js';
import { esc, nowTime, openModal, setNotice, toast } from '../../core/dom.js'; // BUGFIX(R12)：collectDraftMessages 用 nowTime()，原缺 import → flushDraft 每次 ReferenceError 被 try 吞掉，草稿自动保存全程失效
import { clearActiveLesson, activeCourse, activeLesson, drawer, lessonStartAt, renderCoursesPage, showCourseDetail, isLessonOfCourse, startLessonPractice, getLastQuizAttempt } from '../courses.js';
import { isLessonActive, isLessonCompleted, isLessonEngaged, completeLesson, exitLesson as smExit,
         noteRealReply, noteMinsReported, lessonStats } from '../../services/lessonMode.js'; // NEW-01：课程练习单一状态机；FIX-03：真实轮次门槛 + 计时拆分
// FEAT-01：Lesson Debrief——结束课时时组建课时记录、落库、弹成果卡（本模块只 import core/*，无环）
import { buildLessonRun, saveLessonRun, showLessonDebrief, clearScoreTrack, debriefSavedToast, debriefSaveFailedToast, countTargetAttempts } from './lessonDebrief.js';
// FEAT-02：课时结束回写弱点画像（目标句 drill_done 事件；learnerProfile 只 import core/*，无环）
import { reportDrillDone, markFocusDone } from '../../services/learnerProfile.js';
import { SESSION_STOPWORDS, archiveCurrentSession, chatKey, clearDraft, lastArchivedChatId, noteSessionRealRound, resetSessionTracking, restoreChat, saveDraft, sessionFixes, sessionNewWords, sessionRealRounds, sessionStartedAt, setSessionStartedAt } from '../history.js';
// 注：history 数组就在本模块第 47 行定义并导出，不能再 import 同名绑定（ESM 会报
// Identifier 'history' has already been declared，整个模块解析失败）。
import { markVisited } from '../home.js';
import { guessCatFromFix, recordAcceptedFix, summarizeSession, fixKeyOf, pushIdempotent, dedupeByWord, isNoChangeFix } from './fixbook.js'; // FIX-R6-04/06：纠错记账与小结口径纯函数（node 可测）；FIX-R7-07：幂等入账 + 按词去重（BUGFIX R12：按词去重改用 dedupeByWord，原 dedupeFixes 签名不符恒返回空）
import { tokenizeWords } from './dict.js'; // R8 补修（评审 P1-12）：纠错面板原文/建议也可点词查词
// FIX-R7-07：会话级「按词去重」账本——同词只保留最新一条（Map 保插入序，set 即更新为最新）
const sessionFixDedup = new Map();
import { vocabIdx } from '../vocab.js';
import { checkGrammar, demoReply, grammarFeedback, isLocalLlamaEndpoint, llmConfig, llmReply, resetReplyIdx, runtimeState } from '../../services/llm.js';
import { backendOnline } from '../../services/models.js';
import { loadLocalProgress, refreshHomeProgress, reportProgress } from '../../services/progress.js'; // refreshHomeProgress 原文件即引入未调用，照搬保留
import { hideSttReview, micHint, micRestore, stopRecordingNow, setMicIdleHint, MIC_IDLE_DEFAULT } from '../../services/stt.js';
import { releaseTtsAudio, ttsStop } from '../../services/tts.js';
import { activeScene, ensureSceneTab, greetFor, prefSwitch, sceneChips } from './scene.js';
import { addMsg, chatScroll, refreshLlmBanner } from './render.js';

// 语法纠错：配置了本地 LLM 时走 /api/llm/grammar（JSON 纠错），否则用内置规则兜底
// BUG-04：返回结构化对象 {summary, original, corrected, rows, legacy}——
// 徽章文案精简可归档，点击展开看「原文/修正」对照面板；无错返回 null（不显徽章）
export let lessonPrompt = null; // 课程详情页「开始练习」选中的课时附加说明
// ESM import 绑定只读：courses.js / history.js 不能直接写 lessonPrompt，走这两个 setter
export function resetLessonPrompt() { lessonPrompt = null; }
export function setLessonPrompt(v) { lessonPrompt = v; }
export function systemPrompt() {
  const chip = sceneChips.querySelector('.scene-chip.active');
  const scene = (chip && chip.textContent) || '';
  // 自定义场景把 prompt 挂在 chip 的 data-prompt 上（不引新模块，避免循环依赖）
  const scenePrompt = chip && chip.dataset ? (chip.dataset.prompt || '') : '';
  // 2026-12-29：角色概念已移除——人设改为通用「对话伙伴」，场景细节由场景指令驱动
  const base = `You are a friendly English conversation partner helping a Chinese learner practice spoken English.
Current scenario: ${scene.replace(/^[^\s]*\s*/, '')}.
Rules (STRICT — follow all of them every time):
1. Reply in natural English ONLY. Never switch to Chinese, never explain in Chinese, never break character.
2. Keep each reply to 1-3 short sentences — it will be spoken aloud.
3. Use simple B1-level vocabulary unless the user uses advanced words.
4. Every reply must end with a short follow-up question (12 words or fewer) that keeps the scene going.
5. Plain spoken text only: no markdown, no lists, no multi-line text, no emoji, no quotation marks around your reply.
6. If the user writes in Chinese or another language, reply in one simple English sentence that gently asks them to try in English, then continue the scene in English. Never reply in Chinese.
7. Never mention that you are an AI or a language model. Never write code, poems, essays or translations. If asked to do so, answer in one short sentence inside the scene and ask a simple English question.`;
  let extra = scenePrompt ? '\n' + scenePrompt : '';
  return lessonPrompt ? base + extra + '\n' + lessonPrompt : base + extra;
}

export const history = [];               // 对话历史 {role, content}，用于 LLM 上下文

// ---------- FIX-R5-06（v0.7.12）：本课「生词」= 用户主动查过/收藏的词（不再从输入里自动抓） ----------
export function noteSessionWord(w) {
  const lw = String(w || '').trim().toLowerCase();
  if (!lw || SESSION_STOPWORDS.has(lw)) return;
  if (sessionNewWords.length < 50 && !sessionNewWords.includes(lw)) sessionNewWords.push(lw);
}
try {
  document.addEventListener('speakthread:word-looked-up', e => noteSessionWord(e && e.detail && e.detail.word));
} catch (_) { /* 非浏览器环境忽略 */ }

// ---------- FIX-R5-03（v0.7.12，评审 P0-3）：会话草稿自动保存（节流 400ms + 页面隐藏立即落盘） ----------
let draftTimer = null;
let draftSuppressed = false;
function collectDraftMessages() {
  return [...chatScroll.children]
    .filter(div => div.dataset.dummy !== 'true' && div.dataset.sys !== '1')
    .map(div => ({
      role: div.classList.contains('ai') ? 'assistant' : 'user',
      text: (div.querySelector('p') || {}).textContent || '',
      // FIX-R6-05（草稿 v2）：extra 只存翻译文本——过去优先取 .correction，徽章文字被当正文重放
      extra: (() => {
        const el = div.querySelector('.trans');
        const t = el ? el.textContent : null;
        return (!t || t === '翻译中…') ? null : t;
      })(),
      sug: div._sug ? JSON.parse(JSON.stringify(div._sug)) : undefined, // 建议完整载荷（v2：恢复时重建面板）
      time: (div.querySelector('.msg-time') || {}).textContent || nowTime(),
      ts: Number((div.querySelector('.msg-time') || {}).dataset?.ts) || undefined,
      voice: div.dataset.voice === '1' || undefined,
      demo: div.dataset.demo === '1' || undefined,
    }))
    .filter(m => m.text && m.text !== '…');
}
export function flushDraft() {
  if (draftTimer) { clearTimeout(draftTimer); draftTimer = null; }
  if (draftSuppressed) return;   // 结束会话归档期间不写草稿（否则会把「已归档的旧会话」又存成草稿）
  try {
    if (!chatScroll) return;
    const msgs = collectDraftMessages();
    // 只有 1 条 AI 问候 = 还没开始聊 → 不留草稿（与 archiveCurrentSession 的「单问候不归档」同口径）
    if (!msgs.length || (msgs.length === 1 && msgs[0].role === 'assistant')) { clearDraft(); return; }
    saveDraft({
      v: 2, scene: activeScene(), startedAt: sessionStartedAt || Date.now(), // FIX-R6-05：草稿 v2
      realRounds: sessionRealRounds, // 轮数入草稿（恢复后「结束会话」二次确认口径正确）
      messages: msgs, fixes: sessionFixes.slice(0, 20), newWords: sessionNewWords.slice(0, 50),
    });
  } catch (_) { /* 草稿失败静默 */ }
}
export function scheduleDraftSave() {
  if (draftTimer) clearTimeout(draftTimer);
  draftTimer = setTimeout(flushDraft, 400);
}
try {
  window.addEventListener('pagehide', flushDraft);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flushDraft(); });
  // render.js 在「消息上屏 / 翻译填好 / 消息被移除」后派发事件 → 这里统一做 400ms 防抖落盘
  document.addEventListener('speakthread:chat-changed', scheduleDraftSave);
  // FIX-R6-05（草稿 v2 恢复）：history.js restoreChat 重放消息后派发本事件——
  // 对 pending 建议重建可交互面板（attachCorrectionPanel 与实时对话共用同一函数）
  document.addEventListener('speakthread:draft-restored', e => {
    const pending = (e && e.detail && e.detail.pending) || [];
    for (const p of pending) {
      if (p && p.node && p.node.isConnected && p.sug && p.sug.f) attachCorrectionPanel(p.node, p.sug.f);
    }
  });
} catch (_) { /* 非浏览器环境忽略 */ }

// AI 回复：走后端 /api/llm/chat（带对话历史）；后端不可用时退回演示回复
export const input = document.getElementById('chat-input');
export const btnSend = document.getElementById('btn-send');
export const btnCancelLlm = document.getElementById('btn-cancel-llm');
export let aiBusy = false;
export let llmAbort = null;        // 当前在途请求的 AbortController
export let grammarAbort = null;    // 当前在途语法纠错请求的 AbortController（取消/切会话时一并停）
export let requestId = 0;          // 递增请求号：回调里校验，切会话后的迟到消息一律丢弃

// 切换会话（角色/场景/结束）时：取消在途请求，防止迟到消息串会话
// P1#5/#7 + 建议2：统一「收尾函数」——TTS 停播、录音强停、纠错请求中止都在这里，
// 四个入口（结束会话/切角色/切场景/进课程）共用，不再各处各写一半
// FIX-M18：切换/加载中的缓存守卫——/api/runtime/model-config 的 switching 字段
// （切换窗口 3~90 秒内为 true）。5 秒内复用上次结果，避免每次发送多打一次接口。
let _switchGuard = { at: 0, switching: false, running: '', ok: false };
async function modelSwitching() {
  const now = Date.now();
  if (now - _switchGuard.at > 5000) {
    const rc = await runtimeState();
    // FIX-R4-14（v0.7.12）：顺手缓存运行态别名与「后端是否有响应」，给发送前的 fastDemo 判定复用
    _switchGuard = { at: now, switching: !!(rc && rc.switching),
      running: (rc && rc.running && rc.running.alias) || '', ok: !!rc };
  }
  return _switchGuard.switching;
}
export function abortPendingReply() {
  if (llmAbort) { llmAbort.abort(); llmAbort = null; }
  ttsStop();
  stopRecordingNow();
  if (grammarAbort) { try { grammarAbort.abort(); } catch (_) {} grammarAbort = null; }
}
export function showBusy(busy) {
  aiBusy = busy;
  btnCancelLlm.style.display = busy ? '' : 'none';
  btnSend.disabled = busy;
  input.placeholder = busy ? 'AI 正在回复中…可点「✋ 取消」停止' : '也可以打字输入…（Enter 发送）';
  // S-02：忙碌结束后自动恢复麦克风（micRestore 是函数声明，提升保证此处可调用）
  if (!busy) micRestore();
}
btnCancelLlm.addEventListener('click', () => {
  if (llmAbort) llmAbort.abort();
  // P2：在途语法纠错也一并停——否则纠错徽章会在「已取消」之后冒出来
  if (grammarAbort) { grammarAbort.abort(); grammarAbort = null; }
});

export async function send(text, source) {
  const t = (typeof text === 'string' ? text : input.value).trim();
  if (!t) return;
  if (aiBusy) {
    // 忙碌期间再发：可见提示，不静默吞掉（输入框文字保留）
    micHint.textContent = '⏳ AI 正在回复中…请稍候，或点「✋ 取消」停止生成';
    micHint.classList.add('rec');
    clearTimeout(send._hintTimer);
    send._hintTimer = setTimeout(() => micHint.classList.remove('rec'), 2500);
    return;
  }
  // FIX-M18（文档 02 §5.4 / E-11）：模型切换窗口期（旧进程已停、新模型加载中）
  // 发送前拦截——提示稍后重试，不打后端拿错误、也不塞演示回复；5 秒缓存防每次发送多打接口
  if (await modelSwitching()) {
    micHint.textContent = '🔄 模型正在切换/加载中，本条消息暂不处理，请稍候重试';
    micHint.classList.add('rec');
    clearTimeout(send._hintTimer);
    send._hintTimer = setTimeout(() => micHint.classList.remove('rec'), 2500);
    return;
  }
  hideSttReview(); // FEAT-03：真正发出消息 → 收起确认条（回车发送路径）
  const grammarOn = prefSwitch('grammar');
  // FIX-R4-14（v0.7.12）：首跑/未加载模型时的「快速演示通道」——本地 llama.cpp 端点确认没在跑模型、
  // 也不在切换中 → 不再发 /api/llm/grammar、/api/llm/chat 这些注定失败/409 的请求（旧版每次都要等
  // 错误回包 + 后端日志刷 INTERNAL），直接给演示回复 + 规则兜底纠错，首跑 1 秒内出结果。
  // 判定复用 modelSwitching() 5 秒缓存的运行态；端点不是本地 llama（如自定义远端）时保持原路径。
  let fastDemo = false;
  if (_switchGuard.ok && !_switchGuard.switching && !_switchGuard.running) {
    try { fastDemo = isLocalLlamaEndpoint((await llmConfig()).endpoint); } catch (_) { fastDemo = false; }
  }
  // 评审BUG-07（P1-2）：本轮真实耗时起点——回复完成时折算分钟计入进度
  const t0 = Date.now();
  const myDiv = addMsg('me', t, null);
  // FEAT-02（M3）：会话统计起点 + 语音来源标记（复盘归档用）
  if (!sessionStartedAt) setSessionStartedAt(Date.now());
  if (source === 'voice') myDiv.dataset.voice = '1';
  // 新词收集（FIX-R5-06，v0.7.12，评审 P1-3）：旧版把用户输入里「词库没有的词」全部算「接触生词」
  // → 小结出现「接触生词：suggested、take、rest」这类普通词。现在只统计用户主动行为的词：
  // 点开查词成功的词（dict.js 派发事件 → noteSessionWord）或加入生词本的词。
  markVisited(); // 产品建议 2.1.4：首次开口聊天即标记已访问，下次不再显示引导卡
  if (typeof text !== 'string') input.value = '';
  // C-02：统一分配一次请求号（此前语法与回复各 ++requestId 一次，
  // 语法回调里 rid0 === requestId 永远为 false → 纠错结果从不插入）
  const rid = ++requestId, key = chatKey();
  // 语法反馈（异步，失败静默；会话校验通过才插入，避免串会话）
  // BUG-04：徽章可点击展开——面板里「原文 / 修正后整句」对照 + 逐条问题说明
  if (grammarOn) {
    // FIX-R4-14：回调体抽成 applyGrammar，正常路径（/api/llm/grammar）与 fastDemo 路径（前端规则兜底）共用
    const applyGrammar = f => {
      if (!f || rid !== requestId || key !== chatKey() || !myDiv.isConnected) return;
        // FIX-R6-02 改动 5（v0.7.13，评审 R6-13 灰徽章降噪）：verdict=unverified 不再画任何可见徽章
        //   ——没把握就不打扰正确句（宁缺毋错）；只在气泡留不可见的 data 痕迹供调试，
        //   不进纠错统计、不进错题本、不参与「修正句」复制。
        if (f.unverified) {
          const ub = myDiv.querySelector('.bubble');
          if (ub) ub.dataset.corrUnverified = '1'; // 留痕（不可见）；后端 verdict 字段仍在响应里
          // FIX-R9-WP5（v0.7.16，评审 R9-P1-4）：「没把握」不再静默——气泡下加一行低对比度
          // 小字（title 带后端 hint 全文）；不弹 toast、不进错题本/弱点统计、不影响复制。
          if (f.hint) {
            const note = document.createElement('div');
            note.className = 'corr-unverified-hint';
            note.textContent = '🤔 这句我没把握判对错（不自动修改）';
            note.title = f.hint;
            myDiv.appendChild(note);
          }
          return;
        }
        attachCorrectionPanel(myDiv, f);
    };
    if (fastDemo) {
      // 演示模式：本地没有可用的对话模型 → 直接走前端内置规则（与后端 grammar_rules 同口径），不白打请求
      Promise.resolve().then(() => applyGrammar(checkGrammar(t)));
    } else {
      // P2：给本次纠错配独立取消控制器——取消生成/切会话时一并停掉（不再跑完仍冒徽章）
      const gAc = new AbortController();
      grammarAbort = gAc;
      const gSig = window.AbortSignal && AbortSignal.any
        ? AbortSignal.any([AbortSignal.timeout(TIMEOUT.grammar), gAc.signal])
        : gAc.signal;
      grammarFeedback(t, gSig).then(applyGrammar).catch(() => {});
    }
  }
  // AI 回复：流式逐字上屏，可取消
  llmAbort = new AbortController();
  showBusy(true);
  // FIX-R4-14：fastDemo 不发请求、不挂「…」占位（避免闪一下占位气泡）
  const typing = fastDemo ? null : addMsg('ai', '…', null, { silent: true });
  if (typing) typing.querySelector('p').classList.add('typing');
  let started = false;
  // P2-4 计数口径：演示回复标记 demoUsed=true，不计 rounds（finally 里也要读，故声明在 try 外）
  let demoUsed = false;
  try {
    if (fastDemo) {
      // FIX-R4-14：直接上屏演示回复（不计轮数/时长，不进学习统计），横幅/提示与旧版演示分支一致
      const demo = demoReply();
      demoUsed = true;
      addMsg('ai', demo, null, { noTrans: true, demo: true });
      history.push({ role: 'user', content: t });
      history.push({ role: 'assistant', content: demo });
      toast('🤖 演示模式：本地对话模型还没加载，当前为演示回复（不计入学习统计）。点顶部横幅的「▶ 立即启用」即可真实对话。', 'info');
      refreshLlmBanner();
      return;
    }
    const reply = await llmReply(t, {
      abortSignal: llmAbort.signal,
      onDelta: full => {
        // 会话已切走 / 有更新的请求 → 丢弃
        if (rid !== requestId || key !== chatKey()) return;
        started = true;
        typing.querySelector('p').textContent = full;
        typing.querySelector('p').classList.remove('typing');
        chatScroll.scrollTop = chatScroll.scrollHeight;
      },
    });
    if (rid === requestId && key === chatKey()) {
      // C-01 连带 bug：先移除流式占位（typing 气泡），再上屏正式消息（负责朗读/翻译），
      // 避免 AI 回复显示两条（此前 typing 气泡从未被移除）
      typing.remove();
      if (reply) addMsg('ai', reply);
      // 2026-12-31：真实回复成功 → 顶部状态条按运行态刷新（运行中则收起）
      refreshLlmBanner();
    }
  } catch (e) {
    console.error('[llm-chat error]', e);
    if (typing) typing.remove();
    // 🟡3 连带：STREAM_IDLE_TIMEOUT（上游流空闲超时，llm.js 兜底中止）按「中断」口径处理，
    // 不再落进演示回复分支
    const cancelled = e.name === 'AbortError' || e.code === 'STREAM_IDLE_TIMEOUT';
    const interrupted = cancelled && e.code === 'STREAM_IDLE_TIMEOUT';
    if (!cancelled && rid === requestId && key === chatKey()) {
      // FIX-M18（文档 02 §5.4 / E-11）：切换窗口期（3~90s）旧模型已停、新模型未就绪，
      // 聊天直接失败——先查运行配置：正在切换/加载中 → 提示稍后重试，
      // 不再用演示回复替代真实回复（演示文案会被误当成 AI 老师的回答）。
      const rc = await runtimeState();
      const switching = !!(rc && rc.switching);
      if (switching) {
        addMsg('ai', '模型正在切换/加载中，本条消息未处理，请稍等片刻后重试。', null, { noTrans: true });
        toast('🔄 模型切换中，请稍候重试（完成后会自动恢复正常对话）。', 'info');
        // 🔵3（审查修复）：拦截分支也入历史——否则用户接着发下一条时这条消息
        // 不在 LLM 上下文里（demo 分支同口径）
        history.push({ role: 'user', content: t });
        refreshLlmBanner();
      } else if (e.code === 'MODEL_NOT_LOADED') {
        // 2026-12-31（M-04 连带）：后端 409——运行中的模型与所选不符（llmReply 已自动重试过一次，
        // 到这里说明仍对不上）。展示真实原因（含正在运行的模型名），不塞演示回复。
        addMsg('ai', e.message || '本地模型未就绪，本条消息未处理。', null, { noTrans: true }); // addMsg 内部已 esc
        // 🟡6（审查修复）：后端错误文本经 esc() 后再拼 toast HTML
        // 🔵3：用户消息入历史，重试/续聊不丢上下文
        history.push({ role: 'user', content: t });
        toast('⚠️ ' + esc(e.message || '模型未加载') + '，可在设置页核对当前模型。', 'warn', {
          actionText: '去设置',
          onAction: () => { const nav = document.querySelector('.nav-item[data-page="settings"]'); if (nav) nav.click(); },
        });
        refreshLlmBanner();
      } else {
        // 其余失败（含 LLM_NOT_RUNNING：本地对话模型没加载）→ 演示回复兜底，不阻塞用户练习。
        // 2026-12-31（P1-6）：LLM_NOT_RUNNING 是 llmReply 在确认 running.alias 为空后直接抛的——
        // 没有发过 HTTP，所以不会再有旧版「白等 5~7 秒」的问题。
        const demo = demoReply();
        demoUsed = true;
        // D-02：演示回复标记 demo——归档带 demo 字段，恢复时不翻译不朗读
        addMsg('ai', demo, null, { noTrans: true, demo: true });
        history.push({ role: 'user', content: t });
        history.push({ role: 'assistant', content: demo });
        // FIX-02（评审 F-2）：演示回复必须显式标识——toast 提示 + 顶部状态条给出下一步动作
        //（「▶ 立即启用」或「去模型库」；旧版 toast 只有「去后台排障」）
        toast(e.code === 'LLM_NOT_RUNNING'
          ? '🤖 演示模式：本地对话模型还没加载，当前为演示回复（不计入学习统计）。点顶部横幅的「▶ 立即启用」即可真实对话。'
          : '🤖 演示模式：本地 AI（llama-server）未启动，当前为演示回复，不计入学习统计。', 'info');
        refreshLlmBanner();
      }
    } else if (cancelled && started && rid === requestId && key === chatKey()) {
      // 用户主动取消但已生成部分内容：移除流式占位，保留已上屏文本作为一条正式 AI 消息
      const kept = typing.querySelector('p').textContent.trim();
      typing.remove();
      // P2：取消触发的残句不再朗读（silent）——半截英文读出来干扰用户
      if (kept) addMsg('ai', kept, null, { silent: true });
      micHint.textContent = interrupted ? '回复中断：上游流超时停止推送，已保留收到的部分，可重发。' : '已取消生成。';
    } else if (cancelled && !started && rid === requestId && key === chatKey()) {
      // C-05：一个字都没收到就取消——此前无任何提示，用户以为「发送没反应」。
      // 移除占位并在自己消息上标注「已取消生成」，aiBusy 由 finally 复位。
      typing.remove();
      if (myDiv.isConnected) myDiv.querySelector('.bubble').insertAdjacentHTML('beforeend',
        `<span class="correction">${interrupted ? '回复超时' : '已取消生成'}</span>`);
      micHint.textContent = interrupted ? '回复超时：未收到内容（上游流停摆），请重试。' : '已取消生成，未收到回复。';
    }
  } finally {
    llmAbort = null;
    if (rid === requestId) {
      showBusy(false);
      // P2-4 计数口径：演示回复不计 rounds，只计真实回复的轮数
      // real_reply=true 时才计 1 round（真实 LLM 回复），演示回复不计
      const realReply = started && !demoUsed;
      if (realReply) noteSessionRealRound(); // FIX-07：本会话真实轮次 +1（结束会话确认门槛用）
      // 评审BUG-07：本轮耗时折算分钟（下限 0.2 / 上限 2，两位小数），
      // 仅真实回复计入——演示回复不算学习时长
      const roundMins = realReply ? +Math.min(2, Math.max(0.2, (Date.now() - t0) / 60000)).toFixed(2) : 0;
      // R10 WP1（A1-2）：secs 与 mins 同源（本轮真实耗时秒数，服务端校验后并入累计）
      const roundSecs = realReply ? Number(((Date.now() - t0) / 1000).toFixed(2)) : 0;
      // BUG-01：课时练习中的每轮真实回复写回后端 progress（标记该课时完成），
      // 聊满全部课时自动触发「完成本课」闭环；非练习场景照旧只计轮数
      // FIX-05/07：必须同时满足「在课程练习中」且课时归属校验通过才记课时，否则只计轮数
      // NEW-01：归属判定只读状态机 isLessonActive()（文档 4.1 第 4 点）——
      // 串课/残留课时一律拒绝记课时，假入口消失
      const inLesson = realReply && isLessonActive();
      if (inLesson) lessonRoundDone(roundMins);
      else reportProgress('chat', { mins: roundMins, secs: roundSecs, rounds: realReply ? 1 : 0, real_reply: realReply });
    }
  }
}

// FIX-R6-04（v0.7.13）：面板构建抽成导出的视图函数——发送流程与「重放 / 历史恢复」（history.js）共用；
// 建议徽章文案统一写入 div._sug（归档存 _sug、恢复读 _sug，不再解析徽章文本）。
// 以下主体为原 applyGrammar 内联逻辑原样搬移（缩进未改），仅 myDiv→div、记账走 fixbook 纯函数。
export function attachCorrectionPanel(div, f) {
  const bubble = div.querySelector('.bubble');
  if (!bubble) return;
    // 徽章文案保持一行（归档 .correction 字段读它），对照面板单独挂在气泡里
    // FIX-02：tooltip 标「仅供参考」——3B 模型纠错可能误报，不作为权威判定
    // FIX-R3-03：engine 展示映射为中文可读名
    const isLlm = f.source === 'llm';
    const ENGINE_NAMES = { 'qwen2.5-3b': '本地模型 Qwen2.5-3B', 'qwen2.5-7b': '本地模型 Qwen2.5-7B' };
    const engineLabel = ENGINE_NAMES[f.engine] || f.engine || '';
    const nRows = (f.rows && f.rows.length) || 0;
    const nSuggest = nRows || (f.wholeSentence ? 1 : 0);
    // FEAT-R5-02（v0.7.12，评审 P0-2）：纠错确认制——AI 建议默认只是「建议」，
    // 不进复盘素材（sessionFixes）、不进错题本、不计入「语法纠错 N 处」；只有用户点「👍 采纳」才入账。
    // 规则来源（source 不是 llm：后端规则 / 前端演示规则）仍自动入账，不增加点击负担。
    let confirmed = !isLlm;
    const fixItems = () => {
      if (f.wholeSentence && f.corrected) return [{ before: f.original || '', after: f.corrected || '', why: '整句更自然' }];
      return (f.rows || []).map(r => ({ before: r.fragment || '', after: r.fix || '', why: r.why || '' }));
    };
    // FIX-R7-07（v0.7.14）：幂等入账 —— 同 (before, after) 已在账本（草稿带回）则复用同一对象引用，
    // 仍然算作「本面板负责的项」→ 忽略时可被 unpush 撤销，采纳时由 acceptWith 替换，账本永远只有一条。
    // 词级去重：同一词在同一会话只记最新一条（LLM 换写法也不重复占位）。
    const pushSessionFixes = () => {
      const items = fixItems();
      const byWord = new Map();
      for (const it of items) {
        const w = (it.before || '').split(/\s+/)[0];
        const prev = byWord.get(w);
        if (!prev || fixKeyOf(prev) !== fixKeyOf(it)) byWord.set(w, it);
      }
      const list = Array.from(byWord.values());
      const kept = dedupeByWord(sessionFixDedup, list, 50);
      return pushIdempotent(sessionFixes, kept, 50);
    };
    const unpushSessionFixes = (pushed) => {
      for (const it of pushed) { const i = sessionFixes.indexOf(it); if (i >= 0) sessionFixes.splice(i, 1); }
    };
    let pushedFixes = isLlm ? [] : pushSessionFixes();
    const badgeCls = isLlm ? 'correction llm' : 'correction';
    // FIX-R5-11（v0.7.12，评审 P1-6）：重写「重写/倒装式肯定句」类病句时，规则层给 fixed 仍是乱句 →
    // 有 rows 修正且 corrected 明显不合理（含连续两个句号/问号、或修正后与原句相同）时不展示「采纳整句」。
    // 说明：规则层已扩了 4 条覆盖 there is many / do+情态 / it's rain / said me that；这里只做前端兜底。
    const badgeText = isLlm
      ? (nRows ? `🤔 AI 建议 ${nSuggest} 处 · 点开确认`
              : (f.wholeSentence ? '🤔 AI 整句建议 · 点开确认' : (f.summary || '🤔 AI 建议 · 点开确认'))) // FIX-R6-02 改动 4：整句建议徽章统一口径
      : f.summary;
    // FIX-R6-04：建议徽章打 data-sug 标记，文案写入 div._sug——归档存 _sug、恢复读 _sug，不再解析徽章文本
    bubble.insertAdjacentHTML('beforeend',
      `<span class="${badgeCls}" data-corr="1" data-sug="${isLlm ? '1' : '0'}" title="AI 纠错仅供参考（${esc(f.source || '本地规则')} · ${esc(engineLabel)}）">${esc(badgeText)}${isLlm ? '<span class="corr-tag">AI 建议</span>' : ''}</span>`);
    // FIX-R6-05：_sug 存完整载荷 { f, resolved }——草稿 v2 归档存它、恢复时 attachCorrectionPanel 重建面板
    div._sug = { f: f, resolved: 'pending' };
    const panel = document.createElement('div');
    panel.className = 'corr-panel';
    panel.hidden = true;
    panel.innerHTML =
      `<div class="corr-row"><span class="corr-label orig">原文</span><span>${tokenizeWords(f.original)}</span></div>` +
      (f.corrected ? `<div class="corr-row"><span class="corr-label fixed">${isLlm ? 'AI 建议' : '修正'}</span><span>${tokenizeWords(f.corrected)}</span></div>` : '') +
      ((f.rows.length || f.legacy.length)
        ? `<ul class="corr-issues">${f.rows.map(r =>
            `<li>${r.fragment ? `「${esc(r.fragment)}」` : ''}${r.fix ? ` → 「${esc(r.fix)}」` : ''}${r.why ? ` · ${esc(r.why)}` : ''}</li>`
          ).join('') + (f.legacy.length ? `<li>${f.legacy.map(esc).join('；')}</li>` : '')}</ul>`
        : '') +
      (isLlm
        ? `<div class="corr-unverified-note">${f.verified === true ? 'AI 建议（已通过本地复核）' : 'AI 建议（未经复核，请自行判断）'}——采纳后才会记入本次复盘与错题本。</div>` + // FIX-R6-02 改动 4：面板文案跟着 verified 字段走
          '<button class="corr-accept" type="button">👍 采纳</button>' +
          '<button class="corr-edit" type="button">✍️ 改一下再记</button>' +
          '<button class="corr-ignore" type="button">忽略此建议</button>'
        : '') +
      '<button class="corr-bad" type="button">👎 这条纠错不对</button>';
    bubble.appendChild(panel);
    const badge = bubble.querySelector('.correction[data-corr="1"]');
    badge.addEventListener('click', () => {
      panel.hidden = !panel.hidden;
      // R8 补修（评审 P2-02）：展开纠错面板后滚到面板底部——旧版「采纳/忽略」等操作
      // 落在固定输入栏下方被遮挡，核心动作藏在折叠线以下
      if (!panel.hidden && typeof panel.scrollIntoView === 'function') panel.scrollIntoView({ block: 'nearest' });
    });
    // FIX-R3-03 + FIX-R5-02：错题本归档——规则命中自动入；LLM 建议只有「采纳 / 改一下再记」才入。
    const ruleHit = String(f.source || '').includes('rule');
    const archiveEligible = ruleHit || f.confidence === 'high';
    const whyText = ((f.rows && f.rows[0] && f.rows[0].why) || (f.legacy && f.legacy[0]) || '');
    const errCat = String((f.rows || []).map(r => r && r.cat).find(Boolean) || guessCatFromFix(f.original, f.corrected || '') || '').slice(0, 32); // FIX-R5-04 + FIX-R6-04：错误类目随错题上报；拿不准走保守映射，仍拿不准不归类
    let archivedId = '', ignored = false, accepted = false;
    const deleteArchived = () => {
      if (!archivedId) return;
      fetch('/api/mistakes/delete', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: archivedId }), signal: AbortSignal.timeout(TIMEOUT.report),
      }).catch(() => {});
      archivedId = '';
    };
    const postMistake = (fixedText) => fetch('/api/mistakes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ orig: f.original, fixed: fixedText || f.corrected, kind: "sentence", // NEW-R2-03：聊天整句纠错标类型
        why: String(whyText).slice(0, 200), scene: activeScene(), cat: errCat }),
      signal: AbortSignal.timeout(TIMEOUT.report),
    });
    const sendFeedback = (verdict, correctedText) => fetch('/api/grammar/feedback', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: f.original, corrected: correctedText != null ? correctedText : (f.corrected || ''),
        detail: (f.rows || []).slice(0, 8), source: f.source || '', engine: f.engine || '',
        verdict }),
      signal: AbortSignal.timeout(TIMEOUT.report),
    }).catch(() => null);
    if (!isLlm && backendOnline && archiveEligible && f.corrected && f.corrected.trim() !== f.original.trim()) {
      postMistake().then(r => (r && r.ok ? r.json() : null)).then(d => {
        if (d && d.id) { archivedId = d.id; if (ignored) deleteArchived(); }
      }).catch(() => {});
    }
    const acceptBtn = panel.querySelector('.corr-accept');
    const editBtn = panel.querySelector('.corr-edit');
    const igBtn = panel.querySelector('.corr-ignore');
    const badBtn = panel.querySelector('.corr-bad');
    // 采纳（含「改一下再记」）：入复盘素材 + 进错题本 + 反馈 accept
    const acceptWith = (fixedText, edited) => {
      if (accepted) return;
      // R11-WP2（评审 R11-P0-02）：建议与原文无实质差异（大小写/首尾空白也算相同）→
      // 不记 accepted、不反馈 accept、徽章不变绿——提示用户「未改动」，别制造假修正。
      if (isNoChangeFix(f, fixedText)) {
        if (acceptBtn) { acceptBtn.textContent = '✓ 与原文相同，未记入'; acceptBtn.disabled = true; }
        if (editBtn) editBtn.disabled = true;
        toast('这条建议与原文相同，未记入复盘/错题本', 'info');
        return;
      }
      accepted = true; confirmed = true; ignored = false;
      // FIX-R6-04：统一——先撤掉本面板上一次的入账（重试/改一下再记），再入账一次
      // （recordAcceptedFix 纯函数：fixedText 与原文相同 → 不计）
      const entry = recordAcceptedFix(f, fixedText, edited);
      if (pushedFixes.length) { unpushSessionFixes(pushedFixes); pushedFixes = []; }
      // FIX-R7-07：同 (before, after) 已在账本（草稿带回）不再重复入账，账本只保留一条
      if (entry && !sessionFixes.some(x => fixKeyOf(x) === fixKeyOf(entry)) && sessionFixes.length < 20) {
        sessionFixes.push(entry); pushedFixes.push(entry);
      }
      if (div._sug) div._sug.resolved = 'accepted'; // FIX-R6-05：草稿 v2 状态同步
      if (backendOnline && fixedText && fixedText.trim() !== String(f.original || '').trim()) {
        postMistake(fixedText).then(r => (r && r.ok ? r.json() : null)).then(d => {
          if (d && d.id) { archivedId = d.id; if (ignored) deleteArchived(); }
        }).catch(() => {});
      }
      sendFeedback('accept', fixedText);
      if (acceptBtn) { acceptBtn.textContent = edited ? '✓ 已修改并记入' : '✓ 已采纳'; acceptBtn.disabled = true; }
      if (editBtn) editBtn.disabled = true;
      if (igBtn) igBtn.textContent = '撤销采纳';
      if (badge) badge.classList.remove('llm');
    };
    if (acceptBtn) acceptBtn.addEventListener('click', () => acceptWith(f.corrected, false));
    if (editBtn) editBtn.addEventListener('click', () => {
      if (editBtn.disabled) return;
      openModal({
        title: '✍️ 改一下再记',
        bodyHtml: `<p class="report-sub">把 AI 的建议改成你认为正确的说法，确认后记入本次复盘与错题本。</p>
          <textarea id="corr-edit-input" rows="3" style="width:100%;font-size:var(--fs-base)">${esc(f.corrected || '')}</textarea>`,
        okText: '保存并记入',
        onConfirm: () => {
          const el = document.getElementById('corr-edit-input');
          const v = (el && el.value || '').trim();
          if (!v) { toast('请输入修改后的句子', 'info'); return false; }
          acceptWith(v, true);
          return true;
        },
      });
    });
    if (igBtn) igBtn.addEventListener('click', () => {
      if (!isLlm) { ignored = true; badge.remove(); panel.remove(); deleteArchived(); return; }
      if (accepted) {
        // 撤销采纳：撤回复盘素材与错题本（反馈保留 accept，不重复记 reject）
        accepted = false; confirmed = false; ignored = true;
        unpushSessionFixes(pushedFixes); pushedFixes = [];
        deleteArchived();
        if (div._sug) div._sug.resolved = 'pending'; // FIX-R6-05：回到可再采纳状态
        if (acceptBtn) { acceptBtn.textContent = '👍 采纳'; acceptBtn.disabled = false; }
        if (editBtn) editBtn.disabled = false;
        igBtn.textContent = '忽略此建议';
        if (badge) badge.classList.add('llm');
        return;
      }
      ignored = true; confirmed = false;
      unpushSessionFixes(pushedFixes); pushedFixes = [];
      if (div._sug) div._sug.resolved = 'ignored'; // FIX-R6-05：草稿 v2 状态同步
      badge.remove(); panel.remove(); deleteArchived();
    });
    if (badBtn) badBtn.addEventListener('click', () => {
      if (badBtn.disabled) return;
      badBtn.disabled = true;
      sendFeedback('reject').then(d => {
        badBtn.textContent = d && d.ok ? '✓ 已记录反馈' : '反馈失败';
        if (!(d && d.ok)) badBtn.disabled = false;
      });
    });
}
document.getElementById('btn-send').addEventListener('click', () => send());
input.addEventListener('keydown', e => { if (e.key === 'Enter') send(); });

// ---------- K-03 完成本课：课时练习结束后上报进度（真实用时 + 课程/课时下标）----------
export function hideFinishBtn() {
  const b = document.getElementById('btn-finish-lesson');
  if (b) b.style.display = 'none';
  // 产品建议 2.2：课时横幅随「完成本课」/会话结束一起收起（按钮在横幅内，横幅一起藏）
  const banner = document.getElementById('lesson-banner');
  if (banner) banner.style.display = 'none';
}
export const finishBtn = document.getElementById('btn-finish-lesson'); // K-03：按钮缺失时不崩（防御）
// R8 WP2（§2.4 结课契约）：完成门槛=服务端结课标准本地预判——
//   口语路径：真实回复 ≥3 轮 且 本课目标句跟读达标（最佳分 ≥60）≥1 句；
//   打字路径（无麦/拒绝授权）：真实回复 ≥5 轮 且 本课小测全对（服务端 3/3）。
// 本地只预判按钮可否点；点击后仍由服务端 lesson_complete 复核（不足 → 422 提示缺口）。
export function syncFinishGate() {
  const b = finishBtn || document.getElementById('btn-finish-lesson');
  if (!b) return;
  if (!isLessonEngaged()) return;
  const st = lessonStats();
  const c = activeCourse, l = activeLesson;
  const targetAttempts = l ? countTargetAttempts(l.sentences) : 0;
  const quiz = c && l ? getLastQuizAttempt(String(c.id != null ? c.id : c.idx), l.idx) : null;
  const speakingOK = st.realReplies >= 3 && targetAttempts >= 1;
  const typedOK = st.realReplies >= 5 && !!quiz && quiz.perfect && quiz.total >= 3;
  if (!speakingOK && !typedOK) {
    b.disabled = true;
    b.setAttribute('aria-disabled', 'true');
    const missing = st.realReplies < 3
      ? `还需 ${3 - st.realReplies} 轮真实对话`
      : (targetAttempts < 1 ? '还需跟读比对 1 句目标句（🎤）' : (typedOK ? '' : '或完成小测并全对（打字路径）'));
    b.textContent = `完成本课（${missing}）`;
    b.title = '结课需要学习证据：真实回复≥3 轮且目标句跟读≥1 句；或（无麦时）≥5 轮且小测全对';
  } else if (b.disabled) {
    b.disabled = false;
    b.removeAttribute('aria-disabled');
    b.textContent = '✅ 完成本课';
    b.title = '';
  }
}
// FIX-R2-01：单课完成 → 横幅/按钮/话筒提示切到"已完成，待收尾"态（不退出，等用户点「结束课时」）
function markLessonDone() {
  const banner = document.getElementById('lesson-banner');
  const goalEl = document.getElementById('lesson-banner-goal');
  const fin = document.getElementById('btn-finish-lesson');
  if (banner) banner.classList.add('is-done');
  if (goalEl && goalEl.textContent && !goalEl.textContent.startsWith('✅')) {
    goalEl.textContent = '✅ 本课已完成 · ' + goalEl.textContent;
  }
  if (fin) fin.textContent = '结束课时';
  const hint = '✅ 本课已完成，可继续自由练习；点「结束课时」收尾。';
  setMicIdleHint(hint);
  micHint.textContent = hint;
}
export function resetLessonBanner() {
  const banner = document.getElementById('lesson-banner');
  if (banner) banner.classList.remove('is-done');
  const fin = document.getElementById('btn-finish-lesson');
  if (fin) fin.textContent = '✅ 完成本课';
}
// FIX-07：退出课程模式 = 清课程态 + 清课时 prompt + 收横幅/按钮（唯一口径，各处统一调用）
// NEW-01：状态机经 exitLessonMode 统一退出（幂等——会话结束/切场景/恢复存档/完成都走这里）
export function exitLessonMode() {
  smExit('manual'); // NEW-01：状态机 phase 回 idle（幂等，idle 时 no-op）
  clearActiveLesson();
  resetLessonPrompt();
  resetLessonBanner(); // FIX-R2-01：复位横幅完成态与按钮文案（下次进课时从「✅ 完成本课」开始）
  hideFinishBtn();
  setMicIdleHint(MIC_IDLE_DEFAULT); // FIX-22：退出课程模式 → 话筒提示回默认口径
}
if (finishBtn) finishBtn.addEventListener('click', async () => {
  // FIX-R2-01：接受 lesson_active 与 lesson_completed 两种 phase（已完成为"待收尾"）
  if (!isLessonEngaged() || !activeCourse || !activeLesson || !isLessonOfCourse(activeCourse, activeLesson)) {
    setNotice('⚠️ 当前不在课程练习中。请先在课程页选中课时并点「开始练习」。');
    return;
  }
  // R8 WP2（§2.4 结课契约）：完成必须有学习证据——组装 evidence 走
  // activity=lesson_complete，服务端复核（口语路径：真实轮次≥3 且目标句练习≥1；
  // 打字路径：真实轮次≥5 且小测全对）。证据不足 → 422，提示缺口，不退出练习。
  const st = lessonStats();
  const course = activeCourse, lesson = activeLesson, startMs = lessonStartAt;
  const courseId = String(course.id != null ? course.id : course.idx);
  const evidence = { real_rounds: st.realReplies, target_attempts: countTargetAttempts(lesson.sentences) };
  const quiz = getLastQuizAttempt(courseId, lesson.idx);
  if (quiz && quiz.id) evidence.quiz_attempt_id = quiz.id;
  let done;
  try {
    done = await apiPost('/api/progress',
      { activity: 'lesson_complete', course_idx: course.idx, lesson_idx: lesson.idx, evidence },
      TIMEOUT.report, true);
  } catch (e) {
    const d = (e && e.detail) || {};
    const got = d.got || {};
    setNotice(`⚠️ 学习证据不足，暂不能记完成（真实 ${got.realRounds != null ? got.realRounds : st.realReplies} 轮 · `
      + `目标句练习 ${got.targetAttempts != null ? got.targetAttempts : evidence.target_attempts} 句 · `
      + `小测 ${got.quizBest || '无'}）。可在横幅「🎯 本课目标句」跟读比对，或做右侧课后小测。`);
    return;
  }
  // 计时拆分防双计：总时长 target 与已上报 minsReported 的差值才补报（不带 lesson_idx）
  const target = Math.max(0, Math.floor((Date.now() - lessonStartAt) / 60000));
  const delta = Math.max(0, target - st.minsReported);
  if (delta > 0) {
    await reportProgress('course', { mins: delta, course_idx: course.idx });
    noteMinsReported(target);
  }
  // 服务端已写 day.lessons → 同步本地缓存后刷新课程卡/抽屉（同一数据源）
  await refreshHomeProgress().catch(() => {});
  renderCoursesPage(); // 课程卡从同一 day.lessons 数据源刷新
  if (drawer.classList.contains('open')) showCourseDetail(course.idx); // 抽屉开着：同步头部
  // NEW-01：状态机推态 lesson_completed（整课完成 → course_completed + exit 回调退出课程模式）
  const map = ((loadLocalProgress().day || {}).lessons || {})[String(course.idx)] || {};
  const courseDoneNow = completeLesson(course.idx, lesson.idx, map);
  // FEAT-01：收尾前先组建课时记录（activeCourse/activeLesson/lessonStartAt 马上会被 exitLessonMode 清掉，先取值）
  const run = buildLessonRun(course, lesson, {
    stats: st, startedMs: startMs,
    fixes: sessionFixes, newWords: sessionNewWords, // 本会话语法纠正 + 新词（history.js 会话跟踪）
  });
  exitLessonMode(); // 幂等：整课完成时 exit 回调已退出，这里 no-op
  clearScoreTrack(); // FEAT-01：本课跟读评分跟踪清零（下一课时重新累计）
  micHint.textContent = '课时已结束，用时已记录 ✅';
  // FEAT-01：落库失败不阻断收尾流程——只提示可重试（文档：即使保存失败也不阻断结束）
  saveLessonRun(run)
    .then(d => debriefSavedToast(!!d.ok, !!d.duplicate))
    .catch(e => debriefSaveFailedToast(e));
  // FEAT-02：目标句打卡回写弱点画像（sentence_pattern）——advisory=true 不计（FIX-01 口径），
  // bestScore>=85 记 correct（连续 3 次 → 后端权重衰减），<85 记 incorrect（streak 清零）。
  // 静默上报：失败不弹 toast、不阻断收尾；eventId 按课时+句子幂等（重练同课不重复入账）。
  reportLessonTargets(run);
  // FEAT-01：Debrief 成果卡（真实回复 ≥1 轮已由上方门槛保证；0 轮进不到这里）。
  // 动作复用 courses.js 的 startLessonPractice（原「开始练习」同一条流程）；
  // 「回课程页」走导航点击（与 endSessionNow 的「查看历史」同款做法，不 import main.js）。
  showLessonDebrief(run, {
    retry: () => startLessonPractice(course, lesson),
    next: run.nextLessonIdx != null && Array.isArray(course.lessons) && course.lessons[run.nextLessonIdx]
      ? () => startLessonPractice(course, course.lessons[run.nextLessonIdx])
      : undefined,
    back: () => { const nav = document.querySelector('.nav-item[data-page="courses"]'); if (nav) nav.click(); },
  });
});

// FEAT-02：课时目标句 → /api/weakness/events drill_done（sentence_pattern）。
// 只报「练过且打了分」的目标句（attempts>0 且 bestScore 有值）；advisory=true 跳过（FIX-01）。
// 幂等：eventId = lesson:<runId>:<目标句序>，同一条课时记录重复收尾不重复入账。静默失败。
function reportLessonTargets(run) {
  const targets = Array.isArray(run && run.targets) ? run.targets : [];
  targets.forEach((t, i) => {
    if (!t || t.advisory === true || !(Number(t.attempts) > 0) || t.bestScore == null) return;
    const correct = Number(t.bestScore) >= 85;
    reportDrillDone('sentence_pattern', correct, `lesson:${run.id}:${i}`, 'lesson')
      .then(() => markFocusDone('sentence_pattern')) // R8 WP2（AC-WP2-05）：真实跟读/练习完成 → 自动点亮今日重点
      .catch(() => {});
  });
}

// ---------- BUG-01 课时练习闭环：对话轮数写回（R8 起完成态改由证据把关） ----------
// 口径：课时练习中每轮「真实 LLM 回复」写回后端 /api/progress（activity=chat）。
// R8 WP2（§2.3）：activity=chat 不再自动记课时完成——完成必须由「完成课时」按钮
// 带学习证据走 activity=lesson_complete（服务端复核证据，不足 422）。本函数只写统计
// 与刷新界面，完成态由 syncFinishGate 按证据门槛重新评估。
export async function lessonRoundDone(roundMins, roundSecs) {
  const c = activeCourse, l = activeLesson;
  // NEW-01：归属判定只读状态机 isLessonActive()——状态机已退出的残留态不再记课时
  if (!isLessonActive() || !c || !l) return;
  // FIX-03：真实轮次 +1，本轮耗时计入「已上报分钟」（收尾只补差值，不重复计时）
  const rm = roundMins || 0.2;
  // R10 WP1（A1-2）：secs 同源秒数（后端以 secs 为准校验累计）；未传时按 mins 折算
  const secs = roundSecs != null ? Math.max(1, Number(roundSecs)) : Math.max(1, Number((rm * 60).toFixed(2)));
  noteRealReply();
  noteMinsReported(rm);
  // 写回本轮统计（时长/轮数）+ 刷新首页/课程卡
  // 评审BUG-07：带上本轮真实耗时（分钟），课时练习也计入学习时长
  await reportProgress('chat', { mins: rm, secs, rounds: 1, real_reply: true, course_idx: c.idx, lesson_idx: l.idx });
  renderCoursesPage(); // 课程页卡片进度条/已完成徽章同步（day.lessons 同源）
  if (drawer.classList.contains('open')) showCourseDetail(c.idx); // 抽屉开着：刷新勾与 meta
  // 完成按钮门槛按证据重新评估（目标句练习/小测缓存可能已变化）
  syncFinishGate();
}

// 产品建议 2.2 + FEAT-02（M3）：会话小结卡——先弹基础小结，后端在线时再异步生成
// AI 复盘（summary + 改进建议）填充到弹窗里；LLM 失败不阻塞（显示「暂无复盘」）
export async function showSessionSummary() {
  const userMsgs = chatScroll.querySelectorAll('.msg.me').length;
  // FIX-R6-06（口径统一）：「语法纠错 N 处」= sessionFixes.length（已确认：规则收敛 / 用户采纳），
  // 不再扫 DOM .correction 徽章——与后端 build_fact_summary 的 len(chat["fixes"]) 同源，永远一致
  const { fixesCount: fixes, newWords: nw } = summarizeSession({ sessionFixes, newWords: sessionNewWords });
  const voiceMsgs = chatScroll.querySelectorAll('.msg.me[data-voice="1"]').length;
  if (!userMsgs) return; // 只问候没聊过：不打扰
  // FIX-R6-06：newWords 去重 + 长度≥2 兜底（caf 根因在 FIX-R6-03 的 clean 保留重音）
  const nwSample = nw.length ? `（如 ${nw.slice(0, 3).map(esc).join('、')}）` : '';
  const nwHtml = nw.length ? ` · 查过的生词：<b>${nw.length}</b> 个${nwSample}` : '';
  openModal({
    title: '📋 本次会话小结',
    bodyHtml: `<div style="font-size:var(--fs-base);line-height:1.8">
      场景：<b>${esc(activeScene())}</b><br>
      对话轮数：<b>${userMsgs}</b> 轮${voiceMsgs ? `（其中语音 <b>${voiceMsgs}</b>）` : ''} · 语法纠错：<b>${fixes}</b> 处${nwHtml}<br>
      记录已归档到「历史会话」，随时可回顾。
      <div class="review-report" id="summary-report" hidden><span class="report-sub">⏳ 正在生成会话回顾…</span></div></div>`,
    okText: '知道了'
  });
  const box = document.getElementById('summary-report');
  if (!box) return;
  if (!backendOnline || !lastArchivedChatId) {
    box.hidden = false;
    box.innerHTML = '<span class="report-sub">暂无 AI 复盘（后端未连接或本次未归档）</span>';
    return;
  }
  try {
    const cfg = await llmConfig();
    const r = await fetch(`/api/chats/${encodeURIComponent(lastArchivedChatId)}/report`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: cfg.endpoint, backend: cfg.backend, model: cfg.model }),
      signal: AbortSignal.timeout(TIMEOUT.llm),
    });
    const d = await r.json().catch(() => ({}));
    if (!box.isConnected) return; // 弹窗已被关闭
    // FIX-08：分层展示——确定性实录永远先显示；LLM 建议单独一块；降级/空 tips 不影响实录
    if (d.report && (d.report.factSummary || d.report.summary)) {
      const fact = esc(d.report.factSummary || d.report.summary); // 旧归档无 factSummary → 回退 summary
      const tipsHtml = (d.report.tips || []).map(t => `<li>${esc(t)}</li>`).join('');
      box.hidden = false;
      box.innerHTML = `<div class="report-summary">📊 本次实录：${fact}</div>` +
        (tipsHtml ? `<div class="report-sub">💡 AI 建议（仅供参考）</div><ul>${tipsHtml}</ul>`
                  : `<span class="report-sub">本次未生成 AI 建议（不影响上方实录）</span>`);
    } else {
      box.hidden = false;
      box.innerHTML = `<span class="report-sub">会话回顾生成失败${d.reason ? `（${esc(d.reason)}）` : ''}</span>`;
    }
  } catch (e) {
    if (box.isConnected) { box.hidden = false; box.innerHTML = '<span class="report-sub">复盘生成失败（稍后可在历史会话里点「复盘」重试）</span>'; }
  }
}

// FIX-07（评审 ST-UX-10）：结束会话保护——真实轮次 ≥2 时误触成本明显，
// 先弹确认卡（归档并开始新对话 / 继续练习）；0/1 轮维持一键结束，不过度打断。
function endSessionNow() {
  // 结束会话前：取消在途请求（否则「迟到的」回复会出现在新会话里）
  abortPendingReply();
  draftSuppressed = true; // FIX-R5-03：归档/清屏期间不写草稿
  // 归档当前会话到历史（localStorage + 后端 progress 记对话轮）
  // FIX-R4-04（v0.7.12）：archived=false（只问候没聊过 / 0 轮）时不谎称「已归档」，toast 改「已开始新对话」
  const archived = archiveCurrentSession();
  showSessionSummary(); // 产品建议 2.2：结束会话弹小结卡
  // 评审BUG-02（P0-2）：小结读取完统计后立即复位——下一次会话拿到新的
  // startedAt（归档 id 唯一，后端不再覆盖上一轮）与干净的 fixes/newWords
  resetSessionTracking();
  // D-02：轮数不再按归档消息数上报（此前 ceil(msgs.length/2) 把问候/系统消息/
  // 演示回复都算进去，且与 send() 的 real_reply 统计叠加重复计数）。
  // 轮数完全由 send() 统计：真实 LLM 回复才 +1，演示回复不计。
  // BE-07：浏览器内置语音兜底已移除（语音一律走后端 TTS），不再有可取消的内置播放
  releaseTtsAudio();
  addMsg('ai', "It was great talking with you! See you next time. 👋");
  setTimeout(() => {
    // 会话已归档：清空当前面板，下次切回来可看到历史
    // archiveCurrentSession() 已在上面执行过（归档写入 localStorage），
    // 复位后只剩 1 条 greet 的面板不会再覆盖归档（archiveCurrentSession 的
    // 「单条问候不归档」判断挡住），这里只清面板引用即可
    chatScroll.innerHTML = '';
    history.length = 0;
    resetReplyIdx();
    exitLessonMode(); // FIX-07：结束会话 = 退出课程模式（清 activeCourse/activeLesson/lessonStartAt/prompt/按钮）
    addMsg('ai', greetFor(activeScene()), null, { silent: true, noTrans: true }); // FIX：开场白不朗读（FIX-R4-07：开场白也不发字幕翻译请求）
    draftSuppressed = false;
    clearDraft(); // 新会话从干净状态开始
    micHint.textContent = archived ? '会话已归档到「历史会话」，点击麦克风开始新对话' : '已开始新对话，点击麦克风开始练习';
    // FIX-07 可选增强：归档反馈 Toast 带「查看历史」入口
    // FIX-R4-04：没归档就别提示「已归档」（旧版 0 轮结束也弹「📦 已归档到…」，用户去历史页却找不到）
    if (archived) {
      toast('📦 已归档到「历史会话」，可随时回看。', 'success', {
        actionText: '查看历史',
        onAction: () => { const nav = document.querySelector('.nav-item[data-page="history"]'); if (nav) nav.click(); },
      });
    } else {
      toast('✨ 已开始新对话。', 'info');
    }
  }, 1500);
}

document.getElementById('btn-end').addEventListener('click', () => {
  if (sessionRealRounds >= 2) {
    openModal({
      title: '结束本次会话？',
      bodyHtml: `<p class="report-sub">已进行 ${sessionRealRounds} 轮真实对话，结束后将归档到「历史会话」并开始新对话。</p>
        <p class="report-sub">未结束的对话会自动保存草稿，刷新或重新打开也能继续。</p>`,
      okText: '归档并开始新对话',
      // FIX-R4-02（v0.7.12）：延后一拍再真正结束——让确认弹窗先完成自己的关闭（release 当前弹窗栈），
      // 再打开「📋 本次会话小结」；旧实现在 onConfirm 里同步打开小结，会被确认弹窗的 close 顺手清掉遮罩。
      onConfirm: () => { setTimeout(endSessionNow, 0); return true; },
    });
    return;
  }
  endSessionNow();
});

// ---------- 历史会话页 ----------
// ---------- C-04 刷新后恢复当前会话 ----------
// 聊天页启动时：当前场景有存档就恢复，没有则注入问候——
// chatScroll 不再残留示例消息，刷新不再丢当前会话
export function initChatSession() {
  const restored = restoreChat();
  if (!restored) {
    chatScroll.innerHTML = '';
    history.length = 0;
    resetReplyIdx();
    lessonPrompt = null;
    // FIX：软件打开时的开场白不再朗读英文语音（用户反馈 2026-12-28）
    // FIX-R4-07：开场白固定文本不发字幕翻译请求（不发 GPU 推理、也不冒「机翻」占位）
    addMsg('ai', greetFor(activeScene()), null, { silent: true, noTrans: true });
  }
  ensureSceneTab(activeScene()); // 2026-12-29：初始场景也挂进标签页（恢复会话时同样挂）
  // 2026-12-31（P2-2）：顶部状态条按【当前运行态】刷新——不再因为恢复的历史里有演示消息
  // 就把「演示模式」横幅挂在正在运行的模型上
  refreshLlmBanner();
}
