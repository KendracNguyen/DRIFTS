// Main sensor-to-vision fusion loop and intervention outputs.

// ============================================================================
// MAIN SENSOR-TO-VISION FUSION LOOP
// ============================================================================
let lastTick = performance.now();
const SCORE_WEIGHTS = { eyes: 0.45, gaze: 0.25, driving: 0.291, motion: 0.009 };   // sums to 1

function updateFusionPipeline() {
  const now = performance.now();
  const dt = (now - lastTick) / 1000;
  lastTick = now;

  // 1. Update Stage 1 Sensor Telemetry (phone IMU events arrive via handleDeviceMotion)
  if (appState.hardwareSensorsBound || appState.wheelBound || appState.atsConnected) {
    // Fades by time, not per screen refresh (a 120 Hz phone used to recover twice as fast)
    const fade = appState.anomalyDecayPerSec * Math.min(dt, 0.25);
    appState.drivingAnomalyScore = Math.max(0, appState.drivingAnomalyScore - fade);
    appState.motionAnomalyScore = Math.max(0, appState.motionAnomalyScore - fade);
  }

  // 1b. Poll the G29 wheel and pedals (adds anomaly impulses on swerves, drift-and-jerk, panic brakes)
  pollWheel(now, dt);
  renderWheel();

  // Erratic driving (Stage 1 above 50 %) opens a 7 s verification window: the camera is
  // already watching while driving, so a closed-eye or looking-away episode in that window
  // (or at any time) counts as a camera alert. Without any camera the sensors' alert counts
  // by itself (js/vision.js).
  if (appState.sessionActive && appState.drivingAnomalyScore >= 50 && now > (appState.verifyUntil || 0)) {
    activateStage2Vision(appState.lastAnomalyReason
      ? `${appState.lastAnomalyReason}: checking the driver`
      : 'Erratic driving: checking the driver', appState.lastAnomalySource || 'S');
  }
  appState.lastAnomalyReason = null;
  appState.lastAnomalySource = null;

  // 2. The driver's face, from whichever camera js/camsource.js picked (Pi first, else phone)
  let isEyesClosed = false;
  let isLookingAway = false;
  let isHeadDown = false;
  const face = appState.face || { source: 'none', found: false };
  appState.visionActive = appState.sessionActive && face.source !== 'none';
  appState.faceDetected = !!face.found;

  if (appState.visionActive && face.found) {
    if (typeof face.ear === 'number') appState.ear = face.ear;
    appState.yaw = typeof face.yaw === 'number' ? face.yaw : 0;
    appState.pitch = typeof face.pitch === 'number' ? face.pitch : 0;
    // A closure only counts once it outlasts a normal blink
    appState.eyesClosedFor = face.closed ? (face.closedFor || 0) : 0;
    isEyesClosed = face.closed && appState.eyesClosedFor >= CAMERA_CONFIG.blinkToleranceSec;
    // Looking away only counts after 2 s (mirror and blind-spot checks are shorter)
    const away = Math.abs(appState.yaw) > CAMERA_CONFIG.lookAwayYawDeg || Math.abs(appState.pitch) > CAMERA_CONFIG.lookAwayPitchDeg;
    appState.lookAwaySince = away ? (appState.lookAwaySince || now) : null;
    isLookingAway = away && (now - appState.lookAwaySince) >= CAMERA_CONFIG.lookAwaySec * 1000;
    appState.perclos = typeof face.perclos === 'number' ? Math.round(face.perclos * 100) : 0;
  } else {
    appState.eyesClosedFor = 0;
    appState.lookAwaySince = null;
    appState.perclos = Math.max(0, Math.round(appState.perclos * 0.98));
  }
  isHeadDown = appState.visionActive && headDownCheck(now, face);
  if (isHeadDown) isLookingAway = false;          // its own, stronger alert

  // 3. Compute Unified Fusion Alertness Score
  const gazePenalty = isLookingAway ? 75 : (appState.visionActive && face.found
    ? Math.min(CAMERA_CONFIG.gazeGradedMax, Math.max(0, Math.abs(appState.yaw) - 10) * 0.9) : 0);
  // No signs of fatigue right now: the slow parts of the score (PERCLOS looks back 60 s) fade out
  const clearK = clearFade(now, face, isEyesClosed || isLookingAway || isHeadDown);
  const eyePenalty = (isEyesClosed || isHeadDown) ? 85 : appState.perclos * clearK;
  const sensorPenalty = Math.round(appState.drivingAnomalyScore);        // G29 wheel / ATS / car
  const motionPenalty = Math.round(appState.motionAnomalyScore);         // the phone's own motion sensors

  // Face 70 % (eyes 45 + gaze 25), driving 29.1 %, phone motion 0.9 %: the phone moves in its
  // mount or a hand for reasons that aren't driving, so it is measured but barely counts.
  const fatigueIndex = (SCORE_WEIGHTS.eyes * eyePenalty) + (SCORE_WEIGHTS.driving * sensorPenalty) +
                       (SCORE_WEIGHTS.motion * motionPenalty) + (SCORE_WEIGHTS.gaze * gazePenalty);
  appState.liveScore = Math.max(0, Math.min(100, Math.round(100 - fatigueIndex)));

  // UFAS shown to the driver: capped by the session ceiling, which only climbs back slowly
  recoverUfasCeiling(dt);
  appState.alertnessScore = appState.sessionActive
    ? Math.max(0, Math.min(Math.round(appState.ufasCeiling), appState.liveScore))
    : appState.liveScore;
  trackTripScore();

  // 4. Update DOM Readouts
  document.getElementById('tele-gforce').textContent = `${appState.accelG.toFixed(2)}g`;
  document.getElementById('tele-gyro').textContent = `${appState.gyroRate.toFixed(1)}°/s`;
  const anomEl = document.getElementById('tele-anomaly');
  anomEl.textContent = `${Math.round(appState.motionAnomalyScore)}%`;     // the phone sensors' card
  anomEl.style.color = appState.motionAnomalyScore >= 50 ? '#FF3B30' : '#34C759';


  // Update Gauge & Status
  let color = '#34C759';
  let statusLabel = 'Driving Normal • Alert';
  // Hysteresis: a band starts below its line and ends only a few points above it, so a score
  // hovering at the line doesn't switch the seat and buzzer on and off
  const prevBand = appState.scoreBand || 'ok';
  // Score levels (a band ends 3 points above its line, so a score sitting on the line doesn't flicker):
  //   under 80  voice: "You seem tired. Consider taking a break soon."
  //   under 70  + buzzer
  //   under 60  + seat vibration
  const sc = appState.liveScore;
  const redByScore = sc < SCORE_LEVELS.seat || (prevBand === 'red' && sc < SCORE_LEVELS.seat + 3);
  const beepByScore = sc < SCORE_LEVELS.beep || ((prevBand === 'beep' || prevBand === 'red') && sc < SCORE_LEVELS.beep + 3);
  const cautionByScore = sc < SCORE_LEVELS.voice || (prevBand !== 'ok' && sc < SCORE_LEVELS.voice + 3);
  // A low score alerts only while it is NOT improving: climbing back = the driver is recovering,
  // so the seat and buzzer stay off. What the camera sees right now (eyes closed, head down,
  // looking away) always alerts.
  const recovering = appState.sessionActive && scoreRecovering(now, appState.liveScore);
  const faceEvent = appState.visionActive && (isEyesClosed || isLookingAway || isHeadDown);
  // No alert of any kind until Start Driving: parked, the wheel or a face can't set off the seat or buzzer
  if (appState.sessionActive && (redByScore || cautionByScore || appState.drivingAnomalyScore >= 50)
      && recovering && !faceEvent) {
    appState.scoreBand = redByScore ? 'red' : beepByScore ? 'beep' : 'caution';
    appState.criticalStateStart = null;
    color = redByScore ? '#FF3B30' : '#FF9500';
    statusLabel = 'Score improving • Alerts off';
    setInterventionState('seat', false);
    setInterventionState('audio', false);
  } else if (appState.sessionActive && (redByScore || faceEvent)) {
    appState.scoreBand = 'red';
    color = '#FF3B30';
    statusLabel = isHeadDown ? 'CRITICAL: HEAD DOWN' : isEyesClosed ? 'CRITICAL: MICROSLEEP VERIFIED'
      : isLookingAway ? 'WARNING: DRIVER DISTRACTED' : 'LOW ALERTNESS • Take a break';
    setInterventionState('seat', true);
    if (!faceEvent) sayTired(now);

    // 1-second delay before activating the audio buzzer
    if (!appState.criticalStateStart) {
      appState.criticalStateStart = now;
      // A face-verified episode is a camera alert (lowers the UFAS ceiling), at most one per 15 s
      if (appState.sessionActive && (isEyesClosed || isLookingAway || isHeadDown) && now - (appState.lastCameraAlertAt || -1e9) > 15000) {
        appState.lastCameraAlertAt = now;
        const why = isHeadDown ? 'Head dropped forward' : isEyesClosed ? `Eyes closed ${appState.eyesClosedFor.toFixed(1)} s` : 'Looking away from the road';
        applyCameraAlertPenalty(now < (appState.verifyUntil || 0) ? appState.verifySource || 'S' : 'C',
                                `${why} (${face.source === 'pi' ? 'Pi camera' : 'phone camera'})`);
      }
      if (isHeadDown) tripEvent('eyes', 'Head dropped forward. Seat vibration and buzzer on.');
      else if (isEyesClosed) tripEvent('eyes', `Eyes closed longer than a blink (${appState.eyesClosedFor.toFixed(1)} s). Seat vibration on, buzzer after 1 s.`);
      else if (isLookingAway) tripEvent('distract', `Driver looking away from the road (yaw ${Math.round(appState.yaw)}°, pitch ${Math.round(appState.pitch)}°).`);
    }
    if (isHeadDown || now - appState.criticalStateStart >= 1000) {   // head down: the buzzer at once
      setInterventionState('audio', true);
      playAlertChime(appState.sirenFreq, 0.18);
    } else {
      setInterventionState('audio', false);
    }
  } else if (appState.sessionActive && (appState.drivingAnomalyScore >= 50 || beepByScore)) {
    // Under 70 (or erratic driving) and not improving: the buzzer, no seat vibration
    appState.scoreBand = 'beep';
    appState.criticalStateStart = null;
    color = '#FF9500';
    statusLabel = appState.drivingAnomalyScore >= 50 ? 'Erratic driving • Checking the driver' : 'Tired • Take a break soon';
    setInterventionState('seat', false);
    setInterventionState('audio', true);
    sayTired(now);
  } else if (appState.sessionActive && cautionByScore) {
    // Under 80 and not improving: the voice only
    appState.scoreBand = 'caution';
    appState.criticalStateStart = null;
    color = '#FFCC00';
    statusLabel = 'You seem tired • Consider a break';
    setInterventionState('seat', false);
    setInterventionState('audio', false);
    sayTired(now);
  } else {
    appState.scoreBand = 'ok';
    appState.criticalStateStart = null;
    setInterventionState('seat', false);
    setInterventionState('audio', false);
    if (!appState.sessionActive) {
      color = '#8E8E93';
      statusLabel = 'Not Driving • Tap Start Driving';
    } else if (appState.visionActive && !face.found) {
      color = '#FF9500';
      statusLabel = 'Driving • Camera can\'t see your face';
    } else if (appState.alertnessScore < 100) {
      color = appState.alertnessScore >= 75 ? '#34C759' : appState.alertnessScore >= 50 ? '#FF9500' : '#FF3B30';
      statusLabel = `Recovering • ${appState.cameraAlerts} camera alert${appState.cameraAlerts === 1 ? '' : 's'}`;
    }
  }

  const scoreNum = document.getElementById('score-num');
  const gaugeFg = document.getElementById('gauge-fg');
  const statusEl = document.getElementById('status-text');

  scoreNum.textContent = appState.alertnessScore;
  document.getElementById('gauge-wrap').classList.toggle('idle', !appState.sessionActive);
  scoreNum.style.color = color;
  gaugeFg.setAttribute('stroke', color);
  gaugeFg.setAttribute('stroke-dashoffset', CIRC - (CIRC * appState.alertnessScore / 100));
  statusEl.textContent = statusLabel;
  statusEl.style.color = color;

  // The three score lines (Home): how much each group is pulling the score down right now
  const facePenalty = (SCORE_WEIGHTS.eyes * eyePenalty + SCORE_WEIGHTS.gaze * gazePenalty) / (SCORE_WEIGHTS.eyes + SCORE_WEIGHTS.gaze);
  for (const [id, v] of [['bar-driving', sensorPenalty], ['bar-face', facePenalty], ['bar-motion', motionPenalty]]) {
    const el = document.getElementById(id);
    if (el) { el.style.width = `${Math.round(v)}%`; el.style.background = color; }
  }
  appState.penalties = { driving: sensorPenalty, face: facePenalty, eyes: eyePenalty, gaze: gazePenalty, motion: motionPenalty };

  // 5. Mirror state to the Bluetooth module (only sends on change / once per second)
  bleSyncState(now);

  requestAnimationFrame(updateFusionPipeline);
}

// Fast recovery: once the driver shows no sign of fatigue (face in view, eyes open, looking at
// the road, not yawning, calm wheel) for CLEAR_START_S, the eye-closure history (PERCLOS, a
// 60 s look-back) stops counting, fading out over CLEAR_FADE_S; the camera-alert ceiling then
// climbs CLEAR_RECOVERY_X times faster and without its wait (js/session.js). Any sign resets it.
const CLEAR_START_S = 3, CLEAR_FADE_S = 12, CLEAR_RECOVERY_X = 3;

function clearFade(now, face, signNow) {
  const clear = appState.sessionActive && appState.visionActive && face.found && !face.closed && !signNow
    && !face.yawning && appState.drivingAnomalyScore < 25;
  if (!clear) { appState.clearSince = null; appState.clearFor = 0; return 1; }
  if (appState.clearSince == null) appState.clearSince = now;
  appState.clearFor = (now - appState.clearSince) / 1000;
  return Math.max(0, Math.min(1, 1 - (appState.clearFor - CLEAR_START_S) / CLEAR_FADE_S));
}

// The score levels (see the bands in updateFusionPipeline)
const SCORE_LEVELS = { voice: 80, beep: 70, seat: 60 };

// "You seem tired. Consider taking a break soon." once when the score drops under 80, then
// every TIRED_REPEAT_MS while it stays down and isn't improving. On the DRIFTS Pi's LCD
// speaker (POST /say, the Piper clip LEVEL1), else this phone's own voice.
const TIRED_TEXT = 'You seem tired. Consider taking a break soon.';
const TIRED_REPEAT_MS = 60000;
let tiredSaidAt = -1e9;

function sayTired(now) {
  if (now - tiredSaidAt < TIRED_REPEAT_MS) return;
  tiredSaidAt = now;
  logEvent('Voice: ' + TIRED_TEXT);
  const phone = () => {
    try {
      if (!('speechSynthesis' in window)) return;
      const u = new SpeechSynthesisUtterance(TIRED_TEXT);
      u.rate = 0.95;
      window.speechSynthesis.speak(u);
    } catch (e) {}
  };
  if (typeof piOnline === 'function' && piOnline() && typeof piUrl === 'function') {
    fetch(piUrl('/say?name=LEVEL1'), { method: 'POST' })
      .then(r => { if (r.status === 409) phone(); })          // the Pi has no LCD speaker
      .catch(phone);
  } else {
    phone();
  }
}

// Is the live score climbing back? Compares the last 2 s with 8-10 s ago (sampled twice a
// second). Improving = up SCORE_RECOVER_PTS or more; it stays "recovering" until the score
// starts falling again, so a flat stretch on the way up doesn't switch the alerts back on.
const SCORE_RECOVER_PTS = 3;
const SCORE_HIST = { pts: [], lastAt: -1e9, recovering: false };

function scoreRecovering(now, score) {
  const H = SCORE_HIST;
  if (now - H.lastAt >= 500) {
    H.lastAt = now;
    H.pts.push({ t: now, s: score });
    while (H.pts.length && now - H.pts[0].t > 12000) H.pts.shift();
  }
  const mean = (a, b) => {
    const xs = H.pts.filter(p => now - p.t >= a && now - p.t <= b).map(p => p.s);
    return xs.length ? xs.reduce((x, y) => x + y, 0) / xs.length : null;
  };
  const recent = mean(0, 2000), before = mean(8000, 10000);
  if (recent === null || before === null) { H.recovering = false; return false; }
  const trend = recent - before;
  H.recovering = trend >= SCORE_RECOVER_PTS || (H.recovering && trend > -1);
  return H.recovering;
}

// Head dropped forward (CAMERA_CONFIG.headDown*): pitch past the limit for headDownHoldSec, or
// the face lost while the head was already going down (for up to headLostSec)
const HEAD = { since: null, lastPitch: null, lostAt: null };

function headDownCheck(now, face) {
  const C = CAMERA_CONFIG;
  if (face.found && typeof face.pitch === 'number') {
    HEAD.lostAt = null;
    HEAD.lastPitch = face.pitch;
    if (face.pitch >= C.headDownPitchDeg) { if (HEAD.since === null) HEAD.since = now; }
    else HEAD.since = null;
    return HEAD.since !== null && now - HEAD.since >= C.headDownHoldSec * 1000;
  }
  HEAD.since = null;
  if (HEAD.lastPitch === null || HEAD.lastPitch < C.headFallingDeg) return false;
  if (HEAD.lostAt === null) HEAD.lostAt = now;
  return now - HEAD.lostAt <= C.headLostSec * 1000;
}

// An intervention switched off on Sensors stays off (js/interventions.js); force = a Test tap
function setInterventionState(type, active, force = false) {
  if (active && !force && typeof intvEnabled === 'function' && !intvEnabled(type)) active = false;
  if (!force && typeof INTV !== 'undefined' && INTV.testing && INTV.testing[type]) return;   // a Test is running
  bleOutputs[type] = active;
  const pill = document.getElementById('pill-' + type);       // Sensors: firing right now?
  if (!pill) return;
  pill.classList.toggle('on', active);
  pill.textContent = active ? 'Firing' : 'Ready';
}
