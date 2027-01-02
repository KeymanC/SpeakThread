/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { esc, openModal, setNotice, toast } from './../core/dom.js';
import { WORDBOOK_KEY } from './../core/store.js';
import { notifyStateWrite } from './../core/stateSync.js'; // R12（v0.7.24）：写后 300ms 防抖推服务端
import { goto, refreshNavBadges } from './../main.js';
import { history, input } from '././chat.js';
import { findVocab, startReview, vocab } from '././vocab.js';
import { refreshHomeProgress } from './../services/progress.js';
import { loadReview, refreshSrsDue, saveReview, srsRecord, srsReset } from './../services/srs.js';
import { ttsSpeak } from './../services/tts.js';

// ---------- F-4 生词本数据（localStorage 'lingoleap:wordbook'，FE-01 命名空间）----------
// 「不认识」按钮把词记进生词本，生词本页渲染词列表
export { WORDBOOK_KEY };
export function loadWb() {
  try { return JSON.parse(localStorage.getItem(WORDBOOK_KEY) || '{}'); }
  catch (_) { return {}; }
}
export function saveWb(obj) { localStorage.setItem(WORDBOOK_KEY, JSON.stringify(obj)); notifyStateWrite(); } // R12（v0.7.24）：生词本入 /api/state 同步
// 产品建议 1.3：加入生词本统一入口（课后小测答错等场景复用）
// FIX-R7-11（v0.7.14）：未传 count → 0 + src:'collect'（主动收藏 ≠ 不认识）；
// 已存在同词时保持原 count 不重置（只补 src，若原来没有）
export function wbAddWord(wordOrItem) {
  const item = typeof wordOrItem === 'string' ? { w: wordOrItem, c: '', p: '', e: '', cat: 'daily', count: 1 } : wordOrItem;
  const w = String(item.w || '').trim();
  if (!w) return;
  const wb = loadWb();
  const items = wb.items || [];
  const idx2 = items.findIndex(i => String(i.w || '').toLowerCase() === w.toLowerCase());
  if (idx2 >= 0) {
    // FIX-R7-11：已有词条不重置既有 count（保持原值）
    items[idx2].src = items[idx2].src || (item.src || 'collect');
    // v0.7.25（审计 N5）：语境句入生词本——已有词条缺 contextSentence 且本次带语境 → 补上
    const ctx = String(item.contextSentence || '').trim().slice(0, 200);
    if (ctx && !String(items[idx2].contextSentence || '').trim()) items[idx2].contextSentence = ctx;
  } else {
    items.push({ ...item, w, count: Number(item.count) || 0, src: item.src || 'collect' });
  }
  wb.items = items;
  saveWb(wb);
}
export let wbCat = 'all'; // 生词本分类筛选（与生词本词条的 cat 一致）
export let wbQuery = '';  // 产品建议 1.5：生词本搜索关键词（须在 renderWordbook 首次调用前声明，防 TDZ）
export const wbFilter = document.getElementById('wb-cat-filter');
wbFilter.querySelectorAll('.fchip').forEach(el =>
  el.addEventListener('click', () => {
    wbFilter.querySelectorAll('.fchip').forEach(c => c.classList.remove('active'));
    el.classList.add('active');
    wbCat = el.dataset.cat;
    renderWordbook();
  }));
// 生词本词条来源：生词本 items（loadWb），与 vocab.json 的 cat 对齐
// W-02：分类代码 → 中文标签（vocab.json 有 5 个 cat：daily/travel/work/study/life）
export const CAT_LABEL = { daily: '日常', travel: '旅行', work: '职场', study: '学习', life: '生活' };
export function renderWordbook() {
  const wb = loadWb();
  const items = (wb.items || []).map(i => {
    // W-01：旧数据迁移（读时回填，不改写旧 key 格式）——
    // FIX-23（评审：同一词两套音标）：vocab.json 是权威单源——释义/音标/例句/分类
    // 一律优先取词库；旧缓存里 3B 查词留下的失真值只在词库查不到时兜底
    const vb = findVocab(i.w); // 审查修复（中-6）：Map 索引替代线性 find
    return { ...i,
      c: (vb && vb.m) || i.c || '',
      p: (vb && vb.p) || i.p || '',
      e: (vb && vb.e) || i.e || '',
      cat: (vb && vb.cat) || i.cat || 'daily' };
  });
  // 产品建议 1.5：分类 + 搜索双过滤（搜索匹配 词/释义/例句，不区分大小写）
  const base = wbCat === 'all' ? items : items.filter(i => i.cat === wbCat);
  const list = wbQuery
    ? base.filter(i =>
        String(i.w || '').toLowerCase().includes(wbQuery) ||
        String(i.c || '').toLowerCase().includes(wbQuery) ||
        String(i.e || '').toLowerCase().includes(wbQuery))
    : base;
  const wbList = document.getElementById('wb-list');
  if (wbList) {
    wbList.innerHTML = list.length
      ? list.map(i => `
        <!-- S-1：加独立 🔊 按钮（与词汇卡交互一致），整卡点击朗读保留 -->
        <div class="wb-card" data-word="${esc(i.w)}" title="点击朗读">
          <div class="wb-head">
            <span class="wb-word">${esc(i.w)}</span>
            <span class="wb-count">${(() => { const cnt = Number(i.count) || 0; return cnt > 0 ? `${cnt} 次不认识` : '主动收藏'; })()}</span>
            <button class="btn btn-ghost btn-sm wb-say" data-word="${esc(i.w)}" title="朗读发音">🔊</button>
          </div>
          <div class="wb-meaning">${esc(i.c || '')}</div>
          <div class="wb-example">${esc(i.e || '')}</div>
          ${i.contextSentence ? `<div class="wb-context">💬 ${esc(i.contextSentence)}<button class="btn btn-ghost btn-sm wb-say-ctx" data-ctx="${esc(i.contextSentence)}" title="朗读这个语境句">🔊</button></div>` : ''}
          <div class="wb-cat-tag">${esc(CAT_LABEL[i.cat] || i.cat)}</div>
          <!-- W-03：删除 / 已掌握（stopPropagation，不触发词条朗读） -->
          <div class="wb-actions">
            <button class="btn btn-ghost btn-sm wb-known" data-word="${esc(i.w)}">✅ 已掌握</button>
            <button class="btn btn-ghost btn-sm wb-del" data-word="${esc(i.w)}">🗑️ 删除</button>
          </div>
        </div>`).join('')
      // FIX-R9-WP9#7（v0.7.16）：区分两种空——生词本本身为空 vs 筛选无结果
      : (items.length === 0
          ? '<div class="empty-tip">生词本还是空的：在对话里点单词 → 加入生词本，或在词卡上点 ☆ 收藏。📖</div>'
          : '<div class="empty-tip">没有匹配的生词，换个分类或清空搜索试试 🐾</div>');
    // 点击词条 → 走 /api/tts/speak 朗读发音（ttsSpeak 内部走后端合成音频）
    wbList.querySelectorAll('.wb-card').forEach(c =>
      c.addEventListener('click', () => ttsSpeak(c.dataset.word)));
    // S-1：独立 🔊 按钮（stopPropagation 避免整卡点击触发两次朗读）
    wbList.querySelectorAll('.wb-say').forEach(b =>
      b.addEventListener('click', e => {
        e.stopPropagation();
        ttsSpeak(b.dataset.word);
      }));
    // v0.7.25（审计 N5）：语境句朗读按钮——播的是整句，不是单词
    wbList.querySelectorAll('.wb-say-ctx').forEach(b =>
      b.addEventListener('click', e => {
        e.stopPropagation();
        ttsSpeak(b.dataset.ctx);
      }));
    // W-03 + FIX-11：删除词条——弹两选一「只移出生词本 / 同时重置复习记录」
    wbList.querySelectorAll('.wb-del').forEach(b =>
      b.addEventListener('click', e => {
        e.stopPropagation();
        const word = b.dataset.word;
        const removeFromWb = () => {
          const cur = loadWb();
          cur.items = (cur.items || []).filter(i => i.w !== word);
          saveWb(cur);
          const rv = loadReview();
          rv.unfamiliar = (rv.unfamiliar || []).filter(x => x !== word);
          saveReview(rv);
        };
        openModal({
          title: `删除「${word}」`,
          bodyHtml: '<div class="modal-body">只从生词本移除，还是连同它的复习记录一起删（该词回到新词池）？</div>',
          onConfirm: null, // 两按钮走自定义分支，不用默认确认键
          onClose: () => {}
        });
        // openModal 无 onConfirm 时只有一个「关闭」键——这里改用自定义双按钮弹层
        const mask = document.getElementById('modal-mask');
        const card = mask && mask.querySelector('.modal-card');
        if (card) {
          const actions = card.querySelector('.modal-actions');
          if (actions) {
            actions.innerHTML =
              '<button class="btn btn-ghost btn-sm" data-wb-keep>只移出生词本</button>' +
              '<button class="btn btn-ghost btn-sm" data-wb-reset>同时重置复习记录</button>';
            const close = () => { mask.classList.remove('open'); mask.innerHTML = ''; };
            const keepBtn = actions.querySelector('[data-wb-keep]');
            keepBtn.addEventListener('click', async () => {
              removeFromWb();
              renderWordbook(); refreshNavBadges();
              toast(`「${word}」已移出生词本`, 'success');
              close(); keepBtn.focus();
            });
            const resetBtn = actions.querySelector('[data-wb-reset]');
            resetBtn.addEventListener('click', async () => {
              removeFromWb();
              const ok = await srsReset(word); // 后端删 SRS 记录，该词回到新词池
              renderWordbook(); await refreshSrsDue(); refreshHomeProgress(); refreshNavBadges();
              toast(ok ? `「${word}」已删除，复习记录已重置` : `「${word}」已移出生词本（SRS 重置失败，稍后重试）`, ok ? 'success' : 'warn');
              close(); resetBtn.focus();
            });
          }
        }
      }));
    // FIX-11（BUG-04/FE-08）：已掌握——移出生词本 + 通知后端 SRS（due 推后、level+1），
    // 失败入重试队列；角标/首页进度同步刷新
    wbList.querySelectorAll('.wb-known').forEach(b =>
      b.addEventListener('click', async e => {
        e.stopPropagation();
        const word = b.dataset.word;
        const cur = loadWb();
        cur.items = (cur.items || []).filter(i => i.w !== word);
        saveWb(cur);
        const rv = loadReview();
        rv.unfamiliar = (rv.unfamiliar || []).filter(x => x !== word);
        saveReview(rv);
        const ok = await srsRecord(word, 'know'); // ★ 通知后端：due 推后、level+1
        renderWordbook(); await refreshSrsDue(); refreshHomeProgress(); refreshNavBadges();
        toast(ok ? `「${word}」已标记掌握，复习计划已同步` : `「${word}」已从生词本移除（SRS 同步失败，稍后自动重试）`, ok ? 'success' : 'warn');
      }));
  }
  const sub = document.getElementById('wb-sub');
  if (sub) sub.textContent = wbQuery
    ? `搜出 ${list.length} 条 / 共 ${(wb.items || []).length} 条 · 点击词条即可朗读发音。`
    : `共 ${list.length} 个生词 · 点击词条或卡片上的 🔊 即可朗读发音。`; // S-1
  refreshNavBadges(); // P0-2：生词本增删后同步侧边栏角标
  // W-03：复习按钮计数随生词本总数更新
  const rb = document.getElementById('btn-review-wb');
  if (rb) rb.textContent = `🔁 复习生词本（${(wb.items || []).length}）`;
}
// 产品建议 1.5：生词本搜索框（实时过滤）+ 导出本册 JSON
export const wbSearchEl = document.getElementById('wb-search');
if (wbSearchEl) wbSearchEl.addEventListener('input', () => {
  wbQuery = wbSearchEl.value.trim().toLowerCase();
  renderWordbook();
});
export const wbExportBtn = document.getElementById('btn-wb-export');
if (wbExportBtn) wbExportBtn.addEventListener('click', () => {
  const items = (loadWb().items || []);
  if (!items.length) { setNotice('⚠️ 生词本是空的，没有可导出的词条。'); return; }
  const payload = {
    source: 'lingoleap-wordbook',
    exportedAt: new Date().toLocaleString('sv-SE'), // 本地时区（A-1 约定）
    total: items.length,
    items,
  };
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'wordbook.json';
  document.body.appendChild(a);
  a.click();
  URL.revokeObjectURL(url);
  setNotice(`✅ 已导出生词本 wordbook.json（${items.length} 条）。`);
});
// W-03：复习生词本入口——把生词本词条映射回 vocab 词条作为单轮复习队列（缺释义回填）
export const wbReviewBtn = document.getElementById('btn-review-wb');
if (wbReviewBtn) wbReviewBtn.addEventListener('click', () => {
  const wb = loadWb();
  const deck = (wb.items || []).map(i => {
    const vb = findVocab(i.w); // 审查修复（中-6）：Map 索引替代线性 find
    return vb || { w: i.w, p: i.p || '', m: i.c || '', e: i.e || '', cat: i.cat || 'daily' };
  }).filter(v => v && v.w);
  if (!deck.length) { setNotice('⚠️ 生词本是空的，没有可复习的词。'); return; }
  goto('vocab'); // 复习面板在词汇卡页
  startReview(deck);
});

// ---------- F-5 打卡天数（首页显示连续打卡 N 天）----------
// FEAT-01（M3）：打卡周点阵——最近 7 天每日达标情况（history 数据源）+ 12 周热力图弹窗

// ---------- F4（2026-12-30，docs/04 阶段 F4）：页面自注册进入钩子 ----------
// 内容 = main.js goto() 原 wordbook 块逐字搬运（错误隔离口径不变）
export const pageHook = {
  id: 'wordbook',
  enter() { try { renderWordbook(); } catch (e) { console.error(e); } },
};