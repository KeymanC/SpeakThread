/* SpeakThread — F2 拆分（2026-12-30）：本地 AI 部署配置组，从 js/pages/settings.js 原样搬运。
   职责：AI 字段持久化 / 口音-音色联动 / tts 开关接线 / 音色试听 / 后端默认值联动 /
   保存与恢复提示 / 连接测试（S-03、SET-02/04/06/07、P1-2、P1-11 部分、FIX-04）。
   纯结构搬运：逻辑逐字等价。aiSettings/tipTimer/_lastAutoTest 是 export let live binding——
   重赋值/自增它们的函数同在本模块；「恢复默认设置」的 AI 侧重赋值收敛到 resetAiSettings()。
   例外：P1-11「恢复默认设置」按钮监听器横跨 AI+语音两域，放在薄壳（pages/settings.js）。 */
import { DELAY, TIMEOUT } from '../../core/api.js';
import { AI_KEY } from '../../core/store.js';
import { notifyStateWrite } from '../../core/stateSync.js'; // R12（v0.7.24）：写后防抖推服务端
import { esc, setNotice, openModal, toast } from '../../core/dom.js';
import { llmResetCheck } from '../llm.js';
import { warmState } from '../stt.js';
import { ACCENT_VOICE, releaseTtsAudio, setTtsAudio, ttsSpeak } from '../tts.js';
import { allModels, ensureVoiceInstalled } from '../models.js';   // FEAT-R3-03：未安装音色一键下载
import { voiceSettings, saveVoiceSettings, VOICE_ACCENT, applySettingsToUI } from './voice.js';
// ↑ setTts/音色联动/sw-tts 接线读写语音设置——全部在事件回调/函数体内延迟求值，ESM 循环 import 安全

export function persistAiField(key, val) {
  // 内存 aiSettings 立即生效 + 合并写 localStorage（不清掉其他已保存字段）
  aiSettings[key] = val;
  try {
    const cur = JSON.parse(localStorage.getItem(AI_KEY) || '{}');
    localStorage.setItem(AI_KEY, JSON.stringify({ ...cur, [key]: val }));
    notifyStateWrite(); // R12（v0.7.24）：AI 设置入 /api/state 的 settings 段
  } catch (_) {}
}
export const accentSelEl = document.getElementById('set-accent');
export const voiceSelEl = document.getElementById('tts-voice');
// FEAT-R3-03：口音下拉标注每个音色的安装状态（已安装 / 未安装 · 选择后自动下载）
function voiceInstalled(id) {
  const m = (allModels || []).find(x => x.id === id && x.kind === 'tts');
  return !!(m && m.installed);
}
function refreshAccentLabels() {
  if (!accentSelEl || !(allModels || []).length) return;
  const base = ['🇺🇸 美式', '🇬🇧 英式'];
  base.forEach((txt, i) => {
    const v = ACCENT_VOICE[String(i)];
    const opt = accentSelEl.options[i];
    if (!v || !opt) return;
    opt.textContent = voiceInstalled(v) ? `${txt}（${v}）` : `${txt}（未安装 · 选择后自动下载）`;
  });
}
try { window.addEventListener('lingoleap:models-loaded', refreshAccentLabels); } catch (_) {}
if (accentSelEl) accentSelEl.addEventListener('change', async () => {
  const v = ACCENT_VOICE[String(accentSelEl.selectedIndex)];
  if (!v || !voiceSelEl) return;
  const prevIdx = accentSelEl.dataset.prevIndex !== undefined ? Number(accentSelEl.dataset.prevIndex) : 0;
  // FEAT-R3-03：选到未安装音色 → 自动下载，完成后才切换；失败回滚到原口音
  if ((allModels || []).length && !voiceInstalled(v)) {
    toast(`正在下载 ${v} 音色（约 63 MB），完成后自动切换…`, 'info');
    try {
      const ready = await ensureVoiceInstalled(v);
      refreshAccentLabels();
      if (!ready) throw new Error('下载结束但音色仍不可用');
      toast(`✅ ${v} 音色已安装`, 'success');
    } catch (e) {
      toast(`⚠️ 音色下载失败：${e.message || e}，已切回原音色`, 'error');
      accentSelEl.selectedIndex = Math.min(Math.max(prevIdx, 0), accentSelEl.options.length - 1);
      return;
    }
  }
  accentSelEl.dataset.prevIndex = String(accentSelEl.selectedIndex);
  voiceSelEl.value = v;           // 音色下拉同步
  persistAiField('tts-voice', v); // 朗读实际取该值（aiConfig 表单优先）
});
if (voiceSelEl) voiceSelEl.addEventListener('change', () => {
  const acc = VOICE_ACCENT[voiceSelEl.value.trim()];
  if (acc === undefined || !accentSelEl) return;
  voiceSettings.accent = acc; saveVoiceSettings();
  accentSelEl.selectedIndex = acc; // 口音下拉跟随音色（浏览器内置朗读也用 accent）
});
// 两处 tts 开关共用同一份状态，避免各自 toggle 导致不同步
export function setTts(on) {
  voiceSettings.tts = on;
  saveVoiceSettings();
// 修复（BUG-ai2）：同样加守卫——applySettingsToUI 也被 voice.js 调用，
// 元素缺失时不能炸掉整个设置流程
if (swTts) swTts.classList.toggle('on', on);
if (swTtsAlt) swTtsAlt.classList.toggle('on', on);
}
// P1-2：用「有效状态」取反——voiceSettings.tts === false 才算关闭，
// 否则未存过设置时 !undefined 会得到 true（开关点了不变化）
// 修复（BUG-ai1）：这两个开关元素可能不存在（DOM 变体/加载顺序），原来无守卫直接
// addEventListener → TypeError 中断本模块求值，其后所有接线（保存/连接测试/切换模型）全失效。
const swTts = document.getElementById('sw-tts');
const swTtsAlt = document.querySelector('[data-switch="tts"]');
if (swTts) swTts.addEventListener('click', () => {
  const cur = voiceSettings.tts !== false;
  setTts(!cur);
});
if (swTtsAlt) swTtsAlt.addEventListener('click', () => {
  const cur = voiceSettings.tts !== false;
  setTts(!cur);
});
document.getElementById('btn-audio-test').addEventListener('click', () =>
  ttsSpeak("Hello! This is how I sound. Nice to meet you, let's practice English together!", { force: true }));

// FEAT-03：音色试听——按「音色」下拉当前选中值调 /api/tts/speak 播一段示例语音
// （不受 TTS 开关限制；可逐个切换音色试听后再决定）
export const ttsVoiceTestBtn = document.getElementById('tts-voice-test');
if (ttsVoiceTestBtn) ttsVoiceTestBtn.addEventListener('click', async () => {
  const sel = document.getElementById('tts-voice');
  const voice = sel ? sel.value : '';
  const btn = ttsVoiceTestBtn;
  btn.disabled = true; btn.textContent = '⏳ 合成中…';
  let blob = null;
  try {
    // BE-07：浏览器内置语音兜底已移除（语音一律走后端 TTS），不再有可取消的内置播放
    releaseTtsAudio();
    const r = await fetch('/api/tts/speak', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: 'local', text: "Hello! This is a preview of this voice. Nice to meet you!", voice, rate: parseFloat(document.getElementById('tts-rate')?.value) || 1 }),
      signal: AbortSignal.timeout(TIMEOUT.tts),
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'TTS 失败');
    blob = await r.blob();
  } catch (e) {
    setNotice(`⚠️ 音色试听失败：${esc(e.message)}`);
  }
  // 播放放在合成之后：play() 需要「用户手势」上下文，若先 await fetch 再播，
  // 手势标记已失效 → 报 "play() failed because the user didn't interact"。
  // 这里用 blob + 同步创建的 Audio 兜住；仍失败时退回提示而不是静默。
  if (blob) {
    const a = new Audio(URL.createObjectURL(blob));
    setTtsAudio(a);
    setNotice(`🔊 正在试听音色 <b>${esc(sel.value || '')}</b>…`);
    try {
      await a.play();
    } catch (e2) {
      setNotice(`⚠️ 音色试听失败：${e2.message}（音频已合成，浏览器拦截了自动播放，请在页面上点一下再试）`);
    }
  }
  btn.disabled = false; btn.textContent = '🔊 试听该音色';
});
// ---------- 本地 AI 部署（LLM / STT / TTS）----------
export const aiFields = ['llm-backend','llm-endpoint','llm-model','llm-temp','stt-backend','stt-endpoint','stt-model','stt-lang','tts-backend','tts-endpoint','tts-voice','tts-rate'];
// S-03/S-04：统一的 AI 配置默认值——运行时不再依赖「点过保存」，aiSettings 合并后必有值
export const AI_DEFAULTS = {
  'llm-backend': 'llama.cpp', 'llm-endpoint': 'http://127.0.0.1:8080', 'llm-model': 'qwen2.5-3b', 'llm-temp': '0.7',
  'stt-backend': 'Whisper 本地', 'stt-endpoint': 'local', 'stt-model': 'whisper-small', 'stt-lang': 'en-US',
  'tts-backend': 'Piper', 'tts-endpoint': 'local', 'tts-voice': 'en_US-lessac-medium', 'tts-rate': '1.0',
};
export let aiSettings = {};
export function reloadAiSettings() {
  try { aiSettings = { ...AI_DEFAULTS, ...JSON.parse(localStorage.getItem(AI_KEY) || '{}') }; }
  catch (_) { aiSettings = { ...AI_DEFAULTS }; }
}
// F2 拆分新增（最小胶水）：P1-11「恢复默认设置」监听器在薄壳，aiSettings 是本模块的
// export let live binding，薄壳无法直接重赋值——逐字等价于原来的 aiSettings = { ...AI_DEFAULTS }。
export function resetAiSettings() { aiSettings = { ...AI_DEFAULTS }; }
// S-03：统一取值——表单值优先（未点保存也生效），其次 aiSettings（已合并默认），最后 AI_DEFAULTS
export function aiConfig(key) {
  const el = document.getElementById(key);
  return (el && el.value && String(el.value).trim()) || aiSettings[key] || AI_DEFAULTS[key] || '';
}
// ---------- 2026-12-30 用户需求：后端只保留 llama.cpp，模型下拉只列「已下载」的本地模型 ----------
// 口径：模型清单从 GET /api/models 取（installed=true 且非 ollama 渠道、有 --alias 别名的
// llama.cpp GGUF 条目）；下拉 value 用别名（与聊天/翻译传参口径一致），显示名用条目 name。
// 未下载的模型不出现在下拉里——到「模型库」下载后重进设置页自动出现。
// 兜底（后端不可用时）：保留已保存过/表单里选中的模型，避免下拉清空导致聊天无模型可用。
export const LLAMA_CPP_ENDPOINT = 'http://127.0.0.1:8080';
// 2026-12-31：运行中的 LLM 别名（模型库卡片、体检向导、下拉提示共用；每次刷新运行配置时更新）
export let runningLlmAlias = '';
export function getRunningLlmAlias() { return runningLlmAlias; }
// 旧版本存过 http://localhost:8080 的用户：读到时归一成 127.0.0.1（Windows 上 localhost 先连 ::1 要白等超时）
export function normalizeLlmEndpoint(v) {
  return String(v || '').trim().replace(/^http:\/\/(localhost|\[::1\])(?=[:/]|$)/i, 'http://127.0.0.1');
}
// 兜底清单：MODELS 里的 llama.cpp 条目（旧常量 LLAMA_CPP_MODELS 的别名口径保留）
export const LLAMA_CPP_MODELS = ['qwen2.5-3b', 'qwen2.5-7b', 'llama3.1-8b'];
export function isOllamaLike(backend) { return (backend || '').trim().toLowerCase() === 'ollama'; }
// 2026-12-31（P0-3）：下拉所选 ≠ 当前运行模型时给出提示「所选尚未启用」——避免把没加载的模型当成已生效
export function updateLlmSwitchHint() {
  const hint = document.getElementById('llm-switch-hint');
  const sel = document.getElementById('llm-model');
  if (!hint) return;
  const chosen = ((sel && sel.value) || '').trim();
  if (!runningLlmAlias || !chosen || chosen === runningLlmAlias) { hint.hidden = true; hint.textContent = ''; return; }
  hint.hidden = false;
  hint.textContent = 'ℹ️ 当前运行「' + runningLlmAlias + '」；所选「' + chosen + '」尚未启用——点「🔄 切换模型」启用它（约 5~30 秒，失败会自动回滚）。';
}
export function fillLlmModels(available, saved, running) {
  const modelEl = document.getElementById('llm-model');
  if (!modelEl) return;
  if (running) runningLlmAlias = running;
  // FIX-M13：运行中的模型在显示名后加「● 运行中」标识（running=当前 8080 实际别名）
  const label = m => esc(m.name || m.alias) + (running && m.alias === running ? ' ● 运行中' : '');
  if (available.length) {
    modelEl.innerHTML = available.map(m => `<option value="${m.alias}">${label(m)}</option>`).join('');
    // 2026-12-31（P1-2）选中优先级：运行中 → 已保存 → 第一项。
    // 旧逻辑只认「已保存」，保存值过期时会选到没加载的模型，聊天一请求就 409。
    const pick = [running, saved].find(a => a && available.some(m => m.alias === a)) || available[0].alias;
    modelEl.value = pick;
  } else {
    // 后端拿不到清单（未启动/异常）→ 不显示「未下载」项，只保留当前已选模型兜底
    modelEl.innerHTML = (saved || running)
      ? `<option value="${esc(saved || running)}">${esc(saved || running)}</option>`
      : '<option value="" disabled selected>模型清单不可用——请启动后端后重试</option>';
    if (saved || running) modelEl.value = saved || running;
  }
  updateLlmSwitchHint();
}
// 进模型服务设置页时刷新模型下拉（后端清单为准）
export function refreshLlmModelOptions() {
  const epEl = document.getElementById('llm-endpoint');
  if (epEl) { const nv = normalizeLlmEndpoint(epEl.value); if (nv && nv !== epEl.value) epEl.value = nv; }
  return Promise.all([
    fetch('/api/models', { signal: AbortSignal.timeout(TIMEOUT.health) }),
    fetch('/api/runtime/model-config', { signal: AbortSignal.timeout(TIMEOUT.health) }).catch(() => null),
  ])
    .then(([rm, rc]) => Promise.all([rm.json(), rc && rc.json()]))
    .then(([d, rc]) => {
      const list = (d.models || []).filter(m =>
        m.kind === 'llm' && (m.channel || 'local') === 'local' && m.installed && !m.incomplete);
      const available = list.map(m => {
        const mo = /--alias\s+([A-Za-z0-9._\-]+)/.exec(m.install || '');
        return { id: m.id, alias: mo ? mo[1] : m.id, name: m.name || '' };
      }).filter(m => m.alias);
      // 运行中的模型优先选中（M-13）；运行中为空时用已保存值（不是表单值——表单值可能被旧逻辑改歪）
      const running = (rc && rc.running && rc.running.alias) || '';
      runningLlmAlias = running;
      const saved = aiSettings['llm-model'] || AI_DEFAULTS['llm-model'];
      fillLlmModels(available, saved, running);
    })
    .catch(() => { /* 后端不可用 → 保留 HTML 兜底/已保存值，不清空 */ });
}
// FIX-M13：切换结束后把「实际运行模型」回写下拉与已保存设置——
// 否则刷新页面后聊天仍请求旧别名（评审 M-13）。alias 拿不到时什么都不动。
export function syncRunningModel() {
  return fetch('/api/runtime/model-config', { signal: AbortSignal.timeout(TIMEOUT.health) })
    .then(r => r.json())
    .then(rc => {
      const alias = (rc && rc.running && rc.running.alias) || '';
      runningLlmAlias = alias;
      if (!alias) { updateLlmSwitchHint(); return; }
      persistAiField('llm-model', alias); // 聊天/翻译/纠错参数跟随实际运行模型
      const modelEl = document.getElementById('llm-model');
      const has = modelEl && Array.prototype.slice.call(modelEl.options).some(o => o.value === alias);
      if (has) { modelEl.value = alias; updateLlmSwitchHint(); }
      else return refreshLlmModelOptions(); // 不在当前清单（如回滚到未下载模型）→ 重建整个下拉
    })
    .catch(() => { /* 运行配置拿不到 → 不改设置，聊天侧守卫会兜底提示 */ });
}
{
  const _llmSel = document.getElementById('llm-model');
  if (_llmSel) _llmSel.addEventListener('change', updateLlmSwitchHint);
}
document.getElementById('llm-backend').addEventListener('change', () => {
  // 后端只剩 llama.cpp 一项；用户若存过其他后端（旧版遗留），按原口径纠正为 llama.cpp
  const backend = document.getElementById('llm-backend').value.trim() || 'llama.cpp';
  document.getElementById('llm-endpoint').value = LLAMA_CPP_ENDPOINT;
  refreshLlmModelOptions();
});

document.getElementById('btn-ai-save').addEventListener('click', () => {
  const data = {};
  aiFields.forEach(id => { const el = document.getElementById(id); if (el) data[id] = el.value; });
  localStorage.setItem(AI_KEY, JSON.stringify(data));
  // reloadAiSettings 只把 JSON 读进局部变量 aiSettings；必须显式赋值给全局 aiSettings，
  // 否则 llmConfig() 仍读到旧值，保存后聊天/翻译/纠错不生效
  aiSettings = data;
  llmResetCheck();
  applySettingsToUI(); // SET-07：保存后刷新实时中间结果开关的可用状态
  setNotice(null);
  // P1-7：提示文案不出现内部函数名（llmConfig），改为面向用户的说法
  // SET-02：setAiTip 统一管理提示与 3 秒恢复定时器（旧版两处各自 setTimeout，互相覆盖）
  setAiTip('✅ 已保存并立即生效');
});

// SET-02：AI 设置提示统一入口——保存前先清旧定时器，避免「已保存/已恢复」提示互相覆盖
export let tipTimer = null;
export function setAiTip(text, revert = true) {
  const tip = document.getElementById('ai-saved-tip');
  if (!tip) return;
  clearTimeout(tipTimer);
  tip.textContent = text;
  if (revert) tipTimer = setTimeout(() => { tip.textContent = '所有本地 AI 设置保存在本机浏览器（localStorage）。'; }, DELAY.setTipRevert);
}

// FIX-04：把引擎预热状态拼进连接测试文案（「 · 引擎已预热」/「 · 预热中」）
export function warmSuffix(kind) {
  const w = (warmState[kind] || {}).state;
  if (w === 'ready') return ' · 引擎已预热';
  if (w === 'warming') return ' · 引擎预热中';
  return '';
}

export function testConnection(kind, btnId, statusId) {
  const btn = document.getElementById(btnId), status = document.getElementById(statusId);
  // 按 kind 显式取地址框：querySelector('.text-input') 会取到组内第一个输入框，
  // LLM 组第一个是 endpoint 没问题，但 STT/TTS 组若顺序变动就会误取
  const endpointEl = document.getElementById({ llm: 'llm-endpoint', stt: 'stt-endpoint', tts: 'tts-endpoint' }[kind]);
  let endpoint = endpointEl ? endpointEl.value.trim() : '';
  if (kind === 'llm') endpoint = normalizeLlmEndpoint(endpoint);   // 老配置 localhost:8080 → 127.0.0.1
  const origLabel = btn ? btn.textContent : '';
  const finish = (ok, msg) => {
    status.className = 'ai-status ' + (ok ? 'ok' : 'bad');
    // P2：后端错误消息经 esc() 转义再插入，不裸插 innerHTML
    status.innerHTML = '<span class="dot"></span>' + esc(msg || (ok ? '已连接' : '未连接'));
    btn.disabled = false;
    btn.textContent = origLabel;
  };
  // 2026-12-31：测试期间按钮给出进行中文案（LLM 最小探测 1~3 秒，原来按钮文字不变像没反应）
  const startTest = () => {
    status.className = 'ai-status testing'; status.innerHTML = '<span class="dot"></span>测试中…';
    btn.disabled = true; btn.textContent = '⏳ 测试中…';
  };
  // SET-06：区分「超时」与「连不上」——超时不再误报「Python 后端未启动」
  const errText = e => (e && (e.name === 'TimeoutError' || e.name === 'AbortError'))
    ? '模型加载超时，请稍后重试' : '无法连接 Python 后端，请确认已运行 start.bat';
  // local：本地推理后端，改调 /api/stt/ping 或 /api/tts/ping（带所选 model/voice），
  // 后端会精确加载所选模型/音色并返回真实可用性，不再拿别的顶替
  if (!endpoint || endpoint === 'local') {
    startTest();
// 修复（BUG-ai3）：原写法里 `|| {}` 包的是 getElementById 的返回值（元素不存在时
// 对 {} 读 .value 得 undefined），不是取 .value 的兜底——stt-model/tts-voice 输入框
// 缺失时 ping 请求会带 model=undefined / voice=undefined 字面量。改为可选链 + 空串兜底。
    if (kind === 'stt') {
      const model = document.getElementById('stt-model')?.value?.trim() || '';
      // SET-06：首次加载 Whisper 冷启动可能远超 8 秒，给 30 秒
      fetch(`/api/stt/ping?endpoint=local&model=${encodeURIComponent(model)}`, { signal: AbortSignal.timeout(TIMEOUT.tts) })
        .then(r => r.json())
        // FIX-04：STT 状态后追加引擎预热状态（已预热 / 预热中）
        .then(d => finish(!!d.ok, d.ok
          ? '已连接（模型 ' + model + ' 可用' + warmSuffix('stt') + '）'
          : '未连接：' + (d.error || '模型未就绪')))
        .catch(e => finish(false, errText(e)));
    } else {
      const voice = document.getElementById('tts-voice')?.value?.trim() || '';
      fetch(`/api/tts/ping?endpoint=local&voice=${encodeURIComponent(voice)}`, { signal: AbortSignal.timeout(TIMEOUT.tts) })
        .then(r => r.json())
        .then(d => finish(!!d.ok, d.ok ? '已连接（音色 ' + voice + ' 可用）' : '未连接：' + (d.error || '模型未就绪')))
        .catch(e => finish(false, errText(e)));
    }
    return;
  }
  startTest();
  // 统一走后端代理 ping，避免浏览器跨域误判
  if (kind === 'llm') {
    const model = document.getElementById('llm-model')?.value?.trim() || '';
    // 2026-12-31（P1-4）：后端已把「连不上」和「连上了但模型没加载」分开给完整句子，
    // 前端不再统一加「未连接：」前缀（旧版会拼出「未连接：已连接，但模型…」这种自相矛盾的文案）
    fetch('/api/llm/tags?endpoint=' + encodeURIComponent(endpoint) +
      '&backend=' + encodeURIComponent(document.getElementById('llm-backend').value.trim()) +
      '&model=' + encodeURIComponent(model), { signal: AbortSignal.timeout(TIMEOUT.stt) })
      .then(r => r.json())
      .then(d => {
        if (d.ok === false || (d.error && d.model_ok !== false)) {
          return finish(false, '未连接：' + (d.error || '模型服务无响应'));
        }
        if (d.model_ok === false) {
          return finish(false, d.error || ('已连接，但模型 ' + (model || '当前所选模型') + ' 未加载'));
        }
        finish(true, '已连接' + (model ? '（模型 ' + model + ' 可用）' : ''));
      })
      .catch(e => finish(false, errText(e)));
  } else {
    // STT/TTS 走后端 /api/{kind}/ping：后端按文件校验所选模型/音色的安装状态
    // （P1#12 修复后不再加载整个模型，探活秒级完成），必须带上 model/voice 参数
    const extra = kind === 'stt'
      ? '&model=' + encodeURIComponent(document.getElementById('stt-model')?.value?.trim() || '')
      : '&voice=' + encodeURIComponent(document.getElementById('tts-voice')?.value?.trim() || '');
    // SET-06：local 冷启动同样给 30 秒
    fetch(`/api/${kind}/ping?endpoint=` + encodeURIComponent(endpoint) + extra, { signal: AbortSignal.timeout(TIMEOUT.tts) })
      .then(r => r.json())
      .then(d => finish(!!d.ok, d.ok ? '已连接' : '未连接：' + (d.error || '模型未就绪')))
      .catch(e => finish(false, errText(e)));
  }
}
[['llm', 'llm-test', 'llm-status'], ['stt', 'stt-test', 'stt-status'], ['tts', 'tts-test', 'tts-status']]
  .forEach(([k, b, s]) => document.getElementById(b).addEventListener('click', () => testConnection(k, b, s)));

// ---------- 切换模型（2026-12-30 用户需求：热加载其他 LLM 模型）----------
// 口径：切换 = 停旧 llama-server → 起「模型」下拉选中的模型 → 探活（后端 90 秒）
// → 失败自动回滚上一版本。走 POST /api/models/{id}/activate（model_runtime.activate_model），
// 返回 jobId 后用 GET /api/models/switch-status?jobId=… 轮询：
// job.state: switching（进行中）/ ready（成功）/ failed（失败）/ rolled_back（已回滚）。
document.getElementById('llm-activate').addEventListener('click', async () => {
  const btn = document.getElementById('llm-activate');
  const sel = (document.getElementById('llm-model') || {}).value || '';
  if (!sel) { setNotice('⚠️ 请先在「模型」下拉框里选择要切换的模型'); return; }
  // 下拉值 → 本地模型条目（按 id 或 install 里的 --alias 映射）
  let m = null;
  try {
    const r = await fetch('/api/models', { signal: AbortSignal.timeout(TIMEOUT.health) });
    const list = (await r.json()).models || [];
    const aliasOf = x => { const mo = /--alias\s+([A-Za-z0-9._\-]+)/.exec(x.install || ''); return mo ? mo[1] : ''; };
    m = list.find(x => x.kind === 'llm' && (x.id === sel || aliasOf(x) === sel));
  } catch (_) { /* 清单拿不到也不挡路：让 activate 接口自己判断 */ }
  if (m && (m.channel || 'local') !== 'local') {
    setNotice('ℹ️ 「' + esc(sel) + '」由 Ollama 等外部服务管理，请在其客户端切换模型');
    return;
  }
  if (m && !m.installed) {
    setNotice('⚠️ 「' + esc(sel) + '」尚未下载，请先在模型库（📦 模型库标签）下载后再切换');
    return;
  }
  const mid = m ? m.id : sel;
  // 统一弹窗样式（openModal，与软件其他确认弹窗一致）替代原生 confirm()
  const running = getRunningLlmAlias();
  openModal({
    title: '切换模型',
    bodyHtml: '确定切换到「' + esc(sel) + '」？将自动停止当前模型并加载新模型（约 5~90 秒），失败会自动回滚上一版本。',
    okText: '切换',
    onConfirm: () => { activateModel(mid, sel, { btn }); return true; },
  });
});

// 2026-12-31：抽成可复用入口 —— 模型库「▶ 立即启用」、体检向导「▶ 立即启用」、设置页「🔄 切换模型」共用。
// 返回 {ok, job?, error?, unknown?, timeout?, already?}，不抛异常。
export async function activateModel(mid, sel, { btn = null, quiet = false } = {}) {
  const origLabel = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 启用中…'; }
  if (!quiet) setNotice('🔄 正在启用模型「' + esc(sel || mid) + '」：停止旧模型 → 加载新模型 → 探活，请稍候（约 5~30 秒）…');
  try {
    const r = await fetch('/api/models/' + encodeURIComponent(mid) + '/activate', { method: 'POST', signal: AbortSignal.timeout(TIMEOUT.health) });
    const d = await r.json().catch(() => ({}));
    // 只要带 error 就按失败处理（不依赖 r.ok）
    if (d.error) throw new Error(d.error);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const jobId = d.jobId || '';
    if (!jobId) {
      // 幂等：目标模型本来就在运行（state=already_running）
      if (d.state === 'already_running') {
        setAiTip('✅ 「' + esc(sel || mid) + '」已经在运行，无需切换');
        await syncRunningModel();
        return { ok: true, already: true };
      }
      throw new Error('后端未返回 jobId');
    }
    // 轮询切换进度：1.5 秒一次，最长 150 秒（后端探活上限 90 秒 + 余量）
    const t0 = Date.now();
    while (Date.now() - t0 < 150000) {
      await new Promise(res => setTimeout(res, 1500));
      let st;
      try {
        const sr = await fetch('/api/models/switch-status?jobId=' + encodeURIComponent(jobId), { signal: AbortSignal.timeout(TIMEOUT.health) });
        st = await sr.json();
      } catch (_) { continue; }   // 后端/llama-server 切换瞬间可能抖动——下一轮再查
      if (st.jobUnknown) {
        // 2026-12-31（P2-4）：后端重启过 / jobId 失效 → 立刻停轮询并提示重试（旧版空转 150 秒）
        await syncRunningModel();
        setNotice('⚠️ 后端已重启，切换任务已失效——请重新点击「启用」');
        return { ok: false, unknown: true };
      }
      const job = st.job || {};
      if (job.state === 'ready') {
        setAiTip('✅ 切换完成：' + esc(job.message || ('已加载「' + (sel || mid) + '」')));
        await syncRunningModel(); // FIX-M13：回写下拉 + localStorage 为实际运行模型（等它完成再测连接）
        await testConnection('llm', 'llm-test', 'llm-status'); // 状态行立即反映现实
        return { ok: true, job };
      }
      if (job.state === 'failed' || job.state === 'rolled_back') {
        setNotice('⚠️ 切换失败：' + esc(job.message || '探活超时') + (job.state === 'rolled_back' ? '（已回滚上一版本）' : ''));
        await syncRunningModel(); // FIX-M13：失败/回滚后同样回写为实际运行模型
        await testConnection('llm', 'llm-test', 'llm-status');
        return { ok: false, job };
      }
    }
    setNotice('⚠️ 切换超时未出结果，请到「📦 模型库」或 llama-server 日志确认状态');
    return { ok: false, timeout: true };
  } catch (e) {
    setNotice('⚠️ 切换失败：' + esc(e.message));
    return { ok: false, error: e.message };
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = origLabel || '🔄 切换模型'; }
  }
}
// 进设置页自动检测连接（30 秒内不重复，避免来回切页反复拉起模型）
export let _lastAutoTest = 0;
export function autoTestConnections() {
  const now = Date.now();
  if (now - _lastAutoTest < 30000) return;
  _lastAutoTest = now;
  [['llm', 'llm-test', 'llm-status'], ['stt', 'stt-test', 'stt-status'], ['tts', 'tts-test', 'tts-status']]
    .forEach(([k, b, s]) => {
      const btn = document.getElementById(b);
      if (btn && !btn.disabled) testConnection(k, b, s); // 已有测试在进行时跳过
    });
}
