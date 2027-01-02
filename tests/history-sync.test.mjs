// R11-WP4（评审 R11-P1-03）：历史会话合并逻辑（纯函数，Node 原生 test，无 DOM 依赖）
import test from 'node:test';
import assert from 'node:assert/strict';
import { migrateLocalChats, mergeHistories, upsertLocalChat, LOCAL_SCHEMA_V } from '../js/pages/historyModel.js';

test('legacy scene-keyed local chats migrate to v2 without data loss', () => {
  const v2 = migrateLocalChats({ '☕ 咖啡馆': [{ role: 'user', text: 'hi' }], '机场值机': [] });
  assert.equal(v2.v, LOCAL_SCHEMA_V);
  assert.equal(Object.keys(v2.chats).length, 2);
  assert.equal(v2.chats[Object.keys(v2.chats)[0]].msgs.length, 1);
  assert.ok(Object.keys(v2.chats).every(id => id.startsWith('local_')));
  // 幂等
  assert.deepEqual(migrateLocalChats(v2), v2);
});

test('server list is the source of truth when local cache is empty', () => {
  const server = [
    { id: 's_1', scene: '咖啡馆', startedAt: 100, endedAt: 300 },
    { id: 's_2', scene: '机场值机', startedAt: 200, endedAt: 250 },
  ];
  const rows = mergeHistories(migrateLocalChats(null), server);
  assert.deepEqual(rows.map(r => r.id), ['s_1', 's_2']);
  assert.equal(rows[0].source, 'server');
  assert.equal(rows[0].msgs, null);            // 懒加载
});

test('same scene, two sessions: both are kept and neither overwrites the other', () => {
  let v2 = migrateLocalChats(null);
  v2 = upsertLocalChat(v2, { id: 's_100', scene: '咖啡馆', msgs: [1, 2], updatedAt: 100 });
  v2 = upsertLocalChat(v2, { id: 's_200', scene: '咖啡馆', msgs: [3], updatedAt: 200 });
  const rows = mergeHistories(v2, []);
  assert.equal(rows.length, 2);
  assert.deepEqual(rows.map(r => r.id), ['s_200', 's_100']);   // 新的在前
});

test('local body wins over server slim record for the same id; server-only ids still listed', () => {
  const v2 = { v: 2, chats: { s_1: { id: 's_1', scene: '咖啡馆', updatedAt: 300, msgs: [{ text: 'local' }] } } };
  const server = [
    { id: 's_1', scene: '咖啡馆', startedAt: 100, endedAt: 300 },
    { id: 's_2', scene: '机场值机', startedAt: 200, endedAt: 250 },
  ];
  const rows = mergeHistories(v2, server);
  assert.equal(rows.length, 2);
  const s1 = rows.find(r => r.id === 's_1');
  assert.equal(s1.source, 'both');
  assert.deepEqual(s1.msgs, [{ text: 'local' }]);
  const s2 = rows.find(r => r.id === 's_2');
  assert.equal(s2.msgs, null);
});

test('empty local + empty server => empty array (empty state condition)', () => {
  assert.deepEqual(mergeHistories(migrateLocalChats(null), []), []);
});
