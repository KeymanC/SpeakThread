// tests/state-sync.test.mjs（R12 v0.7.24，审计 §3.24.1/§3.24.3 前端契约守卫，node --test）
// ① collectLocalState / applyServerState：白名单字段 ↔ localStorage 键一一对应
//    （与后端 backend/store.py STATE_FIELDS 同口径）；
// ② flushState：POST /api/state {state, updatedAt}；失败入 'lingoleap:pending-state' 队列；
//    replayPendingState 按 updatedAt 升序重放，成功后清队列；
// ③ hydrateStateFromServer：服务端更新 → 覆盖本地；服务端空且本地非空 → 首次上传；
//    后端离线 → 'none' 什么都不动；
// ④ 历史摘要兜底（§3.24.3/F2）：history.js 仅服务端条目用 rec.preview/lastTime，
//    不再出现「（无消息内容）」口径。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const rd = rel => readFileSync(path.join(root, rel), 'utf8');

// ---- localStorage mock（须在 import store.js/stateSync.js 之前安装）----
const mem = new Map();
globalThis.localStorage = {
  getItem: k => (mem.has(k) ? mem.get(k) : null),
  setItem: (k, v) => mem.set(k, String(v)),
  removeItem: k => mem.delete(k),
  clear: () => mem.clear(),
  key: i => [...mem.keys()][i] ?? null,
  get length() { return mem.size; },
};
// 登录态（未登录兜底 u_default，与 store.js 口径一致）
mem.set('lingoleap:user', JSON.stringify({ id: 'u_sync', token: 'tk' }));

const sync = await import(pathToFileURL(path.join(root, 'js', 'core', 'stateSync.js')).href);

const K = n => 'lingoleap:u_sync:' + n;

// fetch mock：按脚本队列返回；每个用例重置
let fetchScript = [];
globalThis.fetch = async (url, init) => {
  const step = fetchScript.shift();
  if (!step) throw new Error('unexpected fetch: ' + url);
  if (step instanceof Error) throw step;
  return { ok: step.ok !== false, status: step.status || 200, json: async () => step.json };
};

// ================= ① 白名单收集 / 回写 =================
test('collectLocalState：白名单字段 ↔ 键一一对应（含 settings 段）', () => {
  mem.set(K('wordbook'), '{"items":["apple"]}');
  mem.set(K('fav'), '["c_1","c_2"]');
  mem.set(K('streak'), '{"days":3}');
  mem.set(K('srs-queue'), '[{"word":"apple"}]');
  mem.set(K('progress-pending'), '[]');
  mem.set(K('chats:draft'), '{"messages":["hi"]}');
  mem.set(K('voice'), '{"accent":0.5}');
  mem.set(K('local-ai'), '{"llm-endpoint":"http://x"}');
  const s = sync.collectLocalState();
  assert.deepEqual(s.wordbook, { items: ['apple'] });
  assert.deepEqual(s.favorites, ['c_1', 'c_2']);
  assert.deepEqual(s.streak, { days: 3 });
  assert.deepEqual(s.srsQueue, [{ word: 'apple' }]);
  assert.deepEqual(s.progressPending, []);
  assert.deepEqual(s.draft, { messages: ['hi'] });
  assert.deepEqual(s.settings, { voice: { accent: 0.5 }, localAi: { 'llm-endpoint': 'http://x' } });
  // 白名单外键（chats/meta 等）不进 state
  mem.set(K('chats'), '[]');
  assert.equal('chats' in sync.collectLocalState(), false);
});

test('applyServerState：服务端 state 覆盖写回本地白名单键', () => {
  sync.applyServerState({ wordbook: { items: ['banana'] }, favorites: ['c_9'],
                          settings: { voice: { accent: 1 } } });
  assert.equal(JSON.parse(mem.get(K('wordbook'))).items[0], 'banana');
  assert.deepEqual(JSON.parse(mem.get(K('fav'))), ['c_9']);
  assert.equal(JSON.parse(mem.get(K('voice'))).accent, 1);
  // 坏值容错：非对象 settings 忽略，不抛
  sync.applyServerState({ settings: 'oops' });
  assert.equal(JSON.parse(mem.get(K('voice'))).accent, 1);
});

// ================= ② 防抖上传 / 离线队列 =================
test('flushState：POST /api/state 成功 → 记同步水位', async () => {
  fetchScript = [{ ok: true, json: { ok: true } }];
  const ok = await sync.flushState();
  assert.equal(ok, true);
  const meta = JSON.parse(mem.get(K('state-sync')));
  assert.ok(meta.updatedAt > 0);
});

test('flushState 失败 → 入 pending 队列；replayPendingState 重放清队', async () => {
  mem.set('lingoleap:pending-state', null);
  fetchScript = [{ ok: false, json: {} }];                       // 首次失败入队
  await sync.flushState();
  const q = JSON.parse(mem.get('lingoleap:pending-state'));
  assert.equal(q.length, 1);
  assert.ok(q[0].state.wordbook);                                 // 队列里是最新快照
  // online 重放：第一次仍失败（离线），第二次成功
  fetchScript = [new Error('offline'), { ok: true, json: { ok: true } }];
  await sync.replayPendingState();
  assert.equal(JSON.parse(mem.get('lingoleap:pending-state')).length, 1); // 离线条目保留
  fetchScript = [{ ok: true, json: { ok: true } }];
  const sent = await sync.replayPendingState();
  assert.equal(sent, 1);
  assert.equal(JSON.parse(mem.get('lingoleap:pending-state')).length, 0); // 清队
});

test('pending 队列上限 20 条（超限只留最新快照）', async () => {
  const q = [];
  for (let i = 0; i < 25; i++) q.push({ state: { streak: { days: i } }, updatedAt: i });
  mem.set('lingoleap:pending-state', JSON.stringify(q));
  // 全部失败（离线）→ 重放后只剩最新 20 条
  fetchScript = Array(20).fill(new Error('offline'));
  await sync.replayPendingState();
  assert.equal(JSON.parse(mem.get('lingoleap:pending-state')).length <= 20, true);
  mem.set('lingoleap:pending-state', null);
});

// ================= ③ hydrate：服务端为源判定 =================
test('hydrate：服务端更新（updatedAt 更大）→ 覆盖本地白名单键', async () => {
  mem.set(K('wordbook'), '{"items":["old"]}');
  mem.set(K('state-sync'), '{"updatedAt":100}');
  fetchScript = [{ ok: true, json: { state: { wordbook: { items: ['new'] } }, updatedAt: 200 } }];
  const act = await sync.hydrateStateFromServer();
  assert.equal(act, 'applied');
  assert.equal(JSON.parse(mem.get(K('wordbook'))).items[0], 'new');
  assert.equal(JSON.parse(mem.get(K('state-sync'))).updatedAt, 200);
});

test('hydrate：服务端空且本地非空 → 首次上传（老用户迁移）', async () => {
  mem.set('lingoleap:u_sync2:wordbook', '{"items":["x"]}');
  // 切到新用户身份：登录态改 uid
  mem.set('lingoleap:user', JSON.stringify({ id: 'u_sync2', token: 'tk' }));
  fetchScript = [{ ok: true, json: { state: null, updatedAt: null } },   // GET /api/state 空
                 { ok: true, json: { ok: true } }];                        // POST 首次上传
  const act = await sync.hydrateStateFromServer();
  assert.equal(act, 'uploaded');
  // 切回原用户，清理临时键
  mem.set('lingoleap:user', JSON.stringify({ id: 'u_sync', token: 'tk' }));
  mem.delete('lingoleap:u_sync2:wordbook');
});

test('hydrate：后端离线 → none，什么都不动', async () => {
  mem.set(K('wordbook'), '{"items":["keep"]}');
  fetchScript = [new Error('offline')];
  const act = await sync.hydrateStateFromServer();
  assert.equal(act, 'none');
  assert.equal(JSON.parse(mem.get(K('wordbook'))).items[0], 'keep');
});

// ================= ④ 历史摘要兜底（§3.24.3/F2） =================
test('history.js：仅服务端条目用 rec.preview/lastTime（不再显示「无消息内容」）', () => {
  const src = rd('js/pages/history.js');
  assert.match(src, /rec\.msgs\s*\?[\s\S]{0,200}rec\.preview/, 'preview 须有本地 msgs 优先、服务端 preview 兜底');
  assert.match(src, /rec\.lastTime\s*\?/, 'lastTime 须优先用服务端摘要');
});

test('后端 slim 记录补 preview/lastTime（routes_get._get_chats）', () => {
  const src = rd('backend/api/routes_get.py');
  assert.match(src, /s\["preview"\]/, '_get_chats 须给 slim 记录补 preview');
  assert.match(src, /s\["lastTime"\]/, '_get_chats 须给 slim 记录补 lastTime');
});