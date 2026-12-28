// 3D reception map: where this antenna really hears, around it and above it.
// Every stored decode with a position (aircraft, ships, APRS, sondes) is a
// point in space; /api/reception keeps them as counts per direction, height,
// distance and path. Two views, drawn with plain WebGL (no library, so it
// works on a box that is never online):
//   In space         terrain, the received points, and the volume the antenna
//                    really covers, against what an even antenna would reach
//   Antenna pattern  the level over the sky, against an even antenna (a sphere)
// Next to it: reach per direction, what limits it, and what to do about it.
// A click on a point shows its elevation profile: direct, bent over a ridge,
// or stronger than bending allows (reflected). A click on a direction cuts the
// land open that way. "Live now" adds what is in the air at this moment, "Try
// another height or place" asks the terrain before anyone climbs the roof.
//
// The land reaches 200 km out when its tiles are there. "Land" colours it by
// what it means for radio: seen from the antenna, or how a signal from there
// gets here on one band (landways.js). A click on the land asks for the bands
// that should work from that place.
//
// What has a file of its own (window.sdrboxReach) gets its tools from the end of
// this one: more chapters under the panel, more layers and points in the picture.
//
// The covered space is a body cut in slices by height: as far as aircraft were
// ever heard, half of the time, or 9 times of 10 (reachshape.js). Rings mark
// aircraft that were there and not heard, with the likely reason.
//
// Heights are drawn with the Earth's curve (4/3 radius for radio) taken off,
// so a radio path is a straight line in the picture. Draws only on demand.
(() => {
  const {esc, api, units} = sdrbox;
  const patch = (el, html) => (sdrbox.patch ? sdrbox.patch(el, html) : (el.innerHTML = html));
  const LAND = window.sdrboxLand, SHAPE = window.sdrboxShape;
  const KR = 8494.67;  // km, 4/3 earth
  const RAD = Math.PI / 180;
  const KIND = {adsb: ["Aircraft", "#1c7ed6"], ground: ["On the ground at airports", "#495057"], ais: ["Ships", "#0b7285"], aprs: ["APRS", "#e8590c"], ism: ["Sensors", "#2f9e44"], acars: ["ACARS", "#9c36b5"], other: ["Sondes, other", "#9c36b5"]};
  const PATH_LABEL = {direct: "direct line of sight", edge: "over an edge (bent)", beyond: "beyond the terrain", unknown: "height unknown"};
  const LIMIT = {even: "as far as an even antenna", blocked: "blocked near the antenna", terrain: "limited by the terrain", quiet: "too little traffic"};
  const DAYS = [[1, "since yesterday"], [7, "7 days"], [30, "30 days"], [90, "90 days"], [0, "everything kept"]];
  const box = document.createElement("div");
  box.innerHTML = `<h2>3D reception map <span class="sub">where this antenna really hears, and what is in the way · receive only</span></h2>
    <div class="card" id="r3-card" style="overflow-wrap:anywhere">
      <div id="r3-notes" class="small"></div>
      <div class="err small" id="r3-err" role="alert" hidden></div>
      <div class="row small" id="r3-controls" style="flex-wrap:wrap;align-items:center;gap:10px;margin-bottom:8px">
        <span role="group" aria-label="View"><button class="small" id="r3-space" aria-pressed="true">In space</button> <button class="small" id="r3-dome" aria-pressed="false">Antenna pattern</button></span>
        <label>Period <select id="r3-days">${DAYS.map(([d, l]) => `<option value="${d}"${d === 30 ? " selected" : ""}>${l}</option>`).join("")}</select></label>
        <label>Traffic <select id="r3-kind"></select></label>
        <label>Radio <select id="r3-device"></select></label>
        <label>Antenna setup <select id="r3-setup" style="max-width:260px"></select></label>
        <span id="r3-state" class="muted" role="status"></span>
      </div>
      <div id="r3-body" style="display:flex;flex-wrap:wrap;gap:14px;align-items:flex-start">
        <div style="flex:2 1 560px;min-width:min(100%,300px)">
          <div id="r3-stage" style="position:relative;width:100%;aspect-ratio:16/10;max-height:80vh;border-radius:8px;overflow:hidden;background:var(--bg)">
            <canvas id="r3-gl" tabindex="0" role="img" style="position:absolute;inset:0;width:100%;height:100%;touch-action:none;cursor:grab"
              aria-label="3D view of the receptions around the antenna. Arrow keys turn it, plus and minus zoom. The table Every direction below holds the same data."></canvas>
            <canvas id="r3-over" aria-hidden="true" style="position:absolute;inset:0;width:100%;height:100%;pointer-events:none"></canvas>
            <div id="r3-tip" class="small" hidden style="position:absolute;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:6px 8px;max-width:260px;box-shadow:0 2px 6px rgb(0 0 0 / .15)"></div>
            <div id="r3-nogl" class="empty" hidden style="position:absolute;inset:0;display:grid;place-items:center;padding:20px;text-align:center"></div>
            <div style="position:absolute;right:8px;top:8px;display:grid;gap:4px"><button class="small" id="r3-in" aria-label="Zoom in" title="Zoom in (or click the view and use the wheel)">+</button><button class="small" id="r3-out" aria-label="Zoom out">−</button><button class="small" id="r3-full" aria-label="Full screen" title="Full screen">⛶</button><button class="small" id="r3-save" aria-label="Save the picture" title="Save the picture (PNG)">⤓</button></div>
          </div>
          <div class="row small" style="flex-wrap:wrap;align-items:center;gap:10px;margin-top:6px">
            <span role="group" aria-label="Look">Look <button class="small" data-look="tilt">angled</button> <button class="small" data-look="top">from above</button> <button class="small" data-look="side">from the side</button> <button class="small" data-look="near" id="r3-near">at the terrain</button> <button class="small" data-look="out" id="r3-inside" title="Stand at the antenna and look around: what is above the skyline is in direct sight">from the antenna</button></span>
            <label id="r3-stretch-box" title="Heights are drawn larger than distances, or ${units.dist(11)} would vanish next to ${units.dist(400)}">Heights ×<output id="r3-stretch-n"></output> <input type="range" id="r3-stretch" min="1" max="30" step="1" style="width:90px" aria-label="Height stretch"></label>
            <label id="r3-colour-box">Colour <select id="r3-colour"><option value="path">by path</option><option value="kind">by traffic</option><option value="level">by level</option></select></label>
            <label id="r3-live-box" title="Everything heard in the last minutes, with its way of the last quarter of an hour. Aircraft stay for 5 minutes, as a small ring after the first"><input type="checkbox" id="r3-live"> live now</label>
            <label id="r3-points-box"><input type="checkbox" id="r3-points" checked> receptions</label>
            <span id="r3-cone-box"><label><input type="checkbox" id="r3-cone" checked> covered space</label> <select id="r3-shape" aria-label="Which part of the covered space" title="How surely aircraft are heard inside it" hidden>${Object.entries(SHAPE.SHAPES).map(([k, name]) => `<option value="${k}">${name}</option>`).join("")}</select></span>
            <label id="r3-miss-box" title="Aircraft that were there a minute before or after, and not heard" hidden><input type="checkbox" id="r3-miss"> missed aircraft</label>
            <label id="r3-bands-box" title="The reach of every radio and kind of traffic, one line each" hidden><input type="checkbox" id="r3-bands"> every band</label>
            <label id="r3-from-box" hidden>Pattern from <select id="r3-from"><option value="often">how often it hears</option><option value="level">the received level</option></select></label>
            <label id="r3-land-box" title="What the colour of the land says">Land <select id="r3-land"><option value="height">by height</option><option value="seen">ground in sight</option><option value="low">lowest aircraft heard</option><option value="ways">how a signal gets here</option><option value="bands">open bands</option><option value="echo">reflections</option></select></label>
            <label id="r3-map-box"><input type="checkbox" id="r3-map" checked> street map</label>
          </div>
          <div class="row small" id="r3-link" hidden style="flex-wrap:wrap;align-items:center;gap:10px;margin-top:6px">
            <label id="r3-band-box">Band <select id="r3-band">${LAND.BANDS.map(([mhz, name]) => `<option value="${mhz}"${mhz === 145 ? " selected" : ""}>${name} (${mhz} MHz)</option>`).join("")}</select></label>
            <label>From <select id="r3-station">${Object.entries(LAND.STATIONS).map(([k, [name]]) => `<option value="${k}">${name}</option>`).join("")}</select></label>
            <label>Sending <select id="r3-mode">${Object.entries(LAND.MODES).map(([k, [name]]) => `<option value="${k}">${name}</option>`).join("")}</select></label>
          </div>
          <div id="r3-bars"></div>
          <div id="r3-now" class="small" style="margin-top:6px" role="status"></div>
          <div id="r3-legend" class="small" style="margin-top:6px;display:flex;flex-wrap:wrap;gap:4px 14px"></div>
          <div class="muted small" style="display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px 14px"><a id="r3-kml" download hidden title="Points, covered space, how often aircraft are heard, and terrain limits (KML). The file holds the exact position of the antenna.">File for Google Earth</a><span><span id="r3-attrib"></span> <span id="r3-credit" hidden title="Produced using Copernicus WorldDEM-30 and WorldDEM-90 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved">Terrain © DLR, Airbus, Copernicus (EU, ESA)</span></span></div>
          <div id="r3-ground" class="small" style="margin-top:6px"></div>
          <div id="r3-open" class="small"></div>
          <div id="r3-point"></div>
          <div id="r3-pattern"></div>
          <h3>How signals arrive <span class="sub">against the terrain skyline</span></h3>
          <div id="r3-paths" class="small" style="max-width:560px"></div>
          <div id="r3-missed"></div>
          <div id="r3-trend"></div>
        </div>
        <div style="flex:1 1 320px;min-width:min(100%,300px)">
          <h3 style="margin-top:0">Reach by direction <span class="sub" id="r3-judged"></span></h3>
          <label class="small" id="r3-level-box" hidden>For aircraft at <select id="r3-level"></select></label>
          <div id="r3-compass" style="position:relative;max-width:420px"></div>
          <div id="r3-compass-key" class="small muted" style="display:flex;flex-wrap:wrap;gap:2px 12px"></div>
          <h3>Antenna positioning</h3>
          <div id="r3-helper"></div>
          <div id="r3-plan">
            <h3>Try another height or place <span class="sub">before climbing the roof</span></h3>
            <form id="r3-try" class="row small" style="flex-wrap:wrap;align-items:center;gap:8px">
              <label>Height <input id="r3-h" type="number" min="0.5" max="200" step="0.5" value="15" required style="width:70px"> m above the ground</label>
              <label>Place <input id="r3-at" maxlength="200" placeholder="here, or coordinates, locator, map link" style="width:250px;max-width:100%"></label>
              <button type="button" class="small" id="r3-pick" aria-pressed="false">Pick in the view</button>
              <button class="primary small" id="r3-go">Compare</button>
            </form>
            <div id="r3-planned" class="small" role="status"></div>
            <div class="row small" style="flex-wrap:wrap;align-items:center;gap:8px;margin-top:8px">
              <button type="button" class="small" id="r3-find" title="Searches the hills around for the widest view, with the height above">Find the best places</button>
              <label>within <select id="r3-within">${[1, 2, 5, 10, 20].map((km) => `<option value="${km}"${km === 5 ? " selected" : ""}>${units.dist(km)}</option>`).join("")}</select></label>
            </div>
            <div id="r3-spots" class="small" role="status"></div>
          </div>
          <div id="r3-look"><h3>Look closer <span class="sub">chapters below the picture</span></h3><ul class="small" style="margin:0;padding-left:18px"></ul></div>
        </div>
      </div>
      <div id="r3-chapters"></div>
      <details style="margin-top:10px" id="r3-every"><summary class="small">Every direction <span class="muted">reach, terrain and level in a table</span></summary>
        <div style="overflow:auto;max-height:340px"><table class="small" id="r3-table"></table></div></details>
      <details style="margin-top:6px" id="r3-manage"><summary class="small">I moved or changed the antenna</summary>
        <div class="small" style="margin-top:6px">From now on receptions count for a new setup, and the panel compares it with the one before. Another gain, cable or amplifier is a change too: without a new setup, both end up in the same numbers.
          <div class="row" style="flex-wrap:wrap;align-items:center;gap:8px;margin:6px 0"><label>What changed <input id="r3-label" maxlength="80" placeholder="e.g. 2 m higher, clear of the chimney" style="width:280px"></label>
          <button class="primary small" id="r3-new">Start a new setup now</button></div>
          <div class="row" style="flex-wrap:wrap;align-items:center;gap:8px"><button class="small" id="r3-restart">Read the stored decodes again</button><span class="muted">forgets every setup and older receptions than the message store keeps</span></div></div></details>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const num = (v, d = 0) => (v == null ? "—" : v.toLocaleString("en-US", {maximumFractionDigits: d, minimumFractionDigits: d}));
  // Distances and heights in the reader's units; the height of an antenna stays
  // in m, as it is typed in the forms here and in the survey.
  const {name: farName, km: farKm} = units.far, {m: shortM} = units.short;
  const away = (km, d = 0) => (km == null ? "—" : num(km / farKm, units.miles && Math.abs(km / farKm) < 10 ? Math.max(1, d) : d)) + " " + farName;
  const tall = (m) => (m == null ? "—" : num(m / shortM)) + " " + units.short.name;
  const areaUnit = `1000 ${farName}²`, areas = (km2) => km2 / 1000 / farKm ** 2, sea = `${units.miles ? "Feet" : "Metres"} above the sea`;
  const COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];
  const compass = (deg) => COMPASS[Math.floor((((deg % 360) + 360) % 360) / 22.5 + 0.5) % 16];
  async function detail(r) { try { return units.words((await r.json()).detail || r.statusText); } catch { return r.statusText; } }

  const error = (text) => { $("r3-err").textContent = text; $("r3-err").hidden = !text; };

  let data = null, site = null, pts = [], survey = null, view = "space", chosen = null, report = null, last = 0, asked = "";
  // Hooks of the parts in files of their own; see the end of this file.
  const hooks = {load: [], shape: [], show: [], build: [], label: []}, dots = [], keys = [], folds = [];
  const tell = (what, ...a) => { for (const f of hooks[what]) f(...a); };
  let live = null, plan = null, spots = null, cut = null, trend = null, picking = false;
  let shape = null, miss = [];  // the covered space by height; aircraft that were there and not heard
  const hiddenWhy = new Set();  // reasons switched off in the legend
  let land = null, picked = null, inside = false;  // the wide terrain; a spot on it that was clicked; the view from the antenna
  const hidden = new Set();  // paths switched off in the legend

  // ---- colours: from the page, so the view follows light, dark and night ----
  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  let T = {};
  function theme() {
    const d = sdrboxTheme.dark;
    T = {
      dark: d, bg: css("--bg"), text: css("--text"), muted: css("--muted"), line: css("--line"), card: css("--card"),
      path: d ? {direct: "#5b9cf0", edge: "#cc870f", beyond: "#e05a9c", unknown: "#8b93a1"} : {direct: "#2a78d6", edge: "#d98200", beyond: "#c4287a", unknown: "#7d8594"},
      limit: d ? {even: "#5b9cf0", blocked: "#f2665a", terrain: "#98a2b3", quiet: "#4a5160"} : {even: "#2a78d6", blocked: "#c4321b", terrain: "#7b8494", quiet: "#c3c8d1"},
      low: d ? "#2f3640" : "#e9ebe4", high: d ? "#8c8f8e" : "#a69f8f", mid2: d ? "#565c5e" : "#cfc9b6", sea: d ? "#20262f" : "#eef1f4",
      ideal: d ? "#e6e9ef" : "#1d2330", weak: d ? "#f2665a" : "#c4321b", strong: d ? "#5b9cf0" : "#2a78d6", mid: d ? "#5a6170" : "#d5d8de",
      way: d ? {direct: "#5b9cf0", bent: "#cc870f", reflected: "#e05a9c", scattered: "#35a97c"} : {direct: "#2a78d6", bent: "#d98200", reflected: "#c4287a", scattered: "#2aa574"},
      bands: d ? ["#23405f", "#2f5f95", "#4682ca", "#8fbcf7"] : ["#cfe0f4", "#93bbe9", "#4c8edb", "#1b559f"],
      echo: d ? ["#e05a9c", "#97446d", "#553246"] : ["#c4287a", "#dd86b3", "#f0cfdf"], shut: d ? "#363c46" : "#aeb3bc",
      why: d ? {terrain: "#98a2b3", far: "#465a78", weak: "#f2665a", overhead: "#a98be8", chance: "#cc870f"} : {terrain: "#7b8494", far: "#b4c4da", weak: "#c4321b", overhead: "#7a4fd0", chance: "#d98200"},
      onbar: d ? "#10141b" : "#ffffff", half2: d ? "#7fb2f5" : "#2a78d6", most: d ? "#cfe2fb" : "#154a8c",
      plan: d ? "#3fc28c" : "#0f8a5f", lit: d ? "#d9b45b" : "#ffd980", half: d ? "#6b6350" : "#d9d2c0", shade: d ? "#23272e" : "#8b909a",
    };
    // In red light only brightness tells colours apart.
    if (sdrboxTheme.now === "night") Object.assign(T, {
      path: {direct: "#8a8a8a", edge: "#c4c4c4", beyond: "#ffffff", unknown: "#5c5c5c"},
      limit: {even: "#8a8a8a", blocked: "#ffffff", terrain: "#505050", quiet: "#303030"},
      weak: "#444444", mid: "#8a8a8a", strong: "#ffffff",
      way: {direct: "#707070", bent: "#a0a0a0", reflected: "#d0d0d0", scattered: "#ffffff"},
      why: {terrain: "#606060", far: "#484848", weak: "#ffffff", overhead: "#a0a0a0", chance: "#c4c4c4"},
    });
  }
  theme();
  const hex = (c) => "#" + c.map((v) => Math.round(255 * Math.max(0, Math.min(1, v))).toString(16).padStart(2, "0")).join("");
  const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);

  // ---- geometry: x east, y north, z up, in km from the antenna ----
  const drop = (km) => (km * km) / (2 * KR);
  const at = (deg, km, z) => [Math.sin(deg * RAD) * km, Math.cos(deg * RAD) * km, z];
  function dest(home, brg, d) {
    const a = d / 6371, p1 = home.lat * RAD, b = brg * RAD;
    const p2 = Math.asin(Math.sin(p1) * Math.cos(a) + Math.cos(p1) * Math.sin(a) * Math.cos(b));
    const l2 = home.lon * RAD + Math.atan2(Math.sin(b) * Math.sin(a) * Math.cos(p1), Math.cos(a) - Math.sin(p1) * Math.sin(p2));
    return [p2 / RAD, l2 / RAD];
  }
  const eye = () => (data ? data.ground_m + data.antenna_m : 0);  // antenna above the sea, m
  const relief = () => (site && site.relief && data && site.home.lat === data.home.lat && site.home.lon === data.home.lon ? site.relief : null);
  let floor = 0;  // the plain drawn where no terrain is known, m above the sea
  const rim = () => (land ? land.km : relief() ? relief().radius_km : 50);  // how far terrain is drawn, km
  function lowest() {
    const r = relief(), known = r ? r.heights.filter((h) => h !== null).sort((a, b) => a - b) : [];
    if (!known.length) return data ? data.ground_m : 0;
    const far = land ? 0.95 : 0.85;
    return pts.reduce((m, p) => (p.km > rim() * far ? Math.min(m, p.alt) : m), known[Math.floor(known.length / 10)]);
  }
  // How much of the relief shows: all of it, then fading to the plain at its rim.
  const known = (km) => (relief() ? Math.max(0, Math.min(1, (rim() - km) / ((land ? 0.05 : 0.15) * rim()))) : 0);
  function ground(deg, km) {  // metres above the sea
    const r = relief(), w = known(km);
    if (!w) return floor;
    if (land) { const h = land.at(deg, km); return h === null ? floor : floor * (1 - w) + w * h; }
    const n = r.cells, [x, y] = at(deg, km, 0);
    const u = (x / r.radius_km + 1) / 2 * (n - 1), v = (1 - y / r.radius_km) / 2 * (n - 1);
    const i = Math.min(n - 2, Math.floor(u)), j = Math.min(n - 2, Math.floor(v)), fu = u - i, fv = v - j;
    const h = (a, b) => r.heights[b * n + a] ?? floor;
    return floor * (1 - w) + w * ((h(i, j) * (1 - fu) + h(i + 1, j) * fu) * (1 - fv) + (h(i, j + 1) * (1 - fu) + h(i + 1, j + 1) * fu) * fv);
  }
  const zOf = (deg, km) => (ground(deg, km) - eye()) / 1000 - drop(km);  // the ground there, in the picture
  // From how high above the ground something there is in direct sight, m.
  function hidden_m(deg, km) {
    if (land && !plan) { const i = land.cell(deg, km); return i < 0 ? null : land.need[i]; }
    const far = plan && plan.cover, need = far ? plan.cover : site && site.cover && data ? site.cover[String(data.antenna_m)] : null;
    if (!need || !relief()) return null;
    const n = far ? plan.cells : relief().cells, r = far ? plan.radius_km : relief().radius_km, from = far && plan.away_km ? at(plan.azimuth, plan.away_km, 0) : [0, 0];
    const p = at(deg, km, 0), i = Math.round(((p[0] - from[0]) / r + 1) / 2 * (n - 1)), j = Math.round((1 - (p[1] - from[1]) / r) / 2 * (n - 1));
    return i < 0 || j < 0 || i >= n || j >= n ? null : need[j * n + i];
  }
  const scale = () => {  // the furthest thing to show, km, a round number
    let far = land ? 1.02 * land.km : 60;
    for (const s of data ? data.sectors : []) far = Math.max(far, s.reach_km || 0, s.ideal_km || 0);
    for (const p of pts) far = Math.max(far, p.km);
    far = Math.max(far, ...plannedReach());
    const step = far > 250 ? 50 : far > 100 ? 25 : 10;
    return Math.ceil(far / step) * step;
  };
  const ceiling = () => {  // height of the high traffic, m
    const alts = pts.filter((p) => p.kind === (data.judged || {}).kind).map((p) => p.alt).sort((a, b) => a - b);
    return Math.max(eye() + 100, alts.length ? alts[Math.floor(0.9 * (alts.length - 1))] : 3000);
  };

  // ---- WebGL ----
  const cv = $("r3-gl"), over = $("r3-over");
  let gl = null, prog = null, wide = false, lost = false, meshes = {}, R = 400, stretch = null, need = true;
  const cam = {space: {yaw: 335, pitch: 24, zoom: 1, x: 0, y: 0}, dome: {yaw: 335, pitch: 18, zoom: 1}, inside: {yaw: 0, pitch: -4, zoom: 1}};
  const camera = () => cam[view === "space" && inside ? "inside" : view];
  const VERT = `attribute vec3 p; attribute vec4 c; attribute vec2 t; attribute float s;
    uniform mat4 m; uniform float zs; varying vec4 vc; varying vec2 vt;
    void main() { gl_Position = m * vec4(p.xy, p.z * zs, 1.0); gl_PointSize = s; vc = c; vt = t; }`;
  const FRAG = `precision mediump float; uniform sampler2D tex; uniform float mode; varying vec4 vc; varying vec2 vt;
    void main() {
      if (mode > 2.5) { vec2 d = gl_PointCoord - 0.5; float r = length(d); if (r > 0.5 || r < 0.26) discard; gl_FragColor = vc; return; }
      if (mode > 1.5) { vec2 d = gl_PointCoord - 0.5; float r = length(d); if (r > 0.5) discard; gl_FragColor = vec4(vc.rgb * (r > 0.38 ? 0.72 : 1.0), vc.a); return; }
      vec4 k = vc;
      if (mode > 0.5) { vec4 x = texture2D(tex, vt); k.rgb = mix(k.rgb, x.rgb * (0.45 + 0.55 * k.r / max(0.01, max(k.r, max(k.g, k.b)))) * (0.35 + 0.75 * dot(vc.rgb, vec3(0.34))), 0.72 * x.a); }
      gl_FragColor = k; }`;
  function setup() {
    gl = cv.getContext("webgl", {antialias: true, alpha: false});
    if (!gl) return false;
    prog = gl.createProgram();
    for (const [type, text] of [[gl.VERTEX_SHADER, VERT], [gl.FRAGMENT_SHADER, FRAG]]) {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, text); gl.compileShader(sh); gl.attachShader(prog, sh);
    }
    ["p", "c", "t", "s"].forEach((n, i) => gl.bindAttribLocation(prog, i, n));
    gl.linkProgram(prog);
    wide = !!gl.getExtension("OES_element_index_uint");
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) { gl = null; return false; }
    prog.u = Object.fromEntries(["m", "zs", "mode", "tex"].map((n) => [n, gl.getUniformLocation(prog, n)]));
    return true;
  }
  // A mesh: rows of x y z, r g b a, u v, size.
  const STRIDE = 10;
  function upload(name, kind, rows, extra = {}) {
    const old = meshes[name];
    if (old) { gl.deleteBuffer(old.buf); if (old.index) gl.deleteBuffer(old.index); }
    delete meshes[name];
    if (!rows.length) return;
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, rows instanceof Float32Array ? rows : new Float32Array(rows), gl.STATIC_DRAW);
    if (extra.corners) {
      extra.index = gl.createBuffer(); extra.size = extra.corners.BYTES_PER_ELEMENT === 4 ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT;
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, extra.index);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, extra.corners, gl.STATIC_DRAW);
    }
    meshes[name] = {kind, buf, n: extra.corners ? extra.corners.length : rows.length / STRIDE, ...extra, corners: null};
  }
  const vert = (out, p, c, a = 1, uv = [0, 0], size = 1) => out.push(p[0], p[1], p[2], c[0], c[1], c[2], a, uv[0], uv[1], size);
  function quad(out, a, b, c, d, ca, cb, cc, cd, al = 1, ua, ub, uc, ud) {
    vert(out, a, ca, al, ua); vert(out, b, cb, al, ub); vert(out, c, cc, al, uc);
    vert(out, a, ca, al, ua); vert(out, c, cc, al, uc); vert(out, d, cd, al, ud);
  }

  // 4x4 matrices, column-major.
  function mul(a, b) {
    const o = new Array(16).fill(0);
    for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) for (let k = 0; k < 4; k++) o[c * 4 + r] += a[k * 4 + r] * b[c * 4 + k];
    return o;
  }
  let eyeAt = null;  // where the camera stands and how it looks, for the place under the pointer
  function matrix() {
    const w = cv.width || 1, h = cv.height || 1, c = camera(), within = view === "space" && inside, pitch0 = c.pitch * RAD, unit = view === "dome" ? 1.25 : R;
    // From above the whole circle has to fit the height of the view.
    const dist = within ? 0 : (view === "dome" ? 2.75 : 2.3 + 0.95 * Math.sin(pitch0) ** 4) * unit * Math.max(1, 1.45 * h / w) / c.zoom, f = 1 / Math.tan((within ? 27 / c.zoom : 20) * RAD);
    const near = within ? Math.min(0.005, data.antenna_m / 2000) : dist * 0.02, far = dist + unit * 8, yaw = c.yaw * RAD, pitch = pitch0;
    const proj = [f * h / w, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) / (near - far), -1, 0, 0, 2 * far * near / (near - far), 0];
    // Looking toward `yaw` (a compass heading), `pitch` degrees down.
    const right = [Math.cos(yaw), -Math.sin(yaw), 0];
    const fwd = [Math.sin(yaw) * Math.cos(pitch), Math.cos(yaw) * Math.cos(pitch), -Math.sin(pitch)];
    const up = [Math.sin(yaw) * Math.sin(pitch), Math.cos(yaw) * Math.sin(pitch), Math.cos(pitch)];
    const aim = view === "dome" ? [0, 0, 0.32] : within ? [0, 0, 0] : [c.x, c.y, 0.02 * unit / c.zoom + (c.x || c.y ? stretch * zOf(Math.atan2(c.x, c.y) / RAD, Math.hypot(c.x, c.y)) : 0)];
    const dot = (a) => -(a[0] * aim[0] + a[1] * aim[1] + a[2] * aim[2]);
    const look = [right[0], up[0], -fwd[0], 0, right[1], up[1], -fwd[1], 0, right[2], up[2], -fwd[2], 0, dot(right), dot(up), -dot(fwd) - dist, 1];
    eyeAt = {from: aim.map((v, i) => v - dist * fwd[i]), right, fwd, up, x: w / h / f, y: 1 / f, dist};
    return mul(proj, look);
  }
  let M = null;
  function project(p, zs = view === "dome" ? 1 : stretch) {
    const x = p[0], y = p[1], z = p[2] * zs, w = M[3] * x + M[7] * y + M[11] * z + M[15];
    if (w <= 0) return null;
    return [((M[0] * x + M[4] * y + M[8] * z + M[12]) / w + 1) / 2 * cv.clientWidth, (1 - (M[1] * x + M[5] * y + M[9] * z + M[13]) / w) / 2 * cv.clientHeight, w];
  }

  // ---- the street map under it: tiles from the box, put together once ----
  let basemap = null, ask = 0;
  const maps = {};  // near / far -> {canvas, z, x0, y0, nx, ny, tex, dirty}
  const mercX = (lon, z) => (lon + 180) / 360 * 2 ** z;
  const mercY = (lat, z) => (1 - Math.log(Math.tan(lat * RAD) + 1 / Math.cos(lat * RAD)) / Math.PI) / 2 * 2 ** z;
  function street(name, radius) {
    if (!basemap || !basemap.enabled || !$("r3-map").checked || !data) return null;
    const key = `${data.home.lat},${data.home.lon},${radius}`;
    if (maps[name] && maps[name].key === key) return maps[name];
    const [north] = dest(data.home, 0, radius), [south] = dest(data.home, 180, radius);
    const east = dest(data.home, 90, radius)[1], west = 2 * data.home.lon - east;
    let z = Math.min(12, basemap.max_zoom ?? 19), x0, x1, y0, y1;
    for (; z >= 1; z--) {
      [x0, x1] = [mercX(west, z), mercX(east, z)].map(Math.floor);
      [y0, y1] = [mercY(Math.min(85, north), z), mercY(Math.max(-85, south), z)].map(Math.floor);
      if ((x1 - x0 + 1) * (y1 - y0 + 1) <= 25) break;
    }
    const m = maps[name] = {key, z, x0, y0, nx: x1 - x0 + 1, ny: y1 - y0 + 1, got: 0, canvas: document.createElement("canvas")};
    m.canvas.width = m.nx * 256; m.canvas.height = m.ny * 256;
    const g = m.canvas.getContext("2d"), ticket = ++ask, todo = [];
    for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) if (y >= 0 && y < 2 ** z) todo.push([x, y]);
    const next = async () => {
      for (let t; (t = todo.shift()) && maps[name] === m;) {
        try {
          const n = 2 ** z, r = await api(`/api/basemap/${z}/${((t[0] % n) + n) % n}/${t[1]}`);
          if (r.status !== 200) continue;
          const img = await createImageBitmap(await r.blob());
          g.drawImage(sdrboxTheme.tile(img), (t[0] - x0) * 256, (t[1] - y0) * 256, 256, 256);
          img.close(); m.got++; m.dirty = true;
        } catch { /* offline: the terrain alone */ }
        if (ticket && m.got % 4 === 0) draw();
      }
      draw();
    };
    for (let i = 0; i < 3; i++) next();
    return m;
  }
  const uvOf = (m, lat, lon) => (m ? [(mercX(lon, m.z) - m.x0) / m.nx, (mercY(lat, m.z) - m.y0) / m.ny] : [0, 0]);
  function texture(m) {
    if (!m || !m.got) return false;
    if (!m.tex || m.dirty) {
      m.tex = m.tex || gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, m.tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, m.canvas);
      for (const w of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, w, gl.CLAMP_TO_EDGE);
      for (const f of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(gl.TEXTURE_2D, f, gl.LINEAR);
      m.dirty = false;
    }
    gl.bindTexture(gl.TEXTURE_2D, m.tex);
    return true;
  }

  // ---- what stands in the scene ----
  const SEEN_M = 2;  // a car or a hand-held on the ground
  const mode = () => (relief() && (land || $("r3-land").value === "seen" || $("r3-land").value === "low") ? $("r3-land").value : "height");
  const budgetOf = (mhz) => LAND.budget($("r3-station").value, $("r3-mode").value, mhz);
  const amateur = LAND.BANDS.filter((b) => b[2]);
  // What the colour of every cell of the ways says: a colour, and how much
  // of it (0: the land as it is).
  function paint() {
    const what = mode(), n = land.v1.length, out = {rgb: new Float32Array(3 * n), share: new Float32Array(n)};
    const put = (i, c, share) => { out.rgb.set(c, 3 * i); out.share[i] = share; };
    const shut = rgb(T.shut), way = Object.fromEntries(LAND.WAYS.map((k) => [k, rgb(T.way[k])])), mhz = Number($("r3-band").value);
    if (what === "ways") {
      const allowed = budgetOf(mhz);
      for (let i = 0; i < n; i++) {
        const q = LAND.link(land, i, mhz, allowed), s = LAND.state(q.margin);
        put(i, s === "closed" ? shut : way[q.way], s === "weak" ? 0.4 : 0.8);
      }
    } else if (what === "bands") {
      const allowed = amateur.map(([f]) => budgetOf(f)), steps = T.bands.map(rgb);
      for (let i = 0; i < n; i++) {
        let open = 0;
        amateur.forEach(([f], k) => { if (LAND.link(land, i, f, allowed[k]).margin >= LAND.OPEN_DB) open++; });
        put(i, open ? steps[open - 1] : shut, 0.8);
      }
    } else if (what === "echo") {
      const steps = T.echo.map(rgb);
      for (let i = 0; i < n; i++) {
        const e = land.echo[i], k = e <= 35 ? 0 : e <= 50 ? 1 : e <= 70 ? 2 : -1;
        if (land.v1[i] <= 0) put(i, shut, 0); else put(i, k < 0 ? shut : steps[k], 0.8);
      }
    }
    return out;
  }
  // The lowest aircraft heard over a place, m above the sea; null: none.
  let lows = null;
  function lowAt(deg, km) {
    const l = shape && shape.low;
    if (!l) return null;
    if (!lows || lows.of !== l) { lows = new Map(l.cells.map(([a, r, m]) => [a * 1000 + r, m])); lows.of = l; }
    const ring = km < l.first_km ? 0 : 1 + Math.floor(Math.log(km / l.first_km) / Math.log(l.ratio));
    return lows.get(Math.floor(deg / l.az_step) * 1000 + ring) ?? null;
  }
  const LOWS = [1000, 2500, 5000];  // m above the ground there: steps of the colour
  const lowStep = (deg, km) => { const m = lowAt(deg, km); if (m === null) return -1; const up = m - ground(deg, km), k = LOWS.findIndex((v) => up <= v); return k < 0 ? LOWS.length : k; };
  // The land as rings of `n` points: heights first, then slopes for the light
  // from the west-north-west (near the north-west of a paper map, but it also
  // reaches the slopes one sees when looking north), then colours.
  const painted = {};  // mesh -> what it was made from
  function groundMesh(name, radii, map, n) {
    const what = mode(), wash = land && ["ways", "bands", "echo"].includes(what) ? paint() : null, asl = eye(), m = n + 1, rows = radii.length;
    const low = rgb(T.low), half = rgb(T.mid2), high = rgb(T.high), sea = rgb(T.sea), lit = rgb(T.lit), some = rgb(T.half), shade = rgb(T.shade);
    const top = land ? land.top : relief() ? Math.max(1, ...site.relief.heights.map((h) => h || 0)) : 1, steps = T.bands.map(rgb).reverse();
    const H = new Float32Array(rows * m), out = new Float32Array(rows * m * STRIDE), sin = new Float64Array(m), cos = new Float64Array(m);
    for (let i = 0; i < m; i++) { sin[i] = Math.sin(i * 360 / n * RAD); cos[i] = Math.cos(i * 360 / n * RAD); }
    for (let k = 0; k < rows; k++) for (let i = 0; i < m; i++) H[k * m + i] = ground((i % n) * 360 / n, radii[k]);
    const c = [0, 0, 0], away = map ? dest(data.home, 0, radii[rows - 1]) : null;
    for (let k = 0; k < rows; k++) {
      const km = radii[k], w = known(km), a = Math.max(0, k - 1), b = Math.min(rows - 1, k + 1), dr = Math.max(1e-6, radii[b] - radii[a]), arc = Math.max(0.05, km * 2 * 360 / n * RAD);
      const steep = 1.5 * Math.max(1, dr / 0.2) ** 0.3, curve = drop(km);  // small cells are steeper than large ones
      for (let i = 0; i < m; i++) {
        const j = k * m + i, h = H[j], o = j * STRIDE, deg = i * 360 / n;
        const out1 = (H[b * m + i] - H[a * m + i]) / 1000 / dr, side = (H[k * m + (i + 1) % n] - H[k * m + (i + n - 1) % n]) / 1000 / arc;
        const east = steep * (out1 * sin[i] + side * cos[i]), north = steep * (out1 * cos[i] - side * sin[i]);
        const light = 0.45 + 0.55 * Math.max(0.25, Math.min(1.45, (0.8 * (0.94 * east - 0.34 * north) + 0.75) / Math.sqrt(1 + east * east + north * north) / 0.75));
        const t = Math.min(1, Math.max(0, h / top));
        for (let q = 0; q < 3; q++) {
          const tone = t < 0.45 ? low[q] + (half[q] - low[q]) * t / 0.45 : half[q] + (high[q] - half[q]) * (t - 0.45) / 0.55;
          c[q] = h < 1 && relief() ? sea[q] : sea[q] + (tone - sea[q]) * w;
        }
        if (wash && w) {
          const cell = land.cell(deg, km), s = cell < 0 ? 0 : wash.share[cell] * w;
          if (s) for (let q = 0; q < 3; q++) c[q] += (wash.rgb[3 * cell + q] - c[q]) * s;
        } else if (what === "seen" && w) {
          const need = hidden_m(deg, km), to = need === null ? null : need <= SEEN_M ? lit : need <= 300 ? some : shade;
          if (to) for (let q = 0; q < 3; q++) c[q] += (to[q] - c[q]) * 0.85 * w;
        } else if (what === "low") {
          const k = lowStep(deg, km), to = k < 0 ? null : steps[k];
          if (to) for (let q = 0; q < 3; q++) c[q] += (to[q] - c[q]) * 0.75;
        }
        out[o] = sin[i] * km; out[o + 1] = cos[i] * km; out[o + 2] = (h - asl) / 1000 - curve;
        for (let q = 0; q < 3; q++) out[o + 3 + q] = Math.min(1, c[q] * light);
        out[o + 6] = 1; out[o + 9] = 1;
        if (away) { const [la, lo] = dest(data.home, deg, km), uv = uvOf(map, la, lo); out[o + 7] = uv[0]; out[o + 8] = uv[1]; }
      }
    }
    const corners = new (rows * m > 65535 ? Uint32Array : Uint16Array)((rows - 1) * n * 6);
    for (let k = 1, q = 0; k < rows; k++) for (let i = 0; i < n; i++) {
      const a = (k - 1) * m + i, b = k * m + i;
      corners[q++] = a; corners[q++] = b; corners[q++] = b + 1; corners[q++] = a; corners[q++] = b + 1; corners[q++] = a + 1;
    }
    upload(name, "tri", out, {map, corners});
  }
  function groundMeshes() {
    const edge = rim(), what = mode(), draped = what === "height", near = [], mid = [], far = [];
    const split = Math.min(50, edge);  // the street map is finer near the antenna
    if (land) {
      const step = wide ? 1 : 2;
      for (let k = 0; k < land.rings; k += step) (land.ring(k) <= split ? near : mid).push(land.ring(k));
      if (mid.length) mid.unshift(near.at(-1));
      if (mid.at(-1) < edge) mid.push(edge);
    } else for (let k = 0; k <= 72; k++) near.push(edge * (k / 72) ** 1.25);
    for (let k = 0; k <= 26; k++) far.push(edge * 1.0001 + (Math.max(R * 1.02, edge * 1.02) - edge) * (k / 26));
    const around = land ? (wide ? land.azimuths : land.azimuths / 2) : 360;
    const streets = {near: draped ? street("near", split * 1.02) : null, mid: draped && mid.length ? street("mid", edge * 1.01) : null, far: street("far", R * 1.04)};
    const same = [data.home.lat, data.home.lon, eye(), floor, R, sdrboxTheme.now, what, land && land.id, !!relief(), $("r3-band").value, $("r3-station").value, $("r3-mode").value, plan && what === "seen" ? JSON.stringify([plan.lat, plan.lon, plan.then.height_m]) : ""].join();
    for (const [name, radii, n] of [["near", near, around], ["mid", mid, around], ["far", far, 180]]) {
      const from = `${same}|${what === "low" && shape ? shape.id : ""}|${streets[name] ? streets[name].key + streets[name].z : ""}`;
      if (painted[name] === from && meshes[name]) continue;
      if (radii.length) groundMesh(name, radii, streets[name], n); else upload(name, "tri", []);
      painted[name] = from;
    }
  }
  const sectorAt = (deg) => data.sectors[Math.floor((((deg % 360) + 360) % 360) / data.az_step) % data.sectors.length];
  // The height of the ceiling over a place, in the picture's straight-ray km.
  const lid = (km, top) => (top - eye()) / 1000 - drop(km);

  const fitting = () => Math.max(1, Math.min(30, Math.round(0.33 * R / (ceiling() / 1000))));
  function heights(v) { stretch = v; $("r3-stretch").value = v; $("r3-stretch-n").textContent = v; }
  const sky = (deg) => Math.tan(data.skyline[((Math.round(deg) % 360) + 360) % 360][0] * RAD);  // slope of the lowest line of sight
  const tools = () => ({quad, vert, at, lid, sky, stretch, hole: rgb(T.weak)});
  function build() {
    if (!gl || !data) return;
    R = scale(); floor = lowest();
    const top = ceiling();
    if (stretch === null) heights(fitting());
    groundMeshes();

    // The covered space: a bowl along the skyline, out to where this antenna
    // really reached, closed by a wall up to the height of the traffic.
    const skin = [], lines = [], dash = [], step = 2.5, rise = (top - eye()) / 1000;
    // How far the sky line of sight stays under the traffic's height.
    const open = (t) => { const q = t * t + 2 * rise / KR; return q > 0 ? Math.max(0, KR * (Math.sqrt(q) - t)) : 0; };
    const solid = bodies();
    if (solid) {
      for (const b of solid) SHAPE.body(tools(), skin, b.rims ? lines : null, b.shape, shape.heights, b.tint, b.alpha);
      for (let deg = 0; deg < 360; deg += step) {
        const s = sectorAt(deg + step / 2);
        if (!s.ideal_km) continue;
        const c = rgb(T.ideal), z = lid(s.ideal_km, top);
        vert(dash, at(deg + 0.4, s.ideal_km, z), c, 0.8); vert(dash, at(deg + step * 0.62, s.ideal_km, z), c, 0.8);
      }
    } else if (data.sectors.length) {
      for (let deg = 0; deg < 360; deg += step) {
        const s = sectorAt(deg + step / 2), c0 = rgb(T.limit[s.limit] || T.limit.quiet), next = deg + step;
        // A little light from one side, so the bowl reads as a solid.
        const c = c0.map((v) => Math.min(1, v * (1 + 0.16 * Math.cos((deg - 300) * RAD))));
        const t0 = sky(deg), t1 = sky(next), e0 = Math.min(s.reach_km || 0, open(t0)), e1 = Math.min(s.reach_km || 0, open(t1));
        if (e0 > 1 && e1 > 1) {
          const cuts = [0, 0.02, 0.06, 0.15, 0.35, 0.6, 1];
          for (let k = 1; k < cuts.length; k++) {
            const [a, b] = [cuts[k - 1], cuts[k]];
            quad(skin, at(deg, a * e0, t0 * a * e0), at(deg, b * e0, t0 * b * e0), at(next, b * e1, t1 * b * e1), at(next, a * e1, t1 * a * e1), c, c, c, c, 0.24);
          }
          quad(skin, at(deg, e0, t0 * e0), at(deg, e0, lid(e0, top)), at(next, e1, lid(e1, top)), at(next, e1, t1 * e1), c, c, c, c, 0.36);
          vert(lines, at(deg, e0, lid(e0, top)), c0); vert(lines, at(next, e1, lid(e1, top)), c0);
          // Where the next direction reaches less far, the side of this one.
          for (const [d, t, mine, other] of [[deg, t0, e0, sectorAt(deg - step / 2)], [next, t1, e1, sectorAt(next + step / 2)]]) {
            const far = Math.min(other.reach_km || 0, open(t));
            if (mine - far < 0.05 * R) continue;
            quad(skin, at(d, far, t * far), at(d, far, lid(far, top)), at(d, mine, lid(mine, top)), at(d, mine, t * mine), c, c, c, c, 0.3);
            vert(lines, at(d, far, lid(far, top)), c0); vert(lines, at(d, mine, lid(mine, top)), c0);
          }
        }
        if (s.ideal_km) {
          const c2 = rgb(T.ideal), z = lid(s.ideal_km, top);
          vert(dash, at(deg + 0.4, s.ideal_km, z), c2, 0.8); vert(dash, at(deg + step * 0.62, s.ideal_km, z), c2, 0.8);
        }
      }
    }
    if (solid) {  // its shadow on the land: where half of the airliners are heard, or the furthest one
      const o = solid.at(-1 - (solid.length === 3)).shape.outer.at(-1), c = rgb(T.path.direct), p = (deg) => { const km = SHAPE.smooth(o, deg); return at(deg, km, zOf(deg, km) + 0.014 * R / stretch); };
      for (let deg = 0; deg < 360; deg++) if (deg % 4 < 3) { vert(lines, p(deg), c, 0.7); vert(lines, p(deg + 1), c, 0.7); }
    }
    upload("skin", "blend", skin); upload("reach", "line", lines); upload("ideal", "line", dash);

    const grid = [], gc = rgb(T.muted);
    for (const km of ringKm()) for (let d = 0; d < 360; d += 2) {
      const z = (deg) => zOf(deg, km) + 0.004 * R / stretch;
      vert(grid, at(d, km, z(d)), gc, 0.55); vert(grid, at(d + 2, km, z(d + 2)), gc, 0.55);
    }
    vert(grid, [0, 0, 0], rgb(T.text)); vert(grid, [0, 0, 0.09 * R / stretch], rgb(T.text));
    upload("grid", "line", grid);
    planned();
    others();
    points();
    dome();
    tell("build");
  }
  // The bodies to draw, the innermost last: how far aircraft were ever heard, in
  // the colour of what limits it, and where they are heard more surely.
  function bodies() {
    if (!shape || !shape.far || survey) return null;
    const sure = shape.missed && shape.missed.shapes, want = sure ? $("r3-shape").value : "far", nest = want === "nest";
    const limit = (deg) => rgb(T.limit[sectorAt(deg).limit] || T.limit.quiet), plain = (c) => () => rgb(c), out = [];
    if (nest || want === "far") out.push({shape: shape.far, tint: limit, alpha: nest ? 0.15 : 0.26, rims: true});
    if (sure && (nest || want === "half")) out.push({shape: sure.half, tint: plain(T.half2), alpha: nest ? 0.2 : 0.3, rims: !nest});
    if (sure && (nest || want === "most")) out.push({shape: sure.most, tint: plain(nest ? T.most : T.half2), alpha: nest ? 0.26 : 0.34, rims: !nest});
    return out;
  }
  // The reach of every radio and kind of traffic, at the height of that traffic.
  function others() {
    const out = [];
    if ($("r3-bands").checked) for (const o of shape ? shape.outlines : []) {
      const c = rgb(KIND[o.kind][1]);
      for (let deg = 0; deg < 360; deg += 2) {
        const [a, b] = [deg, deg + 2].map((d) => { const km = SHAPE.smooth(o.reach_km, d); return at(d, km, lid(km, o.alt_m) + 0.003 * R / stretch); });
        vert(out, a, c); vert(out, b, c);
      }
    }
    upload("others", "line", out);
  }
  const ringKm = () => {
    const r = R / farKm, step = r > 250 ? 100 : r > 100 ? 50 : 20, out = [];
    for (let k = step; k <= r; k += step) out.push(k * farKm);
    return out;
  };
  const px = () => Math.min(2, window.devicePixelRatio || 1);
  const shownPoint = (p) => (p.why ? $("r3-miss").checked && !hiddenWhy.has(p.why) : (p.now || $("r3-points").checked) && !hidden.has(p.path));
  function colour(p) {
    if (p.why) return rgb(T.why[p.why]);
    const by = $("r3-colour").value;
    if (by === "level") return p.against == null ? rgb(T.path.unknown) : tint(p.against);
    return rgb(by === "path" ? T.path[p.path] : KIND[p.kind][1]);
  }
  // Where the antenna would reach from the height or place that was tried.
  let heardRim = null;
  function planned() {
    const out = [], c = rgb(T.plan);
    heardRim = null;
    if (plan) {
      const from = plan.away_km ? at(plan.azimuth, plan.away_km, 0) : [0, 0, 0], step = 360 / plan.then.high_km.length;
      const p = (deg, km) => {
        const q = at(deg, km, 0), x = q[0] + from[0], y = q[1] + from[1];
        return [x, y, (plan.high_m - eye()) / 1000 - drop(Math.hypot(x, y))];
      };
      // How far airliners are in sight; or, once that is known, how far half of them are
      // heard, dashed beside the measured body (labels() draws it, thicker than WebGL can).
      heardRim = plan.heard ? [...Array(181).keys()].map((i) => p(i * 2, SHAPE.smooth(plan.heard.half_km, i * 2))) : null;
      if (!heardRim) plan.then.high_km.forEach((km, i) => {
        for (let k = 0; k < 4; k++) { vert(out, p((i + k / 4) * step, km), c); vert(out, p((i + (k + 1) / 4) * step, km), c); }
        const next = plan.then.high_km[(i + 1) % plan.then.high_km.length];
        vert(out, p((i + 1) * step, km), c); vert(out, p((i + 1) * step, next), c);
      });
      const foot = (ground(plan.azimuth || 0, plan.away_km) - eye()) / 1000 - drop(plan.away_km);
      vert(out, [from[0], from[1], foot], c); vert(out, [from[0], from[1], foot + 0.14 * R / stretch], c);
    }
    upload("plan", "line", out);
  }
  // How far from here the outline of the height or place tried goes, km.
  function plannedReach() {
    if (!plan) return [];
    const from = plan.away_km ? at(plan.azimuth, plan.away_km, 0) : [0, 0], n = plan.then.high_km.length;
    return plan.then.high_km.map((km, i) => { const q = at((i + 0.5) * 360 / n, km, 0); return Math.hypot(q[0] + from[0], q[1] + from[1]); });
  }
  const plannedName = () => `from ${num(plan.then.height_m, plan.then.height_m % 1 ? 1 : 0)} m${plan.away_km ? ` at the place ${away(plan.away_km, 1)} ${compass(plan.azimuth)}` : ""}`;
  function liveMesh() {
    const dots = [], lines = [];
    for (const p of live ? live.list : []) {
      if (!shownPoint(p)) continue;
      const c = colour(p);
      vert(lines, p.pos, rgb(T.muted), 0.5); vert(lines, at(p.az, p.km, (ground(p.az, p.km) - eye()) / 1000 - drop(p.km)), rgb(T.muted), 0.15);
      if (!minutes(p)) vert(dots, p.pos, c, 1, undefined, px() * 11);  // the others are rings: labels()
    }
    upload("live", "point", dots); upload("stems", "line", lines);
  }
  function points() {
    if (!gl) return;
    // The history steps back behind live traffic and what was missed, but only when there is some.
    const out = [], dpr = px(), flying = live && live.list.some(shownPoint), old = quiet.size ? 0.25 : $("r3-miss").checked && miss.length ? 0.3 : flying ? 0.5 : 1;
    faint = old < 1;
    // Rare paths last, so they are never under the many direct ones.
    for (const p of pts) {
      if (!shownPoint(p)) continue;
      const c = colour(p), direct = p.path === "direct";
      vert(out, p.pos, c, p === chosen ? 1 : (direct ? 0.6 : 1) * old, undefined, dpr * (p === chosen ? 13 : (direct ? 2 : 3.6) + Math.min(3.5, 0.9 * Math.log2(p.n))));
    }
    upload("points", "point", out);
    const gone = [];  // hollow, so that nobody takes them for receptions
    for (const p of miss) if (shownPoint(p)) vert(gone, p.pos, colour(p), 1, undefined, dpr * (p === chosen ? 14 : 4.5 + Math.min(4, 0.8 * Math.log2(p.n))));
    upload("missed", "point", gone);
    const ray = [];
    if (chosen) {
      const c = colour(chosen), t = rgb(T.text);
      vert(ray, [0, 0, 0], c); vert(ray, chosen.pos, c);
      vert(ray, chosen.pos, t, 0.6); vert(ray, at(chosen.az, chosen.km, (ground(chosen.az, chosen.km) - eye()) / 1000 - drop(chosen.km)), t, 0.6);
      for (const f of report && report.faces ? report.faces.slice(0, 3) : []) {
        const p = at(f.azimuth, f.km, (f.height_m - eye()) / 1000 - drop(f.km)), b = rgb(T.path.beyond);
        vert(ray, [0, 0, 0], b); vert(ray, p, b); vert(ray, p, b); vert(ray, chosen.pos, b);
      }
    }
    if (picked) {
      const t = rgb(T.text), end = picked.pos, r = picked.report;
      vert(ray, [end[0], end[1], end[2]], t); vert(ray, [end[0], end[1], end[2] + 0.05 * R / stretch / Math.max(1, cam.space.zoom / 2)], t);
      const c = rgb(r && r.line_of_sight ? T.way.direct : T.way.bent);
      vert(ray, [0, 0, 0], c, r ? 1 : 0.5); vert(ray, end, c, r ? 1 : 0.5);
      for (const f of r && r.faces ? r.faces : []) {
        const p = at(f.azimuth, f.km, (f.height_m - eye()) / 1000 - drop(f.km)), b = rgb(T.way.reflected);
        vert(ray, [0, 0, 0], b, 0.8); vert(ray, p, b, 0.8); vert(ray, p, b, 0.8); vert(ray, end, b, 0.8);
      }
    }
    upload("ray", "line", ray);
    // The slopes that send most of the reflections on.
    const mirrors = [];
    if (land && mode() === "echo") for (const f of land.faces) if (f.cells) vert(mirrors, at(f.azimuth, f.km, (f.height_m + 30 - eye()) / 1000 - drop(f.km)), rgb(T.ideal), 1, undefined, dpr * (3 + Math.min(6, Math.sqrt(f.cells) / 6)));
    upload("mirrors", "point", mirrors);
    liveMesh();
  }

  // The dome: elevation spread out near the horizon, where it matters most.
  const lift = (deg) => (deg <= 0 ? deg / 60 : Math.sqrt(deg / 90)) * Math.PI / 2;
  const ball = (az, el, r) => { const a = lift(el); return [Math.sin(az * RAD) * Math.cos(a) * r, Math.cos(az * RAD) * Math.cos(a) * r, Math.sin(a) * r]; };
  const radius = (db) => Math.max(0.18, Math.min(1.35, 1 + db / 24));
  const tint = (db) => {
    const t = Math.max(-1, Math.min(1, db / 12));
    return mix(rgb(T.mid), rgb(t < 0 ? T.weak : T.strong), Math.abs(t) ** 0.8);
  };
  // The pattern to show: from how often it hears where that is known, for the
  // level a receiver reports hardly changes near its limit.
  const often = () => !!(shape && shape.missed && !survey);
  const pattern = () => (often() && $("r3-from").value === "often" ? {rows: shape.missed.pattern, edges: shape.missed.bands} : {rows: data.dome, edges: data.dome_edges});
  function dome() {
    const {rows, edges} = pattern(), bands = edges.length - 1, n = rows.length, step = 360 / Math.max(1, n);
    const tri = [], wire = [], dots = [], land = [];
    const cell = (i, k) => (k < 0 || k >= bands ? null : rows[(i + n) % n][k]);
    const corner = (i, k) => {  // the mean of the cells that meet there
      const v = [cell(i - 1, k - 1), cell(i, k - 1), cell(i - 1, k), cell(i, k)].filter((x) => x != null);
      return v.length ? v.reduce((a, b) => a + b, 0) / v.length : 0;
    };
    const el = (k) => Math.max(-0.5, Math.min(90, edges[k]));
    for (let i = 0; i < n; i++) for (let k = 0; k < bands; k++) {
      if (cell(i, k) == null) continue;
      const q = [[i, k], [i, k + 1], [i + 1, k + 1], [i + 1, k]].map(([a, b]) => { const db = corner(a, b); return [ball(a * step, el(b), radius(db)), tint(db)]; });
      quad(tri, q[0][0], q[1][0], q[2][0], q[3][0], q[0][1], q[1][1], q[2][1], q[3][1], 0.94);
    }
    const w = rgb(T.muted);
    for (const e of [0, 5, 15, 45]) for (let d = 0; d < 360; d += 4) { vert(wire, ball(d, e, 1), w, 0.7); vert(wire, ball(d + 4, e, 1), w, 0.7); }
    for (let d = 0; d < 360; d += 30) for (let e = 0; e < 90; e += 3) { vert(wire, ball(d, e, 1), w, 0.4); vert(wire, ball(d, e + 3, 1), w, 0.4); }
    const lc = rgb(T.high);
    if (data.terrain) for (let d = 0; d < 360; d += 2) {
      const h = (x) => Math.max(0, data.skyline[x % 360][0]);
      quad(land, ball(d, -3, 1.02), ball(d, h(d), 1.02), ball(d + 2, h(d + 2), 1.02), ball(d + 2, -3, 1.02), lc, lc, lc, lc, 0.45);
    }
    for (const [az, e, heard, all] of data.sky ? data.sky.dots : []) vert(dots, ball(az, e, 1.32), rgb(heard / all >= 0.5 ? T.strong : T.weak), 1, undefined, px() * (4 + Math.min(5, all)));
    const ways = [];  // satellites of recorded passes, along their way over the sky
    for (const p of shape ? shape.sats : []) p.dots.forEach(([az, e, heard], i) => {
      const last = p.dots[i - 1], c = rgb(heard ? T.strong : T.weak);
      if (!last) return;
      const from = ball(last[0], last[1], 1.4), to = ball(az, e, 1.4);  // half of the way: a dash
      vert(ways, from, c, heard ? 1 : 0.7); vert(ways, heard ? to : from.map((v, k) => (v + to[k]) / 2), c, heard ? 1 : 0.7);
    });
    upload("d-sats", "line", ways);
    upload("d-tri", "solid", tri); upload("d-wire", "line", wire); upload("d-land", "blend", land); upload("d-dots", "point", dots);
  }

  const SCENES = {space: ["near", "mid", "far", "grid", "points", "missed", "stems", "mirrors", "ray", "plan", "others", "reach", "ideal", "skin", "live"], dome: ["d-tri", "d-wire", "d-sats", "d-dots", "d-land"]};
  const HOLLOW = new Set(["missed"]), ONTOP = new Set(["live"]);
  let faint = false;  // the points of the history are drawn pale
  const away3d = new Set(), quiet = new Set();  // layers a part hides; parts that want the history to step back
  function render3d() {
    const w = Math.round(cv.clientWidth * px()), h = Math.round(cv.clientHeight * px());
    if (!w || !h) return;
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
    M = matrix();
    gl.viewport(0, 0, w, h);
    gl.clearColor(...rgb(T.bg), 1);
    gl.depthMask(true);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST); gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    gl.useProgram(prog);
    gl.uniformMatrix4fv(prog.u.m, false, M);
    gl.uniform1f(prog.u.zs, view === "dome" ? 1 : stretch);
    const cone = $("r3-cone").checked;
    for (const name of SCENES[view]) {
      const m = meshes[name];
      if (!m || away3d.has(name) || ((!cone || inside) && ["skin", "reach", "ideal"].includes(name))) continue;
      if (name === "skin" && $("r3-colour").value === "level") continue;  // its red and blue mean something else
      gl.bindBuffer(gl.ARRAY_BUFFER, m.buf);
      [[3, 0], [4, 3], [2, 7], [1, 9]].forEach(([size, off], i) => { gl.enableVertexAttribArray(i); gl.vertexAttribPointer(i, size, gl.FLOAT, false, STRIDE * 4, off * 4); });
      gl.depthMask(m.kind !== "blend" && !(faint && name === "points"));  // else pale points cut holes in the body behind them
      if (ONTOP.has(name)) gl.disable(gl.DEPTH_TEST); else gl.enable(gl.DEPTH_TEST);
      gl.uniform1f(prog.u.mode, HOLLOW.has(name) ? 3 : m.kind === "point" ? 2 : m.map && $("r3-map").checked && texture(m.map) ? 1 : 0);
      if (m.index) { gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, m.index); gl.drawElements(gl.TRIANGLES, m.n, m.size, 0); }
      else gl.drawArrays(m.kind === "point" ? gl.POINTS : m.kind === "line" ? gl.LINES : gl.TRIANGLES, 0, m.n);
    }
    labels();
  }
  // A line through places in the picture, over it: as thick and dashed as wanted.
  function trace(g, points, ink, dash = [], wide = 2.5) {
    g.save(); g.lineWidth = wide; g.strokeStyle = ink; g.setLineDash(dash); g.beginPath();
    let on = false;
    for (const s of points.map((p) => project(p))) { if (s) { if (on) g.lineTo(s[0], s[1]); else g.moveTo(s[0], s[1]); } on = !!s; }
    g.stroke(); g.restore();
  }
  function labels() {
    const dpr = px(), w = cv.clientWidth, h = cv.clientHeight, g = over.getContext("2d");
    over.width = Math.round(w * dpr); over.height = Math.round(h * dpr);
    g.scale(dpr, dpr); g.textAlign = "center"; g.textBaseline = "middle"; g.lineJoin = "round";
    const put = (text, p, font = "12px system-ui, sans-serif", colour = T.muted) => {
      const s = p && project(p);
      if (!s) return;
      g.font = font; g.lineWidth = 3; g.strokeStyle = T.bg; g.strokeText(text, s[0], s[1]); g.fillStyle = colour; g.fillText(text, s[0], s[1]);
    };
    const bold = "600 14px system-ui, sans-serif";
    if (view === "dome") {
      // The far side in a lighter ink, or it reads as standing in front.
      for (const [t, d] of [["N", 0], ["E", 90], ["S", 180], ["W", 270]]) put(t, ball(d, -2, 1.2), bold, Math.cos((d - cam.dome.yaw) * RAD) > 0.5 && cam.dome.pitch < 60 ? T.muted : T.text);
      for (const e of [5, 15, 45]) put(`${e}°`, ball(cam.dome.yaw + 180 + 12, e, 1.03));
      return;
    }
    const flat = (deg, km) => at(deg, km, zOf(deg, km));
    const close = cam.space.zoom >= 4;
    if (inside) {  // a scale of directions under the skyline
      for (let d = 0; d < 360; d += 10) put(d % 90 ? `${d}°` : COMPASS[d / 22.5], at(d, 40, -40 * Math.tan(5 * RAD) / stretch), d % 90 ? undefined : bold, d % 90 ? T.muted : T.text);
    } else {
      const here = !(cam.space.x || cam.space.y);
      if (here || !close) for (const [t, d] of [["N", 0], ["E", 90], ["S", 180], ["W", 270]]) put(t, flat(d, close ? 0.9 * R / cam.space.zoom : R * 1.07), bold, T.text);
      if (!close) for (const km of ringKm()) put(away(km), flat(cam.space.yaw + 180 - 35, km));
      const solid = !close && $("r3-cone").checked && !away3d.has("skin") && cam.space.pitch < 60 ? bodies() : null;
      if (solid) {  // how high the slices are, on the right edge of the body
        const last = shape.heights.length - 1, outer = solid[0].shape.outer, sides = [90, -90].map((d) => cam.space.yaw + d);
        const deg = sides[SHAPE.smooth(outer[last], sides[0]) >= 0.6 * SHAPE.smooth(outer[last], sides[1]) ? 0 : 1], left = deg < cam.space.yaw;
        let above = null;
        for (let j = last; j >= 0; j--) {
          const km = SHAPE.smooth(outer[j], deg), p = at(deg, km * 1.01, lid(km, shape.heights[j])), q = project(p);
          if (km < 1 || !q || (above !== null && q[1] - above < 17)) continue;
          above = q[1]; g.textAlign = left ? "right" : "left"; put(tall(shape.heights[j]), p); g.textAlign = "center";
        }
      }
    }
    if (heardRim && !inside) trace(g, heardRim, T.plan, [8, 5]);
    tell("label", put, g);
    if (picked) put(away(picked.km, picked.km < 20 ? 1 : 0), [picked.pos[0], picked.pos[1], picked.pos[2] + 0.06 * R / stretch / Math.max(1, cam.space.zoom / 2)], "600 12px system-ui, sans-serif", T.text);
    (spots ? spots.spots : []).forEach((p, i) => {  // numbered pins of the places found
      const s = project(at(p.azimuth, p.km, (p.ground_m - eye()) / 1000 - drop(p.km)));
      if (!s) return;
      g.strokeStyle = T.plan; g.lineWidth = 2; g.beginPath(); g.moveTo(s[0], s[1]); g.lineTo(s[0], s[1] - 18); g.stroke();
      g.fillStyle = T.plan; g.beginPath(); g.arc(s[0], s[1] - 26, 9, 0, 7); g.fill();
      g.font = "600 11px system-ui, sans-serif"; g.fillStyle = T.card; g.fillText(i + 1, s[0], s[1] - 25.5);
    });
    // The ways of the live ones: WebGL lines are one pixel thin, these are not.
    const byPath = $("r3-colour").value === "path";
    g.lineWidth = 2; g.lineCap = "round";
    for (const p of live ? live.list.filter(shownPoint) : []) {
      const t = p.trail.map((x) => project(x.pos)), own = hex(colour(p));
      let ink = "";
      trace(g, p.trail.map((x) => x.pos), sdrboxTheme.halo, [], 4);  // blue on the blue body is hard to see
      for (let i = 1; i < t.length; i++) {  // one stroke per colour and third of the way
        const third = Math.ceil(3 * i / t.length), next = (byPath ? T.path[p.trail[i].path] : own) + third;
        if (!t[i - 1] || !t[i]) { if (ink) g.stroke(); ink = ""; continue; }
        if (next !== ink) {
          if (ink) g.stroke();
          ink = next; g.strokeStyle = ink.slice(0, 7); g.globalAlpha = 0.25 * third + 0.1;
          g.beginPath(); g.moveTo(t[i - 1][0], t[i - 1][1]);
        }
        g.lineTo(t[i][0], t[i][1]);
      }
      if (ink) g.stroke();
    }
    g.globalAlpha = 1;
    // A rim round the dots of now. Not heard for a minute or more: a smaller, empty ring.
    for (const p of live ? live.list.filter(shownPoint).sort((a, b) => a.ts - b.ts) : []) {
      const s = project(p.pos), old = minutes(p);
      if (!s) continue;
      g.beginPath(); g.arc(s[0], s[1], old ? 3.5 : 6, 0, 7); g.fillStyle = old ? T.bg : hex(colour(p)); g.fill();
      g.lineWidth = 2; g.strokeStyle = old ? hex(colour(p)) : T.text; g.stroke();
    }
    // Names of the live ones, the ones in front first, none over another.
    const taken = [];
    g.textAlign = "left";
    for (const [p, q] of (live ? live.list : []).filter(shownPoint).map((x) => [x, project(x.pos)]).filter((x) => x[1]).sort((a, b) => a[1][2] - b[1][2]).slice(0, 80)) {
      const name = nameNow(p), x = q[0] + 9, y = q[1] - 9, wide = 7.5 * name.length;
      if (taken.length >= 40 || taken.some((b) => Math.abs(b[1] - y) < 14 && x < b[0] + b[2] && b[0] < x + wide)) continue;
      taken.push([x, y, wide]);
      g.font = "12px system-ui, sans-serif"; g.lineWidth = 3; g.strokeStyle = T.bg; g.strokeText(name, x, y); g.fillStyle = minutes(p) ? T.muted : T.text; g.fillText(name, x, y);
    }
  }
  let frame = 0;
  const visible = () => box.isConnected && cv.clientWidth > 0;
  function draw(rebuild = false) {
    need = need || rebuild;
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      if (!data || lost || !visible()) return;
      if (!gl && !setup()) { noGl(); return; }
      if (need) { need = false; build(); }
      render3d();
    });
  }
  function noGl() {
    const el = $("r3-nogl");
    if (!el.hidden) return;
    el.hidden = false;
    el.textContent = "This browser has no WebGL, so the 3D view cannot be drawn. The compass chart, the advice and the table show the same receptions.";
    cv.style.visibility = "hidden";
  }
  cv.addEventListener("webglcontextlost", (e) => { e.preventDefault(); lost = true; });
  cv.addEventListener("webglcontextrestored", () => {
    lost = false; meshes = {};
    for (const m of Object.values(maps)) m.tex = null;
    if (setup()) draw(true);
  });
  window.addEventListener("sdrbox-theme", () => { theme(); for (const k of Object.keys(maps)) delete maps[k]; if (data) { show(); groundBox(); pointCard(); trendBox(); draw(true); } });
  if (window.ResizeObserver) new ResizeObserver(() => draw()).observe($("r3-stage"));

  // ---- turning it ----
  const fingers = new Map();
  let moved = 0, spread = 0;
  function turn(dx, dy) {
    const c = camera(), slow = view === "space" && inside ? 0.5 / c.zoom : 1;
    c.yaw = (c.yaw - dx * 0.35 * slow + 720) % 360;
    if (view === "space" && inside) c.pitch = Math.max(-80, Math.min(60, c.pitch - dy * 0.3 * slow));
    else c.pitch = Math.max(view === "dome" ? -10 : 1, Math.min(90, c.pitch + dy * 0.3));
    if (view === "dome") patternBox();
    draw();
  }
  // Move over the land instead of around the antenna.
  function shift(dx, dy) {
    if (view !== "space" || inside) return;
    const c = cam.space, unit = 2 * eyeAt.dist * eyeAt.y / Math.max(1, cv.clientHeight), yaw = c.yaw * RAD, ahead = dy * unit / Math.max(0.25, Math.sin(c.pitch * RAD));
    c.x += -dx * unit * Math.cos(yaw) + ahead * Math.sin(yaw); c.y += dx * unit * Math.sin(yaw) + ahead * Math.cos(yaw);
    const far = Math.hypot(c.x, c.y), most = Math.max(rim(), 50);
    if (far > most) { c.x *= most / far; c.y *= most / far; }
    draw();
  }
  function zoom(f) { const c = camera(); c.zoom = Math.max(view === "space" && inside ? 0.6 : 0.5, Math.min(view === "dome" ? 4 : inside ? 12 : 60, c.zoom * f)); draw(); }
  cv.addEventListener("pointerdown", (e) => { fingers.set(e.pointerId, [e.clientX, e.clientY]); moved = 0; spread = 0; cv.setPointerCapture?.(e.pointerId); cv.style.cursor = "grabbing"; $("r3-tip").hidden = true; });
  cv.addEventListener("pointermove", (e) => {
    const from = fingers.get(e.pointerId);
    if (!from) { hover(e); return; }
    const dx = e.clientX - from[0], dy = e.clientY - from[1];
    fingers.set(e.pointerId, [e.clientX, e.clientY]);
    moved += Math.abs(dx) + Math.abs(dy);
    if (fingers.size === 2) {
      const [a, b] = [...fingers.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]);
      if (spread) zoom(d / spread);
      spread = d; shift(dx / 2, dy / 2);
    } else if (moved > 3) { if (e.shiftKey || e.buttons === 2) shift(dx, dy); else turn(dx, dy); }
  });
  const up = (e) => { fingers.delete(e.pointerId); spread = 0; if (!fingers.size) cv.style.cursor = "grab"; };
  cv.addEventListener("pointerup", (e) => { const click = fingers.size === 1 && moved <= 3 && e.button !== 2; up(e); if (click) pick(e); });
  cv.addEventListener("pointercancel", up);
  cv.addEventListener("contextmenu", (e) => e.preventDefault());  // the right button moves over the land
  cv.addEventListener("pointerleave", () => { $("r3-tip").hidden = true; });
  // The wheel scrolls the page until the view is clicked, so nobody gets stuck.
  cv.addEventListener("wheel", (e) => {
    if (document.activeElement !== cv && !e.ctrlKey) return;
    e.preventDefault(); zoom(Math.exp(-e.deltaY * 0.0015));
  }, {passive: false});
  cv.addEventListener("keydown", (e) => {
    const k = {ArrowLeft: [-20, 0], ArrowRight: [20, 0], ArrowUp: [0, 15], ArrowDown: [0, -15]}[e.key];
    if (k && e.shiftKey) shift(-3 * k[0], 3 * k[1]);
    else if (k) turn(...k);
    else if (e.key === "+" || e.key === "=") zoom(1.25);
    else if (e.key === "-") zoom(0.8);
    else return;
    e.preventDefault();
  });
  $("r3-in").addEventListener("click", () => zoom(1.5));
  $("r3-out").addEventListener("click", () => zoom(1 / 1.5));
  box.addEventListener("click", (e) => {
    const b = e.target.closest("[data-look]");
    if (!b) return;
    inside = view === "space" && b.dataset.look === "out";
    const c = camera();
    // True to scale from the antenna: a skyline of 5 degrees looks like one.
    if (view === "space") heights(inside ? 1 : b.dataset.look === "near" ? Math.min(4, fitting()) : fitting());
    if (inside) Object.assign(c, {pitch: -4, zoom: 1, yaw: cam.space.yaw});
    else if (view === "space") Object.assign(c, {x: 0, y: 0});
    if (inside) ;
    else if (b.dataset.look === "near") Object.assign(c, {pitch: 22, zoom: Math.max(1, R / 62)});
    else Object.assign(c, {pitch: {tilt: view === "dome" ? 18 : 24, top: 90, side: view === "dome" ? 0 : 3}[b.dataset.look], zoom: view === "space" && washed() ? landZoom() * (b.dataset.look === "top" ? 1.25 : 1) : 1, yaw: b.dataset.look === "top" ? 0 : c.yaw});
    draw(true);
  });

  // ---- one point ----
  function nearest(e) {
    if (!M || view !== "space") return null;
    const r = cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    let best = null, d = 144;  // within 12 px
    for (const p of [...partDots(), ...(live ? live.list : []), ...(quiet.size ? [] : pts), ...miss]) {
      if (!p.tip && !shownPoint(p)) continue;
      const s = project(p.pos);
      if (!s) continue;
      const q = (s[0] - x) ** 2 + (s[1] - y) ** 2 - (p.now || p.tip ? 60 : p.path === "direct" ? 0 : 6);
      if (q < d) { d = q; best = p; }
    }
    return best;
  }
  const signed = (v) => (v > 0 ? "+" : "") + v.toFixed(1);
  const partDots = () => dots.flatMap((f) => f());  // points of the parts: {pos, tip(), pick()}
  const seen = (n) => `${num(n)} ${n === 1 ? "reception" : "receptions"}`;
  const where = (p) => `${away(p.km, p.km < 20 ? 1 : 0)}, ${Math.round(p.az)}° ${compass(p.az)}, ${tall(p.alt)}, elevation ${p.el.toFixed(1)}°`;
  let hovering = 0;
  function hover(e) {
    if (hovering) return;
    hovering = requestAnimationFrame(() => {
      hovering = 0;
      const p = nearest(e), tip = $("r3-tip"), r = cv.getBoundingClientRect();
      if (view === "dome") return domeTip(e, r);
      if (!p) return landTip(e, r);
      tip.hidden = false;
      if (p.tip) { tip.innerHTML = p.tip(); placeTip(tip, e.clientX - r.left, e.clientY - r.top); return; }
      if (p.why) {
        tip.innerHTML = `<b>Aircraft not heard</b> on ${esc(p.device)}<br>${where(p)}<br>${ring(T.why[p.why])}${SHAPE.REASONS[p.why][0]}<br><span class="muted">${num(p.n)} ${p.n === 1 ? "minute" : "minutes"} missed, ${num(p.heard)} heard near there · click for the profile</span>`;
        placeTip(tip, e.clientX - r.left, e.clientY - r.top);
        return;
      }
      const level = p.against == null ? "" : `<br>${signed(p.against)} dB against the usual level there`;
      tip.innerHTML = `<b>${esc(p.now ? p.name : KIND[p.kind][0])}</b> on ${esc(p.device)}<br>${where(p)}<br><span class="dot" style="background:${T.path[p.path]}"></span>${PATH_LABEL[p.path]}${level}<br><span class="muted">${p.now ? (minutes(p) ? `heard ${minutes(p)} min ago` : "now") : seen(p.n) + " in this cell"} · click for the profile</span>`;
      placeTip(tip, e.clientX - r.left, e.clientY - r.top);
    });
  }
  // What the colour under the pointer says.
  function landTip(e, r) {
    const tip = $("r3-tip"), what = mode(), q = land && what !== "height" && !picking ? landAt(e) : null, i = q ? land.cell(q[1], q[0]) : -1;
    tip.hidden = i < 0;
    if (i < 0) return;
    const mhz = Number($("r3-band").value), side = `<b>${away(q[0], q[0] < 20 ? 1 : 0)} ${compass(q[1])}</b>, ground ${tall(ground(q[1], q[0]))}`;
    const words = {
      low: () => { const m = lowAt(q[1], q[0]), up = hidden_m(q[1], q[0]); return `${m === null ? "no aircraft heard over it" : `lowest aircraft heard over it: ${tall(m)}, ${tall(m - ground(q[1], q[0]))} above the ground`}${up === null ? "" : `<br>in direct sight from ${tall(ground(q[1], q[0]) + Math.max(0, up))}`}`; },
      seen: () => (hidden_m(q[1], q[0]) <= SEEN_M ? "in direct sight" : `in sight from ${tall(hidden_m(q[1], q[0]))} above the ground`),
      ways: () => { const l = LAND.link(land, i, mhz, budgetOf(mhz)); return `${wayWords[l.way]}, ${num(l.extra)} dB over free space<br>${LAND.state(l.margin)}: ${l.margin >= 0 ? `${num(l.margin)} dB to spare` : `${num(-l.margin)} dB too weak`}`; },
      bands: () => amateur.map(([f, name]) => `${name}: ${LAND.state(LAND.link(land, i, f, budgetOf(f)).margin)}`).join("<br>"),
      echo: () => (land.v1[i] <= 0 ? "in direct sight" : land.echo[i] === 255 ? "no slope reflects to here" : `echoes ${land.echo[i]} dB under a direct signal${land.face[i] === 255 ? "" : `<br>most from the slope ${away(land.faces[land.face[i]].km)} ${compass(land.faces[land.face[i]].azimuth)}`}`),
    }[what]();
    tip.innerHTML = `${side}<br>${words}<br><span class="muted">click for the way from there</span>`;
    placeTip(tip, e.clientX - r.left, e.clientY - r.top);
  }
  function placeTip(tip, x, y) {
    tip.style.left = Math.max(0, Math.min(x + 14, cv.clientWidth - tip.offsetWidth - 4)) + "px";
    tip.style.top = Math.max(0, Math.min(y + 14, cv.clientHeight - tip.offsetHeight - 4)) + "px";
  }
  function domeTip(e, r) {
    const x = e.clientX - r.left, y = e.clientY - r.top, tip = $("r3-tip"), {rows, edges} = pattern(), n = rows.length;
    let best = null, d = 400;
    for (let i = 0; i < n; i++) for (let k = 0; k < edges.length - 1; k++) {
      const db = rows[i][k];
      if (db == null) continue;
      const el = (Math.max(0, edges[k]) + edges[k + 1]) / 2, s = project(ball((i + 0.5) * 360 / n, el, radius(db)));
      if (!s) continue;
      const q = (s[0] - x) ** 2 + (s[1] - y) ** 2 + 40 * s[2] * s[2];  // the near side first
      if (q < d) { d = q; best = [i, k, db]; }
    }
    tip.hidden = !best;
    if (!best) return;
    const [i, k, db] = best, step = 360 / n;
    tip.innerHTML = `<b>${i * step}-${(i + 1) * step}° ${compass((i + 0.5) * step)}</b>, elevation ${edges[k] < 0 ? "below" : `${edges[k]}° to`} ${edges[k + 1]}°<br>${db > 0 ? "+" : ""}${db.toFixed(1)} dB against the usual level`;
    placeTip(tip, x, y);
  }
  let ticket = 0;
  function choosing(p) { ticket++; chosen = p; report = picked = null; pointCard(); }
  function pick(e) {
    cv.focus({preventScroll: true});
    if (picking) return pickPlace(e);
    const p = nearest(e), q = p || !data.terrain || survey ? null : landAt(e);
    if (p && p.tip) { if (p.pick) p.pick(); return; }
    if (q && q[0] >= 0.1 && q[0] <= rim()) pickLand(...q); else choose(p);
  }
  // A spot on the land: what a station there would need to be heard here.
  async function pickLand(km, deg) {
    const [lat, east] = dest(data.home, deg, km), lon = (east + 540) % 360 - 180, up = LAND.STATIONS[$("r3-station").value][3], mhz = Number($("r3-band").value);
    const mine = ++ticket;
    chosen = report = null; cut = null;
    picked = {lat, lon, km, az: deg, up, ground: ground(deg, km), pos: at(deg, km, zOf(deg, km) + up / 1000), report: null};
    if (gl) points();
    draw(); pointCard();
    const list = [...new Set([...amateur.map(([f]) => f), mhz])];
    try {
      const r = await api(`/api/reception/path?${new URLSearchParams({lat: lat.toFixed(5), lon: lon.toFixed(5), agl: up, device: data.judged ? data.judged.device : "", freq: mhz * 1e6, bands: list.map((f) => f * 1e6).join()})}`);
      const got = r.ok ? await r.json() : {error: window.SDRBOX_REPLAY ? "This recorded demo has no profile for that spot." : await detail(r)};
      if (mine === ticket && picked) picked.report = got;
    } catch { if (mine === ticket && picked) picked.report = {error: "The box did not answer."}; }
    if (mine !== ticket) return;
    if (gl) { points(); draw(); }
    pointCard();
  }
  const wayWords = {direct: "direct", bent: "bent over the terrain", reflected: "reflected off a slope", scattered: "scattered in the troposphere"};
  const swatch = (c) => `<span class="dot" style="background:${c}"></span>`;
  const ring = (c) => `<span class="dot" style="background:none;box-shadow:inset 0 0 0 2.5px ${c}"></span>`;
  function landCard() {
    const el = $("r3-point"), p = picked, r = p.report;
    const head = `<h3>${p.lat.toFixed(4)}, ${p.lon.toFixed(4)} <span class="sub">${away(p.km, p.km < 20 ? 1 : 0)}, ${Math.round(p.az)}° ${compass(p.az)}, ground ${tall(p.ground)} · <button class="link" id="r3-centre">turn around it</button> · <button class="link" id="r3-try-it" title="Compare the antenna with one that stands there">an antenna there</button> · <button class="link" id="r3-land-close">close</button></span></h3>`;
    if (!r) { el.innerHTML = head + `<div class="empty">Reading the terrain on the way…</div>`; return; }
    if (r.error || !r.profile) { el.innerHTML = head + `<div class="empty">${esc(r.error || "This recorded demo has no profile for that spot.")}</div>`; return; }
    const echo = (r.ways.find((w) => w.way.startsWith("reflected")) || {}).extra_db, st = $("r3-station").value, modes = ["fm", "ssb", "ft8"], own = $("r3-mode").value;
    if (!modes.includes(own)) modes.push(own);
    const direct = r.line_of_sight && r.fresnel >= 0.6;
    const rows = (r.bands || []).map((b) => {
      const mhz = b.freq / 1e6, ways = [[direct ? "direct" : "bent", b.bent_db], ...(echo == null ? [] : [["reflected", echo]]), ...(r.line_of_sight ? [] : [["scattered", b.scatter_db]])];
      const [way, extra] = ways.reduce((x, y) => (y[1] < x[1] ? y : x)), name = (LAND.BANDS.find(([f]) => Math.abs(f - mhz) < 0.01) || [0, ""])[1];
      return {mhz, name, way, extra, margin: Object.fromEntries(modes.map((m) => [m, LAND.budget(st, m, mhz) - b.free_db - extra]))};
    });
    const cell = (m) => { const s = LAND.state(m); return `<td style="text-align:right;white-space:nowrap${s === "closed" ? `;color:${T.muted}` : s === "open" ? ";font-weight:600" : ""}">${s} <span class="muted" style="font-weight:400">${m >= 0 ? "+" : "−"}${num(Math.abs(m))} dB</span></td>`; };
    const on = {};  // the bands -> the modes that should work there
    for (const m of modes) {
      const bands = rows.filter((q) => q.margin[m] >= LAND.OPEN_DB).map((q) => q.name.replace(" ", "\u00a0")).join(", ");
      if (bands) (on[bands] = on[bands] || []).push(LAND.MODES[m][0]);
    }
    const open = Object.entries(on).map(([bands, m]) => `${m.join(", ").replace(/, ([^,]*)$/, " and $1")} on ${bands}`);
    const drawn = rows.find((q) => Math.abs(q.mhz - r.freq / 1e6) < 0.01) || rows[0];
    const sight = r.line_of_sight ? `In direct sight: the closest terrain stays ${tall(Math.abs(r.clearance_m))} below the line.` : `Not in direct sight: the terrain ${away(r.worst_km, 1)} away stands ${tall(Math.abs(r.clearance_m))} above the line.`;
    el.innerHTML = head + `<p class="small" style="margin:4px 0" id="r3-land-words">${sight} ${open.length ? `Should work from ${esc(LAND.STATIONS[st][0])}: ${esc(open.join("; "))}.` : `No band should work from ${esc(LAND.STATIONS[st][0])}.`}</p>
      ${profile({ink: T.way[drawn.way], on: drawn.name}, r)}
      <div class="small" style="overflow:auto"><table id="r3-land-bands" style="width:auto;white-space:nowrap"><tr><th>Band</th><th>Best way</th><th>Loss over free space</th>${modes.map((m) => `<th style="text-align:right">${LAND.MODES[m][0]}</th>`).join("")}</tr>
      ${rows.map((q) => `<tr><td>${esc(q.name)} <span class="muted">${num(q.mhz, q.mhz < 100 ? 1 : 0)} MHz</span></td><td>${swatch(T.way[q.way])}${wayWords[q.way]}</td><td>${q.extra <= 0.5 ? "none" : num(q.extra) + " dB"}</td>${modes.map((m) => cell(q.margin[m])).join("")}</tr>`).join("")}</table></div>
      <div class="muted small" style="margin-top:4px">Both antennas ${num(p.up)} m and ${num(data.antenna_m)} m above their ground. Open: at least ${LAND.OPEN_DB} dB to spare. An estimate from the shape of the land in normal air; trees, houses and the weather are not in it.</div>${slopes(r)}`;
  }
  async function choose(p) {
    chosen = p; report = picked = null; cut = null;
    const mine = ++ticket;
    points(); draw(); pointCard();
    if (!p) return;
    const q = new URLSearchParams({lat: p.lat, lon: p.lon, kind: p.kind, device: p.device});
    if (p.path !== "unknown") q.set("alt", p.alt);
    if (p.freq) q.set("freq", p.freq);  // of a part (reachfixed.js), which has a title and a note too
    try {
      const r = await api(`/api/reception/path?${q}`);
      report = r.ok ? await r.json() : {error: await detail(r)};
    } catch { report = {error: "The box did not answer."}; }
    if (mine !== ticket) return;
    if (gl) { points(); draw(); }
    pointCard();
  }
  function verdict(p, r) {
    const bent = r.ways.find((x) => x.way === "bent over the terrain"), refl = r.ways.find((x) => x.way.startsWith("reflected")), best = r.ways[0];
    if (r.line_of_sight) return `In direct sight: the closest terrain, ${away(r.worst_km, 1)} away, stays ${tall(Math.abs(r.clearance_m))} below the line${r.fresnel < 0.6 ? ", close enough to cost a little signal" : ""}.`;
    const text = `Not in direct sight: the terrain ${away(r.worst_km, 1)} away stands ${tall(Math.abs(r.clearance_m))} above the line. `;
    const m = p.lost == null ? null : Math.max(0, p.lost);
    if (m == null) return text + (best.way === "bent over the terrain" ? `Bending over it costs about ${num(best.extra_db)} dB more than free space, the cheapest way here.` : `The cheapest way here in the terrain model: ${best.way}, about ${num(best.extra_db)} dB more than free space.`);
    const took = text + `The signal lost about ${num(m)} dB on top of free space. `;
    if (bent && bent.extra_db <= m + 10) return took + `Bending over the ridge explains that (${num(bent.extra_db)} dB in the model).`;
    if (refl && refl.extra_db <= m + 10) return took + `Bending would have cost ${num(bent.extra_db)} dB; a reflection off the slopes below fits (${num(refl.extra_db)} dB in the model).`;
    return took + `Bending would have cost ${num(bent.extra_db)} dB, so it came another way${refl ? `, and better than the ${num(refl.extra_db)} dB the model expects from rough slopes` : ""}: a smooth rock face, a building or another aircraft can reflect that well, and a layer of warm air can carry signals over a ridge.`;
  }
  function pointCard() {
    const el = $("r3-point"), p = chosen;
    if (picked) return landCard();
    if (!p && cut !== null) return cutCard();
    if (!p) { el.innerHTML = `<div class="empty">Click a point for the terrain on its way here: direct, bent over a ridge, or reflected. Click the land for the bands that should work from there, or a direction in the compass chart to cut the land open that way.</div>`; return; }
    const head = p.title ? `<h3>${p.title} <span class="sub">${where(p)} · ${p.note}</span></h3>` : `<h3>${p.why ? "Aircraft not heard" : esc(p.now ? p.name : KIND[p.kind][0])} on ${esc(p.device)} <span class="sub">${where(p)} · ${p.why ? `${SHAPE.REASONS[p.why][0]}, last` : p.now ? "heard" : `${seen(p.n)}, last`} ${sdrbox.when(p.ts)}</span></h3>`;
    if (!report) { el.innerHTML = head + `<div class="empty">Reading the terrain on the way…</div>`; return; }
    if (report.error || !report.profile) { el.innerHTML = head + `<div class="empty">${esc(report.error || "This recorded demo has no profile for it.")}</div>`; return; }
    const r = report;
    el.innerHTML = head + `<p class="small" style="margin:4px 0" id="r3-verdict">${esc(verdict(p, r))}</p>${profile(p, r)}
      <div class="small"><table style="width:auto"><tr><th>Way here (terrain model)</th><th>Loss over free space</th></tr>${r.ways.map((w) => `<tr><td>${esc(w.way)}</td><td>${w.extra_db <= 0.05 ? "none" : num(w.extra_db) + " dB"}</td></tr>`).join("")}${p.lost == null ? "" : `<tr><td><b>measured</b></td><td><b>${num(Math.max(0, p.lost))} dB</b></td></tr>`}</table>${slopes(r)}</div>`;
  }
  const slopes = (r) => (r.faces.length ? `<details class="small"><summary>Slopes both ends can see <span class="muted">(${r.faces.length} strongest)</span></summary><table><tr><th>Distance</th><th>Direction</th><th>Height</th><th>Detour</th><th>Loss against direct</th></tr>${r.faces.map((f) =>
    `<tr><td>${away(f.km, 1)}</td><td>${Math.round(f.azimuth)}° ${compass(f.azimuth)}</td><td>${tall(f.height_m)}</td><td>${away(f.longer_km, 1)}</td><td>${num(f.extra_db)} dB</td></tr>`).join("")}</table></details>` : "");
  // Every scale says what it counts: the unit at each number, and what it is.
  const LEFT = 74, FOOT = 40;
  const across = (D, step, X, H) => {
    let out = "";
    for (let k = 0; k <= D * 1.0001; k += step) out += `<line x1="${X(k)}" x2="${X(k)}" y1="${H - FOOT}" y2="${H - FOOT + 4}" stroke="${T.muted}"/><text x="${X(k)}" y="${H - FOOT + 15}" text-anchor="${X(k) > X(D) - 14 ? "end" : "middle"}">${num(k / farKm, step < farKm ? 1 : 0)} ${farName}</text>`;
    return `${out}<text x="${(X(0) + X(D)) / 2}" y="${H - 6}" text-anchor="middle">distance from the antenna</text>`;
  };
  const upright = (H) => `<text transform="translate(11 ${(H - FOOT) / 2}) rotate(-90)" text-anchor="middle">height above the sea</text>`;
  const halo = () => `stroke="${T.card}" stroke-width="3" paint-order="stroke"`;
  // Heights along the way, the Earth's curve put under them, so the line of
  // sight is straight.
  function profile(p, r) {
    const W = Math.max(300, Math.min(900, $("r3-point").clientWidth || 640)), H = 250, L = LEFT, B = FOOT, top = 8, D = r.km, X = (km) => L + (W - L - 8) * km / D;
    const bulge = (km) => km * (D - km) / (2 * KR) * 1000;
    const g = r.profile.km.map((km, i) => [km, r.profile.ground_m[i] + bulge(km)]);
    const line = (km) => r.antenna_m + (r.target_m - r.antenna_m) * km / D;
    const lo = Math.min(...g.map((q) => q[1])), hi = Math.max(r.target_m, r.antenna_m, ...g.map((q) => q[1]));
    const pad = Math.max(20, (hi - lo) * 0.08), Y = (m) => top + (H - B - top) * (1 - (m - lo + pad * 0.3) / (hi - lo + pad * 1.3));
    const f1 = (km) => 0.6 * Math.sqrt(299.792458 / (r.freq / 1e6) * km * 1000 * (D - km) / D);
    // Scale the fraction last so the endpoint is exactly D. (D * 40) / 40
    // can round past the antenna and give the Fresnel radius a negative square.
    const steps = [...Array(41).keys()].map((k) => D * (k / 40));
    const zone = steps.map((k) => `${X(k).toFixed(1)},${Y(line(k) + f1(k)).toFixed(1)}`).concat(steps.reverse().map((k) => `${X(k).toFixed(1)},${Y(line(k) - f1(k)).toFixed(1)}`)).join(" ");
    const edges = [];  // ridges close together: one mark, their losses added
    for (const e of r.edges.slice().sort((a, b) => a.km - b.km)) {
      const near = edges.at(-1);
      if (near && e.km - near.km < D * 0.12) near.db += e.db; else edges.push({...e});
    }
    const ys = SHAPE.tidy((hi - lo + pad) / shortM, 5) * shortM, xs = SHAPE.tidy(D / farKm, W < 480 ? 4 : 7) * farKm, c = p.ink || T.path[p.path];
    let ticks = "";
    for (let m = Math.ceil(lo / ys) * ys; m <= hi + pad; m += ys) ticks += `<line x1="${L}" x2="${W - 8}" y1="${Y(m)}" y2="${Y(m)}" stroke="${T.line}"/><text x="${L - 5}" y="${Y(m) + 4}" text-anchor="end">${tall(m)}</text>`;
    ticks += across(D, xs, X, H) + upright(H);
    // The place where the terrain comes closest to the line, or stands in it.
    const worst = r.worst_km > 0 && r.worst_km < D ? r.worst_km : null, line0 = worst === null ? 0 : line(worst), soil = worst === null ? 0 : line0 + (r.line_of_sight ? -1 : 1) * Math.abs(r.clearance_m);
    const gap = worst === null ? "" : `<line x1="${X(worst)}" x2="${X(worst)}" y1="${Y(line0)}" y2="${Y(soil)}" stroke="${T.text}" stroke-width="2"/><text x="${X(worst) + (X(worst) > W - 170 ? -7 : 7)}" y="${Math.max(top + 24, Math.min(H - B - 6, (Y(line0) + Y(soil)) / 2 + 4))}" text-anchor="${X(worst) > W - 170 ? "end" : "start"}" fill="${T.text}" ${halo()}>${tall(Math.abs(r.clearance_m))} ${r.line_of_sight ? "free" : "in the way"} at ${away(worst, 1)}</text>`;
    const over = (m) => Y(m) - 9 > top + 22;  // room for words above it, clear of the marks of the edges
    const ends = `<text x="${X(0) + 8}" y="${Math.max(top + 24, Y(r.antenna_m) - 8)}" fill="${T.text}" ${halo()}>antenna ${tall(r.antenna_m)}</text><text x="${X(D) - 9}" y="${over(r.target_m) ? Y(r.target_m) - 9 : Math.min(H - B - 6, Y(r.target_m) + 28)}" text-anchor="end" fill="${T.text}" ${halo()}>${tall(r.target_m)}</text>`;
    return `<svg viewBox="0 0 ${W} ${H}" id="r3-profile" role="img" aria-label="Elevation profile to the point: terrain, line of sight and the first Fresnel zone" style="width:100%;height:auto;font-size:11px;fill:${T.muted}">${ticks}
      <polygon points="${zone}" fill="${c}" opacity=".16"/>
      <polygon points="${X(0)},${H - B} ${g.map(([k, m]) => `${X(k).toFixed(1)},${Y(m).toFixed(1)}`).join(" ")} ${X(D)},${H - B}" fill="${T.high}" opacity=".85"/>
      <line x1="${X(0)}" y1="${Y(r.antenna_m)}" x2="${X(D)}" y2="${Y(r.target_m)}" stroke="${c}" stroke-width="2"/>
      ${edges.map((e) => `<line x1="${X(e.km)}" x2="${X(e.km)}" y1="${top + 12}" y2="${H - B}" stroke="${T.text}" stroke-dasharray="3 3"/><text x="${Math.max(L + 40, Math.min(W - 50, X(e.km)))}" y="${top + 8}" text-anchor="middle" fill="${T.text}" ${halo()}>edge at ${away(e.km, 1)}, ${num(e.db)} dB</text>`).join("")}${gap}${ends}
      <circle cx="${X(0)}" cy="${Y(r.antenna_m)}" r="4" fill="${T.text}"/><circle cx="${X(D)}" cy="${Y(r.target_m)}" r="5" fill="${c}" stroke="${T.card}" stroke-width="2"/></svg>
      <div class="muted small">${sea}, with the Earth's curve for radio (4/3) put under the terrain: ${tall(bulge(D / 2))} in the middle. Shaded: the space a signal needs free (60 % of the first Fresnel zone${p.on ? `, on ${esc(p.on)}` : ""}, up to ${num(f1(D / 2) / shortM, f1(D / 2) < 20 ? 1 : 0)} ${units.short.name} to each side).</div>`;
  }

  // ---- one direction, cut open ----
  // Heights against the level of the antenna, the Earth falling away under
  // them, so every straight radio path is a straight line in the picture.
  let cutNear = false;
  function cutCard() {
    const el = $("r3-point"), s = data.sectors[cut];
    if (!s) { cut = null; pointCard(); return; }
    const mid = s.from_deg + data.az_step / 2, inside = pts.filter((p) => Math.abs(((p.az - mid + 540) % 360) - 180) <= data.az_step / 2 && shownPoint(p));
    const airborne = (live ? live.list : []).filter((p) => Math.abs(((p.az - mid + 540) % 360) - 180) <= data.az_step / 2);
    const all = Math.max(30, 1.04 * Math.max(s.reach_km || 0, s.ideal_km || 0, ...inside.map((p) => p.km))), near = units.miles ? 40 * farKm : 60, D = cutNear ? Math.min(near, all) : all;
    const W = Math.max(300, Math.min(900, el.clientWidth || 640)), H = 310, L = LEFT, B = FOOT, top = 10;
    const flat = (alt, km) => alt - eye() - drop(km) * 1000;  // m against the antenna's level
    const X = (km) => L + (W - L - 8) * km / D, steps = [...Array(161).keys()].map((k) => D * k / 160), slope = Math.tan(data.skyline[Math.round(mid) % 360][0] * RAD) * 1000;
    const land = steps.map((km) => [km, flat(ground(mid, km), km)]), lid = 1.3 * ceiling();  // a balloon at 30 km would flatten the rest
    const quiet = miss.filter((p) => shownPoint(p) && p.km <= D && p.alt <= lid && Math.abs(((p.az - mid + 540) % 360) - 180) <= data.az_step / 2);
    const reached = [...inside, ...airborne].filter((p) => p.km <= D), dots = reached.filter((p) => p.alt <= lid), above = reached.length - dots.length;
    const tops = shape && shape.far && !survey ? shape.heights.map((h, j) => flat(h, Math.min(D, shape.far.outer[j][Math.min(cut, 35)]))) : [];
    const hi = 1.06 * Math.max(300, ...tops, ...[...dots, ...quiet].map((p) => flat(p.alt, p.km)), ...land.map((q) => q[1])), lo = Math.min(...land.map((q) => q[1]), ...dots.map((p) => flat(p.alt, p.km))) - 0.03 * hi;
    const Y = (m) => top + (H - B - top) * (1 - (m - lo) / (hi - lo)), pt = (km, m) => `${X(km).toFixed(1)},${Math.max(top, Math.min(H - B, Y(m))).toFixed(1)}`;
    const xs = SHAPE.tidy(D / farKm, W < 480 ? 4 : 7) * farKm, up = SHAPE.tidy((hi + Math.max(0, eye())) / shortM, 6) * shortM;
    let axes = across(D, xs, X, H) + upright(H);
    // Lines of equal height above the sea bend down with the Earth.
    for (let a = 0; a <= hi + eye() + drop(D) * 1000; a += up) {
      const line = steps.filter((km) => { const m = flat(a, km); return m >= lo && m <= hi; });
      if (line.length < 2) continue;
      axes += `<polyline points="${line.map((km) => pt(km, flat(a, km))).join(" ")}" fill="none" stroke="${T.line}"/>`;
      if (line[0] === 0) axes += `<text x="${L - 5}" y="${Y(flat(a, 0)) + 4}" text-anchor="end">${tall(a)}</text>`;
    }
    // Two distances, two rows of words, each on its outer side.
    const mark = (km, other, colour, dash, text, y) => {
      if (!km || km >= D) return "";
      const x = X(km), left = x > L + 90 && (km < other || x > W - 88);
      return `<line x1="${x}" x2="${x}" y1="${y - 8}" y2="${H - B}" stroke="${colour}" stroke-width="1.5" ${dash ? 'stroke-dasharray="6 4"' : ""}/><text x="${x + (left ? -5 : 5)}" y="${y}" text-anchor="${left ? "end" : "start"}" fill="${T.text}" stroke="${T.card}" stroke-width="3" paint-order="stroke">${text}</text>`;
    };
    // How far at every height: ever, half of the time, 9 times of 10.
    const sure = shape && shape.missed && !survey ? shape.missed.shapes : null, fit = Math.min(cut, 35);
    const bound = (o, colour, wide, name) => {
      const line = shape.heights.map((h, j) => [o.outer[j][fit], h]).filter(([km, h]) => km > 0 && km <= D && h <= lid);
      return line.length < 2 ? "" : `<polyline points="${line.map(([km, h]) => pt(km, flat(h, km))).join(" ")}" fill="none" stroke="${colour}" stroke-width="${wide}" stroke-linejoin="round"><title>${name}</title></polyline>`;
    };
    const bounds = !shape || !shape.far || survey ? "" : (sure ? bound(sure.half, T.path.direct, 2.5, "Half of the aircraft are heard up to here") + bound(sure.most, T.most, 3, "9 of 10 aircraft are heard up to here") : "");
    const n = {direct: 0, edge: 0, beyond: 0, unknown: 0};
    for (const p of inside) n[p.path] += p.n;
    const rest = [["edge", "bent over an edge"], ["beyond", "from beyond the terrain"], ["unknown", "of unknown height"]].filter(([k]) => n[k]).map(([k, t]) => `${num(n[k])} ${t}`).join(", ");
    const words = {
      even: `As good as this antenna gets: heard to ${away(s.reach_km)}.`,
      blocked: `Something close to the antenna is in the way: heard to ${away(s.reach_km)}, where the terrain allows ${away(s.possible_km)}.`,
      terrain: `The terrain rises to ${s.skyline_deg.toFixed(1)}° and limits this direction: heard to ${away(s.reach_km)}.`,
      quiet: "Too little traffic here to judge the antenna.",
    }[s.limit];
    el.innerHTML = `<h3>Cut toward ${Math.round(mid)}° ${compass(mid)} <span class="sub">receptions within ${data.az_step / 2}° of it · <button class="link" id="r3-cut-near">${cutNear ? "whole range" : `first ${away(near)}`}</button> · <button class="link" id="r3-cut-close">close</button></span></h3>
      <p class="small" style="margin:4px 0" id="r3-cut-words">${words} ${num(n.direct)} receptions came directly${rest ? `, ${rest}` : ""}.</p>
      <svg viewBox="0 0 ${W} ${H}" id="r3-cut" role="img" aria-label="Cut through the land toward ${Math.round(mid)} degrees: terrain, the lowest direct line and the received points" style="width:100%;height:auto;font-size:11px;fill:${T.muted}">
        <polygon points="${pt(0, 0)} ${pt(D, slope * D)} ${steps.slice().reverse().map((km) => pt(km, Math.min(slope * km, flat(ground(mid, km), km)))).join(" ")}" fill="${T.path.unknown}" opacity=".16"/>${axes}
        <polygon points="${X(0)},${H - B} ${land.map((q) => pt(...q)).join(" ")} ${X(D)},${H - B}" fill="${T.high}" opacity=".85"/>
        <line x1="${X(0)}" y1="${Y(0)}" x2="${X(D)}" y2="${Y(slope * D)}" stroke="${T.path.direct}" stroke-width="1.5"/>
        ${mark(s.ideal_km, s.reach_km, T.ideal, true, `even antenna, ${away(s.ideal_km)}`, top + 22)}${mark(s.reach_km, s.ideal_km, T.limit[s.limit], false, `heard to ${away(s.reach_km)}`, top + 8)}
        ${quiet.slice(0, 400).map((p) => `<circle data-m="${miss.indexOf(p)}" cx="${X(p.km).toFixed(1)}" cy="${Y(flat(p.alt, p.km)).toFixed(1)}" r="3.5" fill="none" stroke="${T.why[p.why]}" stroke-width="1.5" style="cursor:pointer"/>`).join("")}${bounds}
        ${dots.filter((p) => !p.now).slice(-700).map((p) => `<circle data-p="${pts.indexOf(p)}" cx="${X(p.km).toFixed(1)}" cy="${Y(flat(p.alt, p.km)).toFixed(1)}" r="${p.path === "direct" ? 2.5 : 3.5}" fill="${hex(colour(p))}" opacity="${p.path === "direct" ? 0.6 : 0.95}" style="cursor:pointer"/>`).join("")}
        ${dots.filter((p) => p.now).map((p) => `<circle cx="${X(p.km)}" cy="${Y(flat(p.alt, p.km))}" r="5" ${minutes(p) ? `fill="${T.card}" stroke="${hex(colour(p))}"` : `fill="${hex(colour(p))}" stroke="${T.card}"`} stroke-width="2"/><text x="${X(p.km) + 8}" y="${Y(flat(p.alt, p.km)) - 6}" fill="${T.text}">${esc(nameNow(p))}</text>`).join("")}
        <text x="${X(0) + 8}" y="${Math.min(H - B - 4, Y(0) + 14)}" fill="${T.text}" ${halo()}>antenna ${tall(eye())}</text><circle cx="${X(0)}" cy="${Y(0)}" r="4" fill="${T.text}"/></svg>
      <div class="muted small">Straight line: the lowest direct line of sight, ${data.skyline[Math.round(mid) % 360][0].toFixed(1)}° over a skyline ${away(data.skyline[Math.round(mid) % 360][1], 1)} away. Below it (shaded) nothing arrives directly. ${sure ? "Thick lines: 9 of 10 aircraft are heard up to the inner one, half of them up to the outer one. " : ""}${quiet.length ? "Rings: aircraft not heard. " : ""}${sea}; the curved lines follow the Earth.${above ? ` ${num(above)} points are higher than the picture.` : ""}${relief() ? ` Terrain is known for ${away(relief().radius_km)}.` : ""}</div>`;
  }
  $("r3-point").addEventListener("click", (e) => {
    if (e.target.id === "r3-cut-near") { cutNear = !cutNear; cutCard(); }
    if (e.target.id === "r3-cut-close") { cut = null; pointCard(); compassChart(); }
    if (e.target.id === "r3-land-close") { choosing(null); if (gl) points(); draw(); }
    if (e.target.id === "r3-centre" && picked) { inside = false; Object.assign(cam.space, {x: picked.pos[0], y: picked.pos[1], zoom: Math.max(cam.space.zoom, Math.min(20, R / 40))}); draw(); }
    if (e.target.id === "r3-try-it" && picked) { $("r3-at").value = `${picked.lat.toFixed(5)}, ${picked.lon.toFixed(5)}`; tryPlan(); $("r3-plan").scrollIntoView({block: "nearest"}); }
    if (e.target.dataset.p) choose(pts[e.target.dataset.p]);
    if (e.target.dataset.m) choose(miss[e.target.dataset.m]);
  });

  // ---- the compass chart and the words ----
  function compassChart() {
    const el = $("r3-compass");
    if (!data.sectors.length) { el.innerHTML = `<div class="empty">Nothing received here yet.</div>`; return; }
    const level = $("r3-level").value, h = shape && shape.far && level !== "" && !survey ? +level : null;  // one height of the body, or all
    const S = 400, C = S / 2, most = Math.max(1, ...(h === null ? data.sectors.map((s) => Math.max(s.reach_km || 0, s.ideal_km || 0)) : [...shape.far.outer[h], ...shape.possible[h]]), ...plannedReach()), k = (C - 24) / most;
    const pt = (deg, km) => `${(C + Math.sin(deg * RAD) * km * k).toFixed(1)},${(C - Math.cos(deg * RAD) * km * k).toFixed(1)}`;
    const arc = (a, b, km) => [0, 1, 2, 3, 4].map((i) => pt(a + (b - a) * i / 4, km)).join(" ");
    const outer = most / farKm, step = (outer > 250 ? 100 : outer > 100 ? 50 : outer > 40 ? 20 : 10) * farKm;
    let rings = "", marks = "";
    for (let km = step; km < most * 1.02; km += step) {
      rings += `<circle cx="${C}" cy="${C}" r="${km * k}" fill="none" stroke="${T.line}"/>`;
      marks += `<text x="${C}" y="${C - km * k + 4}" text-anchor="middle" fill="${T.text}" stroke="${T.card}" stroke-width="3" paint-order="stroke">${away(km)}</text>`;
    }
    const at_height = h === null ? "" : [[shape.far, 0.3, T.path.direct], ...(shape.missed ? [[shape.missed.shapes.half, 0.35, T.path.direct], [shape.missed.shapes.most, 0.6, T.path.direct]] : [])].map(([o, thick, c]) =>
      o.outer[h].map((km, i) => `<polygon data-i="${i}" points="${C},${C} ${arc(i * 10 + 0.4, i * 10 + 9.6, km)}" fill="${c}" opacity="${thick}"/>`).join("")).join("");
    const before = data.change && h === null ? `<polygon points="${data.change.reach_before.map((km, i) => arc(i * 10, i * 10 + 10, km || 0)).join(" ")}" fill="none" stroke="${T.muted}" stroke-width="1.5" stroke-dasharray="2 3"/>` : "";
    const from = plan && plan.away_km ? at(plan.azimuth, plan.away_km, 0) : [0, 0];
    const tried = plan ? `<polygon points="${plan.then.high_km.flatMap((km, i) => [0, 1, 2, 3, 4].map((j) => { const q = at((i + j / 4) * 360 / plan.then.high_km.length, km, 0); return `${(C + (q[0] + from[0]) * k).toFixed(1)},${(C - (q[1] + from[1]) * k).toFixed(1)}`; })).join(" ")}" fill="none" stroke="${T.plan}" stroke-width="2"/>` : "";
    const open = cut === null || !data.sectors[cut] ? "" : `<polygon points="${C},${C} ${arc(data.sectors[cut].from_deg, data.sectors[cut].to_deg, most)}" fill="none" stroke="${T.text}" stroke-width="1.5"/>`;
    el.innerHTML = `<svg viewBox="0 0 ${S} ${S}" role="img" aria-label="Reach in every direction; the table Every direction holds the numbers" style="width:100%;height:auto;font-size:11px;fill:${T.muted}">${rings}
      ${h === null ? data.sectors.map((s, i) => `<polygon data-i="${i}" points="${C},${C} ${arc(s.from_deg + 0.4, s.to_deg - 0.4, s.reach_km || 0)}" fill="${T.limit[s.limit]}" opacity=".75"/>`).join("") : at_height}
      <polygon points="${data.sectors.map((s, i) => arc(s.from_deg, s.to_deg, (h === null ? s.ideal_km : shape.possible[h][i]) || 0)).join(" ")}" fill="none" stroke="${T.ideal}" stroke-width="1.5" stroke-dasharray="6 4"/>${before}${tried}${marks}
      ${[["N", 0], ["E", 90], ["S", 180], ["W", 270]].map(([t, d]) => `<text x="${C + Math.sin(d * RAD) * (C - 9)}" y="${C - Math.cos(d * RAD) * (C - 9) + 4}" text-anchor="middle" style="font-weight:600;font-size:13px" fill="${T.text}">${t}</text>`).join("")}
      ${data.sectors.map((s, i) => `<polygon data-i="${i}" points="${C},${C} ${arc(s.from_deg, s.to_deg, most)}" fill="transparent" style="cursor:pointer"/>`).join("")}${open}</svg>
      <div class="small" id="r3-ctip" hidden style="position:absolute;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:6px 8px;max-width:240px;box-shadow:0 2px 6px rgb(0 0 0 / .15);left:8px;top:8px"></div>`;
    const used = new Set(data.sectors.map((s) => s.limit));
    if (h !== null) {
      patch($("r3-compass-key"), `<span>outer part: ever heard${shape.missed ? " · middle: half of the time · inner: 9 times of 10" : ""}</span><span>dashed: the terrain lets them be seen</span><span>click a direction for a cut</span>`);
      return;
    }
    patch($("r3-compass-key"), Object.keys(LIMIT).filter((l) => used.has(l)).map((l) => `<span><span class="dot" style="background:${T.limit[l]}"></span>${LIMIT[l]}</span>`).join("") +
      `<span>dashed: an even antenna here</span>${data.change ? `<span>dotted: ${esc(data.change.label)}</span>` : ""}${plan ? `<span>solid line: ${esc(plannedName())}</span>` : ""}<span>click a direction for a cut</span>`);
  }
  const compassSector = (e) => { const p = e.target.closest?.("polygon[data-i]"); return p ? data.sectors[p.dataset.i] : null; };
  $("r3-compass").addEventListener("pointermove", (e) => {
    const s = data && compassSector(e), tip = $("r3-ctip");
    if (!tip) return;
    tip.hidden = !s;
    const level = $("r3-level").value, h = shape && shape.far && level !== "" && !survey ? +level : null, i = data.sectors.indexOf(s), by = shape && shape.missed && s && !survey ? shape.missed.directions[i] : null;
    const all = by ? Object.values(by).reduce((a, b) => a + b, 0) : 0, worst = by ? Object.keys(SHAPE.REASONS).reduce((a, k) => (by[k] > by[a] ? k : a), "terrain") : "";
    const heard = all >= 20 ? `<br>${num(100 * by.heard / all)} % of the aircraft heard${by[worst] ? `; most others ${SHAPE.REASONS[worst][0]}` : ""}` : "";
    if (s && h !== null) tip.innerHTML = `<b>${s.from_deg}-${s.to_deg}° ${compass(s.from_deg + 5)}</b>, aircraft at ${tall(shape.heights[h])}<br>ever heard to ${away(shape.far.outer[h][i])}${shape.missed ? `<br>half of the time to ${away(shape.missed.shapes.half.outer[h][i])}, 9 times of 10 to ${away(shape.missed.shapes.most.outer[h][i])}` : ""}<br>over the terrain to ${away(shape.possible[h][i])}`;
    else if (s) tip.innerHTML = `<b>${s.from_deg}-${s.to_deg}° ${compass(s.from_deg + 5)}</b>: ${LIMIT[s.limit]}<br>reaches ${away(s.reach_km)}${s.ideal_km ? `, an even antenna ${away(s.ideal_km)}` : ""}<br>terrain rises to ${s.skyline_deg.toFixed(1)}°${s.level_db != null ? `<br>${s.level_db > 0 ? "+" : ""}${s.level_db} dB against the usual level` : ""}${heard}`;
  });
  $("r3-level").addEventListener("change", compassChart);
  $("r3-compass").addEventListener("pointerleave", () => { const t = $("r3-ctip"); if (t) t.hidden = true; });
  // A click turns the 3D view that way and cuts the land open.
  function openCut(i) {
    const s = data.sectors[i];
    cut = i; camera().yaw = (s.from_deg + 5) % 360; if (camera().pitch > 60) camera().pitch = 24;
    choosing(null); compassChart(); draw(true);
  }
  $("r3-compass").addEventListener("click", (e) => { const s = data && compassSector(e); if (s) openCut(data.sectors.indexOf(s)); });
  $("r3-table").addEventListener("click", (e) => { if (e.target.dataset.cut) { openCut(+e.target.dataset.cut); $("r3-point").scrollIntoView({block: "nearest"}); } });

  function helperBox() {
    const h = data.helper, c = data.change;
    if (!h) return `<div class="empty">Start a station that hears positions (ADS-B shows an antenna best: aircraft are in every direction).</div>`;
    const big = h.even_pct == null ? "" : `<div style="display:flex;align-items:baseline;gap:8px"><b style="font-size:26px;line-height:1.1;white-space:nowrap" id="r3-even">${h.even_pct} %</b><span class="small muted">of what an antenna that hears evenly all round would cover here</span></div>`;
    const diff = c && c.even_before != null && c.even_now != null ? `<div class="note small ${c.even_now > c.even_before ? "ok" : c.even_now < c.even_before ? "warn" : ""}" id="r3-change">Since <b>${esc(c.label)}</b>: ${c.even_before} % before, ${c.even_now} % now. ${c.better} directions reach further, ${c.worse} less far.</div>` : "";
    const tips = h.even_pct == null ? h.tips : h.tips.slice(data.judged.antenna.pattern === "omni" ? 1 : 0);  // the first one says the same as the number
    return `${big}${diff}<ul class="small" style="margin:8px 0;padding-left:18px">${tips.map((t) => `<li style="margin:3px 0">${esc(units.words(t))}</li>`).join("")}</ul>`;
  }
  // ---- another height or place ----
  // How often aircraft would be heard from there (reachplan.Heard): with the weak
  // sides this antenna has now, and with nothing beside it.
  const often2 = (v) => (v.same_pct == null ? "—" : `${num(v.same_pct)}${v.free_pct != null && Math.round(v.free_pct) !== Math.round(v.same_pct) ? ` to ${num(v.free_pct)}` : ""} %`);
  const heardWords = (p) => (!p.heard ? (p.unsure ? `<p class="muted" style="margin:8px 0" id="r3-heard-words">${esc(units.words(p.unsure))}</p>` : "") : `<p style="margin:8px 0 2px;font-weight:600" id="r3-heard-words">${esc(p.heard.words)}</p>
    <p class="muted" style="margin:0 0 8px">${p.heard.free_pct == null ? "Counted with the directions this antenna hears in now." : `The first number moves the weak sides of this antenna along, as if the same walls and masts stood around it there. The second gives it its good directions all round${p.heard.now_free_pct - p.heard.now_pct >= 3 ? `; where it stands now that would be ${num(p.heard.now_free_pct)} %` : ""}.`}</p>`);
  function heardParts(p) {
    const h = p.heard, pct = (v) => (v == null ? "too few" : `${v} %`), ends = h.ring_km, name = p.away_km ? "from there" : plannedName(), then = p.away_km ? "From there" : "At that height", free = h.free_pct != null, from = p.away_km ? at(p.azimuth, p.away_km, 0).slice(0, 2) : null;
    const ways = h.directions.map((d, i) => ({...d, to: compass(i * 10 + 5)})).filter((d) => d.now != null && Math.abs(d.same - d.now) >= 3).sort((a, b) => Math.abs(b.same - b.now) * b.there - Math.abs(a.same - a.now) * a.there)
      .filter((d, i, all) => all.findIndex((x) => x.to === d.to) === i).slice(0, 3);
    return `<details id="r3-heard" style="margin:6px 0"><summary>Aircraft heard by distance and direction</summary>
      <div style="overflow:auto"><table><tr style="overflow-wrap:normal"><th>Distance from here</th><th>Aircraft there, <span class="muted">minutes</span></th><th>Heard now, <span class="muted">measured</span></th><th>${then}, <span class="muted">same weak sides</span></th>${free ? `<th>${then}, <span class="muted">nothing beside it</span></th>` : ""}</tr>${h.rings.map((r, i) => `<tr><td>${i === ends.length - 1 ? `over ${away(ends[i])}` : `${num(ends[i] / farKm)} to ${away(ends[i + 1])}`}</td><td>${num(r.there)}</td><td>${pct(r.now)}</td><td>${pct(r.same)}</td>${free ? `<td>${pct(r.free)}</td>` : ""}</tr>`).join("")}</table></div>
      <p style="margin:8px 0 4px">${ways.length ? `Changes most toward ${ways.map((d) => `${d.to} (${d.now} % now, ${d.same} % ${esc(name)})`).join(", ")}.` : "No direction changes by 3 points or more."} How far half of the airliners are heard, at ${tall(p.high_m)}:</p>
      ${SHAPE.duel(h.half_now_km, h.half_km, {T, away, farKm, ink: [T.path.direct, T.plan], only: ["only now", "only from there"], shift: from, third: h.half_free_km, title: `How far half of the airliners are heard in every direction, now and ${esc(name)}`})}
      <div class="muted" style="display:flex;flex-wrap:wrap;gap:2px 12px"><span>${SHAPE.edge(T.path.direct)}now, measured</span><span>${SHAPE.edge(T.plan, "dashed")}${esc(name)}, same weak sides</span>${free ? `<span>${SHAPE.edge(T.text, "dotted")}${esc(name)}, nothing beside it</span>` : ""}</div>
      <p class="muted" style="margin:6px 0">Worked out from ${num(h.minutes)} minutes of aircraft at the places they really flew, the terrain on their way to the antenna, and how far this antenna hears in each direction. Check: for the antenna as it stands the same sum gives ${num(h.check_pct)} %, and ${num(h.now_pct)} % were measured. Aircraft that were never heard here are not in it, so a place that opens a dark side brings more than this says.</p></details>`;
  }
  function planBox() {
    const el = $("r3-planned");
    if (!plan) { el.innerHTML = ""; return; }
    const p = plan, km2 = (v) => num(areas(v), v < 20000 ? 1 : 0), pct = (v, was) => (was ? ` <span class="muted">${v >= was ? "+" : "−"}${num(Math.abs(100 * (v - was) / was))} %</span>` : "");
    const row = (v, name, on, same) => `<tr${on ? ' style="font-weight:600"' : ""}><td>${name}</td>${p.heard ? `<td>${often2(v)}</td>` : ""}<td>${km2(v.high_km2)}${same ? "" : pct(v.high_km2, p.now.high_km2)}</td><td>${km2(v.low_km2)}${same ? "" : pct(v.low_km2, p.now.low_km2)}</td><td>${v.ground_pct == null ? "—" : num(v.ground_pct, 1) + " %"}</td></tr>`;
    const here = !p.away_km;
    const turns = p.directions.map((d) => `${(d.to_deg - d.from_deg + 360) % 360 === 0 ? "all round" : `${d.from_deg}-${d.to_deg % 360 || 360}° (${d.toward})`} ${d.km > 0 ? "+" : "−"}${away(Math.abs(d.km))}`).join(", ");
    el.innerHTML = `${heardWords(p)}<p style="margin:8px 0" id="r3-verdict2">${esc(units.words(p.verdict))}${turns ? ` Airliners: ${esc(turns)}.` : ""}</p>
      <div style="overflow:auto"><table><tr style="overflow-wrap:normal"><th>Antenna at</th>${p.heard ? `<th>Aircraft heard <span class="muted">of those that flew here</span></th>` : ""}<th>Airliners, ${units.miles ? tall(p.high_m) : away(p.high_m / 1000, 1)} up <br><span class="muted">${areaUnit}</span></th><th>Low aircraft, ${tall(p.low_m)} <br><span class="muted">${areaUnit}</span></th><th>Ground in sight <br><span class="muted">within ${away(p.radius_km)}</span></th></tr>
      ${here ? "" : row(p.now, `${num(p.now.height_m)} m here, as now`, false, true)}${p.ladder.map((v) => row(v, `${num(v.height_m, v.height_m % 1 ? 1 : 0)} m${here ? (v.height_m === p.now.height_m ? ", as now" : "") : " there"}`, v.height_m === p.then.height_m, here && v.height_m === p.now.height_m)).join("")}</table></div>${p.heard ? heardParts(p) : ""}
      <p class="muted" style="margin:6px 0">${p.share_pct < 100 ? `Counted with the ${p.share_pct} % of the possible range this antenna reaches. ` : ""}Terrain only, in cells of ${tall(30)}: walls, trees and roofs beside the antenna are not in it, and a longer cable costs signal.${p.terrain_note ? " " + esc(units.words(p.terrain_note)) : ""} <button type="button" class="link" id="r3-unplan">Clear</button></p>`;
  }
  async function tryPlan() {
    const text = $("r3-at").value.trim(), here = !text || /^here$/i.test(text), spot = here ? null : window.sdrboxPlace.parse(text), out = $("r3-planned");
    if (!here && !spot) { out.innerHTML = `<div class="err">Not a place: type coordinates (46.51, 7.02), a locator (JN36) or a map link, or leave it empty.</div>`; return; }
    const q = new URLSearchParams({height: $("r3-h").value});
    if (spot) { q.set("lat", spot[0]); q.set("lon", spot[1]); }
    const done = sdrbox.running($("r3-go"), "Reading the terrain");
    try {
      const r = await api(`/api/reception/plan?${q}`);
      if (r.ok) { plan = await r.json(); planBox(); } else { plan = null; out.innerHTML = `<div class="err">${esc(window.SDRBOX_REPLAY ? "This recorded demo has one comparison only: 15 m, here." : await detail(r))}</div>`; }
      compassChart(); show(); draw(true);
    } catch (e) { fail(e); } finally { done(); }
  }
  $("r3-try").addEventListener("submit", (e) => { e.preventDefault(); tryPlan(); });
  $("r3-planned").addEventListener("click", (e) => { if (e.target.id === "r3-unplan") { plan = null; planBox(); show(); draw(true); } });
  // The hills nearby with the widest view: a table, and numbers in the picture.
  function spotsBox() {
    const s = spots;
    if (!s) { $("r3-spots").innerHTML = ""; return; }
    const gain = (v) => (v >= 200 ? `${num(1 + v / 100)} times` : `${v >= 0 ? "+" : "−"}${num(Math.abs(v))} %`);
    $("r3-spots").innerHTML = `<p style="margin:8px 0">The widest views within ${away(s.within_km, s.within_km % 1 ? 1 : 0)} with the antenna ${num(s.height_m, s.height_m % 1 ? 1 : 0)} m up, against ${num(s.now.height_m, s.now.height_m % 1 ? 1 : 0)} m here. Best for low aircraft first; click a place to compare it.</p>
      <div style="overflow:auto"><table style="white-space:nowrap"><tr style="white-space:normal;overflow-wrap:normal"><th></th><th>Place</th><th>Ground ${units.short.name}</th>${s.heard_pct == null ? "" : "<th>Aircraft heard</th>"}<th>Airliners</th><th>Low aircraft</th><th>Ground in sight</th></tr>
      ${s.spots.map((p, i) => `<tr><td><b>${i + 1}</b></td><td><button type="button" class="link" data-spot="${i}" title="Compare it with the antenna as it stands">${away(p.km, 1)} ${compass(p.azimuth)}</button></td><td>${num(p.ground_m / shortM)}</td>${s.heard_pct == null ? "" : `<td>${often2(p)}</td>`}<td>${gain(p.high_pct)}</td><td>${gain(p.low_pct)}</td><td>${p.ground_pct == null ? "—" : num(p.ground_pct, 1) + " %"}</td></tr>`).join("")}</table></div>
      <p class="muted" style="margin:6px 0">${s.heard_pct == null ? "" : `Aircraft heard: of those that flew around here, with the weak sides the antenna has now, and with nothing beside it. As it stands: ${num(s.heard_pct)} %. `}Only the terrain is known, not roads, trees, masts or who owns the land.${s.terrain_note ? " " + esc(units.words(s.terrain_note)) : ""} <button type="button" class="link" id="r3-nospots">Clear</button></p>`;
  }
  $("r3-find").addEventListener("click", async () => {
    if (!$("r3-h").reportValidity()) return;
    const done = sdrbox.running($("r3-find"), "Searching the hills");
    try {
      const r = await api(`/api/reception/spots?${new URLSearchParams({height: $("r3-h").value, within: $("r3-within").value})}`);
      spots = r.ok ? await r.json() : null; spotsBox();
      if (!r.ok) $("r3-spots").innerHTML = `<div class="err">${esc(window.SDRBOX_REPLAY ? "This recorded demo has one search only: 15 m, within " + away(5) + "." : await detail(r))}</div>`;
      else {  // the pins are close together: go near
        look("space"); inside = false; heights(Math.min(4, fitting()));
        Object.assign(cam.space, {x: 0, y: 0, pitch: 38, zoom: Math.max(1, R / Math.max(8, 2.5 * spots.within_km))});
      }
      draw(true);
    } catch (e) { fail(e); } finally { done(); }
  });
  $("r3-spots").addEventListener("click", (e) => {
    if (e.target.id === "r3-nospots") { spots = null; spotsBox(); draw(); }
    const p = spots && spots.spots[e.target.dataset.spot];
    if (!p) return;
    $("r3-at").value = `${p.lat.toFixed(5)}, ${p.lon.toFixed(5)}`; $("r3-h").value = spots.height_m;
    tryPlan();
  });
  function pickMode(on) {
    picking = on;
    $("r3-pick").setAttribute("aria-pressed", on); $("r3-pick").classList.toggle("primary", on);
    $("r3-pick").textContent = on ? "Click a place in the 3D view" : "Pick in the view";
    cv.style.cursor = on ? "crosshair" : "grab";
  }
  $("r3-pick").addEventListener("click", () => { if (!picking) look("space"); pickMode(!picking); if (picking) $("r3-stage").scrollIntoView({block: "nearest"}); });
  // The place on the land under the pointer: along the line of view until it
  // goes under the ground, so a slope hides what lies behind it.
  function landAt(e) {
    if (!eyeAt || view !== "space") return null;
    const r = cv.getBoundingClientRect(), x = 2 * (e.clientX - r.left) / r.width - 1, y = 1 - 2 * (e.clientY - r.top) / r.height, {from, right, fwd, up} = eyeAt;
    const way = [0, 1, 2].map((i) => fwd[i] + right[i] * x * eyeAt.x + up[i] * y * eyeAt.y), most = Math.min(300, 1.05 * Math.max(R, rim()));
    const over = (t) => {  // how high the line is over the ground there
      const a = from[0] + t * way[0], b = from[1] + t * way[1], km = Math.hypot(a, b);
      return [from[2] + t * way[2] - stretch * zOf((Math.atan2(a, b) / RAD + 360) % 360, km), km, a, b];
    };
    const end = eyeAt.dist + 2 * R + 600;
    let last = inside ? 0.05 : 0.02 * eyeAt.dist, t = last;
    for (let i = 0; i < 4000 && t < end; i++) {
      const [high, km] = over(t);
      if (high <= 0) {
        for (let a = last, b = t, k = 0; k < 24; k++) { t = (a + b) / 2; if (over(t)[0] > 0) a = t; else b = t; }
        const [, d, p, q] = over(t);
        return d <= most ? [d, (Math.atan2(p, q) / RAD + 360) % 360] : null;
      }
      last = t;
      t += Math.max(0.02, 0.002 * t, 0.3 * Math.min(high, Math.max(1, km * 0.2)));
    }
    return null;
  }
  function pickPlace(e) {
    const p = landAt(e);
    if (!p) return;
    pickMode(false);
    $("r3-at").value = dest(data.home, p[1], p[0]).map((v) => v.toFixed(5)).join(", ");
    tryPlan();
  }

  // ---- over time: two small charts under each other's time axis ----
  function trendBox() {
    const el = $("r3-trend"), rows = trend ? trend.blocks : [];
    if (rows.length < 3 || survey) { el.innerHTML = ""; return; }
    const from = rows[0].start, to = Math.max(...rows.map((r) => r.start + r.days * 86400)), W = Math.max(260, Math.min(440, el.clientWidth || 440)), H = 130, L = 44, B = 20, top = 8;
    const X = (t) => L + (W - L - 6) * (t - from) / (to - from), day = (t) => new Date(t * 1000).toLocaleDateString(undefined, {day: "numeric", month: "short"});
    const changes = trend.setups.slice(1).map((s) => `<line x1="${X(s.started)}" x2="${X(s.started)}" y1="${top}" y2="${H - B}" stroke="${T.text}" stroke-dasharray="3 3"><title>${esc(s.label)}</title></line>`).join("");
    const chart = (title, unit, tick, get, lo, hi, text) => {
      const Y = (v) => top + (H - B - top) * (1 - (v - lo) / (hi - lo)), some = rows.filter((r) => get(r) != null);
      if (some.length < 3) return "";
      const mid = (r) => X(r.start + r.days * 43200);
      let line = "";
      some.forEach((r, i) => { line += `${i && some[i - 1].setup === r.setup ? "L" : "M"}${mid(r).toFixed(1)} ${Y(get(r)).toFixed(1)}`; });
      return `<figure style="margin:0;flex:0 1 ${W}px"><figcaption class="small"><b>${title}</b> <span class="muted">${unit}</span></figcaption><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${title} over time: ${text(some[0])} on ${day(some[0].start)}, ${text(some.at(-1))} on ${day(some.at(-1).start)}" style="width:100%;height:auto;font-size:11px;fill:${T.muted}">
        ${[lo, (lo + hi) / 2, hi].map((v) => `<line x1="${L}" x2="${W - 6}" y1="${Y(v)}" y2="${Y(v)}" stroke="${T.line}"/><text x="${L - 4}" y="${Y(v) + 3}" text-anchor="end">${num(v, Math.abs(hi - lo) < 4 ? 1 : 0)}${tick}</text>`).join("")}${changes}
        <path d="${line}" fill="none" stroke="${T.path.direct}" stroke-width="2"/>
        ${some.map((r) => `<circle cx="${mid(r).toFixed(1)}" cy="${Y(get(r)).toFixed(1)}" r="4" fill="${r.open ? T.card : T.path.direct}" stroke="${T.path.direct}" stroke-width="1.5"><title>${day(r.start)}${r.days > 1 ? `, ${r.days} days` : r.open ? ", still running" : ""}: ${text(r)}, ${num(r.receptions)} receptions</title></circle>`).join("")}
        <text x="${L}" y="${H - 5}">${day(from)}</text><text x="${W - 6}" y="${H - 5}" text-anchor="end">${day(to - 1)}</text></svg></figure>`;
    };
    const deepest = Math.max(3, ...rows.map((r) => Math.abs(r.level_db ?? 0))), widest = Math.max(1, ...rows.map((r) => areas(r.km2))), e = 10 ** Math.floor(Math.log10(widest)), roof = [1, 2, 4, 5, 10].map((m) => m * e).find((v) => v >= widest);
    const text = chart("Level", "against the usual one", " dB", (r) => r.level_db, -Math.ceil(deepest), Math.ceil(deepest), (r) => `${signed(r.level_db)} dB`) + chart("Area heard", areaUnit, "", (r) => areas(r.km2), 0, roof, (r) => `${num(areas(r.km2) * 1000)} ${farName}²`);
    el.innerHTML = `<h3>Over time <span class="sub">${esc(KIND[trend.judged.kind][0].toLowerCase())} on ${esc(trend.judged.device)}, per day, older ones per week and per four weeks${trend.setups.length > 1 ? " · dashed: the antenna was changed" : ""}</span></h3>
      ${trend.warning ? `<div class="note small warn" id="r3-worse">Since ${day(trend.warning.since)}: ${esc(units.words(trend.warning.text))}</div>` : ""}<div style="display:flex;flex-wrap:wrap;gap:8px 18px">${text}</div>`;
  }
  // ---- what is missed, and why ----
  const words = {num, away, whole: (km) => num(km / farKm)};
  function missedBox() {
    const el = $("r3-missed"), m = shape && shape.missed;
    if (!shape || !shape.judged || shape.judged.kind !== "adsb" || !shape.watched || survey) { el.innerHTML = ""; return; }
    const head = `<h3>What is missed, and why <span class="sub">aircraft that were there and not heard</span></h3>`;
    if (!m) {
      el.innerHTML = `${head}<div class="empty">${num(shape.watched ? shape.watched.minutes : 0)} minutes of aircraft followed so far. From ${num(shape.watched ? shape.watched.enough : 0)} minutes and ten aircraft on, this shows how many are heard at every distance, and why the others are not.</div>`;
      return;
    }
    const all = m.there, gone = all - m.heard, pct = (v, of) => (v && v / of < 0.01 ? "< 1" : num(100 * v / of)) + " %";
    // The four directions side by side where the weak side of the antenna costs most.
    const weak = m.directions.map((_, i) => [0, 1, 2, 3].reduce((a, k) => a + m.directions[(i + k) % 36].weak, 0)), side = weak.indexOf(Math.max(...weak));
    const toward = m.reasons.weak > 0.03 * gone && weak[side] ? ` Most of them ${side * 10}-${(side * 10 + 40) % 360 || 360}° (${compass(side * 10 + 20)}).` : "";
    const rows = Object.keys(SHAPE.REASONS).filter((k) => m.reasons[k]).sort((a, b) => m.reasons[b] - m.reasons[a]);
    const more = m.more.map((q) => `<tr><td style="white-space:nowrap">${q.db} dB more</td><td>${away(q.half.km)}</td><td>${num(areas(q.half.km2), 0)}</td><td>${pct(m.heard + q.minutes, all)}</td></tr>`).join("");
    el.innerHTML = `${head}<p class="small" style="margin:4px 0" id="r3-missed-words"><b>${pct(m.heard, all)}</b> of ${num(all)} aircraft minutes were heard, from ${m.aircraft >= 250 ? "250 and more" : num(m.aircraft)} aircraft since ${new Date(m.from * 1000).toLocaleDateString()}. In half of the directions, half of the airliners are heard up to ${away(m.half.km)} or further.</p>
      ${SHAPE.shares(m, T, words, el.clientWidth || 560)}
      <div class="small" style="overflow:auto;max-width:620px"><table id="r3-reasons"><tr><th>${num(gone)} minutes missed</th><th style="text-align:right;white-space:nowrap">Share</th><th>What it means</th></tr>${rows.map((k) => `<tr><td style="white-space:nowrap">${SHAPE.swatch(k, T)}${SHAPE.REASONS[k][0]}</td><td style="text-align:right;white-space:nowrap">${pct(m.reasons[k], gone)}</td><td>${SHAPE.REASONS[k][1]}${k === "weak" ? toward : ""}</td></tr>`).join("")}</table></div>
      <h3>What more signal would bring <span class="sub">at the height of the airliners</span></h3>
      <div class="small" style="overflow:auto;max-width:620px"><table id="r3-more"><tr><th></th><th>Half are heard to</th><th>Area<br><span class="muted">${areaUnit}</span></th><th>Aircraft minutes heard</th></tr><tr><td>as now</td><td>${away(m.half.km)}</td><td>${num(areas(m.half.km2), 0)}</td><td>${pct(m.heard, all)}</td></tr>${more}</table>
      <p class="muted" style="margin:6px 0">Counted by this box alone, without any online service: an aircraft at cruise height that was heard a minute ago is still there. Aircraft that are never heard are not in it, so the true share is a little lower. 10 m of thin RG-58 cable lose 5 to 8 dB at 1090 MHz, 10 m of LMR-400 some 1.4 dB; an amplifier only makes up for what comes after it, so it belongs at the antenna.${m.more[1].stopped ? ` With 6 dB more, the terrain would end the reach in ${m.more[1].stopped} of the ${m.directions.length} directions.` : ""}</p></div>`;
  }
  // The antenna as its data sheet would show it, under the pattern.
  function patternBox() {
    const el = $("r3-pattern");
    if (view !== "dome" || !data || !data.sectors.length) { el.innerHTML = ""; return; }
    const {rows, edges} = pattern(), way = cut !== null ? cut * data.az_step + data.az_step / 2 : cam.dome.yaw;
    if (!rows.some((r) => r.some((v) => v != null))) { el.innerHTML = `<div class="empty">Too little heard to say.</div>`; return; }
    const p = SHAPE.patterns(rows, edges, way, T, compass), how = often() && $("r3-from").value === "often";
    el.innerHTML = `<h3>As a data sheet shows it <span class="sub">dB against the usual level of this antenna, ${how ? "from how often it hears" : "from the received level"}</span></h3>
      <div style="display:flex;flex-wrap:wrap;gap:8px 24px"><figure style="margin:0;flex:0 1 300px"><figcaption class="small"><b>From above</b> <span class="muted">up to 8° over the horizon</span></figcaption>${p.above}</figure><figure style="margin:0;flex:0 1 300px"><figcaption class="small"><b>From the side</b> <span class="muted">toward ${Math.round(way)}° and ${Math.round(way + 180) % 360}°, turn the view to change it</span></figcaption>${p.beside}</figure></div>`;
  }
  async function loadShape(q) {
    if (survey || !data || !data.judged) { shape = null; miss = []; tell("shape"); return; }
    const r = await api(`/api/reception/space?${q}`);
    const got = r.ok ? await r.json() : null;
    if (asked !== q) return;
    if (!got) { shape = null; miss = []; tell("shape"); show(); draw(true); return; }
    shape = {...got, id: q + Date.now()};
    placeMissed(); tell("shape"); show(); draw(true);
    if (cut !== null && !chosen && !picked) cutCard();
  }
  function placeMissed() {
    const m = shape && shape.missed, f = m ? Object.fromEntries(m.fields.map((n, i) => [n, i])) : {};
    miss = !m ? [] : m.points.map((r) => ({lat: r[f.lat], lon: r[f.lon], alt: r[f.alt_m], km: r[f.km], az: r[f.azimuth], el: r[f.elevation], n: r[f.missed], heard: r[f.heard], why: m.why[r[f.why]], ts: r[f.ts], kind: "adsb", device: shape.judged.device, path: "direct", lost: null, against: null,
      pos: at(r[f.azimuth], r[f.km], (r[f.alt_m] - eye()) / 1000 - drop(r[f.km]))}));
  }
  let trended = 0;
  async function loadTrend() {
    if (Date.now() - trended < 600000 && trend && trend.for === data.setups.length) return;
    trended = Date.now();
    const n = data.setups.length, r = await api("/api/reception/trend");
    trend = r.ok ? {...await r.json(), for: n} : null;
    trendBox();
  }

  // ---- what is received right now ----
  const inView = () => { const r = $("r3-stage").getBoundingClientRect(); return document.visibilityState === "visible" && r.bottom > 0 && r.top < innerHeight && r.width > 0; };
  const KEEP_S = 300;  // an aircraft stays this long after its last position (LIVE_S in reception.py)
  // Whole minutes since a live sender was heard; 0 within the first one.
  const minutes = (p) => Math.floor(Math.max(0, live.time - p.ts) / 60);
  const nameNow = (p) => (minutes(p) ? `${p.name}, ${minutes(p)} min ago` : p.name);
  let polling = null, heardAt = 0;
  async function loadLive() {
    if (!data || polling || !$("r3-live").checked || (live && !inView() && !document.fullscreenElement)) return;
    const request = new AbortController();
    polling = request;
    try {
      // The ways too at first, and after a time in which nobody looked or nothing was heard.
      const whole = !live || !live.list.length || Date.now() - heardAt > 60000;
      const r = await api(`/api/reception/live?trail=${whole ? 900 : 0}`, {signal: request.signal});
      if (!r.ok || request.signal.aborted) return;
      const got = await r.json();
      // The switch can change while a large trail is still being read.
      if (request.signal.aborted || !$("r3-live").checked) return;
      const old = new Map(live && got.time >= live.time ? live.list.map((p) => [p.id, p]) : []);
      heardAt = Date.now();
      const spot = ([az, km, alt, path]) => ({path, pos: at(az, km, (alt - eye()) / 1000 - drop(km))});
      const who = (p) => `${p.device}:${p.id.split(":").pop()}`, here = new Set(got.senders.map(who));  // on the ground or flying: one aircraft
      // Between two whole answers the box names only the aircraft of the last minute.
      const kept = whole ? [] : [...old.values()].filter((p) => ["adsb", "ground"].includes(p.kind) && got.time - p.ts <= KEEP_S && !here.has(who(p)));
      live = {time: got.time, receiving: got.receiving, last: got.last, list: got.senders.map((q) => {
        const p = {now: true, id: q.id, name: q.label || q.ident, lat: q.lat, lon: q.lon, alt: q.alt_m, km: q.km, az: q.azimuth, el: q.elevation, n: 1, kind: q.kind, device: q.device, path: q.path, against: q.against_db, lost: q.path === "direct" || q.against_db == null ? null : -q.against_db, ts: q.ts};
        Object.assign(p, spot([p.az, p.km, p.alt, p.path]));
        const before = old.get(p.id), last = before && before.trail.at(-1);
        p.trail = q.trail.length ? q.trail.map(spot) : before ? before.trail : [];
        if (!last || last.pos[0] !== p.pos[0] || last.pos[1] !== p.pos[1]) p.trail = [...p.trail, {path: p.path, pos: p.pos}].slice(-240);
        return p;
      }).concat(kept)};
      if (chosen && chosen.now) chosen = live.list.find((p) => p.id === chosen.id) || chosen;
      liveWords(); if (gl) points(); draw();
      if (cut !== null && !chosen) cutCard();
    } catch (e) {
      if (!request.signal.aborted) fail(e);
    } finally {
      if (polling === request) polling = null;
    }
  }
  function liveWords() {
    const n = {}, late = live ? live.list.filter(minutes).length : 0;
    for (const p of live ? live.list : []) if (!minutes(p)) n[p.path] = (n[p.path] || 0) + 1;
    const now = live ? live.list.length - late : 0;
    patch($("r3-now"), !live ? "" : !live.list.length ? nothing() :
      `Now ${num(now)}${now ? ": " : ""}${Object.keys(PATH_LABEL).filter((k) => n[k]).map((k) => `<span class="dot" style="background:${T.path[k]}"></span>${n[k]} ${PATH_LABEL[k]}`).join(", ")}${late ? ` · ${num(late)} heard shortly before (small rings, with the time since)` : ""}`);
  }
  // Why the picture shows nothing new.
  function nothing() {
    return "Nothing with a position in the last 5 minutes, so the picture stays as it was." +
      (live.receiving === false ? " No aircraft receiver is running: start its station on the Overview page." : "") +
      (live.last ? ` Last aircraft: ${sdrbox.when(live.last)}.` : "");
  }
  $("r3-live").addEventListener("change", () => {
    polling?.abort();
    polling = null;
    live = null; liveWords();
    if ($("r3-live").checked) { if (view !== "space") look("space"); loadLive(); } else { if (chosen && chosen.now) choosing(null); if (gl) points(); draw(); }
  });
  setInterval(loadLive, 5000);

  // ---- full screen, and the picture as a file ----
  if (!document.fullscreenEnabled) $("r3-full").hidden = true;
  $("r3-full").addEventListener("click", () => (document.fullscreenElement ? document.exitFullscreen() : $("r3-stage").requestFullscreen()).catch(() => {}));
  document.addEventListener("fullscreenchange", () => {
    const on = document.fullscreenElement === $("r3-stage");
    Object.assign($("r3-stage").style, {maxHeight: on ? "none" : "80vh", aspectRatio: on ? "auto" : "16/10", borderRadius: on ? "0" : "8px"});
    $("r3-full").title = on ? "Leave full screen" : "Full screen";
    if (on) cv.focus({preventScroll: true});
    draw();
  });
  // Words under it say what it shows; the position of the box is not in it.
  $("r3-save").addEventListener("click", () => {
    if (!gl || lost || !data) return;
    render3d();  // the drawing buffer holds the picture until the next frame
    const c = document.createElement("canvas"), k = px(), bar = 30 * k, g = c.getContext("2d");
    c.width = cv.width; c.height = cv.height + bar;
    g.fillStyle = T.bg; g.fillRect(0, 0, c.width, c.height);
    g.drawImage(cv, 0, 0); g.drawImage(over, 0, 0, cv.width, cv.height);
    g.font = `${12 * k}px system-ui, sans-serif`; g.textBaseline = "middle"; g.fillStyle = T.text;
    const credit = $("r3-attrib").textContent;
    g.fillText(`sdrbox · ${view === "dome" ? "antenna pattern" : "3D reception map"} · ${DAYS.find(([d]) => d === data.days)?.[1] ?? ""}${data.demo ? " · demo" : ""}${credit ? " · " + credit : ""}`, 10 * k, cv.height + bar / 2, c.width - 20 * k);
    c.toBlob((blob) => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob); a.download = `reception-3d-${new Date().toISOString().slice(0, 10)}.png`;
      a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    }, "image/png");
  });

  function pathsBox() {
    const sums = {direct: 0, edge: 0, beyond: 0, unknown: 0};
    for (const s of data.sources) for (const k in sums) sums[k] += s.paths[k];
    const all = Object.values(sums).reduce((a, b) => a + b, 0);
    if (!all) return `<div class="empty">No receptions in this period.</div>`;
    const share = (v) => (v && v / all < 0.001 ? "< 0.1" : (100 * v / all).toFixed(1));
    const row = (k) => (sums[k] ? `<tr><td><span class="dot" style="background:${T.path[k]}"></span>${PATH_LABEL[k]}</td><td style="text-align:right">${num(sums[k])}</td><td style="text-align:right">${share(sums[k])} %</td></tr>` : "");
    return `<table>${["direct", "edge", "beyond", "unknown"].map(row).join("")}</table>
      ${data.points.strong ? `<p style="margin:6px 0">${num(data.points.strong)} of those beyond the terrain were at least 10 dB stronger than bending over one ridge allows: reflected off a slope or a building, or carried by a layer of warm air. One receiver cannot tell which. <button class="link" id="r3-best">Show the clearest one</button></p>` : ""}
      ${data.collecting.air ? `<p class="muted" style="margin:6px 0">Aircraft report heights by air pressure, today ${tall(Math.abs(data.collecting.air.at_10km_m))} too ${data.collecting.air.at_10km_m > 0 ? "low" : "high"} at cruise height. Corrected here from ${num(data.collecting.air.samples)} positions that carried a GPS height too.</p>` : ""}
      ${data.terrain ? "" : `<p class="muted" style="margin:6px 0">Without terrain tiles only the smooth Earth counts as an obstacle.</p>`}`;
  }
  function table() {
    if (!data.sectors.length) return `<tr><td class="empty">Nothing received here yet.</td></tr>`;
    const col = data.change;
    return `<tr><th>Direction</th><th>Receptions</th><th>Senders</th><th>Reach</th><th>Direct reach</th><th>Even antenna</th><th>Terrain allows</th><th>Terrain rises to</th><th>Level</th>${col ? "<th>Against the setup before</th>" : ""}<th>What limits it</th></tr>` + data.sectors.map((s, i) =>
      `<tr><td><button type="button" class="link" data-cut="${i}" title="Cut the land open that way">${s.from_deg}-${s.to_deg}° ${compass(s.from_deg + 5)}</button></td><td>${num(s.n)}</td><td>${s.targets >= 250 ? "250+" : s.targets}</td><td>${away(s.reach_km)}</td><td>${away(s.direct_km)}</td><td>${away(s.ideal_km)}</td><td>${away(s.possible_km)}</td><td>${s.skyline_deg.toFixed(1)}°</td><td>${s.level_db == null ? "—" : (s.level_db > 0 ? "+" : "") + s.level_db + " dB"}</td>${col ? `<td>${col.by_sector_km[i] == null ? "—" : (col.by_sector_km[i] > 0 ? "+" : "") + away(col.by_sector_km[i])}</td>` : ""}<td><span class="dot" style="background:${T.limit[s.limit]}"></span>${LIMIT[s.limit]}</td></tr>`).join("");
  }
  function legend() {
    if (view === "dome") {
      const bar = [-12, -6, 0, 6, 12].map((d) => `<span style="display:inline-block;width:18px;height:10px;background:rgb(${tint(d).map((v) => Math.round(v * 255)).join(",")})"></span>`).join("");
      return `<span>weaker than usual ${bar} stronger (±12 dB)</span><span>wire sphere: an even antenna · holes: too little heard to say</span>${data.terrain ? `<span><span class="dot" style="background:${T.high}"></span>terrain</span>` : ""}` +
        (shape && shape.sats.length ? `<span>arcs: satellites of recorded passes (${[...new Set(shape.sats.map((p) => num(p.freq / 1e6)))].slice(0, 3).join(", ")} MHz), solid while heard, dashed while not</span>` : "") + (data.sky ? `<span><span class="dot" style="background:${T.strong}"></span>GPS satellite heard</span><span><span class="dot" style="background:${T.weak}"></span>GPS satellite missed</span>` : `<span class="muted">GPS satellites appear here after a sky check in the GPS panel</span>`);
    }
    const n = {};
    for (const p of pts) n[p.path] = (n[p.path] || 0) + 1;
    const by = $("r3-colour").value, byKind = by === "kind", what = mode();
    const colours = what === "height" ? "" : `<span style="flex-basis:100%;height:0"></span><span>Land:</span>` + ({
      low: [...T.bands.map((c, k) => [c, k < 3 ? `up to ${tall(LOWS[k])}` : `higher`]).map(([, w], k) => [T.bands[3 - k], w])],
      seen: [[T.lit, `ground in sight${plan ? " " + esc(plannedName()) : ""}`], [T.half, `in sight from ${tall(300)} above it`], [T.shade, "hidden"]],
      ways: [...LAND.WAYS.map((k) => [T.way[k], wayWords[k]]), [T.shut, "too weak"]],
      bands: [...T.bands.map((c, k) => [c, `${k + 1} band${k ? "s" : ""}`]), [T.shut, "none"]],
      echo: [[T.echo[0], "strong echoes (under 35 dB lost)"], [T.echo[1], "35 to 50 dB"], [T.echo[2], "50 to 70 dB"], [T.shut, "none"], [T.ideal, "slopes that reflect most"]],
    })[what].map(([c, words]) => `<span>${swatch(c)}${words}</span>`).join("") + (what === "ways" ? `<span class="muted">pale: under ${LAND.OPEN_DB} dB to spare</span>` : what === "low" ? `<span class="muted">the lowest aircraft heard over a place, above its ground</span>` : what === "bands" ? `<span class="muted">of ${amateur.map((b) => b[1]).join(", ")}</span>` : what === "echo" ? `<span class="muted">plain: in direct sight</span>` : "");
    const scale = by !== "level" ? "" : `<span>weaker than usual ${[-12, -6, 0, 6, 12].map((d) => `<span style="display:inline-block;width:18px;height:10px;background:${hex(tint(d))}"></span>`).join("")} stronger (±12 dB, at the same distance)</span><span><span class="dot" style="background:${T.path.unknown}"></span>no level</span>`;
    return Object.keys(PATH_LABEL).filter((k) => n[k] && ($("r3-points").checked || $("r3-live").checked)).map((k) => `<label><input type="checkbox" data-path="${k}" ${hidden.has(k) ? "" : "checked"}>${by !== "path" ? "" : `<span class="dot" style="background:${T.path[k]}"></span>`}${PATH_LABEL[k]}</label>`).join("") +
      (byKind ? data.points.kinds.map((k) => `<span><span class="dot" style="background:${KIND[k][1]}"></span>${KIND[k][0]}</span>`).join("") : "") +
      scale + (plan ? `<span><span class="dot" style="background:${T.plan}"></span>${plan.heard ? `dashed: half of the airliners heard ${esc(plannedName())}` : `reach ${esc(plannedName())}`}</span>` : "") +
      ($("r3-miss").checked ? `<span style="flex-basis:100%;height:0"></span><span>Not heard:</span>` + Object.keys(SHAPE.REASONS).filter((k) => miss.some((p) => p.why === k)).map((k) => `<label><input type="checkbox" data-why="${k}" ${hiddenWhy.has(k) ? "" : "checked"}>${ring(T.why[k])}${SHAPE.REASONS[k][0]}</label>`).join("") : "") +
      ($("r3-bands").checked && shape ? shape.outlines.map((o) => `<span>${swatch(KIND[o.kind][1])}${KIND[o.kind][0]} on ${esc(o.device)}</span>`).join("") : "") + keys.map((f) => f() || "").join("") +
      ($("r3-cone").checked && !away3d.has("skin") && data.sectors.length ? `<span class="muted">${bodyWords()} · dashed: an even antenna</span>` : "") + colours;
  }

  function bodyWords() {
    const sure = shape && shape.missed && !survey ? $("r3-shape").value : "far", ever = "as far as aircraft were ever heard, by what limits it";
    return {far: "shaded: space really covered, by what limits it", half: "shaded: half of the aircraft are heard here", most: "shaded: 9 of 10 aircraft are heard here", nest: `outer shell: ${ever} · middle one: half are heard · inner one: 9 of 10`}[sure];
  }

  // ---- how much of the land is open, in numbers ----
  const RINGS = [0, 10, 25, 50, 100, 200];  // km or miles, as the reader has them
  function openBox() {
    const el = $("r3-open"), what = mode();
    if (view !== "space" || !land || !["ways", "bands"].includes(what)) { el.innerHTML = ""; return; }
    const mhz = Number($("r3-band").value), bands = LAND.BANDS.filter((b) => b[2] || b[0] === mhz), edges = RINGS.map((v) => v * farKm).filter((v) => v < land.km).concat(land.km);
    const open = bands.map(() => new Float64Array(edges.length)), all = new Float64Array(edges.length), ways = {}, allowed = bands.map(([f]) => budgetOf(f));
    for (let k = 1; k < land.rings; k++) {
      const km = land.ring(k), area = km * (land.ring(Math.min(land.rings - 1, k + 1)) - land.ring(k - 1)), g = Math.max(1, edges.findIndex((v) => km <= v + 1e-6));
      for (let a = 0; a < land.turns; a++) {
        const i = a * land.rings + k;
        all[g] += area;
        bands.forEach(([f], b) => {
          const q = LAND.link(land, i, f, allowed[b]);
          if (q.margin < LAND.OPEN_DB) return;
          open[b][g] += area;
          if (f === mhz) ways[q.way] = (ways[q.way] || 0) + area;
        });
      }
    }
    const total = all.reduce((a, b) => a + b, 0), pct = (v) => (v > 0 && v < 0.01 ? "< 1" : num(100 * v)) + " %", now = bands.findIndex(([f]) => f === mhz), reached = open[now].reduce((a, b) => a + b, 0);
    const from = `from ${esc(LAND.STATIONS[$("r3-station").value][0])}`, sent = LAND.MODES[$("r3-mode").value][0], sum = (o) => pct(o.reduce((a, b) => a + b, 0) / total);
    const how = LAND.WAYS.filter((k) => ways[k]).map((k) => `${pct(ways[k] / total)} ${{direct: "directly", bent: "bent over the terrain", reflected: "reflected", scattered: "scattered"}[k]}`).join(", ");
    el.innerHTML = `<p style="margin:6px 0" id="r3-open-words">${what === "bands" ? `${sent} ${from} should reach this antenna from this much of the land within ${away(land.km)}: ${amateur.map(([f, name]) => `${name} ${sum(open[bands.findIndex((b) => b[0] === f)])}`).join(", ")}.` : `${esc(bands[now][1])}, ${sent}, ${from}: should reach this antenna from ${pct(reached / total)} of the land within ${away(land.km)}${how ? ` (${how})` : ""}.`}</p>
      <details${wasOpen ? " open" : ""} id="r3-open-table"><summary>Open land by distance and band</summary><div style="overflow:auto"><table style="width:auto;white-space:nowrap"><tr><th>Distance</th>${bands.map(([, name]) => `<th style="text-align:right">${esc(name)}</th>`).join("")}</tr>${edges.slice(1).map((v, g) => `<tr><td>${num(edges[g] / farKm)} to ${num(v / farKm)} ${farName}</td>${open.map((o) => `<td style="text-align:right">${pct(o[g + 1] / all[g + 1])}</td>`).join("")}</tr>`).join("")}</table></div>
      <p class="muted" style="margin:4px 0">Estimated from the shape of the land in normal air, with an antenna of ${LAND.HERE_DBI} dBi here and the noise of a residential area. Trees, houses, reflections from aircraft and warm layers of air are not in it.</p></details>`;
  }
  let wasOpen = false;
  $("r3-open").addEventListener("toggle", (e) => { if (e.target.id === "r3-open-table") wasOpen = e.target.open; }, true);

  // ---- the wide terrain and its tiles ----
  let landAsked = "", tiles = null, fetching = false;
  const landKey = () => (data && relief() && !survey ? [data.home.lat, data.home.lon, data.antenna_m, LAND.STATIONS[$("r3-station").value][3], site.ground_m, site.sight_km].join() : "");
  async function loadLand() {
    const key = landKey();
    if (!key) { if (land) { land = null; stepAside(); unpack(); draw(true); } landAsked = ""; return; }
    if (key === landAsked) return;
    landAsked = key;
    // Another antenna height, here or there: the land itself stays as it is.
    const place = [data.home.lat, data.home.lon, site.ground_m, site.sight_km].join(), old = land && land.place === place ? land : null, up = LAND.STATIONS[$("r3-station").value][3];
    groundBox("Reading the terrain around the antenna…");
    let note = "";
    try {
      const r = await api(`/api/reception/land?${new URLSearchParams({height: Math.max(0.5, Math.min(200, data.antenna_m)), other: up, ...(old ? {relief: false} : {})})}`);
      if (landAsked !== key) return;
      if (r.ok) {
        const got = await r.json();
        if (landAsked !== key) return;
        land = Object.assign(LAND.unpack(got, old && old.heights), {id: key, place});
      } else { note = window.SDRBOX_REPLAY ? "" : await detail(r); land = null; }
    } catch { note = "The box did not answer."; landAsked = ""; }
    stepAside();  // a colour chosen before the land was there counts from now on
    unpack(); show(); draw(true); groundBox(note); openBox();
  }
  // What terrain there is, and the one click that gets more.
  function groundBox(note = "") {
    const el = $("r3-ground"), far = site && site.sight_km > 50;
    if (view !== "space" || !data || survey) { el.innerHTML = ""; return; }
    const want = tiles && tiles.missing && !fetching ? tiles : null, mb = want ? want.missing * want.tile_mb : 0;
    const words = note || (data.terrain ? `Terrain ${away(far ? site.sight_km : 50)} around the antenna.` : "");
    const why = !data.terrain ? "Get the terrain around the antenna" : far ? `Get the ${want ? want.missing : 0} missing tiles` : `Get the terrain to ${away(200)}`;
    el.innerHTML = `${esc(words)} ${want && !(far && tiles.tried) ? `<button class="small${far ? "" : " primary"}" id="r3-get">${why}</button> <span class="muted">${want.missing} tiles, up to ${num(mb)} MB, from the public Copernicus store on AWS. It learns which squares of one degree you ask for. Open sea has no tiles.</span>` : ""}`;
  }
  const tileQuery = (km) => `/api/rfmap/terrain?${new URLSearchParams({lat: data.home.lat, lon: data.home.lon, radius: `${km}k`})}`;
  async function checkTiles() {
    if (window.SDRBOX_REPLAY || !data || data.demo || survey || tiles) return;
    tiles = {missing: 0};
    try {
      const r = await api(tileQuery(data.terrain ? 200 : 50));
      if (r.ok) { tiles = {...await r.json(), step: data.terrain ? 200 : 50}; groundBox(); }
    } catch { tiles = null; }
  }
  $("r3-ground").addEventListener("click", async (e) => {
    if (e.target.id !== "r3-get" || fetching) return;
    fetching = true;
    const problems = [];
    try {
      for (const km of tiles.step === 50 ? [50, 200] : [200]) {
        for (let round = 0, left = Infinity; round < 6; round++) {  // the box stops a download after some minutes
          groundBox(`Downloading the terrain within ${away(km)}${round ? `, ${left} tiles to go` : ""}. This can take some minutes…`);
          const r = await api(tileQuery(km), {method: "POST"});
          if (!r.ok) { problems.push(await detail(r)); break; }
          const got = await r.json();
          tiles = {...got, step: km, tried: true};
          if (!got.missing || !got.downloaded || got.missing >= left) { problems.push(...got.errors.filter((t) => !t.includes("possibly ocean"))); break; }
          left = got.missing;
        }
      }
      groundBox("Reading the new terrain. The history is judged again with it…");
      const s = await api("/api/reception/site?fresh=true");
      if (s.ok) { site = await s.json(); landAsked = ""; if (land) land.place = ""; }
      await load();
    } catch (err) { problems.push(err.message); }
    fetching = false;
    groundBox(problems.slice(0, 2).join(" "));
    loadLand().catch(fail);
  });

  // The recorded demo has the land for the antenna height of the first station.
  if (window.SDRBOX_REPLAY) for (const o of $("r3-station").options) o.disabled = LAND.STATIONS[o.value][3] !== LAND.STATIONS.home[3];

  // ---- all of it ----
  function show() {
    const d = data, notes = [];
    if (!d) return;  // a choice made before the first answer shows with it
    if (d.demo) notes.push("Demo mode: made-up receptions in a made-up landscape. The antenna stood behind a chimney, was moved 6 days ago, and a metal roof is still in the way.");
    if (d.survey) notes.push(`Survey <b>${esc(d.survey.name)}</b>: only what it heard. <button class="link" id="r3-leave">Back to the long history</button>`);
    for (const f of d.collecting.faults || []) notes.push(`Not collected: ${esc(f)}`);
    if (d.collecting.note) notes.push(esc(units.words(d.collecting.note)));
    if (d.terrain_note) notes.push(`${esc(units.words(d.terrain_note))}${$("rm-terrain-tools") ? ' <a href="#rm-terrain-tools">Terrain tiles</a>' : ""}`);
    patch($("r3-notes"), notes.map((n) => `<div class="muted">${n}</div>`).join(""));
    const opts = (el, list, now) => patch($(el), list.map(([v, l]) => `<option value="${esc(String(v))}"${String(v) === String(now) ? " selected" : ""}>${esc(l)}</option>`).join(""));
    if (!asked.includes("kind=") && !asked.includes("device=")) {
      const kinds = [...new Set(d.sources.map((s) => s.kind))], devices = [...new Set(d.sources.map((s) => s.device))];
      opts("r3-kind", [["", "all"], ...kinds.map((k) => [k, KIND[k][0]])], $("r3-kind").value);
      opts("r3-device", [["", "all"], ...devices.map((x) => [x, x])], $("r3-device").value);
    }
    const day = (t) => (t ? new Date(t * 1000).toLocaleDateString() : "");
    opts("r3-setup", [...(survey ? [["survey", `Survey: ${survey.name}`]] : []), ...d.setups.slice().reverse().map((s, i) => [s.id, `${s.label}${i === 0 ? " (now)" : ""}${s.started ? ` · since ${day(s.started)}` : ""}`])], survey ? "survey" : d.setup ?? "");
    patch($("r3-state"), d.collecting.caught_up ? `${num(d.sources.reduce((a, s) => a + s.receptions, 0))} receptions` : "Reading the stored decodes…");
    patch($("r3-judged"), d.judged ? `${esc(KIND[d.judged.kind][0].toLowerCase())} on ${esc(d.judged.device)}, antenna ${num(d.antenna_m)} m up` : "");
    compassChart();
    patch($("r3-helper"), helperBox());
    patch($("r3-paths"), pathsBox());
    patch($("r3-table"), table());
    patch($("r3-legend"), legend());
    $("r3-near").hidden = view === "dome" || !d.terrain;
    for (const id of ["r3-stretch-box", "r3-colour-box", "r3-live-box", "r3-points-box", "r3-cone-box", "r3-land-box", "r3-map-box"]) $(id).hidden = view === "dome";
    const sure = shape && shape.missed && !survey;
    $("r3-shape").hidden = !sure; $("r3-miss-box").hidden = !sure || view === "dome"; $("r3-from-box").hidden = !sure || view !== "dome";
    $("r3-bands-box").hidden = view === "dome" || !shape || shape.outlines.length < 2 || !!survey;
    $("r3-level-box").hidden = !shape || !shape.far || !!survey;
    if (shape && shape.far) opts("r3-level", [["", "any height"], ...shape.heights.map((h, i) => [i, tall(h)])], $("r3-level").value);
    missedBox(); patternBox();
    if (!(basemap && basemap.enabled)) $("r3-map-box").hidden = true;
    if (!d.terrain) $("r3-land-box").hidden = true;
    $("r3-inside").hidden = $("r3-near").hidden;
    for (const o of $("r3-land").options) o.disabled = o.value === "low" ? !(shape && shape.low) || !!survey : !land && !["height", "seen"].includes(o.value);
    $("r3-link").hidden = view === "dome" || !["ways", "bands"].includes(mode());
    $("r3-band-box").hidden = mode() === "bands";
    openBox();
    $("r3-plan").hidden = !d.terrain || !!survey;
    $("r3-kml").hidden = !!survey || !!window.SDRBOX_REPLAY || !pts.length; $("r3-kml").href = `/api/reception/kml?${asked}`;
    patch($("r3-attrib"), view === "space" && basemap && basemap.enabled && $("r3-map").checked && basemap.attribution ? "Map " + basemap.attribution : "");
    $("r3-credit").hidden = view === "dome" || d.demo || !d.terrain;
    $("r3-space").setAttribute("aria-pressed", view === "space"); $("r3-dome").setAttribute("aria-pressed", view === "dome");
    for (const id of ["r3-space", "r3-dome"]) $(id).classList.toggle("primary", $(id).getAttribute("aria-pressed") === "true");
    $("r3-new").disabled = $("r3-restart").disabled = !!window.SDRBOX_REPLAY;
    tell("show");
  }
  function unpack() {
    const f = Object.fromEntries(data.points.fields.map((n, i) => [n, i])), order = {direct: 0, unknown: 1, edge: 2, beyond: 3}, paths = data.points.paths;
    pts = data.points.rows.map((r) => ({lat: r[f.lat], lon: r[f.lon], alt: r[f.alt_m], km: r[f.km], az: r[f.azimuth], el: r[f.elevation], n: r[f.n], kind: data.points.kinds[r[f.kind]], device: data.points.devices[r[f.device]], path: paths[r[f.path]], lost: r[f.lost_db], better: r[f.stronger_db], against: r[f.against_db], ts: r[f.ts],
      pos: at(r[f.azimuth], r[f.km], (r[f.alt_m] - eye()) / 1000 - drop(r[f.km]))})).sort((a, b) => order[a.path] - order[b.path]);
  }
  let loads = 0;
  async function load() {
    last = Date.now();
    const mine = ++loads, q = new URLSearchParams({days: $("r3-days").value});
    if ($("r3-kind").value) q.set("kind", $("r3-kind").value);
    if ($("r3-device").value) q.set("device", $("r3-device").value);
    if (survey) q.set("survey", survey.id);
    else if (data && $("r3-setup").value && Number($("r3-setup").value) !== data.setups.at(-1)?.id) q.set("setup", $("r3-setup").value);
    const r = await api(`/api/reception?${q}`);
    if (mine !== loads) return;
    if (!r.ok) {
      error(await detail(r));
      if (!data) parts(false);
      return;
    }
    const next = await r.json();
    if (mine !== loads || !next) return;
    if (!next.points) {
      data = null; parts(false); error("");
      patch($("r3-notes"), `<div class="muted">${esc(next.note)} <a href="#p-rf-map">RF map</a></div>`);
      return;
    }
    error(""); parts(true);
    const moved3 = !data || data.home.lat !== next.home.lat || data.home.lon !== next.home.lon;
    asked = q.toString(); data = next;
    unpack();
    if (chosen && !chosen.now) chosen = pts.find((p) => p.lat === chosen.lat && p.lon === chosen.lon && p.kind === chosen.kind && p.device === chosen.device) || null;
    if (moved3) { plan = spots = picked = tiles = null; planBox(); spotsBox(); }
    if (!chosen) { report = null; pointCard(); }
    show(); draw(true);
    if (moved3 || !site || (!site.terrain && data.terrain)) {
      const s = await api("/api/reception/site");
      if (s.ok) { site = await s.json(); unpack(); draw(true); }
    }
    loadShape(asked).catch(fail);
    for (const f of folds) f.stale();
    tell("load");
    loadLand().catch(fail); checkTiles(); groundBox();
    trendBox(); loadTrend().catch(() => {}); loadLive();
    if (basemap === null) {
      try { basemap = await (await api("/api/basemap")).json(); } catch { basemap = {enabled: false}; }
      show(); draw(true);
    }
  }
  function parts(on) { for (const id of ["r3-controls", "r3-body", "r3-every", "r3-manage"]) $(id).hidden = !on; }
  const fail = (e) => { if (e.message !== "login required") error("The box did not answer: " + e.message); };
  const reload = () => load().catch(fail);
  for (const id of ["r3-days", "r3-kind", "r3-device"]) $(id).addEventListener("change", reload);
  $("r3-setup").addEventListener("change", () => { if ($("r3-setup").value !== "survey") survey = null; reload(); });
  function look(v) { view = v; $("r3-tip").hidden = true; if (data) { show(); groundBox(); pointCard(); } draw(); }
  $("r3-space").addEventListener("click", () => look("space"));
  $("r3-dome").addEventListener("click", () => look("dome"));
  $("r3-stretch").addEventListener("input", () => { heights(Number($("r3-stretch").value)); draw(true); });
  $("r3-colour").addEventListener("change", () => { show(); if (gl) points(); draw(); });
  $("r3-cone").addEventListener("change", () => { show(); draw(); });
  $("r3-shape").addEventListener("change", () => { $("r3-cone").checked = true; show(); draw(true); });
  $("r3-bands").addEventListener("change", () => { show(); if (gl) others(); draw(); });
  $("r3-miss").addEventListener("change", () => { if (chosen && chosen.why) choosing(null); show(); if (gl) points(); draw(); if (cut !== null && !chosen) cutCard(); });
  $("r3-from").addEventListener("change", () => { show(); if (gl) dome(); draw(); });
  $("r3-map").addEventListener("change", () => { show(); draw(true); });
  $("r3-points").addEventListener("change", () => { show(); if (gl) points(); draw(); });
  // Colours on the land mean something else than those of the receptions, so
  // these step aside until asked for, and come back with the plain land.
  const washed = () => ["ways", "bands", "echo"].includes(mode());
  const landZoom = () => (land && land.km < 0.6 * R ? Math.min(8, 0.9 * R / land.km) : 1);
  let aside = null, wasWashed = false;
  function stepAside() {
    const now = washed();
    if (now && !wasWashed) {
      aside = ["r3-points", "r3-cone"].filter((id) => $(id).checked);
      for (const id of aside) $(id).checked = false;
      if (!inside && cam.space.zoom < 1.5) cam.space.zoom = landZoom();
    } else if (!now && wasWashed) for (const id of aside) $(id).checked = true;
    wasWashed = now;
  }
  $("r3-land").addEventListener("change", () => { stepAside(); show(); draw(true); });
  for (const id of ["r3-band", "r3-station", "r3-mode"]) $(id).addEventListener("change", () => {
    if (id === "r3-station") loadLand().catch(fail);
    show(); draw(true);
    if (!picked) return;
    if (picked.report && id === "r3-mode") pointCard(); else pickLand(picked.km, picked.az);
  });
  $("r3-legend").addEventListener("change", (e) => {
    const k = e.target.dataset.path, why = e.target.dataset.why;
    if (why) { if (e.target.checked) hiddenWhy.delete(why); else hiddenWhy.add(why); if (gl) points(); draw(); if (cut !== null && !chosen) cutCard(); }
    if (!k) return;
    if (e.target.checked) hidden.delete(k); else hidden.add(k);
    if (gl) points();
    draw();
  });
  box.addEventListener("click", (e) => {
    if (e.target.id === "r3-leave") { survey = null; $("r3-setup").value = ""; reload(); }
    if (e.target.id === "r3-best") {
      const p = pts.filter((q) => q.path === "beyond" && q.better != null).reduce((a, b) => (a && a.better >= b.better ? a : b), null);
      if (!p) return;
      inside = false; $("r3-points").checked = true; heights(fitting());
      Object.assign(cam.space, {x: 0, y: 0, yaw: (p.az + 40) % 360, pitch: 20, zoom: Math.max(1, Math.min(20, R / (1.5 * p.km)))});  // the ray from its side
      look("space"); choose(p); $("r3-stage").scrollIntoView({block: "nearest"});
    }
  });
  async function send(btn, url, json) {
    const done = sdrbox.running(btn, "Working");
    try {
      const r = await api(url, {method: "POST", json});
      if (!r.ok) { error(await detail(r)); return; }
      error(""); survey = null; $("r3-setup").value = "";
      await load();
    } catch (e) { fail(e); } finally { done(); }
  }
  $("r3-new").addEventListener("click", async () => { await send($("r3-new"), "/api/reception/setup", {label: $("r3-label").value}); $("r3-label").value = ""; });
  let sure = 0;
  $("r3-restart").addEventListener("click", () => {
    if (Date.now() - sure > 5000) { sure = Date.now(); $("r3-restart").textContent = "Click again to forget and read again"; setTimeout(() => { $("r3-restart").textContent = "Read the stored decodes again"; }, 5000); return; }
    sure = 0; $("r3-restart").textContent = "Read the stored decodes again";
    send($("r3-restart"), "/api/reception/restart", {});
  });
  // "Show in 3D" on a finished survey (survey.js).
  addEventListener("sdrbox-reception", (e) => {
    survey = e.detail; box.classList.remove("folded");
    box.scrollIntoView({block: "start"});
    reload();
  });

  // ---- parts in files of their own ----
  // Such a file is loaded before this one and leaves a function:
  //   (window.sdrboxReach ||= []).push((r3) => { .. });
  // It gets what the drawing here is made of, and hooks: on("load") when another
  // question was answered (period, radio, setup), on("shape") when the covered
  // space came, on("show") when the words and colours are written again,
  // on("build") to upload meshes, on("label", (put, g) => ..) to write on the
  // picture. A fold asks the box for its data when somebody opens it, not before.
  let taken = null;  // {who, stop} of the part that draws in the picture now
  const r3 = {
    $, esc, api, units, patch, detail, fail, num, away, tall, areas, areaUnit, sea, compass, signed, where, swatch, ring, halo, across,
    RAD, KR, KIND, PATH_LABEL, SHAPE, LAND, hex, rgb, mix, cam,
    at, drop, dest, eye, ground, zOf, sky, lid, ceiling, project, trace, px, upload, vert, quad, draw, choose, look, reload,
    get data() { return data; }, get site() { return site; }, get pts() { return pts; }, get shape() { return shape; }, get land() { return land; },
    get live() { return live; }, get view() { return view; }, get inside() { return inside; }, get survey() { return survey; },
    get T() { return T; }, get R() { return R; }, get stretch() { return stretch; }, get gl() { return gl; },
    // What the panel asks for at the moment, with more to it: days, kind, device, setup.
    query: (more = {}) => { const q = new URLSearchParams(asked); for (const [k, v] of Object.entries(more)) if (v == null) q.delete(k); else q.set(k, v); return q.toString(); },
    on: (what, f) => hooks[what].push(f),
    dots: (f) => dots.push(f),  // () => [{pos, tip: () => html, pick: () => ..}]
    key: (f) => keys.push(f),  // () => html for the legend
    // A mesh of its own, drawn before the layer named: upload(name, kind, rows) fills it.
    layer(name, {before = "live", hollow = false, ontop = false} = {}) {
      SCENES.space.splice(SCENES.space.indexOf(before), 0, name);
      if (hollow) HOLLOW.add(name);
      if (ontop) ONTOP.add(name);
    },
    body: (skin, lines, body, heights, tint, alpha) => SHAPE.body(tools(), skin, lines, body, heights, tint, alpha),
    // Hide layers of the panel while a part draws its own in their place.
    hide(names, on) { for (const n of names) if (on) away3d.add(n); else away3d.delete(n); if (data) show(); draw(); },
    // The receptions of the past step back, and do not answer the pointer.
    quiet(who, on) { if (on) quiet.add(who); else quiet.delete(who); if (gl && data) points(); draw(); },
    // One part at a time draws in the picture: who takes it sends the one before away.
    take(who, stop) { const old = taken; taken = {who, stop}; if (old && old.who !== who) old.stop(); },
    leave(who) { if (taken && taken.who === who) taken = null; },
    // A box right after another one of the panel.
    slot(id, after) { $(after).insertAdjacentHTML("afterend", `<div id="${id}"></div>`); return $(id); },
    // A row of controls under the picture.
    bar(id) { $("r3-bars").insertAdjacentHTML("beforeend", `<div class="row small" id="${id}" hidden style="flex-wrap:wrap;align-items:center;gap:10px;margin-top:6px"></div>`); return $(id); },
    // A chapter that opens under the panel. work(body) runs when it is opened, and
    // again when the panel asked another question while it was open.
    fold(id, title, hint, work) {
      $("r3-look").querySelector("ul").insertAdjacentHTML("beforeend", `<li style="margin:4px 0"><button type="button" class="link" data-chapter="${id}">${title}</button> <span class="muted">${hint}</span></li>`);
      $("r3-chapters").insertAdjacentHTML("beforeend", `<details style="margin-top:10px" id="${id}"><summary class="small">${title} <span class="muted">${hint}</span></summary><div id="${id}-body" class="small" style="margin-top:6px"></div></details>`);
      const el = $(id), body = $(`${id}-body`);
      let done = "";
      const run = async () => {
        if (!el.open || !data || done === asked + data.now) return;
        done = asked + data.now;
        try { await work(body); } catch (e) { done = ""; fail(e); }
      };
      el.addEventListener("toggle", run);
      const fold = {el, body, stale: run, again() { done = ""; return run(); }};
      folds.push(fold);
      return fold;
    },
  };
  for (const part of window.sdrboxReach || []) part(r3);
  $("r3-look").hidden = !folds.length;
  $("r3-look").addEventListener("click", (e) => {
    const id = e.target.dataset.chapter;
    if (id) { $(id).open = true; $(id).scrollIntoView({block: "start", behavior: "smooth"}); }
  });

  // Once, then every 2 min; every 5 s while the first decodes are being read.
  sdrbox.panels.push({ render() {
    const wait = !data ? 15000 : data.collecting.caught_up || data.collecting.note ? 120000 : 5000;
    if (Date.now() - last > wait) return load().catch(fail);
  } });
})();
