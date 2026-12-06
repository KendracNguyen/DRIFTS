// The DRIFTS Pi link: finds the Pi (the page's own server, or the address set in the Android
// app), polls its /status.json, and shows the raw face data it measures next to the G29
// wheel's raw driving data. Whether the Pi camera or the phone camera watches the driver is
// decided in js/camsource.js (the Pi first). Without a Pi the app runs on the phone alone.

const PI = { on: false, st: null, img: null, timer: null, fails: 0 };
const PI_STATUS = '/status.json', PI_STREAM = '/stream.mjpg';

// The Android app (Capacitor) runs these files from the phone itself, so requests to the
// Pi need its address (Profile -> DRIFTS module address). Served by the Pi: same origin.
const IS_NATIVE_APP = !!(window.Capacitor && window.Capacitor.isNativePlatform && window.Capacitor.isNativePlatform());
const PI_ADDR_KEY = 'drifts-pi-address';
const PI_ADDR_DEFAULT = 'drifts.local:8080';
// The installed web app (https, e.g. GitHub Pages) can't reach the Pi's plain-http address
// (browsers block it), so it runs on the phone alone; the Pi has its own page.
const HOSTED_WEB = !IS_NATIVE_APP && location.protocol === 'https:';

function piAddress() {
  try { return (localStorage.getItem(PI_ADDR_KEY) || '').trim() || PI_ADDR_DEFAULT; } catch (e) { return PI_ADDR_DEFAULT; }
}
function piBase() {
  if (!IS_NATIVE_APP) return '';
  const a = piAddress();
  return (/^https?:\/\//i.test(a) ? a : 'http://' + a).replace(/\/+$/, '');
}
function piUrl(path) { return piBase() + path; }

function setPiAddress(value) {
  const a = String(value || '').trim().replace(/^https?:\/\//i, '').replace(/\/+$/, '');
  try { a ? localStorage.setItem(PI_ADDR_KEY, a) : localStorage.removeItem(PI_ADDR_KEY); } catch (e) {}
  location.reload();                               // reconnect to the new address
}

async function piDetect() {
  try {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 3000);   // an unreachable address must not hang
    const r = await fetch(piUrl(PI_STATUS), { cache: 'no-store', signal: ctl.signal });
    clearTimeout(timer);
    if (!r.ok) return false;
    const j = await r.json();
    return j && typeof j === 'object' && 'esp' in j && 'eye' in j;
  } catch (e) { return false; }
}

async function initPiMode() {
  if (HOSTED_WEB) {
    document.body.classList.add('hosted');
    return;                                        // no Pi from an https page: phone only
  }
  if (IS_NATIVE_APP) {
    const row = document.getElementById('row-pi-address');
    if (row) row.hidden = false;
    const inp = document.getElementById('inp-pi-address');
    if (inp) inp.value = piAddress();
  }
  if (!(await piDetect())) {
    setTimeout(initPiMode, 5000);                  // no Pi yet (or the app opened first): keep looking
    return;
  }
  PI.on = true;
  document.body.classList.add('pi-mode');
  if (!IS_NATIVE_APP) piNameAsPi();
  logEvent('[PI] Connected to the DRIFTS module.');
  piPoll();
}

// Opened from the Pi itself: install it as "DRIFTS Pi", next to the phone-only "DRIFTS"
function piNameAsPi() {
  document.querySelector('meta[name="apple-mobile-web-app-title"]')?.setAttribute('content', 'DRIFTS Pi');
  document.querySelector('link[rel="manifest"]')?.setAttribute('href', 'manifest-pi.webmanifest');
  document.title = 'DRIFTS Pi';
}

async function piPoll() {
  try {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 2000);
    const r = await fetch(piUrl(PI_STATUS), { cache: 'no-store', signal: ctl.signal });
    clearTimeout(timer);
    PI.st = await r.json();
    if (PI.fails >= 3) logEvent('[PI] The DRIFTS module is back.');
    PI.fails = 0;
  } catch (e) {
    if (++PI.fails === 3) logEvent('[PI] Lost the DRIFTS module. Retrying…', 'warn');
  }
  piPowerTick();
  PI.timer = setTimeout(piPoll, PI.fails >= 3 ? 2000 : 250);   // offline: retry every 2 s
}

// ---------------------------------------------------------------- raw data card
const fmt = (v, d = 0, u = '') => (typeof v === 'number' && isFinite(v) ? v.toFixed(d) + u : '--');
function setRaw(id, text, warn) {
  const el = document.getElementById(id);
  if (!el) return;
  el.textContent = text;
  el.classList.toggle('raw-warn', !!warn);
}


// ---- Rig mode (symposium driving rig) vs Car mode (default) ----
// Rig mode: this browser turns the G29 into a driving score (100 = smooth, from js/wheel.js's
// anomaly score) and posts it to the Pi once a second (RIG:<n>); with the driving module
// linked, the LOWER of its alert score and the rig score counts, so erratic driving in the
// simulator escalates the alert levels by itself.
// Car mode: nothing is sent; driving is scored from OBD-II.
const RIG_KEY = 'drifts-drive-mode';
const RIG = { on: false, sent: 0, synced: false };
try { RIG.on = localStorage.getItem(RIG_KEY) === 'rig'; } catch (e) {}
const RIG_EVENT_NAMES = { swerve: 'SWERVE', correction: 'JERK', brake: 'BRAKE', erratic: 'WEAVE' };

function piOnline() { return PI.on && PI.fails < 3; }
function rigScore() { return Math.max(0, Math.min(100, Math.round(100 - (appState.drivingAnomalyScore || 0)))); }

function rigPost(q) {
  return fetch(piUrl('/drive?' + q), { method: 'POST' }).then(r => {
    if (r.status === 409 && RIG.on) rigPushMode();               // the Pi restarted in car mode: rejoin
    return r.ok;
  }).catch(() => false);
}

// Tell the Pi the Alert Sensitivity (Profile): its camera alert waits / clears by the same level
async function piPushSensitivity() {
  if (!piOnline() || typeof SENS === 'undefined') return false;
  try { return (await fetch(piUrl('/sensitivity?level=' + SENS.level), { method: 'POST' })).ok; }
  catch (e) { return false; }
}

// Tell the Pi which mode the app is in
async function rigPushMode() {
  if (!piOnline()) return false;
  try {
    const r = await fetch(piUrl('/rig?on=' + (RIG.on ? 1 : 0)), { method: 'POST' });
    if (!r.ok) logEvent(`[RIG] The Pi refused the mode change (${r.status}).`, 'warn');
    return r.ok;
  } catch (e) { logEvent('[RIG] Could not reach the Pi.', 'warn'); return false; }
}

// Sensors -> Driving Mode. Works with or without the Pi; remembered on this phone.
async function setRigMode(on, quiet) {
  RIG.on = !!on;
  try { localStorage.setItem(RIG_KEY, RIG.on ? 'rig' : 'car'); } catch (e) {}
  if (!quiet) logEvent(RIG.on ? '[RIG] Rig mode: the G29 wheel scores the driving (phone motion ignored).'
                              : '[RIG] Car mode: the car and phone sensors score the driving.');
  rigRender();
  await rigPushMode();
}

function rigWheelEvent(type) {                     // called by fireWheelEvent in js/wheel.js
  if (!piOnline() || !RIG.on || !appState.wheelBound) return;
  const evt = RIG_EVENT_NAMES[type];
  rigPost(`score=${rigScore()}` + (evt ? `&evt=${evt}` : ''));
  RIG.sent = Date.now();
}

function rigTick() {
  if (!piOnline() || !RIG.on || !appState.wheelBound) return;
  if (Date.now() - RIG.sent < 900) return;
  RIG.sent = Date.now();
  rigPost(`score=${rigScore()}`);
}

function rigRender() {
  // When the Pi first answers, it takes the mode chosen in the app
  if (piOnline() && PI.st && !RIG.synced) {
    RIG.synced = true;
    if (PI.st.drive_mode && (PI.st.drive_mode.mode === 'rig') !== RIG.on) rigPushMode();
    if ('sensitivity' in PI.st && typeof SENS !== 'undefined' && PI.st.sensitivity !== SENS.level) piPushSensitivity();
  }
  if (!piOnline()) RIG.synced = false;
  document.getElementById('mode-car')?.classList.toggle('on', !RIG.on);
  document.getElementById('mode-rig')?.classList.toggle('on', RIG.on);
  const pill = document.getElementById('drive-mode-pill');
  if (pill) pill.textContent = RIG.on ? 'Rig mode' : 'Car mode';
  const lbl = document.getElementById('drive-mode-src');
  if (lbl) lbl.textContent = piOnline() ? 'Synced with the Pi' : 'This phone';
  const note = document.getElementById('rig-note');
  if (note) note.textContent = RIG.on ? 'Rig mode: Scores driving from G29 Wheel'
                                       : 'Car mode: Scores driving from OBD-II';
  const esp = (PI.st && PI.st.esp) || {};
  const linked = esp.link && esp.link !== 'disconnected';
  setRaw('raw-mode', linked && esp.mode ? (esp.mode === 'rig' ? 'Rig' : 'Car') : '--');
  setRaw('raw-rigscore', linked && esp.rig_score != null ? fmt(esp.rig_score, 0) : '--',
         linked && esp.rig_score != null && esp.rig_score < 50);
}

// ---- The LCD's light / dark screens (Profile). The Pi's /status.json says which is on.
async function setLcdTheme(mode) {
  if (!piOnline()) return;
  try {
    const r = await fetch(piUrl('/lcd_theme?mode=' + mode), { method: 'POST' });
    if (!r.ok) { logEvent(`[LCD] The Pi refused the screen change (${r.status}).`, 'warn'); lcdRender(); return; }
    const j = await r.json();
    if (PI.st) PI.st.lcd_theme = j.theme;
    lcdRender();
    logEvent(`[LCD] ${j.theme === 'light' ? 'Light' : 'Dark'} screen on the DRIFTS display.`);
  } catch (e) { logEvent('[LCD] Could not reach the Pi.', 'warn'); lcdRender(); }   // put the toggle back
}

function lcdRender() {
  const theme = piOnline() && PI.st ? PI.st.lcd_theme : null;
  const row = document.getElementById('row-lcd-theme');
  if (row) row.hidden = !theme;                       // no Pi, or the Pi runs without the LCD
  const chk = document.getElementById('chk-lcd-dark');
  if (chk) chk.checked = theme === 'dark';
  const sub = document.getElementById('lcd-theme-sub');
  if (sub) sub.textContent = theme === 'light' ? 'Light mode on the DRIFTS onboard LCD screen'
                                               : 'Dark mode on the DRIFTS onboard LCD screen';
}

setInterval(lcdRender, 1000);

// ---- The DRIFTS buzzer's alert pattern (Sensors -> Interventions -> Audio alert).
// Only when the Pi drives the buzzer: /status.json then has buzzer_pattern. Kept on the Pi.
async function setBuzzerPattern(mode) {
  if (!piOnline()) return;
  try {
    const r = await fetch(piUrl('/buzzer_pattern?mode=' + mode), { method: 'POST' });
    if (!r.ok) { logEvent(`[Buzzer] The Pi refused the change (${r.status}).`, 'warn'); return; }
    const j = await r.json();
    if (PI.st) PI.st.buzzer_pattern = j.buzzer_pattern;
    buzzerRender();
    logEvent(`[Buzzer] ${j.buzzer_pattern === 'constant' ? 'Constant tone' : 'Beeping'} during an alert.`);
  } catch (e) { logEvent('[Buzzer] Could not reach the Pi.', 'warn'); }
}

function buzzerRender() {
  const pattern = piOnline() && PI.st ? PI.st.buzzer_pattern : null;
  const row = document.getElementById('row-buzzer-pattern');
  if (row) row.hidden = !pattern;                     // no Pi, or the Pi doesn't drive the buzzer
  for (const m of ['beeping', 'constant'])
    document.getElementById('btn-buzzer-' + m)?.classList.toggle('selected', pattern === m);
}

setInterval(buzzerRender, 1000);

// ---- The app's interventions on the Pi's buzzer and seat motors (over Wi-Fi, any phone).
// Seat vibration / Audio alert from the app's own score, the Sensors Test buttons, and the
// full-screen alarm (always both). Sent when they change and once a second while on; the Pi
// switches them off 3 s after the app stops sending. Only when the Pi drives the outputs.
const PI_OUT = { last: '', sentAt: 0 };

function piOutputsTick() {
  if (!piOnline() || !PI.st || PI.st.buzzer_pattern == null) { PI_OUT.last = ''; return; }
  const lock = !!appState.lockoutActive;
  const seat = lock || !!bleOutputs.seat, audio = lock || !!bleOutputs.audio;
  const code = `${seat ? 1 : 0}${audio ? 1 : 0}`;
  const now = Date.now();
  if (code === PI_OUT.last && (code === '00' || now - PI_OUT.sentAt < 1000)) return;
  PI_OUT.last = code;
  PI_OUT.sentAt = now;
  fetch(piUrl(`/intervention?seat=${seat ? 1 : 0}&audio=${audio ? 1 : 0}`), { method: 'POST' })
    .catch(() => { PI_OUT.last = ''; });               // try again on the next tick
}

// ---- Driving session -> the Pi: no drowsy alert there until Start Driving ([alert] wait_for_start).
// Sent on Start Driving / I have arrived, and again if the Pi restarted mid-drive. A phone that
// isn't driving never sends "off" by itself, so a second phone can't end someone else's drive.
const PI_SESSION = { sentAt: 0 };

function piPushSession(on) {
  if (!piOnline()) return Promise.resolve(false);
  PI_SESSION.sentAt = Date.now();
  return fetch(piUrl('/session?on=' + (on ? 1 : 0)), { method: 'POST' })
    .then(r => r.ok).catch(() => false);
}

const PI_START_HOW = { voice: 'by voice', button: 'with its button', auto: 'automatically (no answer)' };

function piSessionTick() {
  if (!piOnline() || !PI.st || !PI.st.session) return;
  const s = PI.st.session;
  // Started on the DRIFTS Pi itself (its start menu: "Start driving", the button, or no
  // answer in 30 s): the app follows, once per drive, so "I have arrived" still ends it here.
  if (!appState.sessionActive && s.driving && s.by && s.by !== 'app' && s.since !== PI_SESSION.followed
      && Date.now() - PI_SESSION.sentAt > 3000) {
    PI_SESSION.followed = s.since;
    startDrivingSession({ fromPi: s.by });
    return;
  }
  if (!appState.sessionActive) return;
  if (s.driving || Date.now() - PI_SESSION.sentAt < 2000) return;
  logEvent('[PI] The DRIFTS module missed Start Driving (restarted?). Sending it again.', 'warn');
  piPushSession(true);
}

setInterval(piOutputsTick, 250);
setInterval(piSessionTick, 1000);
setInterval(() => { rigTick(); rigRender(); }, 250);
initPiMode();

// ---------------------------------------------------------------- DRIFTS Pi power (top right)
// "on" (icon only), "stopping" (Shutting down…), "off" (gone after we turned it off),
// "booting" (Booting up…: back on the network, camera still starting). A Pi can't be woken
// from software, so turning it on again is plugging its power back in.
const PI_POWER = { state: 'on', askedAt: 0 };

function piPowerSet(state) {
  if (PI_POWER.state === state) return;
  const was = PI_POWER.state;
  PI_POWER.state = state;
  const btn = document.getElementById('pi-power');
  const label = document.getElementById('pi-power-label');
  if (btn) btn.dataset.state = state;
  if (label) label.textContent = { on: '', stopping: 'Turning off…', off: 'Off', booting: 'Booting up…' }[state];
  if (btn) btn.setAttribute('aria-label', 'DRIFTS Pi power: ' + (label && label.textContent || 'on'));
  if (state === 'booting') logEvent('[PI] The DRIFTS module is booting up…');
  if (state === 'off') logEvent('[PI] The DRIFTS module is off.');
  if (state === 'on' && (was === 'booting' || was === 'off')) {
    logEvent('[PI] The DRIFTS module is on.');
    showToast('DRIFTS Pi is on and ready');
  }
}

// Called after every status poll (js/pi.js piPoll)
function piPowerTick() {
  const s = PI.st && PI.st.power;
  if (PI.fails >= 3) {                                   // can't reach it
    piPowerSet(PI_POWER.state === 'stopping' || PI_POWER.state === 'off' ? 'off' : PI_POWER.state);
    return;
  }
  if (PI.fails > 0) return;
  if (s === 'stopping') return piPowerSet('stopping');
  if (PI_POWER.state === 'stopping' && Date.now() - PI_POWER.askedAt > 8000) {
    piPowerSet('on');                                    // the Pi stayed on: shutdown not allowed there
    showToast('The Pi could not shut down. Hold its button 5 s instead.');
    return;
  }
  if (PI_POWER.state === 'stopping') return;
  piPowerSet(s === 'booting' || (PI_POWER.state === 'off' && s !== 'on') ? 'booting' : 'on');
}

function piPowerTap() {
  const st = PI_POWER.state;
  if (st === 'off') {
    openSheet(`
      <div class="sheet-title">DRIFTS Pi is off</div>
      <div class="sheet-text">To turn it on, <b>plug its power back in</b>. This button shows <b>Booting up</b> while it starts.</div>
      <div class="sheet-actions"><button class="ble-btn primary" onclick="closeSheet()">OK</button></div>`);
    return;
  }
  if (st === 'booting' || st === 'stopping') {
    openSheet(`
      <div class="sheet-title">${st === 'booting' ? 'Booting up' : 'Shutting down'}</div>
      <div class="sheet-text">${st === 'booting'
        ? 'The DRIFTS Pi is starting. Alerts and the camera come on in a moment.'
        : 'The DRIFTS Pi is shutting down safely. Wait for its screen to go dark (about 10 s).'}</div>
      <div class="sheet-actions"><button class="ble-btn primary" onclick="closeSheet()">OK</button></div>`);
    return;
  }
  openSheet(`
    <div class="sheet-title">Turn off DRIFTS Pi?</div>
    <div class="sheet-text">It shuts down safely in about 10 s. To turn it back on, <b>plug its power back in</b>.</div>
    <div class="sheet-actions sheet-actions-stack">
      <button class="ble-btn primary" id="btn-pi-off" onclick="piPowerOff()">Turn off</button>
      <button class="ble-btn" onclick="closeSheet()">Cancel</button>
    </div>`);
}

const PI_POWER_WHY = { alert: 'Not during an alert', moving: 'Stop the car first' };

async function piPowerOff() {
  closeSheet();
  if (!piOnline()) { showToast('Can\'t reach the DRIFTS Pi'); return; }
  try {
    const r = await fetch(piUrl('/power?action=off'), { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.ok) {
      showToast(PI_POWER_WHY[j.why] || 'The Pi said no' + (j.why ? ` (${j.why})` : ''));
      return;
    }
    PI_POWER.askedAt = Date.now();
    piPowerSet('stopping');
  } catch (e) { showToast('Can\'t reach the DRIFTS Pi'); }
}
