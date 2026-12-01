// Profile Name (Profile tab) and the welcome greeting on Home: "Morning, Kendra."
// The name stays in this browser (localStorage, with the other settings); the Pi no longer
// asks who is driving.

const PROFILE_NAME_KEY = 'drifts-profile-name';

function getProfileName() {
  try { return (localStorage.getItem(PROFILE_NAME_KEY) || '').trim(); } catch (e) { return ''; }
}

function greetingWord(d = new Date()) {
  const h = d.getHours();
  if (h >= 5 && h < 12) return 'Morning';
  if (h >= 12 && h < 17) return 'Afternoon';
  return 'Evening';
}

function greetingText(name = getProfileName(), d = new Date()) {
  return name ? `${greetingWord(d)}, ${name}.` : `${greetingWord(d)}.`;
}

function renderGreeting() {
  const name = getProfileName();
  const text = greetingText(name);
  const el = document.getElementById('home-greeting');
  if (el) el.textContent = text;
  const set = document.getElementById('home-greeting-set');
  if (set) set.hidden = !!name;
  const prev = document.getElementById('profile-name-preview');
  if (prev) prev.textContent = text;
}

function setProfileName(value) {
  const name = String(value || '').replace(/\s+/g, ' ').trim().slice(0, 24);
  try {
    if (name) localStorage.setItem(PROFILE_NAME_KEY, name);
    else localStorage.removeItem(PROFILE_NAME_KEY);
  } catch (e) {}
  renderGreeting();
}

function openProfileName() {
  showScreen('profile');
  setTimeout(() => document.getElementById('inp-profile-name')?.focus(), 120);
}

window.addEventListener('DOMContentLoaded', () => {
  const inp = document.getElementById('inp-profile-name');
  if (inp) {
    inp.value = getProfileName();
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') inp.blur(); });
  }
  renderGreeting();
});
setInterval(renderGreeting, 60000);              // Morning -> Afternoon -> Evening while the app is open
