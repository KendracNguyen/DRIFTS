// Pi mode: when this app is served by the DRIFTS Pi (drifts.live, at /app/), use the Pi's
// camera instead of the phone's, and show the raw face data the Pi measures next to the
// raw driving data from the Logitech G29 wheel (read in this browser by js/wheel.js).
// Away from the Pi (e.g. GitHub Pages) nothing changes: the phone camera + MediaPipe run as before.

const PI = { on: false, st: null, img: null, timer: null, fails: 0 };
const PI_STATUS = '/status.json', PI_STREAM = '/stream.mjpg';

// The Android app (Capacitor) runs these files from the phone itself, so requests to the
// Pi need its address (Profile -> DRIFTS module address). Served by the Pi: same origin.
const IS_NATIVE_APP = !!(window.Capacitor && window.Capacitor.isNativePlatform && window.Capacitor.isNativePlatform());
const PI_ADDR_KEY = 'drifts-pi-address';
const PI_ADDR_DEFAULT = 'drifts.local:8080';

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
  if (IS_NATIVE_APP) {
    const row = document.getElementById('row-pi-address');
    if (row) row.hidden = false;
    const inp = document.getElementById('inp-pi-address');
    if (inp) inp.value = piAddress();
  }
  if (!(await piDetect())) {
    piRenderRaw();
    if (IS_NATIVE_APP) setTimeout(initPiMode, 5000);   // the app opened before the Pi was up: keep looking
    return;
  }
  PI.on = true;
  // Camera: an <img> of the Pi's MJPEG stream replaces the phone camera canvas.
  const vp = document.querySelector('.vision-viewport');
  PI.img = document.createElement('img');
  PI.img.id = 'pi-stream';
  PI.img.alt = 'DRIFTS camera (Raspberry Pi)';
  vp.insertBefore(PI.img, vp.firstChild);
  document.body.classList.add('pi-mode');
  const cam = document.getElementById('dev-cam-status');
  if (cam) cam.textContent = 'Raspberry Pi camera • 478 face points';
  logEvent('[PI] Connected to the DRIFTS module: camera and face data come from the Raspberry Pi.');
  piPoll();
}

// The phone-camera functions in js/vision.js, swapped for the Pi stream in Pi mode.
const _phoneStart = startRealWebcam, _phoneStop = stopRealWebcam;
startRealWebcam = async function () {
  if (!PI.on) return _phoneStart();
  PI.img.src = piUrl(PI_STREAM) + '?t=' + Date.now();      // the Pi only encodes frames while this is open
  appState.webcamRunning = true;
  document.getElementById('dev-cam-status').textContent = 'Raspberry Pi camera live';
};
stopRealWebcam = function () {
  if (!PI.on) return _phoneStop();
  if (PI.img) PI.img.removeAttribute('src');          // closes the stream
  appState.webcamRunning = false;
  appState.faceDetected = false;
};

async function piPoll() {
  try {
    const r = await fetch(piUrl(PI_STATUS), { cache: 'no-store' });
    PI.st = await r.json();
    PI.fails = 0;
    piApply(PI.st);
  } catch (e) {
    if (++PI.fails === 3) logEvent('[PI] Lost the DRIFTS module. Retrying…', 'warn');
  }
  PI.timer = setTimeout(piPoll, 250);
}

// Feed the Pi's measurements into the same fields the phone camera used, so the
// 7 s verification timer, PERCLOS and alarms in js/fusion.js work unchanged.
function piApply(st) {
  const f = st.face || {};
  if (appState.visionActive) {
    appState.faceDetected = !!f.found;
    if (f.found) {
      if (typeof f.ear === 'number') appState.ear = f.ear;
      const pose = st.pose || {};
      const yaw = pose.calibrated && typeof pose.yaw === 'number' ? pose.yaw : f.yaw;
      const pitch = pose.calibrated && typeof pose.pitch === 'number' ? pose.pitch : f.pitch;
      if (typeof yaw === 'number') appState.yaw = yaw;
      if (typeof pitch === 'number') appState.pitch = pitch;
    }
  }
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
  if (src) src.textContent = PI.on ? `Raspberry Pi camera • ${fmt((st.eye || {}).fps, 1)} fps` : 'Pi not connected';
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
const RIG = { on: false, sent: 0, synced: false };
const RIG_EVENT_NAMES = { swerve: 'SWERVE', correction: 'JERK', brake: 'BRAKE', erratic: 'WEAVE' };

function rigScore() { return Math.max(0, Math.min(100, Math.round(100 - (appState.drivingAnomalyScore || 0)))); }

function rigPost(q) {
  return fetch(piUrl('/drive?' + q), { method: 'POST' }).then(r => {
    if (r.status === 409 && RIG.on) setRigMode(true, true);      // the Pi restarted in car mode: rejoin
    return r.ok;
  }).catch(() => false);
}

async function setRigMode(on, quiet) {
  if (!PI.on) return;
  try {
    const r = await fetch(piUrl('/rig?on=' + (on ? 1 : 0)), { method: 'POST' });
    if (!r.ok) { logEvent(`[RIG] The Pi refused the mode change (${r.status}).`, 'warn'); return; }
  } catch (e) { logEvent('[RIG] Could not reach the Pi.', 'warn'); return; }
  RIG.on = on;
  if (!quiet) logEvent(on ? '[RIG] Rig mode: G29 driving can raise the alert levels by itself.'
                          : '[RIG] Car mode: driving score from the car (OBD-II + motion).');
  rigRender();
}

function rigWheelEvent(type) {                     // called by fireWheelEvent in js/wheel.js
  if (!PI.on || !RIG.on || !appState.wheelBound) return;
  const evt = RIG_EVENT_NAMES[type];
  rigPost(`score=${rigScore()}` + (evt ? `&evt=${evt}` : ''));
  RIG.sent = Date.now();
}

function rigTick() {
  if (!PI.on || !RIG.on || !appState.wheelBound) return;
  if (Date.now() - RIG.sent < 900) return;
  RIG.sent = Date.now();
  rigPost(`score=${rigScore()}`);
}

function rigRender() {
  if (!RIG.synced && PI.st && PI.st.drive_mode) {   // first status: pick up the Pi's current mode
    RIG.synced = true;
    RIG.on = PI.st.drive_mode.mode === 'rig';
  }
  const box = document.getElementById('rig-mode');
  if (box) box.hidden = !PI.on;
  document.getElementById('mode-car')?.classList.toggle('on', !RIG.on);
  document.getElementById('mode-rig')?.classList.toggle('on', RIG.on);
  const note = document.getElementById('rig-note');
  if (note) note.textContent = !RIG.on ? 'Car mode: driving score from the car (OBD-II + motion).'
    : appState.wheelBound ? `Rig mode: sending G29 driving score ${rigScore()} to the DRIFTS module.`
    : 'Rig mode: link the G29 wheel to send its driving score.';
  const esp = (PI.st && PI.st.esp) || {};
  const linked = esp.link && esp.link !== 'disconnected';
  setRaw('raw-mode', linked && esp.mode ? (esp.mode === 'rig' ? 'Rig' : 'Car') : '--');
  setRaw('raw-rigscore', linked && esp.rig_score != null ? fmt(esp.rig_score, 0) : '--',
         linked && esp.rig_score != null && esp.rig_score < 50);
}

// ---- The LCD's light / dark screens (Profile). The Pi's /status.json says which is on.
async function setLcdTheme(mode) {
  if (!PI.on) return;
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
  const theme = PI.on && PI.st ? PI.st.lcd_theme : null;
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
