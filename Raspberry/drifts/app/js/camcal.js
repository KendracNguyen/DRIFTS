// Pi camera calibration (Sensors tab): the driver sits in the oval (red until the face is in
// place, then green), then looks at the road while the Pi takes the road pose (POST /calibrate,
// about 3 s). The Pi camera shows only during the calibration, then closes.
// Status from the Pi's /status.json: face_fit {ok, hint, mirror} and calib_ui {progress}.

const CAMCAL = { phase: 'idle', since: 0, okSince: 0, started: 0, closeTimer: null };
const CAMCAL_FACE_OK_S = 1.2, CAMCAL_GIVE_UP_S = 30, CAMCAL_SHOW_DONE_S = 3;

function camcalEl(id) { return document.getElementById(id); }

function camcalSetPill(text, color) {
  const p = camcalEl('camcal-status-pill');
  if (p) { p.textContent = text; p.style.color = color || ''; }
}

function camcalShow(on) {
  camcalEl('camcal-preview').hidden = !on;
  camcalEl('camcal-status').hidden = !on;
  camcalEl('camcal-action').hidden = on;
  const img = camcalEl('camcal-img');
  if (on) img.src = piUrl('/stream.mjpg') + '?cal=' + Date.now();     // the Pi encodes only while watched
  else img.removeAttribute('src');                                     // closes the stream
}

function camcalHint(text, cls) {
  const h = camcalEl('camcal-hint');
  h.textContent = text;
  h.className = 'camcal-hint' + (cls ? ' ' + cls : '');
}

function startCameraCalibration() {
  if (typeof PI === 'undefined' || !piOnline()) {
    showToast('Connect to the DRIFTS Pi first: open the app from the Pi, or set the module address in Profile.');
    return;
  }
  clearTimeout(CAMCAL.closeTimer);
  Object.assign(CAMCAL, { phase: 'fitting', since: Date.now(), okSince: 0, started: 0 });
  camcalEl('camcal-done').hidden = true;
  camcalEl('camcal-fill').style.width = '0%';
  camcalShow(true);
  camcalHint('Put your face in the oval', 'bad');
  camcalSetPill('Checking face', '#FF9500');
  logEvent('[CAL] Pi camera calibration: face check.');
}

async function camcalBeginRoadPose() {
  CAMCAL.phase = 'calibrating';
  CAMCAL.started = Date.now();
  camcalHint('Look at the road and hold still', 'ok');
  camcalSetPill('Calibrating', '#FF9500');
  try { await fetch(piUrl('/calibrate'), { method: 'POST' }); }
  catch (e) { camcalFinish(false, 'Could not reach the Pi'); }
}

function camcalFinish(ok, why) {
  CAMCAL.phase = ok ? 'done' : 'idle';
  if (ok) {
    camcalEl('camcal-fill').style.width = '100%';
    camcalEl('camcal-done').hidden = false;
    camcalHint('Calibration complete', 'ok');
    camcalSetPill('Calibrated', '#34C759');
    logEvent('[CAL] Pi camera calibrated: road pose saved.');
    CAMCAL.closeTimer = setTimeout(() => { camcalShow(false); CAMCAL.phase = 'idle'; }, CAMCAL_SHOW_DONE_S * 1000);
  } else {
    camcalShow(false);
    camcalSetPill('Not calibrated', '#FF3B30');
    camcalEl('camcal-sub').textContent = (why || 'Calibration stopped') + '. Tap to try again.';
    logEvent(`[CAL] ${why || 'Calibration stopped'}.`, 'warn');
  }
}

function camcalTick() {
  const lbl = camcalEl('camcal-source-lbl');
  if (lbl) lbl.textContent = (typeof PI !== 'undefined' && piOnline()) ? 'Ready' : 'Pi not connected';
  if (CAMCAL.phase === 'idle' || CAMCAL.phase === 'done') return;
  const st = PI.st || {};
  const now = Date.now();
  const fit = st.face_fit;                      // null: the Pi runs without the face mesh
  const img = camcalEl('camcal-img');
  img.classList.toggle('mirrored', !(fit && fit.mirror));   // a selfie view, like the LCD
  const oval = camcalEl('camcal-oval');

  if (CAMCAL.phase === 'fitting') {
    if (!fit) { camcalBeginRoadPose(); return; }            // no face check possible: straight to the pose
    oval.classList.toggle('ok', !!fit.ok);
    camcalHint(fit.ok ? 'Face in the oval: hold it' : (fit.hint || 'Look at the camera'), fit.ok ? 'ok' : 'bad');
    if (fit.ok) {
      CAMCAL.okSince = CAMCAL.okSince || now;
      if (now - CAMCAL.okSince >= CAMCAL_FACE_OK_S * 1000) camcalBeginRoadPose();
    } else {
      CAMCAL.okSince = 0;
    }
    if (now - CAMCAL.since > CAMCAL_GIVE_UP_S * 1000) camcalFinish(false, 'No face found in the oval');
    return;
  }

  // calibrating: the Pi's quick calibration, until it reports done (calib_ui gone)
  oval.classList.add('ok');
  const cu = st.calib_ui;
  if (cu && cu.mode === 'quick') camcalEl('camcal-fill').style.width = Math.round((cu.progress || 0) * 100) + '%';
  if (!cu && now - CAMCAL.started > 1500) camcalFinish(true);
  else if (now - CAMCAL.started > 20000) camcalFinish(false, 'The calibration did not finish');
}

setInterval(camcalTick, 250);
