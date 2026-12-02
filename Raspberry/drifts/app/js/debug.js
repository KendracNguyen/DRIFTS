// Debug mode for phones without a desktop inspector (an iPhone with no Mac):
//   open the app with ?debug       -> an on-screen console (Eruda, vendor/eruda), remembered
//   open the app with ?debug=0     -> off again
// The gear button at the bottom right opens it: Console (errors, logs), Elements, Network,
// Resources (localStorage, caches). Nothing is loaded or shown otherwise.
(function () {
  const KEY = 'drifts-debug';
  let on = false;
  try {
    const q = new URLSearchParams(location.search);
    if (q.has('debug')) localStorage.setItem(KEY, q.get('debug') === '0' ? '0' : '1');
    on = localStorage.getItem(KEY) === '1';
  } catch (e) {}
  if (!on) return;
  // keep errors from before the console loads, then replay them into it
  const early = [];
  const keep = (e) => early.push(e.message || String(e.reason || e));
  window.addEventListener('error', keep);
  window.addEventListener('unhandledrejection', keep);
  const s = document.createElement('script');
  s.src = 'vendor/eruda/eruda.js';
  s.onload = () => {
    window.eruda.init({ tool: ['console', 'elements', 'network', 'resources', 'info'] });
    window.removeEventListener('error', keep);
    window.removeEventListener('unhandledrejection', keep);
    console.info('DRIFTS debug mode on. Open the app with ?debug=0 to turn it off.');
    console.info('Mode:', document.body.classList.contains('hosted') ? 'installed web app (hosted)' : 'from the Pi / APK',
                 '| standalone:', (window.matchMedia && matchMedia('(display-mode: standalone)').matches) || navigator.standalone === true,
                 '| secure context:', window.isSecureContext);
    early.forEach(m => console.error('[before the console loaded]', m));
  };
  document.head.appendChild(s);
})();
