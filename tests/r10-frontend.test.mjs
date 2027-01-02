// SpeakThread tests — R10（v0.7.17）前端契约回归。
// 覆盖 R10 WP1 的计时口径（A1-2）：各页面 /api/progress 上报必须带 secs 秒级耗时，
// 且 secs 与 mins 同源（同一 t0 折算），避免旧「分钟折算」口径与秒数互相漂移。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const rd = p => readFileSync(resolve(root, p), 'utf8');

test('R10 版本号单一来源：version.py 与 index.html chip 一致', () => {
  const ver = rd('backend/version.py');
  const m = ver.match(/APP_VERSION = "(0\.\d+\.\d+)"/);
  assert.ok(m, 'version.py 须定义 APP_VERSION');
  const html = rd('index.html');
  assert.ok(html.includes('v' + m[1]), `index.html 版本 chip 须与 APP_VERSION 一致（当前 ${m[1]}）`);
});

test('R10 WP1（A1-2）：progress 服务透传 secs 并写入 pending 暂存队列', () => {
  const src = rd('js/services/progress.js');
  assert.match(src, /secs/, 'reportProgress 须支持 secs 秒级耗时上报');
  assert.match(src, /pending|queue|Queue/, '离线降级时 secs 须随 pending 暂存一并保存');
});

test('R10 WP1（A1-2）：chat 会话每轮上报带同源 secs', () => {
  const src = rd('js/pages/chat/session.js');
  assert.match(src, /roundSecs/, '会话须计算本轮真实耗时秒数 roundSecs');
  assert.match(src, /reportProgress\('chat', \{ mins: roundMins, secs: roundSecs/, '每轮 chat 上报须同时带 mins 与 secs');
  assert.match(src, /lessonRoundDone\(roundMins, roundSecs\)/, 'lessonRoundDone 须接收同源 secs');
  assert.match(src, /secs/, 'lessonRoundDone 内部上报须带 secs（未传时按 mins 折算兜底）');
});

test('R10 WP1（A1-2）：听读页听写/跟读上报带同源 secs', () => {
  const src = rd('js/pages/listening.js');
  // 两处真实耗时上报（听写 submitDictation、跟读 shadowRender）都要带 secs
  const hits = [...src.matchAll(/reportProgress\('listen', \{ mins, secs,/g)];
  assert.ok(hits.length >= 2, `听读页应有 ≥2 处带 secs 的 listen 上报（实际 ${hits.length}）`);
  assert.match(src, /secs\s*=.*Date\.now\(\)\s*-\s*(pickT0|t0)/, 'secs 须由同一计时起点折算');
});

test('R10 WP1（A1-2）：词汇复习收尾上报带同源 secs', () => {
  const src = rd('js/pages/vocab.js');
  assert.match(src, /reportProgress\('vocab', \{ sets: 1, mins, secs \}\)/, '复习收尾上报须同时带 mins 与 secs');
  assert.match(src, /secs\s*=\s*reviewStartAt/, 'secs 须按复习起点折算，起点缺失时按词数兜底');
});

// ---------- R10-WP3 §4：查词精确形优先 / 词形标注 / 缓存版本 ----------
test('R10 WP3（§4.2）：词库查词三阶段排序——原词精确先于 lemma 候选', () => {
  const src = rd('js/pages/chat/dict.js');
  assert.match(src, /const v0 = findVocab\(lower\)/, '须先用原词精确查词库（阶段①）');
  const idxExact = src.indexOf('const v0 = findVocab(lower)');
  const idxLoop = src.indexOf('for (const c of cands.slice(1))');
  assert.ok(idxExact >= 0 && idxLoop > idxExact, 'lemma 候选循环（slice(1)）须排在原词精确匹配之后');
  assert.doesNotMatch(src, /for \(const c of cands\) \{\n\s*const v = findVocab/, '旧版「原词与候选混在一个循环」须移除');
});

test('R10 WP3（§4.3）：卡片大标题显示点击原词 + lemma 小字「原形：xxx」', () => {
  const src = rd('js/pages/chat/dict.js');
  assert.match(src, /原形：/, '命中词与原词不同时须显示「原形：」小字');
  assert.match(src, /lemmaNote/, 'lemma 小字须由 lemmaNote 变量渲染');
  // 词库本地命中路径：word 回显查询词（不是词条词头），加入生词本/复制都走查询词
  assert.match(src, /word: clean \|\| lower, matchedWord:/, '本地词库命中须 word=查询词、matchedWord=命中词头');
});

test('R10 WP3（§4.6）：查词缓存键已升级（老缓存不再命中；v0.7.20 升至 r11-v2）', () => {
  const src = rd('js/pages/chat/dict.js');
  assert.match(src, /DICT_CACHE_VERSION = 'r11-v2'/, '缓存键版本须随 v0.7.20 升级（音标规范化/语境缓存键改造前）');
  assert.match(src, /dict-cache-\$\{DICT_CACHE_VERSION\}/, 'dictCacheKey 须带版本段');
  assert.match(src, /removeItem\(userStorageKey\('dict-cache'\)\)/, '首次用到须清掉旧版缓存键');
});

test('R10 WP3（§4.4）：词典补丁与人工覆盖文件在位', () => {
  const ds = rd('backend/dict_store.py');
  assert.match(ds, /"go off":/, '_PHRASE_PATCHES 须含 go off 等常用短语义项');
  assert.match(ds, /"run out of":/, '_PHRASE_PATCHES 须含 run out of');
  const ov = JSON.parse(rd('data/dict/overrides.json'));
  assert.ok(ov.overrides && typeof ov.overrides === 'object', 'overrides.json 须有 overrides 对象（可暂为空）');
  const build = rd('tools/build_offline_dict.py');
  assert.match(build, /_merge_patch_and_overrides/, '构建脚本须按「ECDICT→补丁→人工覆盖」顺序合并');
  assert.match(build, /_normalize_ipa/, '构建脚本须做 §4.5 音标保守规范化');
});

// ---------- R10-WP4 §5：数据目录统一显示稳定 UID ----------
import { userDataDir, userDataLabel } from '../js/core/paths.js';

test('R10 WP4（§5.2）：userDataDir 只用 UID，昵称不参与拼接', () => {
  assert.equal(userDataDir({ id: 'u_1', name: 'Alice' }), 'data/users/u_1/');
  assert.equal(userDataDir(null), 'data/users/u_default/');
  assert.equal(userDataDir({}), 'data/users/u_default/');
});

test('R10 WP4（§5.2）：userDataLabel 昵称只作展示标签', () => {
  assert.equal(userDataLabel({ id: 'u_1', name: 'Alice' }), 'u_1/（Alice）');
  assert.equal(userDataLabel({ id: 'u_1' }), 'u_1/');
  assert.equal(userDataLabel(null), 'u_default/');
});

test('R10 WP4（§5.2）：设置页/关于页路径元素统一走 paths.js，无用户名占位符', () => {
  const html = rd('index.html');
  assert.ok(!html.includes('&lt;你的用户名&gt;'), '关于页不得残留 <你的用户名> 占位符');
  assert.ok(html.includes('id="cur-user-dir"'), '设置副标题须用 UID 元素 cur-user-dir');
  assert.ok(html.includes('id="about-data-loc"'), '关于页路径元素须在位');
  const home = rd('js/pages/home.js');
  assert.match(home, /userDataDir\(a\)/, 'applyUserToUI 须用 paths.js 回填 about-data-loc');
  const settings = rd('js/pages/settings.js');
  assert.match(settings, /userDataDir\(a\)/, 'renderAboutInfo 须在登录恢复后刷新路径');
  assert.match(settings, /btn-copy-data-loc/, '「复制数据路径」按钮须在位（§5.2 可选增强）');
});

// ---------- R10-WP6 §7：听读空态与移动端小项 ----------
test('R10 WP6（§7.1）：听读首次空态——大播放按钮 + 快捷键提示 + 失败可重新开始', () => {
  const html = rd('index.html');
  assert.match(html, /id="btn-listen-bigplay"/, '空态须有醒目播放按钮 btn-listen-bigplay');
  assert.match(html, /id="listen-placeholder-hint"/, '空态须有快捷键提示行');
  assert.match(html, /<kbd>R<\/kbd>/, '提示须给出真实快捷键（R 重播 / N 换一题）');
  const js = rd('js/pages/listening.js');
  assert.match(js, /btn-listen-bigplay/, '大播放按钮须绑定播放处理');
  assert.match(js, /playCurrent\(/, '播放逻辑须收敛到 playCurrent（大按钮与 🔊 共用）');
  assert.match(js, /播放未成功/, '播放失败须在空态提示给出重新开始入口');
  assert.match(js, /HINT_DEFAULT/, '换题须重置空态提示文案');
});

test('R10 WP6（§7.3）：移动端——「☰ 更多」入口 + 窄屏开关两行布局', () => {
  const html = rd('index.html');
  assert.match(html, /bottom-tab-ico[^>]*>☰</, '底部导航「更多」入口图标须为 ☰');
  const css = rd('css/responsive.css');
  assert.match(css, /@media \(max-width: 480px\)/, '须有 ≤480px 窄屏规则');
  assert.match(css, /\.chat-pref-bar \.pref-item \{ flex: 1 1 calc\(50%/, '三个练习开关窄屏须占半行（两行布局）');
});