/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { esc, setNotice, toast } from './../core/dom.js';
import { TIMEOUT } from './../core/api.js';
import { aiConfig, aiSettings, voiceSettings } from './../pages/settings.js';

// 2026-12-29 用户要求：语音仅本地 Piper，无兜底（用户约定）——
// 浏览器内置语音兜底（browserSpeak / 内置合成接口 / 口音标签兜底）已整体删除
export const SPEED_VALS = { 0: 0.7, 1: 1, 2: 1.25 };
// P1-9：口音→Piper 音色映射（美式 lessac/amy、英式 alan）；语速→rate 映射
export const ACCENT_VOICE = { '0': 'en_US-lessac-medium', '1': 'en_GB-alan-medium', '2': 'en_US-amy-medium' };
export let ttsAudio = null;
// P1#5：TTS 合成序号 + 中止控制器——连续两条回复并发合成时，乱序到达的旧音频
// 会被序号丢弃（不再叠音错乱）；每次新合成都会 abort 上一条请求并 revoke 旧 blob。
export let ttsSeq = 0;
export let ttsAbort = null;
export function ttsStop() {
  ttsSeq++;
  if (ttsAbort) { try { ttsAbort.abort(); } catch (_) {} ttsAbort = null; }
  releaseTtsAudio();
}
// ESM import 绑定只读：chat.js / settings.js 不能直接写 ttsAudio（TypeError），走这两个 setter
export function releaseTtsAudio() { if (ttsAudio) { try { ttsAudio.pause(); ttsAudio.src = ''; } catch (_) {} ttsAudio = null; } }
export function setTtsAudio(a) { ttsAudio = a; }
export const TTS_MAX_CHARS = 1200; // FIX-R5-14：与后端 _post_tts_speak 的上限同口径
let _ttsLongWarned = false;
export function ttsSpeak(text, { force = false, rate = null, onLoading = null, onPlay = null, onEnd = null, onFail = null } = {}) {
  // SET-05：force=true 时强制播放（设置页「试听」是用户主动动作，不受开关限制）
  // FEAT-05（M4）：rate 可覆盖设置语速（0.75× 慢速重播）；onPlay/onEnd 回调
  // 供消息气泡 .speaking 动画（播放中加、播完移除）
  // FE-12（pm-round3 M0）：onLoading 合成开始、onFail(err, info) 失败/被新请求取代/被拦截——
  // info = { superseded?: 被更新的合成取代, skipped?: 中文文本拦截 }，播放按钮据此恢复状态
  if (!force && voiceSettings.tts === false) return;
  // FIX-R5-14（v0.7.12）：后端单次朗读上限 1200 字符（超长回 413 TEXT_TOO_LONG）→ 前端先截断并提示一次
  if (typeof text === 'string' && text.length > TTS_MAX_CHARS) {
    text = text.slice(0, TTS_MAX_CHARS);
    if (!_ttsLongWarned) { _ttsLongWarned = true; toast(`这段文字太长，单次最多朗读 ${TTS_MAX_CHARS} 字符，已截断后面部分。`, 'info'); }
  }
  // 2026-12-29 用户反馈修复：本地音色全是英文（lessac/alan/amy），把中文文本送进去
  // 合成会逐词念出音译/乱码（用户听到「Chinese learner…」的重复读法），后端也不报错。
  // 前端先拦截：文本含 CJK 字符时直接给提示，不请求后端。
  if (/[\u4e00-\u9fff\u3400-\u4dbf]/.test(text)) {
    setNotice('<div>ℹ️ 这条提示是中文内容，本地语音模型只支持英文朗读，已跳过。</div>');
    // 修复（BUG-tts1）：中文拦截发生在「收尾上一次合成」之前——上一条合成的音频还在播，
    // 且 ttsAbort/ttsSeq 未推进，随后任何英文合成会把这条被拦下的「跳过」误判成 superseded。
    // 拦截同样是一次新的朗读动作：先停旧音频再报告跳过。
    ttsStop();
    if (onFail) onFail(null, { skipped: true });
    return;
  }
  // 所有语音一律走后端 /api/tts/speak 本地 Piper 合成——仅本地 Piper，无兜底（用户约定）
  // SET-04：音色以「音色」下拉为准（aiConfig 表单优先，口音下拉联动时已同步该值）；
  // 旧设置里残留的「浏览器内置」后端值也一律按本地 Piper 处理
    // P1#5：先收尾上一次合成（停播 + abort + 序号自增），再给本次请求领新序号
    ttsStop();
    const seq = ttsSeq;
    const ac = new AbortController();
    ttsAbort = ac;
    // FE-12：合成请求已发出 → 通知按钮进入「合成中」状态
    if (onLoading) onLoading();
    // SET-04：音色以「音色」下拉为准（aiConfig 表单优先，口音下拉联动时已同步该值）；
    // 旧逻辑 accent 默认 0 永远命中 ACCENT_VOICE，用户选的 tts-voice 被忽略。
    const voiceKey = (aiConfig('tts-voice') || '').trim() || ACCENT_VOICE[String(voiceSettings.accent ?? 0)] || 'en_US-lessac-medium';
    fetch('/api/tts/speak', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        endpoint: 'local', text,
        voice: voiceKey,
        // SET-04：rate 以「语速」下拉为唯一来源（旧逻辑 parseFloat(tts-rate) 只要保存过就恒为 1.0，语速失效）
        // P2 修复：高级设置里的 tts-rate 输入框若存在且合法，优先用它（改了就生效，不再哑火）
        // FEAT-05：调用方显式传 rate（如 0.75× 重播）时优先级最高
        rate: (typeof rate === 'number' && rate > 0) ? rate : (() => {
          const el = document.getElementById('tts-rate');
          const v = el ? parseFloat(el.value) : NaN;
          return (v >= 0.5 && v <= 2) ? v : (SPEED_VALS[voiceSettings.speed ?? 1] ?? 1);
        })(),
      }),
      // 🟡2（审查修复）：合成请求挂超时兜底——后端挂起（不返回也不关连接）时
      // .then/.catch 链不再永不结算，按钮不会卡在「合成中…」
      signal: AbortSignal.any([ac.signal, AbortSignal.timeout(TIMEOUT.tts)]),
    }).then(r => {
      if (!r.ok) return r.json().then(d => { throw Object.assign(new Error(d.error || 'TTS 失败'), { code: d.code || '' }); }); // FIX-R4-10：保留 code 供节流分桶
      return r.blob();
    }).then(blob => {
      // P1#5：序号已过时（有更新的合成请求）→ 直接丢弃，并释放这个 blob URL
      if (seq !== ttsSeq) { return; }
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      // P1#5：播完释放 blob URL（原实现从不 revoke，每条消息泄漏一个 blob）
      audio.addEventListener('ended', () => { URL.revokeObjectURL(url); if (ttsAudio === audio) ttsAudio = null; if (onEnd) onEnd(); }, { once: true });
      if (onPlay) audio.addEventListener('play', onPlay, { once: true });
      ttsAudio = audio;
      // FE-12：play() 被拒（自动播放策略等）也按失败处理，按钮回落
      audio.play().catch(() => { URL.revokeObjectURL(url); if (onFail) onFail(new Error('播放启动失败'), {}); });
    }).catch(e => {
      // 被 abort 的旧请求（有更新的合成接管）不算错误，不弹提示——但回调 onFail({superseded})，
      // 播放按钮据此恢复文案（FE-12：停后端/换句时按钮不能卡在「合成中…」）
      if (e.name === 'AbortError' || seq !== ttsSeq) { if (onFail) onFail(e, { superseded: true }); return; }
      // TTS 失败（没装依赖/没下模型/合成超时）→ 可见提示（仅本地 Piper，无兜底）
      // P2 修复：错误消息经 esc() 转义，不再裸插 HTML
      // 🟡2：超时（TimeoutError）单独文案，不再误导成「音色不完整」
      // FIX-R4-10（v0.7.12）：① 后端文案已带「模型库」指引时不再重复追加；② 同一类失败 60 秒内只提示一次
      //（旧版音色没装时，每来一条 AI 消息的自动朗读/每次重播都弹一次红 toast + 顶部提示，刷屏且挡操作）。
      const rawMsg = String(e.message || '');
      const tip = e.name === 'TimeoutError'
        ? `⚠️ 语音朗读超时（超过 ${Math.round(TIMEOUT.tts / 1000)} 秒）：语音引擎可能未就绪或负载过高，请稍后重试。`
        : `⚠️ 语音朗读失败：${esc(rawMsg || '未知原因')}${/模型库/.test(rawMsg) ? '' : '（请到「设置 → 模型库」确认英文音色已下载）'}`;
      const kind = e.name === 'TimeoutError' ? 'timeout' : (e.code || 'TTS_FAILED');
      const notify = ttsErrShouldNotify(kind);
      if (notify) setNotice(`<div>${tip}</div>`);
      if (onFail) onFail(e, { throttled: !notify });
    });
}
// FIX-R4-10：TTS 失败提示节流状态（kind → 上次提示时间戳）。导出 reset 供回归脚本/测试复位。
const TTS_ERR_THROTTLE_MS = 60000;
let _ttsErrAt = {};
export function resetTtsErrThrottle() { _ttsErrAt = {}; }
function ttsErrShouldNotify(kind) {
  const now = Date.now();
  if (now - (_ttsErrAt[kind] || 0) < TTS_ERR_THROTTLE_MS) return false;
  _ttsErrAt[kind] = now;
  return true;
}
// FE-12（pm-round3 M0）+ FE-13（M1）：🔊 播放按钮统一包装——
// 点击后按钮显示「合成中…」（.loading），成功播放恢复原文案并挂 .speaking
//（按钮内嵌三根跳动条，播完移除）；失败恢复 + toast。
// 同一按钮被连点 / 其他按钮接管（superseded）时按 loadId 判定归属，不会误恢复新状态。
let btnLoadId = 0;
export function ttsSpeakBtn(btn, text, { rate = null, bars = true, onPlay = null, onEnd = null, onFail = null } = {}) {
  if (!btn.dataset.label) btn.dataset.label = btn.textContent.trim();
  const id = ++btnLoadId;
  btn.dataset.loadId = String(id);
  const mine = () => btn.dataset.loadId === String(id);
  let barsEl = null;
  const restore = () => {
    btn.classList.remove('loading', 'speaking');
    btn.textContent = btn.dataset.label;
    if (barsEl && barsEl.isConnected) { barsEl.remove(); barsEl = null; }
  };
  btn.classList.add('loading');
  btn.textContent = '合成中…';
  ttsSpeak(text, {
    force: true, rate,
    onPlay: () => {
      if (!mine()) return;
      restore();
      // FE-13：播放中在按钮内挂三根跳动条（.speaking 时显示，播完随 restore 移除）
      if (bars) {
        barsEl = document.createElement('span');
        barsEl.className = 'speak-bars';
        barsEl.setAttribute('aria-hidden', 'true');
        barsEl.innerHTML = '<i></i><i></i><i></i>';
        btn.appendChild(barsEl);
        btn.classList.add('speaking');
      }
      if (onPlay) onPlay();
    },
    onFail: (e, info) => {
      if (!mine()) return;
      restore();
      // 被新请求取代 / 中文拦截：静默恢复（ttsSpeak 内部已给相应提示），只有真失败才 toast；
      // FIX-R4-10：ttsSpeak 已按 60 秒节流（info.throttled=true）时不再重复 toast
      if (info && !info.superseded && !info.skipped && !info.throttled) toast('⚠️ 这句朗读失败', 'error');
      if (onFail) onFail(e, info);
    },
    onEnd: () => { if (!mine()) return; restore(); if (onEnd) onEnd(); },
  });
}