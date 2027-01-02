// tests/core-bugfix.test.mjs（2027-01-02 bug 狩猎回归）
// 覆盖三处修复：
// ① dom.js hl()——高亮正则改在原文上跑（旧版在 esc 后文本上跑，查询词是 HTML 实体
//    子串时高亮套在不可见实体字符上、拆断实体）——纯函数，直接断言。
// ② dom.js openModal()——async onConfirm resolve 为 false 时确认按钮永久 disabled
//    （无法重试修正输入）——用最小 DOM stub 驱动真实 openModal 代码路径。
// ③ onboarding.js maybeShowOnboarding()——fetchChecks（1~10s）期间用户经手动体检
//    完成/跳过，迟到的自动弹窗仍弹出（过期状态检查竞态）——fetch mock 模拟竞态。
// 说明：不用 jsdom（项目零依赖约定），stub 只实现被测代码用到的 DOM API 子集；
//       auth.js 顶层需要 window.fetch，故先装 window stub 再 import。
import test from 'node:test';
import assert from 'node:assert/strict';

// ---- localStorage mock ----
const mem = new Map();
globalThis.localStorage = {
  getItem: k => (mem.has(k) ? mem.get(k) : null),
  setItem: (k, v) => mem.set(k, String(v)),
  removeItem: k => mem.delete(k),
  clear: () => mem.clear(),
  key: i => [...mem.keys()][i] ?? null,
  get length() { return mem.size; },
};

// ---- 最小 DOM stub ----
function mkEl(tag = 'div') {
  const el = {
    tagName: tag, id: '', className: '', children: [], listeners: {}, _qmap: null,
    _html: '', textContent: '', disabled: false, hidden: false, style: {},
    classList: {
      _s: new Set(),
      add(c) { this._s.add(c); }, remove(c) { this._s.delete(c); },
      toggle(c, on) { on ? this._s.add(c) : this._s.delete(c); },
      contains(c) { return this._s.has(c); },
    },
    setAttribute() {}, removeAttribute() {}, remove() {}, focus() {},
    addEventListener(t, fn) { (el.listeners[t] ||= []).push(fn); },
    appendChild(c) { el.children.push(c); return c; },
    querySelector(sel) { return (el._qmap && sel in el._qmap) ? el._qmap[sel] : mkEl('div'); },
    querySelectorAll() { return []; },
    get innerHTML() { return el._html; },
    set innerHTML(v) { el._html = String(v); },
  };
  return el;
}
const body = mkEl('body');
const createQueue = []; // 预配置的 createElement 返回值队列（openModal 的 mask/card）
const documentStub = {
  body,
  createElement: () => (createQueue.length ? createQueue.shift() : mkEl('div')),
  getElementById: () => null,
  addEventListener() {}, removeEventListener() {},
  querySelector: () => null, querySelectorAll: () => [],
};
globalThis.document = documentStub;
// auth.js 顶层 `window.fetch.bind(window)`——先装 stub 再 import 模块图
globalThis.window = { fetch: async () => ({ ok: true, json: async () => ({}) }) };

const dom = await import('../js/core/dom.js');
const onb = await import('../js/core/onboarding.js');

function resetDom() { body.children.length = 0; createQueue.length = 0; }
const flush = () => new Promise(r => setTimeout(r, 0)); // 等 promise 微任务链落地

// ================= ① dom.js hl()：实体子串不再被高亮/拆断 =================
test('dom: hl —— 查询词是 HTML 实体子串（搜 amp / m 命中共 & 文本）不再套在实体字符上', () => {
  dom.setHlQuery('amp');
  const out = dom.hl('Tom & Jerry');
  assert.equal(out, 'Tom &amp; Jerry', '实体字符不应产生 <mark>（旧版会拆断 &amp;）');
  dom.setHlQuery('m');
  const out2 = dom.hl('Tom & Jerry');
  assert.ok(out2.includes('To<mark class="search-hl">m</mark>'), out2); // 原文可见的 m 仍高亮
  assert.ok(!out2.includes('&<mark'), out2);                            // 实体不被拆断
  dom.setHlQuery('');
});
test('dom: hl —— 原有口径不回归（大小写不敏感 / 正则元字符不炸 / 空查询原样）', () => {
  dom.setHlQuery('THREAD');
  assert.ok(dom.hl('SpeakThread v2').includes('<mark class="search-hl">Thread</mark>'));
  dom.setHlQuery('(a');
  assert.equal(typeof dom.hl('a(b'), 'string');
  dom.setHlQuery('');
  assert.equal(dom.hl('Tom & Jerry'), 'Tom &amp; Jerry'); // 空查询 → 仅转义
});

// ================= ② dom.js openModal()：async onConfirm 返回 false 可重试 =================
test('dom: openModal —— async onConfirm resolve false：确认按钮恢复可用、弹窗保持打开、弹提示', async () => {
  resetDom();
  const okBtn = mkEl('button'), cancelBtn = mkEl('button');
  const inputEl = { value: 'hello', focus() {} };
  const mask = mkEl('div'), card = mkEl('div');
  card._qmap = { '[data-m-ok]': okBtn, '[data-m-cancel]': cancelBtn, 'input,textarea': inputEl };
  createQueue.push(mask, card); // createElement 按序返回 mask → card
  dom.openModal({ title: '保存设置', bodyHtml: '', onConfirm: async () => false, invalidMsg: '请先修正输入' });
  // 点确认：进入 async 分支，按钮先禁用防连点
  const clickFn = okBtn.listeners.click?.[0];
  assert.ok(clickFn, '确认按钮应挂 click 监听');
  clickFn({});
  assert.equal(okBtn.disabled, true, 'async 进行中应禁用防连点');
  await flush();
  assert.equal(okBtn.disabled, false, 'resolve false 后按钮须恢复，用户才能重试（旧版永久禁用）');
  assert.ok(mask.classList.contains('open'), '校验失败弹窗应保持打开');
  const wrap = body.children.find(c => c.id === 'toast-wrap');
  assert.ok(wrap && wrap.children.length >= 1, '应弹 invalidMsg 提示 toast');
});

// ================= ③ onboarding.js：fetch 期间已完成体检 → 不再自动弹 =================
test('onboarding: maybeShowOnboarding —— fetch 等待期间用户已手动完成体检，迟到弹窗不再弹出', async () => {
  resetDom();
  localStorage.removeItem('lingoleap:u_default:onboarded');
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (url === '/api/onboarding/check') {
      onb.markOnboarded(); // 模拟竞态：体检请求在途时用户经「体检向导」按钮点了「开始使用」
      return { ok: true, json: async () => ({ items: [{ id: 'llm', title: 'LLM 模型', state: 'ok', detail: '已就绪' }] }) };
    }
    return { ok: true, json: async () => ({}) }; // /api/health ping
  };
  try { await onb.maybeShowOnboarding(); } finally { globalThis.fetch = origFetch; }
  assert.ok(!body.children.some(c => c.id === 'onb-overlay'), '已完成体检不应再弹自动遮罩');
  assert.equal(localStorage.getItem('lingoleap:u_default:onboarded'), '1');
});
test('onboarding: maybeShowOnboarding —— 未完成且后端在线时正常弹出（对照组）', async () => {
  resetDom();
  localStorage.removeItem('lingoleap:u_default:onboarded');
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (url === '/api/onboarding/check') {
      return { ok: true, json: async () => ({ items: [{ id: 'llm', title: 'LLM 模型', state: 'warn', detail: '未加载' }] }) };
    }
    return { ok: true, json: async () => ({}) };
  };
  try { await onb.maybeShowOnboarding(); } finally { globalThis.fetch = origFetch; }
  assert.ok(body.children.some(c => c.id === 'onb-overlay'), '首次体检应弹出遮罩');
});
test('onboarding: 后端离线 → maybeShowOnboarding 静默返回、不弹遮罩', async () => {
  resetDom();
  localStorage.removeItem('lingoleap:u_default:onboarded');
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => { throw new Error('network down'); };
  try { await onb.maybeShowOnboarding(); } finally { globalThis.fetch = origFetch; }
  assert.ok(!body.children.some(c => c.id === 'onb-overlay'));
});