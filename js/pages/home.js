/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { TIMEOUT } from './../core/api.js';
import { esc, openModal, toast } from './../core/dom.js';
import { USER_KEY, VISITED_KEY } from './../core/store.js';
import { getAuth, saveAuth, createUserAndLogin } from './../core/auth.js'; // MU-3：登录态里的注册名作为昵称兜底；2026-12-30 切换用户用 saveAuth；v0.7.20（审计 F1）：弹窗内新建用户共用链路
import { history, input } from '././chat.js';
import { bindCourseClicks, courseCard, courseProgressStats, courses, homeCourses, loadData, renderCoursesPage } from '././courses.js';
import { updateVocabSub, openMistakesModal } from '././vocab.js';
import { loadVoiceSettings } from './../services/settings/voice.js'; // FIX-16：今日任务目标分钟与设置页同源
import { backendOnline, checkBackend, setBackendOnline } from './../services/models.js';
import { fmtLocalDate, loadLocalProgress, refreshHomeProgress, reportProgress } from './../services/progress.js'; // 评审BUG-07：loadStreak 兜底已删（点阵只认真实 history）
import { refreshSrsDue, replaySrsQueue } from './../services/srs.js'; // F4：replaySrsQueue 随 home 页钩子走
import { loadWb, wbAddWord } from '././wordbook.js';
import { attachScorePanel, recordAndScore } from './../services/practice.js';
import { ttsSpeakBtn } from './../services/tts.js';
import { refreshFocus } from './../services/learnerProfile.js'; // FEAT-02：今日重点（弱点画像）卡片
import { userDataDir } from './../core/paths.js'; // R10-WP4：数据目录展示统一走 paths.js（稳定 UID）

// 2026-12-29 round2 需求：「今日三件事」已按用户要求删除（renderTodayTasks 移除）。
// 首页问候语按当前时间显示（写死的 "Good evening" 不再固定）
// P2-2 用户名可编辑：点头像/名字即可改名（存 localStorage，侧边栏与首页同步）
export { USER_KEY }; // FE-01：lingoleap:user
export function loadUser() {
  try { return JSON.parse(localStorage.getItem(USER_KEY) || '{}'); }
  catch (_) { return {}; }
}
export function saveUser(obj) { localStorage.setItem(USER_KEY, JSON.stringify(obj)); }
export function applyUserToUI() {
  const u = loadUser();
  const a = getAuth();   // FIX-11：展示规则统一为「账户名」优先（本地昵称仅作离线兜底）
  const name = (a && a.name) || u.name || '';
  const nameEl = document.getElementById('user-name');
  const avatarEl = document.getElementById('avatar');
  const editBtn = document.getElementById('btn-edit-user');
  if (name && nameEl) nameEl.textContent = name;
  if (name && avatarEl) avatarEl.textContent = name[0].toUpperCase();
  // R10-WP4：路径一律用稳定 UID（js/core/paths.js），昵称只作展示标签——
  // 改名不迁移目录，路径不回退为 <当前用户> / <你的用户名> 占位符
  const uid = a && a.id ? a.id : 'u_default'; // 无登录态时后端落盘目录即 u_default
  ['cur-user-dir', 'cur-user-backup', 'cur-user-about'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.textContent = uid;
  });
  const labelEl = document.getElementById('cur-user-label');
  if (labelEl) labelEl.textContent = name ? `（昵称：${name}）` : '';
  const locEl = document.getElementById('about-data-loc');
  if (locEl) locEl.textContent = userDataDir(a);
}
// 产品建议 3.5：改名走统一弹窗组件（不再用原生 prompt），两个入口共用
export function openRenameModal() {
  const curName = document.getElementById('user-name').textContent;
  openModal({
    title: '✏️ 重命名账户',
    bodyHtml: `<input class="text-input" id="rename-input" value="${esc(curName)}" maxlength="20" placeholder="输入用户名（最多 20 字）">`,
    okText: '保存',
    // FIX-11：改名同步后端（PATCH /api/users/{id}，仅本人）；成功后更新登录态+本地昵称；
    // 失败（重名等）toast 具体错误并保持弹窗打开（invalidMsg:false 避免重复提示）
    onConfirm: async v => {
      if (!v) { toast('⚠️ 用户名不能为空', 'error'); return false; }
      const a = getAuth();
      if (!a || !a.id) {
        // 无登录态（后端离线降级）：只改本地昵称
        const obj = loadUser();
        obj.name = v; obj.level = obj.level || '1';
        saveUser(obj);
        applyUserToUI(); refreshHomeTitle();
        toast('✅ 用户名已更新（本地）', 'success');
        return true;
      }
      try {
        const r = await fetch(`/api/users/${encodeURIComponent(a.id)}`, {
          method: 'PATCH', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: v }), signal: AbortSignal.timeout(TIMEOUT.health),
        });
        const d = await r.json().catch(() => ({}));
        if (r.ok && d.ok) {
          saveAuth({ ...getAuth(), name: d.name || v });
          const obj = loadUser();
          obj.name = v; obj.level = obj.level || '1';
          saveUser(obj);
          applyUserToUI(); refreshHomeTitle();
          toast('✅ 用户名已更新', 'success');
          return true;
        }
        toast('⚠️ ' + (d.error || `改名失败（${r.status}）`), 'error');
        return false;
      } catch (e) { toast('⚠️ ' + e.message, 'error'); return false; }
    },
    invalidMsg: false
  });
}
document.getElementById('btn-edit-user').addEventListener('click', openRenameModal);
// 头像点击也触发编辑（首字母随用户名首字母自动更新）
document.getElementById('avatar').addEventListener('click', openRenameModal);

// 2026-12-30 用户要求：侧边栏左下角用户处加「🔁 切换用户」——
// 列出后端用户注册表，点选目标用户 → POST /api/login → 存登录态 → 整页重载（换一套数据）
export async function openUserSwitchModal() {
  openModal({
    title: '🔁 切换用户',
    // 只读卡片（无 onConfirm）：列表内每个用户一个「切换」按钮，点选即登录并重载
    // v0.7.20（审计 F1）：弹窗内直接「＋ 新建用户」——无需先去设置页
    bodyHtml: '<div id="switch-user-list"><span class="chip">⬇ 读取中…</span></div>'
      + '<div id="switch-user-create" style="margin-top:10px"><button class="btn btn-ghost btn-sm" id="switch-user-create-btn">＋ 新建用户</button>'
      + ' <input id="switch-user-create-name" class="text-input" placeholder="新用户名（1~20 字）" maxlength="20" autocomplete="off" /></div>'
      + '<div class="modal-hint" style="font-size:var(--fs-xs);color:var(--text-dim);margin-top:8px">切换后页面会重新加载，之后所有操作都在新用户的数据上进行。</div>',
  });
  const box = document.querySelector('#modal-mask #switch-user-list');
  if (!box) return;
  let users = [];
  try {
    const r = await fetch('/api/users', { signal: AbortSignal.timeout(TIMEOUT.health) });
    if (!r.ok) throw new Error(String(r.status));
    users = (await r.json()).users || [];
  } catch (_) {
    box.innerHTML = '<div class="empty-tip">⚠️ 后端未连接，用户列表不可用（单机降级模式）。</div>';
    return;
  }
  const a = getAuth();
  if (!users.length) { box.innerHTML = '<div class="empty-tip">还没有用户，请先到设置 → 数据页新建。</div>'; return; }
  const rows = users.map(u => {
    const isCur = a && u.id === a.id;
    const nm = esc(u.name || u.id);
    const tag = u.isDefault ? ' <span class="chip">默认</span>' : '';
    const btn = isCur
      ? '<span class="chip">当前登录</span>'
      : `<button class="btn btn-ghost btn-sm" data-uid="${esc(u.id)}">${nm} → 切换</button>`;
    return `<div class="set-row" style="margin-bottom:6px"><div><div class="set-name">${nm}${tag}</div></div>${btn}</div>`;
  }).join('');
  box.innerHTML = rows;
  box.addEventListener('click', async e => {
    const btn = e.target.closest('button[data-uid]');
    if (!btn || btn.disabled) return;
    btn.disabled = true; btn.textContent = '切换中…';
    try {
      const r = await fetch('/api/login', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, // FIX-08 护栏
        body: JSON.stringify({ userId: btn.dataset.uid }), signal: AbortSignal.timeout(TIMEOUT.health),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.error || `登录失败（${r.status}）`);
      saveAuth({ id: d.userId, name: d.name || d.userId, token: d.token });
      toast(`✅ 已切换到用户 ${d.name || d.userId}，正在刷新页面…`, 'success');
      setTimeout(() => location.reload(), 800);
    } catch (err) {
      btn.disabled = false; btn.textContent = '切换';
      toast('⚠️ ' + err.message, 'error');
    }
  });
  // v0.7.20（审计 F1）：新建并登录——与设置页共用 createUserAndLogin
  const createBtn = document.getElementById('switch-user-create-btn');
  if (createBtn) createBtn.addEventListener('click', async () => {
    const name = (document.getElementById('switch-user-create-name') || {}).value?.trim();
    if (!name) { toast('请输入用户名（1~20 字）', 'error'); return; }
    createBtn.disabled = true; createBtn.textContent = '创建中…';
    try {
      const d = await createUserAndLogin(name);
      toast(`✅ 已创建并登录用户 ${d.name}，正在刷新页面…`, 'success');
      setTimeout(() => location.reload(), 800);
    } catch (err) {
      createBtn.disabled = false; createBtn.textContent = '＋ 新建用户';
      toast('⚠️ ' + err.message, 'error');
    }
  });
}
document.getElementById('btn-switch-user').addEventListener('click', openUserSwitchModal);
// 首页问候语按当前时间显示（写死的 "Good evening" 不再固定）
export function refreshHomeTitle() {
  const h1 = document.querySelector('#page-home h1');
  const a = getAuth();   // FIX-11：账户名（登录态）优先，本地昵称次之，最后 Learner
  const u = loadUser();
  const name = (a && a.name) || u.name || '同学';
  if (!h1) return;
  const h = new Date().getHours();
  const greet = h < 12 ? 'Good morning' : (h < 18 ? 'Good afternoon' : 'Good evening');
  h1.textContent = `${greet}, ${name} 👋`;
}
// 首页课程卡片渲染（沿用课程数据源）
// 产品建议 2.1.3：「换一批」——从「未开始（不足 6 门则放宽到未完成）」的课程里
// 按「难度匹配用户等级」轮转挑选，纯前端过滤，homeOffset 每次点击 +6 循环轮换
export let homeOffset = 0;
export function userLevelTag() {
  const u = loadUser();
  const t = String(u.levelText || '').toLowerCase();
  if (/^a[12]/.test(t)) return 'beginner';
  if (/^b[12]/.test(t)) return 'intermediate';
  if (/^c[12]/.test(t)) return 'advanced';
  const lv = parseInt(u.level || '3', 10); // 兜底按 Level 数字映射
  return lv <= 2 ? 'beginner' : (lv <= 4 ? 'intermediate' : 'advanced');
}
export function renderHome() {
  // 审查修复（中-6）：进度表一次 parse，所有课程卡复用同一个 day 对象
  const day = loadLocalProgress().day || {};
  const notStarted = courses.filter(c => courseProgressStats(c, day).done === 0);
  const pool = notStarted.length >= 6
    ? notStarted
    : courses.filter(c => courseProgressStats(c, day).done < (c.lessons || []).length);
  const base = (pool.length ? pool : courses);
  const pref = userLevelTag();
  const ordered = base.filter(c => c.tag === pref).concat(base.filter(c => c.tag !== pref));
  const n = Math.min(6, ordered.length);
  const maxOff = Math.max(0, ordered.length - n);
  const off = maxOff > 0 ? homeOffset % (maxOff + 1) : 0;
  const rot = ordered.slice(off).concat(ordered.slice(0, off));
  const list = rot.slice(0, 6);
  // 推荐卡也用全量原始下标；点卡片跳到课程页后直接打开详情抽屉
  homeCourses.innerHTML = list.map(c => courseCard(c, courses.indexOf(c))).join('');
  bindCourseClicks();
  updateVocabSub();
}
// 产品建议 2.1.3：推荐课程「换一批」——homeOffset +6 轮转（纯前端过滤，零后端改动）
export const btnShuffle = document.getElementById('btn-shuffle');
if (btnShuffle) btnShuffle.addEventListener('click', () => {
  homeOffset += 6;
  renderHome();
  toast('🔄 已换一批推荐课程', 'info');
});
// 产品建议 2.1.4：首访引导卡——没聊过天也没做过任何学习记录时显示「三步上手」，
// 首次聊天后标记已上手，之后隐藏（hero 区常显）
export { VISITED_KEY }; // FE-01：lingoleap-visited
// BUG-05：引导卡状态以后端 /api/progress 为准（与学习数据同源，换设备/清缓存不失忆）；
// localStorage 的 visited 标记与本地缓存仅作后端不可用时的离线兜底
// 2026-12-31：visited 标记按登录用户隔离（旧版全局共用一个 key，切换用户后新用户永远看不到引导卡）
function visitedKey() {
  const a = getAuth();
  return VISITED_KEY + ':' + ((a && a.id) || 'local');
}
// 2026-12-31 用户需求：卡片顶部实时标注 LLM / STT / TTS 三类模型是否已下载
//（GET /api/models，按 kind 归组；后端离线或读取失败 → 状态行隐藏，不影响卡片本身）
// 2026-12-31（P0-3）：LLM 细分三态——运行中 / 已下载未启用 / 待下载（下载≠加载）
async function renderFirstVisitModels() {
  const box = document.getElementById('firstvisit-models');
  if (!box) return;
  try {
    const [r, rc] = await Promise.all([
      fetch('/api/models', { signal: AbortSignal.timeout(TIMEOUT.modelsStatus) }),
      fetch('/api/runtime/model-config', { signal: AbortSignal.timeout(TIMEOUT.modelsStatus) }).catch(() => null),
    ]);
    if (!r.ok) throw new Error(String(r.status));
    const models = (await r.json()).models || [];
    let running = '';
    if (rc && rc.ok) { try { const rcd = await rc.json(); running = (rcd.running && rcd.running.alias) || ''; } catch (_) {} }
    const LABEL = { llm: '💬 对话模型 LLM', stt: '🎤 语音识别 STT', tts: '🔊 语音模型 TTS' };
    let greens = 0;
    const chips = Object.keys(LABEL).map(k => {
      const ok = models.some(m => m.kind === k && m.installed);
      if (k === 'llm') {
        if (running) { greens += 1; return `<span class="chip ok">${LABEL[k]} ✅ 运行中（${esc(running)}）</span>`; }
        if (ok) return `<span class="chip warn">${LABEL[k]} ⬇️ 已下载未启用（点卡片/体检向导的「▶ 立即启用」）</span>`;
        return `<span class="chip warn">${LABEL[k]} ⬇️ 待下载</span>`;
      }
      if (ok) greens += 1;
      return `<span class="chip${ok ? ' ok' : ' warn'}">${LABEL[k]} ${ok ? '✅ 已就绪' : '⬇️ 待下载'}</span>`;
    }).join(' ');
    box.innerHTML = '<div class="fv-model-note">模型准备情况：</div>' + chips;
    box.hidden = false;
    // FIX-R9-WP9#10（v0.7.16）：返回「三 chip 全绿」供 refreshFirstVisit 折叠引导卡
    return greens === 3;
  } catch (_) { box.hidden = true; box.innerHTML = ''; }
}
export async function refreshFirstVisit() {
  const card = document.getElementById('firstvisit-card');
  const hero = document.getElementById('hero-row');
  if (!card) return;
  let visited = localStorage.getItem(visitedKey()) === '1';
  if (backendOnline && !visited) {
    try {
      const r = await fetch('/api/progress', { signal: AbortSignal.timeout(TIMEOUT.progress) });
      if (r.ok) {
        const day = ((await r.json()).progress || {}).day || {};
        // 后端有任何学习记录（分钟/轮数/词组/课时完成/打卡）→ 视为已上手，不再显示引导卡
        const hasLearning = (day.mins || 0) > 0 || (day.rounds || 0) > 0 || (day.sets || 0) > 0
          || Object.keys(day.lessons || {}).length > 0
          || (((day.streak || {}).days || []).length > 0);
        if (hasLearning) visited = true;
      }
    } catch (_) { /* 后端读失败 → 走离线兜底 */ }
  }
  if (!visited) {
    // 离线兜底：本地缓存里有任何学习记录也视为已上手
    const local = loadLocalProgress().day || {};
    if ((local.mins || 0) + (local.rounds || 0) + (local.sets || 0) > 0
      || Object.keys(local.lessons || {}).length > 0) visited = true;
  }
  card.style.display = visited ? 'none' : 'flex';
  if (hero) hero.style.display = visited ? '' : 'none'; // 首访时 hero 换成引导卡（文档 2.1.4）
  // FIX-R9-WP9#10（v0.7.16）：三类模型 chip 全绿时四步卡不再占首屏——
  // 折叠为一行摘要条「✅ 模型已就绪 · 开始对话 →」，hero 重新显示；
  // 四步文案仍在「🩺 体检向导」里可查
  // 2027-01-02 修复「首页没模型提示」：原来用 backendOnline 门控——checkBackend 的
  // /api/health 探测一旦超时（慢机器/后端还在预热），模型状态行永远不渲染。
  // renderFirstVisitModels 自身失败时会隐藏状态行，无需外部门控：首访用户始终尝试渲染。
  if (!visited) {
    const allGreen = await renderFirstVisitModels();
    if (allGreen) {
      card.innerHTML = '<div class="fv-ready-bar"><span class="chip ok">✅ 模型已就绪</span>'
        + '<button class="btn btn-primary btn-sm" id="fv-go">开始对话 →</button></div>';
      const go = card.querySelector('#fv-go');
      if (go) go.addEventListener('click', () => { location.hash = '#chat'; });
      if (hero) hero.style.display = '';
    }
  }
}
export function markVisited() { localStorage.setItem(visitedKey(), '1'); refreshFirstVisit(); }

// ---------- round2 每日一句（P3）----------
// hero 下方卡片：GET /api/daily 按 dayOfYear 取句（后端 data/daily_sentences.json 轮转）；
// 🔊 听 = TTS 朗读（命中缓存响应带 X-TTS-Cache: hit）；🎤 跟读比对 = 录音 → /api/score
// FE-16（pm-round3 M2）：卡片上移加大 + 「🔄 换一句」（/api/daily?offset=N 当天轮播，跨天归零）
// + 「＋ 加入生词本」（已在生词本则预禁用，防重复）
let dailyOffset = 0;   // 当天「换一句」的偏移量（跨天重置为 0）
let dailyDate = '';    // 上次取句对应的日期（/api/daily 返回的 date 字段）
// NF-06（pm-round3 M4）：加载失败不再静默隐藏——卡片显示「⚠️ 加载失败 + ↻ 重试」，
// 后端未连接（离线模式）仍保持整卡隐藏（与页面其它后端依赖一致）
function showDailyFail() {
  const card = document.getElementById('daily-card');
  if (!card) return;
  const fail = document.getElementById('daily-fail');
  if (fail) fail.hidden = false;
  // 内容/操作区藏起来，只留失败提示与重试按钮
  for (const id of ['daily-en', 'daily-zh', 'daily-tip', 'daily-scene']) {
    const el = document.getElementById(id);
    if (el) el.hidden = true;
  }
  const acts = card.querySelector('.daily-actions');
  if (acts) acts.hidden = true;
  const score = document.getElementById('daily-score');
  if (score) { score.textContent = ''; score.hidden = true; }
  card.hidden = false;
}
function hideDailyFail() {
  const fail = document.getElementById('daily-fail');
  if (fail) fail.hidden = true;
  for (const id of ['daily-en', 'daily-zh', 'daily-tip', 'daily-scene']) {
    const el = document.getElementById(id);
    if (el) el.hidden = false;
  }
  const card = document.getElementById('daily-card');
  const acts = card && card.querySelector('.daily-actions');
  if (acts) acts.hidden = false;
  const score = document.getElementById('daily-score');
  if (score) score.hidden = false;
}
export async function refreshDailySentence() {
  const card = document.getElementById('daily-card');
  if (!card) return;
  if (!backendOnline) { card.hidden = true; return; }
  try {
    const r = await fetch(`/api/daily${dailyOffset ? `?offset=${dailyOffset}` : ''}`, { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (!r.ok) throw new Error(`daily ${r.status}`); // NF-06：失败走重试提示，不再静默隐藏
    const d = await r.json();
    dailyDate = d.date || '';
    document.getElementById('daily-scene').textContent = d.scene ? d.scene : '';
    document.getElementById('daily-en').textContent = d.en || '';
    document.getElementById('daily-zh').textContent = d.zh || '';
    document.getElementById('daily-tip').textContent = d.tip ? '💡 ' + d.tip : '';
    hideDailyFail();
    card.hidden = false;
    // 「＋ 加入生词本」按钮状态随换句刷新（新句未收录 → 恢复可用）
    const wordBtn = document.getElementById('daily-word');
    if (wordBtn) {
      const en = (d.en || '').trim();
      const dup = !en || (loadWb().items || []).some(i => String(i.w || '').trim().toLowerCase() === en.toLowerCase());
      wordBtn.disabled = dup;
      wordBtn.textContent = dup ? '✓ 已在生词本' : '＋ 加入生词本';
    }
  } catch (_) { showDailyFail(); } // NF-06：失败显示提示 + 重试按钮
}
// NF-06：↻ 重试——重新取句（成功则恢复卡片内容并隐藏失败提示）
const dailyRetryBtn = document.getElementById('daily-retry');
if (dailyRetryBtn) dailyRetryBtn.addEventListener('click', () => { refreshDailySentence(); });
const dailyListenBtn = document.getElementById('daily-listen');
// FE-12/FE-13：朗读按钮走 ttsSpeakBtn（合成中 → 播放跳动条 → 回落）
if (dailyListenBtn) dailyListenBtn.addEventListener('click', () => {
  const t = document.getElementById('daily-en').textContent.trim();
  if (t) ttsSpeakBtn(dailyListenBtn, t);
});
const dailyShadowBtn = document.getElementById('daily-shadow');
if (dailyShadowBtn) dailyShadowBtn.addEventListener('click', () => {
  const t = document.getElementById('daily-en').textContent.trim();
  if (!t) return;
  const render = d => attachScorePanel(document.getElementById('daily-score'), d, { onRerecord: () => recordAndScore(dailyShadowBtn, document.getElementById('daily-en').textContent.trim(), render) });
  recordAndScore(dailyShadowBtn, t, render);
});
// FE-16：🔄 换一句——当天内 offset 轮播（后端 /api/daily?offset=N）；跨天停留时归零重新按日期取句
const dailyNextBtn = document.getElementById('daily-next');
if (dailyNextBtn) dailyNextBtn.addEventListener('click', () => {
  const today = fmtLocalDate(new Date());
  if (dailyDate !== today) dailyOffset = 0; // 跨天：偏移量清零，回到「今天的句子」再往后换
  dailyOffset += 1;
  refreshDailySentence();
  toast('🔄 已换一句', 'info');
});
// FE-16：＋ 加入生词本——整句入册（英文为词条、中文为释义），加入后按钮禁用防重复
const dailyWordBtn = document.getElementById('daily-word');
if (dailyWordBtn) dailyWordBtn.addEventListener('click', () => {
  const en = document.getElementById('daily-en').textContent.trim();
  const zh = document.getElementById('daily-zh').textContent.trim();
  if (!en) return;
  wbAddWord({ w: en, p: '', m: zh, c: zh, e: en, cat: 'daily' });
  dailyWordBtn.textContent = '✓ 已加入';
  dailyWordBtn.disabled = true;
  toast('已把这句加入生词本', 'success');
});

// ---------- F-01（评审文档）今日学习任务清单 ----------
// GET /api/today-plan（后端按 progress/reviews/vocab 同源组装「现在该做什么」）；
// 行点击 = location.hash 跳转（hashchange → goto，与侧边栏导航同一路径）；
// 后端离线 / 请求失败 / 无任务时整卡隐藏（与首页其它后端依赖卡一致）
const TODAY_ICONS = { vocab: '📖', listen: '🎧', chat: '💬', time: '⏱️' };
// FIX-16：目标分钟与设置页同源（loadVoiceSettings().goal 是 0/1/2 档位索引）
const GOAL_MINS = [10, 25, 45];
function goalMins() {
  const idx = Math.min(Math.max(Number(loadVoiceSettings().goal) || 0, 0), GOAL_MINS.length - 1);
  return GOAL_MINS[idx];
}
export async function refreshTodayPlan() {
  const card = document.getElementById('today-plan-card');
  if (!card) return;
  if (!backendOnline) { card.hidden = true; return; }
  try {
    const r = await fetch(`/api/today-plan?goal=${goalMins()}`, { signal: AbortSignal.timeout(TIMEOUT.progress) });
    if (!r.ok) throw new Error(`today-plan ${r.status}`);
    const d = await r.json();
    const items = d.items || [];
    const list = document.getElementById('today-plan-items');
    const count = document.getElementById('today-plan-count');
    const doneBanner = document.getElementById('today-plan-done');
    if (!items.length) { card.hidden = true; return; }
    if (count) count.textContent = `已完成 ${d.completed || 0} / ${items.length}`;
    list.innerHTML = items.map(it => {
      const target = Math.max(Number(it.target) || 0, 1);
      const done = Math.min(Number(it.done) || 0, target);
      const pct = Math.round(100 * done / target);
      const finished = done >= target;
      return `<div class="today-plan-item${finished ? ' done' : ''}" data-cta="${esc(it.cta || '')}" data-item="${esc(it.id || '')}" role="button" tabindex="0" aria-label="${esc(it.title)}，已完成 ${done}，共 ${target}${finished ? '（已完成）' : ''}">` +
        `<span class="tp-icon">${TODAY_ICONS[it.type] || '✅'}</span>` +
        `<span class="tp-title">${esc(it.title)}</span>` +
        `<span class="tp-bar"><i style="width:${pct}%"></i></span>` +
        `<span class="tp-frac">${done}/${target}</span>` +
        `${finished ? '<span class="tp-check">✓</span>' : ''}` +
        `</div>`;
    }).join('');
    list.querySelectorAll('.today-plan-item').forEach(el => {
      const go = () => {
        const cta = String(el.dataset.cta || '').replace(/^#/, '');
        if (cta) location.hash = cta; // main.js hashchange 守卫：已在该页时不会重入
        // FIX-16：错题任务点击 → 跳词汇页并自动弹出错题本列表（openMistakesModal 自含 modal，不依赖页面 DOM）
        if (el.dataset.item === 'mistakes_due') openMistakesModal();
      };
      el.addEventListener('click', go);
      el.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); } });
    });
    doneBanner.hidden = (d.completed || 0) < items.length;
    card.hidden = false;
  } catch (e) {
    console.warn('[today-plan] 加载失败，卡片隐藏', e);
    card.hidden = true;
  }
}

// 首页初始渲染（后端状态检测后）
export async function initHome() {
  // 检测后端在线状态（决定 reportProgress 走后端还是降级）
  setBackendOnline(await checkBackend());
  // 2026-12-31 修复「引导卡有时不出现」：refreshFirstVisit 原来排在这一串 await 的末尾，
  // loadData()/refreshSrsDue() 任一抛错它就不会执行，卡片一直 display:none。
  // 引导卡不依赖课程数据，提前评估（异步不 await，不阻塞首屏）。
  refreshFirstVisit();
  await loadData();
  await refreshSrsDue(); // 拉一次 SRS 到期状态，侧边栏词汇卡角标要用
  renderHome();
  refreshHomeProgress();
  refreshHomeTitle();
  refreshDailySentence(); // round2 每日一句（失败静默，卡片保持隐藏）
  refreshTodayPlan();     // F-01：今日学习任务清单（后端离线时整卡隐藏）
  refreshFocus();         // FEAT-02：今日重点 2.0（弱点画像；无信号显示引导文案，离线整卡隐藏）
}
// H-01：课程页初始渲染已并入 loadData()（数据就绪后 renderCoursesPage()），不再单独起 IIFE
export let homeProgressData = null; // 最近一次 /api/progress 的 progress 对象（周点阵/热力图共用）
// ESM import 绑定只读：progress.js 不能直接 `homeProgressData = data`，走这个 setter
export function setHomeProgressData(d) { homeProgressData = d; }
export function renderWeekDots(progressData, target) {
  const el = document.getElementById('week-dots');
  if (!el) return;
  const hist = (progressData && progressData.history) || {};
  // 评审BUG-07（P1-2）：点阵只认 progress.history 的真实记录——
  // 旧版用本地 streak 兜底把「打卡日」标成目标分钟（凭空 25 分钟），已删除
  const today = fmtLocalDate(new Date());
  const cells = [];
  for (let i = 6; i >= 0; i--) {
    const d = new Date(); d.setDate(d.getDate() - i);
    const key = fmtLocalDate(d);
    const rec = hist[key];
    const mins = rec ? (rec.mins || 0) : 0;
    let cls = 'week-dot';
    if (mins >= target && mins > 0) cls += ' ok';
    else if (mins > 0) cls += ' hollow';
    else cls += ' none';
    if (key === today) cls += ' today'; // 今天加外圈
    cells.push(`<span class="${cls.trim()}" title="${key}：${mins ? mins + ' 分钟' : '无记录'}"></span>`);
  }
  el.innerHTML = cells.join('') + '<span class="week-dot-label">最近 7 天 · 点击查看 12 周热力图</span>';
  el.style.display = 'flex';
  el.onclick = () => openHeatmap(progressData, target);
  el.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openHeatmap(progressData, target); } };
}
// 12 周 × 7 热力图弹窗（按周一对齐，最后一格是今天；颜色深浅随达标程度）
export function openHeatmap(progressData, target) {
  const hist = (progressData && progressData.history) || {};
  // 评审BUG-07：热力图同样只认 history 真实记录（去掉 streak 兜底）
  const now = new Date();
  const todayKey = fmtLocalDate(now);
  const dow = (now.getDay() + 6) % 7; // 0=周一
  const monday = new Date(now); monday.setDate(now.getDate() - dow);
  const start = new Date(monday); start.setDate(monday.getDate() - 7 * 11); // 往前推 11 周
  const cellsHtml = [];
  for (let i = 0; i < 84; i++) {
    const d = new Date(start); d.setDate(start.getDate() + i);
    const key = fmtLocalDate(d);
    const rec = hist[key];
    const mins = rec ? (rec.mins || 0) : 0;
    let lv = 0;
    if (mins >= target) lv = 3;
    else if (mins >= Math.ceil(target / 2)) lv = 2;
    else if (mins > 0) lv = 1;
    const isToday = key === todayKey;
    const future = d.getTime() > now.getTime();
    const tip = future ? `${key}（未来）` : `${key}：${mins ? mins + ' 分钟' : '无记录'}`;
    cellsHtml.push(`<div class="heat-cell${lv ? ' l' + lv : ''}${isToday ? ' today' : ''}" title="${esc(tip)}"></div>`);
  }
  openModal({
    title: '🗓️ 学习热力图（最近 12 周）',
    bodyHtml: `<div class="heatmap">${cellsHtml.join('')}</div>
      <div class="heat-legend">每日目标 ${target} 分钟 · 越亮越达标 · 灰=无记录 · 外圈=今天</div>`,
  });
}
// streak 来自 localStorage 'lingoleap-streak' 的日期记录（按 day.date 累加）

// ---------- F4（2026-12-30，docs/04 阶段 F4）：页面自注册进入钩子 ----------
// 内容 = main.js goto() 原 home 相关两块逐字搬运，顺序不变（错误隔离口径不变）
export const pageHook = {
  id: 'home',
  enter() {
    // FIX-11：进首页时重放 SRS 上报失败队列（后端离线时攒着，恢复后自动同步）
    try { replaySrsQueue(); } catch (e) { console.error(e); }
    // round2 每日一句：回到首页时重新取今日句（跨天停留时也能换句）
    try { refreshDailySentence(); } catch (e) { console.error(e); }
    // F-01：回到首页时同步刷新今日任务清单进度（做完一项回来即更新）
    try { refreshTodayPlan(); } catch (e) { console.error(e); }
    // FEAT-02：回到首页时刷新今日重点（打卡后回来即置灰打勾）
    try { refreshFocus(); } catch (e) { console.error(e); }
    // 2026-12-31：回到首页时重新评估引导卡（原来只在启动时评估一次，
    // 启动序列出错或切换用户后卡片可能一直不出现）
    try { refreshFirstVisit(); } catch (e) { console.error(e); }
  },
};