// tests/services-bugfix.test.mjs（找 bug 修复轮的回归测试，js/services/）
// 覆盖 4 处修复：
// 1) progress.js（BUG-prog1）：/api/progress 上报 mins 与 secs 同源且都带——
//    只传 secs 的调用方，后端上报、暂存队列、本地降级三条路径统一折算 mins=secs/60。
// 2) srs.js（BUG-srs1）：重放失败队列期间用户新入队的条目不再被整体覆盖丢失。
// 3) stt.js（BUG-stt1）：浏览器内置识别器结束后重建新实例、start 失败不再静默（源码守卫）。
// 4) tts.js / settings/data.js / settings/ai-config.js（BUG-tts1/data1/ai1）：
//    CJK 拦截先停旧音频、清空数据确认改 async 可重试、开关元素缺失不炸模块（源码守卫）。
// learnerProfile 同款 vm 模式：剥 import/export，注入 localStorage/document/fetch 假件。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = p => readFileSync(path.join(root, p), 'utf8');
const strip = src => src.replace(/^import .*$/gm, '').replace(/^export\s+/gm, '');

function makeStore() {
  const store = {};
  return {
    getItem: k => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: k => { delete store[k]; },
    _store: store,
  };
}

// ---------- 1) progress.js：effMins 口径 ----------
function makeProgressEnv({ backendOnline, apiPostImpl }) {
  const ls = makeStore();
  const sent = [];
  const ctx = {
    console,
    localStorage: ls,
    document: { getElementById: () => null },
    fetch: async () => ({ ok: false }), // refreshStreak 的 GET：离线口径即可
    AbortSignal: { timeout: () => ({}) },
    setTimeout, clearTimeout,
    TIMEOUT: { report: {}, progress: {}, streak: {} },
    apiPost: (url, body) => { sent.push(body); return apiPostImpl(url, body); },
    toast: () => {},
    safeParse: (k, d) => { try { return JSON.parse(ls.getItem(k)) ?? d; } catch (_) { return d; } },
    PROGRESS_KEY: 'lingoleap:progress',
    PENDING_KEY: 'lingoleap-progress-pending',
    STREAK_KEY: 'lingoleap:streak',
    STREAK_NOTE_KEY: 'lingoleap:streak-note',
    refreshNavBadges: () => {},
    history: [],
    courseProgressStats: () => ({}),
    renderCoursesPage: () => {},
    setHomeProgressData: () => {},
    initHome: () => {},
    refreshHomeTitle: () => {},
    renderHome: () => {},
    renderWeekDots: () => {},
    backendOnline,
    // v0.7.24 起 progress.js 写盘后通知服务端状态同步（main.js 注入）；测试桩件记录调用即可
    notifyStateWrite: () => {},
  };
  vm.createContext(ctx);
  vm.runInContext(strip(read('js/services/progress.js')) + '\n;this.__m={reportProgress,loadLocalProgress};', ctx);
  return { ctx, ls, sent, M: ctx.__m };
}

test('progress：只传 secs 的调用方，上报 payload 自动带同源 mins（secs/60）', async () => {
  const { sent, M } = makeProgressEnv({ backendOnline: true, apiPostImpl: async () => true });
  await M.reportProgress('review', { secs: 90, words_reviewed: 3, quiet: true });
  assert.equal(sent.length, 1);
  const p = sent[0];
  assert.equal(p.secs, 90);
  assert.equal(p.mins, 1.5); // 90s/60 = 1.5 分钟，与 secs 同源
});

test('progress：调用方已带 mins 时不覆盖（保持调用方口径）', async () => {
  const { sent, M } = makeProgressEnv({ backendOnline: true, apiPostImpl: async () => true });
  await M.reportProgress('listen', { mins: 2.5, secs: 120, quiet: true });
  assert.equal(sent[0].mins, 2.5); // 调用方自己折算过（listening.js +0.1 基准），不被 2.0 覆盖
  assert.equal(sent[0].secs, 120);
});

test('progress：后端上报失败降级——本地累计与暂存队列都用 effMins（三条路径同口径）', async () => {
  const { ls, M } = makeProgressEnv({ backendOnline: true, apiPostImpl: async () => { throw new Error('timeout'); } });
  const ok = await M.reportProgress('review', { secs: 120, words_reviewed: 1 });
  assert.equal(ok, false);
  const local = JSON.parse(ls.getItem('lingoleap:progress'));
  assert.equal(local.day.mins, 2); // 旧口径这里是 0（只传 secs 时 mins 丢失）
  const q = JSON.parse(ls.getItem('lingoleap-progress-pending'));
  assert.equal(q.length, 1);
  assert.equal(q[0].mins, 2); // 重发时同样带同源 mins
  assert.equal(q[0].secs, 120);
});

// ---------- 2) srs.js：重放期间新增条目不丢 ----------
function makeSrsEnv(fetchImpl) {
  const ls = makeStore();
  const ctx = {
    console,
    localStorage: ls,
    fetch: fetchImpl,
    AbortSignal: { timeout: () => ({}) },
    TIMEOUT: { reviews: {} },
    safeParse: (k, d) => { try { return JSON.parse(ls.getItem(k)) ?? d; } catch (_) { return d; } },
    REVIEW_KEY: 'lingoleap:review',
    SRS_QUEUE_KEY: 'lingoleap:srs-queue',
    refreshNavBadges: () => {},
    findVocab: () => null,
    refreshReviewBtnLabel: () => {},
    reviewRunning: false,
    vocab: [],
    fmtLocalDate: d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`,
    // v0.7.24 起 srs.js 写盘后通知服务端状态同步（main.js 注入）；测试桩件即可
    notifyStateWrite: () => {},
  };
  vm.createContext(ctx);
  vm.runInContext(strip(read('js/services/srs.js')) + '\n;this.__m={replaySrsQueue,queueSrs};', ctx);
  return { ctx, ls, M: ctx.__m };
}

test('srs：重放队列期间新入队的失败记录不被结尾落盘覆盖丢失（BUG-srs1 竞态）', async () => {
  const { ls, M } = makeSrsEnv(async (url, opts) => {
    const body = JSON.parse(opts.body);
    if (body.word === 'a') {
      // 模拟重放让出期间：用户新复习失败入队（旧版结尾 setItem(remain) 会把它冲掉）
      M.queueSrs('c', 'wrong');
      return { ok: true };
    }
    return { ok: false }; // b 失败 → srsRecord 内部再入队
  });
  ls.setItem('lingoleap:srs-queue', JSON.stringify([
    { word: 'a', result: 'wrong', attempts: 1 },
    { word: 'b', result: 'wrong', attempts: 1 },
  ]));
  await M.replaySrsQueue();
  const final = JSON.parse(ls.getItem('lingoleap:srs-queue'));
  const words = final.map(x => x.word);
  assert.ok(words.includes('c'), '重放期间新增的 c 必须保留');
  assert.ok(words.includes('b'), '失败的 b 留在重试队列');
  assert.ok(!words.includes('a'), '重放成功的 a 移出队列');
  assert.ok(final.every(x => Number.isFinite(x.attempts) && x.attempts >= 0), 'attempts 不为负');
});

// ---------- 3) stt.js：识别器重建守卫（源码口径，DOM/SpeechRecognition 难在 node 端到跑） ----------
test('stt：识别结束重建新实例 + start 失败不静默（BUG-stt1 守卫）', () => {
  const src = read('js/services/stt.js');
  assert.match(src, /const freshRecog = \(\) => \{/, '必须有 freshRecog 重建工厂');
  assert.match(src, /if \(recog === n\) recog = freshRecog\(\);/, 'onend 后换新实例');
  // 旧版静默吞错 `catch (_) { recog.stop(); }` 不得回归
  assert.doesNotMatch(src, /catch \(_\) \{ recog\.stop\(\); \}/);
  assert.match(src, /语音识别启动失败/, '二次失败要有可见提示文案');
});

// ---------- 4) tts.js / settings 守卫 ----------
test('tts：中文拦截先停上一句合成再跳过（BUG-tts1 守卫）', () => {
  const src = read('js/services/tts.js');
  const m = src.indexOf('\\u4e00-\\u9fff');
  assert.ok(m > 0, 'CJK 拦截仍在');
  const seg = src.slice(m, m + 600);
  assert.match(seg, /ttsStop\(\);/, '拦截分支里先 ttsStop 再 onFail 跳过');
});

test('settings/data：清空数据确认改 async——后端拒绝时弹窗可重试（BUG-data1 守卫）', () => {
  const src = read('js/services/settings/data.js');
  assert.match(src, /onConfirm: async v =>/, 'onConfirm 必须是 async（等后端结果再关弹窗）');
  assert.doesNotMatch(src, /\.then\(async r =>[\s\S]*?\},\n\s*\}\);\n\s*\},\s*\n\}\);\s*\n\s*return true;/);
});

test('settings/ai-config：TTS 开关元素缺失不炸模块求值（BUG-ai1 守卫）', () => {
  const src = read('js/services/settings/ai-config.js');
  assert.match(src, /const swTts = document\.getElementById\('sw-tts'\);/, '开关先取引用');
  assert.match(src, /if \(swTts\) swTts\.addEventListener/, 'addEventListener 前判空');
  assert.doesNotMatch(src, /^document\.getElementById\('sw-tts'\)\.addEventListener/m, '不得无守卫直接绑定');
});