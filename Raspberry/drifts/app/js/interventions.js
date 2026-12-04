// Interventions: what DRIFTS does when it sees fatigue.
//   Seat vibration    the DRIFTS module's motors (Bluetooth / the Pi), or the phone's own
//                     vibration where the browser allows it (Android; iPhone can't)
//   Audio alert       the alert chime on the phone speaker, and the DRIFTS Pi's buzzer
//                     (js/pi.js piOutputsTick sends both outputs to the Pi over Wi-Fi)
//   Voice cmd confirm the DRIFTS Pi's LCD speaker asks "Are you awake?" and listens
// Seat vibration and audio can be switched off on Sensors; the choice is kept on this phone.
// The full-screen alarm always sounds and vibrates, whatever is set here (js/session.js).
// Home shows a summary while parked, once the phone's permissions were allowed.

const INTV_KEY = 'drifts:interventions';
const INTV_PERMS_KEY = 'drifts:permsAllowed';
const INTV = { on: { seat: true, audio: true }, testTimer: {}, testing: {} };

(function intvLoad() {
  try {
    const saved = JSON.parse(localStorage.getItem(INTV_KEY) || '{}');
    for (const k of ['seat', 'audio']) if (typeof saved[k] === 'boolean') INTV.on[k] = saved[k];
  } catch (e) {}
})();

function intvEnabled(type) { return INTV.on[type] !== false; }

function intvSet(type, on) {
  INTV.on[type] = !!on;
  try { localStorage.setItem(INTV_KEY, JSON.stringify(INTV.on)); } catch (e) {}
  if (!on) setInterventionState(type, false);
  if (typeof logEvent === 'function')
    logEvent(`${type === 'seat' ? 'Seat vibration' : 'Audio alert'} ${on ? 'on' : 'off'}.`);
  intvRender();
}

// Test one output for 2 s: the module gets it over Bluetooth, the phone chimes / vibrates
function intvTest(type) {
  clearTimeout(INTV.testTimer[type]);
  INTV.testing[type] = true;                  // the score loop leaves this output alone meanwhile
  setInterventionState(type, true, true);
  if (type === 'audio') playAlertChime(appState.sirenFreq, 0.18, true, { noVibrate: true });
  else if (navigator.vibrate) navigator.vibrate([400, 120, 400]);
  else if (!intvModuleLinked()) showToast('This phone cannot vibrate from the browser. Link the DRIFTS module to test the seat motors.');
  INTV.testTimer[type] = setTimeout(() => { INTV.testing[type] = false; setInterventionState(type, false, true); }, 2000);
}

function intvModuleLinked() {
  return !!(appState.bleConnected || (typeof piOnline === 'function' && piOnline()));
}

// One status per intervention: on (ACTIVE), switched off (OFF), or on but nothing to run it (STANDBY)
function intvStatus(type) {
  const pi = typeof piOnline === 'function' && piOnline();
  if (type === 'voice') {
    const lcd = pi && PI.st && PI.st.lcd_theme;
    return lcd ? { state: 'active', sub: 'Asks “Are you awake?” • DRIFTS speaker' }
               : { state: 'standby', sub: pi ? 'The DRIFTS Pi has no LCD speaker' : 'Needs the DRIFTS module' };
  }
  if (!intvEnabled(type)) return { state: 'off', sub: 'Switched off • tap to change' };
  if (type === 'seat') {
    if (appState.bleConnected) return { state: 'active', sub: `Seat motors • ${bleDevice?.name || 'DRIFTS module'}` };
    if (pi) return { state: 'active', sub: 'Seat motors • DRIFTS Pi' };
    if (navigator.vibrate) return { state: 'active', sub: 'Phone vibration' };
    return { state: 'standby', sub: 'Needs the DRIFTS module' };
  }
  const vol = Math.round((appState.sirenVolume ?? 0.7) * 100);
  if (vol <= 1) return { state: 'standby', sub: 'Volume is 0 % • tap to change' };
  const tone = { 660: 'Soft', 880: 'Chime', 1200: 'Piercing' }[appState.sirenFreq] || 'Chime';
  const piBuzzer = pi && PI.st && PI.st.buzzer_pattern;   // the Pi's buzzer sounds too
  const where = moduleOwnsSound() ? 'DRIFTS module buzzer' : piBuzzer ? 'Phone + DRIFTS buzzer' : 'Phone speaker';
  return { state: 'active', sub: `${where} • ${tone} • ${vol} %` };
}

const INTV_LABEL = { active: 'ACTIVE', standby: 'STANDBY', off: 'OFF' };

// Remember that the permissions were allowed (Sensors -> Bind, or the first Start Driving)
function intvPermsAllowed() {
  let seen = false;
  try { seen = localStorage.getItem(INTV_PERMS_KEY) === '1'; } catch (e) {}
  if (!seen && appState.hardwareSensorsBound) {
    seen = true;
    try { localStorage.setItem(INTV_PERMS_KEY, '1'); } catch (e) {}
  }
  return seen;
}

function intvRender() {
  // Sensors: switches and the voice row
  for (const t of ['seat', 'audio']) {
    const chk = document.getElementById('intv-chk-' + t);
    if (chk) chk.checked = intvEnabled(t);
    document.getElementById('intv-card-' + t)?.classList.toggle('intv-off', !intvEnabled(t));
  }
  const seatSub = document.getElementById('intv-sub-seat');
  if (seatSub) seatSub.textContent = intvStatus('seat').state === 'standby'
    ? 'Vibration motors on the DRIFTS module • not linked' : 'Vibration motors on the DRIFTS module, or this phone';
  const v = intvStatus('voice');
  const vp = document.getElementById('intv-voice-pill');
  if (vp) { vp.textContent = v.state === 'active' ? 'Active' : 'Needs module'; vp.className = 'status-pill ' + (v.state === 'active' ? 'active' : 'standby'); }

  // Home: parked, and the permissions were allowed
  const wrap = document.getElementById('intv-home-wrap');
  if (!wrap) return;
  const show = !appState.sessionActive && intvPermsAllowed();
  wrap.hidden = !show;
  if (!show) return;
  for (const t of ['seat', 'audio', 'voice']) {
    const s = intvStatus(t);
    const pill = document.getElementById('intv-home-pill-' + t);
    if (pill) { pill.textContent = INTV_LABEL[s.state]; pill.className = 'intv-state ' + s.state; }
    const sub = document.getElementById('intv-home-sub-' + t);
    if (sub) sub.textContent = s.sub;
    document.getElementById('intv-home-' + t)?.classList.toggle('dim', s.state !== 'active');
  }
}

// Home -> Sensors, scrolled to the Interventions section
function intvOpenSettings() {
  showScreen('devices');
  const sec = document.getElementById('intv-section');
  const scr = document.getElementById('screen-devices');
  if (sec && scr) scr.scrollTop = Math.max(0, sec.offsetTop - scr.offsetTop - 8);
}

window.addEventListener('DOMContentLoaded', intvRender);
setInterval(intvRender, 1000);
