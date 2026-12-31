/* SpeakThread — core/store.js：localStorage 统一存储（FIX-16 FE-05，M4；MU-3 多用户命名空间）。
 * - 业务键一律进 'lingoleap:<uid>:' 命名空间（MU-3，2026-12-29 多用户隔离）：
 *   uid 取自全局登录态键 'lingoleap:user'（auth.js 同键），未登录兜底 'u_default'
 *   ——与后端「旧数据归到 u_default」的迁移口径一致，单机降级也不串数据。
 * - 旧 'lingoleap-xxx' / 'll-voice' 键首次加载时由 migrateAll() 迁移；
 *   旧扁平 'lingoleap:xxx' / 'll-listen-*-v1' 键由 migrateToUserNS() 复制进当前命名空间
 *   （只补目标不存在的键，旧键保留——换回旧身份时数据还在）。
 * - 本模块是叶子模块（无依赖），顶层立即执行迁移清扫——ESM 按依赖序求值，
 *   任何 import 了本文件的模块，其顶层读取代码都在迁移之后才执行。 */

// 登录态（与 core/auth.js 的 AUTH_KEY 同键；本模块保持零依赖，故直接读）
// FIX-04（2026-12-30 修复版）：登录态改「每次现读」——切换用户不 reload 的场景
// （登录/切换后同页继续跑）也能拿到新 uid；模块常量 UID/NS 仅保留兼容旧引用。
function readAuth() {
  try { return JSON.parse(localStorage.getItem('lingoleap:user') || 'null'); }
  catch (_) { return null; }
}
const _auth = readAuth();
export const UID = (_auth && _auth.id) || 'u_default';
export const NS = 'lingoleap:' + UID + ':';
/** 当前用户 id（现读登录态，切用户后不失效） */
export function currentUid() { const a = readAuth(); return (a && a.id) || 'u_default'; }
/** FIX-04：用户作用域键的唯一构造口——`lingoleap:<uid>:<name>`。
 *  新代码一律走它，不再手拼字符串（静态守卫见 tools/precommit.ps1）。 */
export function userStorageKey(name) { return 'lingoleap:' + currentUid() + ':' + name; }
export const SCHEMA_VERSION = 1;

// 新键常量（各模块统一从这里引用，不再各自写字面量）
export const WORDBOOK_KEY    = NS + 'wordbook';
export const PROGRESS_KEY    = NS + 'progress';
export const PENDING_KEY     = NS + 'progress-pending';
export const USER_KEY        = NS + 'user';
export const VISITED_KEY     = NS + 'visited';
export const FAV_KEY         = NS + 'fav';
export const CHAT_KEY        = NS + 'chats';
export const REVIEW_KEY      = NS + 'review';
export const SRS_QUEUE_KEY   = NS + 'srs-queue';
export const STREAK_KEY      = NS + 'streak';
export const STREAK_NOTE_KEY = NS + 'streak-reset-note';
export const VOICE_KEY       = NS + 'voice';       // 旧键：ll-voice
export const AI_KEY          = NS + 'local-ai';   // 旧键：lingoleap-local-ai
export const DICT_CACHE_KEY  = NS + 'dict-cache'; // 兼容旧引用；新代码用 dictCacheKey()（切用户现取）
// APPEARANCE 保持全局（外观不敏感用户，theme-boot.js 硬编码读全局键，两处口径一致）
export const APPEARANCE_KEY  = 'lingoleap:appearance';
// FE-02 课程缓存键：共享内容的缓存，不进用户命名空间（文档明确此字面量，不带冒号）
export const COURSES_CACHE_KEY = 'lingoleap-courses-cache';
// MU-3：听读练习的本地键也进用户命名空间（掌握度/计数是用户数据）
export const LISTEN_MODE_KEY = NS + 'll-listen-mode-v1';
export const LISTEN_BEST_KEY = NS + 'll-listen-best-v1';
export const LISTEN_DONE_KEY = NS + 'll-listen-done-v1';
export const LISTEN_CATS_KEY = NS + 'll-listen-cats-v1';
export const LISTEN_DICT_KEY = NS + 'll-listen-dict-v1';
export const LISTEN_MIG_KEY  = 'll-listen-synced-v1';   // 一次性迁移标记，保持全局

// 新键后缀 → 旧键名
const LEGACY_MAP = {
  'wordbook':          'lingoleap-wordbook',
  'progress':          'lingoleap-progress',
  'progress-pending':  'lingoleap-progress-pending',
  'user':              'lingoleap-user',
  'visited':           'lingoleap-visited',
  'fav':               'lingoleap-fav',
  'chats':             'lingoleap-chats',
  'review':            'lingoleap-review',
  'srs-queue':         'lingoleap-srs-queue',
  'streak':            'lingoleap-streak',
  'streak-reset-note': 'lingoleap-streak-reset-note',
  'voice':             'll-voice',
  'local-ai':          'lingoleap-local-ai',
};

// MU-3：旧扁平键（单用户时代）→ 当前用户命名空间键的复制映射。
// 只补「目标不存在」的键——同一台电脑换用户登录时各自保留一套数据。
const FLAT_KEYS = [
  'wordbook', 'progress', 'progress-pending', 'user', 'visited', 'fav',
  'chats', 'review', 'srs-queue', 'streak', 'streak-reset-note',
  'voice', 'local-ai', 'dict-cache',
  'll-listen-mode-v1', 'll-listen-best-v1', 'll-listen-done-v1',
  'll-listen-cats-v1', 'll-listen-dict-v1',
];

/** 旧扁平键 → 旧 'lingoleap:' 键一次性迁移；返回本次迁移的键数。旧键保留（下一版本再清理）。
 *  FIX-04（MU-3 修正）：单用户时代的旧键只属于默认档案（后端旧数据同样归 u_default），
 *  新用户必须从空数据开始——否则会把别人的生词本/会话归档/打卡复制进新账号。 */
export function migrateAll() {
  if (UID !== 'u_default') return 0;
  let moved = 0;
  for (const suffix of Object.keys(LEGACY_MAP)) {
    const neu = NS + suffix, old = LEGACY_MAP[suffix];
    if (localStorage.getItem(neu) === null && localStorage.getItem(old) !== null) {
      localStorage.setItem(neu, localStorage.getItem(old));
      moved++;
    }
  }
  return moved;
}

/** MU-3：旧扁平键复制进当前用户命名空间；返回复制数。
 *  仅当当前用户是 u_default（后端旧数据归属的默认用户）才复制——
 *  新建用户从空数据开始，不继承别人的生词本/收藏。 */
export function migrateToUserNS() {
  if (UID !== 'u_default') return 0;
  let moved = 0;
  for (const k of FLAT_KEYS) {
    const flat = 'lingoleap:' + k;
    const neu = NS + k;
    if (localStorage.getItem(neu) === null && localStorage.getItem(flat) !== null) {
      localStorage.setItem(neu, localStorage.getItem(flat));
      moved++;
    }
  }
  return moved;
}

/** FIX-04：一次性清理「非默认用户命名空间里被旧键污染的数据」。
 *  显式工具（不在顶层自动跑）——修复前新建的用户，其命名空间可能已被旧单用户键污染，
 *  且无法区分「继承来的」与「自己写的」，静默清理会误删用户数据，故只导出供设置页调用。 */
export function purgePollutedNewUserNS() {
  if (UID === 'u_default') return 0;
  const FLAG = NS + 'fix04-purged';
  if (localStorage.getItem(FLAG)) return 0;
  let n = 0;
  for (const k of FLAT_KEYS) {
    const key = NS + k;
    if (localStorage.getItem(key) !== null) { localStorage.removeItem(key); n++; }
  }
  localStorage.removeItem(NS + 'meta');
  localStorage.setItem(FLAG, '1');
  return n;
}

/** FIX-04（文档）：一次性清理旧全局键 'lingoleap:review-session' / 'lingoleap:dict-cache'。
 *  两者都是可再生/归属模糊的会话态数据，直接丢弃不迁移（新键按用户命名空间现写）。
 *  幂等：键不存在时 removeItem 即 no-op。auth 启动门完成后调用一次。 */
export function migrateLegacyKeys() {
  localStorage.removeItem('lingoleap:review-session');
  localStorage.removeItem('lingoleap:dict-cache');
}

/** FIX-04：删除用户后清本浏览器该用户的命名空间缓存（仅当前浏览器；
 *  其他设备/浏览器需各自清理——文档口径）。返回清掉的键数。 */
export function purgeLocalUser(uid) {
  const prefix = 'lingoleap:' + String(uid || '') + ':';
  if (!prefix.endsWith(':')) return 0;
  let n = 0;
  for (const k of Object.keys(localStorage)) {
    if (k.startsWith(prefix)) { localStorage.removeItem(k); n++; }
  }
  return n;
}

export function migrateMeta(moved) {
  if (localStorage.getItem(NS + 'meta') === null) {
    localStorage.setItem(NS + 'meta', JSON.stringify({
      schemaVersion: SCHEMA_VERSION, migratedAt: Date.now(), movedKeys: moved,
    }));
  }
}

migrateMeta(migrateAll() + migrateToUserNS()); // 顶层清扫：先于任何引用方模块的读取

/** 读原始字符串（不存在返回 null） */
export function getRaw(key) { return localStorage.getItem(key); }
/** 读 JSON（不存在/解析失败 → fallback） */
export function safeParse(key, fallback) {
  const raw = localStorage.getItem(key);
  if (raw === null) return fallback;
  try { const v = JSON.parse(raw); return (v === null || v === undefined) ? fallback : v; }
  catch (_) { return fallback; }
}
/** 写 JSON */
export function setJSON(key, value) { localStorage.setItem(key, JSON.stringify(value)); }

// FIX-R4-13（v0.7.12）：后端安装身份（/api/health 的 installId，存于后端 data/.install_id）。
// 全局键，不随用户命名空间——它标识的是「这台机器上这一份后端数据目录」。
export const INSTALL_KEY = 'lingoleap:install-id';
/** 把后端 installId 同步到本地。
 *  - 首次同步（本地没有）：只记下；
 *  - 同一后端（prev === id）：no-op，返回 false；
 *  - 后端安装身份变了（prev 存在且不同）：说明后端 data/ 被重建或换了机器，
 *    旧身份下的「旧会话归档迁移标记 + 各用户会话数据」已经对不上，清掉这几把键（只清会话相关，
 *    生词本/进度/打卡等学习数据保留），再记下新 id，返回 true。
 *  - 首次同步返回 true（仅记下 id）；同一后端返回 false。 */
export function syncInstallId(id) {
  id = String(id || '').trim();
  if (!id) return false;
  const prev = localStorage.getItem(INSTALL_KEY);
  if (prev === id) return false;
  if (prev) {
    // 后端身份变了：只清「会话归档 + 归档迁移标记」（生词本/进度/打卡等学习数据保留）
    const stale = [];
    for (const k of _lsKeys()) {
      if (/^lingoleap:[^:]+:chats(\.migrated)?$/.test(k)) stale.push(k);
    }
    for (const k of stale) localStorage.removeItem(k);
    localStorage.removeItem('lingoleap-chats-migrated-v1');
  }
  localStorage.setItem(INSTALL_KEY, id);
  return true;
}
// 列出 localStorage 全部键（真实浏览器走 length/key(i)；兼容只实现 length/key 的测试 mock）
function _lsKeys() {
  try {
    const ks = [];
    for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); if (k != null) ks.push(k); }
    if (ks.length) return ks;
  } catch (_) {}
  try { return Object.keys(localStorage); } catch (_) { return []; }
}