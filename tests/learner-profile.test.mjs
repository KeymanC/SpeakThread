// tests/learner-profile.test.mjs（新，FEAT-02 个人弱点画像与「今日重点 2.0」）
// learnerProfile.js 的 renderFocus 依赖 document/localStorage（浏览器侧），单测走 vm：
// 剥掉 import 行与 export 前缀，注入假 document/localStorage/esc，测渲染口径——
// 空状态引导文案、卡片 HTML 形态（标签/依据/分钟/按钮）、当日打卡置灰打勾。
// 网络函数（fetchWeaknessProfile/reportDrillDone/refreshFocus）不在此覆盖（后端契约另测）。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const src = readFileSync(path.join(root, 'js', 'services', 'learnerProfile.js'), 'utf8')
  .replace(/^import .*$/gm, '')
  .replace(/^export\s+/gm, '');

function makeEnv() {
  const store = {};
  const els = {};
  const mkEl = id => ({ id, hidden: true, innerHTML: '', querySelectorAll: () => [] });
  const ctx = {
    console,
    esc: s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
    toast: () => {},
    localStorage: { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } },
    document: { getElementById: id => (els[id] ||= mkEl(id)) },
  };
  vm.createContext(ctx);
  vm.runInContext(src + '\n;this.__m={renderFocus,loadDoneTags,saveDoneTag};', ctx);
  return { ctx, els, store, M: ctx.__m };
}

const profile = {
  updatedAt: '2026-12-30T12:00:00+08:00',
  hasSignals: true,
  items: [
    { id: 'past_tense', label: '一般过去时', score: 3.2, reason: '最近 14 天出现 4 次一般过去时类错误（goed → went）',
      task: { title: '5 分钟重练过去式', minutes: 5, action: { kind: 'mistake_review', params: { tag: 'past_tense' } }, cta: '#vocab' } },
    { id: 'vocab_lapse', label: '词汇遗忘', score: 2.1, reason: '最近 14 天内有 6 个词遗忘或到期未复习',
      task: { title: '5 分钟复习到期单词', minutes: 5, action: { kind: 'review_due', params: {} }, cta: '#vocab' } },
  ],
};

test('空状态：无信号（新用户）显示引导文案，不出现弱点卡', () => {
  const { els, M } = makeEnv();
  M.renderFocus({ updatedAt: 'x', hasSignals: false, items: [] });
  assert.equal(els['focus-card'].hidden, false);
  assert.match(els['focus-items'].innerHTML, /先聊 3 轮/);
  assert.doesNotMatch(els['focus-items'].innerHTML, /focus-item-head/);
  M.renderFocus(null); // 请求失败也走空状态（卡片不炸）
  assert.match(els['focus-items'].innerHTML, /先聊 3 轮/);
});

test('有信号：每类一张卡——标签+依据+预计分钟+开始按钮（深链 cta）', () => {
  const { els, M } = makeEnv();
  M.renderFocus(profile);
  const html = els['focus-items'].innerHTML;
  assert.match(html, /一般过去时/);
  assert.match(html, /最近 14 天出现 4 次/);
  assert.match(html, /约 5 分钟/);
  assert.match(html, /data-cta="vocab"/);        // 口径：dataset 存去掉 # 前缀的页面名
  // R8 WP2（评审 P1-02 / AC-WP2-05）：未练习不能打卡——不再有手动「完成打卡」按钮，
  // 完成态由真实演练上报 drill_done 成功后 markFocusDone 自动点亮
  assert.doesNotMatch(html, /focus-done-btn/);
  assert.doesNotMatch(html, /完成打卡/);
  assert.doesNotMatch(html, /明天会更新权重/);
});

test('当日已打卡：置灰打勾 + 「明天会更新权重」，不再显示打卡按钮', () => {
  const { els, store, M } = makeEnv();
  const p = n => String(n).padStart(2, '0');
  const d = new Date();
  store['lingoleap:focus-done'] = JSON.stringify({ date: `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`, tags: ['past_tense'] });
  M.renderFocus(profile);
  const html = els['focus-items'].innerHTML;
  assert.equal((html.match(/class="focus-item done"/g) || []).length, 1); // 只有 past_tense 置灰
  assert.match(html, /已完成 · 明天会更新权重/);
  assert.doesNotMatch(html, /focus-done-btn[^]*已打卡/);
  assert.equal(M.loadDoneTags().includes('vocab_lapse'), false);
});

test('打卡写入：saveDoneTag 当日幂等，跨天自动清空', () => {
  const { store, M } = makeEnv();
  M.saveDoneTag('past_tense');
  M.saveDoneTag('past_tense'); // 幂等：不重复
  assert.deepEqual(JSON.parse(JSON.stringify(JSON.parse(store['lingoleap:focus-done']).tags)), ['past_tense']); // vm 跨 realm 需序列化
  // 模拟「昨天」的记录 → 今天读取应为空
  const d = new Date(); d.setDate(d.getDate() - 1);
  const p = n => String(n).padStart(2, '0');
  store['lingoleap:focus-done'] = JSON.stringify({ date: `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`, tags: ['past_tense'] });
  assert.deepEqual(JSON.parse(JSON.stringify(M.loadDoneTags())), []);
});

test('XSS 口径：label/reason/cta 经 esc 转义后才进 HTML', () => {
  const { els, M } = makeEnv();
  M.renderFocus({ hasSignals: true, items: [{ id: 'x', label: '<script>alert(1)</script>', score: 1, reason: 'a"b&c', task: { title: 't', minutes: 3, cta: '#vocab', action: { kind: 'review_due' } } }] });
  const html = els['focus-items'].innerHTML;
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;/);
});