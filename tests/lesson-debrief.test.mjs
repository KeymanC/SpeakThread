// tests/lesson-debrief.test.mjs（新，FEAT-01 Lesson Debrief）
// lessonDebrief.js 依赖 core/dom.js + core/api.js（浏览器侧），单测走 vm：
// 剥掉 import 行与 export 前缀直接求值，只测纯函数（buildLessonRun/noteLessonScore/shortDate），
// DOM/网络函数（showLessonDebrief/saveLessonRun/fetch*）不在此覆盖（浏览器回归另测）。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const src = readFileSync(path.join(root, 'js', 'pages', 'chat', 'lessonDebrief.js'), 'utf8')
  .replace(/^import .*$/gm, '')          // 单测环境没有浏览器模块解析——import 行剥掉
  .replace(/^export\s+/gm, '');
const ctx = { console };                 // 标准内建（String/Number/Math/Date/Map）由 vm 自带
vm.createContext(ctx);
vm.runInContext(src + '\n;this.__m={buildLessonRun,noteLessonScore,clearScoreTrack,shortDate};', ctx);
const M = ctx.__m;

const course = { id: 'coffee_shop', idx: 3, title: 'At the Coffee Shop',
  lessons: [{ idx: 0, title: '基础点单', sentences: ['Could I have a latte, please?'] },
            { idx: 1, title: '进阶点单', sentences: ['I would like an oat milk latte.'] }] };
const lesson0 = course.lessons[0];

const fixedNow = new Date(2026, 11, 30, 12, 1, 2); // 本地时间固定值，便于断言 ISO 段

test('buildLessonRun：payload 形态与后端 /api/lesson-runs 契约对齐', () => {
  // vm 跨 realm 对象与 assert.deepStrictEqual 的原型比较不兼容，序列化回本 realm 再断言
  const run = JSON.parse(JSON.stringify(M.buildLessonRun(course, lesson0, {
    stats: { realReplies: 4 },
    startedMs: fixedNow.getTime() - 8 * 60000,
    fixes: [{ before: 'goed', after: 'went', why: '过去式' }, { before: '', after: '' }], // 空条目应被过滤
    newWords: ['barista', 'oat milk'],
    now: fixedNow,
  })));
  assert.match(run.id, /^lr_\d{8}_\d{6}_[a-z0-9]{2,6}$/);   // 后端 id 白名单 [A-Za-z0-9_-]{1,64}
  assert.equal(run.courseId, 'coffee_shop');
  assert.equal(run.courseTitle, 'At the Coffee Shop');
  assert.equal(run.lessonIdx, 0);
  assert.equal(run.lessonTitle, '基础点单');
  assert.equal(run.realRounds, 4);
  assert.equal(run.durationMins, 8);
  assert.deepEqual(run.mistakes, [{ orig: 'goed', fix: 'went', why: '过去式' }]); // 空 fix 条目过滤
  assert.deepEqual(run.newWords, ['barista', 'oat milk']);
  assert.equal(run.nextLessonIdx, 1);                        // 有下一课
  // ISO 形态：后端 _ISO_RE = \d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?([+-]\d{2}:?\d{2}|Z)?
  assert.match(run.startedAt, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$/);
  assert.match(run.endedAt, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$/);
});

test('buildLessonRun：最后一课 nextLessonIdx=null；course 无 id 时退回下标', () => {
  const last = M.buildLessonRun(course, course.lessons[1], { stats: {}, now: fixedNow });
  assert.equal(last.nextLessonIdx, null);
  const noId = M.buildLessonRun({ idx: 7, title: 'X', lessons: [{ idx: 0, title: 'a', sentences: [] }] }, { idx: 0, title: 'a', sentences: [] }, { stats: {}, now: fixedNow });
  assert.equal(noId.courseId, '7');
});

test('noteLessonScore：尝试数累计、最佳分取最大、大小写/标点归一', () => {
  M.clearScoreTrack();
  M.noteLessonScore('Could I have a latte, please?', { score: 70, advisory: true });
  M.noteLessonScore("could i have a latte please", { score: 92 });   // 归一化同句
  const run = M.buildLessonRun(course, lesson0, { stats: { realReplies: 1 }, now: fixedNow });
  const t = run.targets[0];
  assert.equal(t.attempts, 2);
  assert.equal(t.bestScore, 92);
  assert.equal(t.advisory, false); // 最后一次非 advisory → 取最近口径
});

test('未跟读的目标句：attempts=0，targets 仍列出（卡片显示「未跟读打分」）', () => {
  M.clearScoreTrack();
  const run = M.buildLessonRun(course, lesson0, { stats: { realReplies: 1 }, now: fixedNow });
  assert.equal(run.targets.length, 1);
  assert.equal(run.targets[0].attempts, 0);
  assert.equal(run.targets[0].bestScore, null);
});

test('shortDate：ISO → 12-30 口径；非法输入 → 空串', () => {
  assert.equal(M.shortDate('2026-12-30T12:01:02+08:00'), '12-30');
  assert.equal(M.shortDate('2026-12-30 09:00'), '12-30');
  assert.equal(M.shortDate('乱写'), '');
  assert.equal(M.shortDate(null), '');
});