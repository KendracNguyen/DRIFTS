// Outputs card (Sensors tab): test each alert output for 3 seconds.
// Through the DRIFTS Pi (the app served at /app/): POST /test sends TEST:<motor ms>:<buzzer ms>
// to the ESP32 (over the wire, or Bluetooth with --esp auto); POST /voice_test makes the
// Whisplay LCD speaker say "Test". Away from the Pi the buttons explain what is needed.

const OUTPUT_TEST_MS = 3000;
const OUTPUT_LABEL = { buzzer: 'Buzzer', vibration: 'Seat vibration', voice: 'Voice' };

function outputRoute() {
  return (typeof PI !== 'undefined' && piOnline()) ? 'pi' : null;
}

function outputStatus(what, text, color) {
  const el = document.getElementById('out-st-' + what);
  if (el) { el.textContent = text; el.style.color = color || ''; }
}

async function testOutput(what) {
  const route = outputRoute();
  const btn = document.getElementById('out-btn-' + what);
  if (!route) {
    outputStatus(what, 'Connect the DRIFTS module first', '#FF9500');
    showToast(IS_NATIVE_APP ? `No DRIFTS module at ${piAddress()}: check Profile, DRIFTS module address.`
                            : 'Open the app from the DRIFTS Pi (its /app/ page) to test the outputs.');
    return;
  }
  btn?.classList.add('running');
  let ok = false, why = '';
  try {
    const url = what === 'voice' ? '/voice_test' : `/test?what=${what}&ms=${OUTPUT_TEST_MS}`;
    const r = await fetch(piUrl(url), { method: 'POST' });
    if (what === 'voice') { const j = await r.json().catch(() => ({})); ok = r.ok && j.ok; why = j.why || ''; }
    else ok = r.ok;
    if (r.status === 403) why = 'view only: this device cannot control the demo';
  } catch (e) { why = 'could not reach the module'; }
  if (ok) {
    outputStatus(what, what === 'voice' ? 'Sent: listen for “Test”' : 'Running for 3 s…', '#34C759');
    logEvent(`[OUTPUT] ${OUTPUT_LABEL[what]} test signal sent (via Pi).`);
  } else {
    outputStatus(what, 'Failed' + (why ? ': ' + why : ''), '#FF3B30');
    logEvent(`[OUTPUT] ${OUTPUT_LABEL[what]} test failed${why ? ': ' + why : ''}.`, 'warn');
  }
  setTimeout(() => {
    btn?.classList.remove('running');
    outputStatus(what, { buzzer: 'Sounds for 3 seconds', vibration: 'Vibrates for 3 seconds', voice: 'Says “Test”' }[what]);
  }, what === 'voice' ? 2500 : OUTPUT_TEST_MS + 500);
}

setInterval(() => {
  const el = document.getElementById('out-route');
  if (!el) return;
  const r = outputRoute();
  el.textContent = r === 'pi' ? 'Via Raspberry Pi → ESP32' : 'Pi not connected';
}, 1000);
