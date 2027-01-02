/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { DELAY } from './api.js';

// FEAT-04：课程内搜索命中词高亮——renderCoursesPage 设 hlQuery，courseCard 渲染时套 <mark>
// ESM 的 import 绑定只读， courses.js 通过 setHlQuery() 写入
export let hlQuery = '';
export function setHlQuery(q) { hlQuery = String(q || ''); }
export function hl(text) {
  // 修复（2027-01-02 bug 狩猎）：旧版在 esc() 之后的文本上跑高亮正则——搜索词若恰好是
  // HTML 实体子串（如文本含 & → &amp;，搜 "a"/"amp"），高亮会套在不可见的实体字符上，
  // 产生假阳性并把实体拆断。现改为：在原文上匹配，逐段 esc 后再拼 <mark>。
  const raw = String(text == null ? '' : text);
  if (!hlQuery) return esc(raw);
  const q = hlQuery.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); // 查询词做正则转义（不再做 HTML 转义）
  try {
    const re = new RegExp(q, 'gi');
    let out = '', last = 0, m;
    while ((m = re.exec(raw))) {
      if (!m[0]) { re.lastIndex += 1; continue; } // 空匹配防护（双保险）
      out += esc(raw.slice(last, m.index)) + `<mark class="search-hl">${esc(m[0])}</mark>`;
      last = m.index + m[0].length;
    }
    return out + esc(raw.slice(last));
  } catch (_) { return esc(raw); }
}
// 不再单独维护「连续失败计数」，避免误判。

// 顶部提示条（模型离线等警告）——P1-1：底部居中不挡右上角按钮，带关闭按钮 + 10 秒自动消失
export function setNotice(html) {
  let bar = document.getElementById('notice-bar');
  if (!html) { if (bar) { clearTimeout(bar._timer); bar.remove(); } return; }
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'notice-bar';
    bar.className = 'notice-bar'; // 审查修复（低-11）：样式抽到 style.css，不再内联 cssText
    document.body.appendChild(bar);
  }
  bar.innerHTML = html + '<button class="notice-close" title="关闭提示">✕</button>';
  const btn = bar.querySelector('.notice-close');
  if (btn) btn.addEventListener('click', () => { clearTimeout(bar._timer); bar.remove(); });
  // 10 秒自动消失（可手动提前关闭）
  clearTimeout(bar._timer);
  bar._timer = setTimeout(() => bar.remove(), DELAY.noticeHide);
}

// 产品建议 3.4：统一 toast——顶部居中，success/info/error 三态，3.5s 自动消失，带关闭按钮。
// setNotice() 保留给「页面级持久提示」（如后端未连接）；一次性反馈（保存成功/操作完成）走 toast()。
export function toast(html, type, opts) {
  // opts（审查修复）：{ actionText, onAction } 可选——带一个动作按钮（如「立即重试」）；
  // 有动作按钮时停留 8 秒（3.5s 太短来不及点）
  type = type || 'info';
  opts = opts || {};
  let wrap = document.getElementById('toast-wrap');
  if (!wrap) {
    wrap = document.createElement('div');
    wrap.id = 'toast-wrap';
    wrap.className = 'toast-wrap';
    document.body.appendChild(wrap);
  }
  const t = document.createElement('div');
  t.className = 'toast ' + type;
  const actionBtn = opts.actionText
    ? `<button class="toast-action">${opts.actionText}</button>` : '';
  t.innerHTML = `<span>${html}</span>${actionBtn}<button class="toast-close" title="关闭">✕</button>`;
  const hide = () => { t.classList.add('leaving'); setTimeout(() => t.remove(), 320); };
  t.querySelector('.toast-close').addEventListener('click', hide);
  const ab = t.querySelector('.toast-action');
  if (ab && typeof opts.onAction === 'function') {
    ab.addEventListener('click', () => { hide(); opts.onAction(); });
  }
  // 🔵5（审查修复）：toast 数量上限——同屏最多 3 条，超出移除最老的，防错误风暴刷屏
  while (wrap.children.length >= 3) wrap.firstElementChild.remove();
  wrap.appendChild(t);
  setTimeout(hide, opts.actionText ? 8000 : 3500);
}

// 当前打开弹窗的关闭函数（FEAT-06 快捷键 Esc 协调用）。
// FIX-R4-02（v0.7.12）：弹窗单例重入——旧实现里「打开新弹窗」只是覆盖 activeModalCloser 与 innerHTML，
// 旧弹窗已挂起的 onConfirm 回调（例如「结束本次会话？」的 async 确认）稍后调用自己的 close() 时，
// 会把**新弹窗**（本次会话小结）的遮罩一起清掉。现在每个 close() 只认自己这一次打开（token 守卫）。
export function createModalStack() {
  let active = null;
  return {
    // 打开新弹窗：先关掉上一个（此时 active 仍是 prev，守卫放行它完成清理与 onClose），再登记新的
    open(closer) {
      const prev = active;
      if (typeof prev === 'function') { try { prev(); } catch (_) { /* 旧弹窗清理失败不影响新弹窗 */ } }
      active = closer;
    },
    isActive(closer) { return !!closer && active === closer; },
    release(closer) { if (active !== closer) return false; active = null; return true; },
    current() { return active; },
    clear() { active = null; },
  };
}
const modalStack = createModalStack();
export function closeTopModal() {
  const c = modalStack.current();
  if (!c) return false;
  try { c(); } catch (_) { /* 关闭失败也要清栈，避免 Esc 永久失灵 */ }
  if (modalStack.current() === c) modalStack.clear();
  return true;
}

// 产品建议 3.5：通用居中弹窗（遮罩 + 卡片）——替代原生 prompt()。
// opts: { title, bodyHtml?, okText?, onConfirm?(value)->bool, onClose?() }
// 无 onConfirm 时是只读卡片（「关闭」按钮）；有输入框时 Esc/点遮罩/取消 关闭，打开时焦点移入输入框。
export function openModal(opts) {
  let mask = document.getElementById('modal-mask');
  if (!mask) {
    mask = document.createElement('div');
    mask.id = 'modal-mask';
    mask.className = 'modal-mask';
    document.body.appendChild(mask);
  }
  const card = document.createElement('div');
  card.className = 'modal-card';
  let html = `<div class="modal-title">${opts.title}</div>`;
  if (opts.bodyHtml) html += `<div class="modal-body">${opts.bodyHtml}</div>`;
  html += '<div class="modal-actions">';
  if (opts.onConfirm) {
    html += '<button class="btn btn-ghost btn-sm" data-m-cancel>取消</button>' +
            `<button class="btn btn-primary btn-sm" data-m-ok>${opts.okText || '确认'}</button>`;
  } else {
    html += '<button class="btn btn-primary btn-sm" data-m-ok>关闭</button>';
  }
  html += '</div>';
  card.innerHTML = html;
  // FIX-R4-02（v0.7.12）：先登记新弹窗（旧弹窗的 close 在此被调用：清掉旧遮罩内容与旧 keydown），
  // 然后再把新卡片挂进遮罩——顺序反过来会被旧 close 的 mask.innerHTML='' 把新卡片顺手清掉。
  let onKey = null;
  const close = () => {
    // 只有「当前生效」的那次打开才能关遮罩；被新弹窗顶替后的旧 close() 静默返回
    if (!modalStack.isActive(close)) return;
    modalStack.release(close);
    mask.classList.remove('open');
    mask.innerHTML = '';
    document.removeEventListener('keydown', onKey);
    if (opts.onClose) opts.onClose();
  };
  modalStack.open(close);
  mask.innerHTML = '';
  mask.appendChild(card);
  mask.classList.add('open');
  onKey = e => { if (e.key === 'Escape') close(); };
  document.addEventListener('keydown', onKey);
  mask.onclick = e => { if (e.target === mask) close(); };
  const input = card.querySelector('input,textarea');
  if (opts.onConfirm) {
    const okBtn = card.querySelector('[data-m-ok]');
    const cancelBtn = card.querySelector('[data-m-cancel]');
    if (opts.danger) okBtn.classList.add('danger'); // 删除类操作：红色确认按钮
    // FEAT-08：onConfirm 支持 async——返回 Promise 时等结果再决定关闭；
    // 期间禁用确认按钮防连点；返回 false 时弹窗保持打开并提示 invalidMsg
    // 修复（2027-01-02 bug 狩猎）：旧版只在 promise reject 时恢复按钮——async onConfirm
    // resolve 为 false（服务端校验不通过、弹窗应保持打开）时 okBtn 永远 disabled，
    // 用户无法重试修正输入。finish(false) 分支统一恢复按钮。
    const finish = ok => {
      if (ok) { close(); return; }
      okBtn.disabled = false;
      if (opts.invalidMsg !== false) toast(opts.invalidMsg || '输入不合法', 'error');
    };
    okBtn.addEventListener('click', () => {
      const v = input ? input.value.trim() : null;
      const r = opts.onConfirm(v);
      if (r && typeof r.then === 'function') {
        okBtn.disabled = true;
        // async 回调 resolve 无返回值（undefined）视为成功——避免误弹「输入不合法」且弹窗不关
        r.then(v => finish(v === undefined ? true : !!v), () => { okBtn.disabled = false; toast('操作失败，请重试', 'error'); });
      } else finish(r);
    });
    cancelBtn.addEventListener('click', close);
    if (input) input.focus(); else okBtn.focus();
  } else {
    // 只读卡片：「关闭」按钮必须真的关闭（此前只 focus 没挂 close 监听，点按钮无反应）
    const okBtn = card.querySelector('[data-m-ok]');
    okBtn.addEventListener('click', close);
    okBtn.focus();
  }
}

export function nowTime() {
  const d = new Date();
  return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
}
// 审查修复（XSS）：所有插入 innerHTML 的动态文本都必须先转义。
// 用户输入 / LLM 回复里的 <img src=x onerror=…> 等标签此前会被直接执行。
export function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}