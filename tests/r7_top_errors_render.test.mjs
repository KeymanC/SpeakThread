// tests/r7_top_errors_render.test.mjs（v0.7.14 前端守卫，node --test 跑）
// 覆盖 FEAT-R7-03 数据页「最常出错 Top3」卡片的渲染口径：
//   ① topErrors 为空数组 / 缺失字段 → 整块不渲染（html 为空串）；
//   ② 超过 3 条 → 只截前 3 条，标题数字随实际条数（Top2/Top3）；
//   ③ before/after 含 HTML 特殊字符 → esc 转义，不产生可注入标签；
//   ④ count 直接展示（×N）。
// 实现与 js/services/settings/data.js 的 FEAT-R7-03 块同口径：
//   const top = (st.topErrors || []).slice(0, 3);
//   if (top.length) html += `<div class="data-top-errors">…` + top.map(...) + `</div>`;
// 这里用与 data.js 相同的拼接逻辑复刻一份 renderTopErrors(st)，并静态守卫
// data.js 源码确实含该标记（防止实现漂移后测试仍绿）。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const rd = rel => readFileSync(path.join(root, rel), 'utf8');

// ---- 与 js/core/dom.js::esc 同口径的最小实现（node 测试不引浏览器模块） ----
function esc(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// ---- 复刻 data.js 的 FEAT-R7-03 渲染块（空 → 空串；截 3；转义） ----
function renderTopErrors(st) {
  const top = ((st || {}).topErrors || []).slice(0, 3);
  if (!top.length) return '';
  return `<div class="data-top-errors"><div class="dte-title">🔁 最常出错 Top${top.length}</div>` +
    top.map(t => `<div class="dte-row"><span class="dte-b">${esc(t.before)}</span> → ` +
      `<span class="dte-a">${esc(t.after)}</span><span class="dte-n">×${t.count}</span></div>`).join('') +
    `</div>`;
}

test('空数组 / 缺失字段 → 整块不渲染', () => {
  assert.equal(renderTopErrors({ topErrors: [] }), '');
  assert.equal(renderTopErrors({}), '');
  assert.equal(renderTopErrors(undefined), '');
});

test('3 条截断与标题数字：5 条只留前 3，标题 Top3', () => {
  const st = { topErrors: [
    { before: 'a1', after: 'b1', count: 5 },
    { before: 'a2', after: 'b2', count: 3 },
    { before: 'a3', after: 'b3', count: 2 },
    { before: 'a4', after: 'b4', count: 1 },
    { before: 'a5', after: 'b5', count: 1 },
  ] };
  const html = renderTopErrors(st);
  assert.ok(html.includes('最常出错 Top3'));
  assert.ok(html.includes('×5'));
  assert.ok(!html.includes('a4'));
  assert.ok(!html.includes('a5'));
  // 2 条时标题 Top2
  assert.ok(renderTopErrors({ topErrors: st.topErrors.slice(0, 2) }).includes('最常出错 Top2'));
});

test('HTML 特殊字符转义（防注入）', () => {
  const st = { topErrors: [{ before: '<script>alert(1)</script>', after: '"quoted" & \'ok\'', count: 1 }] };
  const html = renderTopErrors(st);
  assert.ok(!html.includes('<script>'));
  assert.ok(html.includes('&lt;script&gt;'));
  assert.ok(html.includes('&amp;'));
  assert.ok(html.includes('&#39;'));
});

test('count 展示与结构标记', () => {
  const html = renderTopErrors({ topErrors: [{ before: 'need help', after: 'need to help', count: 12 }] });
  assert.ok(html.includes('data-top-errors'));
  assert.ok(html.includes('dte-b'));
  assert.ok(html.includes('dte-a'));
  assert.ok(html.includes('×12'));
});

test('静态守卫：data.js 源码确实含 FEAT-R7-03 渲染块（防实现漂移）', () => {
  const src = rd('js/services/settings/data.js');
  assert.ok(src.includes('FEAT-R7-03'));
  assert.ok(src.includes('topErrors'));
  assert.ok(src.includes('最常出错'));
  assert.ok(src.includes('slice(0, 3)'));
});
