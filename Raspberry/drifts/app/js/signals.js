// The three score lines on Home (Driving / Face / Motion) and their "More" panels.
// A line's bar is how much that group pulls the score down right now (js/fusion.js).
// "More" opens that group's signals in 4-column cells under the score card, one group at a
// time. The panels are asleep until opened: nothing is drawn for a closed panel.
//
// Face signals come from the camera in use (js/camsource.js): the Pi's own measurements
// (/status.json face: the same numbers its face score uses), or the phone camera's
// (js/phoneface.js, the Pi's rules ported). Nothing extra is computed on the Pi for this.

const SIGNALS = { open: null };

// See details (no group): open the last tab (Face first) or close; a tab: show that group
function toggleSignals(group) {
  if (group === undefined) SIGNALS.open = SIGNALS.open ? null : (SIGNALS.last || 'face');
  else SIGNALS.open = group;
  if (SIGNALS.open) SIGNALS.last = SIGNALS.open;
  const btn = document.getElementById('sig-details-btn');
  if (btn) { btn.setAttribute('aria-expanded', SIGNALS.open ? 'true' : 'false'); btn.classList.toggle('open', !!SIGNALS.open);
             btn.firstChild.textContent = SIGNALS.open ? 'Hide details' : 'See details'; }
  const tabs = document.getElementById('sig-tabs');
  if (tabs) tabs.hidden = !SIGNALS.open;
  for (const g of ['driving', 'face', 'motion']) {
    const panel = document.getElementById('sig-panel-' + g), tab = document.getElementById('sig-tab-' + g);
    const on = SIGNALS.open === g;
    if (panel) panel.hidden = !on;
    if (tab) { tab.classList.toggle('on', on); tab.setAttribute('aria-selected', on ? 'true' : 'false'); }
  }
  signalsRender();
}

const sf = (v, d = 0, u = '') => (typeof v === 'number' && isFinite(v) ? v.toFixed(d) + u : '--');
function sigSet(id, text, sub, warn) {
  const el = document.getElementById(id);
  if (!el) return;
  el.textContent = text;
  el.classList.toggle('raw-warn', !!warn);
  const s = document.getElementById(id + '-sub');
  if (s) s.textContent = sub || '';
}

// One face model for the panel, from either camera
function signalsFace() {
  const src = typeof CAMSRC !== 'undefined' ? CAMSRC.source : 'none';
  if (src === 'pi' && PI.st && PI.st.face) {
    const f = PI.st.face;
    const open = f.ear_open || null;
    const eye = (e) => {
      if (typeof e !== 'number' || !open) return null;
      const lo = 0.35 * open;
      return (e - lo) / (open - lo) < 0.30 ? 'closed' : 'open';
    };
    return { src: 'Pi camera', found: !!f.found, eyeL: eye(f.ear_l) || (f.eye_state === 'closed' ? 'closed' : 'open'),
             eyeR: eye(f.ear_r) || (f.eye_state === 'closed' ? 'closed' : 'open'), ear: f.ear,
             mar: f.mar, yawning: !!f.yawning, yawns: f.yawns, nods: f.nods, droopS: f.droop_s, glasses: !!f.glasses,
             gazeOff: !!f.gaze_off, gazeOffS: f.gaze_off_s, yaw: f.yaw_rel ?? f.yaw, pitch: f.pitch, roll: f.roll_rel ?? f.roll,
             perclos: f.perclos, blinkRate: f.blink_rate, faceScore: f.face_score };
  }
  if (src === 'phone' && PHONEFACE.m) {
    const m = PHONEFACE.m;
    return { src: `Phone camera${PHONEFACE.fps ? ` • ${PHONEFACE.fps.toFixed(0)} fps` : ''}`, found: !!m.found,
             eyeL: m.eyeL, eyeR: m.eyeR, ear: m.ear, mar: m.mar, yawning: m.yawning, yawns: m.yawns, nods: m.nods,
             droopS: m.droopS, glasses: false, gazeOff: m.gazeOff, gazeOffS: m.gazeOffS, yaw: m.yaw, pitch: m.pitch,
             roll: m.roll, perclos: m.perclos, blinkRate: m.blinkRate, faceScore: m.faceScore };
  }
  return { src: src === 'phone' ? 'Phone camera (starts with Start Driving)' : src === 'pi' ? 'Pi camera'
                : 'No camera: Pi offline, phone camera off', found: false };
}

function signalsRenderFace() {
  const f = signalsFace();
  const srcEl = document.getElementById('sig-face-src');
  if (srcEl) srcEl.textContent = f.src;
  const has = f.found;
  const cap = (s) => s ? s[0].toUpperCase() + s.slice(1) : '--';
  sigSet('sig-eyes', has ? `L ${cap(f.eyeL)}\nR ${cap(f.eyeR)}` : 'No face', has ? `EAR ${sf(f.ear, 2)}` : '',
         has && (f.eyeL === 'closed' || f.eyeR === 'closed'));
  sigSet('sig-mouth', has ? (f.yawning ? 'Yawning' : (f.mar ?? 0) > 0.35 ? 'Open' : 'Closed') : '--',
         has ? `MAR ${sf(f.mar, 2)}` : '', f.yawning);
  const nose = !has ? '--' : (f.droopS || 0) > 0 ? 'Drooping' : (f.nods || 0) > 0 ? 'Nodding' : 'Steady';
  sigSet('sig-nose', nose, has ? (f.glasses ? 'glasses: nose axis' : 'head nods') : '', nose === 'Drooping');
  sigSet('sig-gaze', has ? (f.gazeOff ? 'Off road' : 'On road') : '--',
         has && f.gazeOff ? `${sf(f.gazeOffS, 1, ' s')}` : '', has && f.gazeOff);
  sigSet('sig-yaw', has ? sf(f.yaw, 0, '°') : '--', 'turn', has && Math.abs(f.yaw || 0) > 28);
  sigSet('sig-pitch', has ? sf(f.pitch, 0, '°') : '--', 'nod', has && Math.abs(f.pitch || 0) > 25);
  sigSet('sig-roll', has ? sf(f.roll, 0, '°') : '--', 'tilt');
  sigSet('sig-perclos', typeof f.perclos === 'number' ? sf(f.perclos * 100, 0, '%') : '--', 'last 60 s',
         (f.perclos || 0) > 0.15);
  sigSet('sig-blinks', sf(f.blinkRate, 0), 'per min');
  sigSet('sig-yawns', sf(f.yawns, 0), 'last 10 min', (f.yawns || 0) >= 2);
  sigSet('sig-nods', sf(f.nods, 0), 'last min', (f.nods || 0) >= 2);
  sigSet('sig-facescore', sf(f.faceScore, 0), '100 = alert', typeof f.faceScore === 'number' && f.faceScore < 50);
  const note = document.getElementById('sig-face-note');
  if (note) note.textContent = has ? '' : 'Face signals appear while a camera watches the driver (Start Driving, or Wake for Calibration).';
}

function signalsRenderDriving() {
  const on = appState.wheelBound;
  const src = document.getElementById('sig-drv-src');
  if (src) src.textContent = on ? 'Logitech G29 • live' : 'Wheel not linked';
  document.getElementById('sig-wheel-link')?.toggleAttribute('hidden', on);
  sigSet('sig-steer', on ? sf(appState.steerDeg, 0, '°') : '--');
  sigSet('sig-rate', on ? sf(appState.steerRate, 0, '°/s') : '--', '', on && appState.steerRate > WHEEL_CONFIG.swerveRateDegPerSec);
  sigSet('sig-throttle', on ? sf(appState.throttle * 100, 0, '%') : '--');
  sigSet('sig-brake', on ? sf(appState.brake * 100, 0, '%') : '--', '', on && appState.brake >= WHEEL_CONFIG.hardBrakeLevel);
  sigSet('sig-reversals', on ? sf(appState.steerReversalsPerMin, 0) : '--', 'per min',
         on && appState.steerReversalsPerMin > WHEEL_CONFIG.erraticReversalsPerMin);
  sigSet('sig-still', on ? sf(appState.steerStillSeconds, 1, ' s') : '--', '', on && appState.steerStillSeconds >= WHEEL_CONFIG.stillSeconds);
  sigSet('sig-drvidx', sf(appState.drivingAnomalyScore, 0, '%'), '29 % of score', appState.drivingAnomalyScore >= 50);
  sigSet('sig-mode', typeof RIG !== 'undefined' && RIG.on ? 'Rig' : 'Car', 'Sensors tab');
  // the DRIFTS driving module (OBD-II), when the Pi is online and it is linked
  const esp = (typeof PI !== 'undefined' && piOnline() && PI.st && PI.st.esp) || null;
  const linked = esp && esp.link && esp.link !== 'disconnected';
  document.getElementById('sig-module')?.toggleAttribute('hidden', !linked);
  if (linked) {
    sigSet('sig-modscore', sf(esp.score, 0), esp.part ? 'driving only' : '', esp.score < 50);
    sigSet('sig-level', esp.lvl || '--');
    sigSet('sig-speed', sf(esp.spd, 0, ' km/h'));
    sigSet('sig-rpm', sf(esp.rpm, 0));
  }
}

function signalsRenderMotion() {
  const on = appState.hardwareSensorsBound;
  const src = document.getElementById('sig-mot-src');
  const rig = typeof RIG !== 'undefined' && RIG.on;
  if (src) src.textContent = !on ? 'Phone sensors not linked' : rig ? 'Phone • ignored in Rig mode' : 'Phone • live';
  sigSet('sig-g', on ? sf(appState.accelG, 2, 'g') : '--', 'total');
  sigSet('sig-gyro', on ? sf(appState.gyroRate, 0, '°/s') : '--', 'rotation');
  sigSet('sig-motidx', sf(appState.motionAnomalyScore, 0, '%'), 'jolts, whips');
  sigSet('sig-share', '0.9%', 'of the score');
}

function signalsRender() {
  if (SIGNALS.open === 'face') signalsRenderFace();
  else if (SIGNALS.open === 'driving') signalsRenderDriving();
  else if (SIGNALS.open === 'motion') signalsRenderMotion();
}

setInterval(signalsRender, 250);
