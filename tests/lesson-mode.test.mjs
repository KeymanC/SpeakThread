// tests/lesson-mode.test.mjs（新，FIX-R2-01）
// lessonMode.js 零依赖，用 vm 直接跑（去 export 前缀），验证单课完成态可消费。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const src = readFileSync(path.join(root, 'js', 'services', 'lessonMode.js'), 'utf8').replace(/^export\s+/gm, '');
const ctx = { console, Date };
vm.createContext(ctx);
vm.runInContext(src + '\n;this.__m={enterLesson,completeLesson,exitLesson,isLessonActive,isLessonCompleted,isLessonEngaged,lessonModeHooks};', ctx);
const M = ctx.__m;
const course = { idx: 0, title: 'T', lessons: [{ idx: 0, title: 'L1' }, { idx: 1, title: 'L2' }] };

test('单课完成：phase=lesson_completed，active=false 但 engaged=true，有通知、不退出', () => {
  const notes = []; let exits = 0;
  M.lessonModeHooks({ courseAt: () => course, notify: m => notes.push(m), exit: () => exits++, renderPage() {}, showDetail() {} });
  assert.equal(M.enterLesson(course, course.lessons[0]), true);
  assert.equal(M.completeLesson(0, 0, { 0: 1 }), false);
  assert.equal(M.isLessonActive(), false);
  assert.equal(M.isLessonCompleted(), true);
  assert.equal(M.isLessonEngaged(), true);
  assert.equal(exits, 0);
  assert.match(notes.join(), /本课已完成/);
});

test('整课完成：exit 回调被调，phase 回 idle', () => {
  let exits = 0;
  M.lessonModeHooks({ courseAt: () => course, notify() {}, exit: () => exits++, renderPage() {}, showDetail() {} });
  M.enterLesson(course, course.lessons[1]);
  assert.equal(M.completeLesson(0, 1, { 0: 1, 1: 1 }), true);
  assert.equal(exits, 1);
  assert.equal(M.isLessonEngaged(), false);
});

test('exitLesson 把完成态清回 idle', () => {
  M.lessonModeHooks({ courseAt: () => course, notify() {}, exit() {}, renderPage() {}, showDetail() {} });
  M.enterLesson(course, course.lessons[0]);
  M.completeLesson(0, 0, { 0: 1 });
  M.exitLesson('manual');
  assert.equal(M.isLessonEngaged(), false);
  assert.equal(M.isLessonActive(), false);
});