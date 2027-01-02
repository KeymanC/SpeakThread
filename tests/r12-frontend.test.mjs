// tests/r12-frontend.test.mjs（v0.7.21 前端契约守卫，node --test）
// ① 文案统一（A8/N1）：跟读入口一律「跟读比对」，评分说明口径 = 转写对齐匹配度、非音素评估；
//    用户可见文案不得残留「跟读打分 / 发音评分 / 词级判分 / 发音打分」。
// ② 红词点读（N2）：js/services/scoreWords.js 纯函数 pickWrongWords——
//    只选 wrong/missing，排除 override / advisory / 听写 lowMatch。
// ③ 评分面板契约：scorePanelHtml 给断言红词挂 data-word（可点读），attachScorePanel 接
//    click + Enter/Space → 本地 Piper 朗读（无浏览器兜底）。
// ④ 红词 chip 样式在位（css/theme.css 的 .sw[data-word] / .playing）。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const rd = rel => readFileSync(path.join(root, rel), 'utf8');
const sw = await import(pathToFileURL(path.join(root, 'js', 'services', 'scoreWords.js')).href);

// ---------- ① 文案统一 ----------
test('跟读入口文案统一为「跟读比对」（index.html 两处按钮 + 副标题）', () => {
  const html = rd('index.html');
  assert.match(html, /id="daily-shadow"[^>]*>🎤 跟读比对</, '每日一句跟读按钮须为「🎤 跟读比对」');
  assert.match(html, /id="btn-listen-shadow"[^>]*>🎤 跟读比对</, '听读练习跟读按钮须为「🎤 跟读比对」');
  assert.match(html, /先听音 → 跟读比对或听写拼句（词级比对）/, '听读副标题口径须更新');
});

test('评分说明口径 = 转写对齐匹配度、非音素评估', () => {
  const practice = rd('js/services/practice.js');
  assert.match(practice, /转写与目标文本的对齐匹配度，不是音素级发音评估/, '评分说明须写明口径');
  assert.match(practice, /跟读比对需要后端运行/, '后端离线提示须用新口径');
});

test('用户可见文案不得残留旧口径词（跟读打分/发音评分/词级判分/发音打分）', () => {
  const files = [
    'index.html', 'css/theme.css', 'css/chat.css', 'css/courses.css',
    'js/services/practice.js', 'js/services/lessonMode.js',
    'js/pages/chat/render.js', 'js/pages/chat/session.js', 'js/pages/chat/lessonDebrief.js',
    'js/pages/courses.js', 'js/pages/listening.js', 'js/pages/home.js',
  ];
  for (const rel of files) {
    const src = rd(rel);
    assert.doesNotMatch(src, /跟读打分|发音评分|词级判分|发音打分/, `${rel} 不得残留旧口径词`);
  }
});

// ---------- ② pickWrongWords 纯函数 ----------
test('pickWrongWords：只选 wrong/missing 红词，按原顺序带 index', () => {
  const d = {
    score: 92, exact: true, confidence: 'high',
    words: [
      { w: 'I', status: 'ok' },
      { w: 'go', status: 'wrong', heard: 'goes' },
      { w: 'to', status: 'ok' },
      { w: 'work', status: 'missing' },
    ],
  };
  const out = sw.pickWrongWords(d);
  assert.equal(out.length, 2);
  assert.deepEqual(out[0], { index: 1, word: 'go', kind: 'wrong' });
  assert.deepEqual(out[1], { index: 3, word: 'work', kind: 'missing' });
});

test('pickWrongWords：advisory（低置信/低于 85）不做断言 → 空', () => {
  const low = { score: 70, confidence: 'medium', words: [{ w: 'go', status: 'wrong' }] };
  assert.deepEqual(sw.pickWrongWords(low), [], 'advisory 推导为真 → 不提供点读断言');
  const highFlag = { score: 92, confidence: 'high', advisory: true, words: [{ w: 'go', status: 'wrong' }] };
  assert.deepEqual(sw.pickWrongWords(highFlag), [], '显式 advisory=true 同样排除');
});

test('pickWrongWords：已忽略本次（override）→ 空（面板已转中性渲染）', () => {
  const d = { score: 60, confidence: 'low', words: [{ w: 'go', status: 'wrong' }] };
  assert.deepEqual(sw.pickWrongWords(d), [], '默认 advisory 推导为真');
  const strong = { score: 95, confidence: 'high', words: [{ w: 'go', status: 'wrong' }] };
  assert.deepEqual(sw.pickWrongWords(strong, { override: true }), [], 'override 须排除');
});

test('pickWrongWords：听写 lowMatch → 空（只高亮命中词，不做红字断言）', () => {
  const d = { dict: true, score: 90, confidence: 'high', lowMatch: true, words: [{ w: 'go', status: 'wrong' }] };
  assert.deepEqual(sw.pickWrongWords(d), [], 'lowMatch 听写面板排除');
  const ok = { dict: true, score: 90, confidence: 'high', words: [{ w: 'go', status: 'missing' }] };
  assert.equal(sw.pickWrongWords(ok).length, 1, '非 lowMatch 听写仍可选红词');
});

test('pickWrongWords：空/脏数据兜底（null、无 words 数组、空词）', () => {
  assert.deepEqual(sw.pickWrongWords(null), []);
  assert.deepEqual(sw.pickWrongWords({}), []);
  assert.deepEqual(sw.pickWrongWords({ score: 95, confidence: 'high', words: [null, { w: '', status: 'wrong' }, undefined] }), [],
    'null/undefined/空词条目跳过');
});

// ---------- ③ 评分面板契约（源码口径守卫） ----------
test('守卫：scorePanelHtml 给断言红词挂 data-word + 可点读 title', () => {
  const practice = rd('js/services/practice.js');
  assert.match(practice, /import \{ pickWrongWords \} from '\.\/scoreWords\.js'/, '须复用同一口径模块');
  assert.match(practice, /const clickable = new Set\(pickWrongWords\(d, opts\)/, '红词集合须来自 pickWrongWords');
  assert.match(practice, /data-word="\$\{word\}" role="button" tabindex="0"/, '断言红词须带 data-word 与键盘可达属性');
  assert.match(practice, /标准读音：/, '点读 chip 的 title 须提示标准读音');
});

test('守卫：attachScorePanel 红词点读走本地 Piper（click + Enter/Space，无浏览器兜底）', () => {
  const practice = rd('js/services/practice.js');
  assert.match(practice, /import \{ ttsSpeak \} from '\.\/tts\.js'/, '须 import ttsSpeak');
  assert.match(practice, /panel\.querySelectorAll\('\.sw\[data-word\]'\)/, '须绑定带 data-word 的 chip');
  assert.match(practice, /chip\.addEventListener\('click', speak\)/, 'click 触发朗读');
  assert.match(practice, /e\.key === 'Enter' \|\| e\.key === ' '/, '键盘 Enter/Space 可达');
  assert.match(practice, /ttsSpeak\(chip\.dataset\.word, \{ force: true/, '须 force 播放（不受 TTS 开关限制）');
  assert.match(practice, /classList\.add\('playing'\)/, '播放中加 .playing 态');
  assert.doesNotMatch(practice, /speechSynthesis/, '不得引入浏览器兜底（用户约定：仅本地 Piper）');
});

// ---------- ④ 红词 chip 样式 ----------
test('红词点读样式在位（.sw[data-word] 可点提示 + .playing 播放态）', () => {
  const css = rd('css/theme.css');
  assert.match(css, /\.sw\[data-word\] \{ cursor: pointer/, '可点 cursor 提示');
  assert.match(css, /\.sw\[data-word\]\.playing/, '播放中态样式');
  assert.match(css, /focus-visible/, '键盘焦点可见样式');
});
