// Driving behavior for each trip: the route, where things happened, and five behavior bars
// (Face Alertness, Acceleration, Braking, Cornering, Speeding). Shown after a trip ends
// (Home -> Last trip, Logs -> Trip Analysis). It does NOT change the live alertness score.
//
// Sources, whichever this trip has:
//   on the road  -> the phone's GPS: speed changes (harsh acceleration / braking), turn rate x
//                   speed (harsh cornering), time above the speeding limit (Profile)
//   on the rig   -> the G29: panic brake, swerves / jerks / weaving, throttle stamped to the floor
//   face         -> every second with a camera watching: 100 minus the face's share of the
//                   score penalty (js/fusion.js), averaged over the trip
// Everything is stored with the trip on this phone only (js/trips.js); nothing runs on the Pi.

const BEHAVIOR_CONFIG = {
  accelMps2: 3.0,          // ~0.31 g speeding up between GPS fixes: harsh acceleration
  brakeMps2: -3.5,         // ~0.36 g slowing down: harsh braking
  cornerMps2: 4.0,         // ~0.41 g sideways (speed x turn rate): harsh cornering
  minCornerMps: 5,         // turning only counts above ~11 mph (GPS heading is noise when slow)
  cooldownS: 5,            // one event per kind per 5 s
  routeEveryM: 20,         // a route point every 20 m ...
  routeEveryS: 10,         // ... or 10 s, whichever comes first
  routeMax: 3000,          // then thinned
  defaultLimitMph: 75,
};

const BEH = { lastFix: null, lastEventAt: {}, faceAt: 0, throttleLow: 0 };

function behaviorLimitMph() {
  const v = parseInt(document.getElementById('sel-speed-limit')?.value, 10);
  return Number.isFinite(v) ? v : BEHAVIOR_CONFIG.defaultLimitMph;
}

function behaviorNew() {
  return { accel: 0, brake: 0, corner: 0, speedingS: 0, movingS: 0, faceSum: 0, faceN: 0,
           gps: false, wheel: false, limitMph: behaviorLimitMph() };
}

function behaviorReset() { BEH.lastFix = null; BEH.lastEventAt = {}; }

function behaviorEvent(kind, text) {
  const now = Date.now();
  if (now - (BEH.lastEventAt[kind] || 0) < BEHAVIOR_CONFIG.cooldownS * 1000) return;
  BEH.lastEventAt[kind] = now;
  const b = currentTrip && currentTrip.behavior;
  if (!b) return;
  b[kind]++;
  tripEvent(kind, text);
}

// ---------------------------------------------------------------- GPS (js/gps.js)
function behaviorGps(fix, mps, heading, accurate) {
  if (!currentTrip || !appState.sessionActive) return;
  const b = currentTrip.behavior;
  tripRoutePoint(fix, accurate);
  const last = BEH.lastFix;
  BEH.lastFix = { ...fix, mps, heading };
  if (!last) return;
  const dt = (fix.t - last.t) / 1000;
  if (dt <= 0.3 || dt > 4) return;                  // too close together, or a gap: no rate
  if (mps > 0 || last.mps > 0) { b.gps = true; b.movingS += dt; }
  if (mps * 2.23694 > b.limitMph) b.speedingS += dt;
  const a = (mps - last.mps) / dt;
  if (a >= BEHAVIOR_CONFIG.accelMps2) behaviorEvent('accel', `Harsh acceleration: ${(last.mps * 2.237).toFixed(0)} → ${(mps * 2.237).toFixed(0)} mph in ${dt.toFixed(1)} s.`);
  if (a <= BEHAVIOR_CONFIG.brakeMps2) behaviorEvent('brake', `Harsh braking: ${(last.mps * 2.237).toFixed(0)} → ${(mps * 2.237).toFixed(0)} mph in ${dt.toFixed(1)} s.`);
  if (typeof heading === 'number' && typeof last.heading === 'number' && mps >= BEHAVIOR_CONFIG.minCornerMps) {
    let dh = heading - last.heading;
    dh = ((dh + 540) % 360) - 180;                    // -180..180
    const lateral = mps * Math.abs(dh * Math.PI / 180) / dt;
    if (lateral >= BEHAVIOR_CONFIG.cornerMps2) behaviorEvent('corner', `Sharp turn at ${(mps * 2.237).toFixed(0)} mph (${(lateral / 9.81).toFixed(2)} g).`);
  }
}

// ---------------------------------------------------------------- G29 (js/wheel.js)
function behaviorWheelEvent(type, reason) {
  if (!currentTrip) return;
  currentTrip.behavior.wheel = true;
  if (type === 'brake') behaviorEvent('brake', reason);
  else if (type === 'swerve' || type === 'correction' || type === 'erratic') behaviorEvent('corner', reason);
}

// every 100 ms: the throttle stamped to the floor, and the face's share of the score
function behaviorTick() {
  if (!currentTrip || !appState.sessionActive) return;
  const b = currentTrip.behavior, now = Date.now();
  if (appState.wheelBound) {
    b.wheel = true;
    if (appState.throttle < 0.2) BEH.throttleLow = now;
    else if (appState.throttle > 0.9 && now - BEH.throttleLow < 500) {
      behaviorEvent('accel', 'Throttle floored in under half a second (G29).');
      BEH.throttleLow = 0;
    }
  }
  if (now - BEH.faceAt >= 1000) {
    BEH.faceAt = now;
    const f = appState.face;
    if (f && f.source !== 'none' && f.found && appState.penalties) {
      b.faceSum += Math.max(0, 100 - appState.penalties.face);
      b.faceN++;
    }
  }
}

// ---------------------------------------------------------------- the five bars (0-100, null = no data)
function behaviorScores(trip) {
  const b = trip.behavior;
  if (!b) return null;
  const mins = Math.max(1, ((trip.end || Date.now()) - trip.start) / 60000);
  const per30 = 30 / Math.max(10, mins);           // events are counted per 30 min (short trips not over-punished)
  const motion = b.gps || b.wheel;
  const bar = (n, cost) => motion ? Math.max(0, Math.round(100 - cost * n * per30)) : null;
  return {
    face: b.faceN ? Math.round(b.faceSum / b.faceN) : null,
    accel: bar(b.accel, 20),
    brake: bar(b.brake, 25),
    corner: bar(b.corner, 20),
    speeding: b.movingS >= 30 ? Math.max(0, Math.round(100 - 200 * b.speedingS / b.movingS)) : null,
    counts: { accel: b.accel, brake: b.brake, corner: b.corner, speedingS: Math.round(b.speedingS), limitMph: b.limitMph },
  };
}

setInterval(behaviorTick, 100);
