// Safety notice: shown once a week, the first time DRIFTS opens.
(function () {
  const KEY = 'drifts-safety-ack', WEEK = 7 * 24 * 3600 * 1000;
  let last = 0;
  try { last = Number(localStorage.getItem(KEY)) || 0; } catch (e) {}
  if (Date.now() - last < WEEK) return;
  const wrap = document.createElement('div');
  wrap.className = 'safety-notice';
  wrap.setAttribute('role', 'dialog');
  wrap.setAttribute('aria-modal', 'true');
  wrap.setAttribute('aria-labelledby', 'safety-title');
  wrap.innerHTML = `
    <div class="safety-card">
      <img class="safety-logo" src="drifts_mark.png" alt="">
      <h2 id="safety-title">Before you drive</h2>
      <ul>
        <li><b>Set up while parked.</b> Start your trip, link sensors and adjust settings before the car moves.</li>
        <li><b>Hands off the phone.</b> Mount it where you can see it at a glance. Don't hold it or tap it while driving.</li>
        <li><b>DRIFTS warns, you decide.</b> It can't keep you awake. If you feel tired, pull over somewhere safe and rest.</li>
        <li><b>Emergencies:</b> call your local emergency number yourself. DRIFTS never calls for you.</li>
      </ul>
      <button type="button" class="safety-ok">I understand</button>
    </div>`;
  document.body.appendChild(wrap);
  const ok = wrap.querySelector('.safety-ok');
  ok.addEventListener('click', () => {
    try { localStorage.setItem(KEY, String(Date.now())); } catch (e) {}
    wrap.remove();
  });
  ok.focus();
})();
