// NEW-07 前端门禁：tokenizeWords 正则契约（FIX-21）
// 直接从 js/pages/chat/dict.js 源码提取正则字面量（不复制实现；
// node 直接 import 不可行——vocab.js ↔ dict.js 循环依赖），验证重音/撇号/连字符成词。
// 运行：node --test tests/tokenize.test.mjs   （或 tools/smoke_release.ps1 一键）

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const src = readFileSync(path.join(root, 'js', 'pages', 'chat', 'dict.js'), 'utf8');

const fn = src.slice(src.indexOf('export function tokenizeWords'),
                     src.indexOf('// 不规则动词表'));
const m = fn.match(/const re = \/([^\n]+?)\/g;/);
assert.ok(m, 'dict.js 里找不到 tokenizeWords 的正则字面量');

// 与 JS 实现等价的取词：匹配 + 尾部撇号/连字符剥离
function tokens(raw) {
  const re = new RegExp(m[1], 'gu');
  const out = [];
  let t;
  while ((t = re.exec(raw))) {
    let w = t[0];
    const tail = w.match(/['\u2019-]+$/);
    if (tail) w = w.slice(0, w.length - tail[0].length);
    if (w) out.push(w);
  }
  return out;
}

test('重音字符不再被截断（café / naïve / résumé）', () => {
  assert.deepEqual(tokens('Welcome to my café.'), ['Welcome', 'to', 'my', 'café']);
  assert.deepEqual(tokens('She is naïve about résumé.'), ['She', 'is', 'naïve', 'about', 'résumé']);
});

test('内部撇号成词保留、内部连字符保留', () => {
  assert.deepEqual(tokens("don't stop"), ["don't", 'stop']);
  assert.deepEqual(tokens("l'esprit"), ["l'esprit"]);
  assert.deepEqual(tokens('a co-op deal'), ['a', 'co-op', 'deal']);
});

test('×/÷ 不作为词字符', () => {
  assert.deepEqual(tokens('café×tea÷ juice'), ['café', 'tea', 'juice']);
});
