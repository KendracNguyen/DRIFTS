// After a trip: the Home "Last trip" card (parked only) and the Trip Analysis screen.
//   Map: the GPS route coloured by the alertness score, A (start) and B (end), orange face
//        icons and yellow steering-wheel icons where things happened (Face / Driving / All).
//   Summary: what happened (counts, lowest and final score). The live score is unchanged.
//   Driving Behavior: Face Alertness, Acceleration, Braking, Cornering, Speeding (js/behavior.js).
// The map is Leaflet (vendor/leaflet); the background tiles (OpenStreetMap) need internet,
// the route and icons don't. Viewing a map fetches tiles for that area from openstreetmap.org.

const TV = { trip: null, filter: 'all', map: null, layers: null, mini: null, miniId: null };

const TV_ICON = {
  face: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8V5a2 2 0 0 1 2-2h3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3"/><circle cx="12" cy="11" r="4"/><path d="M8 11c1-3 7-3 8 0"/></svg>',
  driving: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.2"/><path d="M3.5 11h6.3M14.2 11h6.3M12 14.2V21"/></svg>',
  accel: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 16a8 8 0 1 1 16 0"/><path d="M12 16l4-5"/><circle cx="12" cy="16" r="1.4"/></svg>',
  brake: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="6.5"/><path d="M4.5 6.5a10 10 0 0 0 0 11M19.5 6.5a10 10 0 0 1 0 11M12 9v3.5"/><circle cx="12" cy="15" r=".6"/></svg>',
  corner: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 21v-7a5 5 0 0 1 5-5h8"/><path d="M15 5l4 4-4 4"/></svg>',
  speeding: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 17l6-6 4 4 8-8"/><path d="M15 7h6v6"/></svg>',
};

function tvScoreColor(v) { return v >= 75 ? '#34C759' : v >= 50 ? '#FFB020' : '#FF3B30'; }
// The route blends like the mockup: green (100) -> yellow (78) -> orange (58) -> red (35 and below)
const TV_RAMP = [[35, [229, 37, 37]], [58, [255, 122, 26]], [78, [244, 200, 22]], [100, [30, 190, 60]]];
function tvRouteColor(v) {
  v = Math.max(TV_RAMP[0][0], Math.min(100, v));
  for (let i = 1; i < TV_RAMP.length; i++) {
    const [v1, c1] = TV_RAMP[i - 1], [v2, c2] = TV_RAMP[i];
    if (v <= v2) {
      const k = (v - v1) / (v2 - v1);
      return `rgb(${c1.map((c, j) => Math.round(c + (c2[j] - c) * k)).join(',')})`;
    }
  }
  return 'rgb(30,190,60)';
}
function tvBehaviorRows(trip, compact) {
  const s = behaviorScores(trip);
  if (!s) return '<div class="tv-nodata">Behavior is recorded from this version on.</div>';
  const c = s.counts;
  const rows = [
    ['face', 'Face Alertness', s.face, s.face === null ? 'no camera on this trip' : 'time the face looked alert'],
    ['accel', 'Acceleration', s.accel, `${c.accel} harsh`],
    ['brake', 'Braking', s.brake, `${c.brake} harsh`],
    ['corner', 'Cornering', s.corner, `${c.corner} sharp`],
    ['speeding', 'Speeding', s.speeding, s.speeding === null ? 'needs GPS speed' : `${c.speedingS} s over ${c.limitMph} mph`],
  ];
  return rows.map(([k, label, v, note]) => `
    <div class="tv-beh${k === 'face' ? ' face' : ''}">
      <span class="tv-beh-icon ${k}">${TV_ICON[k]}</span>
      <div class="tv-beh-body">
        <div class="tv-beh-head"><b>${label}</b><span>${v === null ? 'No data' : v + '%'}</span></div>
        <div class="tv-beh-track"><div class="tv-beh-fill" style="width:${v === null ? 0 : v}%;background:${v === null ? 'transparent' : tvScoreColor(v)}"></div></div>
        ${compact ? '' : `<div class="tv-beh-note">${note}</div>`}
      </div>
    </div>`).join('');
}

// ---------------------------------------------------------------- the map
function tvMarker(kind) {
  return L.divIcon({ className: '', iconSize: [34, 34], iconAnchor: [17, 17],
    html: `<div class="tv-pin ${kind}">${TV_ICON[kind]}</div>` });
}
function tvEndPin(letter) {
  const fill = letter === 'A' ? '#22B04B' : '#E0262B';
  return L.divIcon({ className: 'tv-endpin', iconSize: [30, 40], iconAnchor: [15, 38],
    html: `<svg viewBox="0 0 30 40" width="30" height="40" aria-label="${letter === 'A' ? 'Start' : 'End'}">
      <path d="M15 1C7.3 1 1.5 6.9 1.5 14.4c0 9.6 11.6 22.3 12.4 23.2a1.5 1.5 0 0 0 2.2 0c.8-.9 12.4-13.6 12.4-23.2C28.5 6.9 22.7 1 15 1z"
            fill="${fill}" stroke="#fff" stroke-width="2"/>
      <text x="15" y="19.5" text-anchor="middle" font-size="14" font-weight="800" fill="#fff"
            font-family="Inter, system-ui, sans-serif">${letter}</text></svg>` });
}

function tvDrawMap(el, trip, opts = {}) {
  if (typeof L === 'undefined') { el.innerHTML = '<div class="tv-nomap">Map unavailable</div>'; return null; }
  const route = trip.route || [];
  const evs = trip.events.filter(e => tripEventKind(e) && typeof e.lat === 'number');
  if (route.length < 2 && !evs.length) {
    el.innerHTML = `<div class="tv-nomap">No route for this trip.<br><small>${trip.behavior && trip.behavior.wheel && !trip.behavior.gps
      ? 'Rig mode: the phone stayed put, so there is no GPS route. Events are listed below.' : 'GPS did not move or was off.'}</small></div>`;
    return null;
  }
  const map = L.map(el, { zoomControl: false, attributionControl: !opts.mini, dragging: !opts.mini,
    scrollWheelZoom: !opts.mini, doubleClickZoom: !opts.mini, boxZoom: false, keyboard: !opts.mini, touchZoom: !opts.mini });
  // OpenStreetMap's own tiles (no key), muted to a light grey in CSS (.tv-tiles) like the mockup
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19, className: 'tv-tiles',
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);
  const bounds = [];
  for (let i = 1; i < route.length; i++) {                       // the route, coloured by the score
    const a = route[i - 1], b = route[i];
    L.polyline([[a[0], a[1]], [b[0], b[1]]], { color: tvRouteColor((a[3] + b[3]) / 2), weight: opts.mini ? 5 : 7,
      opacity: 1, lineCap: 'round', lineJoin: 'round' }).addTo(map);
    bounds.push([a[0], a[1]], [b[0], b[1]]);
  }
  if (route.length) {
    L.marker([route[0][0], route[0][1]], { icon: tvEndPin('A'), interactive: false }).addTo(map);
    const z = route[route.length - 1];
    L.marker([z[0], z[1]], { icon: tvEndPin('B'), interactive: false }).addTo(map);
  }
  const layers = { face: L.layerGroup().addTo(map), driving: L.layerGroup().addTo(map) };
  for (const e of evs) {
    const kind = tripEventKind(e), meta = TRIP_EVENT_META[e.type] || { label: e.type };
    const m = L.marker([e.lat, e.lon], { icon: tvMarker(kind) });
    if (!opts.mini) m.bindPopup(`<b>${meta.label}</b><br>${new Date(e.t).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })} · score ${e.ufas}<br>${escapeHTML(e.text)}`);
    m.addTo(layers[kind]);
    bounds.push([e.lat, e.lon]);
  }
  if (bounds.length) map.fitBounds(bounds, { padding: opts.mini ? [14, 14] : [28, 28], maxZoom: 16 });
  return { map, layers };
}

// ---------------------------------------------------------------- Trip Analysis screen
function openTripAnalysis(id) {
  const trip = tripLog.find(t => t.id === id);
  if (!trip) return;
  TV.trip = trip;
  TV.filter = 'all';
  showScreen('trip');
  tvRender();
}

function tvSetFilter(f) {
  TV.filter = f;
  document.querySelectorAll('.tv-chip').forEach(b => b.classList.toggle('on', b.dataset.f === f));
  if (TV.layers && TV.map) {
    for (const k of ['face', 'driving']) {
      const show = f === 'all' || f === k;
      if (show && !TV.map.hasLayer(TV.layers[k])) TV.layers[k].addTo(TV.map);
      if (!show && TV.map.hasLayer(TV.layers[k])) TV.map.removeLayer(TV.layers[k]);
    }
  }
  tvRenderEvents();
}

function tvRenderEvents() {
  const t = TV.trip, box = document.getElementById('tv-events');
  if (!t || !box) return;
  const list = t.events.filter(e => { const k = tripEventKind(e); return k && (TV.filter === 'all' || TV.filter === k); });
  box.innerHTML = list.length ? list.map(e => {
    const k = tripEventKind(e), meta = TRIP_EVENT_META[e.type] || { label: e.type };
    return `<li><span class="tv-pin small ${k}">${TV_ICON[k]}</span><div><b>${meta.label}</b>
      <span class="mono">${new Date(e.t).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' })}</span>
      <div class="tv-ev-text">${escapeHTML(e.text)}</div></div><span class="mono tv-ev-score" style="color:${tvScoreColor(e.ufas)}">${e.ufas}</span></li>`;
  }).join('') : '<li class="tv-none">Nothing here: a clean trip on this count.</li>';
}

function tvRender() {
  const t = TV.trip;
  if (!t) return;
  const face = t.events.filter(e => tripEventKind(e) === 'face').length;
  const drv = t.events.filter(e => tripEventKind(e) === 'driving').length;
  const meta = [fmtTripDate(t.start), fmtDuration((t.end || Date.now()) - t.start)];
  if (t.miles >= 0.1) meta.push(`${t.miles.toFixed(1)} mi`);
  document.getElementById('tv-meta').textContent = meta.join(' • ');
  document.getElementById('tv-summary').innerHTML = `
    <div class="tv-sum-row"><span class="tv-pin small face">${TV_ICON.face}</span><span>Face events</span><b>${face}</b></div>
    <div class="tv-sum-row"><span class="tv-pin small driving">${TV_ICON.driving}</span><span>Driving events</span><b>${drv}</b></div>
    <div class="tv-sum-row"><span class="tv-sum-dot"></span><span>Camera alerts</span><b>${t.alerts}</b></div>
    <div class="tv-sum-scores">
      <div><small>Lowest</small><b style="color:${tvScoreColor(t.lowest)}">${t.lowest}</b></div>
      <div><small>Final</small><b style="color:${tvScoreColor(t.final ?? t.lowest)}">${t.final ?? '--'}</b></div>
    </div>`;
  document.getElementById('tv-behavior').innerHTML = tvBehaviorRows(t, false);
  document.querySelectorAll('.tv-chip').forEach(b => b.classList.toggle('on', b.dataset.f === TV.filter));
  // the map (rebuilt for each trip)
  if (TV.map) { TV.map.remove(); TV.map = null; TV.layers = null; }
  const el = document.getElementById('tv-map');
  el.innerHTML = '';
  setTimeout(() => {                               // after the screen is visible, so Leaflet can measure it
    const r = tvDrawMap(el, t);
    if (r) { TV.map = r.map; TV.layers = r.layers; r.map.invalidateSize(); }
    tvSetFilter(TV.filter);
  }, 60);
  tvRenderEvents();
}

// ---------------------------------------------------------------- Home: Last trip (parked only)
function renderLastTrip() {
  const wrap = document.getElementById('last-trip-wrap');
  if (!wrap) return;
  const t = (typeof tripLog !== 'undefined') && tripLog.find(x => x !== currentTrip && x.end);
  const show = !!t && !appState.sessionActive;
  wrap.hidden = !show;
  if (!show) { if (TV.mini) { TV.mini.remove(); TV.mini = null; TV.miniId = null; } return; }
  if (TV.miniId === t.id + ':' + t.end) return;    // already drawn
  TV.miniId = t.id + ':' + t.end;
  const meta = [fmtTripDate(t.start), fmtDuration(t.end - t.start)];
  if (t.miles >= 0.1) meta.push(`${t.miles.toFixed(1)} mi`);
  document.getElementById('lt-meta').textContent = meta.join(' • ');
  const ring = document.getElementById('lt-score');
  ring.textContent = t.lowest;
  ring.style.borderColor = ring.style.color = tvScoreColor(t.lowest);
  document.getElementById('lt-behavior').innerHTML = tvBehaviorRows(t, true);
  if (TV.mini) { TV.mini.remove(); TV.mini = null; }
  const el = document.getElementById('lt-map');
  el.innerHTML = '';
  setTimeout(() => { const r = tvDrawMap(el, t, { mini: true }); if (r) { TV.mini = r.map; r.map.invalidateSize(); } }, 60);
}

window.addEventListener('DOMContentLoaded', () => {
  const f = document.getElementById('tv-chip-face-ico'), d = document.getElementById('tv-chip-drv-ico');
  if (f) f.innerHTML = TV_ICON.face;
  if (d) d.innerHTML = TV_ICON.driving;
});
setInterval(renderLastTrip, 1000);
