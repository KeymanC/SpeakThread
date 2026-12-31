/* SpeakThread — FEAT-10（M4）防闪烁引导脚本（外部文件）。
   index.html 的 CSP 是 script-src 'self'，内联 <script> 会被浏览器拦截，
   所以首帧前应用外观设置（主题/字号/减少动效）必须放在同源外部脚本里，
   用 <script src="js/core/theme-boot.js"></script> 同步加载（阻塞渲染，保证首帧前执行）。
   键与 js/pages/settings.js 的 APPEARANCE_KEY（lingoleap:appearance）一致；改这里要同步改那边。 */
(function () {
  try {
    var a = JSON.parse(localStorage.getItem('lingoleap:appearance') || '{}');
    var root = document.documentElement;
    var theme = a.theme || 'dark';
    if (theme === 'system') theme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    root.setAttribute('data-theme', theme);
    root.setAttribute('data-font', a.font || 'standard');
    var motion = a.motion || 'full';
    if (motion === 'system') motion = matchMedia('(prefers-reduced-motion: reduce)').matches ? 'reduced' : 'full';
    root.setAttribute('data-motion', motion);
  } catch (e) { /* 存储不可读 → 用默认深色 */ }
})();