// Phone-camera face check: MediaPipe Face Landmarker (models/face_landmarker.task, the same
// model the Pi runs) on the phone's front camera, used when the DRIFTS Pi is offline
// (js/camsource.js decides). Runs continuously while driving, about 12 frames a second.
//
// Eyes: the same method as the Pi (Raspberry/drifts/facesignals.py EyeTracker), ported:
//   EAR measured in real pixels (not stretched 0-1 coordinates), turned into "openness"
//   against this driver's own open-eye EAR (85th percentile of the last minute), plus the
//   model's own eyeBlink output as a cross-check. Closed = eyeBlink >= 0.5 or openness < 0.30.
//   PERCLOS (P80) = share of the last 60 s with the eyes at least 80 % closed.
// Head: yaw / pitch / roll from the model's facial transformation matrix, relative to the
//   driver's own neutral (median of the last 30 s), like the Pi.
// Tested on the Simuletic DMS frames: 93 % of closed-eye frames caught, 0 % false "closed".

const PHONEFACE = {
  state: 'off',               // off | loading | running | error
  error: null,
  lm: null, video: null, stream: null, timer: null,
  frames: 0, fpsT0: 0, fps: 0, lastTs: 0,
  m: null,                    // latest metrics (see phonefaceMetrics)
  // eye tracker state
  ears: [], samples: [], blinks: [], closed: false, closedSince: null,
  yawN: [], pitchN: [], neutralYaw: null, neutralPitch: null,
  preview: null,              // canvas to draw on while the Sensors card is open
};

const PF_INTERVAL_MS = 80;    // ~12 fps: enough for blinks (100-400 ms), easy on battery and heat
const PF_WINDOW_S = 60;
const PF_CDN = 'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.14';
const PF_EAR_R = [33, 160, 158, 133, 153, 144], PF_EAR_L = [362, 385, 387, 263, 373, 380];

function pfAsset(path) { return new URL(path, document.baseURI).href; }

async function phonefaceLoad() {
  const vision = await import(pfAsset('vendor/tasks-vision/vision_bundle.mjs'));
  const simd = await vision.FilesetResolver.isSimdSupported();
  const fileset = simd
    ? { wasmLoaderPath: pfAsset('vendor/tasks-vision/wasm/vision_wasm_internal.js'),
        wasmBinaryPath: pfAsset('vendor/tasks-vision/wasm/vision_wasm_internal.wasm') }
    : await vision.FilesetResolver.forVisionTasks(PF_CDN + '/wasm');   // older phones: needs internet
  const opts = (delegate) => ({
    baseOptions: { modelAssetPath: pfAsset('models/face_landmarker.task'), delegate },
    runningMode: 'VIDEO', numFaces: 1,
    outputFaceBlendshapes: true, outputFacialTransformationMatrixes: true,
  });
  try { return await vision.FaceLandmarker.createFromOptions(fileset, opts('GPU')); }
  catch (e) { return await vision.FaceLandmarker.createFromOptions(fileset, opts('CPU')); }
}

// Load the engine without opening the camera, so it is ready the moment the Pi drops out
// (a browser that opened the app from the Pi can't download it once the Pi is gone).
function phonefacePreload() {
  if (!PHONEFACE.lm && !PHONEFACE.lmPromise) {
    PHONEFACE.lmPromise = phonefaceLoad().then(lm => { PHONEFACE.lm = lm; return lm; })
      .catch(e => { PHONEFACE.lmPromise = null; PHONEFACE.preloadError = (e && e.message) || String(e); return null; });
  }
  return PHONEFACE.lmPromise;
}

async function phonefaceStart() {
  if (PHONEFACE.state === 'running' || PHONEFACE.state === 'loading') return true;
  PHONEFACE.state = 'loading'; PHONEFACE.error = null;
  try {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia)
      throw new Error('This browser has no camera access (iPhone: needs https)');
    PHONEFACE.stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: 'user', width: { ideal: 640 }, height: { ideal: 480 } }, audio: false });
    if (!PHONEFACE.video) {
      PHONEFACE.video = document.createElement('video');
      PHONEFACE.video.playsInline = true; PHONEFACE.video.muted = true;
    }
    PHONEFACE.video.srcObject = PHONEFACE.stream;
    await PHONEFACE.video.play();
    if (!PHONEFACE.lm) PHONEFACE.lm = (await phonefacePreload()) || await phonefaceLoad();
    if (PHONEFACE.state !== 'loading') { phonefaceStop(); return false; }   // stopped while loading
    phonefaceReset();
    PHONEFACE.state = 'running';
    PHONEFACE.fpsT0 = performance.now(); PHONEFACE.frames = 0;
    PHONEFACE.timer = setInterval(phonefaceTick, PF_INTERVAL_MS);
    return true;
  } catch (e) {
    PHONEFACE.state = 'error';
    PHONEFACE.error = e && e.name === 'NotAllowedError' ? 'Camera permission denied' : (e && e.message) || String(e);
    phonefaceRelease();
    return false;
  }
}

function phonefaceRelease() {
  clearInterval(PHONEFACE.timer); PHONEFACE.timer = null;
  if (PHONEFACE.stream) PHONEFACE.stream.getTracks().forEach(t => t.stop());
  PHONEFACE.stream = null;
  if (PHONEFACE.video) PHONEFACE.video.srcObject = null;
}

function phonefaceStop() {
  phonefaceRelease();
  if (PHONEFACE.state !== 'error') PHONEFACE.state = 'off';
  PHONEFACE.m = null;
}

function phonefaceReset() {
  Object.assign(PHONEFACE, { ears: [], samples: [], blinks: [], closed: false, closedSince: null,
                             yawN: [], pitchN: [], neutralYaw: null, neutralPitch: null, m: null,
                             yawn: { open: false, since: null, counted: false, events: [] },
                             nod: { downSince: null, nods: [] }, gaze0: null, gazeSamples: [],
                             gazeOffSince: null, rollN: [], neutralRoll: null });
}

// ---------------------------------------------------------------- per frame
function phonefaceTick() {
  const v = PHONEFACE.video;
  if (!v || v.readyState < 2 || !PHONEFACE.lm) return;
  const ts = performance.now();
  if (ts <= PHONEFACE.lastTs) return;
  PHONEFACE.lastTs = ts;
  let r;
  try { r = PHONEFACE.lm.detectForVideo(v, ts); } catch (e) { return; }
  PHONEFACE.frames++;
  if (ts - PHONEFACE.fpsT0 >= 2000) {
    PHONEFACE.fps = PHONEFACE.frames * 1000 / (ts - PHONEFACE.fpsT0);
    PHONEFACE.frames = 0; PHONEFACE.fpsT0 = ts;
  }
  PHONEFACE.m = phonefaceMetrics(r, v.videoWidth, v.videoHeight, ts / 1000);
  if (PHONEFACE.preview) phonefaceDraw(PHONEFACE.preview, r);
}

function pfEar(lm, idx, w, h) {
  const d = (a, b) => Math.hypot((lm[a].x - lm[b].x) * w, (lm[a].y - lm[b].y) * h);
  const hz = d(idx[0], idx[3]);
  return hz > 1e-6 ? (d(idx[1], idx[5]) + d(idx[2], idx[4])) / (2 * hz) : null;
}

// yaw / pitch / roll in degrees from the 4x4 matrix (column-major data), as facesignals.py
function pfAngles(data) {
  const r = (i, j) => data[j * 4 + i];
  const mpYaw = Math.atan2(-r(2, 0), Math.hypot(r(2, 1), r(2, 2))) * 180 / Math.PI;
  const mpPitch = Math.atan2(r(2, 1), r(2, 2)) * 180 / Math.PI;
  const mpRoll = Math.atan2(r(1, 0), r(0, 0)) * 180 / Math.PI;
  return [-mpYaw, mpPitch, mpRoll];
}

// The driver's own neutral angle: median of the last 30 s, learning only near it
function pfNeutral(list, key, t, value) {
  while (list.length && t - list[0][0] > 30) list.shift();
  const cur = PHONEFACE[key];
  if (cur === null || Math.abs(value - cur) <= 15) list.push([t, value]);
  if (list.length >= 10) {
    const s = list.map(x => x[1]).sort((a, b) => a - b);
    PHONEFACE[key] = s[Math.floor(s.length / 2)];
  }
  return PHONEFACE[key] === null ? null : value - PHONEFACE[key];
}

function phonefaceMetrics(r, w, h, t) {
  const P = PHONEFACE;
  while (P.ears.length && t - P.ears[0][0] > PF_WINDOW_S) P.ears.shift();
  while (P.samples.length && t - P.samples[0][0] > PF_WINDOW_S) P.samples.shift();
  while (P.blinks.length && t - P.blinks[0] > PF_WINDOW_S) P.blinks.shift();
  const lm = r && r.faceLandmarks && r.faceLandmarks[0];
  if (!lm) {
    P.closed = false; P.closedSince = null;
    return { found: false, t, fps: P.fps };
  }
  const el = pfEar(lm, PF_EAR_L, w, h), er = pfEar(lm, PF_EAR_R, w, h);
  const ear = el !== null && er !== null ? (el + er) / 2 : (el ?? er);
  // the model's own eye-closure estimate (0 open .. 1 closed)
  let blink = null;
  const bs = r.faceBlendshapes && r.faceBlendshapes[0];
  if (bs) {
    const get = (n) => (bs.categories.find(c => c.categoryName === n) || {}).score;
    const a = get('eyeBlinkLeft'), b = get('eyeBlinkRight');
    if (typeof a === 'number' && typeof b === 'number') blink = (a + b) / 2;
  }
  // openness against this driver's own open-eye EAR (85th percentile of the last minute)
  let openness = null;
  if (ear !== null) {
    P.ears.push([t, ear]);
    const s = P.ears.map(x => x[1]).sort((a, b) => a - b);
    const open = s.length < 5 ? Math.max(0.25, s[s.length - 1]) : Math.max(0.15, s[Math.floor(0.85 * (s.length - 1))]);
    const lo = 0.35 * open;
    openness = Math.max(0, Math.min(1, (ear - lo) / (open - lo)));
  }
  const ready = P.ears.length >= 10;                       // ~1 s of baseline before openness counts
  const shut = (blink !== null && blink >= 0.5) || (ready && openness !== null && openness < 0.30);
  const reopened = (blink === null || blink < 0.35) && (!ready || openness === null || openness > 0.45);
  if (!P.closed && shut) { P.closed = true; P.closedSince = t; }
  else if (P.closed && reopened) {
    const dur = t - P.closedSince;
    if (dur >= 0.05 && dur <= 0.5) P.blinks.push(t);       // a normal blink
    P.closed = false; P.closedSince = null;
  }
  // PERCLOS P80: eyes at least 80 % closed
  const p80 = (blink !== null && blink >= 0.8) || (ready && openness !== null && openness < 0.2);
  P.samples.push([t, p80 ? 1 : 0]);
  const span = P.samples.length > 1 ? P.samples[P.samples.length - 1][0] - P.samples[0][0] : 0;
  const perclos = span >= 10 ? P.samples.reduce((a, x) => a + x[1], 0) / P.samples.length : null;
  // head pose
  let yaw = null, pitch = null, roll = null, rawYaw = null, rawPitch = null;
  const mx = r.facialTransformationMatrixes && r.facialTransformationMatrixes[0];
  if (mx && mx.data) {
    const [y, p, ro] = pfAngles(mx.data);
    roll = ro; rawYaw = y; rawPitch = p;
    yaw = pfNeutral(P.yawN, 'neutralYaw', t, y);
    pitch = pfNeutral(P.pitchN, 'neutralPitch', t, p);
  }
  // ---- per eye (the driver's left / right): EAR openness and the model's own blink score
  const eyeOpen = (e) => { if (e === null || !ready) return null;
    const s = P.ears.map(x => x[1]).sort((a, b) => a - b);
    const open = Math.max(0.15, s[Math.floor(0.85 * (s.length - 1))]), lo = 0.35 * open;
    return Math.max(0, Math.min(1, (e - lo) / (open - lo))); };
  const bsOf = (n) => { const c = bs && bs.categories.find(x => x.categoryName === n); return c ? c.score : null; };
  // MediaPipe's "Left" is the person's left; the PF_EAR_L points are the driver's left eye too
  const shutL = (bsOf('eyeBlinkLeft') ?? 0) >= 0.5 || (eyeOpen(el) !== null && eyeOpen(el) < 0.3);
  const shutR = (bsOf('eyeBlinkRight') ?? 0) >= 0.5 || (eyeOpen(er) !== null && eyeOpen(er) < 0.3);
  // ---- mouth: MAR and yawns (drifts/mouth.py: open > 0.50 for 1.5 s, closes below 0.35)
  const dist = (a, b) => Math.hypot((lm[a].x - lm[b].x) * w, (lm[a].y - lm[b].y) * h);
  const mw = dist(78, 308);
  const mar = mw > 1e-6 ? (dist(13, 14) + dist(82, 87) + dist(312, 317)) / (3 * mw) : null;
  const Y = P.yawn;
  while (Y.events.length && t - Y.events[0] > 600) Y.events.shift();
  if (mar !== null) {
    if (!Y.open && mar > 0.50) Object.assign(Y, { open: true, since: t, counted: false });
    else if (Y.open && mar < 0.35) { Y.open = false; Y.since = null; }
    if (Y.open && !Y.counted && t - Y.since >= 1.5) { Y.counted = true; Y.events.push(t); }
  }
  const yawning = Y.open && Y.counted;
  // ---- nods and droop (facesignals.NodTracker: drop >= 12 deg, back within 0.25-3 s)
  const N = P.nod;
  while (N.nods.length && t - N.nods[0] > 60) N.nods.shift();
  if (typeof pitch === 'number') {
    if (N.downSince === null && pitch >= 12) N.downSince = t;
    else if (N.downSince !== null && pitch <= 6) {
      const d = t - N.downSince;
      if (d >= 0.25 && d <= 3) N.nods.push(t);
      N.downSince = null;
    }
  }
  const droopS = N.downSince !== null && t - N.downSince > 2 ? t - N.downSince : 0;
  // ---- gaze: irises between the eye corners (facesignals.iris_offset), against this driver's own
  let gaze = null;
  if (lm.length > 473) {
    const vals = [];
    for (const [[a, b], ir] of [[[33, 133], 468], [[362, 263], 473]]) {
      const ex = lm[b].x - lm[a].x, ey = lm[b].y - lm[a].y, n2 = ex * ex + ey * ey;
      if (n2 < 1e-9) continue;
      const tt = ((lm[ir].x - lm[a].x) * ex + (lm[ir].y - lm[a].y) * ey) / n2;
      vals.push((tt - 0.5) * (ex > 0 ? 1 : -1));
    }
    if (vals.length) {
      const raw = vals.reduce((x, y) => x + y, 0) / vals.length;
      if (P.gaze0 === null && !P.closed) {
        P.gazeSamples.push(raw);
        if (P.gazeSamples.length >= 30) { const s = P.gazeSamples.slice().sort((x, y) => x - y); P.gaze0 = s[15]; }
      }
      gaze = raw - (P.gaze0 ?? raw);
    }
  }
  const gazeOff = P.closed || (gaze !== null && Math.abs(gaze) > 0.16);
  P.gazeOffSince = gazeOff ? (P.gazeOffSince ?? t) : null;
  const gazeOffS = P.gazeOffSince === null ? 0 : t - P.gazeOffSince;
  const rollRel = typeof roll === 'number' ? pfNeutral(P.rollN, 'neutralRoll', t, roll) : null;
  const perclosV = span >= 10 ? P.samples.reduce((a, x) => a + x[1], 0) / P.samples.length : null;
  const blinkRate = span >= 10 ? P.blinks.length * 60 / Math.min(PF_WINDOW_S, span) : null;
  const faceScore = pfFaceScore({ perclos: perclosV, closedFor: P.closed ? t - P.closedSince : 0, gazeOffS,
                                  yawRel: yaw, rollRel, nods: N.nods.length, droopS, mar, yawns: Y.events.length, yawning });
  return {
    eyeL: shutL ? 'closed' : 'open', eyeR: shutR ? 'closed' : 'open', mar, yawning, yawns: Y.events.length,
    nods: N.nods.length, droopS, gaze, gazeOff, gazeOffS, faceScore,
    found: true, t, fps: P.fps, ear, openness, blink,
    closed: P.closed, closedFor: P.closed ? t - P.closedSince : 0,
    perclos, blinkRate: span >= 10 ? P.blinks.length * 60 / Math.min(PF_WINDOW_S, span) : null,
    yaw, pitch, roll, rawYaw, rawPitch, landmarks: lm, fit: pfFaceHint(lm),
  };
}

// The Pi's face score (facesignals.drowsy_parts + composite, normal weights): 100 = alert
const PF_WEIGHTS = { ear: 0.30, blink: 0.15, gaze: 0.10, yaw: 0.05, pitch: 0.15, roll: 0.05, mar: 0.05, yawn: 0.15 };
function pfFaceScore(g) {
  const c = (v) => Math.max(0, Math.min(1, v));
  const parts = {
    ear: g.perclos === null ? null : c(g.perclos / 0.30),
    blink: c((g.closedFor || 0) / 2.0),
    gaze: c((g.gazeOffS || 0) / 3.0),
    yaw: typeof g.yawRel === 'number' ? c((Math.abs(g.yawRel) - 15) / 25) : null,
    roll: typeof g.rollRel === 'number' ? c((Math.abs(g.rollRel) - 10) / 20) : null,
    pitch: c((g.nods || 0) / 3 + (g.droopS || 0) / 3),
    mar: g.mar === null ? null : (g.yawning ? 0 : c((g.mar - 0.3) / 0.4)),
    // The first 2 yawns in 10 min cost nothing; the 3rd counts half, the 4th on in full
    yawn: c((g.yawns - 2) / 2),
  };
  let wsum = 0, sum = 0;
  for (const [k, v] of Object.entries(parts)) if (v !== null) { wsum += PF_WEIGHTS[k]; sum += PF_WEIGHTS[k] * v; }
  return wsum > 0 ? 100 - 100 * sum / wsum : null;
}

// Is the face in the oval? The same rules as the Pi's LCD check (drifts/startup.py face_hint),
// in the mirrored (selfie) view the driver sees.
function pfFaceHint(lm) {
  if (!lm || !lm.length) return { ok: false, hint: 'Look at the road' };
  let x0 = 1, x1 = 0, y0 = 1, y1 = 0;
  for (const p of lm) {
    const x = 1 - p.x;
    if (x < x0) x0 = x; if (x > x1) x1 = x; if (p.y < y0) y0 = p.y; if (p.y > y1) y1 = p.y;
  }
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, size = y1 - y0;
  if (size < 0.22) return { ok: false, hint: 'Come closer' };
  if (size > 0.80) return { ok: false, hint: 'Move back a little' };
  if (cx < 0.36) return { ok: false, hint: 'Move right' };
  if (cx > 0.64) return { ok: false, hint: 'Move left' };
  if (cy < 0.34) return { ok: false, hint: 'Move down a little' };
  if (cy > 0.66) return { ok: false, hint: 'Move up a little' };
  return { ok: true, hint: 'Face in frame' };
}

// Calibration: these angles become the driver's "looking at the road" neutral
function phonefaceSetNeutral(samples) {
  const med = (a) => { const s = a.slice().sort((x, y) => x - y); return s[Math.floor(s.length / 2)]; };
  if (!samples.length) return false;
  const t = (PHONEFACE.m && PHONEFACE.m.t) || performance.now() / 1000;
  const ys = samples.map(s => s[0]), ps = samples.map(s => s[1]);
  PHONEFACE.neutralYaw = med(ys); PHONEFACE.neutralPitch = med(ps);
  PHONEFACE.yawN = ys.map(v => [t, v]); PHONEFACE.pitchN = ps.map(v => [t, v]);
  return true;
}

// ---------------------------------------------------------------- preview (Sensors card only)
function phonefaceDraw(canvas, r) {
  const v = PHONEFACE.video;
  if (!v || !v.videoWidth) return;
  if (canvas.width !== v.videoWidth) { canvas.width = v.videoWidth; canvas.height = v.videoHeight; }
  const c = canvas.getContext('2d'), w = canvas.width, h = canvas.height;
  c.save();
  c.translate(w, 0); c.scale(-1, 1);                           // a mirror, like the LCD
  c.drawImage(v, 0, 0, w, h);
  const lm = r && r.faceLandmarks && r.faceLandmarks[0];
  const m = PHONEFACE.m || {};
  if (lm) {
    c.fillStyle = m.closed ? '#FF3B30' : '#34C759';
    for (const i of [...PF_EAR_L, ...PF_EAR_R]) {
      c.beginPath(); c.arc(lm[i].x * w, lm[i].y * h, Math.max(2, w / 220), 0, 2 * Math.PI); c.fill();
    }
  }
  c.restore();
  const placed = !!(lm && m.fit && m.fit.ok);              // green only once the face sits in the oval
  c.strokeStyle = placed ? '#34C759' : '#FF3B30'; c.lineWidth = Math.max(2, w / 160);
  c.beginPath(); c.ellipse(w / 2, h / 2, w * 0.21, h * 0.36, 0, 0, 2 * Math.PI); c.stroke();
}
