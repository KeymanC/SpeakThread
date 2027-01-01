/* SpeakThread — 由 js/app.js 拆分而来（FIX-16，ESM 原生模块）。原 app.js 行区间见 git 历史。 */
import { toast } from './dom.js';
// 拆分遗留的死 import（renderStreak 在本文件未使用，且会把 progress.js→main.js 启动链
// 拖进模块求值，导致 core/* 无法在 node --test 下单测）——M4 清理

// 审查修复（低-12）：超时/延时统一常量——调超时不用全文搜散落的数字
export const TIMEOUT = {
  health: 3000,      // /api/health、config-default 等轻量探测
  streak: 4000,      // renderStreak 的 /api/progress GET
  reviews: 5000,     // /api/reviews GET/POST
  progress: 6000,    // 首页/导出 /api/progress GET
  report: 8000,      // /api/progress POST 上报
  modelsStatus: 6000, // /api/models/status
  onboarding: 10000,  // /api/onboarding/check（聚合体检：探活+模型自检，慢机器上别 4s 就判死）
  modelDelete: 15000, // DELETE /api/models/{id}
  stt: 20000,        // STT ping / 转写
  sttCold: 120000,   // FIX-04：STT 冷启动转写（引擎未预热，首次加载可达 45s+）
  sttWarm: 20000,    // FIX-04：STT 引擎已预热后的转写超时
  tts: 30000,        // TTS ping / 合成
  grammar: 30000,    // 语法纠错（轻量 LLM 调用）
  llm: 60000,        // 聊天 LLM 回复
  modelDownload: 120000, // 模型下载（GB 级，见下载进度条处注释）
  envCheck: 30000,   // /api/env/check（逐包 import 探测，可达十几秒）
  envRepair: 320000, // /api/env/repair（pip 安装，后端超时 300s）
};
export const DELAY = { uiRefresh: 300, btnFeedback: 2000, setTipRevert: 3000, noticeHide: 10000 };

// FIX-09（BE-03）：统一 POST 封装——错误响应统一 {error, code, field?} 格式，
// toast 服务端给的文案（不拼接原始异常文本）；quiet=true 时不弹 toast（批量重发用）
export async function apiPost(path, body, timeout, quiet) {
  const r = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(timeout || TIMEOUT.report),
  });
  if (!r.ok) {
    let d = {};
    try { d = await r.json(); } catch (_) {}
    const msg = d.error || `请求失败（${r.status}）`;
    if (!quiet) toast(msg, 'error');
    // detail：服务端附加字段（criteria/got 等）透传给调用方（R8 WP2 结课缺口提示用）
    throw Object.assign(new Error(msg), { code: d.code, field: d.field, detail: d });
  }
  return r.json();
}