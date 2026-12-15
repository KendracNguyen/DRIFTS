// Alert sensitivity (Profile -> Driving Alert Preferences): how easily alerts fire and how fast
// the score recovers. One table, so the numbers can be tuned in one place after rig testing.
//   High    the original values (most sensitive)
//   Normal  in between
//   Low     the sim rig / demo: wider look-away, longer blink, fewer wheel alerts, fast recovery.
//           The default: the most accurate setting in testing.
// Not affected: a head dropping forward is always an alert (CAMERA_CONFIG.headDown*, js/fusion.js).
// The Pi gets the level too (js/pi.js): its own alert waits / clears by the same choice.
// Kept on this phone (localStorage); the Pi follows the phone. The key is new with the Low default,
// so every phone starts on Low once; a level chosen after that is kept.

const SENSITIVITY_DEFAULT = 'low';
const SENSITIVITY_KEY = 'drifts:sensitivity-v2';
const SENSITIVITY_PRESETS = {
  //               look away: yaw / pitch deg, for s; small-turn penalty cap; blink s
  high:   { lookYaw: 28, lookPitch: 25, lookSec: 2.0, gazeGradedMax: 35, blinkSec: 0.5,
  //               G29 swerve: deg/s, points; camera alert: ceiling points; recovery: wait s, pts/min,
  //               speed while the wheel is still agitated (0 = none)
            swerveRate: 540, swerveImpulse: 55, penalty: 25, waitSec: 30, perMin: 15, agitated: 0,
            label: 'High' },
  normal: { lookYaw: 32, lookPitch: 28, lookSec: 2.5, gazeGradedMax: 18, blinkSec: 0.75,
            swerveRate: 630, swerveImpulse: 48, penalty: 20, waitSec: 15, perMin: 30, agitated: 0.5,
            label: 'Normal' },
  low:    { lookYaw: 35, lookPitch: 32, lookSec: 3.0, gazeGradedMax: 0, blinkSec: 1.0,
            swerveRate: 720, swerveImpulse: 40, penalty: 15, waitSec: 10, perMin: 45, agitated: 0.5,
            label: 'Low' },
};
const SENS = { level: SENSITIVITY_DEFAULT };

function applySensitivity(level, save = true) {
  const p = SENSITIVITY_PRESETS[level] || SENSITIVITY_PRESETS[SENSITIVITY_DEFAULT];
  SENS.level = SENSITIVITY_PRESETS[level] ? level : SENSITIVITY_DEFAULT;
  Object.assign(CAMERA_CONFIG, { lookAwayYawDeg: p.lookYaw, lookAwayPitchDeg: p.lookPitch,
                                 lookAwaySec: p.lookSec, gazeGradedMax: p.gazeGradedMax,
                                 blinkToleranceSec: p.blinkSec });
  Object.assign(WHEEL_CONFIG, { swerveRateDegPerSec: p.swerveRate, swerveImpulse: p.swerveImpulse });
  Object.assign(UFAS_CONFIG, { penaltyPerCameraAlert: p.penalty, recoveryWaitSec: p.waitSec,
                               recoveryPointsPerMin: p.perMin, recoveryWhileAgitated: p.agitated });
  if (save) { try { localStorage.setItem(SENSITIVITY_KEY, SENS.level); } catch (e) {} }
  sensitivityRender();
}

function setSensitivity(level) {
  applySensitivity(level);
  const p = SENSITIVITY_PRESETS[SENS.level];
  if (typeof logEvent === 'function') logEvent(`Alert sensitivity: ${p.label}.`);
  if (typeof piPushSensitivity === 'function') piPushSensitivity();
}

function sensitivityRender() {
  const p = SENSITIVITY_PRESETS[SENS.level];
  const sel = document.getElementById('sel-sensitivity');
  if (sel) sel.value = SENS.level;
  const sub = document.getElementById('sensitivity-sub');
  if (sub) sub.textContent = `Look away ${p.lookYaw}° for ${p.lookSec} s • blinks up to ${p.blinkSec} s • ` +
                             `recovers ${p.perMin} pts/min after ${p.waitSec} s. Head down always alerts`;
  const alarm = document.getElementById('lockout-sub');
  if (alarm) alarm.textContent = `Each camera alert lowers the score ${p.penalty} pts; recovers ~${p.perMin} pts/min`;
}

(function sensitivityLoad() {
  let saved = null;
  try { saved = localStorage.getItem(SENSITIVITY_KEY); } catch (e) {}
  applySensitivity(saved || SENSITIVITY_DEFAULT, false);
})();
window.addEventListener('DOMContentLoaded', sensitivityRender);
