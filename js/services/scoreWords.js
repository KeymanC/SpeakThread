/* SpeakThread — v0.7.21（N2 红词点读）纯函数模块：从评分结果里选出
 * 「可点击朗读标准读音」的红词 chip。
 * 无任何 DOM 依赖（Node 单测可直接 import）；practice.js 的
 * scorePanelHtml / attachScorePanel 与本模块共用同一口径。 */

// 返回评分结果中应标为可点读的红词：[{ index, word, kind }]
// - 只选 wrong / missing（渲染为 sw-wrong / sw-missing 的断言词）；
// - 排除：已忽略本次（opts.override）、advisory 低置信、听写 lowMatch——
//   这三种情况面板不做断言式红字，也不提供「标准读音」入口；
// - 置信度推导与后端 _confidence 同口径（与 scorePanelHtml 一致）。
export function pickWrongWords(d, opts = {}) {
  if (!d || !Array.isArray(d.words)) return [];
  const dict = !!d.dict;
  const overridden = !!opts.override;
  const conf = d.confidence || ((d.exact && d.score >= 90) ? 'high' : (d.score >= 85 ? 'medium' : 'low'));
  const advisory = d.advisory === undefined ? (conf !== 'high' || d.score < 85) : !!d.advisory;
  const lowMatch = dict && !!d.lowMatch;
  if (overridden || advisory || lowMatch) return [];
  const out = [];
  d.words.forEach((w, i) => {
    if (w && (w.status === 'wrong' || w.status === 'missing') && w.w) {
      out.push({ index: i, word: w.w, kind: w.status });
    }
  });
  return out;
}