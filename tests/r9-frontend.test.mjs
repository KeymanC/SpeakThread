// tests/r9-frontend.test.mjs（v0.7.16 前端守卫，FIX-R9-WP4/WP6）
// ① 查词来源标签：offline_dict → 「离线词典」；LLM 兜底失败文案改为可行动的引导
// ② 后端接入：routes_post 走 dict_store（带 DICT_STORE_ENABLED 回滚开关）
// ③ 查词卡片布局（WP6）：.dict-pop 宽度上限 + 动作区两列栅格
// ④ 版本号 0.7.16 单一来源在位
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const rd = rel => readFileSync(path.join(root, rel), 'utf8');

test('查词来源标签含 offline_dict（离线词典）', () => {
  const dict = rd('js/pages/chat/dict.js');
  assert.match(dict, /offline_dict:\s*'离线词典'/, 'dictSourceLabel 须映射 offline_dict → 离线词典');
});

test('unverified 失败文案改为可行动引导（保留再试/收藏）', () => {
  const dict = rd('js/pages/chat/dict.js');
  assert.match(dict, /再试一次/, '须保留再试一次引导');
  assert.match(dict, /收藏/, '须保留收藏到生词本引导');
  assert.doesNotMatch(dict, /本地模型给出的释义没通过校验/, '旧技术化文案须移除');
});

test('后端 define 走 dict_store 且带回滚开关', () => {
  const post = rd('backend/api/routes_post.py');
  assert.match(post, /from dict_store import/, '须接入 backend/dict_store.py');
  assert.match(post, /_DICT_STORE_ENABLED/, '须有回滚开关（文档 §6.3）');
  assert.match(post, /"source":\s*"offline_dict"/, '命中须报 source=offline_dict');
});

test('查词卡片宽度上限与动作区栅格（WP6）', () => {
  const css = rd('css/components.css');
  const pop = css.slice(css.indexOf('.dict-pop {'), css.indexOf('.dict-pop') + 1200);
  assert.match(pop, /min\(340px/, '.dict-pop 宽度须收敛到 min(340px, …)');
  assert.match(pop, /grid-template-columns/, '动作区须为两列栅格');
});

test('版本号单一来源（升版时同步 version.py 与 index.html chip）', () => {
  const ver = rd('backend/version.py');
  const m = ver.match(/APP_VERSION = "(0\.\d+\.\d+)"/);
  assert.ok(m, 'version.py 须定义 APP_VERSION');
  const html = rd('index.html');
  assert.ok(html.includes('v' + m[1]), `index.html 版本 chip 须与 APP_VERSION 一致（当前 ${m[1]}）`);
});