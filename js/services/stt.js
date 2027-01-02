/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { TIMEOUT } from './../core/api.js';
import { toast } from './../core/dom.js';
import { aiBusy, input, send } from './../pages/chat.js';
import { aiConfig, voiceSettings } from './../pages/settings.js';

export const micBtn = document.getElementById('btn-mic');
export const micHint = document.getElementById('mic-hint');
// FIX-22：空闲提示文案由「当前是否课程模式」派生——courses.js 进课时用 setMicIdleHint
// 登记课程提示；micShowBusy/micRestore/applyMicReadyState/pollWarm 等异步状态同步
// 一律读此值，不再无条件覆盖回「点击麦克风开始说话」
export const MIC_IDLE_DEFAULT = '点击麦克风开始说话';
export let micIdleHint = MIC_IDLE_DEFAULT;
export function setMicIdleHint(t) { micIdleHint = String(t || '').trim() || MIC_IDLE_DEFAULT; }
export const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
export let recog = null, listening = false;

if (SR) {
  recog = new SR();
  recog.lang = 'en-US';
  recog.interimResults = true;
  recog.continuous = false;

  recog.onstart = () => {
    listening = true;
    micBtn.classList.add('listening');
    micHint.textContent = '🎙️ 正在聆听…请说英语';
    micHint.classList.add('rec');
  };
  // 修复（BUG-stt1）：浏览器内置识别器是一次性的——onend 后再 start() 抛 InvalidStateError，
  // 而 start 调用被 try{}catch(_){} 静默吞掉 → 「浏览器内置」STT 只有第一次能用，
  // 之后点麦克风毫无反应。识别结束立即重建一个全新识别器（保留用户设置的
  // lang/interimResults，settings/voice.js 的 toggleSttInterim 依赖 recog 这个 export 绑定）。
  const freshRecog = () => {
    const n = new SR();
    const lang = recog ? recog.lang : 'en-US';
    const interim = recog ? recog.interimResults : true;
    n.lang = lang; n.interimResults = interim; n.continuous = false;
    n.onstart = recog.onstart;
    n.onend = () => {
      listening = false;
      micBtn.classList.remove('listening');
      micRestore(); // S-02：识别结束后复位按钮状态与提示
      if (recog === n) recog = freshRecog(); // 一次性用完 → 换新实例，下次录音可用
    };
    n.onresult = recog.onresult;
    n.onerror = recog.onerror;
    return n;
  };
  recog.onend = () => {
    listening = false;
    micBtn.classList.remove('listening');
    micRestore(); // S-02：识别结束后复位按钮状态与提示
    if (recog) recog = freshRecog();
  };
  recog.onresult = e => {
    let finalText = '';
    for (const r of e.results) {
      if (r.isFinal) finalText += r[0].transcript;
      else input.value = r[0].transcript; // 实时显示中间结果
    }
    if (finalText) {
      // FEAT-03（M3）：识别结果先走确认条（不再直接发送），可修改后确认
      showSttReview(String(finalText).trim());
    }
  };
  recog.onerror = e => {
    micRestore(); // S-02：先恢复按钮（避免出错后遗留置灰），再显示错误文案
    micHint.textContent = e.error === 'not-allowed'
      ? '⚠️ 麦克风权限被拒绝，请在浏览器设置中允许'
      : '⚠️ 识别出错：' + e.error;
  };
} else {
  micHint.textContent = '⚠️ 当前浏览器不支持语音识别，请使用 Chrome / Edge';
}

// ---------- 麦克风交互（P1-4）----------
export const MIC_TIMEOUT_MS = 30000; // 最长录音 30 秒自动停止
export let micBusyTimer = null;
export function micShowBusy() {
  // S-02：录音中由停止逻辑处理；忙碌提示只做视觉提醒，绝不能禁用按钮
  // （此前 disabled 后没有任何恢复路径 → 麦克风永久置灰）
  if (listening) return;
  micHint.textContent = '⏳ AI 正在回复中…请稍候，或点「✋ 取消」停止生成';
  micBtn.style.opacity = '0.55';
  clearTimeout(micBusyTimer);
  micBusyTimer = setTimeout(() => {
    micBtn.style.opacity = '';
    if (!aiBusy && !listening) micHint.textContent = micIdleHint; // FIX-22
  }, 1500);
}
export function micRestore() {
  clearTimeout(micBusyTimer);
  micBtn.disabled = false;
  micBtn.style.opacity = '';
  micHint.classList.remove('rec');
  if (!listening && !aiBusy) micHint.textContent = micIdleHint; // FIX-22
}

micBtn.addEventListener('click', () => {
  // S-02：仅真正忙碌时提示，不禁用按钮；录音中由 S-01 的捕获监听器负责停止
  if (aiBusy) { micShowBusy(); return; }
  if (listening) {
    if (mediaRecorder && mediaRecorder.state === 'recording') return; // 录音中：onMicClick（捕获阶段）负责停止
    if (recog) { try { recog.stop(); } catch (_) {} } // 浏览器内置识别：再点=停止（onend 里复位状态）
    return;
  }
  // 非「浏览器内置」的 STT 后端 → 录音上传识别；浏览器内置/未配置 → Web Speech API
  const route = sttRoute();
  if (route) { recordAndTranscribe(); return; }
  if (!recog) return;
  // 修复（BUG-stt1 收尾）：start 失败不再静默——重建识别器再试一次，仍失败则给可见提示
  try { recog.start(); } catch (_) {
    try { recog = freshRecog(); recog.start(); } catch (_) {
      micHint.textContent = '⚠️ 语音识别启动失败，请改用文字输入或切换「Whisper 本地」。';
    }
  }
});

// ---------- 本地 Whisper 识别（录音 → base64 → /api/stt/transcribe）----------
export function sttRoute() {
  // 返回 {endpoint, local}：地址填了具体 URL → 透传；local/留空 → 本地推理
  // S-03：用 aiConfig 取值（表单/已存配置/默认），未保存过设置也能正确路由
  const ep = aiConfig('stt-endpoint').trim().toLowerCase();
  const be = aiConfig('stt-backend').trim();
  if (ep && ep !== 'local') return { endpoint: ep, local: false };
  if (be === '浏览器内置') return null; // 用 Web Speech API
  return { endpoint: 'local', local: true };
}
export let mediaRecorder = null, recChunks = [];
// P1#6/#7：录音并发守卫与统一收尾支持
export let micPending = false;   // getUserMedia 授权前即置位——授权弹窗期间连点不再起第二个录音器
export let micStream = null;     // 当前录音流（切会话时统一释放）
export let micDiscard = false;   // 切会话丢弃的录音——onstop 迟到也不把转写文本 send 进新会话
export let micGen = 0;           // 录音代号：stopRecordingNow 后过期的 getUserMedia 结果一律释放
// 🔵1（审查修复）：录音倒计时/硬超时/捕获监听提升为模块级——finishStop 与
// stopRecordingNow 共用 clearRecTimers 统一收尾。旧实现清理只在闭包 finishStop 里，
// stopRecordingNow（abortPendingReply 切会话/进课程时调用）直接 mediaRecorder.stop()
// 绕过它 → tick 每秒继续覆写 micHint，最长残留 30 秒。
export let recTick = null, recTimeout = null, recStopListener = null;
export function clearRecTimers() {
  clearInterval(recTick); recTick = null;
  clearTimeout(recTimeout); recTimeout = null;
  if (recStopListener) { micBtn.removeEventListener('click', recStopListener, true); recStopListener = null; }
}

// BUG-07：识别失败兜底条——显示「重录一次 / 改用文字输入」两个入口
export function showMicFallback(on) {
  const fb = document.getElementById('mic-fallback');
  if (!fb) return;
  fb.hidden = !on;
}
export function bindMicFallback() {
  const retry = document.getElementById('btn-mic-retry');
  const text = document.getElementById('btn-mic-text');
  if (retry) retry.addEventListener('click', () => { showMicFallback(false); recordAndTranscribe(); });
  if (text) text.addEventListener('click', () => {
    showMicFallback(false);
    const inputBox = document.getElementById('chat-input');
    if (inputBox) { inputBox.focus(); micHint.textContent = '请在输入框里打字，Enter 发送。'; }
  });
}
bindMicFallback();

// ---------- FEAT-03（M3）：语音输入确认条 ----------
// 状态机：idle → recording → transcribing → review → (发送 | 重录 | 取消 → idle)
// 识别结果不再直接发送：文本进输入框 + 显示确认条，用户可修改后确认；
// 「识别后自动发送」开关开启时 8 秒倒计时自动发送（编辑输入框即取消倒计时）。
export let sttReviewTimer = null; // 自动发送倒计时（null = 无倒计时）
export function sttAutoSendOn() { return voiceSettings.autoSend === true; }
export function hideSttReview() {
  const bar = document.getElementById('stt-review');
  if (bar) bar.hidden = true;
  const cd = document.getElementById('stt-countdown');
  if (cd) cd.textContent = '';
  clearInterval(sttReviewTimer); sttReviewTimer = null;
}
export function sendSttReview() {
  hideSttReview();
  const el = document.getElementById('chat-input');
  const t = ((el && el.value) || '').trim();
  if (!t) { micHint.textContent = '⚠️ 内容为空，请再说一次或直接打字输入。'; return; }
  send(t, 'voice'); // source='voice' 供复盘归档统计语音来源
}
export function showSttReview(text) {
  const bar = document.getElementById('stt-review');
  const txt = document.getElementById('stt-review-text');
  const el = document.getElementById('chat-input');
  if (!bar || !txt || !el) { send(text, 'voice'); return; } // UI 缺失时退回旧行为
  hideSttReview();
  el.value = text;
  el.focus();
  try { el.setSelectionRange(text.length, text.length); } catch (_) {}
  txt.textContent = text;
  bar.hidden = false;
  micHint.classList.remove('rec');
  micHint.textContent = '识别完成：可修改后点「📤 发送」，或重录 / 取消。';
  if (sttAutoSendOn()) {
    // 自动发送：8 秒倒计时；期间用户编辑输入框 → 取消倒计时（见 bindSttReview 的 input 监听）
    let remain = 8;
    const cd = document.getElementById('stt-countdown');
    if (cd) cd.textContent = '8 秒后自动发送…';
    sttReviewTimer = setInterval(() => {
      remain -= 1;
      const cde = document.getElementById('stt-countdown');
      if (cde) cde.textContent = remain > 0 ? `${remain} 秒后自动发送…` : '';
      if (remain <= 0) { clearInterval(sttReviewTimer); sttReviewTimer = null; sendSttReview(); }
    }, 1000);
  }
}
export function bindSttReview() {
  const sendB = document.getElementById('stt-send-btn');
  const reB = document.getElementById('stt-rerecord-btn');
  const cancelB = document.getElementById('stt-cancel-btn');
  if (sendB) sendB.addEventListener('click', sendSttReview);
  if (reB) reB.addEventListener('click', () => { hideSttReview(); recordAndTranscribe(); });
  if (cancelB) cancelB.addEventListener('click', () => {
    hideSttReview();
    const el = document.getElementById('chat-input');
    if (el) el.value = '';
    if (!aiBusy && !listening) micHint.textContent = '已取消。点击麦克风重新说话，或直接打字输入。';
  });
  // 确认条开着时用户开始编辑输入框 → 取消自动发送倒计时（改由用户手动确认）
  const el = document.getElementById('chat-input');
  if (el) el.addEventListener('input', () => {
    if (sttReviewTimer) { clearInterval(sttReviewTimer); sttReviewTimer = null; const cd = document.getElementById('stt-countdown'); if (cd) cd.textContent = ''; }
  });
}
bindSttReview();

// ---------- FIX-04：语音引擎预热状态（/api/health 的 warm 字段）----------
// 后端启动时后台预热 whisper-small + piper；预热中用户仍可点麦克风
// （懒加载兜底），只是首次识别慢一些——按钮不阻塞，文案给「预热中」提示。
export let warmState = {};        // {stt:{state,detail}, tts:{state,detail}}
export let warmNotified = false;  // 「就绪」toast 只提示一次
export function setWarmState(s) { warmState = s || {}; } // 仅回归脚本用：verify_round2 模拟预热/就绪态（生产路径走 pollWarm）
export async function pollWarm() {
  // 返回 true=本次探测成功（供 warmPollLoop 失败计数用）
  try {
    const h = await fetch('/api/health', { signal: AbortSignal.timeout(TIMEOUT.health) }).then(r => r.json());
    const w = h.warm || {};
    const prev = (warmState.stt || {}).state;
    warmState = w;
    applyMicReadyState();
    // warming → ready：提示一次「引擎已就绪」
    if (!warmNotified && prev && prev !== 'ready' && (w.stt || {}).state === 'ready') {
      warmNotified = true;
      toast('语音引擎已就绪 🎤', 'success');
    }
    return true;
  } catch (_) { /* 后端离线：保持旧状态，不打扰用户 */ return false; }
}
export function applyMicReadyState() {
  const stt = warmState.stt || {};
  if (stt.state === 'warming') {
    micBtn.classList.add('warming');
    micBtn.title = '正在预热语音识别，可点击（首次约需数秒）';
    if (!listening && !aiBusy) micHint.textContent = '🎙️ 正在预热语音识别（首次约需数秒）…';
  } else {
    micBtn.classList.remove('warming');
    if ((stt.state || '') === 'ready') micBtn.title = '点击麦克风开始说话';
    // FIX-12（验收 3）：预热失败（模型损坏/未安装）→ 话筒提示明确原因，不白屏；
    // 仍可点麦克风走 get_whisper 懒加载兜底（会自动重试加载）
    if (stt.state === 'failed' && !listening && !aiBusy && !micPending) {
      // FIX-R4-09（v0.7.12）：预热失败提示改成用户能照着做的短句——
      // 旧版是 "⚠️ 语音引擎预热失败：" + 后端的原始异常（含绝对路径 / ggml / 英文栈），又长又吓人且没法照做。
      // 这里按状态给可执行指引（具体技术原因挂 title，排障时可悬停查看）；模型下载后 kickWarmPoll 会刷新回正常态。
      const detail = String(stt.detail || '未知原因');
      if (/未找到可用的本地语音识别模型|未安装|not found|No such file/i.test(detail)) {
        micHint.textContent = '⚠️ 语音识别模型未安装（约 480MB）：到「设置 → 模型库」下载 Whisper Small';
        micHint.title = detail;
      } else {
        micHint.textContent = '⚠️ 语音识别引擎未就绪：到「设置 → 模型库」下载或重新下载 Whisper Small，然后点一下麦克风重试';
        micHint.title = detail;
      }
    } else if (stt.state && stt.state !== 'warming' && !listening && !aiBusy && !micPending) {
      // FIX-R4-09：恢复正常态/切到别的提示时清掉上一次残留的 title
      if (micHint.title && /语音识别|Whisper/.test(micHint.title)) micHint.title = '';
      micHint.textContent = micIdleHint; // FIX-22：课程模式下保留课程提示，不再覆盖回默认
    }
  }
}
// 页面初始化：立即探一次；预热中时每 5 秒复探直到就绪/失败
pollWarm();
// 🔵2：连续失败计数上限——后端离线时不再无限 5 秒轮询（连续 10 次失败停播；
// 页面刷新或 pollWarm 手动调用可重新开始）
let warmFails = 0;
function warmPollLoop() {
  const stt = warmState.stt || {};
  if (stt.state === 'warming' || !stt.state) {
    setTimeout(async () => {
      const ok = await pollWarm();
      warmFails = ok ? 0 : warmFails + 1;
      if (warmFails < 10) warmPollLoop();
    }, 5000);
  }
}
warmPollLoop();
// 2026-12-31（P1-1）：模型下载完成 / 删除后，后端会重新预热 STT——
// 前端重新拉一次 /api/health 并重启轮询（旧版开机那次 failed 之后轮询就停了，
// 下载完 whisper 聊天页仍显示「语音引擎预热失败」）
export async function kickWarmPoll() {
  warmFails = 0;
  await pollWarm();
  warmPollLoop();
}

// BUG-07：录制格式兼容——浏览器默认 webm，Safari 只支持 mp4；按支持列表取第一个可用格式
export function pickRecMime() {
  if (typeof MediaRecorder === 'undefined' || !MediaRecorder.isTypeSupported) return null;
  const prefs = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];
  for (const t of prefs) { try { if (MediaRecorder.isTypeSupported(t)) return t; } catch (_) { /* ignore */ } }
  return null;
}

export async function recordAndTranscribe() {
  if (aiBusy || listening || micPending) return;   // P1#6：micPending 挡住授权弹窗期间的连点
  // BUG-07：浏览器完全没有 MediaRecorder（极老环境）→ 直接给文字兜底入口
  if (typeof MediaRecorder === 'undefined') {
    micHint.textContent = '⚠️ 当前浏览器不支持录音，请改用文字输入。';
    showMicFallback(true);
    return;
  }
  // S-01：录音期间不禁用按钮——它要充当「停止」键（再点一次停止并识别）。
  // 此前 disabled 的 button 不派发 click，导致「再点一次麦克风」永远无效。
  hideSttReview(); // FEAT-03：新录音开始 → 收起上一次确认条
  const gen = ++micGen;
  micPending = true;   // P1#6：await 之前就置位守卫
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    // P1#6：授权等待期间会话被切换/收尾 → 这个迟到的 stream 直接释放，不起录音
    if (gen !== micGen) { stream.getTracks().forEach(t => t.stop()); micPending = false; return; }
    // P1#6：防御性清理——若有旧 stream 残留先释放（守卫已挡，双保险防 track 泄漏）
    if (micStream) { micStream.getTracks().forEach(t => t.stop()); micStream = null; }
    recChunks = [];
    showMicFallback(false); // 新录音开始 → 收起上一次的失败兜底条
    const mime = pickRecMime();
    mediaRecorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    let remain = Math.round(MIC_TIMEOUT_MS / 1000);
    let stopped = false;
    // finishStop：统一收尾（防重复 stop、清定时器、移除监听、停止录音）
    const finishStop = () => {
      if (stopped) return;
      stopped = true;
      clearRecTimers();
      if (mediaRecorder && mediaRecorder.state === 'recording') mediaRecorder.stop();
    };
    // 录音中再点麦克风 → 捕获阶段拦截并停止（阻止冒泡到主 click 处理器导致重启）
    recStopListener = e => { e.stopImmediatePropagation(); e.preventDefault(); finishStop(); };
    mediaRecorder.ondataavailable = e => { if (e.data.size) recChunks.push(e.data); };
    mediaRecorder.onstop = async () => {
      listening = false; // ★ S-02：必须复位 listening，否则下次点麦克风落入 micShowBusy 永久置灰
      stream.getTracks().forEach(t => t.stop());
      micStream = null;
      micBtn.classList.remove('listening');
      micBtn.disabled = false;
      micBtn.style.opacity = '';
      micBtn.title = '点击开始说话 / 再点一次停止';
      micHint.classList.remove('rec');
      micHint.textContent = '识别中…请稍候';
      // P1#7：录音已被会话切换丢弃 → 不转写不发送（残句会被 send() 进已重置的新会话）
      if (micDiscard) { micDiscard = false; return; }
      // BUG-07：格式随实际录制 mime 走（Safari 录 mp4 时不再谎报 webm）
      const mt = mediaRecorder.mimeType || 'audio/webm';
      const fmt = mt.includes('mp4') ? 'mp4' : (mt.includes('ogg') ? 'ogg' : 'webm');
      const blob = new Blob(recChunks, { type: mt });
      const b64 = await blobToBase64(blob);
      const route = sttRoute() || { endpoint: 'local', local: true };
      try {
        const r = await fetch('/api/stt/transcribe?endpoint=' + encodeURIComponent(route.endpoint), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            audio: b64, format: fmt,
            model: aiConfig('stt-model'), lang: aiConfig('stt-lang'), // S-03：合并默认值，请求体必带 model
          }),
          // FIX-04：引擎已预热 → 短超时；未预热（冷启动）→ 放宽到 sttCold
          signal: AbortSignal.timeout((warmState.stt && warmState.stt.state === 'ready') ? TIMEOUT.sttWarm : TIMEOUT.sttCold),
        });
        const d = await r.json().catch(() => ({}));
        // P2：显式检查 r.ok——后端 500 / 非 JSON 错误体时不再误显示「未识别到内容」
        if (!r.ok) throw new Error(d.error || `识别请求失败（HTTP ${r.status}）`);
        const text = d.text || (typeof d === 'string' ? d : '');
        if (text && String(text).trim()) {
          // FEAT-03（M3）：识别结果进确认条，不再直接发送（autoSend 开时 8 秒后自动发）
          showMicFallback(false);
          showSttReview(String(text).trim());
        } else {
          // BUG-07 + FEAT-03：未识别到内容 → 提示「没听清」+ 给重试/文字兜底入口
          micHint.textContent = '⚠️ ' + (d.error || '没听清，再试一次');
          showMicFallback(true);
        }
      } catch (e) {
        // BUG-07：识别失败 → 给重试/文字兜底入口
        micHint.textContent = '⚠️ 识别失败：' + e.message;
        showMicFallback(true);
      }
    };
    mediaRecorder.start();
    micPending = false;   // P1#6：录音已真正开始，解除授权期守卫
    micStream = stream;
    listening = true;
    micBtn.classList.add('listening');
    micBtn.disabled = false; // ★ S-01：保持可点（充当停止键）
    micBtn.title = '再点一次停止并识别';
    // FIX-06：录音文案说明是「剩余时长」+ 上限，不再只报裸数字
    const recText = () => `🎙️ 录音中 · 还可录 ${remain} 秒（上限 ${Math.ceil(MIC_TIMEOUT_MS / 1000)} 秒），说完后再点一次麦克风停止`;
    micHint.textContent = recText();
    micHint.classList.add('rec');
    recTick = setInterval(() => {
      remain -= 1;
      if (remain >= 0) micHint.textContent = recText();
      else { clearInterval(recTick); recTick = null; }
    }, 1000);
    micBtn.addEventListener('click', recStopListener, true);
    recTimeout = setTimeout(finishStop, MIC_TIMEOUT_MS); // 最长 30 秒自动停止
  } catch (e) {
    // 授权失败等 → 恢复按钮可点状态；BUG-07 同时给文字兜底入口
    listening = false;
    micPending = false;   // P1#6：授权失败也要解除守卫
    micBtn.disabled = false;
    micBtn.style.opacity = '';
    micHint.textContent = '⚠️ 无法访问麦克风：' + e.message;
    showMicFallback(true);
  }
}

// P1#7：统一录音收尾——结束会话 / 切角色 / 切场景 / 进入课程时强制停在途录音
// （由 abortPendingReply 统一调用）：迟到的 onstop 不再把转写文本 send 进
// 已重置的新会话，麦克风灯也不会一直亮着
// FIX-06（文档）：统一 UI 收口——兜底条 / 识别确认条 / 话筒提示三件套一起复位，
// 结束会话、切场景不再残留旧失败文案与兜底条
export function resetMicUi() {
  showMicFallback(false);
  hideSttReview();
  if (!listening && !micPending && !aiBusy) micHint.textContent = MIC_IDLE_DEFAULT;
}
export function stopRecordingNow() {
  if (!listening && !micPending) { resetMicUi(); return; } // FIX-06：即便无在途录音，也整套复位 UI
  micGen++;               // 作废本次录音代号（授权中的 getUserMedia 迟到结果会被释放）
  micDiscard = true;      // 本次录音的转写结果作废
  clearRecTimers();       // 🔵1：清倒计时/硬超时/捕获监听（与 finishStop 共用收尾）
  hideSttReview();        // FEAT-03：确认条一并复位到 idle，避免迟到的识别结果弹进新会话
  resetMicUi();           // FIX-06：兜底条/确认条/话筒提示整套收口，旧失败文案不残留
  try { if (mediaRecorder && mediaRecorder.state === 'recording') mediaRecorder.stop(); } catch (_) {}
  if (micStream) { micStream.getTracks().forEach(t => t.stop()); micStream = null; }
  listening = false;
  micPending = false;
  micBtn.classList.remove('listening');
  micBtn.disabled = false;
  micHint.classList.remove('rec');
}

export function blobToBase64(blob) {
  return new Promise((res, rej) => {
    const fr = new FileReader();
    fr.onload = () => res(fr.result.split(',')[1]);
    fr.onerror = rej;
    fr.readAsDataURL(blob);
  });
}

// 提示 / 结束会话（P1-3：提示按当前场景/课时给，不再固定一句咖啡馆台词）
// 场景提示词表：场景 chip → 一句该场景相关的英语提示