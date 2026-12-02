// Driver camera: the face check now runs in js/phoneface.js (phone camera, Face Landmarker)
// or on the DRIFTS Pi; js/camsource.js picks the camera (Pi first) and keeps it on for the
// whole drive. What remains here are the names other files call.

function initMediaPipe() {}          // the model loads when the phone camera first starts

// A "verification" request (driving looked erratic, a Bluetooth command, a test): the camera
// is already watching while driving, so this opens a 7 s window in which a closed-eye or
// looking-away episode counts as a camera alert (js/fusion.js).
function activateStage2Vision(reasonText, sourceCode = 'M', opts = {}) {
  appState.verifyUntil = performance.now() + appState.cameraCheckDuration * 1000;
  appState.verifySource = sourceCode;
  appState.verifyReason = reasonText;
  appState.lastFaceCheckAt = Date.now();
  if (reasonText) showToast(String(reasonText).replace(/\s*—\s*Rolling FaceMesh\.*$/, '').replace(/ Rolling FaceMesh\.*$/, ''));
  if (appState.sessionActive && !opts.test && (!appState.face || appState.face.source === 'none')) {
    // No camera to check with: the sensors' alert counts on its own, as before
    applyCameraAlertPenalty(sourceCode, reasonText);
  }
}

function dismissStage2ToStandby() { appState.verifyUntil = 0; }
