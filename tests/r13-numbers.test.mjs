// SpeakThread tests — v0.7.25（低分项提升方案 §3.25：N1 数字读法专项 / N4 诊断面板 / N5 语境句入生词本）
// 前端契约回归：页面接线、快捷键、进度上报口径、生词本语境句、诊断面板数据源。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const rd = p => readFileSync(resolve(root, p), 'utf8');

// ---------------- N1：数字读法专项页 ----------------
test('N1：numbers.js 导出专属快捷键与页面钩子', () => {
  const src = rd('js/pages/numbers.js');
  assert.match(src, /export function numbersKeyAction/, '须导出 numbersKeyAction（R 重播 / N 换一题）');
  assert.match(src, /export const pageHook/, '须导出 pageHook（随 main.js 钩子表分发）');
});

test('N1：main.js 钩子表登记 numbers 页', () => {
  const src = rd('js/main.js');
  assert.match(src, /numbers: numbersPageHook/, 'PAGE_HOOKS 须含 numbers 条目');
});

test('N1：shortcuts.js 接线数字页专属键', () => {
  const src = rd('js/core/shortcuts.js');
  assert.match(src, /activePage\(\) === 'numbers' && numbersKeyAction/, '数字页须优先处理专属键');
});

test('N1：掌握度走 num- 前缀 + listen 链路，secs 与 mins 同源', () => {
  const src = rd('js/pages/numbers.js');
  assert.match(src, /'num-' \+ cur\.id/, 'listen_best id 须带 num- 前缀（与听读句隔离）');
  assert.match(src, /reportProgress\('listen', \{/, '掌握度须走 listen 上报链路');
  assert.match(src, /secs = \+\(\(Math\.max\(1000, Date\.now\(\) - pickT0\) \/ 1000\)/, 'secs 须由同一计时起点折算');
  assert.match(src, /mins: \+\(secs \/ 60/, 'mins 与 secs 同源（同 t0 折算）');
  assert.match(src, /listen_cat: '数字专项'/, '周报分类须标「数字专项」');
});

test('N1：题库走 /data/numbers.json，加载失败可重试', () => {
  const src = rd('js/pages/numbers.js');
  assert.match(src, /fetch\('\/data\/numbers\.json'/, '题库须从公开数据文件加载');
  assert.match(src, /loadPromise = null; \/\/ 失败允许下次进页重试/, '加载失败须允许重试');
  assert.match(src, /btnRetry/, '须有重试按钮接线');
});

test('N1：index.html 有导航项与页面容器', () => {
  const html = rd('index.html');
  assert.match(html, /data-page="numbers"/, '侧栏须有数字读法导航项');
  assert.match(html, /id="page-numbers"/, '须有数字页 section 容器');
  assert.match(html, /id="btn-num-bigplay"/, '空态期须有大播放按钮（同听读页口径）');
});

// ---------------- N4：诊断面板 ----------------
test('N4：设置页接线诊断 Tab（随 Tab 自动拉取）', () => {
  const src = rd('js/pages/settings.js');
  assert.match(src, /pane === 'diag'/, 'onSettingsTab 须处理 diag 面板');
  assert.match(src, /renderDiag\(\)/, 'diag 面板须调用 renderDiag');
  const html = rd('index.html');
  assert.match(html, /data-pane="diag"/, 'index.html 须有诊断 Tab 与面板容器');
});

test('N4：diag.js 拉 /api/health 的 metrics 计数块', () => {
  const src = rd('js/services/settings/diag.js');
  assert.match(src, /export function renderDiag/, '须导出 renderDiag');
  assert.match(src, /fetch\('\/api\/health'/, '须拉取 /api/health');
  assert.match(src, /metrics/, '须读取 metrics 计数块');
});

test('N4：后端 metrics 带 report_tips / dict_sentenceSense（与前端契约对齐）', () => {
  const rg = rd('backend/api/routes_get.py');
  assert.match(rg, /"report_tips"/, '/api/health metrics 须带复盘降级计数块');
  assert.match(rg, /"dict_sentenceSense"/, '/api/health metrics 须带语境选义计数块');
  const rp = rd('backend/api/routes_post.py');
  assert.match(rp, /def _note_report_tips_outcome/, '复盘降级须入计数');
  assert.match(rp, /def _note_dict_sense_outcome/, '语境选义来源须入计数');
});

// ---------------- N5：语境句入生词本 ----------------
test('N5：查词收藏/查不到都把语境句存进词条', () => {
  const src = rd('js/pages/chat/dict.js');
  const hits = [...src.matchAll(/contextSentence/g)];
  assert.ok(hits.length >= 3, `dict.js 须 ≥3 处 contextSentence（收藏/查不到两条链路 + 截断口径，实际 ${hits.length}）`);
});

test('N5：生词本渲染语境句行 + 独立朗读按钮（播整句不是单词）', () => {
  const src = rd('js/pages/wordbook.js');
  assert.match(src, /wb-context/, '须渲染语境句行');
  assert.match(src, /data-ctx=.*esc\(i\.contextSentence\)/, '朗读按钮须带语境句');
  assert.match(src, /ttsSpeak\(b\.dataset\.ctx\)/, '语境句按钮须播整句');
  assert.match(src, /items\[idx2\]\.contextSentence = ctx/, '已有词条缺语境句时须补上');
});

// ---------------- 静态托管白名单（与后端契约对齐） ----------------
test('N1：numbers.json 在静态托管白名单内', () => {
  const src = rd('backend/handler.py');
  assert.match(src, /"numbers\.json"/, 'STATIC_DATA_PUBLIC 须放行 data/numbers.json');
});
