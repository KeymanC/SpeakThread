// tests/r6-fixbook.test.mjs（v0.7.13 前端守卫，node --test）
// ① js/pages/chat/fixbook.js 纯函数：foldWord / guessCatFromFix / recordAcceptedFix /
//    summarizeSession / lemmaCandidates / pickNextSentence / buildMistakesView（FEAT-R6-03/04）
// ② 静态守卫：灰徽章降噪（unverified 不画徽章）/ 复核文案 / 查词 👎 / 版本号
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const rd = rel => readFileSync(path.join(root, rel), 'utf8');
// Windows 盘符路径必须转成 file:// URL 才能被 ESM import
const fb = await import(pathToFileURL(path.join(root, 'js', 'pages', 'chat', 'fixbook.js')).href);

test('foldWord：去重音 + 小写（与后端 _fold_word 同口径）', () => {
  assert.equal(fb.foldWord('Café'), 'cafe');
  assert.equal(fb.foldWord('CAFE'), 'cafe');
  assert.equal(fb.foldWord(null), '');
});

test('guessCatFromFix：弱点归类拿不准就返回空串', () => {
  assert.equal(fb.guessCatFromFix('I have went home', 'I have gone home'), 'tense');
  assert.equal(fb.guessCatFromFix('I want order coffee', 'I want to order coffee'), 'verb_pattern');
  assert.equal(fb.guessCatFromFix('Hello', 'Hello.'), '');
});

test('recordAcceptedFix：与原文相同不计；无 why 时按 edited 兜底', () => {
  assert.equal(fb.recordAcceptedFix({ original: 'I like apple.' }, 'I like apple.'), null);
  const row = fb.recordAcceptedFix({ original: 'I like apple.', rows: [{ why: '冠词缺失' }] }, 'I like an apple.');
  assert.equal(row.why, '冠词缺失');
  assert.equal(row.before, 'I like apple.');
  assert.equal(row.after, 'I like an apple.');
  const edited = fb.recordAcceptedFix({ original: 'a', rows: [] }, 'b', true);
  assert.equal(edited.why, '采纳 AI 建议（用户修改）');
});

test('summarizeSession：只数已确认记账；新词去重 + 长度≥2', () => {
  const s = fb.summarizeSession({ sessionFixes: [{}, {}], newWords: ['hi', 'a', 'ok', 'hi', 'coffee'] });
  assert.equal(s.fixesCount, 2);
  assert.deepEqual(s.newWords, ['hi', 'ok', 'coffee']); // 去重 + 单字母 'a' 丢弃
  assert.equal(fb.summarizeSession(null).fixesCount, 0);
});

test('lemmaCandidates：常见词形还原候选（与后端同口径）', () => {
  assert.ok(fb.lemmaCandidates('watches').includes('watch'));
  assert.ok(fb.lemmaCandidates('walked').includes('walk'));
  assert.ok(fb.lemmaCandidates('walking').includes('walk'));
  assert.ok(fb.lemmaCandidates('studies').includes('study'));
  assert.deepEqual(fb.lemmaCandidates('were'), ['was', 'be']);
  assert.deepEqual(fb.lemmaCandidates('hello'), []);
});

test('pickNextSentence：未掌握优先、环回、全掌握回第一句', () => {
  const list = [{ id: 1 }, { id: 2 }, { id: 3 }];
  assert.equal(fb.pickNextSentence(list, 1, [2]).id, 3);   // 跳过已掌握，顺位下一个
  assert.equal(fb.pickNextSentence(list, 3, [1, 2]).id, 3); // 1、2 已掌握 → 环回停在未掌握的 3
  assert.equal(fb.pickNextSentence(list, 2, [1, 2, 3]).id, 1); // 全掌握 → 回第一句
  assert.equal(fb.pickNextSentence([], 1, []), null);
});

test('buildMistakesView：筛选态禁止清空、标题带「当前/共」；非筛选态可清空', () => {
  const items = [
    { id: 1, cat: 'tense' }, { id: 2, cat: 'prepositions', masteredAt: 'x' },
    { id: 3, cat: 'tense' },
  ];
  const v = fb.buildMistakesView({ items, tag: 'tense', labels: { tense: '时态' }, pendingAll: 2 });
  assert.equal(v.canClear, false, '筛选态不提供任何清空入口');
  assert.match(v.title, /当前 2 \/ 共 3 条/);
  assert.equal(v.pending, 2);
  const all = fb.buildMistakesView({ items });
  assert.equal(all.canClear, true);
  assert.match(all.title, /错题本（3 条）/);
  const empty = fb.buildMistakesView({ items: [] });
  assert.equal(empty.canClear, false);
});

test('foldWord：NFD 剥离组合重音（café/résumé 变体写法都能折）', () => {
  // 用户可能粘贴「组合字符」写法的 é（e + U+0301），NFD 归一后同样折成 cafe
  assert.equal(fb.foldWord('cafe\u0301'), 'cafe');
  assert.equal(fb.foldWord('résumé\u0301'), 'resume');
  assert.equal(fb.foldWord('  Hello   World  '), 'hello world');
});

test('recordAcceptedFix：f 为空 / original 空 → 不计；首条有 why 的行生效', () => {
  assert.equal(fb.recordAcceptedFix(null, 'x'), null);
  assert.equal(fb.recordAcceptedFix({ original: '   ', rows: [{ why: 'x' }] }, 'y'), null);
  const row = fb.recordAcceptedFix(
    { original: 'I goes home.', rows: [{ why: '' }, { why: '三单 -s' }] }, 'I go home.');
  assert.equal(row.why, '三单 -s');
});

test('lemmaCandidates：ves→f、ing 双候选、es 剥除（查词降级链口径）', () => {
  assert.ok(fb.lemmaCandidates('knives').includes('knife'));
  assert.ok(fb.lemmaCandidates('going').includes('go'));
  assert.ok(fb.lemmaCandidates('cases').includes('case'));
  assert.ok(!fb.lemmaCandidates('going').includes('going'), '候选不得含原词');
});

test('summarizeSession：脏数据兜底（newWords 非数组 / 元素为 null）', () => {
  const s = fb.summarizeSession({ sessionFixes: null, newWords: ['ok', null, '', '  ', 'tea'] });
  assert.equal(s.fixesCount, 0);
  assert.deepEqual(s.newWords, ['ok', 'tea']);
});

test('pickNextSentence：curId 不在列表 → 从头找未掌握', () => {
  const list = [{ id: 'a' }, { id: 'b' }];
  assert.equal(fb.pickNextSentence(list, 'zzz', ['a']).id, 'b');
  // masteredIds 里的数字/字符串混型也能匹配（String 化口径）
  assert.equal(fb.pickNextSentence([{ id: 1 }, { id: 2 }], 'zzz', [1]).id, 2);
  assert.equal(fb.pickNextSentence([{ id: 1 }, { id: 2 }], 2, [2]).id, 1);
});

test('buildMistakesView：tag 未命中 → 按非筛选口径；筛选态 stats 带全量待巩固数', () => {
  const items = [{ id: 1, cat: 'tense' }];
  const miss = fb.buildMistakesView({ items, tag: 'spelling' });
  assert.equal(miss.filtered, false, '筛选词无命中时回退到总览口径');
  assert.equal(miss.canClear, true);
  const v = fb.buildMistakesView({ items, tag: 'tense', labels: { tense: '时态' }, pendingAll: 5 });
  assert.match(v.stats, /全部错题待巩固 5 条/);
  assert.match(v.footer, /筛选/);
});

test('静态守卫：FIX-R6-07 重写藏答案 + 句子 id；FIX-R6-08 视图接入；草稿 v2', () => {
  const listening = rd('js/pages/listening.js');
  assert.match(listening, /dictation_sentence_id/, '听写上报须带句子 id（FIX-R6-07）');
  assert.match(listening, /再写一遍|藏回去/, '重写须隐藏已揭示答案（FIX-R6-07）');
  const vocab = rd('js/pages/vocab.js');
  assert.match(vocab, /buildMistakesView/, '错题本须走纯函数视图（FIX-R6-08）');
  const session = rd('js/pages/chat/session.js');
  assert.match(session, /v:\s*2/, '会话草稿须升 v2（FIX-R6-05）');
  assert.match(session, /_sug/, '建议载荷须挂 data 痕迹供恢复（FIX-R6-05）');
  const hist = rd('js/pages/history.js');
  assert.match(hist, /v:\s*2|draft|草稿/, '恢复链路须认草稿 v2（FIX-R6-05）');
});

test('静态守卫：灰徽章降噪 / 复核文案 / 查词👎 / 版本 0.7.13', () => {
  const session = rd('js/pages/chat/session.js');
  assert.match(session, /if \(f\.unverified\)/, 'unverified 响应不得画可见徽章（FIX-R6-02 改动 5）');
  assert.match(session, /corrUnverified/, '须在气泡留不可见 data 痕迹供调试');
  assert.match(session, /已通过本地复核/, 'verified=true 面板须标「已通过本地复核」');
  assert.match(session, /未经复核，请自行判断/, 'verified=false 面板须如实标注');
  assert.match(session, /fixbook\.js|from '\.\/fixbook/, 'session.js 须引用 fixbook 纯函数模块');
  const llm = rd('js/services/llm.js');
  assert.match(llm, /verdict === 'unverified'/, 'llm.js 解析层须识别 unverified');
  const dict = rd('js/pages/chat/dict.js');
  assert.match(dict, /feedback|👎/, '查词须有 👎 反馈入口（FEAT-R6-02）');
  const backend = rd('js/pages/backend.js');
  assert.match(backend, /dict_feedback|标记/, '后端页须显示查词标记数（FEAT-R6-02）');
  const ver = rd('backend/version.py');
  assert.match(ver, /APP_VERSION = "0\.\d+\.\d+"/); // 版本号断言见 tests/r10-frontend.test.mjs
});
