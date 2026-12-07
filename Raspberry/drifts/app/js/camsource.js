// Which camera watches the driver: the DRIFTS Pi first, the phone as the backup.
//
//   Pi online with its face camera  -> the Pi (always first)
//   Pi offline, "Use Phone Camera" on -> the phone's front camera (js/phoneface.js),
//                                      continuously while driving
//   otherwise                        -> none (sensors only)
// Switches automatically both ways, with a short message. The result is one
// appState.face object that js/fusion.js scores, whichever camera it came from.

const CAMSRC = {
  source: 'none',          // pi | phone | none
  previewOpen: false,      // the Sensors card's preview is showing
  calibrating: false,      // a calibration is using the phone camera (js/camcal.js)
  lastSource: null,
};
const PHONE_CAM_KEY = 'drifts-phone-camera';

function phoneCameraEnabled() {
  try { return localStorage.getItem(PHONE_CAM_KEY) !== '0'; } catch (e) { return true; }   // on by default
}
function setPhoneCameraEnabled(on) {
  try { localStorage.setItem(PHONE_CAM_KEY, on ? '1' : '0'); } catch (e) {}
  logEvent(on ? '[CAM] Phone camera on as the backup when the DRIFTS Pi is offline.'
              : '[CAM] Phone camera off: without the Pi, DRIFTS uses the sensors only.');
  camsourceTick();
}

// The Pi is "online" while its status keeps arriving, and it has a face camera running
function piCameraOnline() {
  if (typeof PI === 'undefined' || !PI.on || PI.fails >= 3 || !PI.st) return false;
  return !!PI.st.face;                       // null when the Pi runs without its face mesh
}

function camsourceTick() {
  // the preview closes when leaving the Sensors tab (the camera picture only shows there)
  if (CAMSRC.previewOpen && !document.getElementById('screen-devices')?.classList.contains('active')) {
    CAMSRC.previewOpen = false;
    const box = document.getElementById('phonecam-preview');
    if (box) box.hidden = true;
    PHONEFACE.preview = null;
  }
  const want = appState.sessionActive || CAMSRC.previewOpen || CAMSRC.calibrating;
  const piOk = piCameraOnline();
  const source = piOk ? 'pi' : (phoneCameraEnabled() ? 'phone' : 'none');
  CAMSRC.source = source;

  // the backup engine loads ahead of time during a drive (no camera opened)
  if (appState.sessionActive && phoneCameraEnabled() && !PHONEFACE.lm) phonefacePreload();
  // the phone camera runs only when it is the source and something needs it
  if (source === 'phone' && want) {
    if (PHONEFACE.state === 'off') phonefaceStart();
  } else if (PHONEFACE.state === 'running' || PHONEFACE.state === 'loading') {
    phonefaceStop();
  }

  if (appState.sessionActive && CAMSRC.lastSource !== null && source !== CAMSRC.lastSource) {
    const msg = source === 'pi' ? 'DRIFTS Pi back: using the Pi camera.'
      : source === 'phone' ? 'DRIFTS Pi offline: using the phone camera.'
      : 'No camera: the DRIFTS Pi is offline and the phone camera is off.';
    showToast(msg);
    logEvent('[CAM] ' + msg, source === 'none' ? 'warn' : '');
    if (typeof tripEvent === 'function') tripEvent('camera-source', msg);
  }
  CAMSRC.lastSource = source;
  appState.face = camsourceFace(source);
  camsourceRender();
}

// One shape for both cameras: {source, found, closed, closedFor, perclos 0-1, yaw, pitch, ear, fps}
function camsourceFace(source) {
  if (source === 'pi') {
    const st = PI.st || {}, f = st.face || {}, eye = st.eye || {}, pose = st.pose || {};
    const closed = f.found && (f.eye_state === 'closed' || f.eye_state === 'closing');
    return {
      source, found: !!f.found, closed: !!closed, closedFor: closed ? (eye.closed_for || 0) : 0,
      perclos: typeof f.perclos === 'number' ? f.perclos : null,
      yaw: pose.calibrated && typeof pose.yaw === 'number' ? pose.yaw : f.yaw,
      pitch: pose.calibrated && typeof pose.pitch === 'number' ? pose.pitch : f.pitch,
      ear: f.ear, fps: eye.fps, yawning: !!f.yawning,
    };
  }
  if (source === 'phone') {
    const m = PHONEFACE.m;
    if (PHONEFACE.state !== 'running' || !m) return { source, found: false, starting: PHONEFACE.state === 'loading',
                                                      error: PHONEFACE.error };
    return { source, found: !!m.found, closed: !!m.closed, closedFor: m.closedFor || 0, perclos: m.perclos ?? null,
             yaw: m.yaw, pitch: m.pitch, ear: m.ear, fps: m.fps, yawning: !!m.yawning };
  }
  return { source: 'none', found: false };
}

// ---------------------------------------------------------------- Sensors card + Home line
function camsourceLabel() {
  const f = appState.face || {};
  if (CAMSRC.source === 'pi') return `Raspberry Pi camera${f.fps ? ` • ${f.fps.toFixed(1)} fps` : ''}`;
  if (CAMSRC.source === 'phone') {
    if (PHONEFACE.state === 'error') return `Phone camera: ${PHONEFACE.error}`;
    if (PHONEFACE.state === 'loading') return 'Phone camera starting…';
    if (PHONEFACE.state === 'running') return `Phone camera${PHONEFACE.fps ? ` • ${PHONEFACE.fps.toFixed(0)} fps` : ''}`;
    return 'Phone camera (starts with Start Driving)';
  }
  return 'No camera: Pi offline, phone camera off';
}

function camsourceRender() {
  const line = document.getElementById('cam-line');
  if (line) {
    const f = appState.face || {};
    line.textContent = 'Camera: ' + camsourceLabel() + (appState.sessionActive && CAMSRC.source !== 'none'
      ? (f.found ? ' • face in view' : ' • no face') : '');
    line.classList.toggle('warn', CAMSRC.source === 'none' || (appState.sessionActive && !f.found));
  }
  const pill = document.getElementById('phonecam-pill');
  if (pill) {
    const t = !phoneCameraEnabled() ? ['Off', ''] : CAMSRC.source === 'pi' ? ['Standby • Pi in use', ''] :
      PHONEFACE.state === 'running' ? ['Active', 'connected'] : PHONEFACE.state === 'error' ? ['Error', ''] : ['Ready', ''];
    pill.textContent = t[0];
    pill.className = 'sensor-status-pill' + (t[1] ? ' ' + t[1] : '');
  }
  const chk = document.getElementById('chk-phonecam');
  if (chk && document.activeElement !== chk) chk.checked = phoneCameraEnabled();
  const sub = document.getElementById('phonecam-sub');
  if (sub) sub.textContent = document.body.classList.contains('hosted')
    ? (phoneCameraEnabled() ? 'This app runs on your phone: the phone camera watches the driver while driving. Nothing is recorded or sent.'
                            : 'Off: DRIFTS uses the phone and wheel sensors only.')
    : CAMSRC.source === 'pi'
    ? 'The DRIFTS Pi camera is in use. The phone camera takes over if the Pi goes offline.'
    : phoneCameraEnabled() ? 'In use while driving when the DRIFTS Pi is offline. Nothing is recorded or sent.'
    : 'Off: without the DRIFTS Pi, DRIFTS uses the phone and wheel sensors only.';
  const btn = document.getElementById('btn-phonecam-preview');
  if (btn) {
    btn.disabled = CAMSRC.source !== 'phone';
    btn.querySelector('span').textContent = CAMSRC.previewOpen ? 'Close Preview' : 'Preview Phone Camera';
  }
  const err = document.getElementById('phonecam-err');
  if (err) { err.hidden = PHONEFACE.state !== 'error'; err.textContent = PHONEFACE.error || ''; }
}

function togglePhoneCameraPreview() {
  CAMSRC.previewOpen = !CAMSRC.previewOpen && CAMSRC.source === 'phone';
  const box = document.getElementById('phonecam-preview');
  if (box) box.hidden = !CAMSRC.previewOpen;
  PHONEFACE.preview = CAMSRC.previewOpen ? document.getElementById('phonecam-canvas') : null;
  camsourceTick();
}


setInterval(camsourceTick, 250);
