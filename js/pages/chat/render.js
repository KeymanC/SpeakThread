/* SpeakThread — js/pages/chat/render.js（F3 拆分，2026-12-30）：消息渲染（addMsg / replayLastAi）。
 * 由 js/pages/chat.js 纯结构搬运而来：逻辑分支与文案一字未改。
 * 约定核对（AGENTS.md / docs/04 F3）：🔊/🐢 播放按钮一律走 tts.js 的 ttsSpeakBtn 包装；
 * 每条 AI 消息可朗读文本经 opts.speakText；msg-tools 播放控制条常显；
 * 系统消息（silent/sys）不朗读。 */
import { esc, nowTime } from '../../core/dom.js';
import { showDictPopover, tokenizeWords } from './dict.js';
import { prefSwitch } from './scene.js';
import { attachScorePanel, recordAndScore } from '../../services/practice.js';
import { llmTranslate, runtimeState } from '../../services/llm.js';
import { ttsSpeak, ttsSpeakBtn } from '../../services/tts.js';
import { slowPlaybackRate } from '../../services/settings/voice.js'; // 2026-12-30：🐢 慢速倍率走「慢速播放速度」设置（0.75×/0.5×）

// ---------- 消息 ----------
export const chatScroll = document.getElementById('chat-scroll');
// FIX-R5-03（v0.7.12）：聊天区内容变化（新消息上屏 / 译文填好）→ 通知 session.js 防抖保存草稿
export function notifyChatChanged() {
  try { document.dispatchEvent(new Event('speakthread:chat-changed')); } catch (_) { /* 忽略 */ }
}
// ---------- 2026-12-31：聊天区顶部「对话模型状态条」----------
// 旧版：addMsg(opts.demo) 时显示演示横幅、真实回复成功后隐藏——恢复历史里的演示消息
// 会把横幅误显示在正在运行的模型上（P2-2）。现在横幅只反映【当前运行态】，由 refreshLlmBanner() 决定：
//   · 运行中（running.alias 非空）→ 隐藏
//   · 切换中 → 提示「模型正在切换/加载中…」（无按钮）
//   · 未运行但已下载 LLM → 「已下载 X，但对话模型还没加载」+「▶ 立即启用」
//   · 一个对话模型都没下载 → 「演示模式：回复由内置样例生成…」+「去模型库」
const demoBanner = document.getElementById('demo-banner');
const demoBannerText = document.getElementById('demo-banner-text') || demoBanner;
const demoBannerBtn = document.getElementById('demo-banner-action');
let bannerBusy = false;
export function showDemoBanner() { if (demoBanner) demoBanner.style.display = ''; }
export function hideDemoBanner() { if (demoBanner) demoBanner.style.display = 'none'; }
function setBanner(text, actionLabel, onClick) {
  if (!demoBanner) return;
  if (demoBannerText) demoBannerText.textContent = text;
  demoBanner.style.display = '';
  if (!demoBannerBtn) return;
  if (actionLabel && onClick) {
    demoBannerBtn.style.display = '';
    demoBannerBtn.textContent = actionLabel;
    demoBannerBtn.disabled = false;
    demoBannerBtn.onclick = () => { if (!bannerBusy) onClick(); };
  } else {
    demoBannerBtn.style.display = 'none';
    demoBannerBtn.onclick = null;
  }
}
export async function refreshLlmBanner() {
  if (!demoBanner) return;
  const rc = await runtimeState();
  if (!rc) { hideDemoBanner(); return; }          // 后端不可用：连接提示在别处给出，这里不误导
  if (rc.switching) {
    setBanner('🔄 模型正在切换/加载中，请稍候…新模型就绪后本条提示会自动消失');
    return;
  }
  if (rc.running && rc.running.alias) { hideDemoBanner(); return; }
  // 没在跑 → 看本地有没有已下载的对话模型
  let installed = [];
  try {
    const r = await fetch('/api/models', { signal: AbortSignal.timeout(4000) });
    if (r.ok) {
      const d = await r.json();
      installed = (d.models || []).filter(m =>
        m.kind === 'llm' && (m.channel || 'local') === 'local' && m.installed && !m.incomplete);
    }
  } catch (_) {}
  if (installed.length) {
    const rec = installed.find(m => m.recommended) || installed[0];
    const aliasOf = x => { const mo = /--alias\s+([A-Za-z0-9._\-]+)/.exec(x.install || ''); return mo ? mo[1] : x.id; };
    setBanner('⚠️ 对话模型还没加载（已下载 ' + rec.name + '）——加载后才能真实对话，现在发出的消息只会得到演示回复',
      '▶ 立即启用', async () => {
        bannerBusy = true;
        if (demoBannerBtn) { demoBannerBtn.disabled = true; demoBannerBtn.textContent = '⏳ 启用中…'; }
        try {
          const m = await import('../../services/settings/ai-config.js');
          const res = m.activateModel ? await m.activateModel(rec.id, aliasOf(rec), { quiet: true }) : { ok: false };
          if (res.ok) hideDemoBanner();
        } catch (_) {}
        bannerBusy = false;
        refreshLlmBanner();
      });
  } else {
    setBanner('⚠️ 演示模式：回复由内置样例生成——本地还没有对话模型，请到「设置 → 📦 模型库」下载推荐模型（下载后点「▶ 立即启用」）',
      '去模型库', () => {
        const nav = document.querySelector('.nav-item[data-page="settings"]');
        if (nav) nav.click();
        setTimeout(() => {
          const tab = document.querySelector('.tab-chip[data-pane="library"]');
          if (tab) tab.click();
        }, 80);
      });
  }
}
// 点词入口：聊天区里的 .token（事件委托，消息重建不用重新绑定）
// FIX-02（评审 F-2）：演示回复的「演示模式」角标可点——走侧边栏 nav 点击等价于 goto('backend')
// （F3：原在 dict.js 顶层——dict.js ↔ render.js 互为依赖，接线收在 chatScroll 定义处避免 TDZ）
function openWordPopover(tok) {
  const bubble = tok.closest('.bubble');
  const p = bubble ? bubble.querySelector('p') : null;
  showDictPopover(tok.dataset.word, p ? p.textContent.trim() : '', tok.getBoundingClientRect());
}
chatScroll.addEventListener('click', e => {
  const tag = e.target.closest('.demo-tag');
  if (tag) { const nav = document.querySelector('.nav-item[data-page="backend"]'); if (nav) nav.click(); return; }
  const tok = e.target.closest('.token');
  if (!tok || !chatScroll.contains(tok)) return;
  openWordPopover(tok);
});
// R8 补修（评审 P1-08/P1-12）：.token 键盘可达——Tab 聚焦后 Enter/空格弹查词卡片
chatScroll.addEventListener('keydown', e => {
  if (e.key !== 'Enter' && e.key !== ' ') return;
  const tok = e.target.closest && e.target.closest('.token');
  if (!tok || !chatScroll.contains(tok)) return;
  e.preventDefault();
  openWordPopover(tok);
});
export function addMsg(who, text, extra, opts = {}) {
  const div = document.createElement('div');
  div.className = 'msg ' + who;
  // C-03：系统消息（本课目标 / Hint）打 data-sys 标记，归档时过滤掉
  if (opts.sys) div.dataset.sys = '1';
  // D-02：演示回复打 data-demo 标记——归档记录 demo 字段，轮数统计不算真实对话
  if (opts.demo) div.dataset.demo = '1';
  // 2026-12-31（P2-2）：不再由 demo 消息直接显示横幅（恢复旧历史里的演示消息会误报「演示模式」）；
  // 横幅统一由 refreshLlmBanner() 按当前运行态刷新（session.js 在回复成功/失败后调用）
  // FIX-04：用户语音消息打 data-voice 标记——轮数统计只认「用户开口说」，打字不进进度
  if (who === 'me' && opts.voice) div.dataset.voice = '1';
  // R8 补修（评审 P1-12）：用户消息与 AI 消息都可点词查词（旧版只有 AI 气泡可查，
  // 用户最想查的恰是自己刚写的词）；tokenizeWords 对非英文片段照旧 esc，中文不受影响
  let inner = `<p>${tokenizeWords(text)}</p>`;
  // FEAT-04（M3）：AI 消息正文里的英文单词包成 <span class="token">，点击弹查词卡片
  // AI 消息：按"显示字幕翻译"开关决定是否显示翻译占位（随后用 LLM 填充）
  const hasTrans = who === 'ai' && !opts.noTrans && prefSwitch('subtitle');
  // FIX-R4-07：字幕译文按钮句柄——译文取不到时要把「译 开」藏掉（不留一个点了没反应的死按钮）
  let transBtnEl = null;
  const hideTransBtn = () => { if (transBtnEl) transBtnEl.style.display = 'none'; };
  if (hasTrans) {
    inner += `<span class="trans" data-trans="${encodeURIComponent(text)}">翻译中…</span>`;
  }
  if (extra) inner += `<span class="${who === 'me' ? 'correction' : 'trans'}">${esc(extra)}</span>`;
  // FIX-02（评审 F-2）：演示回复气泡带醒目「演示模式」角标——可点击跳「后台」页排障
  if (opts.demo) inner += `<span class="demo-tag" data-demo-tag="1" title="这是演示回复：本地 AI（llama-server）未启动。点击去「后台」页查看日志">演示模式</span>`;
  // FEAT-05（M4）：AI 气泡底部播放控制条——重播（命中后端 TTS 缓存）/ 0.75× 慢速 / 译文开关
  // 2026-12-29 用户反馈：控制条常显（原桌面 hover 才显示，CSS 已移除该规则）；
  // 正在播放时 .speaking 三根跳动条动画
  if (who === 'ai') {
    inner += `<div class="msg-tools">` +
      `<button class="mt-btn" data-mt="replay" title="重播（复用 TTS 缓存）">▶ 重播</button>` +
      `<button class="mt-btn" data-mt="slow" title="${slowPlaybackRate()}× 慢速重播">🐢 ${slowPlaybackRate()}×</button>` +
      (hasTrans ? `<button class="mt-btn" data-mt="trans">译 开</button>` : '') +
      // round2 转写比对评分：非系统消息挂「跟读比对」——录音 → /api/score → 气泡内评分面板
      // FIX-R5-09（v0.7.12）：STT（Whisper）未安装时不挂「🎤 跟读」——models.js 刷新状态时切 body.stt-ready
      (opts.sys || !document.body.classList.contains('stt-ready') ? '' : `<button class="mt-btn" data-mt="shadow" title="跟读并对齐转写">🎤 跟读</button>`) +
      `<span class="speak-bars" aria-hidden="true"><i></i><i></i><i></i></span>` +
      `</div>`;
  }
  div.innerHTML = `<div class="bubble">${inner}</div><div class="msg-time" data-ts="${Date.now()}">${nowTime()}</div>`;
  chatScroll.appendChild(div);
  chatScroll.scrollTop = chatScroll.scrollHeight;
  if (!opts.sys) notifyChatChanged(); // FIX-R5-03：消息上屏 → 触发草稿防抖保存
  // AI 消息自动朗读
  // FIX：系统消息（📖 本课目标 / 👉 Hint 提示）不朗读——它们是文字参考，
  // 读出来是一段英文语音，干扰用户（用户反馈 2026-12-28）
  // 2026-12-29 用户反馈修复：提示气泡带「👉 Hint:」等显示前缀，重播时把前缀读出来（语音异常）。
  // opts.speakText 允许调用方给出「可朗读文本」（去掉前缀），自动朗读与重播/慢速都用它；
  // 没显式传时兜底清洗常见前缀（📖 本课目标：/ 👉 Hint: 等），TTS 不再读出这些字样。
  const stripPrefix = t => t
    .replace(/^📖\s*本课目标\s*[:：]\s*/, '')
    .replace(/^👉\s*/, '')
    .replace(/^\s*(?:Hint|Tip|提示)\s*[:：]\s*/i, '')
    .trim();
  const speakText = (typeof opts.speakText === 'string' && opts.speakText.trim())
    ? opts.speakText.trim()
    : stripPrefix(text) || text;
  const speakHooks = who === 'ai'
    ? { onPlay: () => div.classList.add('speaking'), onEnd: () => div.classList.remove('speaking') }
    : {};
  if (who === 'ai' && !opts.silent && !opts.sys) ttsSpeak(speakText, speakHooks);
  // FEAT-05：控制条事件（重播 / 慢速 / 译文开关）——每条气泡闭包持有自己的可朗读文本
  // FE-12（pm-round3 M0）：重播/慢速按钮走 ttsSpeakBtn——合成中显示「合成中…」，
  // 成功/失败/被取代都回落；气泡 .speaking 动画由额外钩子维持
  if (who === 'ai') {
    const tools = div.querySelector('.msg-tools');
    const speak = (rate, btn) => ttsSpeakBtn(btn, speakText, {
      rate, bars: false, // 气泡里已有 msg-tools 的 speak-bars，按钮内不再嵌
      onPlay: () => div.classList.add('speaking'),
      onEnd: () => div.classList.remove('speaking'),
      onFail: () => div.classList.remove('speaking'),
    });
    const replayBtn = tools.querySelector('[data-mt="replay"]');
    const slowBtn = tools.querySelector('[data-mt="slow"]');
    const transBtn = tools.querySelector('[data-mt="trans"]');
    transBtnEl = transBtn;
    if (replayBtn) replayBtn.addEventListener('click', () => speak(null, replayBtn));
    // 倍率点击时实时读取设置（气泡渲染后改设置也能生效）
    if (slowBtn) slowBtn.addEventListener('click', () => speak(slowPlaybackRate(), slowBtn));
    if (transBtn && hasTrans) {
      const span = div.querySelector('.trans[data-trans]');
      transBtn.addEventListener('click', () => {
        const on = span && !span.classList.contains('hidden');
        if (span) span.classList.toggle('hidden', on);
        transBtn.textContent = on ? '译 关' : '译 开';
      });
    }
    // round2 转写比对评分（跟读）：录音 → POST /api/score → 评分面板挂进本气泡
    const shadowBtn = tools.querySelector('[data-mt="shadow"]');
    if (shadowBtn) {
      const render = d => attachScorePanel(div.querySelector('.bubble'), d, { onRerecord: () => recordAndScore(shadowBtn, text, render) });
      shadowBtn.addEventListener('click', () => recordAndScore(shadowBtn, text, render));
    }
  }
  // 异步填充 LLM 翻译（POLISH-02：带上最近一句用户发言做语境，译文更自然）
  if (hasTrans) {
    const span = div.querySelector('.trans[data-trans]');
    const prevMe = [...chatScroll.querySelectorAll('.msg.me p')].slice(-1)[0];
    const ctx = prevMe ? prevMe.textContent.trim() : '';
    llmTranslate(text, ctx).then(t => {
      if (t && span.isConnected) {
        // FIX-R4-07（v0.7.12）：译文前挂「机翻」标签——本地小模型翻译仅供参考，别让用户当成查词级权威释义
        span.textContent = t;
        const tag = document.createElement('span');
        tag.className = 'trans-tag';
        tag.title = '本地小模型机器翻译，仅供参考';
        tag.textContent = '机翻';
        span.insertBefore(tag, span.firstChild);
        notifyChatChanged(); // FIX-R5-03：译文填好 → 草稿落盘时把译文一起存下
      } else if (span.isConnected) {
        span.remove();
        hideTransBtn(); // 没译文 → 连「译 开」按钮一起撤掉
      }
    });
  }
  return div;
}
// FEAT-06 的 R 键用：重播最后一条 AI 消息（点它控制条里的「重播」按钮）
export function replayLastAi() {
  const msgs = [...chatScroll.querySelectorAll('.msg.ai')];
  const last = msgs[msgs.length - 1];
  const btn = last && last.querySelector('.msg-tools [data-mt="replay"]');
  if (btn) btn.click();
  return !!btn;
}
