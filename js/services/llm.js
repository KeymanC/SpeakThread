/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { TIMEOUT } from './../core/api.js';
import { activeScene, addMsg, history, lessonPrompt, send, systemPrompt } from './../pages/chat.js';
import { chatKey } from './../pages/history.js';
import { aiConfig, aiSettings, isOllamaLike } from './../pages/settings.js';

// FIX-R4-07（v0.7.12）：字幕译文缓存键带术语表版本——data/glossary.json 更新后旧译文自动失效，
// 不会继续给用户看术语译错的旧缓存（版本号与 data/glossary.json 的 version 字段保持一致）。
export const GLOSSARY_VERSION = 1;
export const translateCache = new Map(); // 原文 → 中文翻译（LLM 结果缓存，避免重复调用）
// 本地 LLM 可用性缓存：无响应时置 false，避免每条消息都长时间等待
export let llmAvailable = true;
export function llmResetCheck() { llmAvailable = true; } // 设置页保存时重置
// 说明：llmAvailable 目前由设置保存触发重置；LLM 调用失败时由 send() 的 catch 兜底，
// 不再单独维护「连续失败计数」，避免误判。

// LLM 翻译（带缓存；后端不可用时返回 null，由调用方兜底）
// FIX-R2-02：不再发送/使用 context——3B 会把 context 当翻译目标，译成用户上一句（评审 P1-2）。
// 第二实参保留（JS 自动忽略），调用方不必全改；失败/校验不过返回 null → 不显示字幕。
export async function llmTranslate(text) {
  const src = String(text == null ? '' : text).trim();
  // FIX-R4-07：空文本 / 不含英文字母（纯符号、纯数字、纯中文）不发翻译请求，避免白烧一次 LLM 推理
  if (!src || !/[A-Za-z]/.test(src)) return null;
  const cacheKey = `g${GLOSSARY_VERSION}|${src}`;
  if (translateCache.has(cacheKey)) return translateCache.get(cacheKey);
  try {
    const cfg = await llmConfig();
    // 2026-12-31（P2-5）：/api/translate 偶发 502（模型输出校验不过）→ 前端再重试一次（最多 2 次），
    // 仍失败就返回 null（不显示字幕，原文保留）
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const r = await fetch('/api/translate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: src, endpoint: cfg.endpoint, model: cfg.model, backend: cfg.backend }),
          signal: AbortSignal.timeout(TIMEOUT.llm),
        });
        const d = await r.json().catch(() => ({}));
        if (d.translation) { translateCache.set(cacheKey, d.translation); return d.translation; }
        if (r.status !== 502) break;   // 409（切换中/模型未加载）等重试无意义
      } catch (_) { break; }
    }
  } catch (_) {}
  return null;
}

// 2026-12-31：本地 llama.cpp 端点判定（只对 127.0.0.1:8080 做运行态校验/运行态取别名）
// FIX-R4-14（v0.7.12）：导出给 chat.js 的 fastDemo 判定复用，口径只此一处
export function isLocalLlamaEndpoint(ep) {
  return /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\]):8080\/?$/i.test(String(ep || '').trim());
}
export async function llmConfig() {
  // 未保存过设置时 aiSettings 为空 → 补默认：llama.cpp 8080 / qwen2.5-3b，
  // 否则 /api/translate、/api/llm/grammar、/api/llm/chat 会走 Ollama 分支
  // （翻译返回空、语法纠错 502、chat 演示回复）。
  // 地址/温度：表单值优先（用户改了没点保存也生效），其次 localStorage，最后默认。
  const pick = (id) => {
    const el = document.getElementById(id);
    return (el && el.value && el.value.trim()) || aiSettings[id] || '';
  };
  // 2026-12-31：默认/历史 localhost → 127.0.0.1（Windows 上 localhost 先连 ::1 白等 2~3 秒）
  let endpoint = pick('llm-endpoint') || 'http://127.0.0.1:8080';
  endpoint = endpoint.replace(/^(https?:\/\/)(localhost|\[::1\])(?=[:/]|$)/i, '$1127.0.0.1').replace(/\/+$/, '');
  // 2026-12-30 用户需求：后端只保留 llama.cpp——旧设置里存的 Ollama/LM Studio/vLLM
  // 一律归一到 llama.cpp（地址按 8080 走），不再有多后端分支
  let backend = pick('llm-backend');
  if (backend && isOllamaLike(backend)) {
    backend = 'llama.cpp';
    endpoint = endpoint.replace(/:11434$/, ':8080');
  }
  if (!backend) backend = 'llama.cpp';
  // 2026-12-31 修复（P1-2）：模型别名以【运行态】为准——本地 8080 的 running.alias 是真值；
  // 拿不到/没在跑时才退回 已保存值 → 表单值 → 默认。
  // （旧版表单值优先：设置页下拉自动选成 7B 而实际只跑着 3B 时，聊天一直发 qwen2.5-7b → 409）
  let model = '';
  if (isLocalLlamaEndpoint(endpoint)) {
    const rc = await runtimeState();
    model = (rc && rc.running && rc.running.alias) || '';
    if (model && aiSettings['llm-model'] !== model) aiSettings['llm-model'] = model; // 对齐内存里的已保存值
  }
  // llama.cpp 用 GGUF 别名口径
  if (!model) model = pick('llm-model') || 'qwen2.5-3b';
  return { endpoint, backend, model };
}

// FIX-M13/M18（文档 02 §5.4）：运行配置视图——当前实际运行的模型别名 / 是否在切换中。
// 聊天失败时先查这里：切换窗口期提示「模型加载中」而不是直接给演示回复（E-11）；
// 后端 409 MODEL_NOT_LOADED 时前端可自动纠正下拉到 running.alias（M-13）。
export async function runtimeState() {
  try {
    const r = await fetch('/api/runtime/model-config', { signal: AbortSignal.timeout(4000) });
    if (!r.ok) return null;
    return await r.json();
  } catch { return null; }
}

export async function grammarFeedback(text, signal) {
  const cfg = await llmConfig(); // 未保存设置时补默认 llama.cpp 8080，不再误判「未配置」走正则
  try {
    const r = await fetch('/api/llm/grammar', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        text,
        endpoint: cfg.endpoint, backend: cfg.backend, model: cfg.model,
      }),
      // P2：外部取消信号（取消生成/切会话）+ 超时兜底
      signal: signal || AbortSignal.timeout(TIMEOUT.grammar),
    });
    const d = await r.json();
    // FIX-R5-02 F（v0.7.12）：非英文输入后端回 400 INVALID_FIELD（"只能检查英文句子"）→ 静默，不挂徽章不弹 toast
    if (r.status === 400 && d && (d.code === 'INVALID_FIELD' || d.error)) return null;
    // FIX-08 回归红线：LLM 离线时后端不再 502，而是返回确定结果并标 llmAvailable=false
    // ——前端按「后端不可用」降级回内置正则（与旧 d.error 分支同口径），不再把沉默当认可
    if (d.error || d.llmAvailable === false) {
      // 后端报错（LLM 无响应 / JSON 不合法）→ 降级回正则
      return checkGrammar(text);
    }
    // FIX-R3-01（契约 v2）：三态 verdict——只有 issue 才冒真徽章；clean 不冒
    // FIX-R4-01（v0.7.12）：unverified（LLM 觉得可能有问题但没通过校验/没有把握）→ 返回灰标签标记，
    // 由 session.js 渲染成不可点击的「仅供参考」灰标签——不进错题本、不参与复制，也不伪装成确定纠错。
    const verdict = d.verdict || (d.applied === true ? 'issue' : (d.correct === true ? 'clean' : 'unverified'));
    if (verdict === 'unverified') {
      return { unverified: true, verdict: 'unverified', original: text,
        summary: '可能有小问题，但没把握改——仅供参考',
        hint: String(d.hint || '') };   // FIX-R9-WP5：后端中性提示透传给气泡下灰字
    }
    if (verdict !== 'issue') return null;
    const detail = (Array.isArray(d.detail) ? d.detail : []).filter(x => x && (x.fragment || x.fix || x.why));
    // C-02：先过滤 null/空白再转字符串
    const rawIssues = (Array.isArray(d.issues) ? d.issues : []).filter(x => x != null && String(x).trim()).map(x => String(x).trim());
    // 评审BUG-11：已有结构化 detail 时，过滤掉与其 fragment 重复的拼接行（同一问题只显示一条）
    const legacy = detail.length
      ? rawIssues.filter(s => !detail.some(r => r.fragment && s.includes(r.fragment)))
      : rawIssues;
    const corrected = String(d.corrected || d.better || '').trim();
    // FIX-R3-01：整句建议（无法逐条对照）——明确告知「整句更自然」
    if (d.wholeSentence && !detail.length) {
      if (!corrected) return null;
      return {
        summary: `👉 整句更自然：${corrected}`, original: text, corrected, rows: [], legacy: [],
        source: d.source || '', engine: d.engine || '', confidence: d.confidence || 'medium',
        wholeSentence: true, verdict, verified: d.verified === true, // FIX-R6-02：宁缺毋错——字段缺失一律按未复核
      };
    }
    const nIssues = detail.length || legacy.length;
    if (!nIssues && !corrected) return null;
    const summary = nIssues
      ? `👉 发现 ${nIssues} 处问题 · 点开展示原文/修正对照`
      : '👍 更自然的说法 · 点开对照';
    if (!summary) return null;
    // FIX-02：后端透出纠错来源（rule/llm）与引擎名，徽章 tooltip 标「仅供参考」
    // 评审BUG-03：透出 confidence（规则=high / LLM 单条过护栏=medium / 其余空）——错题本归档门槛用
    // FIX-R5-02：透出 verified（是否通过二段核验）与每行的 cat（错误类目，随错题上报弱点画像）
    return { summary, original: text, corrected, rows: detail, legacy, source: d.source || '', engine: d.engine || '',
             confidence: d.confidence || '', wholeSentence: false, verdict, verified: d.verified === true }; // FIX-R6-02：宁缺毋错——字段缺失一律按未复核
  } catch (e) {
    // P2：被主动取消（取消生成/切会话）→ 不再规则兜底、不冒徽章
    if (e.name === 'AbortError') return null;
    return checkGrammar(text); // 调用失败 → 规则兜底
  }
}

// 内置规则语法检查（LLM 不可用时的兜底）
// BUG-03：同音词规则与后端 grammar_rules 同口径（your/you're、its/it's、there/their、lose/loose），
// 并生成「修正后整句」供徽章对照（BUG-04）
// 2026-12-29 扩充：与后端 GRAMMAR_RULES 的口语/STT 规则同口径（to/two much、情态+to、
// 三单、did+过去式、gonna/wanna、双重比较级、冗余表达等）。fix 支持函数形态 (m, text)→string。
const _DID_PAST_FE = {
  went: "go", ate: "eat", saw: "see", came: "come", bought: "buy", had: "have",
  got: "get", took: "take", made: "make", found: "find", said: "say", knew: "know",
  thought: "think", told: "tell", left: "leave", felt: "feel", met: "meet",
  wrote: "write", drank: "drink", gave: "give", ran: "run",
};
const _BE_AGREE_FE = {
  "i is": "I am", "he are": "he is", "she are": "she is",
  "they is": "they are", "you is": "you are", "we is": "we are",
};
export function checkGrammar(text) {
  const rows = [];
  const legacy = [];
  const HOMO = [
    // ---- 原有同音词 ----
    [/\byour\b(?=\s+(?:the|this|that|is|are|was|were|am|'m|'s|not|very|really|so|best|better)\b)/i, "you're", "your 是「你的」，这里应为 you're（you are）"],
    [/\btheir\b(?=\s+(?:going|coming|not|here|right|left|very|waiting|already|always|trying)\b)/i, "they're", "their 是「他们的」，这里应为 they're（they are）"],
    [/\bthere\b(?=\s+(?:own|money|books|car|house|friend|parents|name|idea|people|wife|husband|kids)\b)/i, "their", "there 是「那里」，这里应为 their（他们的）"],
    [/\bits\b(?=\s+(?:raining|going|snowing|cold|hot|late|dark|not|been|fine|okay|ok|sunny|windy)\b)/i, "it's", "its 是「它的」，这里应为 it's（it is）"],
    [/\bloose\b(?=\s+(?:weight|a|my|the|your)\b)/i, "lose", "loose 是「松的」，这里应为 lose（丢失/减掉）"],
    // FIX-R5-07（v0.7.12，评审 P1-4）：口语缩音（gonna/wanna/gotta/kinda/sorta/lemme/gimme/shoulda/coulda/woulda）
    // 不再判错——母语者日常就这么说，判错会打击开口意愿（与后端 lingo.py 的 COLLOQUIAL_FORMS 同口径）。
    // ---- STT 同音误听 ----
    [/\b(?:to|two)\s+much\b/i, "too much", "STT 常把 too much 误听成 to/two much"],
    [/\bto\b(?=\s+(?:very\s+)?(?:nice|good|bad|cold|hot|tired|expensive|funny|boring|interesting|dark|bright|slow|fast|cheap|dear|old|young|busy|hungry|thirsty)\b)/i, "too", "这里应为 too（太……），不是 to"],
    [/\btheir\b(?=\s+(?:is|was|are|been|being)\b)/i, "there", "their is/are 应为 there is/are"],
    [/\bits\b(?=\s+(?:a|an)\b)/i, "it's", "后接冠词时应为 it's（it is）"],
    // ---- FIX-R5-02 A（v0.7.12）：确定性规则先兜住 4 类高频错句（与后端 GRAMMAR_RULES 同口径）----
    [/\bthere\s+(is|was)\s+(many|several|few|a\s+lot\s+of|a\s+number\s+of|two|three|four|five|some\s+of)\b/i,
     (m) => `there ${m[1].toLowerCase() === 'is' ? 'are' : 'were'} ${m[2]}`, "there be 就近一致：后面的主语是复数，用 there are/were"],
    [/\b(do|does|did)\s+(i|you|he|she|it|we|they)\s+(can|could|will|would|should|must)\b/i,
     (m) => `${m[3].charAt(0).toUpperCase()}${m[3].slice(1)} ${m[2]}`, "疑问句里 do/does/did 与情态动词不能叠用：Do you can → Can you"],
    [/\b(do|does|did)\s+(can|could|will|would|should|must)\b/i,
     (m) => m[2], "do/does/did 与情态动词不能叠用"],
    [/\bit'?s\s+(rain|snow)\b(?=\s*(?:now|today|outside|here|,|\.|!|\?|$))/i,
     (m) => `it's ${m[1].toLowerCase()}ing`, "天气用现在进行时：It's raining / It's snowing"],
    [/\bsaid\s+(me|him|her|us|them)\s+that\b/i, (m) => `told ${m[1]} that`, "said 不直接接人：say to sb 或 tell sb that"],
    // ---- 中式口语高频语法错误 ----
    // FIX-R4-03（v0.7.12）：want/need/like 等后接裸动词要加 to（与后端 GRAMMAR_RULES 新规则同口径）
    // 例：I want order a flat white. → I want to order a flat white.
    [/\b(would like|want|need|like|love|hate|try|plan|hope|decide|learn)\s+(?!to\b|not\b|a\b|an\b|the\b|it\b|this\b|that\b|some\b|any\b|my\b|your\b)(order|go|see|buy|eat|drink|get|have|take|make|come|stay|play|watch|study|work|sleep|swim|travel|book|pay|ask|tell|say|meet|call|help|open|bring)\b/i,
     (m) => `${m[1]} to ${m[2]}`, "want/need/like 等后接动词要加 to：want to order"],
    // 三单（did/does/do 等助动词后的原形是正确的 → 返回 null 跳过）
    [/\b(he|she|it)\s+(want|like|need|say|look|work|live|come|speak|play|use|help|call|open|clean|cook|drive|walk|stay|ask|finish|smoke|listen|order)\b/i,
     (m, text) => (/(?:^|\s)(?:did|does|do|didn'?t|doesn'?t|don'?t|will|would|can|could|should|must|may|to|let)\s+$/i.test(text.slice(0, m.index)) ? null : `${m[1]} ${m[2]}s`),
     "第三人称单数：he/she/it 后动词加 -s"],
    [/\b(he|she|it)\s+don't\b/i, (m) => `${m[1]} doesn't`, "第三人称单数否定用 doesn't"],
    [/\b(I\s+is|he\s+are|she\s+are|they\s+is|you\s+is|we\s+is)\b/i,
     (m) => _BE_AGREE_FE[m[1].replace(/\s+/g, " ").toLowerCase()] || m[1], "主谓一致：I am / he is / they are"],
    [/\bI\s+am\s+agree\b/i, "I agree", "agree 是动词，不加 am：I agree"],
    [/\bI\s+no\s+(have|like|want|need|know|understand|smoke|drink|play|work|go|eat)\b/i,
     (m) => `I don't ${m[1]}`, "否定用 don't：I don't have，不是 I no have"],
    [/\b(can|could|will|would|should|must)\s+to\b/i, (m) => m[1], "情态动词后不加 to"],
    [/\b(didn'?t|did\s+not|did)\s+(went|ate|saw|came|bought|had|got|took|made|found|said|knew|thought|told|left|felt|met|wrote|drank|gave|ran)\b/i,
     (m) => `${m[1]} ${_DID_PAST_FE[m[2]]}`, "did/didn't 后动词用原形"],
    [/\bfor\s+to\b/i, "for", "介词 for 后不加 to"],
    // ---- 冗余表达 ----
    [/\bmore\s+(better|worse|easier|older|younger|bigger|smaller|faster|slower|cheaper|higher|lower|nicer|warmer|colder|taller|larger|longer|shorter|stronger|thinner|richer|harder|softer|safer|clearer|smarter|healthier|heavier|lighter|prettier|happier|busier)\b/i,
     (m) => m[1], "双重比较级冗余：直接用 better/easier/taller"],
    [/\breturn\s+back\b/i, "return", "return 本身含「返回」，去掉 back"],
    [/\brepeat\s+again\b/i, "repeat", "repeat 本身含「重复」，去掉 again"],
    [/\bdiscuss\s+about\b/i, "discuss", "discuss 是及物动词，不加 about"],
    [/\bexplain\s+(me|us|him|her|them)\b/i, (m) => `explain to ${m[1]}`, "explain 接人要用 to：explain to me"],
    [/\bmarried\s+with\b/i, "married", "「与某人结婚」不说 married with"],
    [/\benter\s+in(?:to)?\b/i, "enter", "enter 是及物动词，不加 in"],
  ];
  for (const [re, fix, why] of HOMO) {
    const m = re.exec(text);
    if (!m) continue;
    const resolved = typeof fix === "function" ? fix(m, text) : fix;
    if (!resolved) continue; // 规则自带上下文护栏：此处无错
    rows.push({ fragment: m[0], fix: resolved, why });
  }
  const cap = text.match(/^\s*([a-z])/);
  if (cap && /[a-zA-Z]/.test(text)) rows.push({ fragment: cap[1], fix: cap[1].toUpperCase(), why: '句首字母记得大写' });
  // 原有礼貌/主谓一致等建议保留（作为文本提示展示）
  if (/\bi want to\b/i.test(text) && !/could i|would like/i.test(text))
    legacy.push("更礼貌的说法：\"I'd like to…\" 或 \"Could I…\"");
  if (/\bhe\b(?![\w']*(?:'s|s))\s+(go|do|have|like|want)\b/i.test(text))
    legacy.push("第三人称单数：he/she 后面动词要加 -s（goes / does / has）");
  if (/\bI is\b|\bhe are\b|\bthey is\b/i.test(text))
    legacy.push("主谓一致：I am / he is / they are");
  if (/\bdon't knows\b|\bdoesn't knows\b/i.test(text))
    legacy.push("don't/doesn't 后面用动词原形：doesn't know");
  // 修正后整句：逐条替换 + 句首大写（与后端 apply_grammar_fixes 同口径）
  let corrected = text;
  for (const r of rows) {
    if (!r.fragment || r.fragment.length <= 1) continue; // 单字符（句首大写）单独处理
    corrected = corrected.replace(new RegExp(r.fragment.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i'), r.fix);
  }
  corrected = corrected.replace(/^(\s*)([a-z])/, (_, sp, ch) => sp + ch.toUpperCase());
  const n = rows.length + legacy.length;
  return n
    ? { summary: `👉 发现 ${n} 处问题 · 点开展示原文/修正对照`, original: text, corrected, rows, legacy }
    : null;
}

// 角色 + 场景 + 课时 → system prompt（P1-2：课时目标/句型注入）
export const replies = [
  "That sounds great! Could you tell me a bit more about it?",
  "Nice expression! By the way, have you tried our special menu today?",
  "I see. Could you rephrase that using the word 'actually'?",
  "Good job! One tip: native speakers often say 'I'm looking for' instead of 'I want'.",
  "Interesting! What do you usually do on weekends?",
];
export let replyIdx = 0;
// ESM import 绑定只读：外部模块不能直接 `replyIdx = 0`（TypeError: Assignment to constant variable），
// 复位演示回复游标一律走这个 setter（FIX-16 拆分后 courses/history/chat 都调它）
export function resetReplyIdx() { replyIdx = 0; }
export function demoReply() {
  return replies[replyIdx++ % replies.length];
}

// AI 回复：走后端 /api/llm/chat，真流式（SSE）逐块上屏；abortSignal 支持「✋ 取消」
// onDelta(text)：每收到一段增量就回调，用于把「…」气泡逐字替换成真实内容
export async function llmReply(userText, { onDelta = null, abortSignal = null } = {}) {
  const cfg = await llmConfig();
  // 2026-12-31（P1-6）：本地 8080 根本没在跑模型（running.alias 为空且不在切换中）→
  // 不再白发 HTTP 等连接失败（旧版 localhost 回退要白等 5~7 秒），直接抛 LLM_NOT_RUNNING，
  // 由 session.js 的 catch 走「演示回复 + 顶部引导条（▶ 立即启用 / 去模型库）」分支。
  if (isLocalLlamaEndpoint(cfg.endpoint)) {
    const rc0 = await runtimeState();
    if (rc0 && !rc0.switching && !(rc0.running && rc0.running.alias)) {
      const err = new Error('本地对话模型未加载');
      err.code = 'LLM_NOT_RUNNING';
      throw err;
    }
  }
  const ctrl = new AbortController();
  // 外部取消信号 → 同步取消本请求（并清理监听，避免泄漏）
  let onOuterAbort = null;
  if (abortSignal) {
    if (abortSignal.aborted) ctrl.abort();
    else { onOuterAbort = () => ctrl.abort(); abortSignal.addEventListener('abort', onOuterAbort); }
  }
  // 🟡3（审查修复）：流式空闲超时兜底——上游中途停推流但不关连接时 reader.read()
  // 无限等待、发送按钮永久禁用。独立超时控制器：IDLE_MS 无数据即中止，
  // 错误带 code=STREAM_IDLE_TIMEOUT（session.js 按「中断但保留已上屏内容」处理）。
  const IDLE_MS = TIMEOUT.llm * 2;   // 120 秒无数据视为卡流
  const tctrl = new AbortController();
  let idleTimer = null;
  const idleErr = Object.assign(new Error('LLM 回复流超时（长时间无数据）'), { code: 'STREAM_IDLE_TIMEOUT' });
  const armIdle = () => { clearTimeout(idleTimer); idleTimer = setTimeout(() => tctrl.abort(idleErr), IDLE_MS); };
  armIdle();
  const buildBody = (model) => JSON.stringify({
    endpoint: cfg.endpoint,
    backend: cfg.backend,
    model,
    // 审查修复：temperature=0 是合法值，旧版 `parseFloat(...) || 0.7` 把 0 顶成 0.7
    temperature: (v => Number.isFinite(v) ? v : 0.7)(parseFloat(aiConfig('llm-temp'))),
    stream: true,   // OpenAI 兼容后端走 SSE 流式逐 token 上屏
    messages: [{ role: 'system', content: systemPrompt() },
      ...history.slice(-20), { role: 'user', content: userText }],
  });
  try {
    let r = await fetch('/api/llm/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: buildBody(cfg.model),
      signal: AbortSignal.any([ctrl.signal, tctrl.signal]),
    });
    // 2026-12-31（P1-2）：409 MODEL_NOT_LOADED（请求别名 ≠ 实际在跑的别名）→ 不把报错文案
    // 当成 AI 回复塞进气泡，而是【自动纠正】：用 running 别名重试一次，并把设置同步为运行态。
    if (r.status === 409) {
      let d409 = null;
      try { d409 = await r.clone().json(); } catch (_) {}
      const runAlias = d409 && d409.code === 'MODEL_NOT_LOADED' ? String(d409.running || '').trim() : '';
      if (runAlias && runAlias !== cfg.model) {
        cfg.model = runAlias;
        aiSettings['llm-model'] = runAlias;
        try { const m = await import('./settings/ai-config.js'); if (m.syncRunningModel) m.syncRunningModel(); } catch (_) {}
        r = await fetch('/api/llm/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: buildBody(runAlias),
          signal: AbortSignal.any([ctrl.signal, tctrl.signal]),
        });
      }
    }
    // 2026-12-31（M-04 连带）：非 2xx 时读回 {error, code} 载荷并挂到 Error 上——
    // 原来只抛 'HTTP 409'，前端无法区分「模型未加载」与「后端崩了」
    if (!r.ok) {
      let d = null;
      try { d = await r.json(); } catch (_) {}
      const err = new Error((d && (d.error || d.message)) || ('HTTP ' + r.status));
      if (d && d.code) err.code = d.code;
      throw err;
    }
    // C-01：两种响应形态都要兼容——① 非流式 JSON（Ollama 后端走此分支）：{reply}/{response}/{content}
    const ctype = (r.headers.get('content-type') || '').toLowerCase();
    if (ctype.includes('application/json')) {
      const d = await r.json();
      if (d.error) { const err = new Error(d.error); if (d.code) err.code = d.code; throw err; }
      const text = (d.reply || d.response || d.content || '').trim();
      if (!text) throw new Error('empty reply');
      if (onDelta) onDelta(text);
      history.push({ role: 'user', content: userText }, { role: 'assistant', content: text });
      return text;
    }
    // ② SSE 流式解析：对象帧 {"delta":...} 与字符串帧 "text" 都兼容（新旧后端都能用）
    // 🔵1（审查修复）：单帧解析抽成 feedLine——流结束后补解析 buf 剩余内容，
    // 最后一帧不带结尾空行时不再丢尾部增量。
    // 🔵5（说明）：onDelta(full) 传的是【累计全文】而非增量——调用方按全文整体
    // 替换气泡内容（session.js），后续维护者不要按「增量拼接」使用否则会重复文本。
    // FIX-R7-08（v0.7.14）：护栏帧 {"replace":最终文本,"guard":类型} —— replace 覆盖
    // 已累积的 full（后端「累积后一次性发帧」协议）；guard 仅留痕供调试/统计，不展示给用户。
    let lastGuard = '';
    const feedLine = line => {
      if (!line.startsWith('data:')) return;
      const payload = line.slice(5).trim();
      if (!payload || payload === '[DONE]') return;
      let obj;
      try { obj = JSON.parse(payload); } catch (_) { return; }
      if (obj && typeof obj === 'object' && obj.error) throw new Error(obj.error);
      // FIX-R7-08：护栏替换帧优先于增量帧
      if (obj && typeof obj === 'object' && typeof obj.replace === 'string') {
        full = obj.replace;
        lastGuard = String(obj.guard || '');
        if (onDelta) onDelta(full);
        return;
      }
      // 对象帧 {delta/content} 与字符串帧 "text" 都算有效增量（{"start":true} 无内容 → 忽略）
      const piece = typeof obj === 'string' ? obj : (obj && (obj.delta || obj.content) || '');
      if (piece) { full += piece; if (onDelta) onDelta(full); }
    };
    const reader = r.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buf = '', full = '';
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      armIdle();   // 🟡3：收到数据 → 重置空闲超时倒计时
      buf += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const frame = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        for (const line of frame.split('\n')) feedLine(line);
      }
    }
    // 🔵1：尾帧兜底——后端最后一帧不带结尾空行时，剩余 buf 在此补解析
    for (const line of buf.split('\n')) feedLine(line);
    if (!full.trim()) throw new Error('empty reply');
    history.push({ role: 'user', content: userText }, { role: 'assistant', content: full });
    return full.trim();
  } finally {
    clearTimeout(idleTimer);
    if (onOuterAbort) abortSignal.removeEventListener('abort', onOuterAbort);
  }
}

// 发送（"实时纠正语法"开关生效：开启时才给反馈）
export const SCENE_HINTS = {
  '☕ 咖啡馆': '👉 点单时试试礼貌句式："Could I have… please?" 比 "I want…" 更地道。',
  '✈️ 机场': '👉 值机可以说："I\'m checking in for flight 123." 记得问登机口和行李额。',
  '💼 面试': '👉 自我介绍用 3 句话讲清背景与优势，比如："I have five years of experience in…"',
  '🩺 医院': '👉 描述症状时用准确词："I\'ve had a persistent headache for three days."',
  '📞 电话': '👉 接电话先确认来意："Thanks for calling. How may I help you?"',
  '🍽️ 餐厅': '👉 订位可以说："I\'d like a table for two at 7 pm."',
  '🍴 西餐厅': '👉 解读菜单时问成分："What\'s in the signature dish? Is it spicy?"',
  '🏨 酒店前台': '👉 入住登记："I have a reservation under the name Smith." 再问设施清单。',
  '📊 会议室': '👉 演示开场先说议程："Thanks for joining. Here\'s our agenda."',
  '🏦 银行': '👉 换汇问汇率："What\'s today\'s exchange rate?"',
  '🗺️ 街头': '👉 问路先礼貌打招呼："Excuse me, how do I get to the station?"',
  '🔑 看房': '👉 看房问关键问题："Are utilities included in the rent?"',
  '🚨 紧急情况': '👉 报警说清位置与情况："There\'s a fire on the third floor at 12 Maple Street."',
  '🎉 聚会': '👉 破冰自我介绍："Hi, I\'m Alex — I don\'t think we\'ve met."',
  '🏫 教室': '👉 礼貌提问："Could you explain that again? I\'m not sure how to solve this."',
  '🛍️ 商场': '👉 购物开场可以说："I\'m looking for a gift for a friend. Could you help me?"',
  '🛒 超市与药店': '👉 找商品问货架："Which aisle has the milk?" 买药先说症状。',
  '💬 团队会议': '👉 站会汇报用三段式："Yesterday I… / Today I\'m… / no blockers."',
  '💬 日常闲聊': '👉 先聊天气再问近况："It\'s freezing today. How have you been lately?"',
};
// 2026-12-28：Hint 改为「结合当前对话」生成——把最近对话 + 场景/课时上下文发给
// LLM，让它针对用户刚说的话给一句提示；后端不可用/还没开口时回落到静态提示。
export let hintBusy = false;
export async function llmHint(contextText) {
  const cfg = await llmConfig();
  const scene = activeScene().replace(/^[^\s]*\s*/, '');
  let sys = `You are an English speaking coach helping a Chinese learner in a role-play.
The learner is practicing in this scenario: ${scene}.`;
  if (lessonPrompt) sys += `\n${lessonPrompt}`;
  sys += `\nBased on the conversation so far, give the learner ONE short hint about what to say next.
Rules: output ONLY the hint sentence in English — no prefix, no quotes, no explanation, max 25 words.
It must connect to what the learner last said or the coach just asked.`;
  const r = await fetch('/api/llm/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      endpoint: cfg.endpoint, backend: cfg.backend, model: cfg.model,
      temperature: 0.4, stream: false,
      // 只给最近 8 条做语境，避免 3B 小模型被长历史带偏
      messages: [{ role: 'system', content: sys }, ...history.slice(-8),
        { role: 'user', content: '(meta) ' + contextText }],
    }),
    signal: AbortSignal.timeout(TIMEOUT.llm),
  });
  if (!r.ok) throw new Error('HTTP ' + r.status);
  const ctype = (r.headers.get('content-type') || '').toLowerCase();
  if (!ctype.includes('application/json')) throw new Error('non-json response');
  const d = await r.json();
  if (d.error) throw new Error(d.error);
  let text = (d.reply || d.response || d.content || '').trim();
  // 小模型偶尔加前缀：剥掉 "Hint:" / "💡" 再上屏
  text = text.replace(/^(\s*(?:💡\s*)?(?:Hint|Tip|提示)\s*[:：]\s*)+/i, '').trim();
  return text || null;
}
const _hintBtn = document.getElementById('btn-hint');
if (_hintBtn) _hintBtn.addEventListener('click', async () => {
  if (hintBusy) return;
  // 静态兜底：课时目标句 > 场景提示表 > 通用兜底
  let fallback = '';
  if (lessonPrompt) {
    const m = lessonPrompt.match(/target sentences: ([^\n]+)/);
    const sentences = m ? m[1].split(' / ').filter(Boolean) : [];
    if (sentences.length) fallback = `👉 Hint: try saying "${sentences[0]}" — it fits the current lesson.`;
  }
  if (!fallback) {
    const scene = activeScene();
    fallback = SCENE_HINTS[scene] || '👉 Hint: try rephrasing your last sentence in a more natural way, and end with a question.';
  }
  const show = (text) => {
    // 2026-12-29 修复：气泡显示带「👉 Hint:」前缀，但重播/慢速只读正文（speakText 去掉前缀
    // 和尾部解释语），否则 TTS 会把「Hint:」等字样读出来，语音异常。
    // 2026-12-29 用户反馈修复：静态 SCENE_HINTS 兜底是中英混合（示例句式前的中文解释
    // 会被 Piper 逐词念成乱码）。可朗读文本只保留英文部分：按标点切句，丢掉含中文字符的句子。
    const sentences = text.split(/(?<=[.!?。！？"”])\s*/).map(s => s.trim()).filter(Boolean);
    const en = sentences.filter(s => /[A-Za-z]/.test(s) && !/[\u4e00-\u9fff]/.test(s));
    const clean = en.length ? en.join(' ')
      : text.replace(/^👉\s*/, '').replace(/^\s*(?:Hint|Tip|提示)\s*[:：]\s*/i, '')
          .replace(/\s*—\s*it fits the current lesson\.?$/i, '').trim();
    addMsg('ai', text.startsWith('👉') ? text : `👉 ${text}`, null,
      { noTrans: true, sys: true, speakText: clean || text }); // C-03：Hint 不归档
  };
  // 还没开口（history 为空）→ 没有对话可结合，直接用静态提示
  if (!history.length) { show(fallback); return; }
  // 结合对话生成：记录发起时的会话标识，切会话后的迟到结果一律丢弃
  const key = chatKey(), lp = lessonPrompt;
  const btn = document.getElementById('btn-hint');
  const orig = btn.textContent;
  hintBusy = true; btn.disabled = true; btn.textContent = '💡 生成中…';
  try {
    const last = history[history.length - 1];
    const ctx = last && last.role === 'assistant'
      ? `The coach just said: "${last.content}". What should I say next?`
      : 'What should I say next?';
    const text = await llmHint(ctx);
    if (key !== chatKey() || lp !== lessonPrompt) return; // 期间切了会话：丢弃
    show(text || fallback);
  } catch (_) {
    if (key === chatKey() && lp === lessonPrompt) show(fallback);
  } finally {
    hintBusy = false; btn.disabled = false; btn.textContent = orig;
  }
});

// ---------- P1-1 会话历史与持久化 ----------
// 聊天记录按场景存 localStorage：切回来能看到上次对话