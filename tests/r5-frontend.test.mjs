// tests/r5-frontend.test.mjs（v0.7.12 前端守卫）
// ① 演示模式规则（js/services/llm.js 的 GRAMMAR_RULES）：口语缩音不再判错 + 4 条新规则生效（与后端 lingo.py 同口径）
// ② 静态守卫：纠错确认制 / 查词负缓存与取消 / 听写重写按钮 / 版本号 0.7.12 都在位
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const rd = rel => readFileSync(path.join(root, rel), 'utf8');

function loadDemoRules() {
  const src = rd('js/services/llm.js');
  const start = src.indexOf('  const HOMO = [');
  assert.ok(start >= 0, 'llm.js checkGrammar 应有 HOMO 规则表');
  const end = src.indexOf('\n  ];', start);
  assert.ok(end > start, 'HOMO 数组应以 ]; 结束');
  const block = src.slice(start, end + 5);
  const ctx = { _BE_AGREE_FE: {}, _DID_PAST_FE: {} };
  vm.createContext(ctx);
  vm.runInContext(block + '\n;this.R = HOMO;', ctx);
  return ctx.R;
}
// 与 checkGrammar 同口径：每条规则只取第一个匹配；fix 是函数时按 (m, text) 求值；null 表示上下文无错跳过
function applyDemo(text) {
  const rows = [];
  for (const [re, fix, why] of loadDemoRules()) {
    const m = re.exec(text);
    if (!m) continue;
    const resolved = typeof fix === 'function' ? fix(m, text) : fix;
    if (!resolved) continue;
    rows.push({ fragment: m[0], fix: resolved, why });
  }
  let out = text;
  for (const r of rows) {
    if (!r.fragment || r.fragment.length <= 1) continue;
    out = out.replace(new RegExp(r.fragment.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i'), r.fix);
  }
  out = out.replace(/^(\s*)([a-z])/, (_, sp, ch) => sp + ch.toUpperCase()); // 与 checkGrammar 同口径：句首大写
  return out;
}

test('演示规则：口语缩音（gonna/wanna/gotta/shoulda/lemme）不再判错', () => {
  for (const s of ["I'm gonna call you tonight", 'I wanna go home', 'I gotta run',
                   'I shoulda known', 'Lemme check', 'Gimme a sec', 'Kinda tired', 'Sorta busy']) {
    assert.equal(applyDemo(s), s, `不应改写：${s}`);
  }
});

test('演示规则：4 条新规则生效（there is many / do+情态 / it\'s rain / said me that）', () => {
  assert.equal(applyDemo('There is many books on the desk.').toLowerCase(), 'there are many books on the desk.');
  assert.equal(applyDemo('Do you can help me?'), 'Can you help me?');
  assert.equal(applyDemo("It's rain now, so take an umbrella.").toLowerCase(), "it's raining now, so take an umbrella.");
  assert.equal(applyDemo('She said me that she was busy.'), 'She told me that she was busy.');
});

test('静态守卫：草稿 / 确认制 / 查词 / 听写 / 版本', () => {
  const session = rd('js/pages/chat/session.js');
  assert.match(session, /已通过本地复核/, 'LLM 建议面板须区分「已复核」文案（FIX-R6-02 改动 4）');
  assert.match(session, /未经复核，请自行判断/, '未复核建议须如实标注（FIX-R6-02 改动 4）');
  assert.doesNotMatch(session, /correction unverified/, '灰徽章已降噪：unverified 不再画可见徽章（FIX-R6-02 改动 5）');
  assert.match(session, /corr-accept/, '须有「👍 采纳」按钮');
  assert.match(session, /改一下再记/, '须有「✍️ 改一下再记」按钮');
  assert.match(session, /scheduleDraftSave|flushDraft/, '须有草稿自动保存');
  assert.doesNotMatch(session, /接触生词：<b>|· 接触生词/, '小结不得再出现「接触生词」口径');
  const dict = rd('js/pages/chat/dict.js');
  assert.match(dict, /DICT_NEG/, '查词须有负缓存');
  assert.match(dict, /data-d-cancel|取消/, '查词中须可取消');
  assert.match(dict, /场景短语/, '查词来源须标注「场景短语」');
  const practice = rd('js/services/practice.js');
  assert.match(practice, /score-rewrite/, '听写面板须有重写按钮');
  const ver = rd('backend/version.py');
  assert.match(ver, /APP_VERSION = "0\.\d+\.\d+"/); // 版本号断言见 tests/r10-frontend.test.mjs（每次升版只改一处）
});
