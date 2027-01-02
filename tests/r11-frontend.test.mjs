// SpeakThread tests — R11（v0.7.19）前端契约回归：复盘 tips 三态（WP7 / 评审 R11-P2-02）。
// 文档 8.2.5 口径：
//   !isTpl                → "💡 AI 建议（仅供参考）"，无重试按钮
//   isTpl && !degraded    → "💡 复习要点（来自本次纠错 · 模板生成）"，无重试按钮
//   isTpl && degraded     → "💡 复习要点（模板兜底 · 本次 AI 总结未成功，可点重试）"，有重试按钮
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { reportTipsView } from '../js/pages/historyModel.js';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const rd = p => readFileSync(resolve(root, p), 'utf8');

test('R11-WP7：llm 来源 → AI 建议标题，无重试', () => {
  const v = reportTipsView({ tipsSource: 'llm', degraded: false });
  assert.equal(v.head, '💡 AI 建议（仅供参考）');
  assert.equal(v.showRetry, false);
});

test('R11-WP7：template 未降级 → 模板生成标题，无重试', () => {
  const v = reportTipsView({ tipsSource: 'template', degraded: false });
  assert.equal(v.head, '💡 复习要点（来自本次纠错 · 模板生成）');
  assert.equal(v.showRetry, false);
});

test('R11-WP7：template + degraded → 模板兜底标题，显示重试', () => {
  const v = reportTipsView({ tipsSource: 'template', degraded: true });
  assert.equal(v.head, '💡 复习要点（模板兜底 · 本次 AI 总结未成功，可点重试）');
  assert.equal(v.showRetry, true);
});

test('R11-WP7：降级但 source 非 template（异常形态）→ 不显示重试（仅 isTpl&&degraded）', () => {
  const v = reportTipsView({ tipsSource: 'none', degraded: true });
  assert.equal(v.showRetry, false);
});

test('R11-WP7：空/缺失 report 字段不崩溃', () => {
  const v = reportTipsView(undefined);
  assert.equal(v.head, '💡 AI 建议（仅供参考）');
  assert.equal(v.showRetry, false);
});

test('R11-WP7：history.js 复盘走 force:true 重试 + 弹窗挂接 report-retry-btn', () => {
  const src = rd('js/pages/history.js');
  assert.match(src, /force: true/, '重试须带 force:true 重调后端');
  assert.match(src, /report-retry-btn/, '弹窗须挂接重试按钮');
  assert.match(src, /reportTipsView/, '三态判定须复用 historyModel.reportTipsView 纯函数');
});

// ---------- v0.7.20（审计 F1/F3）：切换弹窗新建用户 + 共用创建链路 + 词典缓存 ----------
test('v0.7.20：切换用户弹窗含「＋ 新建用户」入口（#switch-user-create）', () => {
  const src = rd('js/pages/home.js');
  assert.match(src, /switch-user-create/, '弹窗须含新建用户区块');
  assert.match(src, /switch-user-create-btn/, '须挂接新建按钮');
  assert.match(src, /createUserAndLogin/, '新建须走共用 createUserAndLogin 链路');
});

test('v0.7.20：auth.js 导出 createUserAndLogin（POST /api/users + saveAuth，错误透传）', () => {
  const src = rd('js/core/auth.js');
  assert.match(src, /export async function createUserAndLogin/, '须导出共用创建函数');
  assert.match(src, /\/api\/users/, '须调后端创建接口');
  assert.match(src, /saveAuth/, '须写登录态');
  assert.match(src, /d\.error/, '后端 error 须透传（如「用户已存在」）');
});

test('v0.7.20：设置页新建用户走共用链路（不再自行 POST 创建）', () => {
  const src = rd('js/services/settings/data.js');
  assert.match(src, /createUserAndLogin/, '设置页须复用 createUserAndLogin');
  assert.doesNotMatch(src, /method: 'POST'.*\/api\/users|\/api\/users'[\s\S]{0,80}method: 'POST'/,
    '设置页不得再自行 POST /api/users（防两份创建逻辑漂移；GET 列表读取不算）');
});

test('v0.7.20：查词缓存版本升到 r11-v2 + 词典/词库音标标注「词典音标」', () => {
  const src = rd('js/pages/chat/dict.js');
  assert.match(src, /DICT_CACHE_VERSION = 'r11-v2'/, '缓存版本须为 r11-v2');
  assert.match(src, /dict-ph-label/, '非 AI 来源音标须标注「词典音标」小字');
  const css = rd('css/components.css');
  assert.match(css, /dict-ph-label/, '标注样式须进 components.css');
});