// RF map panel: estimated noise and quietness around the box (`sdrdsp rfmap`)
// for one frequency: pick a band or type a frequency, a layer and a radius.
// Hover a cell for every layer's value there; the numbered rings are the
// suggested quiet sites, triangles transmitters (filled: in this band), grey
// lines power lines and railways. The strip below shows the box's own spot
// across the bands. Estimates from open data: a measurement settles it.
// A real street map goes above the heatmap or below it, each with its own
// opacity: the tiles come from sdrbox (/api/basemap, cached on the box), so an
// offline box shows what it has cached, or the RF layer alone. The open data
// behind the heatmap (masts, power lines, land use) is got once per area from
// the panel ("Get open data for this area", kept on the box, works offline
// after) or imported from a file. "Pick a spot" turns the canvas into a plain
// map: drag to move, wheel or +/- to zoom, click a place, then map that spot
// (a site to survey) or save it as the box's position (`location:`).
// Measured points (a real survey): **Measure here** takes one noise reading
// with a free radio at the map's frequency, tagged with this device's
// position, a place clicked on the map, or the box's GPS fix / position;
// **Start walking** repeats it as the device moves. The heatmap is the open
// data estimate bent towards the readings (sdrdsp.rfmap.measured); the dots
// are the readings, coloured against the survey's median.
// "antenna survey" lays the last survey's direction ring over the map as
// wedges from the box: green heard well, orange short, red nothing.
(() => {
  const {esc, api, hz} = sdrbox;
  const versionHint = "This RF map needs matching sdrbox and sdrdsp versions. Update both packages together, restart the dashboard and reload this page.";
  const BANDS = [["3.6M", "80 m"], ["7.1M", "40 m"], ["14.2M", "20 m"], ["50.2M", "6 m"], ["98M", "FM broadcast"],
    ["125M", "Airband"], ["145M", "2 m"], ["223M", "1.25 m"], ["435M", "70 cm"], ["927M", "33 cm"], ["1296M", "23 cm"], ["1090M", "ADS-B"], ["1420.4M", "Hydrogen line"], ["2440M", "2.4 GHz"]];
  const LAYERS = {
    score: {label: "Quietness score (green = quiet)", unit: "", good: true},
    elevation_m: {label: "Terrain elevation", unit: "m", terrain: true},
    measured_db: {label: "Measured noise (dB against the survey's median)", unit: "dB", sparse: true},
    noise_db: {label: "Noise above thermal", unit: "dB"},
    manmade_db: {label: "Man-made noise (land use)", unit: "dB"},
    lines_db: {label: "Power lines and railways", unit: "dB"},
    inband_dbm: {label: "Strongest transmitter in band", unit: "dBm"},
    overload_dbm: {label: "Front-end overload (all strong signals)", unit: "dBm"},
    wifi_per_km2: {label: "WiFi networks per km²", unit: "/km²"},
    category: {label: "Environment (ITU-R P.372)", unit: "", discrete: true},
  };
  const CAT_COLOURS = ["#1a9850", "#a6d96a", "#fdae61", "#d73027"];
  const box = document.createElement("div");
  const sel = (id, label, opts) => `<select id="${id}" aria-label="${label}" style="flex:none">${opts}</select>`;
  box.innerHTML = `<h2>RF map <span class="sub">where it is noisy, where it is quiet</span></h2>
    <div class="card" id="rm-card">
      <div id="rm-workspace">
      <div id="rm-tools">
      <div class="row" style="margin:0 0 8px;flex-wrap:wrap">
        ${sel("rm-band", "Band", BANDS.map(([f, n]) => `<option value="${f}" ${f === "145M" ? "selected" : ""}>${n} (${f.replace("M", " MHz")})</option>`).join("") + `<option value="">Other…</option>`)}
        <input id="rm-freq" value="145M" aria-label="Frequency" size="8">
        ${sel("rm-radius", "Radius", ["2k", "5k", "10k", "15k", "25k", "40k"].map((r) => `<option value="${r}" ${r === "15k" ? "selected" : ""}>${r.replace("k", " km")} around</option>`).join(""))}
        ${sel("rm-cells", "Detail", [[41, "coarse"], [61, "normal"], [81, "fine"], [101, "finest"]].map(([c, n]) => `<option value="${c}" ${c === 61 ? "selected" : ""}>${n}</option>`).join(""))}
        <button class="primary" id="rm-go">Show</button>
        <button id="rm-cancel" hidden>Cancel</button>
      </div>
      <div class="row" style="margin:0 0 8px;flex-wrap:wrap;align-items:center">
        ${sel("rm-layer", "Layer", Object.entries(LAYERS).map(([k, l]) => `<option value="${k}">${l.label}</option>`).join(""))}
        <label class="small"><input type="checkbox" id="rm-overlay" checked> transmitters, lines, sites</label>
        <label class="small"><input type="checkbox" id="rm-points" checked> measured points</label>
        <label class="small" title="A made-up town, to try the panel without any data"><input type="checkbox" id="rm-demo"> made-up demo town</label>
        <label class="small" title="Model transmitter shadows using local elevation tiles"><input type="checkbox" id="rm-terrain"> terrain shadows <span class="muted">(slow)</span></label>
        <label class="small" title="Directions where the last antenna survey heard well (green), short (orange) or nothing (red), from the box outward"><input type="checkbox" id="rm-survey"> antenna survey</label>
      </div>
      <div class="row" id="rm-maprow" style="margin:0 0 8px;flex-wrap:wrap;align-items:center">
        ${sel("rm-map", "Real map", [["over", "Real map above the heatmap"], ["under", "Real map below the heatmap"], ["off", "No real map"]].map(([v, n]) => `<option value="${v}">${n}</option>`).join(""))}
        <button class="small" id="rm-swap" title="Put the real map on the other side of the heatmap">⇅ swap</button>
        <label class="small" style="display:flex;align-items:center;gap:6px">map
          <input type="range" id="rm-map-opacity" min="0" max="100" step="5" value="60" aria-label="Real map opacity" style="width:110px">
          <span id="rm-map-pct" style="min-width:34px">60 %</span></label>
        <label class="small" style="display:flex;align-items:center;gap:6px">heatmap
          <input type="range" id="rm-heat-opacity" min="0" max="100" step="5" value="100" aria-label="Heatmap opacity" style="width:110px">
          <span id="rm-heat-pct" style="min-width:34px">100 %</span></label>
        <button id="rm-locate" title="Pick a place on the map: map that spot (a site to survey) or save it as the box's position">Pick a spot…</button>
      </div>
      <div class="row" id="rm-pick" hidden style="margin:0 0 8px;flex-wrap:wrap;align-items:center;gap:6px">
        <span class="small">Drag to move the map, wheel or <button id="rm-zin" aria-label="Zoom in">+</button><button id="rm-zout" aria-label="Zoom out">−</button> to zoom, click a place.</span>
        <label class="small" id="rm-who-l" hidden>place <select id="rm-who" aria-label="Which station to place" style="flex:none"></select></label>
        <label class="small">lat <input id="rm-lat" size="9" inputmode="decimal" style="width:90px"></label>
        <label class="small">lon <input id="rm-lon" size="9" inputmode="decimal" style="width:90px"></label>
        <button id="rm-here" title="This device's position (the browser asks first; needs https or localhost)">Use this device's position</button>
        <button class="primary" id="rm-spot-go" title="Show the RF map around this spot; the box stays where it is">Map this spot</button>
        <button id="rm-save">Save as position</button>
        <button id="rm-pick-cancel">Cancel</button>
        <span class="err small" id="rm-pick-err" role="alert"></span>
      </div>
      <div class="muted small" id="rm-map-note" role="status"></div>
      <div id="rm-spot" class="note" hidden style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
        <span id="rm-spot-text"></span><button class="small" id="rm-spot-back">Back to the box</button>
      </div>
      <div id="rm-measure" class="small" style="margin:0 0 8px;display:flex;flex-wrap:wrap;gap:8px;align-items:center">
        <b>Survey</b>
        <select id="rm-m-radio" aria-label="Radio for the readings" style="flex:none"><option value="">radios…</option></select>
        <select id="rm-m-where" aria-label="Where the reading is from" style="flex:none">
          <option value="device">at this device's position</option>
          <option value="click">where I click on the map</option>
          <option value="box">at the box (GPS fix or its position)</option>
        </select>
        <button class="small" id="rm-m-refresh" title="Rescan USB and check the box position">Check radios</button>
        <button disabled class="primary small" id="rm-m-go" title="One noise reading at the map's frequency (receive only, about 2 s)">Measure here</button>
        <span class="muted">walk:</span>
        <select id="rm-m-every" aria-label="Seconds between readings" style="flex:none">${[10, 20, 30, 60].map((v) => `<option value="${v}" ${v === 20 ? "selected" : ""}>every ${v} s</option>`).join("")}</select>
        <select id="rm-m-move" aria-label="Distance before the next reading" style="flex:none">${[10, 25, 50, 100].map((v) => `<option value="${v}" ${v === 25 ? "selected" : ""}>after ${v} m</option>`).join("")}</select>
        <button class="small" id="rm-m-walk" title="Take a reading every so often while this device moves (keep the page open)">Start walking</button>
        <a class="small" id="rm-m-csv" href="/api/rfmap/measurements.csv" download>readings as CSV</a>
        <span id="rm-m-info" class="muted"></span>
        <label id="rm-bias" hidden>Bias tee
          <select id="rm-bias-mode" autocomplete="off"><option value="">Radio setting</option><option value="off">Force off</option></select>
        </label>
        <label class="warn-text" id="rm-dc" hidden><input id="rm-dc-ok" type="checkbox" autocomplete="off"> This antenna accepts DC. Power may stay on after capture.</label>
        <label id="rm-pause" hidden><input id="rm-pause-ok" type="checkbox" autocomplete="off"> Pause this station once for a reading</label>
        <label>Antenna <input id="rm-antenna" size="12" maxlength="48" placeholder="optional label"></label>
        <span id="rm-m-status" class="muted" role="status"></span>
        <span id="rm-m-err" class="err" role="alert"></span>
      </div>
      <details id="rm-terrain-tools" class="small" style="margin:0 0 8px">
        <summary>Terrain tiles · elevation and antenna surveys</summary>
        <p>Check local coverage at the mapped position. Downloading sends the one-degree tile names
          to the public Copernicus GLO-30 bucket on AWS. Tiles stay on this box for offline use.</p>
        <div class="row" style="flex-wrap:wrap;gap:6px">
          <label>Area <select id="rm-terrain-area"><option value="map">Current map</option>
            <option value="50k">50 km antenna survey</option></select></label>
          <button id="rm-terrain-check" disabled>Check tiles</button>
          <button class="primary" id="rm-terrain-fetch" disabled>Download missing tiles</button>
          <button id="rm-terrain-stop" hidden>Cancel download</button>
          <button id="rm-elevation" disabled>Show elevation</button>
          <button id="rm-terrain-clear" hidden>Clear downloaded tiles here</button>
        </div>
        <div id="rm-terrain-target" class="muted"></div>
        <div id="rm-terrain-status" role="status" aria-live="polite"></div>
        <div id="rm-terrain-error" class="err" role="alert"></div>
        <p class="muted">Downloaded terrain views are produced using Copernicus WorldDEM-30
          © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under
          COPERNICUS by the European Union and ESA; all rights reserved.</p>
      </details>
      <div id="rm-terrain-note" class="small muted" role="status"></div>
      <div id="rm-data" class="small" style="margin:0 0 8px">
        <div id="rm-data-line" style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
          <span id="rm-data-text" class="muted">Open data on the box: checking…</span>
          <button class="small" id="rm-fetch" disabled title="Ask OpenStreetMap (Overpass) once for the masts, power lines, railways and land use of this area; kept on the box">Get open data for this area</button>
          <button class="small" id="rm-import-open" title="Add a transmitter list, OpenCelliD or WiGLE export, or an Overpass file">Import a file…</button>
          <button class="small" id="rm-areas-open" aria-expanded="false">Kept areas</button>
        </div>
        <div id="rm-import" hidden style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:6px">
          <select id="rm-import-kind" aria-label="What the file is" style="flex:none">
            <option value="transmitters">Transmitter list CSV (name,lat,lon,freq_mhz,erp_kw,kind)</option>
            <option value="repeaters">HAM repeaters CSV (callsign,lat,lon,freq_mhz,mode)</option>
            <option value="opencellid">OpenCelliD CSV export</option>
            <option value="wigle">WiGLE CSV export (counts only are kept)</option>
            <option value="overpass">Overpass JSON (for a box that is never online)</option>
            <option value="measurements">Measured points CSV (lat,lon,freq_mhz,floor_db)</option>
          </select>
          <input type="file" id="rm-import-file" aria-label="File to import" accept=".csv,.json,.txt,text/csv,application/json">
          <label class="small"><input type="checkbox" id="rm-import-replace"> replace what is there</label>
          <button class="primary small" id="rm-import-go">Import</button>
          <a id="rm-query" class="small" download="rfmap-area.overpassql" title="Run it at overpass-turbo.eu on any computer, export the result as raw JSON, import it here">Overpass query for this area</a>
        </div>
        <div id="rm-areas" hidden style="margin-top:6px"></div>
        <div class="err small" id="rm-data-err" role="alert"></div>
      </div>
      <details class="small" id="rm-ham">
        <summary>HAM repeaters and sites <span class="muted" id="rm-ham-count"></span></summary>
        <div id="rm-hearham" hidden>
          <p>The box downloads the <a href="https://hearham.com/repeaters" target="_blank" rel="noopener noreferrer">HearHam directory</a>
            (about 10 MB) and finds nearby sites locally. HearHam sees the box’s network address
            and receives no coordinates. Daily updates run even with the browser closed.</p>
          <div class="row" style="flex-wrap:wrap;gap:6px">
            <button id="rm-hearham-fetch" class="primary" disabled>Download HearHam</button>
            <button id="rm-hearham-auto" disabled>Enable daily updates</button>
            <button id="rm-hearham-forget" hidden>Forget HearHam</button>
          </div>
          <div id="rm-hearham-status" class="muted" role="status"></div>
          <div id="rm-hearham-error" class="err" role="alert"></div>
        </div>
        <p>Diamonds mark approximate sites. Activity is unverified.
          Select an output frequency to change the map. Only a survey takes a reading.</p>
        <div class="row" style="flex-wrap:wrap">
          <label><input type="checkbox" id="rm-ham-show" checked> Plot sites</label>
          <label>Show <select id="rm-ham-band"><option value="all">All bands</option><option value="band">Current band</option><option value="exact">Exact frequency</option></select></label>
          <button id="rm-ham-import">Import repeater CSV…</button>
        </div>
        <div id="rm-ham-table" style="max-height:220px;overflow:auto"></div>
      </details>
      <details class="small" id="rm-profile">
        <summary>Survey profile <span class="muted" id="rm-profile-count"></span></summary>
        <p>Noise floor by receiver setup and centre frequency across this map. Levels are relative to the receiver’s full scale. A 1 MHz reading cannot confirm a particular repeater is active.</p>
        <div id="rm-profile-table" style="max-height:240px;overflow:auto"></div>
      </details>
      <div id="rm-shade-warning" class="warn-text small" role="status"></div>
      <div class="muted small" id="rm-note" role="status"></div>
      <div class="err small" id="rm-err" role="alert"></div>
      <div class="busy-note" id="rm-busy" hidden></div>
      </div>
      <div id="rm-display">
      <div style="position:relative">
        <canvas id="rm-canvas" width="840" height="840" style="width:100%;height:auto;display:block;border-radius:8px;background:var(--bg)"></canvas>
        <div id="rm-tip" class="small" hidden style="position:absolute;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:6px 8px;max-width:260px;box-shadow:0 2px 6px rgb(0 0 0 / .15)"></div>
      </div>
      <div id="rm-attrib" class="muted small" style="text-align:right"></div>
      <div id="rm-legend" class="small" style="margin-top:4px"></div>
      </div>
      </div>
      <div class="small" id="rm-summary" style="margin-top:6px"></div>
      <h3>Quietest places</h3>
      <div style="max-height:200px;overflow:auto"><table id="rm-sites"></table></div>
      <h3>This spot across the bands</h3>
      <div style="overflow:auto"><table id="rm-strip"></table></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let map = null, hiSite = -1;

  // ---- real map tiles (Web Mercator), drawn on the same canvas ----
  const MAP_KEY = "sdrbox.rfmap.basemap";
  const saved = (() => { try { return JSON.parse(localStorage.getItem(MAP_KEY) || "{}"); } catch { return {}; } })();
  // Each side keeps its own pair of opacities: above, a light map over a solid
  // heatmap; below, a solid map under a see-through heatmap.
  const MIX = {over: {map: 60, heat: 100}, under: {map: 100, heat: 55}};
  for (const k of ["over", "under"]) {
    const v = saved[k] || {};
    if (Number.isFinite(v.map)) MIX[k].map = v.map;
    if (Number.isFinite(v.heat)) MIX[k].heat = v.heat;
  }
  if (Number.isFinite(saved.opacity) && !saved.over) MIX.over.map = saved.opacity;  // older pages kept one value
  if (["over", "under", "off"].includes(saved.mode)) $("rm-map").value = saved.mode;
  function showMix() {
    const m = MIX[$("rm-map").value];
    $("rm-map-opacity").disabled = $("rm-heat-opacity").disabled = !m;
    if (!m) return;
    $("rm-map-opacity").value = m.map; $("rm-heat-opacity").value = m.heat;
  }
  showMix();
  let basemap = null;          // /api/basemap, asked once
  const tiles = new Map();     // "z/x/y" -> {img, state: "loading"|"ok"|"none"}
  let redrawQueued = false;

  function mapPct() { return +$("rm-map-opacity").value; }
  function heatPct() { return +$("rm-heat-opacity").value; }
  function saveMap() {
    const m = MIX[$("rm-map").value];
    if (m) { m.map = mapPct(); m.heat = heatPct(); }
    $("rm-map-pct").textContent = mapPct() + " %";
    $("rm-heat-pct").textContent = heatPct() + " %";
    try { localStorage.setItem(MAP_KEY, JSON.stringify({mode: $("rm-map").value, over: MIX.over, under: MIX.under})); } catch { /* private mode */ }
  }
  saveMap();

  // Why there is no map right now, or "" when there is one.
  function mapOff() {
    if ($("rm-map").value === "off") return "off";
    if (map && map.source === "demo") return "No real map under the made-up demo town.";
    if (!basemap) return "Map: checking…";
    if (!basemap.enabled) return "Map tiles are off on this box (sdrbox serve --map-tiles).";
    return "";
  }

  const tileLon = (x, z) => x / 2 ** z * 360 - 180;
  const tileLat = (y, z) => Math.atan(Math.sinh(Math.PI * (1 - 2 * y / 2 ** z))) * 180 / Math.PI;

  // The tiles covering the map at about one tile pixel per canvas pixel.
  function tilesFor(b, cv) {
    const maxZ = basemap.max_zoom ?? 19;
    let z = Math.ceil(Math.log2(360 * cv.width / ((b.east - b.west) * 256)));
    z = Math.max(1, Math.min(z, maxZ));
    for (;;) {
      const n = 2 ** z, lim = (v) => Math.max(0, Math.min(n - 1, v));
      const x0 = lim(Math.floor((b.west + 180) / 360 * n)), x1 = lim(Math.floor((b.east + 180) / 360 * n));
      const ty = (lat) => { const r = lat * Math.PI / 180; return lim(Math.floor((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2 * n)); };
      const y0 = ty(b.north), y1 = ty(b.south);
      if ((x1 - x0 + 1) * (y1 - y0 + 1) <= 36 || z <= 1) {
        const out = [];
        for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) out.push([z, x, y]);
        return out;
      }
      z--;
    }
  }

  function queueDraw() {
    if (redrawQueued) return;
    redrawQueued = true;
    requestAnimationFrame(() => { redrawQueued = false; draw(); });
  }

  function tile(z, x, y) {
    const key = `${z}/${x}/${y}`;
    let t = tiles.get(key);
    // A missing tile is asked again a minute later (the box may be back online).
    if (t && !(t.state === "none" && Date.now() - t.at > 60000)) return t;
    t = {state: "loading", img: null};
    tiles.set(key, t);
    if (tiles.size > 400) tiles.delete(tiles.keys().next().value);
    api("/api/basemap/" + key)
      .then(async (r) => {
        if (r.status !== 200) throw new Error("no tile");
        t.img = await createImageBitmap(await r.blob());
        t.state = "ok";
      })
      .catch(() => { t.state = "none"; t.at = Date.now(); })
      .finally(queueDraw);
    return t;
  }

  // Returns how many of the tiles were drawn.
  function drawTiles(ctx, cv, p, alpha, bounds, blend) {
    let drawn = 0, want = 0, waiting = 0;
    ctx.save();
    ctx.globalAlpha = alpha;
    if (blend) ctx.globalCompositeOperation = blend;
    ctx.imageSmoothingQuality = "high";
    for (const [z, x, y] of tilesFor(bounds, cv)) {
      want++;
      const t = tile(z, x, y);
      if (t.state === "loading") { waiting++; continue; }
      if (t.state !== "ok") continue;
      const x0 = p.x(tileLon(x, z)), x1 = p.x(tileLon(x + 1, z));
      const y0 = p.y(tileLat(y, z)), y1 = p.y(tileLat(y + 1, z));
      ctx.drawImage(t.img, x0, y0, x1 - x0, y1 - y0);
      drawn++;
    }
    ctx.restore();
    const note = waiting ? "Loading the map…"
      : !drawn ? (basemap.offline ? "No map tiles: the box is offline and has none cached for this area. The RF layer works without them."
        : "No map tiles for this area (offline or not cached yet): showing the RF layer alone.")
        : drawn < want ? `Map: ${want - drawn} of ${want} tiles missing (offline?).` : "";
    $("rm-map-note").textContent = note;
    return drawn;
  }

  async function loadBasemap() {
    try {
      const r = await api("/api/basemap");
      basemap = r.ok ? await r.json() : {enabled: false};
    } catch { basemap = {enabled: false}; }
    draw();
  }

  function colour(t, good, terrain = false) {
    // 0..1 -> green (quiet) .. yellow .. red (noisy); good: high values are quiet.
    t = Math.max(0, Math.min(1, good ? 1 - t : t));
    const stops = terrain ? [[27, 82, 91], [211, 176, 111], [250, 251, 244]]
      : [[26, 152, 80], [254, 224, 139], [215, 48, 39]];
    const [a, b, u] = t < 0.5 ? [stops[0], stops[1], t * 2] : [stops[1], stops[2], (t - 0.5) * 2];
    return `rgb(${a.map((v, i) => Math.round(v + (b[i] - v) * u)).join(",")})`;
  }

  function range(grid) {
    let lo = Infinity, hi = -Infinity;
    for (const row of grid) for (const v of row) if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
    return lo === Infinity ? [0, 0] : [lo, hi];
  }

  function project(m, cv) {
    const b = m.bounds, W = cv.width, H = cv.height;
    return {
      x: (lon) => (lon - b.west) / (b.east - b.west) * W,
      y: (lat) => (b.north - lat) / (b.north - b.south) * H,
    };
  }

  function draw() {
    const cv = $("rm-canvas"), ctx = cv.getContext("2d");
    ctx.clearRect(0, 0, cv.width, cv.height);
    marks = []; dots = [];  // hover targets of this drawing only
    if (pick) return drawPick(cv, ctx);
    if (!map) return;
    const key = $("rm-layer").value, L = LAYERS[key], grid = map.layers[key];
    if (!Array.isArray(grid) || !grid.length || grid.some(row => !Array.isArray(row) || row.length !== grid.length)) {
      $("rm-legend").textContent = L.terrain ? "Choose a real spot and check Terrain tiles." : versionHint;
      return;
    }
    const n = grid.length;
    const blank = L.terrain ? !grid.some(row => row.some(Number.isFinite)) : map.source === "none";
    const [lo, hi] = range(grid), cw = cv.width / n;
    const p = project(map, cv), why = mapOff(), mode = why ? "off" : $("rm-map").value;
    const a = blank ? 1 : mapPct() / 100, heat = mode === "off" ? 1 : heatPct() / 100;
    $("rm-map-note").textContent = why === "off" ? "" : why;
    $("rm-attrib").innerHTML = mode !== "off" && basemap.attribution ? "Map " + basemap.attribution : "";
    const placed = map.has_location || map.spot;  // no place, no map to show
    if (mode === "under" || (blank && placed && mode !== "off")) drawTiles(ctx, cv, p, a, map.bounds);
    // The heatmap is painted one pixel per cell off screen, then laid on in one
    // go: see-through cells would otherwise double up where they touch.
    const off = document.createElement("canvas");
    off.width = off.height = n;
    const octx = off.getContext("2d");
    for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) {
      const v = grid[i][j];
      if (v == null && (L.sparse || L.terrain)) continue;
      octx.fillStyle = v == null ? "rgba(128,128,128,.15)" : L.discrete ? CAT_COLOURS[v] : colour(hi > lo ? (v - lo) / (hi - lo) : 0.5, L.good, L.terrain);
      octx.fillRect(j, i, 1, 1);
    }
    if (!blank) {
      ctx.save();
      ctx.globalAlpha = heat;
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(off, 0, 0, n * cw, n * cw);
      ctx.restore();
      if (mode === "over") drawTiles(ctx, cv, p, a, map.bounds, "multiply");
    }
    if ($("rm-overlay").checked) {
      ctx.lineWidth = 2; ctx.strokeStyle = "rgba(60,60,60,.8)";
      for (const ln of map.lines) {
        ctx.beginPath();
        ln.points.forEach(([la, lo2], k) => (k ? ctx.lineTo(p.x(lo2), p.y(la)) : ctx.moveTo(p.x(lo2), p.y(la))));
        ctx.stroke();
      }
      for (const e of map.emitters) {
        const x = p.x(e.lon), y = p.y(e.lat);
        ctx.beginPath(); ctx.moveTo(x, y - 6); ctx.lineTo(x + 5, y + 4); ctx.lineTo(x - 5, y + 4); ctx.closePath();
        ctx.fillStyle = e.inband ? "#2457c5" : "rgba(255,255,255,.85)"; ctx.fill();
        ctx.strokeStyle = "#1d2330"; ctx.lineWidth = 1; ctx.stroke();
      }
      map.sites.forEach((s, k) => {
        // Kept inside the canvas: the quietest cells are often at the edge of the circle.
        const x = Math.min(Math.max(p.x(s.lon), 12), cv.width - 12), y = Math.min(Math.max(p.y(s.lat), 12), cv.height - 12);
        ctx.beginPath(); ctx.arc(x, y, k === hiSite ? 11 : 8, 0, 2 * Math.PI);
        ctx.fillStyle = "#fff"; ctx.fill(); ctx.strokeStyle = "#000"; ctx.lineWidth = k === hiSite ? 3 : 1.5; ctx.stroke();
        ctx.fillStyle = "#000"; ctx.font = "bold 11px sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText(String(k + 1), x, y + 0.5);
      });
    }
    drawSurvey(ctx, cv, p);
    drawPoints(ctx, p);
    drawRepeaters(ctx, p);
    // The box itself (or the spot being mapped).
    if (placed || !blank) {
      const cx = p.x(map.centre[1]), cy = p.y(map.centre[0]);
      ctx.strokeStyle = "#000"; ctx.lineWidth = 2.5;
      ctx.beginPath(); ctx.moveTo(cx - 8, cy); ctx.lineTo(cx + 8, cy); ctx.moveTo(cx, cy - 8); ctx.lineTo(cx, cy + 8); ctx.stroke();
    }
    // Real places only: not on the made-up demo town.
    if ($("rm-overlay").checked && map.source !== "demo") drawStations(ctx, p, "box");
    if (blank) {
      $("rm-legend").textContent = L.terrain ? "No elevation samples here. Open Terrain tiles to check coverage." : "";
      return;
    }
    if (L.sparse && lo === 0 && hi === 0 && !(map.measured && map.measured.points.length)) {
      $("rm-legend").innerHTML = `<div class="muted">No readings in this band yet: take some (Survey) to fill this layer.</div>`;
      return;
    }
    const fmt = (v) => (L.discrete ? "" : (+v.toFixed(2)) + (L.unit ? " " + L.unit : ""));
    $("rm-legend").innerHTML = L.discrete
      ? Object.entries(map.categories).map(([c, name]) => `<span style="display:inline-block;width:10px;height:10px;background:${CAT_COLOURS[c]};margin:0 4px 0 10px"></span>${esc(name)}`).join("")
      : `<div style="display:flex;align-items:center;gap:6px"><span>${esc(fmt(lo))}</span>
          <span style="flex:1;height:10px;border-radius:5px;background:linear-gradient(90deg,${[0, 0.25, 0.5, 0.75, 1].map((t) => colour(t, L.good, L.terrain)).join(",")})"></span>
          <span>${esc(fmt(hi))}</span></div><div class="muted">${esc(L.label)}${L.terrain ? " · gaps are transparent" : L.good ? "" : ": green is quieter"} · ${map.cell_m} m cells</div>`;
    if (map.measured && map.measured.points.length && $("rm-points").checked) {
      $("rm-legend").innerHTML += `<div class="muted">Dots: measured readings, ${["green", "yellow", "red"].map((c, k) => `<span style="display:inline-block;width:9px;height:9px;border-radius:50%;border:1px solid #1d2330;background:${pointColour(-6 + 6 * k)}"></span> ${["6 dB quieter", "the survey's median", "6 dB noisier"][k]}`).join(", ")}.</div>`;
    }
  }

  // Directory entries have no assumed power and do not feed the RF model.
  const hamBands = [[28, 29.7], [50, 54], [70, 71], [144, 148], [219, 225], [420, 450],
    [902, 928], [1240, 1300], [2300, 2450], [3300, 3500], [5650, 5925]];
  let repeaters = [], repeaterMarks = [];
  function selectedSites() {
    const filter = $("rm-ham-band").value;
    const band = hamBands.find(([lo, hi]) => map.freq >= lo * 1e6 && map.freq <= hi * 1e6);
    return (map.repeaters?.sites || []).filter(site => filter === "all" || site.freq === map.freq ||
      (filter === "band" && band && site.freq >= band[0] * 1e6 && site.freq <= band[1] * 1e6));
  }
  function drawRepeaters(ctx, p) {
    repeaterMarks = [];
    if (!$("rm-ham-show").checked) return;
    ctx.save();
    // Multi-band towers can share coordinates. Paint the selected channel last.
    const ordered = repeaters.slice().sort((a, b) => (a.freq === map.freq) - (b.freq === map.freq));
    for (const site of ordered) {
      const x = p.x(site.lon), y = p.y(site.lat);
      repeaterMarks.push({site, x, y});
      ctx.beginPath();
      ctx.moveTo(x, y - 8); ctx.lineTo(x + 7, y); ctx.lineTo(x, y + 8); ctx.lineTo(x - 7, y); ctx.closePath();
      ctx.fillStyle = site.freq === map.freq ? "#ffcc4d" : site.freq ? "#6ee7ff" : "#e4defe";
      ctx.fill(); ctx.strokeStyle = "#17223c"; ctx.lineWidth = 2; ctx.stroke();
    }
    ctx.restore();
  }
  function frequencyButton(freq) {
    return `<button class="small" data-rx="${Number(freq)}">${Number(freq) / 1e6} MHz</button>`;
  }
  function siteSource(site) {
    return site.source === "hearham" ? "HearHam" : site.source === "osm" ? "OpenStreetMap" : "CSV";
  }
  function fillDirectory() {
    repeaters = selectedSites();
    const total = map.repeaters?.total || 0, kept = map.repeaters?.sites?.length || 0;
    $("rm-ham-count").textContent = `· ${repeaters.length} listed${total > kept ? " shown from " + kept + " of " + total + " · exact matches first" : ""}`;
    $("rm-ham-table").innerHTML = repeaters.length
      ? "<table><tr><th>Call / site</th><th>Output</th><th>Mode</th><th>Distance</th><th>Source</th></tr>" +
        repeaters.map(r => `<tr><td>${esc(r.name)}</td><td>${r.freq ? frequencyButton(r.freq) : "Unknown"}</td><td>${esc(r.mode || "—")}</td><td>${esc(r.km)} km</td><td>${siteSource(r)}</td></tr>`).join("") + "</table>"
      : "<p>No matching sites here. Check the band filter or try a larger area.</p>";
  }
  function fillProfile() {
    const rows = map.profile?.rows || [], total = map.profile?.total || 0;
    $("rm-profile-count").textContent = total ? `· ${rows.length} of ${total} setups and frequencies` : "· no readings here";
    $("rm-profile-table").innerHTML = rows.length
      ? "<table><tr><th>Centre</th><th>Receiver</th><th>Samples</th><th>Median</th><th>Latest</th></tr>" +
        rows.map(r => {
          const setup = [r.device, r.antenna, r.gain == null ? "" : r.gain + " dB", r.bias_tee == null ? "" : r.bias_tee ? "DC on" : "DC off", r.simulated ? "simulated" : ""].filter(Boolean).join(" · ");
          return `<tr><td>${frequencyButton(r.freq)}</td><td>${esc(setup)}</td><td>${esc(r.count)}</td><td>${esc(r.median_db)} dBFS</td>
            <td>${esc(r.latest_db)} dBFS${r.clip_pct >= 0.01 ? " · clipping" : ""}<br>${esc(sdrbox.when(r.time))}</td></tr>`;
        }).join("") + "</table>" : "<p>Use Measure here or import measured points to build a profile.</p>";
  }
  $("rm-ham-import").addEventListener("click", () => {
    $("rm-import").hidden = false;
    $("rm-import-kind").value = "repeaters";
    $("rm-import-replace").checked = false;
    $("rm-import-file").focus();
  });
  $("rm-ham-show").addEventListener("change", draw);
  $("rm-ham-band").addEventListener("change", () => { if (map) { fillDirectory(); draw(); } });
  function selectFrequency(freq) {
    if (!Number.isSafeInteger(freq) || freq < 9000 || freq > 6e9) return false;
    $("rm-freq").value = freq / 1e6 + "M";
    $("rm-band").value = BANDS.some(([f]) => f === $("rm-freq").value) ? $("rm-freq").value : "";
    return true;
  }
  for (const id of ["rm-ham-table", "rm-profile-table"]) $(id).addEventListener("click", e => {
    if (selectFrequency(Number(e.target.closest("button[data-rx]")?.dataset.rx))) load();
  });
  // A link from Ham radio sets only the initial map frequency. It cannot
  // tune a radio, change the saved position or start a survey.
  const requested = new URLSearchParams(location.search).get("rx_hz");
  if (location.hash === "#p-rf-map" && /^\d{4,10}$/.test(requested || "")) selectFrequency(Number(requested));

  // Daily downloads belong to the box. Opening or moving the map only reads
  // local status. The source never receives the user's location or map bounds.
  const feedUrl = "/api/rfmap/hearham";
  let feed = null, feedRead = null, feedTimer = null, feedAction = "";
  function showFeed(problem = "") {
    const busy = !!feedAction || feed?.busy;
    const cooling = feed?.retry_after > 0;
    const status = [];
    if (feed) {
      status.push(feed.enabled ? (feed.available ? "Daily updates on" : "Daily updates paused") : "Daily updates off");
      status.push(feed.updated ? "Downloaded " + sdrbox.when(feed.updated) : "No local copy");
      if (!feed.available) status.push(feed.reason);
      else if (cooling) status.push("Refresh available in " + Math.ceil(feed.retry_after / 60) + " min");
    }
    if (busy) status.push("Updating…");
    $("rm-hearham-status").textContent = status.filter(Boolean).join(" · ");
    $("rm-hearham-error").textContent = problem || feed?.error || "";
    $("rm-hearham-error").hidden = !$("rm-hearham-error").textContent;
    $("rm-hearham-fetch").textContent = feed?.updated ? "Refresh HearHam" : "Download HearHam";
    $("rm-hearham-fetch").disabled = busy || !feed?.available || cooling;
    $("rm-hearham-auto").textContent = feed?.enabled ? "Stop daily updates" : "Enable daily updates";
    $("rm-hearham-auto").disabled = busy || (!feed?.enabled && (!feed?.available || (cooling && !feed.fresh)));
    $("rm-hearham-forget").hidden = !feed?.updated;
    $("rm-hearham-forget").disabled = busy;
  }
  async function checkFeed(problem = "") {
    clearTimeout(feedTimer);
    feedRead?.abort();
    $("rm-hearham").hidden = !!window.SDRBOX_REPLAY || $("rm-demo").checked;
    if ($("rm-hearham").hidden || feedAction) return;
    const ctl = new AbortController();
    feedRead = ctl;
    try {
      const r = await api(feedUrl, {signal: ctl.signal});
      if (!r.ok) throw new Error();
      const next = await r.json();
      if (ctl.signal.aborted) return;
      const changed = feed?.busy && feed.updated !== next.updated;
      feed = next;
      showFeed(problem);
      if (changed) load();
      else if (feed.busy || feed.retry_after > 0) {
        feedTimer = setTimeout(() => checkFeed(), feed.busy ? 5000 : Math.min(feed.retry_after, 86400) * 1000);
      }
    } catch {
      if (ctl.signal.aborted) return;
      feed = null;
      showFeed(problem || "HearHam status unavailable. Press Show to retry.");
    }
  }
  async function changeFeed(action) {
    if (!feed || feedAction || $("rm-hearham").hidden) return;
    if (action === "forget" && !confirm("Remove the HearHam directory and stop daily updates? CSV imports and OpenStreetMap data will stay on the box.")) return;
    clearTimeout(feedTimer);
    feedRead?.abort();
    feedAction = action;
    showFeed();
    let problem = "";
    try {
      const r = await api(feedUrl + "?action=" + action, {method: "POST"});
      if (!r.ok) problem = (await r.json().catch(() => ({}))).detail || "Could not update HearHam.";
    } catch {
      problem = "Could not reach the box. Check HearHam status before retrying.";
    } finally {
      feedAction = "";
    }
    if (problem || action === "disable" || $("rm-hearham").hidden) checkFeed(problem);
    else load();
  }
  $("rm-hearham-fetch").addEventListener("click", () => changeFeed("refresh"));
  $("rm-hearham-auto").addEventListener("click", () => changeFeed(feed?.enabled ? "disable" : "enable"));
  $("rm-hearham-forget").addEventListener("click", () => changeFeed("forget"));

  // ---- the last antenna survey: its direction ring as wedges from the box ----
  // Shows which way the antenna is blocked against the streets and buildings
  // around it; the coverage itself (hundreds of km) is in the Antenna survey panel.
  let survey = null, surveyAt = 0;
  async function loadSurvey() {
    if (!$("rm-survey").checked || Date.now() - surveyAt < 30000) return draw();
    surveyAt = Date.now();
    try {
      const r = await api("/api/survey/layer");
      survey = r.status === 200 ? await r.json() : null;
    } catch { survey = null; }
    if (!survey && $("rm-survey").checked) $("rm-note").textContent = "No finished antenna survey yet (Antenna survey panel).";
    draw();
  }

  function drawSurvey(ctx, cv, p) {
    if (!$("rm-survey").checked || !survey) return;
    const h = survey.home, b = map.bounds;
    if (h.lat > b.north || h.lat < b.south || h.lon < b.west || h.lon > b.east) return;
    const x = p.x(h.lon), y = p.y(h.lat), R = Math.hypot(cv.width, cv.height);
    ctx.save();
    ctx.globalAlpha = 0.28;
    for (const s of survey.composite.sectors) {
      if (!["good", "weak", "silent"].includes(s.status)) continue;
      ctx.beginPath(); ctx.moveTo(x, y);
      ctx.arc(x, y, R, (s.from_deg - 90) * Math.PI / 180, (s.to_deg - 90) * Math.PI / 180);
      ctx.closePath();
      ctx.fillStyle = survey.status_colours[s.status]; ctx.fill();
    }
    ctx.restore();
  }

  // ---- measured points: one reading each, coloured against the survey's median ----
  let dots = [];
  function pointColour(rel) { return colour(Math.max(0, Math.min(1, (rel + 6) / 12)), false); }
  function drawPoints(ctx, p) {
    dots = [];
    if (!$("rm-points").checked || !map.measured) return;
    ctx.save();
    for (const pt of map.measured.points) {
      const x = p.x(pt.lon), y = p.y(pt.lat);
      if (x < -6 || y < -6 || x > ctx.canvas.width + 6 || y > ctx.canvas.height + 6) continue;
      ctx.beginPath(); ctx.arc(x, y, 5.5, 0, 2 * Math.PI);
      ctx.fillStyle = pointColour(pt.rel_db); ctx.fill();
      ctx.strokeStyle = "#1d2330"; ctx.lineWidth = 1.5; ctx.stroke();
      dots.push({x, y, pt});
    }
    ctx.restore();
  }
  function dotAt(x, y) { return dots.find((d) => Math.hypot(d.x - x, d.y - y) < 8); }

  let radios = [], radioRequest = 0, radioFrequency = "", selection = "";
  let surveyRevision = 0;
  function cancelPendingPosition() {
    surveyRevision++;
    if (clickArmed) $("rm-canvas").style.cursor = "";
    clickArmed = false;
  }
  const chosenRadio = () => radios.find(r => r.device === $("rm-m-radio").value);
  function updateSurvey() {
    const radio = chosenRadio();
    const id = radio?.receiver_id || radio?.device || "";
    if (selection !== id) {
      selection = id;
      cancelPendingPosition();
      $("rm-dc-ok").checked = $("rm-pause-ok").checked = false;
      $("rm-bias-mode").value = "";
      if (walk) {
        stopWalk();
        $("rm-m-status").textContent = "Receiver changed. Walking survey stopped.";
      }
    }
    const power = radio?.bias && !(radio.bias_control && $("rm-bias-mode").value === "off");
    $("rm-bias").hidden = !radio?.bias_control;
    $("rm-bias-mode").options[0].textContent = radio?.bias ? "Radio · on" : "Radio · off";
    $("rm-dc").hidden = !power;
    $("rm-pause").hidden = !radio?.take_over;
    const blocked = !radio || (power && !$("rm-dc-ok").checked) ||
      radioFrequency !== $("rm-freq").value.trim() || $("rm-demo").checked;
    $("rm-m-go").disabled = reading || blocked || !(radio?.ok || (radio?.take_over && $("rm-pause-ok").checked));
    $("rm-m-walk").disabled = !walk && (blocked || !radio?.ok);
    $("rm-m-info").textContent = $("rm-demo").checked ? "Leave demo town to survey a real position." :
      !radio ? "No receiver available for this band." :
      [radio.driver, "gain " + radio.gain + " dB", power ? "DC on " + (radio.volts || "") : "", radio.why].filter(Boolean).join(" · ");
  }
  async function loadRadios() {
    const request = ++radioRequest;
    const freq = $("rm-freq").value.trim();
    radioFrequency = "";
    $("rm-m-go").disabled = true;
    if (!walk) $("rm-m-walk").disabled = true;
    $("rm-pause-ok").checked = false;
    let j;
    try {
      const r = await api("/api/rfmap/radios?" + new URLSearchParams({freq}));
      j = await r.json();
      if (!r.ok || !Array.isArray(j.radios)) throw new Error(j.detail || versionHint);
    } catch (e) {
      if (request === radioRequest) {
        stopWalk();
        $("rm-m-walk").disabled = true;
        $("rm-m-info").textContent = "Could not check receivers. " + e.message;
      }
      return;
    }
    if (request !== radioRequest || $("rm-freq").value.trim() !== freq) return;
    radioFrequency = freq;
    radios = j.radios;
    const keep = $("rm-m-radio").value;
    const receiver = $("rm-m-radio");
    receiver.replaceChildren(...radios.map(x => {
      const option = new Option(x.device + (x.ok ? " (free)" : " (" + x.why + ")"), x.device);
      option.disabled = !(x.ok || x.take_over);
      return option;
    }));
    if (!radios.length) receiver.add(new Option("No receiver configured", ""));
    const best = radios.find(x => x.ok && !x.bias) || radios.find(x => x.ok) || radios.find(x => x.take_over);
    const retained = radios.find(x => x.device === keep && (x.ok || x.take_over));
    receiver.value = retained?.device || best?.device || "";
    const position = $("rm-m-where").querySelector('[value="box"]');
    position.textContent = j.position_source === "gps" ? "at the box (recent GPS fix)" :
      j.position_source === "box" ? "at the box (saved position)" : "at the box (no position)";
    position.disabled = !j.position_source;
    if (walk && !chosenRadio()?.ok) {
      stopWalk();
      $("rm-m-status").textContent = "Receiver unavailable. Walking survey stopped.";
    }
    updateSurvey();
  }
  $("rm-m-refresh").addEventListener("click", async () => {
    const button = $("rm-m-refresh");
    button.disabled = true;
    $("rm-m-err").textContent = "";
    try {
      const result = await api("/api/refresh", {method: "POST"});
      if (!result.ok) throw new Error("HTTP " + result.status);
      await loadRadios();
    } catch (error) {
      $("rm-m-err").textContent = "Radio scan failed. " + error.message;
    } finally { button.disabled = false; }
  });
  for (const id of ["rm-m-radio", "rm-bias-mode", "rm-pause-ok", "rm-dc-ok", "rm-m-where", "rm-antenna"]) {
    $(id).addEventListener("change", () => {
      if (id === "rm-bias-mode" || id === "rm-antenna") $("rm-dc-ok").checked = false;
      stopWalk();
      cancelPendingPosition();
      $("rm-m-err").textContent = $("rm-m-status").textContent = "";
      updateSurvey();
    });
  }
  $("rm-freq").addEventListener("input", () => {
    stopWalk();
    updateSurvey();
    if (!radioFrequency || radioFrequency !== $("rm-freq").value.trim())
      $("rm-m-info").textContent = "Press Show to check receivers at this frequency.";
  });

  let reading = false, readings = 0, clickArmed = false;
  async function measureAt(where) {
    if (reading || $("rm-m-go").disabled) return false;
    const radio = chosenRadio();
    const device = $("rm-m-radio").value;
    if (!device) { $("rm-m-err").textContent = "No free radio reaches this frequency."; return false; }
    reading = true;
    $("rm-m-err").textContent = "";
    $("rm-m-status").textContent = "Reading…";
    try {
      const body = {device, freq: radioFrequency, antenna: $("rm-antenna").value.trim(),
        receiver_id: radio.receiver_id, take_over: !!radio.take_over && !walk && $("rm-pause-ok").checked,
        confirm_dc: $("rm-dc-ok").checked, ...where};
      if (radio.bias_control && $("rm-bias-mode").value === "off") body.bias_tee = false;
      $("rm-pause-ok").checked = false;
      $("rm-m-go").disabled = true;
      const r = await api("/api/rfmap/measure", {method: "POST", json: body});
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { $("rm-m-err").textContent = j.detail || r.statusText; $("rm-m-status").textContent = ""; loadRadios(); return false; }
      readings++;
      const pt = j.point;
      const failed = pt.restart_errors?.length;
      const paused = pt.paused?.length ? `, ${pt.paused.join(", ")} paused${failed ? "" : " and restarted"}` : "";
      $("rm-m-status").textContent = `${readings} reading${readings > 1 ? "s" : ""} now · last ${pt.floor_db} dBFS at ${pt.lat.toFixed(5)}, ${pt.lon.toFixed(5)} (${pt.source}${pt.simulated ? ", simulated" : ""}${paused}) · ${j.total} kept`;
      if (failed) $("rm-m-err").textContent = "Could not start again: " + pt.restart_errors.join("; ");
      // A mobile or GPS reading can be the first known position. Use it
      // for this view without moving a saved station or a user-picked spot.
      if (!spot && !pick && !map?.has_location && !map?.spot && !$("rm-demo").checked &&
          (pt.source === "device" || pt.source === "gps")) {
        spot = [pt.lat, pt.lon];
        showSpot();
      }
      load();
      return true;
    } catch (e) { $("rm-m-err").textContent = "sdrbox did not answer: " + e.message; return false; }
    finally { reading = false; if (radioFrequency) updateSurvey(); else if (!inflight) loadRadios(); }
  }

  const manualSurvey = ' For a single reading choose “where I click on the map” or “at the box”.';
  function deviceFix(pos) {
    return {lat: pos.coords.latitude, lon: pos.coords.longitude, acc_m: pos.coords.accuracy, source: "device"};
  }

  let locating = false;
  $("rm-m-go").addEventListener("click", async () => {
    const how = $("rm-m-where").value;
    const revision = surveyRevision;
    $("rm-m-err").textContent = "";
    if (how === "click") {
      if (!map || (!map.has_location && !map.spot) || map.source === "demo") {
        $("rm-m-err").textContent = "Pick a real spot and wait for its map first.";
        return;
      }
      clickArmed = true;
      $("rm-m-status").textContent = "Click the map where the reading is from.";
      $("rm-canvas").style.cursor = "crosshair";
      return;
    }
    if (how === "box") return measureAt({});
    if (locating) return;
    locating = true;
    try {
      const pos = await sdrboxLocation.current();
      if (revision === surveyRevision) await measureAt(deviceFix(pos));
    } catch (e) {
      if (revision === surveyRevision) $("rm-m-err").textContent = e.message + manualSurvey;
    } finally { locating = false; }
  });

  // Walking survey: watch this device's position and take a reading every
  // so often once it has moved far enough. The page must stay open.
  let walk = null;
  function stopWalk() {
    if (!walk) return;
    if (walk.watch != null) navigator.geolocation.clearWatch(walk.watch);
    clearTimeout(walk.first);
    clearInterval(walk.timer);
    walk = null;
    $("rm-m-walk").textContent = "Start walking";
    $("rm-m-walk").classList.remove("danger");
  }
  window.addEventListener("pagehide", stopWalk);
  $("rm-m-walk").addEventListener("click", () => {
    if (walk) { stopWalk(); updateSurvey(); $("rm-m-status").textContent = "Walking survey stopped."; return; }
    const blocked = sdrboxLocation.problem();
    if (blocked) { $("rm-m-err").textContent = blocked + manualSurvey; return; }
    $("rm-m-err").textContent = "";
    const session = {fix: null, last: null};
    walk = session;
    const failed = (e) => {
      if (walk !== session) return;
      stopWalk();
      $("rm-m-status").textContent = "Walking survey stopped.";
      $("rm-m-err").textContent = sdrboxLocation.problem(e) + manualSurvey;
    };
    try {
      session.watch = navigator.geolocation.watchPosition((pos) => {
        if (walk !== session) return;
        walk.fix = deviceFix(pos);
        walk.fixTime = pos.timestamp;
      }, failed, {enableHighAccuracy: true, maximumAge: 5000, timeout: 30000});
    } catch (e) { failed(e); return; }
    if (walk !== session) { navigator.geolocation.clearWatch(session.watch); return; }
    const tick = async () => {
      if (walk !== session || !walk.fix || reading) return;
      if (Date.now() - walk.fixTime > 30000) {
        $("rm-m-status").textContent = "Walking survey paused until a fresh position is available.";
        return;
      }
      const f = walk.fix, l = walk.last, min = +$("rm-m-move").value;
      const moved = l ? Math.hypot((f.lat - l.lat) * 110574, (f.lon - l.lon) * 111320 * Math.cos(f.lat * Math.PI / 180)) : Infinity;
      if (moved < min) { $("rm-m-status").textContent = `Walking: ${Math.round(moved)} m since the last reading, next after ${min} m.`; return; }
      if (await measureAt(f) && walk === session) walk.last = f;
    };
    walk.timer = setInterval(tick, +$("rm-m-every").value * 1000);
    walk.first = setTimeout(tick, 1500);
    $("rm-m-walk").textContent = "Stop walking";
    $("rm-m-walk").classList.add("danger");
    $("rm-m-status").textContent = "Walking survey: waiting for this device's position…";
  });

  // ---- the stations: this box, edge nodes, TDOA nodes ----
  // Several may share a spot (a Pi beside the PC, two nodes on one roof):
  // markers closer than NEAR px are spread on a small ring around the spot,
  // each with a line back to it, so every one stays visible and hoverable.
  let stations = [], marks = [];
  const NEAR = 16;
  const KIND = {"edge node": {colour: "#7b3fbf", shape: "circle"}, "TDOA node": {colour: "#e07b00", shape: "diamond"}, box: {colour: "#000", shape: "cross"}};

  async function loadStations(signal) {
    try {
      const r = await api("/api/location", {signal});
      if (r.ok) {
        const j = await r.json();
        if (!signal?.aborted) stations = j.stations || [];
        return j;
      }
    } catch { /* no positions: nothing to draw */ }
    return null;
  }

  function placed(skip) {
    return stations.filter((st) => Number.isFinite(st.lat) && Number.isFinite(st.lon) && st.name !== skip);
  }

  // [{st, x, y, at: [x, y]}]: where to draw each marker and its true spot.
  function spread(list, p, fixedKind) {
    const pts = list.map((st) => ({st, at: [p.x(st.lon), p.y(st.lat)]}));
    const groups = [];
    for (const pt of pts) {
      const g = groups.find((gr) => gr.some((o) => Math.hypot(o.at[0] - pt.at[0], o.at[1] - pt.at[1]) < NEAR));
      g ? g.push(pt) : groups.push([pt]);
    }
    const out = [];
    for (const g of groups) {
      if (g.length === 1) { out.push({...g[0], x: g[0].at[0], y: g[0].at[1]}); continue; }
      // The box (drawn as the cross) stays put; the others go round it.
      const fixed = g.find((pt) => pt.st.kind === fixedKind);
      const cx = fixed ? fixed.at[0] : g.reduce((a, pt) => a + pt.at[0], 0) / g.length;
      const cy = fixed ? fixed.at[1] : g.reduce((a, pt) => a + pt.at[1], 0) / g.length;
      const ring = g.filter((pt) => pt !== fixed), rad = 16 + 3 * ring.length;
      if (fixed) out.push({...fixed, x: cx, y: cy});
      ring.forEach((pt, k) => {
        const ang = -Math.PI / 2 + 2 * Math.PI * k / ring.length;
        out.push({...pt, x: cx + rad * Math.cos(ang), y: cy + rad * Math.sin(ang), spread: true});
      });
    }
    return out;
  }

  function drawStations(ctx, p, fixedKind, skip) {
    marks = spread(placed(skip), p, fixedKind);
    ctx.save();
    ctx.font = "bold 11px sans-serif"; ctx.textBaseline = "middle"; ctx.textAlign = "left";
    for (const m of marks) {
      const k = KIND[m.st.kind] || KIND["edge node"];
      if (m.spread) {
        ctx.strokeStyle = "rgba(0,0,0,.6)"; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(m.at[0], m.at[1]); ctx.lineTo(m.x, m.y); ctx.stroke();
        ctx.beginPath(); ctx.arc(m.at[0], m.at[1], 2.5, 0, 2 * Math.PI); ctx.fillStyle = "#000"; ctx.fill();
      }
      if (k.shape === "cross" && fixedKind !== "box") {
        // Not on the RF map's own cross (the picker): draw one.
        ctx.strokeStyle = "#000"; ctx.lineWidth = 2.5;
        ctx.beginPath(); ctx.moveTo(m.x - 7, m.y); ctx.lineTo(m.x + 7, m.y); ctx.moveTo(m.x, m.y - 7); ctx.lineTo(m.x, m.y + 7); ctx.stroke();
      } else if (k.shape !== "cross") {
        ctx.beginPath();
        if (k.shape === "diamond") { ctx.moveTo(m.x, m.y - 7); ctx.lineTo(m.x + 7, m.y); ctx.lineTo(m.x, m.y + 7); ctx.lineTo(m.x - 7, m.y); ctx.closePath(); }
        else ctx.arc(m.x, m.y, 6, 0, 2 * Math.PI);
        ctx.fillStyle = k.colour; ctx.fill(); ctx.strokeStyle = "#fff"; ctx.lineWidth = 2; ctx.stroke();
      }
      // Name with a light halo, readable on any colour and on the map.
      const tx = m.x + 10, label = m.st.name;
      ctx.lineWidth = 3; ctx.strokeStyle = "rgba(255,255,255,.9)"; ctx.strokeText(label, tx, m.y);
      ctx.fillStyle = "#000"; ctx.fillText(label, tx, m.y);
    }
    ctx.restore();
  }

  // The stations under the pointer (all of them when they share a spot).
  function stationsAt(x, y) {
    const hit = marks.find((m) => Math.hypot(m.x - x, m.y - y) < 10 || Math.hypot(m.at[0] - x, m.at[1] - y) < 5);
    if (!hit) return [];
    return marks.filter((m) => Math.hypot(m.at[0] - hit.at[0], m.at[1] - hit.at[1]) < NEAR).map((m) => m.st);
  }

  // ---- setting the box's position ----
  // pick: {lat, lon (view centre), r (half width, metres), mark: [lat, lon]}
  let pick = null, drag = null;

  function pickBounds(v) {
    const dlat = v.r / 111320, dlon = v.r / (111320 * Math.cos(v.lat * Math.PI / 180));
    return {north: v.lat + dlat, south: v.lat - dlat, west: v.lon - dlon, east: v.lon + dlon};
  }

  function drawPick(cv, ctx) {
    const b = pickBounds(pick), p = project({bounds: b}, cv);
    ctx.fillStyle = "rgba(128,128,128,.12)";
    ctx.fillRect(0, 0, cv.width, cv.height);
    if (basemap && basemap.enabled) drawTiles(ctx, cv, p, 1, b);
    else $("rm-map-note").textContent = "No map tiles on this box: type the position, or click by the grid.";
    $("rm-attrib").innerHTML = basemap && basemap.enabled && basemap.attribution ? "Map " + basemap.attribution : "";
    // A light grid helps when there are no tiles.
    ctx.strokeStyle = "rgba(0,0,0,.12)"; ctx.lineWidth = 1;
    for (let k = 1; k < 4; k++) {
      ctx.beginPath(); ctx.moveTo(k * cv.width / 4, 0); ctx.lineTo(k * cv.width / 4, cv.height);
      ctx.moveTo(0, k * cv.height / 4); ctx.lineTo(cv.width, k * cv.height / 4); ctx.stroke();
    }
    // The other stations, for reference (the one being placed is the red dot).
    drawStations(ctx, p, null, pick.who);
    if (pick.mark) {
      const x = p.x(pick.mark[1]), y = p.y(pick.mark[0]);
      ctx.beginPath(); ctx.arc(x, y, 9, 0, 2 * Math.PI);
      ctx.fillStyle = "rgba(220,30,30,.85)"; ctx.fill();
      ctx.strokeStyle = "#fff"; ctx.lineWidth = 2.5; ctx.stroke();
      ctx.beginPath(); ctx.arc(x, y, 2.5, 0, 2 * Math.PI); ctx.fillStyle = "#fff"; ctx.fill();
    }
    const km = pick.r * 2 / 1000;
    $("rm-legend").textContent = `Map ${km >= 10 ? Math.round(km) : km.toFixed(1)} km wide.`;
  }

  function setMark(lat, lon, centre) {
    pick.mark = [+lat.toFixed(6), +lon.toFixed(6)];
    $("rm-lat").value = pick.mark[0]; $("rm-lon").value = pick.mark[1];
    if (centre) { pick.lat = pick.mark[0]; pick.lon = pick.mark[1]; }
    queueDraw();
  }

  async function startPick() {
    $("rm-pick-err").textContent = "";
    const j = await loadStations();
    const here = j && j.location, reason = j ? (j.editable ? null : j.reason) : null;
    // Start where the map is (a spot being surveyed), else where the box is.
    const c = spot || (here ? [here.lat, here.lon] : map && map.source !== "demo" ? map.centre : [46.5, 7.0]);
    pick = {lat: c[0], lon: c[1], r: 3000, mark: null, who: "this box"};
    const settable = stations.filter((st) => st.settable);
    $("rm-who").innerHTML = [`<option value="this box">this box</option>`, ...settable.map((st) => `<option value="${esc(st.name)}">${esc(st.name)} (${esc(st.kind)})</option>`)].join("");
    $("rm-who-l").hidden = !settable.length;
    if (spot) setMark(spot[0], spot[1]);
    else if (here) setMark(here.lat, here.lon);
    else { $("rm-lat").value = ""; $("rm-lon").value = ""; }
    if (reason) $("rm-pick-err").textContent = "Can't save the box's position from here: " + reason + " (Map this spot still works).";
    $("rm-save").disabled = !!reason;
    $("rm-pick").hidden = false; $("rm-locate").hidden = true;
    updateTileTools();
    $("rm-canvas").style.cursor = "crosshair";
    $("rm-tip").hidden = true;
    queueDraw();
  }

  function endPick(quiet) {
    pick = null; drag = null;
    $("rm-pick").hidden = true; $("rm-locate").hidden = false;
    $("rm-canvas").style.cursor = "";
    $("rm-map-note").textContent = "";
    $("rm-legend").textContent = "";
    if (quiet) return;
    checkTerrain();
    if (map) fill(); else draw();
  }

  // ---- mapping another spot than the box (a site to survey) ----
  let spot = null;  // [lat, lon] or null: the box
  function showSpot() {
    $("rm-spot").hidden = !spot;
    if (spot) $("rm-spot-text").textContent = `Mapping a spot, not the box: ${spot[0].toFixed(5)}, ${spot[1].toFixed(5)}.`;
  }
  function mapSpot() {
    if (!pick.mark) { $("rm-pick-err").textContent = "Click the map (or type lat and lon) first."; return; }
    spot = [pick.mark[0], pick.mark[1]];
    endPick(true);
    $("rm-demo").checked = false;
    showSpot();
    load();
  }
  $("rm-spot-back").addEventListener("click", () => { spot = null; showSpot(); load(); });

  async function savePick() {
    if (!pick.mark) { $("rm-pick-err").textContent = "Click the map (or type lat and lon) first."; return; }
    $("rm-pick-err").textContent = "";
    const who = pick.who;
    const r = await api("/api/location", {method: "PUT", json: {lat: pick.mark[0], lon: pick.mark[1], station: who}}).catch((e) => ({ok: false, statusText: e.message}));
    if (!r.ok) { $("rm-pick-err").textContent = (r.json ? (await r.json().catch(() => ({}))).detail : "") || r.statusText; return; }
    stations = (await r.json().catch(() => ({}))).stations || stations;
    endPick();
    if (who !== "this box") { draw(); return; }  // the RF map is around the box: unchanged
    $("rm-demo").checked = false;
    spot = null; showSpot();
    load();  // the map around the new place
  }

  function zoom(f) { pick.r = Math.max(150, Math.min(200000, pick.r * f)); queueDraw(); }

  function canvasLatLon(ev) {
    const cv = $("rm-canvas"), r = cv.getBoundingClientRect(), b = pickBounds(pick);
    const fx = (ev.clientX - r.left) / r.width, fy = (ev.clientY - r.top) / r.height;
    return [b.north - fy * (b.north - b.south), b.west + fx * (b.east - b.west)];
  }

  $("rm-canvas").addEventListener("click", (ev) => {
    if (pick || !clickArmed || !map || map.source === "demo") return;
    clickArmed = false;
    $("rm-canvas").style.cursor = "";
    const r = $("rm-canvas").getBoundingClientRect(), b = map.bounds;
    const fx = (ev.clientX - r.left) / r.width, fy = (ev.clientY - r.top) / r.height;
    measureAt({lat: b.north - fy * (b.north - b.south), lon: b.west + fx * (b.east - b.west), source: "picked"});
  });
  $("rm-canvas").addEventListener("pointerdown", (ev) => {
    if (!pick) return;
    drag = {x: ev.clientX, y: ev.clientY, lat: pick.lat, lon: pick.lon, moved: false};
    $("rm-canvas").setPointerCapture(ev.pointerId);
  });
  $("rm-canvas").addEventListener("pointermove", (ev) => {
    if (!pick || !drag) return;
    const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    drag.moved = true;
    const r = $("rm-canvas").getBoundingClientRect(), b = pickBounds({...pick, lat: drag.lat, lon: drag.lon});
    pick.lat = drag.lat + dy / r.height * (b.north - b.south);
    pick.lon = drag.lon - dx / r.width * (b.east - b.west);
    queueDraw();
  });
  $("rm-canvas").addEventListener("pointerup", (ev) => {
    if (!pick || !drag) return;
    if (!drag.moved) { const [la, lo] = canvasLatLon(ev); setMark(la, lo); }
    drag = null;
  });
  $("rm-canvas").addEventListener("wheel", (ev) => {
    if (!pick) return;
    ev.preventDefault();
    zoom(ev.deltaY > 0 ? 1.5 : 1 / 1.5);
  }, {passive: false});
  $("rm-who").addEventListener("change", () => {
    pick.who = $("rm-who").value;
    const st = stations.find((x) => x.name === pick.who);
    if (st && Number.isFinite(st.lat)) setMark(st.lat, st.lon, true);
    else { pick.mark = null; $("rm-lat").value = ""; $("rm-lon").value = ""; queueDraw(); }
  });
  $("rm-locate").addEventListener("click", startPick);
  $("rm-pick-cancel").addEventListener("click", () => endPick());
  $("rm-save").addEventListener("click", savePick);
  $("rm-spot-go").addEventListener("click", mapSpot);
  $("rm-zin").addEventListener("click", () => zoom(1 / 2));
  $("rm-zout").addEventListener("click", () => zoom(2));
  for (const id of ["rm-lat", "rm-lon"]) $(id).addEventListener("change", () => {
    const coord = (name) => $(name).value.trim() ? Number($(name).value) : NaN;
    const la = coord("rm-lat"), lo = coord("rm-lon");
    if (Math.abs(la) <= 90 && Math.abs(lo) <= 180) { $("rm-pick-err").textContent = ""; setMark(la, lo, true); }
    else { pick.mark = null; $("rm-pick-err").textContent = "lat -90..90, lon -180..180"; queueDraw(); }
  });
  $("rm-here").addEventListener("click", async () => {
    const target = pick, mark = pick.mark;
    const lat = $("rm-lat").value, lon = $("rm-lon").value;
    // A manual edit may still have focus and not have fired change yet.
    const unchanged = () => pick === target && pick.mark === mark &&
      $("rm-lat").value === lat && $("rm-lon").value === lon;
    $("rm-here").disabled = true;
    $("rm-pick-err").textContent = "";
    try {
      const pos = await sdrboxLocation.current();
      if (!unchanged()) return;
      pick.r = 1500;
      setMark(pos.coords.latitude, pos.coords.longitude, true);
    } catch (e) {
      if (unchanged()) $("rm-pick-err").textContent = e.message + " Click the map or enter coordinates.";
    } finally { $("rm-here").disabled = false; }
  });

  function cellAt(ev) {
    const cv = $("rm-canvas"), r = cv.getBoundingClientRect(), n = map.cells;
    const j = Math.floor((ev.clientX - r.left) / r.width * n), i = Math.floor((ev.clientY - r.top) / r.height * n);
    return i >= 0 && j >= 0 && i < n && j < n ? [i, j, ev.clientX - r.left, ev.clientY - r.top, r.width] : null;
  }

  $("rm-canvas").addEventListener("mousemove", (ev) => {
    const tip = $("rm-tip");
    if (!map || pick) return;
    const c = cellAt(ev);
    if (!c) { tip.hidden = true; return; }
    const [i, j, x, y, w] = c, b = map.bounds, n = map.cells;
    const cv = $("rm-canvas"), k = cv.width / w;
    const dot = dotAt(x * k, y * k);
    if (dot) {
      const d = dot.pt, when = d.time ? sdrbox.when(d.time) : "";
      tip.innerHTML = `<b>Measured ${d.floor_db} dBFS</b> (${d.rel_db >= 0 ? "+" : ""}${d.rel_db} dB against the survey's median)<br>
        ${esc(hz(d.freq))} · ${esc(d.device)}${d.gain != null ? ` at gain ${d.gain}` : ""} · ${esc(d.source)}${d.simulated ? " · simulated" : ""}<br>
        <span class="muted">${esc(when)} · ${d.lat.toFixed(5)}, ${d.lon.toFixed(5)}</span>`;
      tip.hidden = false;
      tip.style.left = Math.min(x + 12, w - 200) + "px";
      tip.style.top = y + 12 + "px";
      return;
    }
    const sites = repeaterMarks.filter(r => Math.hypot(r.x - x * k, r.y - y * k) <= 10);
    if (sites.length) {
      sites.sort((a, b) => (b.site.freq === map.freq) - (a.site.freq === map.freq));
      tip.textContent = sites.slice(0, 6).map(({site}) => [site.name, site.freq ? site.freq / 1e6 + " MHz" : "amateur site", site.mode, siteSource(site)].filter(Boolean).join(" · ")).join(" / ");
      tip.hidden = false;
      tip.style.left = Math.max(0, Math.min(x + 12, w - 260)) + "px";
      tip.style.top = y + 12 + "px";
      return;
    }
    const here = $("rm-overlay").checked ? stationsAt(x * k, y * k) : [];
    if (here.length) {
      tip.innerHTML = (here.length > 1 ? `<b>${here.length} stations here</b><br>` : "") +
        here.map((st) => `<b>${esc(st.name)}</b> <span class="muted">${esc(st.kind)}</span> ${st.lat.toFixed(5)}, ${st.lon.toFixed(5)}`).join("<br>");
      tip.hidden = false;
      tip.style.left = Math.min(x + 12, w - 200) + "px";
      tip.style.top = y + 12 + "px";
      return;
    }
    const lat = b.north - (i / (n - 1)) * (b.north - b.south), lon = b.west + (j / (n - 1)) * (b.east - b.west);
    const v = (k) => map.layers[k]?.[i]?.[j];
    const show = (k, u) => (v(k) == null ? "none" : `${v(k)}${u}`);
    const coords = `<b>${lat.toFixed(4)}, ${lon.toFixed(4)}</b><br>`;
    tip.innerHTML = coords + ($("rm-layer").value === "elevation_m"
      ? `Elevation ${esc(show("elevation_m", " m"))}`
      : `
      Score ${show("score", "")} · ${esc(map.categories[v("category")] || "")}<br>
      Noise ${show("noise_db", " dB")} (land use ${show("manmade_db", " dB")}, lines ${show("lines_db", " dB")})<br>
      In band ${show("inband_dbm", " dBm")} · overload ${show("overload_dbm", " dBm")}<br>
      WiFi ${show("wifi_per_km2", "/km²")}`);
    tip.hidden = false;
    tip.style.left = Math.min(x + 12, w - 200) + "px";
    tip.style.top = y + 12 + "px";
  });
  $("rm-canvas").addEventListener("mouseleave", () => { $("rm-tip").hidden = true; });

  function fill() {
    const m = map;
    fillDirectory();
    fillProfile();
    $("rm-shade-warning").textContent = m.terrain_warning || "";
    const terrain = m.terrain;
    $("rm-terrain-note").textContent = !terrain ? "" :
      !terrain.available_tiles ? "No local elevation tiles. Open Terrain tiles to download this area." :
      terrain.missing_tiles || terrain.missing_cells || terrain.has_voids
        ? `Partial terrain · ${terrain.missing_tiles} missing tiles · ${terrain.missing_cells} map cells without elevation. Shadows assume 0 m in gaps.`
        : `Elevation available · ${terrain.available_tiles} local tile${terrain.available_tiles === 1 ? "" : "s"}.`;
    $("rm-note").textContent = m.note || (m.source === "demo" ? "Made-up demo town, not your surroundings." : "");
    $("rm-note").className = m.needs_data || (m.data && m.data.fraction < 0.98 && m.source !== "demo") ? "note warn" : "muted small";
    const ms = m.measured || {points: []};
    if (ms.omitted_simulated) $("rm-note").textContent += " Simulated readings excluded from the heatmap.";
    else if (ms.points.some(p => p.simulated)) $("rm-note").textContent += " Survey readings are simulated.";
    fillResults(m, ms);
    if (m.cached === true) {
      $("rm-summary").append(" · Cached result" + (m.time ? " from " + sdrbox.when(m.time) : ""));
    }
    draw();
  }

  function fillResults(m, ms) {
    if (m.source === "none") {
      if (m.repeaters?.total) {
        $("rm-note").textContent = "Directory sites only. Add open data or readings to estimate RF conditions.";
        $("rm-summary").textContent = m.repeaters.total + " amateur radio listings in this area.";
        $("rm-sites").innerHTML = '<tr><td class="empty">No RF data in this area.</td></tr>';
      } else if (m.terrain?.available_tiles) {
        $("rm-note").textContent = "";
        $("rm-summary").textContent = "Elevation only. Add open data or measured points to estimate RF conditions.";
        $("rm-sites").innerHTML = '<tr><td class="empty">No RF data in this area.</td></tr>';
      } else {
        $("rm-summary").innerHTML = `<b>${esc(hz(m.freq))}</b>: no map yet. Get the open data, import a file, or take readings (Survey).`;
        $("rm-sites").innerHTML = '<tr><td class="empty">No map yet.</td></tr>';
      }
      $("rm-strip").innerHTML = "";
      return;
    }
    const env = Object.entries(m.environment_cells).filter(([, c]) => c).map(([k, c]) => `${k} ${Math.round(100 * c / (m.cells * m.cells))} %`).join(", ");
    $("rm-summary").innerHTML = `<b>${esc(hz(m.freq))}</b>: score at map centre <b>${m.here.score}</b>, noise ${m.here.noise_db} dB above thermal ·
      ${m.scene.emitters} transmitters, ${m.scene.lines} lines, ${m.scene.areas} built-up areas, ${m.scene.wifi} WiFi cells in the data ·
      <b>${ms.points.length}</b> measured point${ms.points.length === 1 ? "" : "s"} in this band${ms.used ? ` (${ms.used} shaping the map)` : ms.points.length ? " (one per radio and gain: two or more shape the map)" : ""}${ms.other_band ? `, ${ms.other_band} in other bands` : ""} ·
      <span class="muted">${esc(env)}</span>`;
    $("rm-sites").innerHTML = m.sites.length
      ? "<tr><th>#</th><th>Where</th><th>Score</th><th>Environment</th><th>Noise</th><th>Overload</th><th>In band</th></tr>" +
        m.sites.map((s, k) => `<tr data-site="${k}" style="cursor:pointer"><td><b>${k + 1}</b></td>
          <td class="small"><a href="https://www.openstreetmap.org/?mlat=${s.lat}&mlon=${s.lon}#map=15/${s.lat}/${s.lon}" target="_blank" rel="noopener noreferrer">${s.lat.toFixed(4)}, ${s.lon.toFixed(4)}</a></td>
          <td>${s.score.toFixed(2)}</td><td class="small">${esc(s.environment)}</td><td>${s.noise_db.toFixed(1)} dB</td><td>${s.overload_dbm.toFixed(1)} dBm</td>
          <td>${s.inband_dbm == null ? "—" : s.inband_dbm.toFixed(1) + " dBm"}</td></tr>`).join("")
      : `<tr><td class="empty">No suggestions.</td></tr>`;
    if (m.source === "measured") {
      // The strip is the open-data estimate for other bands: there is none here yet.
      $("rm-strip").innerHTML = `<tr><td class="empty">Other bands need open data for this area, or readings in them.</td></tr>`;
      return;
    }
    $("rm-strip").innerHTML = "<tr><th>Band</th>" + m.strip.map((b) => `<th>${esc(b.band)}</th>`).join("") + "</tr>" +
      "<tr><td class='small muted'>Score here</td>" + m.strip.map((b) => `<td style="background:${colour(b.score, true)};color:#000">${b.score}</td>`).join("") + "</tr>" +
      "<tr><td class='small muted'>Noise dB</td>" + m.strip.map((b) => `<td>${b.noise_db}</td>`).join("") + "</tr>" +
      "<tr><td class='small muted'>Best nearby</td>" + m.strip.map((b) => `<td>${b.best}</td>`).join("") + "</tr>";
  }

  // ---- the open data behind the heatmap: what the box keeps, get, import ----
  // Got once per area on demand (one Overpass request), then kept: the map
  // works offline from the box's own copy. Imports add files (transmitter
  // lists, OpenCelliD, WiGLE counts, or an Overpass answer got elsewhere).
  let data = null;
  function where() {
    const c = spot || (map?.has_location && map.source !== "demo" ? map.centre : null);
    const q = new URLSearchParams({radius: $("rm-radius").value});
    if (c) { q.set("lat", c[0]); q.set("lon", c[1]); }
    return q;
  }
  const ago = (d) => (d == null ? "" : d < 1 ? "today" : d < 2 ? "yesterday" : `${Math.round(d)} days ago`);

  async function loadData() {
    const current = map;
    let result;
    try {
      const r = await api("/api/rfmap/data?" + where());
      if (r.ok) result = await r.json();
    } catch { /* showData reports the missing inventory. */ }
    if (current !== map) return;
    data = Array.isArray(result?.areas) ? result : null;
    showData();
  }

  function showData() {
    const cov = map && map.data, has = map && (map.has_location || spot);
    if (has && !$("rm-demo").checked) $("rm-query").href = "/api/rfmap/query?" + where();
    else $("rm-query").removeAttribute("href");
    $("rm-fetch").disabled = !has || $("rm-demo").checked;
    $("rm-fetch").title = has ? "Ask OpenStreetMap (Overpass) once for the masts, power lines, railways and land use of this area; kept on the box"
      : "Set the box's position or pick a spot first";
    if (!data) { $("rm-data-text").textContent = "Could not read stored areas. Check the dashboard connection and sdrdsp installation."; return; }
    const n = data.areas.length, imp = Object.entries(data.imports || {}).filter(([, c]) => c);
    let text = n ? `Open data on the box: ${n} area${n > 1 ? "s" : ""}` : "No open data on the box yet";
    if (imp.length) text += (n ? ", " : " · imported: ") + imp.map(([k, c]) => `${c} ${k}`).join(", ");
    const meas = data.measurements || {count: 0};
    if (meas.count) text += `, ${meas.count} measured point${meas.count > 1 ? "s" : ""}`;
    if (cov && !$("rm-demo").checked) {
      if (n || imp.length || $("rm-layer").value !== "elevation_m") {
        text += cov.fraction >= 0.98 ? ` · covers this map (${ago(cov.age_days)})` : cov.fraction > 0 ? ` · covers ${Math.round(cov.fraction * 100)} % of this map` : " · none for this map";
      }
      $("rm-fetch").textContent = cov.fraction >= 0.98 ? "Refresh this area" : "Get open data for this area";
      $("rm-fetch").classList.toggle("primary", cov.fraction < 0.98);
    }
    $("rm-data-text").textContent = text + ".";
    $("rm-data-text").className = cov && cov.fraction < 0.98 && !$("rm-demo").checked ? "warn-text" : "muted";
    $("rm-areas").innerHTML = (n
      ? "<table><tr><th>Area</th><th>Got</th><th>Masts / lines / land use</th><th></th></tr>" + data.areas.map((a) => `<tr>
          <td class="small">${esc(a.centre[0].toFixed(3))}, ${esc(a.centre[1].toFixed(3))}${a.radius_m ? ` · ${a.radius_m / 1000} km` : ""} <span class="muted">${esc(a.source)}</span></td>
          <td class="small ${a.stale ? "warn-text" : ""}">${esc(ago(a.age_days))}</td>
          <td class="small">${a.counts.emitters} / ${a.counts.lines} / ${a.counts.areas}</td>
          <td><button class="small" data-forget="${esc(a.id)}">Forget</button></td></tr>`).join("") + "</table>"
      : `<div class="empty">No areas kept yet.</div>`) +
      (imp.length ? `<div style="margin-top:6px">Imported: ${imp.map(([k, c]) => `${c} ${esc(k)} <button class="small" data-forget="${esc(k)}">Forget</button>`).join(" · ")}</div>` : "") +
      (meas.count ? `<div style="margin-top:6px">Measured: ${meas.count} points${meas.simulated ? ` (${meas.simulated} simulated)` : ""} <a href="/api/rfmap/measurements.csv" download>CSV</a> <button class="small" data-forget="measurements">Forget all</button></div>` : "") +
      `<div class="muted" style="margin-top:4px">Kept in ${esc(data.folder)}.</div>`;
  }

  async function dataCall(url, opts, busyText) {
    $("rm-data-err").textContent = "";
    const stop = sdrbox.running ? sdrbox.running($("rm-fetch"), busyText) : () => {};
    $("rm-data-text").textContent = busyText + "…";
    try {
      const r = await api(url, opts);
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { $("rm-data-err").textContent = j.detail || r.statusText; return null; }
      return j;
    } catch (e) { $("rm-data-err").textContent = "sdrbox did not answer: " + e.message; return null; }
    finally { stop(); showData(); }
  }

  $("rm-fetch").addEventListener("click", async () => {
    const c = where();
    const j = await dataCall("/api/rfmap/fetch", {method: "POST", json: {lat: c.has("lat") ? +c.get("lat") : null, lon: c.has("lon") ? +c.get("lon") : null, radius: c.get("radius")}},
      "Asking OpenStreetMap for this area (can take a minute)");
    if (j) { const f = j.fetched.counts; $("rm-note").textContent = `Got ${f.emitters} masts, ${f.lines} lines, ${f.areas} land-use areas.`; load(); }
  });
  $("rm-import-open").addEventListener("click", () => { $("rm-import").hidden = !$("rm-import").hidden; });
  $("rm-areas-open").addEventListener("click", () => {
    $("rm-areas").hidden = !$("rm-areas").hidden;
    $("rm-areas-open").setAttribute("aria-expanded", String(!$("rm-areas").hidden));
  });
  $("rm-import-go").addEventListener("click", async () => {
    const f = $("rm-import-file").files[0];
    if (!f) { $("rm-data-err").textContent = "Choose a file first."; return; }
    if ($("rm-import-kind").value === "repeaters" && f.size > 2 * 1024 * 1024) {
      $("rm-data-err").textContent = "Choose a regional repeater directory up to 2 MiB.";
      return;
    }
    const q = new URLSearchParams({kind: $("rm-import-kind").value, replace: $("rm-import-replace").checked ? "1" : "0"});
    const j = await dataCall("/api/rfmap/import?" + q, {method: "POST", body: f, headers: {"Content-Type": "application/octet-stream"}}, "Importing " + f.name);
    if (j) {
      $("rm-import-file").value = "";
      $("rm-import").hidden = true;
      $("rm-note").textContent = `Imported ${j.added} ${j.kind} records (${j.total} kept).`;
      load();
    }
  });
  $("rm-areas").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-forget]");
    if (!b) return;
    // Readings can't be taken again: ask twice.
    if (b.dataset.forget === "measurements" && !b.dataset.armed) {
      b.dataset.armed = "1";
      b.textContent = "Sure? Forget every reading";
      b.classList.add("danger");
      return;
    }
    if (await dataCall("/api/rfmap/data/" + encodeURIComponent(b.dataset.forget), {method: "DELETE"}, "Forgetting")) load();
  });

  // One map at a time: a new request (Show, or a changed band or option)
  // replaces the one still being computed, here and on the server, and
  // Cancel stops it. Terrain shading can take minutes on a slow PC, so the
  // panel says how long it has been working.
  let inflight = null;
  const MAP_PROGRESS_DELAY_MS = 400;
  // Keep the download tied to the area the user inspected. A new area
  // requires its own local check. Map and layer changes never fetch tiles.
  let terrainArea = "", terrainBusy = false, terrainInfo = null;
  function tileQuery() {
    if (window.SDRBOX_REPLAY || !map || $("rm-demo").checked || map.source === "demo" ||
        !(spot || map.has_location) || pick) return "";
    const params = where();
    if ($("rm-terrain-area").value === "50k") params.set("radius", "50k");
    return params.toString();
  }
  function updateTileTools() {
    const query = tileQuery();
    if (terrainArea !== query) {
      terrainArea = query;
      terrainInfo = null;
      $("rm-terrain-status").textContent = "";
      $("rm-terrain-error").textContent = "";
    }
    const target = new URLSearchParams(query);
    $("rm-terrain-target").textContent = window.SDRBOX_REPLAY
      ? "Terrain downloads require a live dashboard."
      : query ? `${target.get("lat")}, ${target.get("lon")} · ${target.get("radius").replace("k", " km")} radius`
      : "Choose Pick a spot, then Map this spot, or set the box position. Turn off the demo town.";
    $("rm-terrain-check").disabled = terrainBusy || !query;
    $("rm-terrain-fetch").disabled = terrainBusy || !terrainInfo?.missing;
    $("rm-terrain-clear").hidden = !terrainInfo?.removable;
    $("rm-terrain-clear").disabled = terrainBusy;
    $("rm-elevation").disabled = terrainBusy || !terrainInfo?.available;
    // A survey shortcut may change the area while a local check is pending.
    // Its stale response is ignored and the new query runs in finally.
    $("rm-terrain-area").disabled = terrainBusy === "POST" || terrainBusy === "DELETE";
  }

  function showElevation() {
    $("rm-layer").value = "elevation_m";
    load();
  }

  async function terrainCall(method) {
    updateTileTools();
    const query = terrainArea;
    if (terrainBusy || !query) return;
    if ((method === "POST" && !terrainInfo?.missing) || (method === "DELETE" && !terrainInfo?.removable)) {
      checkTerrain();
      return;
    }
    if (method === "DELETE" && !confirm("Remove the dashboard downloads for this area? Other maps and surveys may share these tiles. Manually installed tiles are kept.")) return;
    const status = $("rm-terrain-status"), error = $("rm-terrain-error");
    const download = method === "POST";
    terrainBusy = method;
    updateTileTools();
    $("rm-terrain-stop").hidden = !download;
    error.textContent = "";
    status.textContent = download ? "Downloading and checking elevation tiles…" :
      method === "DELETE" ? "Clearing downloaded tiles…" : "Checking local tiles…";
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), download ? 310000 : 40000);
    try {
      const r = await api("/api/rfmap/terrain?" + query, {method, signal: ctl.signal});
      const j = await r.json().catch(() => ({}));
      if (tileQuery() !== query) return;
      if (!r.ok || !Array.isArray(j.tiles)) throw new Error(r.status === 404 ? versionHint : j.detail || "Could not check terrain.");
      terrainInfo = j;
      const cacheMB = (j.cache_bytes / 1048576).toFixed(1);
      status.textContent = `${j.available} of ${j.total} local · ${j.missing} missing · ${cacheMB} MiB cached` +
        (j.downloaded ? ` · ${j.downloaded} downloaded` : "") + (j.removed ? ` · ${j.removed} removed` : "");
      error.textContent = j.errors.join(" ");
      if (download && j.available) showElevation();
      if (method === "DELETE" && ($("rm-terrain").checked || $("rm-layer").value === "elevation_m")) load();
    } catch (e) {
      if (tileQuery() !== query) return;
      terrainInfo = null;
      status.textContent = "";
      error.textContent = (ctl.signal.aborted ? "Terrain request timed out." : e.message) + " Check tiles to see what was saved.";
    } finally {
      clearTimeout(timer);
      terrainBusy = false;
      $("rm-terrain-stop").hidden = true;
      updateTileTools();
      if (terrainArea !== query) checkTerrain();
    }
  }
  function checkTerrain() {
    updateTileTools();
    if ($("rm-terrain-tools").open && !terrainInfo) terrainCall("GET");
  }
  $("rm-terrain-tools").addEventListener("toggle", checkTerrain);
  $("rm-terrain-area").addEventListener("change", checkTerrain);
  $("rm-terrain-check").addEventListener("click", () => terrainCall("GET"));
  $("rm-terrain-fetch").addEventListener("click", () => terrainCall("POST"));
  $("rm-terrain-clear").addEventListener("click", () => terrainCall("DELETE"));
  $("rm-elevation").addEventListener("click", showElevation);
  $("rm-terrain-stop").addEventListener("click", async () => {
    const r = await api("/api/rfmap/terrain/cancel", {method: "POST"}).catch(() => null);
    if (!r?.ok) $("rm-terrain-error").textContent = "Could not stop the download. Check the connection.";
  });

  function clearMap(reason) {
    map = null;
    data = null;
    $("rm-tip").hidden = true;
    draw();
    $("rm-err").textContent = reason;
    for (const id of ["rm-ham-count", "rm-ham-table", "rm-profile-count", "rm-profile-table", "rm-shade-warning", "rm-summary", "rm-note", "rm-legend", "rm-sites", "rm-strip",
                      "rm-terrain-note", "rm-map-note", "rm-attrib"]) $(id).replaceChildren();
    $("rm-data-text").textContent = "No current RF map. Check the settings and press Show to retry.";
    $("rm-query").removeAttribute("href");
    $("rm-fetch").disabled = true;
    updateTileTools();
  }

  async function load() {
    if (inflight) inflight.abort();
    checkFeed();
    cancelPendingPosition();
    if (radioFrequency !== $("rm-freq").value.trim() || $("rm-demo").checked) {
      stopWalk();
      updateSurvey();
    }
    loadRadios();
    const ctl = new AbortController();
    inflight = ctl;
    $("rm-err").textContent = "";
    const demo = $("rm-demo").checked;
    if (demo && $("rm-layer").value === "elevation_m") $("rm-layer").value = "score";
    $("rm-terrain").disabled = demo;
    const terrain = !demo && $("rm-terrain").checked;
    const elevation = !demo && $("rm-layer").value === "elevation_m";
    // A cached map often arrives before a progress message would be useful.
    $("rm-go").disabled = true;
    $("rm-card").setAttribute("aria-busy", "true");
    let stopBusy, waitingForTerrain = terrain;
    const delay = setTimeout(() => {
      stopBusy = sdrbox.running?.($("rm-go"), "Loading");
      $("rm-cancel").hidden = false;
      $("rm-busy").textContent = waitingForTerrain
        ? "Loading the map… Terrain shading can take a few minutes." : "Loading the map…";
      $("rm-busy").hidden = false;
    }, MAP_PROGRESS_DELAY_MS);
    const timer = setTimeout(() => ctl.abort(new DOMException("timeout", "TimeoutError")), 200000);
    function stopProgress() {
      clearTimeout(delay);
      clearTimeout(timer);
      stopBusy?.();
      $("rm-go").disabled = false;
      $("rm-cancel").hidden = true;
      $("rm-busy").hidden = true;
      $("rm-card").removeAttribute("aria-busy");
    }
    // Clean up synchronously on replacement, before the new request starts.
    ctl.signal.addEventListener("abort", stopProgress, {once: true});
    try {
      const q = new URLSearchParams({freq: $("rm-freq").value.trim(), radius: $("rm-radius").value, cells: $("rm-cells").value,
        demo: $("rm-demo").checked ? "1" : "0", terrain: terrain ? "1" : "0"});
      if (spot && !$("rm-demo").checked) { q.set("lat", spot[0]); q.set("lon", spot[1]); }
      if (elevation) q.set("elevation", "1");
      const r = await api("/api/rfmap?" + q, {signal: ctl.signal});
      if (inflight !== ctl) return;  // a newer request took over
      waitingForTerrain = false;
      $("rm-busy").hidden = true;
      if (r.status === 499) return clearMap("Cancelled.");
      if (!r.ok) {
        const reason = (await r.json().catch(() => ({}))).detail || r.statusText;
        if (inflight !== ctl) return;
        return clearMap(reason);
      }
      const next = await r.json();
      if (inflight !== ctl) return;
      if ((next.source === "demo" && !demo) || !Array.isArray(next.layers?.measured_db) ||
          !Array.isArray(next.measured?.points) || !Array.isArray(next.layers?.score)) {
        return clearMap(versionHint);
      }
      await loadStations(ctl.signal);
      if (inflight !== ctl) return;
      if (ctl.signal.aborted) throw ctl.signal.reason;
      map = next;
      map.cached = r.headers?.get("X-RFMap-Cache") === "hit";
      hiSite = -1;
      if ($("rm-survey").checked) loadSurvey();
      fill();
      checkTerrain();
      loadData();
    } catch (e) {
      if (inflight !== ctl) return;
      clearMap(ctl.signal.aborted
        ? (ctl.signal.reason && ctl.signal.reason.name === "TimeoutError" ? "No map after 200 s: try less detail or without terrain." : "Cancelled.")
        : "sdrbox did not answer: " + e.message);
    } finally {
      if (!ctl.signal.aborted) stopProgress();
      if (inflight === ctl) inflight = null;
    }
  }

  async function cancel() {
    if (inflight) inflight.abort();
    await api("/api/rfmap/cancel", {method: "POST"}).catch(() => {});
  }

  $("rm-band").addEventListener("change", () => { if ($("rm-band").value) { $("rm-freq").value = $("rm-band").value; load(); } else $("rm-freq").focus(); });
  $("rm-freq").addEventListener("keydown", (e) => { if (e.key === "Enter") { $("rm-band").value = BANDS.some(([f]) => f === $("rm-freq").value.trim()) ? $("rm-freq").value.trim() : ""; load(); } });
  $("rm-go").addEventListener("click", load);
  $("rm-cancel").addEventListener("click", cancel);
  for (const id of ["rm-radius", "rm-cells", "rm-demo", "rm-terrain"]) $(id).addEventListener("change", load);
  $("rm-demo").addEventListener("change", () => { if ($("rm-demo").checked && spot) { spot = null; showSpot(); } });
  $("rm-layer").addEventListener("change", () => {
    if ($("rm-layer").value !== "elevation_m") return draw();
    $("rm-demo").checked = false;
    $("rm-terrain-tools").open = true;
    showElevation();
  });
  $("rm-overlay").addEventListener("change", draw);
  $("rm-points").addEventListener("change", draw);
  $("rm-survey").addEventListener("change", () => { surveyAt = 0; loadSurvey(); });
  $("rm-map").addEventListener("change", () => { showMix(); saveMap(); draw(); });
  $("rm-swap").addEventListener("click", () => {
    $("rm-map").value = $("rm-map").value === "under" ? "over" : "under";
    showMix(); saveMap(); draw();
  });
  for (const id of ["rm-map-opacity", "rm-heat-opacity"]) $(id).addEventListener("input", () => { saveMap(); queueDraw(); });
  $("rm-sites").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-site]"); if (tr && !e.target.closest("a")) { hiSite = +tr.dataset.site; draw(); } });

  // The map is computed on demand (Show, or a change of band), not on every
  // live update: the first time the panel appears it shows the default band.
  let started = false;
  sdrbox.panels.push({ render() { if (!started) { started = true; loadBasemap(); load(); } } });
})();
