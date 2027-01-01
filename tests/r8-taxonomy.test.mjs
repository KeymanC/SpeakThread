// tests/r8-taxonomy.test.mjs（R8 WP2 补修，评审 P1-02）
// guessCatFromFix 必须是「高置信差异分类」：只看差异片段，拿不准返回 ''（不归类不推荐）。
// 核心反例（评审实测错链路）：I goed ... and I want a latte. 不得归 verb_pattern，应归 past_tense。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const src = readFileSync(path.join(root, 'js', 'pages', 'chat', 'fixbook.js'), 'utf8')
  .replace(/^import .*$/gm, '')
  .replace(/^export\s+/gm, '');
const ctx = {};
vm.createContext(ctx);
vm.runInContext(src + '\n;this.__m={guessCatFromFix,foldWord,fixKeyOf};', ctx);
const { guessCatFromFix: g } = ctx.__m;

// ---------- 1) 评审反例（AC-WP2-02）：过去式错误 + 句中无关的 want，不得判 verb_pattern ----------
test('反例：I goed … and I want a latte. → past_tense（不得 verb_pattern）', () => {
  const r = g('I goed to the coffee shop yesterday and I want a latte.',
             'I went to the coffee shop yesterday and I want a latte.');
  assert.equal(r, 'past_tense');
  assert.notEqual(r, 'verb_pattern');
});

// ---------- 2) 过度规则化过去式 → past_tense（高置信对照表） ----------
const pastCases = [
  ['I goed home.', 'I went home.', 'past_tense'],
  ['She taked a picture.', 'She took a picture.', 'past_tense'],
  ['He gived me a book.', 'He gave me a book.', 'past_tense'],
  ['I sawed it yesterday.', 'I saw it yesterday.', 'past_tense'],
  ['We thinked it was fine.', 'We thought it was fine.', 'past_tense'],
  ['I buyed a ticket.', 'I bought a ticket.', 'past_tense'],
  ['They bringed lunch.', 'They brought lunch.', 'past_tense'],
  ['I catched the bus.', 'I caught the bus.', 'past_tense'],
  ['He teached me.', 'He taught me.', 'past_tense'],
  ['She holded the bag.', 'She held the bag.', 'past_tense'],
  ['I keeped it.', 'I kept it.', 'past_tense'],
  ['I finded it.', 'I found it.', 'past_tense'],
  ['I haved enough.', 'I had enough.', 'past_tense'],
  ['It breaked.', 'It broke.', 'past_tense'],
  ['I choosed red.', 'I chose red.', 'past_tense'],
  ['He speaked slowly.', 'He spoke slowly.', 'past_tense'],
  ['I spended $20.', 'I spent $20.', 'past_tense'],
  ['I swimmed every day.', 'I swam every day.', 'past_tense'],
  ['I throwed it away.', 'I threw it away.', 'past_tense'],
  ['He getted up late.', 'He got up late.', 'past_tense'],
  ['I writed a letter.', 'I wrote a letter.', 'past_tense'],
  ['I runned 5km.', 'I ran 5km.', 'past_tense'],
  ['She comeed early.', 'She came early.', 'past_tense'],
  ['I drinked too much.', 'I drank too much.', 'past_tense'],
  ['I sleeped poorly.', 'I slept poorly.', 'past_tense'],
];
for (const [o, f, want] of pastCases) {
  test(`过去式对照：${o} → ${want}`, () => assert.equal(g(o, f), want));
}

// ---------- 3) 高置信动词搭配模式 → verb_pattern（确定性语法错误，非整句关键词） ----------
test('动词搭配：want/need/like + 动词原形 → verb_pattern', () => {
  assert.equal(g('I want order a flat white.', 'I want to order a flat white.'), 'verb_pattern');
  assert.equal(g('He need go now.', 'He needs to go now.'), 'verb_pattern');
  assert.equal(g('I like swim in the sea.', 'I like to swim in the sea.'), 'verb_pattern');
});

// ---------- 4) have + 错误分词 → tense ----------
test('完成时错误分词 → tense', () => {
  assert.equal(g('I have went to Beijing before.', 'I have gone to Beijing before.'), 'tense');
  assert.equal(g('She has goed already.', 'She has gone already.'), 'tense');
});

// ---------- 5) 拿不准 → ''（不归类、不进推荐；错判比不推荐更糟） ----------
const unsureCases = [
  ['I want a latte.', 'I would like a latte, please.'],          // 措辞优化，非语法错误
  ['The coffee is good.', 'The coffee is great.'],                 // 用词偏好
  ['Call me tomorrow.', 'Please call me tomorrow.'],               // 礼貌化
  ['It is very hot today.', 'It is really hot today.'],            // very+adj 正确，改动是风格
  ['I eated breakfast.', 'I had breakfast.'],                      // 表外过度规则化（eated 不在对照表）→ 宁可空
  ['', 'I went home.'],                                            // 原文为空
  ['I went home.', ''],                                            // 修正为空
  ['I went home.', 'I went home.'],                                // 无变化
  ['He go to school.', 'He goes to school.'],                      // 三单（后端规则负责，前端兜底不猜）
];
for (const [o, f] of unsureCases) {
  test(`拿不准不归类：「${o || '(空)'}」→ ''`, () => assert.equal(g(o, f), ''));
}

// ---------- 6) 旧版整句关键词 bug 钉死：句中含 want 但差异是过去式 ----------
test('回归钉死：整句含 want 不再触发 verb_pattern 误判', () => {
  assert.notEqual(g('I goed to the coffee shop yesterday and I want a latte.',
                    'I went to the coffee shop yesterday and I want a latte.'), 'verb_pattern');
  // 句中无关词 need/like/enjoy/finish/suggest 也不触发
  assert.equal(g('I likeed the movie.', 'I liked the movie.'), ''); // 规则动词误加 ed？liked 正确 → 差异是 likeed→liked，表外 → 空
});