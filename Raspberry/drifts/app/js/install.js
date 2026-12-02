// Install DRIFTS like an app.
//   iPhone / iPad: there is no install pop-up in iOS, so a one-time tip shows the steps
//                  (Share -> Add to Home Screen -> Add), and Profile -> Install DRIFTS repeats them.
//   Android / laptop: Chrome and Edge offer a real install prompt; Profile -> Install DRIFTS opens it.
//   Already installed (opened from the Home Screen) or the Android APK: no tip, "Installed".
// Opened from the Pi's own page, the same steps install it as "DRIFTS Pi" (js/pi.js).

const INSTALL = { deferred: null, TIP_KEY: 'drifts-install-tip-seen' };

function installIsIOS() {
  return /iPad|iPhone|iPod/.test(navigator.userAgent) ||
         (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);   // iPadOS shows as a Mac
}
function installIsStandalone() {
  return (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
         window.navigator.standalone === true;
}
function installIsNative() { return typeof IS_NATIVE_APP !== 'undefined' && IS_NATIVE_APP; }
function installAppName() { return document.title === 'DRIFTS Pi' ? 'DRIFTS Pi' : 'DRIFTS'; }

const SHARE_ICON = '<svg class="inst-share" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-label="Share"><path d="M12 15V3"/><path d="M8 7l4-4 4 4"/><path d="M5 11v8a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-8"/></svg>';
const ADD_ICON = '<svg class="inst-share" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-label="Add"><rect x="3" y="3" width="18" height="18" rx="4"/><path d="M12 8v8M8 12h8"/></svg>';

// ---------------------------------------------------------------- the steps sheet
function showInstallSheet() {
  document.querySelector('.inst-sheet')?.remove();
  const name = installAppName();
  const wrap = document.createElement('div');
  wrap.className = 'inst-sheet';
  wrap.setAttribute('role', 'dialog');
  wrap.setAttribute('aria-modal', 'true');
  wrap.setAttribute('aria-labelledby', 'inst-title');
  let body;
  if (installIsStandalone() || installIsNative()) {
    body = `<p class="inst-lead">${name} is installed on this device. Open it from your Home Screen.</p>`;
  } else if (installIsIOS()) {
    body = `
      <p class="inst-lead">Add ${name} to your Home Screen. It opens full screen like an app${name === 'DRIFTS' ? ' and works offline' : ''}.</p>
      <ol class="inst-steps">
        <li>Tap <b>Share</b> ${SHARE_ICON} ${/CriOS|EdgiOS|FxiOS/.test(navigator.userAgent) ? 'in the address bar' : 'at the bottom of Safari'}.</li>
        <li>Scroll down and tap <b>Add to Home Screen</b> ${ADD_ICON}</li>
        <li>${name === 'DRIFTS Pi' ? 'Keep the name <b>DRIFTS Pi</b>, leave' : 'Leave'} <b>Open as Web App</b> on, then tap <b>Add</b>.</li>
      </ol>
      <p class="inst-note">Not in the list? Tap <b>Edit Actions</b> at the bottom of the Share sheet to add it.</p>`;
  } else if (INSTALL.deferred) {
    body = `<p class="inst-lead">Install ${name} on this device. It opens in its own window like an app${name === 'DRIFTS' ? ' and works offline' : ''}.</p>
      <button type="button" class="inst-btn" id="inst-go">Install ${name}</button>`;
  } else {
    body = `<p class="inst-lead">Use your browser's menu to install ${name}:</p>
      <ol class="inst-steps">
        <li><b>Chrome / Edge on Android:</b> ⋮ menu → <b>Install app</b> or <b>Add to Home screen</b>.</li>
        <li><b>Chrome / Edge on a laptop:</b> the install icon at the right of the address bar, or ⋮ → <b>Install DRIFTS</b>.</li>
      </ol>`;
  }
  wrap.innerHTML = `<div class="inst-card">
      <img class="inst-logo" src="icons/icon-192.png" alt="">
      <h2 id="inst-title">Install ${name}</h2>${body}
      <button type="button" class="inst-close">Done</button>
    </div>`;
  document.body.appendChild(wrap);
  wrap.querySelector('.inst-close').addEventListener('click', () => wrap.remove());
  wrap.addEventListener('click', (e) => { if (e.target === wrap) wrap.remove(); });
  wrap.querySelector('#inst-go')?.addEventListener('click', async () => {
    const ev = INSTALL.deferred;
    if (!ev) return;
    INSTALL.deferred = null;
    ev.prompt();
    try { await ev.userChoice; } catch (e) {}
    wrap.remove();
    installRender();
  });
  wrap.querySelector('.inst-close').focus();
}

// ---------------------------------------------------------------- one-time tip (iPhone)
function installMaybeTip() {
  if (installIsNative() || installIsStandalone() || !installIsIOS()) return;
  let seen = false;
  try { seen = !!localStorage.getItem(INSTALL.TIP_KEY); } catch (e) {}
  if (seen) return;
  if (document.querySelector('.safety-notice')) { setTimeout(installMaybeTip, 800); return; }   // after the safety notice
  try { localStorage.setItem(INSTALL.TIP_KEY, String(Date.now())); } catch (e) {}
  const tip = document.createElement('div');
  tip.className = 'inst-tip';
  tip.setAttribute('role', 'status');
  tip.innerHTML = `<img src="icons/icon-192.png" alt="">
    <div class="inst-tip-text"><b>Install ${installAppName()}</b><span>Tap ${SHARE_ICON} then <b>Add to Home Screen</b></span></div>
    <button type="button" class="inst-tip-how">How</button>
    <button type="button" class="inst-tip-x" aria-label="Close">×</button>`;
  document.body.appendChild(tip);
  tip.querySelector('.inst-tip-x').addEventListener('click', () => tip.remove());
  tip.querySelector('.inst-tip-how').addEventListener('click', () => { tip.remove(); showInstallSheet(); });
  setTimeout(() => tip.remove(), 20000);
}

// ---------------------------------------------------------------- Profile row
function installRender() {
  const row = document.getElementById('row-install');
  if (!row) return;
  row.hidden = installIsNative();                       // the Android APK is already an app
  const sub = document.getElementById('install-sub');
  const btn = document.getElementById('btn-install');
  const done = installIsStandalone();
  if (sub) sub.textContent = done ? `Installed • opened from your Home Screen`
    : installIsIOS() ? 'iPhone: Share → Add to Home Screen'
    : INSTALL.deferred ? 'Install it as an app on this device' : 'Add it to your Home Screen from the browser menu';
  if (btn) { btn.textContent = done ? 'Installed ✓' : INSTALL.deferred ? 'Install' : 'How to install'; btn.disabled = done; }
}

window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); INSTALL.deferred = e; installRender(); });
window.addEventListener('appinstalled', () => {
  INSTALL.deferred = null;
  installRender();
  if (typeof logEvent === 'function') logEvent(`[APP] ${installAppName()} installed on this device.`);
});
window.addEventListener('DOMContentLoaded', () => {
  installRender();
  setTimeout(installMaybeTip, 2500);                     // after the page settles (and the safety notice)
});
