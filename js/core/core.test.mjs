/* SpeakThread — js/core/core.test.mjs（M4 FIX-16 第 6 条，docs/round2/05）：
 * Node 内置测试（node --test），只覆盖能在 Node 环境求值的 core/* 纯函数/叶子模块：
 *   store.js（localStorage mock + 旧键迁移）、dom.js（esc/hl/closeTopModal）、
 *   api.js（TIMEOUT/DELAY 常量 + apiPost 成功/错误路径，fetch mock）、ui-icons.js。
 * 运行：node --test js/core/   （或 tools/precommit.ps1 一键全检）
 * 注：dom.js/api.js 顶层无 DOM 副作用（M4 已清掉 api.js→progress.js→main.js 死依赖链），
 *     故可直接 import；store.js 顶层执行 migrateAll()，mock 须在 import 前安装。 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

// ---- localStorage mock（须在 import store.js 之前安装：其顶层立即执行 migrateAll()）----
const mem = new Map();
globalThis.localStorage = {
  getItem: k => (mem.has(k) ? mem.get(k) : null),
  setItem: (k, v) => mem.set(k, String(v)),
  removeItem: k => mem.delete(k),
  clear: () => mem.clear(),
  key: i => [...mem.keys()][i] ?? null,
  get length() { return mem.size; },
};
// 预置旧键（app.js 时代命名）验证 migrateAll() 一次性迁移
mem.set('lingoleap-chats', '["legacy-chat"]');
mem.set('ll-voice', 'zh-CN');
mem.set('lingoleap-wordbook', '{"items":["word"]}');

const store = await import('./store.js');
const dom = await import('./dom.js');
const api = await import('./api.js');
const icons = await import('./ui-icons.js');

// ================= store.js =================
test('store: 旧键 → 新键迁移（chats / voice / wordbook）', () => {
  assert.equal(store.getRaw(store.CHAT_KEY), '["legacy-chat"]');
  assert.equal(store.getRaw(store.VOICE_KEY), 'zh-CN');
  assert.equal(store.getRaw(store.WORDBOOK_KEY), '{"items":["word"]}');
  // 旧键保留 1 个版本（不立即删除）
  assert.equal(mem.get('lingoleap-chats'), '["legacy-chat"]');
  // meta 写入 schemaVersion 与迁移计数
  const meta = JSON.parse(store.getRaw(store.NS + 'meta'));
  assert.equal(meta.schemaVersion, store.SCHEMA_VERSION);
  assert.equal(meta.movedKeys, 3);
});
test('store: getRaw / safeParse / setJSON 往返 + 坏 JSON 回落', () => {
  store.setJSON('lingoleap:test', { a: 1 });
  assert.deepEqual(store.safeParse('lingoleap:test', {}), { a: 1 });
  mem.set('lingoleap:broken', '{oops');
  assert.equal(store.safeParse('lingoleap:broken', 'fb'), 'fb');
  assert.equal(store.safeParse('lingoleap:missing', 42), 42);
  assert.equal(store.getRaw('lingoleap:missing'), null);
});
test('store: 键常量命名空间约定', () => {
  for (const k of [store.WORDBOOK_KEY, store.PROGRESS_KEY, store.CHAT_KEY, store.REVIEW_KEY,
    store.STREAK_KEY, store.VOICE_KEY, store.AI_KEY]) {
    assert.ok(k.startsWith(store.NS), `${k} 应在 ${store.NS} 命名空间下`);
  }
  // APPEARANCE_KEY 故意全局（外观不敏感用户，两处口径一致）
  assert.ok(!store.APPEARANCE_KEY.startsWith(store.NS), 'APPEARANCE_KEY 应保持全局');
  // FE-02 文档指定 courses 缓存键为字面量（不带冒号）
  assert.equal(store.COURSES_CACHE_KEY, 'lingoleap-courses-cache');
});

// ================= dom.js =================
test('dom: esc 转义 XSS 字符', () => {
  assert.equal(dom.esc('<img src=x onerror=alert(1)>'), '&lt;img src=x onerror=alert(1)&gt;');
  assert.equal(dom.esc('a"b\'c&d'), 'a&quot;b&#39;c&amp;d');
  assert.equal(dom.esc(null), '');
  assert.equal(dom.esc(123), '123');
});
test('dom: hl 搜索词高亮（先转义再套 <mark>，大小写不敏感）', () => {
  dom.setHlQuery('thread');
  const out = dom.hl('SpeakThread v2');
  assert.ok(out.includes('<mark class="search-hl">Thread</mark>'), out);
  // 空查询 → 原样转义
  dom.setHlQuery('');
  assert.equal(dom.hl('plain'), 'plain');
  // 正则元字符不炸（转义两侧后再建正则）
  dom.setHlQuery('(a');
  assert.equal(typeof dom.hl('a(b'), 'string');
  dom.setHlQuery('');
});
test('dom: closeTopModal 无弹窗时返回 false（不抛错）', () => {
  assert.equal(dom.closeTopModal(), false);
});

// ================= api.js =================
test('api: TIMEOUT / DELAY 常量均为正数，冷启动超时长于热态', () => {
  for (const [k, v] of Object.entries(api.TIMEOUT)) assert.ok(v > 0, `TIMEOUT.${k} 应为正数`);
  assert.ok(api.TIMEOUT.sttCold > api.TIMEOUT.sttWarm);
  for (const v of Object.values(api.DELAY)) assert.ok(v > 0);
});
test('api: apiPost 成功路径——POST + JSON 头 + 返回 json()', async () => {
  const orig = globalThis.fetch;
  globalThis.fetch = async (url, opt) => {
    assert.equal(opt.method, 'POST');
    assert.ok(opt.headers['Content-Type'].includes('application/json'));
    assert.ok(opt.signal instanceof AbortSignal);
    return { ok: true, json: async () => ({ echo: JSON.parse(opt.body) }) };
  };
  try {
    const r = await api.apiPost('/api/test', { x: 1 }, 1000, true);
    assert.deepEqual(r.echo, { x: 1 });
  } finally { globalThis.fetch = orig; }
});
test('api: apiPost 错误路径——抛带 code/field 的 Error，quiet=true 不弹 toast', async () => {
  const orig = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: false, status: 400,
    json: async () => ({ error: 'bad input', code: 'E_BAD', field: 'name' }),
  });
  try {
    await assert.rejects(() => api.apiPost('/api/test', {}, 1000, true),
      e => e instanceof Error && e.message === 'bad input' && e.code === 'E_BAD' && e.field === 'name');
  } finally { globalThis.fetch = orig; }
});
test('api: apiPost 错误响应非 JSON 时回落「请求失败（status）」', async () => {
  const orig = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: false, status: 502, json: async () => { throw new Error('not json'); } });
  try {
    await assert.rejects(() => api.apiPost('/api/test', {}, 1000, true),
      e => e.message === '请求失败（502）');
  } finally { globalThis.fetch = orig; }
});

// ================= ui-icons.js =================
test('ui-icons: KIND_META 覆盖 llm / stt / tts 且字段齐全', () => {
  assert.deepEqual(Object.keys(icons.KIND_META), ['llm', 'stt', 'tts']);
  for (const m of Object.values(icons.KIND_META)) {
    assert.ok(typeof m.icon === 'string' && m.icon.length > 0);
    assert.ok(typeof m.label === 'string' && m.label.length > 0);
  }
});

// ================= FIX-R4-02（v0.7.12）：弹窗单例栈（旧弹窗 close 不得误关新弹窗） =================
test('dom: createModalStack —— 重入时先关旧弹窗，旧 closer 之后调用不再影响新弹窗', () => {
  const stack = dom.createModalStack();
  const log = [];
  const close1 = () => { if (!stack.isActive(close1)) return 'stale1'; stack.release(close1); log.push('close1'); };
  const close2 = () => { if (!stack.isActive(close2)) return 'stale2'; stack.release(close2); log.push('close2'); };
  stack.open(close1);
  assert.equal(stack.current(), close1);
  assert.equal(stack.isActive(close1), true);
  // 新弹窗打开：旧弹窗（确认框）被立即关闭
  stack.open(close2);
  assert.deepEqual(log, ['close1']);
  assert.equal(stack.current(), close2);
  assert.equal(stack.isActive(close1), false);
  assert.equal(stack.isActive(close2), true);
  // 旧弹窗迟到的 close() 再次执行（如旧 async onConfirm 回来）→ 守卫拦住，不会关掉新弹窗
  assert.equal(close1(), 'stale1');
  assert.equal(stack.current(), close2);
  // release 非当前 closer 返回 false；当前 closer 释放后清空
  assert.equal(stack.release(close1), false);
  assert.equal(stack.release(close2), true);
  assert.equal(stack.current(), null);
  assert.equal(stack.release(close2), false);
});
test('dom: createModalStack —— 旧弹窗 close 抛错不影响新弹窗登记', () => {
  const stack = dom.createModalStack();
  stack.open(() => { throw new Error('boom'); });
  const c2 = () => {};
  stack.open(c2);
  assert.equal(stack.current(), c2);
  stack.clear();
  assert.equal(stack.current(), null);
});

// ================= FIX-R4-13（v0.7.12）：syncInstallId =================
test('store: syncInstallId —— 首次只记录；同 id no-op；换后端清会话缓存、保留学习数据', () => {
  localStorage.removeItem(store.INSTALL_KEY);
  localStorage.setItem('lingoleap:u_default:chats', '[{"k":1}]');
  localStorage.setItem('lingoleap:u_default:chats.migrated', '{"a":1}');
  localStorage.setItem('lingoleap:u_other:chats', '[]');
  localStorage.setItem('lingoleap-chats-migrated-v1', '1'); // history.js 的迁移标记键（连字符）
  localStorage.setItem('lingoleap:chats-migrated-v1', '1'); // 冒号变体不在清理范围，不应被误删
  localStorage.setItem('lingoleap:u_default:wordbook', '{"items":["keep"]}');
  localStorage.setItem('lingoleap:u_default:progress', '{"mins":9}');
  // 首次同步：只记录，不清任何东西
  assert.equal(store.syncInstallId('inst-aaaa'), true);
  assert.equal(store.getRaw(store.INSTALL_KEY), 'inst-aaaa');
  assert.equal(store.getRaw('lingoleap:u_default:chats'), '[{"k":1}]');
  // 同一后端：no-op
  assert.equal(store.syncInstallId('inst-aaaa'), false);
  // 空 id：忽略
  assert.equal(store.syncInstallId(''), false);
  assert.equal(store.getRaw(store.INSTALL_KEY), 'inst-aaaa');
  // 换后端（data/ 被重建 / 换机器）：会话归档与迁移标记清掉，生词本/进度保留
  assert.equal(store.syncInstallId('inst-bbbb'), true);
  assert.equal(store.getRaw(store.INSTALL_KEY), 'inst-bbbb');
  assert.equal(store.getRaw('lingoleap:u_default:chats'), null);
  assert.equal(store.getRaw('lingoleap:u_default:chats.migrated'), null);
  assert.equal(store.getRaw('lingoleap:u_other:chats'), null);
  assert.equal(store.getRaw('lingoleap-chats-migrated-v1'), null);
  assert.equal(store.getRaw('lingoleap:chats-migrated-v1'), '1'); // 不属于会话归档键，保持不动
  assert.equal(store.getRaw('lingoleap:u_default:wordbook'), '{"items":["keep"]}');
  assert.equal(store.getRaw('lingoleap:u_default:progress'), '{"mins":9}');
  // INSTALL_KEY 是全局键（不随用户命名空间）
  assert.ok(!store.INSTALL_KEY.startsWith(store.NS));
});
