// Registers the service worker (sw.js) so DRIFTS can be installed and work offline.
// Service workers only run over https:// (GitHub Pages) or http://localhost.
// Not in the Android app: its files are on the phone already, and a cache would outlive an update.
const _nativeApp = !!(window.Capacitor && window.Capacitor.isNativePlatform && window.Capacitor.isNativePlatform());
if ('serviceWorker' in navigator && !_nativeApp) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('sw.js').catch((err) => {
      console.warn('DRIFTS: service worker registration failed', err);
    });
  });
}
