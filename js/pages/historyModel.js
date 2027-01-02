// js/pages/historyModel.js —— R11-WP4（评审 R11-P1-03）：历史会话合并纯函数
// 原则：服务端 chats.json 是唯一事实来源；localStorage 只是「离线缓存 + 当前未归档会话草稿」。
// 本模块不碰 DOM / localStorage，Node 原生 test 可直接测（tests/history-sync.test.mjs）。

export const LOCAL_SCHEMA_V = 2;

function hashScene(s) {
  let h = 2166136261;
  for (const ch of String(s)) { h ^= ch.codePointAt(0); h = Math.imul(h, 16777619) >>> 0; }
  return h.toString(36);
}

/** 旧格式 {场景名: msgs[]} → v2；已是 v2 原样返回。 */
export function migrateLocalChats(raw) {
  if (raw && raw.v === LOCAL_SCHEMA_V && raw.chats) return raw;
  const chats = {};
  for (const [scene, msgs] of Object.entries(raw || {})) {
    if (!Array.isArray(msgs)) continue;
    const id = `local_${hashScene(scene)}`;
    const last = msgs.length ? Number(msgs[msgs.length - 1].ts || msgs[msgs.length - 1].at || 0) : 0;
    chats[id] = { id, scene, updatedAt: last, msgs, localOnly: true };
  }
  return { v: LOCAL_SCHEMA_V, chats };
}

/** 合并服务端列表（瘦身，无 msgs）与本地缓存 → 渲染用数组（按时间倒序）。
 *  serverList 项字段以 GET /api/chats 实际返回为准：id / startedAt / endedAt / turns / report …
 *  （scene 取 scene||sceneName||title；消息数取 msgCount??count??turns） */
export function mergeHistories(localV2, serverList) {
  const out = new Map();
  for (const s of serverList || []) {
    const t = Number(s.endedAt || s.updatedAt || s.startedAt || 0);
    out.set(s.id, {
      id: s.id,
      scene: s.scene || s.sceneName || s.title || '未命名会话',
      updatedAt: t,
      count: Number(s.msgCount ?? s.count ?? s.turns ?? 0),
      msgs: null,                      // 懒加载：点开时 GET /api/chats/{id}
      source: 'server',
      report: s.report || null,
    });
  }
  for (const c of Object.values((localV2 && localV2.chats) || {})) {
    const hit = out.get(c.id);
    if (hit) {
      hit.msgs = c.msgs || hit.msgs;                  // 本地有正文就用本地（离线可读）
      hit.updatedAt = Math.max(hit.updatedAt, Number(c.updatedAt || 0));
      hit.count = (c.msgs || []).length || hit.count;
      hit.source = 'both';
    } else {
      out.set(c.id, {
        id: c.id, scene: c.scene || '未命名会话', updatedAt: Number(c.updatedAt || 0),
        count: (c.msgs || []).length, msgs: c.msgs || [], source: 'local', report: c.report || null,
      });
    }
  }
  return [...out.values()].sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0));
}

/** 归档单体：写入 v2 结构（同场景多条按 id 区分，不再覆盖）。 */
export function upsertLocalChat(v2, { id, scene, msgs, updatedAt, report }) {
  const next = { v: LOCAL_SCHEMA_V, chats: { ...(v2 && v2.chats) } };
  next.chats[id] = { id, scene, msgs, updatedAt: updatedAt || Date.now(), report: report || null };
  return next;
}

// R11-WP7（评审 R11-P2-02）：复盘 tips 三态判定（纯函数，可单测）。
// 文档 8.2.5 口径：
//   !isTpl                  → "💡 AI 建议（仅供参考）"
//   isTpl && !degraded      → "💡 复习要点（来自本次纠错 · 模板生成）"
//   isTpl && degraded       → "💡 复习要点（模板兜底 · 本次 AI 总结未成功，可点重试）"
// 仅 isTpl && degraded 显示「🔁 再生成一次」按钮。
export function reportTipsView(rep) {
  const r = rep || {};
  const isTpl = r.tipsSource === 'template';
  const degraded = r.degraded === true;
  const head = isTpl
    ? (degraded ? '💡 复习要点（模板兜底 · 本次 AI 总结未成功，可点重试）'
                : '💡 复习要点（来自本次纠错 · 模板生成）')
    : '💡 AI 建议（仅供参考）';
  return { head, showRetry: isTpl && degraded };
}
