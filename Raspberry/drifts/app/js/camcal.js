// Camera calibration: the driver sits in the oval (red until the face is in place, then green),
// then looks at the road for about 3 s, which becomes their "eyes on the road" pose.
//
// Two places start it:
//   Home  -> Driver Camera Feed -> Wake for Calibration (any camera)
//   Sensors -> Pi Camera • Calibration (the Pi only)
// Two cameras do it:
//   Pi    -> the Pi's stream, its face_fit for the oval, POST /calibrate for the road pose
//   phone -> the phone camera (js/phoneface.js): the same oval rules, and the 3 s of head
//            angles become the phone's neutral
// The camera picture shows only during a calibration, then the card goes back to sleep.
//
// The Home card also shows the camera's state the rest of the time:
//   parked: SLEEPING / Standby (Saves Battery)   driving: WATCHING (picture hidden)

const CAMCAL = { phase: 'idle', view: null, src: null, since: 0, okSince: 0, started: 0, closeTimer: null, samples: [] };
const CAMCAL_FACE_OK_S = 1.2, CAMCAL_GIVE_UP_S = 30, CAMCAL_SHOW_DONE_S = 3, CAMCAL_POSE_S = 3;

const CAMCAL_VIEWS = {
  sensors: { img: 'camcal-img', canvas: null, oval: 'camcal-oval', done: 'camcal-done', fill: 'camcal-fill',
             hint: 'camcal-hint', pill: 'camcal-status-pill' },
  home:    { img: 'home-cal-img', canvas: 'vision-canvas', oval: 'home-cal-oval', done: 'home-cal-done',
             fill: 'cam-timer-bar-fill', hint: 'home-cal-hint', pill: 'vision-state-pill' },
};

function camcalEl(id) { return id ? document.getElementById(id) : null; }
function camcalV(key) { return camcalEl(CAMCAL_VIEWS[CAMCAL.view || 'sensors'][key]); }
function camcalPiReady() { return typeof PI !== 'undefined' && piOnline() && PI.st && PI.st.face; }

function camcalSetPill(text, color) {
  if (CAMCAL.view === 'home') { homeCamRender(); return; }
  const p = camcalEl('camcal-status-pill');
  if (p) { p.textContent = text; p.style.color = color || ''; }
}

function camcalHint(text, cls) {
  const h = camcalV('hint');
  if (!h) return;
  h.textContent = text;
  h.className = (CAMCAL.view === 'home' ? 'hud-chip' : 'camcal-hint') + (cls ? ' ' + cls : '');
}

function camcalFill(frac) {
  const pct = Math.round(Math.max(0, Math.min(1, frac)) * 100) + '%';
  const f = camcalV('fill');
  if (f) f.style.width = pct;
  if (CAMCAL.view === 'home') { const t = camcalEl('cam-timer-inline-txt'); if (t) t.textContent = pct; }
}

// Show / hide the picture for the active view
function camcalShow(on) {
  const v = CAMCAL_VIEWS[CAMCAL.view || 'sensors'];
  if (CAMCAL.view === 'home') {
    const card = camcalEl('vision-card');
    if (on) card.classList.remove('collapsed');
    if (!on) card.classList.add('collapsed');            // back to the folded SLEEPING / WATCHING bar
    camcalEl('vision-standby-overlay').classList.toggle('hidden', on);
    camcalEl('home-cal-oval').hidden = !on || CAMCAL.src === 'phone';   // the phone preview draws its own oval
    camcalEl('home-cal-hud').hidden = !on;
  } else {
    camcalEl('camcal-preview').hidden = !on;
    camcalEl('camcal-status').hidden = !on;
    camcalEl('camcal-action').hidden = on;
  }
  const img = camcalEl(v.img), canvas = camcalEl(v.canvas);
  const usePi = on && CAMCAL.src === 'pi';
  if (img) {
    img.hidden = CAMCAL.view === 'home' ? !usePi : false;
    if (usePi) img.src = piUrl('/stream.mjpg') + '?cal=' + Date.now();   // the Pi encodes only while watched
    else img.removeAttribute('src');                                       // closes the stream
  }
  if (canvas) canvas.hidden = !(on && CAMCAL.src === 'phone');
  if (CAMCAL.src === 'phone') {
    CAMSRC.calibrating = on;
    PHONEFACE.preview = on ? canvas : null;
    camsourceTick();
  }
  if (!on) camcalEl(v.done).hidden = true;
}

// view: 'home' (any camera) or 'sensors' (the Pi card)
function startCameraCalibration(view = 'sensors') {
  const src = camcalPiReady() ? 'pi'
    : view === 'home' && typeof phoneCameraEnabled === 'function' && phoneCameraEnabled() ? 'phone' : null;
  if (!src) {
    showToast(view === 'home'
      ? 'No camera: turn on Use Phone Camera in Sensors, or connect the DRIFTS Pi.'
      : 'Connect to the DRIFTS Pi first: open the app from the Pi, or set the module address in Profile.');
    return;
  }
  if (CAMCAL.phase !== 'idle' && CAMCAL.phase !== 'done') camcalShow(false);   // one at a time
  clearTimeout(CAMCAL.closeTimer);
  Object.assign(CAMCAL, { phase: 'fitting', view, src, since: Date.now(), okSince: 0, started: 0, samples: [] });
  camcalV('done').hidden = true;
  camcalFill(0);
  camcalShow(true);
  camcalHint('Put your face in the oval', 'bad');
  camcalSetPill('Checking face', '#FF9500');
  logEvent(`[CAL] ${src === 'pi' ? 'Pi' : 'Phone'} camera calibration: face check.`);
}

async function camcalBeginRoadPose() {
  CAMCAL.phase = 'calibrating';
  CAMCAL.started = Date.now();
  CAMCAL.samples = [];
  camcalHint('Look at the road and hold still', 'ok');
  camcalSetPill('Calibrating', '#FF9500');
  if (CAMCAL.src === 'pi') {
    try { await fetch(piUrl('/calibrate'), { method: 'POST' }); }
    catch (e) { camcalFinish(false, 'Could not reach the Pi'); }
  }
}

function camcalFinish(ok, why) {
  CAMCAL.phase = ok ? 'done' : 'idle';
  if (ok) {
    camcalFill(1);
    camcalV('done').hidden = false;
    camcalHint('Calibration complete', 'ok');
    camcalSetPill('Calibrated', '#34C759');
    logEvent(`[CAL] ${CAMCAL.src === 'pi' ? 'Pi' : 'Phone'} camera calibrated: road pose saved.`);
    if (typeof rememberCalibration === 'function') rememberCalibration();   // "Use last calibration" (js/session.js)
    CAMCAL.closeTimer = setTimeout(() => { camcalShow(false); CAMCAL.phase = 'idle'; homeCamRender(); },
                                   CAMCAL_SHOW_DONE_S * 1000);
  } else {
    camcalShow(false);
    camcalSetPill('Not calibrated', '#FF3B30');
    const sub = camcalEl('camcal-sub');
    if (sub && CAMCAL.view === 'sensors') sub.textContent = (why || 'Calibration stopped') + '. Tap to try again.';
    showToast((why || 'Calibration stopped') + '. Try again.');
    logEvent(`[CAL] ${why || 'Calibration stopped'}.`, 'warn');
  }
  homeCamRender();
}

// The face check and road pose, from the camera in use
function camcalFit() {
  if (CAMCAL.src === 'pi') return (PI.st || {}).face_fit || null;   // null: the Pi has no face mesh
  const m = PHONEFACE.m;
  if (PHONEFACE.state !== 'running') return { ok: false, hint: 'Starting the camera…' };
  return m && m.found ? m.fit : { ok: false, hint: 'Look at the road' };
}

function camcalTick() {
  const lbl = camcalEl('camcal-source-lbl');
  if (lbl) lbl.textContent = (typeof PI !== 'undefined' && piOnline()) ? 'Ready' : 'Pi not connected';
  if (CAMCAL.phase === 'idle' || CAMCAL.phase === 'done') { homeCamRender(); return; }
  const now = Date.now();
  const fit = camcalFit();
  const img = camcalV('img');
  if (img && CAMCAL.src === 'pi') img.classList.toggle('mirrored', !(fit && fit.mirror));   // selfie view, like the LCD
  const oval = camcalV('oval');
  const pose = camcalEl('hud-pose');
  if (pose && appState.face && appState.face.found)
    pose.textContent = `${Math.round(appState.face.yaw || 0)}° / ${Math.round(appState.face.pitch || 0)}°`;

  if (CAMCAL.phase === 'fitting') {
    if (!fit) { camcalBeginRoadPose(); return; }            // no face check possible: straight to the pose
    oval.classList.toggle('ok', !!fit.ok);
    camcalHint(fit.ok ? 'Face in the oval: hold it' : (fit.hint || 'Look at the road'), fit.ok ? 'ok' : 'bad');
    if (fit.ok) {
      CAMCAL.okSince = CAMCAL.okSince || now;
      if (now - CAMCAL.okSince >= CAMCAL_FACE_OK_S * 1000) camcalBeginRoadPose();
    } else {
      CAMCAL.okSince = 0;
    }
    if (now - CAMCAL.since > CAMCAL_GIVE_UP_S * 1000) camcalFinish(false, 'No face found in the oval');
    homeCamRender();
    return;
  }

  // calibrating
  oval.classList.add('ok');
  if (CAMCAL.src === 'pi') {                     // the Pi's quick calibration, until calib_ui is gone
    const cu = (PI.st || {}).calib_ui;
    if (cu && cu.mode === 'quick') camcalFill(cu.progress || 0);
    if (!cu && now - CAMCAL.started > 1500) camcalFinish(true);
    else if (now - CAMCAL.started > 20000) camcalFinish(false, 'The calibration did not finish');
  } else {                                       // phone: 3 s of head angles -> the neutral
    const m = PHONEFACE.m;
    if (m && m.found && typeof m.rawYaw === 'number') CAMCAL.samples.push([m.rawYaw, m.rawPitch]);
    const frac = (now - CAMCAL.started) / (CAMCAL_POSE_S * 1000);
    camcalFill(frac);
    if (frac >= 1) {
      if (CAMCAL.samples.length >= 5 && phonefaceSetNeutral(CAMCAL.samples)) camcalFinish(true);
      else camcalFinish(false, 'The camera lost your face');
    }
  }
  homeCamRender();
}

// ---------------------------------------------------------------- Home: Driver Camera Feed card
function homeCamRender() {
  const pill = camcalEl('vision-state-pill'), lbl = camcalEl('cam-timer-lbl'), card = camcalEl('vision-card');
  if (!pill || !card) return;
  const busy = CAMCAL.view === 'home' && CAMCAL.phase !== 'idle';
  const src = typeof CAMSRC !== 'undefined' ? CAMSRC.source : 'none';
  const camName = (s) => s === 'pi' ? 'Pi camera' : s === 'phone' ? 'phone camera' : 'no camera';
  card.classList.toggle('calibrating', busy);
  pill.classList.remove('active', 'watching');
  let p, l;
  if (busy) {
    p = CAMCAL.phase === 'fitting' ? 'CHECKING FACE' : CAMCAL.phase === 'calibrating' ? 'CALIBRATING' : 'CALIBRATED';
    l = `Calibrating • ${camName(CAMCAL.src)}`;
    pill.classList.add(CAMCAL.phase === 'done' ? 'watching' : 'active');
  } else if (appState.sessionActive && src !== 'none') {
    p = 'WATCHING'; l = `Watching • ${camName(src)}`;
    pill.classList.add('watching');
  } else if (appState.sessionActive) {
    p = 'OFF'; l = 'No camera: sensors only';
  } else {
    p = 'SLEEPING'; l = 'Standby (Saves Battery)';
  }
  pill.textContent = p;
  if (lbl) lbl.textContent = l;
  // the standby curtain's words follow the state
  const title = camcalEl('standby-title'), text = camcalEl('standby-text');
  if (title && text && !busy) {
    if (appState.sessionActive && src !== 'none') {
      title.textContent = 'Watching the Driver';
      text.textContent = `The ${camName(src)} is watching while you drive. The picture stays hidden so it doesn't distract you.`;
    } else if (appState.sessionActive) {
      title.textContent = 'No Camera';
      text.textContent = 'The DRIFTS Pi is offline and the phone camera is off (Sensors). DRIFTS is using the sensors only.';
    } else {
      title.textContent = 'Camera in Low-Power Standby';
      text.textContent = document.body.classList.contains('hosted')
        ? `Watches the driver once you start driving: this phone's camera. (The Raspberry Pi camera is used on the DRIFTS Pi page.)`
        : `Watches the driver once you start driving: the Raspberry Pi camera first, or this phone's camera when the Pi is offline.`;
    }
  }
}

setInterval(camcalTick, 250);
