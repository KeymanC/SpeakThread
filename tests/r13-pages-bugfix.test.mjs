// tests/r13-pages-bugfix.test.mjs（2027-01-02 bug 狩猎：页面层守卫，node --test）
// ① js/pages/vocab.js 错题本统计行同步：旧版只匹配「已掌握 (\d+)」一个数，把「待巩固」
//    也按已掌握数推算（待巩固=已掌握-1）——两数不等时统计必错。修复后两个捕获组都取。
//    DOM textContent 替换难在 node 单测，用同口径纯函数复刻 + 源码静态守卫防漂移。
// ② js/pages/backend.js 日志 tab 监听器：旧版每次进页（pageHook.enter→renderBackendPage）
//    都重新 addEventListener，箭头函数新引用会线性堆积（进 N 次页 → 点一次 tab 发 N 个
//    并发 fetch，旧响应晚到覆盖新结果）。修复用一次性 _bound 标记；监听堆积属纯 DOM 行为，
//    node --test 无 DOM harness，用静态守卫防回归。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const rd = rel => readFileSync(path.join(root, rel), 'utf8');

// ---- 与 js/pages/vocab.js 修复后同口径的统计行推进纯函数复刻 ----
function bumpMistakeStats(text) {
  const m = text.match(/待巩固 (\d+) 条 · 已掌握 (\d+) 条/);
  if (!m) return text;
  return text.replace(/待巩固 \d+ 条 · 已掌握 \d+ 条/,
    `待巩固 ${Math.max(0, Number(m[1]) - 1)} 条 · 已掌握 ${Number(m[2]) + 1} 条`);
}

// ---------- ① 统计行推进：两个数各自独立 ----------
test('待巩固与已掌握独立推进（旧 bug：待巩固被算成 已掌握-1）', () => {
  // buildMistakesView 口径：待巩固 5 / 已掌握 2 → 答对掌握一条 → 待巩固 4 / 已掌握 3
  const out = bumpMistakeStats('待巩固 5 条 · 已掌握 2 条（到期的优先练）');
  assert.equal(out, '待巩固 4 条 · 已掌握 3 条（到期的优先练）');
  assert.ok(!out.includes('待巩固 1 条'), '旧 bug 形态（已掌握-1=1）不得再现');
});
test('筛选态统计带「全部错题待巩固」尾巴 → 只动前两个数', () => {
  const out = bumpMistakeStats('待巩固 3 条 · 已掌握 1 条（全部错题待巩固 10 条）');
  assert.equal(out, '待巩固 2 条 · 已掌握 2 条（全部错题待巩固 10 条）');
});
test('待巩固为 0 时不为负', () => {
  const out = bumpMistakeStats('待巩固 0 条 · 已掌握 4 条');
  assert.equal(out, '待巩固 0 条 · 已掌握 5 条');
});
test('不匹配口径的文本原样返回', () => {
  assert.equal(bumpMistakeStats(''), '');
  assert.equal(bumpMistakeStats('暂无数据'), '暂无数据');
});

// ---------- ① 静态守卫：vocab.js 源码用修复后的双捕获组口径 ----------
test('守卫：vocab.js 统计行同步取两个捕获组（防实现漂移回旧 bug）', () => {
  const src = rd('js/pages/vocab.js');
  assert.match(src, /待巩固 \(\\d\+\) 条 · 已掌握 \(\\d\+\) 条/, '匹配须同时捕获待巩固与已掌握');
  assert.match(src, /待巩固 \$\{Math\.max\(0, Number\(m\[1\]\) - 1\)\} 条 · 已掌握 \$\{Number\(m\[2\]\) \+ 1\} 条/,
    '替换须用 m[1]（待巩固）与 m[2]（已掌握）各自推进');
  assert.doesNotMatch(src, /待巩固 \$\{Number\(m\[1\]\) - 1\} 条 · 已掌握 \$\{Number\(m\[1\]\) \+ 1\}/,
    '不得再以同一个数（旧版 m[1]=已掌握）推算两个计数');
});

// ---------- ② 静态守卫：backend.js 日志 tab 监听器一次性绑定 ----------
test('守卫：backend.js 日志 tab chip 带 _bound 一次性标记（防监听器堆积）', () => {
  const src = rd('js/pages/backend.js');
  assert.match(src, /if \(b\._bound\) return;/, 'tab-chip 绑定前须检查一次性标记');
  assert.match(src, /b\._bound = true;/, '绑定后须置位标记');
  // renderBackendPage 每次进页都被 pageHook.enter 调用——绑定循环必须在守卫内
  assert.ok(src.indexOf('if (b._bound) return;') < src.indexOf("addEventListener('click'"),
    '_bound 守卫须在 addEventListener 之前');
});
test('守卫：backend.js 手动刷新/自动刷新按钮仍各自带一次性标记（原有口径不回归）', () => {
  const src = rd('js/pages/backend.js');
  assert.match(src, /btn && !btn\._bound/, '刷新按钮 _bound 守卫保持');
  assert.match(src, /chk && !chk\._bound/, '自动刷新开关 _bound 守卫保持');
});