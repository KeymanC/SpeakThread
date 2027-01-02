// tests/r12-pages-bugfix.test.mjs（R12 bug 狩猎前端守卫，node --test）
// ① js/pages/chat/fixbook.js 新增纯函数 dedupeByWord（session.js 按词去重的正确实现）
// ② 静态守卫（纯 DOM/异步竞态难单测，用源码口径守卫防回归）：
//    - session.js 必须 import nowTime（原缺失 → flushDraft 恒 ReferenceError，草稿保存全程失效）
//    - session.js 按词去重走 dedupeByWord（原 dedupeFixes(map,…) 签名不符恒返回 []，规则纠错丢失）
//    - courses.js 小测 courseId 口径与 courseKeyOf 统一（无 id 课程退回下标，不再恒空串）
//    - courses.js「最近一次」徽章回填带 openCourseKey 竞态守卫
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const rd = rel => readFileSync(path.join(root, rel), 'utf8');
// Windows 盘符路径必须转成 file:// URL 才能被 ESM import
const fb = await import(pathToFileURL(path.join(root, 'js', 'pages', 'chat', 'fixbook.js')).href);

// ---------- ① dedupeByWord 纯函数单测 ----------
test('dedupeByWord：同词只保留最新一条（后出现的替换先出现的）', () => {
  const map = new Map();
  const items = [
    { before: 'I goes home.', after: 'I go home.', why: '三单' },
    { before: 'She go to work.', after: 'She goes to work.', why: '三单' },
    { before: 'I go to school.', after: 'I go straight to school.', why: '用词' }, // 与第 1 条同首词 I
  ];
  const kept = fb.dedupeByWord(map, items, 50);
  assert.equal(kept.length, 2, 'I 出现两次 → 只留最新一条');
  assert.equal(kept[0].after, 'I go straight to school.', '同词保留最新（替换而非追加）');
  assert.equal(kept[1].before, 'She go to work.');
  assert.equal(map.get('i'), items[2], '账本 map 记录每词最新条目');
  assert.equal(map.get('she'), items[1]);
});

test('dedupeByWord：空/脏数据兜底 + limit 封顶（超出丢最旧）', () => {
  const map = new Map();
  assert.deepEqual(fb.dedupeByWord(map, null, 50), []);
  assert.deepEqual(fb.dedupeByWord(map, [null, { before: '', after: '' }, undefined], 50).filter(Boolean).length, 1,
    'null/undefined 条目跳过；空 before 视为同词（首词空串）只留一条');
  const many = Array.from({ length: 60 }, (_, i) => ({ before: `word${i} x`, after: `word${i} y` }));
  const kept = fb.dedupeByWord(new Map(), many, 50);
  assert.equal(kept.length, 50, 'limit=50 封顶');
  assert.equal(kept[0].before, 'word10 x', '丢最旧（word0..9 被挤掉）');
});

test('dedupeByWord：dedupeFixes 原口径不受影响（history.js 归档仍用数组版）', () => {
  const list = [{ before: 'a b', after: 'a c' }, { before: 'a b', after: 'a d' }];
  const out = fb.dedupeFixes(list);
  assert.equal(out.length, 2, 'dedupeFixes 按 (before,after) 去重，非同词替换');
});

// ---------- ② 静态守卫 ----------
test('守卫：session.js 必须 import nowTime（草稿保存曾全程失效）', () => {
  const session = rd('js/pages/chat/session.js');
  // collectDraftMessages 里用了 nowTime()，import 行必须包含它，否则 ReferenceError 被 try 吞掉
  assert.match(session, /import \{[^}]*\bnowTime\b[^}]*\} from '\.\.\/\.\.\/core\/dom\.js'/,
    'session.js 的 dom.js import 须含 nowTime');
  assert.match(session, /nowTime\(\)/, 'collectDraftMessages 仍使用 nowTime');
});

test('守卫：session.js 按词去重走 dedupeByWord（原 dedupeFixes(map,…) 恒返回空）', () => {
  const session = rd('js/pages/chat/session.js');
  assert.match(session, /dedupeByWord\(sessionFixDedup,\s*list,\s*50\)/,
    'pushSessionFixes 须用 dedupeByWord(map, items, limit)');
  assert.doesNotMatch(session, /dedupeFixes\(sessionFixDedup/, '不得再以数组版签名调用 dedupeFixes');
});

test('守卫：courses.js 小测 courseId 口径统一（无 id 课程退回下标，结课证据可引用）', () => {
  const courses = rd('js/pages/courses.js');
  assert.match(courses, /course\.id != null \? String\(course\.id\) : String\(course\.idx\)/,
    'renderLessonQuiz 的 courseId 须与 courseKeyOf/syncFinishGate 同口径');
  assert.doesNotMatch(courses, /course\.id != null \? String\(course\.id\) : ''/,
    '不得再退回空串（无 id 课程小测永不提交）');
});

test('守卫：courses.js「最近一次」徽章回填带竞态守卫（换课不得错挂旧数据）', () => {
  const courses = rd('js/pages/courses.js');
  assert.match(courses, /if \(openCourseKey !== cid\) return;/,
    'fillLessonRecapBadges 异步回填前须校验抽屉仍是同一门课');
});
