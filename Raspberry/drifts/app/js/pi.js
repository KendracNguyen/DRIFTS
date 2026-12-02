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
    piRenderRaw();
    return;                                        // no Pi from an https page: phone only
  }
  if (IS_NATIVE_APP) {
    const row = document.getElementById('row-pi-address');
    if (row) row.hidden = false;
    const inp = document.getElementById('inp-pi-address');
    if (inp) inp.value = piAddress();
  }
  if (!(await piDetect())) {
    piRenderRaw();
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

function piRenderRaw() {
  const st = PI.st || {}, f = st.face || {}, esp = st.esp || {};
  const src = document.getElementById('raw-face-src');
  if (src) src.textContent = typeof camsourceLabel === 'function' ? camsourceLabel() : '--';
  setRaw('raw-ear', fmt(f.ear, 2), f.ear != null && f.ear < 0.21);
  setRaw('raw-mar', fmt(f.mar, 2), !!f.yawning);
  setRaw('raw-yaw', fmt(f.yaw, 0, '°'), Math.abs(f.yaw || 0) > 28);
  setRaw('raw-pitch', fmt(f.pitch, 0, '°'), Math.abs(f.pitch || 0) > 25);
  setRaw('raw-roll', fmt(f.roll, 0, '°'));
  setRaw('raw-gaze', f.gaze_x == null ? '--' : (f.gaze_off ? 'Off road' : 'On road'), !!f.gaze_off);
  setRaw('raw-blink', fmt(f.blink_rate, 0, '/min'));
  setRaw('raw-perclos', typeof f.perclos === 'number' ? fmt(f.perclos * 100, 0, '%') : '--', (f.perclos || 0) > 0.15);
  setRaw('raw-eyes', f.found ? (f.eye_state || '--') : 'No face', f.eye_state === 'closed');
  setRaw('raw-yawns', fmt(f.yawns, 0));
  setRaw('raw-nods', fmt(f.nods, 0));
  setRaw('raw-facescore', fmt(f.face_score, 0), (f.face_score || 100) < 50);

  const wheelOn = appState.wheelBound;
  const wsrc = document.getElementById('raw-wheel-src');
  if (wsrc) wsrc.textContent = wheelOn ? 'Logitech G29 • live' : 'Wheel not linked';
  document.getElementById('raw-wheel-link')?.toggleAttribute('hidden', wheelOn);
  setRaw('raw-steer', wheelOn ? fmt(appState.steerDeg, 0, '°') : '--');
  setRaw('raw-rate', wheelOn ? fmt(appState.steerRate, 0, '°/s') : '--', wheelOn && appState.steerRate > WHEEL_CONFIG.swerveRateDegPerSec);
  setRaw('raw-throttle', wheelOn ? fmt(appState.throttle * 100, 0, '%') : '--');
  setRaw('raw-brake', wheelOn ? fmt(appState.brake * 100, 0, '%') : '--', wheelOn && appState.brake >= WHEEL_CONFIG.hardBrakeLevel);
  setRaw('raw-reversals', wheelOn ? fmt(appState.steerReversalsPerMin, 0, '/min') : '--', wheelOn && appState.steerReversalsPerMin > WHEEL_CONFIG.erraticReversalsPerMin);
  setRaw('raw-still', wheelOn ? fmt(appState.steerStillSeconds, 1, ' s') : '--', wheelOn && appState.steerStillSeconds >= WHEEL_CONFIG.stillSeconds);

  const car = document.getElementById('raw-car');
  if (car) car.hidden = !PI.on;
  const linked = esp.link && esp.link !== 'disconnected';
  setRaw('raw-score', linked ? fmt(esp.score, 0) : '--', linked && esp.score < 50);
  setRaw('raw-level', linked ? (esp.lvl || '--') : 'Not linked');
  setRaw('raw-speed', linked ? fmt(esp.spd, 0, ' km/h') : '--');
  setRaw('raw-rpm', linked ? fmt(esp.rpm, 0) : '--');
}

// ---- Rig mode (symposium driving rig) vs Car mode (default) ----
// Rig mode: this browser turns the G29 into a driving score (100 = smooth, from js/wheel.js's
// anomaly score) and posts it to the Pi once a second; the Pi relays it to the ESP32 over UART
// as RIG:<n>. The ESP32 then uses the LOWER of its normal alert score and the rig score, so
// erratic driving in the simulator escalates the alert levels by itself.
// Car mode: nothing is sent; the ESP32 scores driving from the car (OBD-II + motion) as always.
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

// Tell the Pi (and through it the ESP32) which mode the app is in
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
  }
  if (!piOnline()) RIG.synced = false;
  document.getElementById('mode-car')?.classList.toggle('on', !RIG.on);
  document.getElementById('mode-rig')?.classList.toggle('on', RIG.on);
  const pill = document.getElementById('drive-mode-pill');
  if (pill) pill.textContent = RIG.on ? 'Rig mode' : 'Car mode';
  const lbl = document.getElementById('drive-mode-src');
  if (lbl) lbl.textContent = piOnline() ? 'Synced with the Pi' : 'This phone';
  const note = document.getElementById('rig-note');
  if (note) note.textContent = !RIG.on
    ? 'Car mode: the car scores the driving (OBD-II and motion through the DRIFTS module, or this phone\'s motion sensors without it).'
    : !appState.wheelBound ? 'Rig mode: link the G29 wheel (Stage 1b) to score the driving.'
    : piOnline() ? `Rig mode: G29 driving score ${rigScore()}, sent to the DRIFTS module.`
    : `Rig mode: G29 driving score ${rigScore()} (this phone only: the Pi is offline).`;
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

setInterval(piRenderRaw, 200);
setInterval(lcdRender, 1000);
setInterval(() => { rigTick(); rigRender(); }, 250);
initPiMode();
