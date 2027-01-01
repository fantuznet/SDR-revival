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
// after) or imported from a file.
// The map zooms and moves like any map: the buttons on it, drag, Ctrl + wheel,
// two fingers, or the keyboard. That is a closer look at the same calculation;
// "Map this view" calculates the area on screen, in finer cells. "Pick a spot"
// turns the canvas into a plain map with the same controls (there the plain
// wheel zooms too): click a place, or type coordinates or a locator, then map
// that spot (a site to survey) or save it as the box's position (`location:`).
// Measured points (a real survey): **Measure here** takes one noise reading
// with a free radio at the map's frequency, tagged with this device's
// position, a place clicked on the map, or the box's GPS fix / position;
// **Start walking** repeats it as the device moves. The heatmap is the open
// data estimate bent towards the readings (sdrdsp.rfmap.measured); the dots
// are the readings, coloured against the survey's median.
// "antenna survey" lays the last survey's direction ring over the map as
// wedges from the box: green heard well, orange short, red nothing.
(() => {
  const {esc, api, hz, units} = sdrbox;
  const versionHint = "This RF map needs matching sdrbox and sdrdsp versions. Update both packages together, restart the dashboard and reload this page.";
  const BANDS = [["3.6M", "80 m"], ["7.1M", "40 m"], ["14.2M", "20 m"], ["50.2M", "6 m"], ["98M", "FM broadcast"],
    ["125M", "Airband"], ["145M", "2 m"], ["223M", "1.25 m"], ["435M", "70 cm"], ["927M", "33 cm"], ["1296M", "23 cm"], ["1090M", "ADS-B"], ["1420.4M", "Hydrogen line"], ["2440M", "2.4 GHz"]];
  const LAYERS = {
    score: {label: "Quietness score (green = quiet)", unit: "", good: true},
    elevation_m: {label: "Terrain elevation", unit: "m", terrain: true},
    measured_db: {label: "Measured noise (dB against the survey's median)", unit: "dB", sparse: true},
    noise_db: {label: "Noise above thermal", unit: "dB"},
    manmade_db: {label: "Man-made noise (land use)", unit: "dB"},
    lines_db: {label: "Power lines, railways and plants", unit: "dB"},
    lines_high_db: {label: "Power lines, railways and plants, upper end", unit: "dB"},
    inband_dbm: {label: "Strongest transmitter in band", unit: "dBm"},
    overload_dbm: {label: "Front-end overload (all strong signals)", unit: "dBm"},
    wifi_per_km2: {label: "WiFi networks per km² (typical where not counted)", unit: "/km²", log: true},
    wifi_counted: {label: "WiFi networks per km², counted places only", unit: "/km²", log: true, sparse: true},
    category: {label: "Environment (ITU-R P.372)", unit: "", discrete: true},
  };
  // Kinds of transmitter as the model names them.
  const MAST = {fm: "FM", dab: "DAB+", tv: "TV", mobile: "Mobile base station", airport: "Airport", navaid: "Navigation beacon", radar: "Radar",
    paging: "Paging", wifi: "WiFi", comms: "Mast, use unknown", substation: "Substation", wind_turbine: "Wind turbine", solar_plant: "Solar plant"};
  const CAT_COLOURS = ["#1a9850", "#a6d96a", "#fdae61", "#d73027"];
  const box = document.createElement("div");
  const sel = (id, label, opts) => `<select id="${id}" aria-label="${label}" style="flex:none">${opts}</select>`;
  box.innerHTML = `<h2>RF map <span class="sub">where it is noisy, where it is quiet</span></h2>
    <div class="card" id="rm-card">
      <div class="row" id="rm-bar">
        ${sel("rm-band", "Band", BANDS.map(([f, n]) => `<option value="${f}" ${f === "145M" ? "selected" : ""}>${n} (${f.replace("M", " MHz")})</option>`).join("") + `<option value="">Other…</option>`)}
        <input id="rm-freq" value="145M" aria-label="Frequency" size="8">
        ${sel("rm-radius", "Radius", ["2k", "5k", "10k", "15k", "25k", "40k"].map((r) => `<option value="${r}" ${r === "15k" ? "selected" : ""}>${units.dist(parseInt(r, 10))} around</option>`).join(""))}
        ${sel("rm-cells", "Detail", [[41, "coarse"], [61, "normal"], [81, "fine"], [101, "finest"]].map(([c, n]) => `<option value="${c}" ${c === 61 ? "selected" : ""}>${n} detail</option>`).join(""))}
        ${sel("rm-layer", "Layer", Object.entries(LAYERS).map(([k, l]) => `<option value="${k}">${l.label}</option>`).join(""))}
        <button class="primary" id="rm-go">Show</button>
        <button id="rm-cancel" hidden>Cancel</button>
        <button id="rm-locate" title="Pick a place on the map: map that spot (a site to survey) or save it as the box's position">Pick a spot…</button>
      </div>
      <div id="rm-spot" class="note" hidden>
        <span id="rm-spot-text"></span><button class="small" id="rm-spot-back">Back to the box</button>
      </div>
      <div class="err small" id="rm-err" role="alert"></div>
      <div id="rm-workspace">
      <div id="rm-display">
        <div id="rm-stage">
          <canvas id="rm-canvas" width="840" height="840" tabindex="0" aria-label="RF map" aria-describedby="rm-keys">RF map</canvas>
          <div id="rm-zoom" role="group" aria-label="Zoom">
            <button id="rm-zin" aria-label="Zoom in" title="Zoom in (+)">+</button>
            <button id="rm-zout" aria-label="Zoom out" title="Zoom out (−)">−</button>
            <button id="rm-zfit" aria-label="Show the whole map" title="Show the whole map (Home)">⤢</button>
          </div>
          <button class="primary small" id="rm-view-go" hidden title="Calculate the RF map for the area on screen"></button>
          <div class="busy-note" id="rm-busy" role="status" hidden></div>
          <div id="rm-tip" class="small" hidden></div>
        </div>
        <div id="rm-under" class="muted small"><span id="rm-map-note" role="status"></span><span id="rm-attrib"></span></div>
        <div id="rm-legend" class="small"></div>
        <div id="rm-keys" class="muted small"></div>
      </div>
      <div id="rm-tools" class="small">
      <div id="rm-pick" role="group" aria-label="Pick a spot" hidden>
        <b>Pick a spot</b> <span class="muted">Click the map, or type a place.</span>
        <div class="row">
          <label>Go to <input id="rm-goto" size="22" placeholder="46.51, 7.0 or JN36ml" title="Coordinates, a locator, a link copied from a map site, or a name. Press Enter." autocomplete="off" spellcheck="false"></label>
          <button id="rm-here" title="This device's position (the browser asks first; needs https or localhost)">Use this device's position</button>
        </div>
        <div id="rm-find-note" class="muted" hidden>
          <button id="rm-find">Search for this name</button>
          The box asks OpenStreetMap's server (nominatim.openstreetmap.org). It gets the name and nothing else.
        </div>
        <div id="rm-found" hidden></div>
        <div class="row">
          <label id="rm-who-l" hidden>place <select id="rm-who" aria-label="Which station to place"></select></label>
          <label>lat <input id="rm-lat" size="9" inputmode="decimal"></label>
          <label>lon <input id="rm-lon" size="9" inputmode="decimal"></label>
        </div>
        <div class="row">
          <button class="primary" id="rm-spot-go" title="Show the RF map around this spot; the box stays where it is">Map this spot</button>
          <button id="rm-save">Save as position</button>
          <button id="rm-pick-cancel" title="Leave without a change (Esc)">Cancel</button>
        </div>
        <div class="err" id="rm-pick-err" role="alert"></div>
      </div>
      <div class="muted small" id="rm-note" role="status"></div>
      <div id="rm-shade-warning" class="warn-text" role="status"></div>
      <div id="rm-terrain-note" class="muted" role="status"></div>
      <details id="rm-sec-data" open>
        <summary>Open data</summary>
        <div id="rm-data">
        <div class="row">
          <span id="rm-data-text" class="muted">Open data on the box: checking…</span>
        </div>
        <div class="row">
          <button class="small" id="rm-fetch" disabled title="Ask OpenStreetMap (Overpass) once for the masts, power lines, railways and land use of this area; kept on the box">Get open data for this area</button>
          <button class="small" id="rm-import-open" title="Add a transmitter list, OpenCelliD or WiGLE export, or an Overpass file">Import a file…</button>
          <button class="small" id="rm-areas-open" aria-expanded="false">Kept areas</button>
        </div>
        <div id="rm-registers"></div>
        <div id="rm-import" class="row" hidden>
          <select id="rm-import-kind" aria-label="What the file is">
            <option value="transmitters">Transmitter list CSV (name,lat,lon,freq_mhz,erp_kw,kind,station,pi)</option>
            <option value="repeaters">HAM repeaters CSV (callsign,lat,lon,freq_mhz,mode,shift_mhz,tone,cc,kind)</option>
            <option value="opencellid">OpenCelliD CSV export</option>
            <option value="wigle">WiGLE CSV export (counts only are kept)</option>
            <option value="overpass">Overpass JSON (for a box that is never online)</option>
            <option value="measurements">Measured points CSV (lat,lon,freq_mhz,floor_db)</option>
            <option value="ofcom">UK: Ofcom TxParams CSV (VHF or DAB) or TV spreadsheet</option>
            <option value="agcom">Italy: AGCOM register export, saved as CSV or .xlsx</option>
            <option value="fcc">US: FCC FM or TV Query, saved as text</option>
            <option value="acma">Australia: ACMA broadcast transmitters, the Excel zip</option>
          </select>
          <input type="file" id="rm-import-file" aria-label="File to import" accept=".csv,.json,.txt,.gz,.xlsx,text/csv,application/json,application/gzip">
          <label><input type="checkbox" id="rm-import-replace"> replace what is there</label>
          <button class="primary small" id="rm-import-go">Import</button>
          <a id="rm-query" download="rfmap-area.overpassql" title="Run it at overpass-turbo.eu on any computer, export the result as raw JSON, import it here">Overpass query for this area</a>
        </div>
        <div id="rm-areas" hidden></div>
        <div class="err" id="rm-data-err" role="alert"></div>
        </div>
      </details>
      <details id="rm-sec-display" open>
        <summary>Display</summary>
        <div class="row">
          <label><input type="checkbox" id="rm-overlay" checked> transmitters, lines, sites</label>
          <label><input type="checkbox" id="rm-points" checked> measured points</label>
          <label title="Directions where the last antenna survey heard well (green), short (orange) or nothing (red), from the box outward"><input type="checkbox" id="rm-survey"> antenna survey</label>
          <label title="Model transmitter shadows using local elevation tiles"><input type="checkbox" id="rm-terrain"> terrain shadows <span class="muted">(slow)</span></label>
          <label title="A made-up town, to try the panel without any data"><input type="checkbox" id="rm-demo"> made-up demo town</label>
        </div>
        <div class="row" id="rm-maprow">
          ${sel("rm-map", "Real map", [["over", "Real map above the heatmap"], ["under", "Real map below the heatmap"], ["off", "No real map"]].map(([v, n]) => `<option value="${v}">${n}</option>`).join(""))}
          <button class="small" id="rm-swap" title="Put the real map on the other side of the heatmap">⇅ swap</button>
          <label class="rm-mix">map
            <input type="range" id="rm-map-opacity" min="0" max="100" step="5" value="60" aria-label="Real map opacity">
            <span id="rm-map-pct">60 %</span></label>
          <label class="rm-mix">heatmap
            <input type="range" id="rm-heat-opacity" min="0" max="100" step="5" value="100" aria-label="Heatmap opacity">
            <span id="rm-heat-pct">100 %</span></label>
        </div>
      </details>
      <details id="rm-wifi">
        <summary>WiFi <span class="muted" id="rm-wifi-basis"></span></summary>
        <p>Where nobody counted networks, the map shows a number typical of the land use. A count here replaces it.
          Only numbers are kept: no names, no addresses of access points.</p>
        <div id="rm-wifi-live">
        <div class="row">
          <button id="rm-wifi-go" aria-describedby="rm-wifi-card" disabled>Count with this box's WiFi card</button>
          <select id="rm-wifi-where" aria-label="Where the box is now">
            <option value="box">the box is at its position</option>
            <option value="device">the box is with this device</option>
            <option value="click">the box is where I click on the map</option>
          </select>
        </div>
        <div id="rm-wifi-card" class="muted" role="status"></div>
        <div id="rm-wifi-status" class="muted" role="status"></div>
        <form id="rm-wigle" autocomplete="off">
          <p>With a free <a href="https://wigle.net/account" target="_blank" rel="noopener noreferrer">WiGLE account</a> the box can ask how many
            networks others have seen: 25 questions for this map, sent to wigle.net with your account and the edges of each square.</p>
          <div class="row" id="rm-wigle-account">
            <label>API name <input id="rm-wigle-name" size="14" maxlength="128" autocomplete="off" spellcheck="false"></label>
            <label>API token <input id="rm-wigle-token" type="password" size="14" maxlength="128" autocomplete="off"></label>
            <label><input id="rm-wigle-keep" type="checkbox"> remember on the box</label>
          </div>
          <div class="row">
            <button id="rm-wigle-go" disabled>Ask WiGLE for this map</button>
            <button id="rm-wigle-forget" type="button" hidden>Forget the account</button>
          </div>
        </form>
        <div id="rm-wifi-err" class="err" role="alert"></div>
        </div>
      </details>
      <details id="rm-sec-survey" open>
        <summary>Survey</summary>
      <div id="rm-measure" class="row">
        <select id="rm-m-radio" aria-label="Radio for the readings"><option value="">radios…</option></select>
        <select id="rm-m-where" aria-label="Where the reading is from">
          <option value="device">at this device's position</option>
          <option value="click">where I click on the map</option>
          <option value="box">at the box (GPS fix or its position)</option>
        </select>
        <button class="small" id="rm-m-refresh" title="Rescan USB and check the box position">Check radios</button>
        <button disabled class="primary small" id="rm-m-go" title="One noise reading at the map's frequency (receive only, about 2 s)">Measure here</button>
        <span class="muted">walk:</span>
        <select id="rm-m-every" aria-label="Seconds between readings">${[10, 20, 30, 60].map((v) => `<option value="${v}" ${v === 20 ? "selected" : ""}>every ${v} s</option>`).join("")}</select>
        <select id="rm-m-move" aria-label="Distance before the next reading">${[10, 25, 50, 100].map((v) => `<option value="${v}" ${v === 25 ? "selected" : ""}>after ${units.tall(v)}</option>`).join("")}</select>
        <button class="small" id="rm-m-walk" title="Take a reading every so often while this device moves (keep the page open)">Start walking</button>
        <a id="rm-m-csv" href="/api/rfmap/measurements.csv" download>readings as CSV</a>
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
      </details>
      <details id="rm-profile">
        <summary>Survey profile <span class="muted" id="rm-profile-count"></span></summary>
        <p>Noise floor by receiver setup and centre frequency across this map. Levels are relative to the receiver’s full scale. A 1 MHz reading cannot confirm a particular repeater is active.</p>
        <div id="rm-profile-table" style="max-height:240px;overflow:auto"></div>
      </details>
      <details id="rm-terrain-tools">
        <summary>Terrain tiles <span class="muted">elevation, antenna surveys, 3D reception map</span></summary>
        <p>Check local coverage at the mapped position. Downloading sends the one-degree tile names
          to the public Copernicus store on AWS. Tiles stay on this box for offline use.</p>
        <div class="row">
          <label>Area <select id="rm-terrain-area"><option value="map">Current map</option>
            <option value="50k">${units.dist(50)} antenna survey</option>
            <option value="200k">${units.dist(200)} 3D reception map</option></select></label>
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
      <details id="rm-ham">
        <summary>HAM repeaters and sites <span class="muted" id="rm-ham-count"></span></summary>
        <div id="rm-hearham" hidden>
          <p>The box downloads the <a href="https://hearham.com/repeaters" target="_blank" rel="noopener noreferrer">HearHam directory</a>
            (about 10 MB) and finds nearby sites locally. HearHam sees the box’s network address
            and receives no coordinates. Daily updates run even with the browser closed.</p>
          <div class="row">
            <button id="rm-hearham-fetch" class="primary" disabled>Download HearHam</button>
            <button id="rm-hearham-auto" disabled>Enable daily updates</button>
            <button id="rm-hearham-forget" hidden>Forget HearHam</button>
          </div>
          <div id="rm-hearham-status" class="muted" role="status"></div>
          <div id="rm-hearham-error" class="err" role="alert"></div>
        </div>
        <div id="rm-oevsv" hidden>
          <p>Austria: the <a href="https://repeater.oevsv.at/" target="_blank" rel="noopener noreferrer">ÖVSV repeater database</a>
            (<a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener noreferrer">CC BY 4.0</a>)
            lists repeaters and beacons with shifts and tones. The box downloads all of it, without coordinates.</p>
          <div class="row">
            <button id="rm-oevsv-fetch" disabled>Download ÖVSV</button>
            <button id="rm-oevsv-auto" disabled>Enable daily updates</button>
            <button id="rm-oevsv-forget" hidden>Forget ÖVSV</button>
          </div>
          <div id="rm-oevsv-status" class="muted" role="status"></div>
          <div id="rm-oevsv-error" class="err" role="alert"></div>
        </div>
        <p>Diamonds mark approximate sites. Activity is unverified.
          Select an output frequency to change the map. Only a survey takes a reading.</p>
        <div class="row">
          <label><input type="checkbox" id="rm-ham-show" checked> Plot sites</label>
          <label>Show <select id="rm-ham-band"><option value="all">All bands</option><option value="band">Current band</option><option value="exact">Exact frequency</option></select></label>
          <button id="rm-ham-import">Import repeater CSV…</button>
        </div>
        <div id="rm-ham-table" style="max-height:220px;overflow:auto"></div>
      </details>
      </div>
      </div>
      <div class="small" id="rm-summary" style="margin-top:6px"></div>
      <h3>Quietest places</h3>
      <p class="small muted">The middle of each cell is named. Its noise is the louder of that spot and the average over the cell.</p>
      <div style="max-height:200px;overflow:auto"><table id="rm-sites"></table></div>
      <h3>This spot across the bands</h3>
      <div style="overflow:auto"><table id="rm-strip"></table></div>
      <div id="rm-lines" hidden>
        <h3>Power lines, railways and plants</h3>
        <p class="small muted" id="rm-lines-about"></p>
        <div style="overflow:auto"><table id="rm-lines-table"></table></div>
      </div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let map = null, hiSite = -1;
  let mapped = "";  // the area of the last map: another one starts with the whole map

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

  // The tiles covering the map at about one tile pixel per screen pixel.
  function tilesFor(b, pixels) {
    const maxZ = basemap.max_zoom ?? 19;
    let z = Math.ceil(Math.log2(360 * pixels / ((b.east - b.west) * 256)));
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

  // A tile already here that covers this one, and which part of it: shown until
  // the sharper one arrives, so a zoom never flashes empty.
  function standIn(z, x, y) {
    for (let up = 1; up <= 5 && up <= z; up++) {
      const k = 2 ** up, t = tiles.get(`${z - up}/${Math.floor(x / k)}/${Math.floor(y / k)}`);
      if (t?.state === "ok") {
        const w = t.img.width / k, h = t.img.height / k;
        return [sdrboxTheme.tile(t.img), (x % k) * w, (y % k) * h, w, h];
      }
    }
    return null;
  }

  // Returns how many of the tiles were drawn. While the map is being moved no
  // new tile is asked for: only the place it comes to rest is loaded.
  function drawTiles(ctx, p, alpha, bounds, blend) {
    let drawn = 0, want = 0, waiting = 0;
    ctx.save();
    ctx.globalAlpha = alpha;
    if (blend) ctx.globalCompositeOperation = blend;
    ctx.imageSmoothingQuality = "high";
    const px = ctx.getTransform().a, whole = (v) => Math.round(v * px) / px;  // no seams between tiles
    for (const [z, x, y] of tilesFor(bounds, p.W * px)) {
      want++;
      const t = moving ? tiles.get(`${z}/${x}/${y}`) || {state: "loading"} : tile(z, x, y);
      const x0 = whole(p.x(tileLon(x, z))), x1 = whole(p.x(tileLon(x + 1, z)));
      const y0 = whole(p.y(tileLat(y, z))), y1 = whole(p.y(tileLat(y + 1, z)));
      if (t.state === "ok") {
        ctx.drawImage(sdrboxTheme.tile(t.img), x0, y0, x1 - x0, y1 - y0);
        drawn++;
        continue;
      }
      if (t.state === "loading") waiting++;
      const part = standIn(z, x, y);
      if (part) ctx.drawImage(...part, x0, y0, x1 - x0, y1 - y0);
    }
    ctx.restore();
    const note = waiting ? "Loading the map…"
      : !drawn && pick ? "No map tiles for this area: type the place, or click by the grid."
      : !drawn ? (basemap.offline ? "No map tiles: the box is offline and has none cached for this area. The RF layer works without them."
        : "No map tiles for this area (offline or not cached yet): showing the RF layer alone.")
        : drawn < want ? `Map: ${want - drawn} of ${want} tiles missing (offline?).` : "";
    say("rm-map-note", note);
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
    // At night everything is red: green and red would look the same, so from dark to bright.
    if (sdrboxTheme.now === "night" && !terrain) return `rgb(${Array(3).fill(Math.round(35 + 145 * t)).join(",")})`;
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
  // Where a value sits between the lowest and the highest, 0..1.
  function share(L, v, lo, hi) {
    if (hi <= lo) return 0.5;
    return L.log ? Math.log((1 + v) / (1 + lo)) / Math.log((1 + hi) / (1 + lo)) : (v - lo) / (hi - lo);
  }

  // Text and markup are written only when they change: the map is redrawn on
  // every step of a drag.
  const written = new Map();
  function say(id, text, html = false) {
    const now = (html ? "h" : "t") + text, el = $(id);
    if (written.get(id) === now && el.childNodes.length) return;
    written.set(id, now);
    if (html) el.innerHTML = text; else el.textContent = text;
  }

  // ---- what the canvas shows: the whole map, a closer look, or the picker ----
  const M_PER_DEG = 111320, MIN_R = 150, MAX_R = 200000;
  let view = null;     // {lat, lon, r} (centre, half width in metres), null: the whole map
  let moving = false;  // being dragged or zoomed right now
  let settled = null;
  const eastDeg = (metres, lat) => metres / (M_PER_DEG * Math.max(0.05, Math.cos(lat * Math.PI / 180)));

  function boundsOf(v) {
    const dlat = v.r / M_PER_DEG, dlon = eastDeg(v.r, v.lat);
    return {north: v.lat + dlat, south: v.lat - dlat, west: v.lon - dlon, east: v.lon + dlon};
  }
  // The first and last cells are centred on the map's bounds, so half of each
  // lies outside them. Shown whole: every cell sits under the place it is for.
  function wholeBounds(m) {
    const b = m.bounds, dy = (b.north - b.south) / (m.cells - 1) / 2, dx = (b.east - b.west) / (m.cells - 1) / 2;
    return {north: b.north + dy, south: b.south - dy, west: b.west - dx, east: b.east + dx};
  }
  function wholeView() {
    const b = wholeBounds(map);
    return {lat: (b.north + b.south) / 2, lon: (b.west + b.east) / 2, r: (b.north - b.south) / 2 * M_PER_DEG};
  }
  const current = () => pick || (map && (view || wholeView()));
  const shown = () => (pick || view ? boundsOf(pick || view) : wholeBounds(map));

  function setView(v) {
    const next = {lat: Math.max(-85, Math.min(85, v.lat)), lon: ((v.lon + 540) % 360) - 180, r: Math.max(MIN_R, Math.min(MAX_R, v.r))};
    if (pick) Object.assign(pick, next);
    else {
      const all = wholeView(), near = 0.01 * all.r;
      const same = Math.abs(next.r - all.r) < near && Math.abs(next.lat - all.lat) * M_PER_DEG < near &&
        Math.abs(next.lon - all.lon) * M_PER_DEG < near;
      view = same ? null : next;
    }
    moving = true;
    clearTimeout(settled);
    settled = setTimeout(() => { moving = false; queueDraw(); }, 160);
    $("rm-tip").hidden = true;
    queueDraw();
  }

  // Scales the start view by f and puts what was under `from` under `to` (both
  // as fractions of the canvas): one rule for buttons, wheel, drag and pinch.
  function moveView(start, f, from = [0.5, 0.5], to = from) {
    const b = boundsOf(start), r = Math.max(MIN_R, Math.min(MAX_R, start.r * f));
    const lat = b.north - from[1] * (b.north - b.south), lon = b.west + from[0] * (b.east - b.west);
    const centre = lat + (to[1] - 0.5) * 2 * r / M_PER_DEG;
    setView({lat: centre, lon: lon - (to[0] - 0.5) * 2 * eastDeg(r, centre), r});
  }
  const zoom = (f, at) => { const v = current(); if (v) moveView(v, f, at); };

  // The whole map; while picking, the area that would be mapped.
  function fitView() {
    if (pick) { const c = pick.mark || [pick.lat, pick.lon]; return setView({lat: c[0], lon: c[1], r: radiusM() * 1.15}); }
    view = null;
    queueDraw();
  }
  const radiusM = () => parseFloat($("rm-radius").value) * 1000;

  function project(b, W, H = W) {
    return {
      W, H,
      x: (lon) => (lon - b.west) / (b.east - b.west) * W,
      y: (lat) => (b.north - lat) / (b.north - b.south) * H,
    };
  }

  // One canvas pixel per screen pixel; the drawing itself is in CSS pixels, so
  // markers and names keep their size on a phone and on a sharp screen.
  function prepare(cv) {
    const W = cv.clientWidth, size = Math.max(200, Math.min(1680, Math.round(W * (window.devicePixelRatio || 1))));
    if (!W) return null;
    if (cv.width !== size) cv.width = cv.height = size;
    const ctx = cv.getContext("2d");
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, size, size);
    ctx.setTransform(size / W, 0, 0, size / W, 0, 0);
    return ctx;
  }

  function drawFrame(ctx, p, b, colour = sdrboxTheme.ink) {
    const x = p.x(b.west), y = p.y(b.north), w = p.x(b.east) - x, h = p.y(b.south) - y;
    ctx.save();
    ctx.lineWidth = 3; ctx.strokeStyle = sdrboxTheme.halo; ctx.strokeRect(x, y, w, h);
    ctx.setLineDash([7, 5]); ctx.lineWidth = 1.5; ctx.strokeStyle = colour; ctx.strokeRect(x, y, w, h);
    ctx.restore();
  }

  function drawScale(ctx, p, b) {
    const metres = (b.north - b.south) * M_PER_DEG, {m, text: label} = units.bar(metres * 0.3), w = m / metres * p.H;
    const x = 12, y = p.H - 12;
    ctx.save();
    ctx.font = "bold 11px sans-serif"; ctx.textBaseline = "bottom"; ctx.textAlign = "left"; ctx.lineJoin = "round";
    for (const [width, colour] of [[4, sdrboxTheme.halo], [1.5, sdrboxTheme.ink]]) {
      ctx.lineWidth = width; ctx.strokeStyle = colour;
      ctx.beginPath(); ctx.moveTo(x, y - 5); ctx.lineTo(x, y); ctx.lineTo(x + w, y); ctx.lineTo(x + w, y - 5); ctx.stroke();
    }
    ctx.lineWidth = 3; ctx.strokeStyle = sdrboxTheme.halo; ctx.strokeText(label, x + 5, y - 3);
    ctx.fillStyle = sdrboxTheme.ink; ctx.fillText(label, x + 5, y - 3);
    ctx.restore();
  }

  const finger = matchMedia("(pointer: coarse)");
  function keysText() {
    if (finger.matches) return pick ? "Tap to put the mark, drag to move, two fingers to zoom." : view ? "Drag to move, two fingers to zoom." : "Press + for a closer look, then drag it.";
    return pick ? "Drag to move, wheel to zoom. Keyboard: arrows, + and −, Enter puts the mark in the middle, Esc leaves."
      : "Drag to move, Ctrl + wheel to zoom. Keyboard: arrows, + and −, Home for the whole map.";
  }

  // The buttons on the map, for what it shows now.
  function showControls() {
    const v = current();
    say("rm-keys", keysText());
    $("rm-zin").disabled = !v || v.r <= MIN_R;
    $("rm-zout").disabled = !v || v.r >= MAX_R;
    $("rm-zfit").disabled = !pick && (!v || !view);
    $("rm-zfit").title = pick ? "Show the area to be mapped (Home)" : "Show the whole map (Home)";
    // Two fingers and drags belong to the page until there is something to move.
    $("rm-canvas").style.touchAction = pick || view ? "none" : "";
    const next = moving ? undefined : viewArea();
    if (next === undefined) return;
    $("rm-view-go").hidden = !next;
    if (next) say("rm-view-go", `Map this view (${units.dist(next.km)} around)`);
  }

  // What "Map this view" would calculate, null when that is what is here.
  function viewArea() {
    if (!view || pick || window.SDRBOX_REPLAY || map.source === "demo" || !(map.has_location || map.spot)) return null;
    const sizes = [...$("rm-radius").options].map((o) => parseFloat(o.value));
    const km = sizes.find((k) => k * 1000 >= view.r * 0.85) || sizes.at(-1);
    const off = sdrboxPlace.between([view.lat, view.lon], map.centre)[0];
    if (km * 1000 === map.radius_m && off < 0.15 * km) return null;
    // Around the box again when it is (nearly) in the middle.
    const box = stations.find((st) => st.kind === "box" && Number.isFinite(st.lat));
    const home = box && sdrboxPlace.between([view.lat, view.lon], [box.lat, box.lon])[0] < 0.05 * km;
    return {km, at: home ? null : [+view.lat.toFixed(6), +view.lon.toFixed(6)]};
  }
  function mapView() {
    const next = viewArea();
    if (!next) return;
    spot = next.at;
    $("rm-radius").value = next.km + "k";
    showSpot();
    load();
  }

  // The heatmap, one pixel per cell, kept while only the view changes.
  let painted = null;
  function paintCells(key, grid, L, lo, hi) {
    const night = sdrboxTheme.now === "night";
    if (painted?.map === map && painted.key === key && painted.night === night) return painted.cells;
    const n = grid.length, cells = document.createElement("canvas");
    cells.width = cells.height = n;
    const c = cells.getContext("2d");
    for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) {
      const v = grid[i][j];
      if (v == null && (L.sparse || L.terrain)) continue;
      c.fillStyle = v == null ? "rgba(128,128,128,.15)" : L.discrete ? CAT_COLOURS[v] : colour(share(L, v, lo, hi), L.good, L.terrain);
      c.fillRect(j, i, 1, 1);
    }
    painted = {map, key, night, cells};
    return cells;
  }

  function draw() {
    const cv = $("rm-canvas"), ctx = prepare(cv);
    marks = []; dots = []; masts = [];  // hover targets of this drawing only
    showControls();
    if (!ctx) return;
    if (pick) return drawPick(ctx, cv.clientWidth);
    if (!map) return;
    const key = $("rm-layer").value, L = LAYERS[key], grid = map.layers[key];
    if (!Array.isArray(grid) || !grid.length || grid.some(row => !Array.isArray(row) || row.length !== grid.length)) {
      say("rm-legend", L.terrain ? "Choose a real spot and check Terrain tiles." : versionHint);
      return;
    }
    const b = shown(), p = project(b, cv.clientWidth);
    const blank = L.terrain ? !grid.some(row => row.some(Number.isFinite)) : map.source === "none";
    const [lo, hi] = range(grid), why = mapOff(), mode = why ? "off" : $("rm-map").value;
    const a = blank ? 1 : mapPct() / 100, heat = mode === "off" ? 1 : heatPct() / 100;
    const placed = map.has_location || map.spot;  // no place, no map to show
    const tiled = mode !== "off" && (placed || !blank);
    if (!tiled) say("rm-map-note", why === "off" ? "" : why);
    showCredits(tiled);
    if (tiled && (blank || mode === "under")) drawTiles(ctx, p, a, b);
    // The heatmap is laid on in one go: see-through cells would otherwise
    // double up where they touch.
    if (!blank) {
      const all = wholeBounds(map), x = p.x(all.west), y = p.y(all.north);
      ctx.save();
      ctx.globalAlpha = heat;
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(paintCells(key, grid, L, lo, hi), x, y, p.x(all.east) - x, p.y(all.south) - y);
      ctx.restore();
      // Paper: the map's ink darkens the colours under it. In the dark its ink is light.
      if (mode === "over") drawTiles(ctx, p, a, b, sdrboxTheme.dark ? "screen" : "multiply");
      if (view) drawFrame(ctx, p, all);
    }
    if ($("rm-overlay").checked) {
      ctx.lineWidth = 2; ctx.strokeStyle = ctx.fillStyle = sdrboxTheme.dark ? "rgba(215,220,230,.75)" : "rgba(60,60,60,.8)";
      for (const ln of map.lines) {
        if (ln.points.length === 1) {  // a substation, a wind turbine: a square
          const x = p.x(ln.points[0][1]), y = p.y(ln.points[0][0]);
          ctx.fillRect(x - 3, y - 3, 6, 6);
          masts.push({e: {kind: ln.kind, info: ln.kv ? ln.kv + " kV" : ""}, x, y});
          continue;
        }
        ctx.beginPath();
        ln.points.forEach(([la, lo2], k) => (k ? ctx.lineTo(p.x(lo2), p.y(la)) : ctx.moveTo(p.x(lo2), p.y(la))));
        ctx.stroke();
      }
      drawMasts(ctx, p);
      map.sites.forEach((s, k) => {
        // Kept inside the whole map: the quietest cells are often at its edge.
        const keep = (v, size) => (view ? v : Math.min(Math.max(v, 12), size - 12));
        const x = keep(p.x(s.lon), p.W), y = keep(p.y(s.lat), p.H);
        ctx.beginPath(); ctx.arc(x, y, k === hiSite ? 11 : 8, 0, 2 * Math.PI);
        ctx.fillStyle = "#fff"; ctx.fill(); ctx.strokeStyle = "#000"; ctx.lineWidth = k === hiSite ? 3 : 1.5; ctx.stroke();
        ctx.fillStyle = "#000"; ctx.font = "bold 11px sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText(String(k + 1), x, y + 0.5);
      });
    }
    drawSurvey(ctx, p);
    drawPoints(ctx, p);
    // The box itself (or the spot being mapped). The rim of its cross goes under a
    // repeater at the same place, which would vanish below it.
    const cross = (width, colour) => {
      if (!placed && blank) return;
      const cx = p.x(map.centre[1]), cy = p.y(map.centre[0]);
      ctx.beginPath(); ctx.moveTo(cx - 8, cy); ctx.lineTo(cx + 8, cy); ctx.moveTo(cx, cy - 8); ctx.lineTo(cx, cy + 8);
      ctx.lineWidth = width; ctx.strokeStyle = colour; ctx.stroke();
    };
    cross(4.5, sdrboxTheme.halo);
    drawRepeaters(ctx, p);
    cross(2.5, sdrboxTheme.ink);
    // Real places only: not on the made-up demo town.
    if ($("rm-overlay").checked && map.source !== "demo") drawStations(ctx, p, "box");
    drawScale(ctx, p, b);
    say("rm-legend", ...legend(L, key, lo, hi, blank));
  }

  // [text or markup, whether it is markup]
  function legend(L, key, lo, hi, blank) {
    if (blank) return [L.terrain ? "No elevation samples here. Open Terrain tiles to check coverage." : "", false];
    const none = (text) => [`<div class="muted">${text}</div>`, true];
    if (key === "measured_db" && lo === 0 && hi === 0 && !(map.measured && map.measured.points.length)) {
      return none("No readings in this band yet: take some (Survey) to fill this layer.");
    }
    if (key === "wifi_counted" && map.wifi && !["counted", "both"].includes(map.wifi.basis)) {
      return none("Nobody counted networks here yet: see WiFi for three ways to do it.");
    }
    const fmt = (v) => (L.discrete ? "" : L.terrain ? units.tall(v, (n) => +n.toFixed(units.miles ? 0 : 2)) : (+v.toFixed(2)) + (L.unit ? " " + L.unit : ""));
    const steps = [0, 0.25, 0.5, 0.75, 1].map((t) => colour(t, L.good, L.terrain)).join(",");
    let out = L.discrete
      ? Object.entries(map.categories).map(([c, name]) => `<span class="rm-key" style="background:${CAT_COLOURS[c]}"></span>${esc(name)}`).join("")
      : `<div class="rm-ramp"><span>${esc(fmt(lo))}</span>
          <span style="background:linear-gradient(90deg,${steps})"></span>
          <span>${esc(fmt(hi))}</span></div><div class="muted">${esc(sdrboxTheme.now === "night" ? L.label.replace(" (green = quiet)", "") : L.label)}${L.terrain ? " · gaps are transparent" : sdrboxTheme.now === "night" ? ": brighter is noisier" : L.good ? "" : ": green is quieter"} · ${units.tall(map.cell_m)} cells${L.log ? " · colours follow the order of magnitude" : ""}</div>`;
    if (["score", "noise_db", "lines_db"].includes(key) && map.line_sources?.length) out += `<div class="muted">Each cell shows its average. Right beside a line or a plant it is louder: see the layer with the upper end.</div>`;
    if (key === "lines_high_db") out += `<div class="muted">The loudest spot of each cell, at the upper end of what is known.</div>`;
    const wifi = map.wifi || {};
    if (key === "wifi_per_km2" && wifi.basis === "estimated") out += `<div class="muted">Nobody counted networks here: these are typical numbers for the land use.</div>`;
    if (key === "wifi_per_km2" && wifi.basis === "both") out += `<div class="muted">Counted where someone did, typical for the land use elsewhere.</div>`;
    if (map.measured && map.measured.points.length && $("rm-points").checked) {
      out += `<div class="muted">Dots: measured readings, ${["green", "yellow", "red"].map((c, k) => `<span class="rm-dot" style="background:${pointColour(-6 + 6 * k)}"></span> ${["6 dB quieter", "the survey's median", "6 dB noisier"][k]}`).join(", ")}.</div>`;
    }
    if (map.emitters_left_out > 0 && $("rm-overlay").checked) {
      out += `<div class="muted">${map.emitters_left_out} weaker transmitters are in the calculation but not drawn.</div>`;
    }
    return [out, true];
  }

  // Who the map and the data are from.
  function showCredits(tilesShown) {
    const by = [];
    if (tilesShown && basemap?.attribution) by.push("Map " + basemap.attribution);
    if (map && !pick) by.push(...(map.credits || []).map(esc));
    say("rm-attrib", by.join(" · "), true);
  }

  // Transmitters: triangles, filled when they send in this band. A town has
  // hundreds of phone masts on other bands: those are small dots.
  let masts = [];
  function drawMasts(ctx, p) {
    ctx.save();
    ctx.lineWidth = 1; ctx.strokeStyle = "#1d2330";
    for (const e of map.emitters.slice().reverse()) {
      const x = p.x(e.lon), y = p.y(e.lat);
      if (x < -8 || y < -8 || x > p.W + 8 || y > p.H + 8) continue;
      const small = e.kind === "mobile" && !e.inband;
      ctx.beginPath();
      if (small) ctx.arc(x, y, 2.5, 0, 2 * Math.PI);
      else { ctx.moveTo(x, y - 6); ctx.lineTo(x + 5, y + 4); ctx.lineTo(x - 5, y + 4); ctx.closePath(); }
      ctx.fillStyle = e.inband ? "#2457c5" : "rgba(255,255,255,.85)"; ctx.fill(); ctx.stroke();
      masts.push({e, x, y});
    }
    ctx.restore();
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
    if (freq > 6e9) return Number(freq) / 1e6 + " MHz";  // a microwave beacon, above every map
    return `<button class="small" data-rx="${Number(freq)}">${Number(freq) / 1e6} MHz</button>`;
  }
  function siteSource(site) {
    return {hearham: "HearHam", osm: "OpenStreetMap", oevsv: "ÖVSV"}[site.source] || "CSV";
  }
  const siteMode = (site) => [site.kind === "beacon" ? "Beacon" : "", site.mode].filter(Boolean).join(" ");
  function fillDirectory() {
    feeds.forEach(feed => feed.offer());
    repeaters = selectedSites();
    const total = map.repeaters?.total || 0, kept = map.repeaters?.sites?.length || 0;
    $("rm-ham-count").textContent = `· ${repeaters.length} listed${total > kept ? " shown from " + kept + " of " + total + " · exact matches first" : ""}`;
    $("rm-ham-table").innerHTML = repeaters.length
      ? "<table><tr><th>Call / site</th><th>Output</th><th>Mode</th><th>Distance</th><th>Source</th></tr>" +
        repeaters.map(r => `<tr><td>${esc(r.name)}</td><td>${r.freq ? frequencyButton(r.freq) : "Unknown"}</td><td>${esc(siteMode(r) || "—")}</td><td>${esc(units.dist(r.km))}</td><td>${siteSource(r)}</td></tr>`).join("") + "</table>"
      : "<p>No matching sites here. Check the band filter or try a larger area.</p>";
  }
  function fillProfile() {
    const rows = map.profile?.rows || [], total = map.profile?.total || 0;
    $("rm-profile-count").textContent = total ? `· ${rows.length} of ${total} setups and frequencies` : "· no readings here";
    $("rm-profile-table").innerHTML = rows.length
      ? "<table><tr><th>Centre</th><th>Receiver</th><th>Samples</th><th>Median</th><th>Latest</th></tr>" +
        rows.map(r => {
          const setup = [r.device, r.antenna, r.gain == null ? "" : r.gain_stages ? `gain ${r.gain} (${r.gain_stages.replaceAll(",", " ")})` : r.gain + " dB", r.bias_tee == null ? "" : r.bias_tee ? "DC on" : "DC off", r.simulated ? "simulated" : ""].filter(Boolean).join(" · ");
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
  // near(): whether a national list is worth offering for the map on screen.
  function directoryFeed(id, name, near = () => true) {
    const url = "/api/rfmap/" + id, el = (part) => $(`rm-${id}-${part}`), box = $("rm-" + id);
    let feed = null, reading = null, timer = null, action = "";
    const off = () => !!window.SDRBOX_REPLAY || $("rm-demo").checked;
    function offer() {
      box.hidden = off() || !(feed?.updated || feed?.enabled || near());
    }
    function show(problem = "") {
      const busy = !!action || feed?.busy;
      const cooling = feed?.retry_after > 0;
      const status = [];
      if (feed) {
        status.push(feed.enabled ? (feed.available ? "Daily updates on" : "Daily updates paused") : "Daily updates off");
        status.push(feed.updated ? "Downloaded " + sdrbox.when(feed.updated) : "No local copy");
        if (!feed.available) status.push(feed.reason);
        else if (cooling) status.push("Refresh available in " + Math.ceil(feed.retry_after / 60) + " min");
      }
      if (busy) status.push("Updating…");
      el("status").textContent = status.filter(Boolean).join(" · ");
      el("error").textContent = problem || feed?.error || "";
      el("error").hidden = !el("error").textContent;
      el("fetch").textContent = (feed?.updated ? "Refresh " : "Download ") + name;
      el("fetch").disabled = busy || !feed?.available || cooling;
      el("auto").textContent = feed?.enabled ? "Stop daily updates" : "Enable daily updates";
      el("auto").disabled = busy || (!feed?.enabled && (!feed?.available || (cooling && !feed.fresh)));
      el("forget").hidden = !feed?.updated;
      el("forget").disabled = busy;
      offer();
    }
    async function check(problem = "") {
      clearTimeout(timer);
      reading?.abort();
      offer();
      if (off() || action) return;
      const ctl = new AbortController();
      reading = ctl;
      try {
        const r = await api(url, {signal: ctl.signal});
        if (!r.ok) throw new Error();
        const next = await r.json();
        if (ctl.signal.aborted) return;
        const changed = feed?.busy && feed.updated !== next.updated;
        feed = next;
        show(problem);
        if (changed) load();
        else if (feed.busy || feed.retry_after > 0) {
          timer = setTimeout(() => check(), feed.busy ? 5000 : Math.min(feed.retry_after, 86400) * 1000);
        }
      } catch {
        if (ctl.signal.aborted) return;
        feed = null;
        show(problem || name + " status unavailable. Press Show to retry.");
      }
    }
    async function change(next) {
      if (!feed || action || box.hidden) return;
      if (next === "forget" && !confirm(`Remove the ${name} directory and stop daily updates? CSV imports and OpenStreetMap data will stay on the box.`)) return;
      clearTimeout(timer);
      reading?.abort();
      action = next;
      show();
      let problem = "";
      try {
        const r = await api(url + "?action=" + next, {method: "POST"});
        if (!r.ok) problem = (await r.json().catch(() => ({}))).detail || `Could not update ${name}.`;
      } catch {
        problem = `Could not reach the box. Check ${name} status before retrying.`;
      } finally {
        action = "";
      }
      if (problem || next === "disable" || box.hidden) check(problem);
      else load();
    }
    el("fetch").addEventListener("click", () => change("refresh"));
    el("auto").addEventListener("click", () => change(feed?.enabled ? "disable" : "enable"));
    el("forget").addEventListener("click", () => change("forget"));
    return {check, offer};
  }
  const feeds = [
    directoryFeed("hearham", "HearHam"),
    // Austria and what is in reach of its mountains.
    directoryFeed("oevsv", "ÖVSV", () => map?.centre && map.centre[0] > 45.4 && map.centre[0] < 50 && map.centre[1] > 8.5 && map.centre[1] < 18.2),
  ];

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

  function drawSurvey(ctx, p) {
    if (!$("rm-survey").checked || !survey) return;
    const h = survey.home, b = map.bounds;
    if (h.lat > b.north || h.lat < b.south || h.lon < b.west || h.lon > b.east) return;
    const x = p.x(h.lon), y = p.y(h.lat), R = Math.hypot(p.W, p.H) + Math.hypot(x - p.W / 2, y - p.H / 2);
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
      if (x < -6 || y < -6 || x > p.W + 6 || y > p.H + 6) continue;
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
    armClick(null);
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
      [radio.driver, "gain " + radio.gain + (radio.driver === "airspy" ? "" : " dB"), power ? "DC on " + (radio.volts || "") : "", radio.why].filter(Boolean).join(" · ");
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

  let reading = false, readings = 0;
  // The next click on the map is for this: a function taking {lat, lon}.
  let clickArmed = null;
  function armClick(then) {
    clickArmed = then;
    $("rm-canvas").style.cursor = then ? "crosshair" : "";
  }
  // Why a click on the map cannot say where something is, or "".
  function noClick() {
    return !map || (!map.has_location && !map.spot) || map.source === "demo" ? "Pick a real spot and wait for its map first." : "";
  }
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
      $("rm-m-err").textContent = noClick();
      if (noClick()) return;
      armClick((at) => measureAt({...at, source: "picked"}));
      $("rm-m-status").textContent = "Click the map where the reading is from.";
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
      const moved = l ? 1000 * sdrboxPlace.distanceKm([f.lat, f.lon], [l.lat, l.lon]) : Infinity;
      if (moved < min) { $("rm-m-status").textContent = `Walking: ${units.tall(moved)} since the last reading, next after ${units.tall(min)}.`; return; }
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
        ctx.strokeStyle = sdrboxTheme.ink; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(m.at[0], m.at[1]); ctx.lineTo(m.x, m.y); ctx.stroke();
        ctx.beginPath(); ctx.arc(m.at[0], m.at[1], 2.5, 0, 2 * Math.PI); ctx.fillStyle = sdrboxTheme.ink; ctx.fill();
      }
      if (k.shape === "cross" && fixedKind !== "box") {
        // Not on the RF map's own cross (the picker): draw one.
        ctx.strokeStyle = sdrboxTheme.ink; ctx.lineWidth = 2.5;
        ctx.beginPath(); ctx.moveTo(m.x - 7, m.y); ctx.lineTo(m.x + 7, m.y); ctx.moveTo(m.x, m.y - 7); ctx.lineTo(m.x, m.y + 7); ctx.stroke();
      } else if (k.shape !== "cross") {
        ctx.beginPath();
        if (k.shape === "diamond") { ctx.moveTo(m.x, m.y - 7); ctx.lineTo(m.x + 7, m.y); ctx.lineTo(m.x, m.y + 7); ctx.lineTo(m.x - 7, m.y); ctx.closePath(); }
        else ctx.arc(m.x, m.y, 6, 0, 2 * Math.PI);
        ctx.fillStyle = k.colour; ctx.fill(); ctx.strokeStyle = "#fff"; ctx.lineWidth = 2; ctx.stroke();
      }
      // Name with a light halo, readable on any colour and on the map.
      const tx = m.x + 10, label = m.st.name;
      ctx.lineWidth = 3; ctx.strokeStyle = sdrboxTheme.halo; ctx.strokeText(label, tx, m.y);
      ctx.fillStyle = sdrboxTheme.ink; ctx.fillText(label, tx, m.y);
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
  // pick: {lat, lon, r (its view), mark: [lat, lon], who}
  let pick = null;

  function drawPick(ctx, size) {
    const b = boundsOf(pick), p = project(b, size), tiled = basemap && basemap.enabled;
    ctx.fillStyle = "rgba(128,128,128,.12)";
    ctx.fillRect(0, 0, p.W, p.H);
    if (tiled) drawTiles(ctx, p, 1, b);
    else say("rm-map-note", "No map tiles on this box: type the place, or click by the grid.");
    showCredits(tiled);
    // A light grid helps when there are no tiles.
    ctx.strokeStyle = sdrboxTheme.ink; ctx.lineWidth = 1; ctx.globalAlpha = 0.14;
    for (let k = 1; k < 4; k++) {
      ctx.beginPath(); ctx.moveTo(k * p.W / 4, 0); ctx.lineTo(k * p.W / 4, p.H);
      ctx.moveTo(0, k * p.H / 4); ctx.lineTo(p.W, k * p.H / 4); ctx.stroke();
    }
    // The middle: where Enter puts the mark.
    ctx.globalAlpha = 0.6;
    ctx.beginPath(); ctx.moveTo(p.W / 2 - 6, p.H / 2); ctx.lineTo(p.W / 2 + 6, p.H / 2);
    ctx.moveTo(p.W / 2, p.H / 2 - 6); ctx.lineTo(p.W / 2, p.H / 2 + 6); ctx.stroke();
    ctx.globalAlpha = 1;
    // The other stations, for reference (the one being placed is the red dot).
    drawStations(ctx, p, null, pick.who);
    const text = [];
    if (pick.mark) {
      const [lat, lon] = pick.mark, x = p.x(lon), y = p.y(lat);
      drawFrame(ctx, p, boundsOf({lat, lon, r: radiusM()}), "#b3261e");
      ctx.beginPath(); ctx.arc(x, y, 9, 0, 2 * Math.PI);
      ctx.fillStyle = "rgba(220,30,30,.85)"; ctx.fill();
      ctx.strokeStyle = "#fff"; ctx.lineWidth = 2.5; ctx.stroke();
      ctx.beginPath(); ctx.arc(x, y, 2.5, 0, 2 * Math.PI); ctx.fillStyle = "#fff"; ctx.fill();
      text.push(`Mark in ${sdrboxPlace.locator(lat, lon)}`);
      const box = placed().find((st) => st.kind === "box");
      if (box && pick.who !== "this box" || box && (box.lat !== lat || box.lon !== lon)) {
        const [km, deg] = sdrboxPlace.between([box.lat, box.lon], pick.mark);
        text.push(`${units.dist(km, km < 10 ? 1 : 0)} ${["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(deg / 45) % 8]} of the box`);
      }
      text.push(`dashed: the area “Map this spot” calculates (${units.dist(radiusM() / 1000)} around)`);
    } else text.push("No mark yet: click the map, press Enter for its middle, or type a place.");
    drawScale(ctx, p, b);
    const wide = pick.r / 500; // km
    say("rm-legend", `Map ${units.dist(wide, wide >= 10 ? 0 : 1)} wide. ` + text.join(" · ") + (pick.mark ? "." : ""));
  }

  function setMark(lat, lon, centre) {
    pick.mark = [+lat.toFixed(6), +lon.toFixed(6)];
    $("rm-lat").value = pick.mark[0]; $("rm-lon").value = pick.mark[1];
    if (centre) setView({...pick, lat: pick.mark[0], lon: pick.mark[1]});
    queueDraw();
  }

  function offerSearch(yes) {
    $("rm-find-note").hidden = !yes;
    $("rm-found").hidden = true;
    $("rm-found").replaceChildren();
  }

  // Names go to an outside server, so only on this button, never while typing.
  async function findPlace() {
    const name = $("rm-goto").value.trim();
    $("rm-pick-err").textContent = "";
    const done = sdrbox.running($("rm-find"), "Searching");
    let reply;
    try {
      const r = await api("/api/rfmap/place", {method: "POST", json: {name}});
      reply = await r.json();
      if (!r.ok) throw new Error(reply.detail || r.statusText);
    } catch (e) {
      $("rm-pick-err").textContent = "The search did not work: " + e.message;
      return;
    } finally {
      done();
    }
    if (!pick || $("rm-goto").value.trim() !== name) return;
    if (!reply.places.length) { $("rm-pick-err").textContent = `No place called “${name}” was found.`; return; }
    offerSearch(false);
    const credit = document.createElement("div");
    credit.className = "muted";
    credit.textContent = reply.credit;
    $("rm-found").append(...reply.places.map((p) => {
      const b = document.createElement("button");
      b.style.cssText = "display:block;margin:4px 0;text-align:left;white-space:normal";
      b.textContent = p.name + (p.kind ? ` (${p.kind})` : "");
      b.addEventListener("click", () => { offerSearch(false); setMark(p.lat, p.lon, true); });
      return b;
    }), credit);
    $("rm-found").hidden = false;
    $("rm-found").firstChild.focus();
  }

  async function startPick() {
    $("rm-pick-err").textContent = "";
    offerSearch(false);
    $("rm-goto").value = "";
    armClick(null);
    // On what the map shows; without one, where the box is.
    const from = map && map.source !== "demo" && (map.has_location || map.spot) ? current() : null;
    const j = await loadStations();
    const here = j && j.location, reason = j ? (j.editable ? null : j.reason) : null;
    const c = spot || (here ? [here.lat, here.lon] : null);
    pick = {...(from || {lat: c ? c[0] : 46.5, lon: c ? c[1] : 7.0, r: radiusM() * 1.15}), mark: null, who: "this box", radius: $("rm-radius").value};
    const settable = stations.filter((st) => st.settable);
    $("rm-who").innerHTML = [`<option value="this box">this box</option>`, ...settable.map((st) => `<option value="${esc(st.name)}">${esc(st.name)} (${esc(st.kind)})</option>`)].join("");
    $("rm-who-l").hidden = !settable.length;
    if (c) setMark(c[0], c[1]);
    else { $("rm-lat").value = ""; $("rm-lon").value = ""; }
    if (reason) $("rm-pick-err").textContent = "Can't save the box's position from here: " + reason + " (Map this spot still works).";
    $("rm-save").disabled = !!reason;
    $("rm-pick").hidden = false; $("rm-locate").hidden = true;
    updateTileTools();
    $("rm-canvas").style.cursor = "crosshair";
    $("rm-canvas").focus({preventScroll: true});
    $("rm-tip").hidden = true;
    queueDraw();
  }

  // quiet: another map is about to be loaded. Otherwise nothing has changed.
  function endPick(quiet) {
    if (!quiet) $("rm-radius").value = pick.radius;
    pick = null; gesture = null; pointers.clear();
    $("rm-pick").hidden = true; $("rm-locate").hidden = false;
    $("rm-canvas").style.cursor = "";
    $("rm-map-note").textContent = "";
    $("rm-legend").textContent = "";
    if (quiet) return queueDraw();
    checkTerrain();
    if (map) fill(); else draw();
  }

  // ---- mapping another spot than the box (a site to survey) ----
  let countryNote = "";  // whose frequencies count from the next start on, after a move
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
    const said = await r.json().catch(() => ({}));
    stations = said.stations || stations;
    if (who === "this box") countryNote = [(said.receiving || {}).after_restart, said.note].filter(Boolean).join(" ");
    endPick(who === "this box");
    if (who !== "this box") {  // the RF map is around the box: unchanged
      if (said.note) $("rm-note").textContent = said.note;
      return;
    }
    $("rm-demo").checked = false;
    spot = null; showSpot();
    load();  // the map around the new place
  }

  // ---- moving the map: the same everywhere, except that the picker takes the
  // plain wheel (outside it, the wheel scrolls the page) and a click for a mark ----
  function fraction(x, y) {
    const r = $("rm-canvas").getBoundingClientRect();
    return [(x - r.left) / r.width, (y - r.top) / r.height];
  }
  function placeAt([fx, fy]) {
    const b = shown();
    return {lat: b.north - fy * (b.north - b.south), lon: b.west + fx * (b.east - b.west)};
  }

  const pointers = new Map();
  let gesture = null, dragged = false;  // dragged: the last press moved the map, so its click means nothing
  function grip() {
    // One finger or the mouse: where it is. Two fingers: their middle and distance.
    const at = [...pointers.values()].slice(0, 2);
    const mid = [0, 1].map((k) => at.reduce((sum, q) => sum + q[k], 0) / at.length);
    return {mid, apart: at.length > 1 ? Math.hypot(at[0][0] - at[1][0], at[0][1] - at[1][1]) : 0};
  }
  function hold() { gesture = pointers.size ? {...grip(), start: {...current()}} : null; }

  $("rm-canvas").addEventListener("pointerdown", (ev) => {
    if (!current() || ev.button > 0) return;
    // A finger on the whole map scrolls the page: nothing to move yet.
    if (ev.pointerType === "touch" && !pick && !view) return;
    if (!pointers.size) dragged = false;
    pointers.set(ev.pointerId, [ev.clientX, ev.clientY]);
    hold();
  });
  $("rm-canvas").addEventListener("pointermove", (ev) => {
    if (!gesture || !pointers.has(ev.pointerId)) return;
    pointers.set(ev.pointerId, [ev.clientX, ev.clientY]);
    const now = grip();
    if (!dragged) {
      if (pointers.size < 2 && Math.hypot(now.mid[0] - gesture.mid[0], now.mid[1] - gesture.mid[1]) < 4) return;
      dragged = true;
      for (const id of pointers.keys()) try { $("rm-canvas").setPointerCapture(id); } catch { /* already lifted */ }
      $("rm-canvas").style.cursor = "grabbing";
    }
    moveView(gesture.start, now.apart ? gesture.apart / now.apart : 1, fraction(...gesture.mid), fraction(...now.mid));
  });
  function release(ev) {
    if (!pointers.delete(ev.pointerId)) return;
    if (pointers.size) { dragged = true; return hold(); }  // one finger of two: carry on with the other
    gesture = null;
    $("rm-canvas").style.cursor = pick || clickArmed ? "crosshair" : "";
    if (pick && !dragged && ev.type === "pointerup") {
      const at = placeAt(fraction(ev.clientX, ev.clientY));
      setMark(at.lat, at.lon);
    }
  }
  $("rm-canvas").addEventListener("pointerup", release);
  $("rm-canvas").addEventListener("pointercancel", release);
  $("rm-canvas").addEventListener("click", (ev) => {
    if (pick || dragged || !clickArmed || noClick()) return;
    const then = clickArmed;
    armClick(null);
    then(placeAt(fraction(ev.clientX, ev.clientY)));
  });
  $("rm-canvas").addEventListener("dblclick", (ev) => {
    if (clickArmed) return;
    ev.preventDefault();
    zoom(ev.shiftKey ? 2 : 1 / 2, fraction(ev.clientX, ev.clientY));
  });
  $("rm-canvas").addEventListener("wheel", (ev) => {
    if (!current() || !(pick || ev.ctrlKey || ev.metaKey)) return;
    ev.preventDefault();
    // Lines (Firefox) as pixels. A pinch on a touchpad arrives as Ctrl + small steps.
    const d = ev.deltaMode ? ev.deltaY * 33 : ev.deltaY;
    zoom(2 ** Math.max(-1, Math.min(1, d * (ev.ctrlKey && Math.abs(d) < 40 ? 0.015 : 0.005))), fraction(ev.clientX, ev.clientY));
  }, {passive: false});
  $("rm-canvas").addEventListener("keydown", (ev) => {
    if (ev.ctrlKey || ev.metaKey || ev.altKey || !current()) return;
    const step = {ArrowLeft: [0.2, 0], ArrowRight: [-0.2, 0], ArrowUp: [0, 0.2], ArrowDown: [0, -0.2]}[ev.key];
    if (step) moveView(current(), 1, [0.5, 0.5], [0.5 + step[0], 0.5 + step[1]]);
    else if (ev.key === "+" || ev.key === "=") zoom(1 / 2);
    else if (ev.key === "-" || ev.key === "_") zoom(2);
    else if (ev.key === "Home" || ev.key === "0") fitView();
    else if (ev.key === "Enter" && pick) setMark(pick.lat, pick.lon);
    else return;
    ev.preventDefault();
  });
  $("rm-workspace").addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape" || !pick) return;
    endPick();
    $("rm-locate").focus({preventScroll: true});
  });
  new ResizeObserver(queueDraw).observe($("rm-canvas"));
  window.addEventListener("sdrbox-theme", queueDraw);
  $("rm-view-go").addEventListener("click", mapView);
  $("rm-goto").addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter") return;
    const text = $("rm-goto").value.trim(), at = sdrboxPlace.parse(text);
    offerSearch(!at && text.length > 1);
    $("rm-pick-err").textContent = at ? "" : "These are not coordinates such as 46.51, 7.0, a locator such as JN36ml or a link from a map site.";
    if (at) setMark(at[0], at[1], true);
  });
  $("rm-goto").addEventListener("input", () => offerSearch(false));
  $("rm-find").addEventListener("click", findPlace);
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
  $("rm-zfit").addEventListener("click", fitView);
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
      pick.r = Math.min(pick.r, 1500);
      setMark(pos.coords.latitude, pos.coords.longitude, true);
    } catch (e) {
      if (unchanged()) $("rm-pick-err").textContent = e.message + " Click the map or enter coordinates.";
    } finally { $("rm-here").disabled = false; }
  });

  // [row, column] of the map's cell at a place, null outside the map.
  function cellAt({lat, lon}) {
    const b = map.bounds, n = map.cells;
    const i = Math.round((b.north - lat) / (b.north - b.south) * (n - 1)), j = Math.round((lon - b.west) / (b.east - b.west) * (n - 1));
    return i >= 0 && j >= 0 && i < n && j < n ? [i, j] : null;
  }

  // The hover box, beside the pointer and inside the map.
  function showTip(x, y, html) {
    const tip = $("rm-tip"), room = $("rm-stage");
    if (!html) { tip.hidden = true; return; }
    tip.innerHTML = html;
    tip.hidden = false;
    const w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = Math.max(0, x + 12 + w > room.clientWidth ? x - 12 - w : x + 12) + "px";
    tip.style.top = Math.max(0, y + 12 + h > room.clientHeight ? y - 12 - h : y + 12) + "px";
  }

  function wifiText(v) {
    if (v("wifi_counted") != null) return `${v("wifi_counted")}/km² (counted)`;
    if (v("wifi_per_km2") == null) return "not counted";
    return map.layers.wifi_counted ? `about ${v("wifi_per_km2")}/km² (typical here, not counted)` : `${v("wifi_per_km2")}/km²`;
  }

  // A level without its range would look surer than it is.
  function linesText(v) {
    const at = v("lines_db"), most = v("lines_high_db");
    if (!(at || most)) return "lines none";
    return `lines ${at ? `${at} dB on average` : "none"}${most ? `, up to ${most} dB in this cell` : ""}`;
  }

  function hoverText(x, y, at) {
    const dot = dotAt(x, y);
    if (dot) {
      const d = dot.pt, when = d.time ? sdrbox.when(d.time) : "";
      return `<b>Measured ${d.floor_db} dBFS</b> (${d.rel_db >= 0 ? "+" : ""}${d.rel_db} dB against the survey's median)<br>
        ${esc(hz(d.freq))} · ${esc(d.device)}${d.gain != null ? ` at gain ${d.gain}` : ""} · ${esc(d.source)}${d.simulated ? " · simulated" : ""}<br>
        <span class="muted">${esc(when)} · ${d.lat.toFixed(5)}, ${d.lon.toFixed(5)}</span>`;
    }
    const sites = repeaterMarks.filter(r => Math.hypot(r.x - x, r.y - y) <= 10);
    if (sites.length) {
      sites.sort((a, b) => (b.site.freq === map.freq) - (a.site.freq === map.freq));
      return esc(sites.slice(0, 6).map(({site}) => [site.name, site.freq ? site.freq / 1e6 + " MHz" : "amateur site", siteMode(site), siteSource(site)].filter(Boolean).join(" · ")).join(" / "));
    }
    const here = $("rm-overlay").checked ? stationsAt(x, y) : [];
    if (here.length) {
      return (here.length > 1 ? `<b>${here.length} stations here</b><br>` : "") +
        here.map((st) => `<b>${esc(st.name)}</b> <span class="muted">${esc(st.kind)}</span> ${st.lat.toFixed(5)}, ${st.lon.toFixed(5)}`).join("<br>");
    }
    const senders = masts.filter((m) => Math.hypot(m.x - x, m.y - y) <= 7).reverse();
    if (senders.length) {
      return senders.slice(0, 5).map(({e}) => `<b>${esc(e.name || MAST[e.kind] || e.kind || "Transmitter")}</b><br>${[e.name ? MAST[e.kind] || e.kind : "", e.info,
        e.eirp_dbm == null ? "" : `about ${Math.round(e.eirp_dbm)} dBm EIRP`, e.inband ? "in this band" : ""].filter(Boolean).map(esc).join(" · ")}`).join("<br>") +
        (senders.length > 5 ? `<br><span class="muted">and ${senders.length - 5} more here</span>` : "");
    }
    const cell = cellAt(at);
    if (!cell) return "";
    const [i, j] = cell, b = map.bounds, n = map.cells;
    const lat = b.north - (i / (n - 1)) * (b.north - b.south), lon = b.west + (j / (n - 1)) * (b.east - b.west);
    const v = (k) => map.layers[k]?.[i]?.[j];
    const show = (k, u) => (v(k) == null ? "none" : `${v(k)}${u}`);
    return `<b>${lat.toFixed(4)}, ${lon.toFixed(4)}</b><br>` + ($("rm-layer").value === "elevation_m"
      ? `Elevation ${v("elevation_m") == null ? "none" : units.tall(v("elevation_m"), (n) => (units.miles ? Math.round(n) : n))}`
      : `Score ${show("score", "")} · ${esc(map.categories[v("category")] || "")}<br>
      Noise ${show("noise_db", " dB")} (land use ${show("manmade_db", " dB")}, ${linesText(v)})<br>
      In band ${show("inband_dbm", " dBm")} · overload ${show("overload_dbm", " dBm")}<br>
      WiFi ${wifiText(v)}`);
  }

  $("rm-canvas").addEventListener("mousemove", (ev) => {
    if (!map || pick || gesture) return;
    const at = fraction(ev.clientX, ev.clientY), size = $("rm-canvas").clientWidth;
    showTip(at[0] * size, at[1] * size, hoverText(at[0] * size, at[1] * size, placeAt(at)));
  });
  $("rm-canvas").addEventListener("mouseleave", () => { $("rm-tip").hidden = true; });

  function fill() {
    const m = map;
    fillDirectory();
    fillProfile();
    $("rm-wifi-basis").textContent = wifiBasis(m.wifi);
    $("rm-shade-warning").textContent = m.terrain_warning || "";
    const terrain = m.terrain;
    $("rm-terrain-note").textContent = !terrain ? "" :
      !terrain.available_tiles ? "No local elevation tiles. Open Terrain tiles to download this area." :
      terrain.missing_tiles || terrain.missing_cells || terrain.has_voids
        ? `Partial terrain · ${terrain.missing_tiles} missing tiles · ${terrain.missing_cells} map cells without elevation. Shadows assume 0 m in gaps.`
        : `Elevation available · ${terrain.available_tiles} local tile${terrain.available_tiles === 1 ? "" : "s"}.`;
    $("rm-note").textContent = [m.note || (m.source === "demo" ? "Made-up demo town, not your surroundings." : ""), countryNote].filter(Boolean).join(" ");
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

  // What the WiFi numbers of this map rest on.
  function wifiBasis(w) {
    if (!w) return "";
    const places = [w.cells && `${w.cells} place${w.cells > 1 ? "s" : ""}`, w.tiles && `${w.tiles} WiGLE square${w.tiles > 1 ? "s" : ""}`].filter(Boolean);
    return places.length ? "counted in " + places.join(" and ") : w.basis === "estimated" ? "typical for the land use, not counted" : "no numbers here";
  }

  // What the noise of the lines and plants on this map rests on, and how sure it is.
  const BASIS = {formula: "formula", measured: "measured", limit: "limit only", guess: "rough guess"};
  function fillLines(m) {
    const rows = m.line_sources || [], c = (m.cells - 1) / 2;
    $("rm-lines").hidden = !rows.length;
    if (!rows.length) { $("rm-lines-table").innerHTML = ""; return; }
    const db = (v) => (v > 0 ? `${Math.round(v)} dB` : "below thermal");
    const range = (r) => (r.high_db > 0 ? `${Math.max(0, Math.round(r.low_db))} to ${Math.round(r.high_db)} dB` : "below thermal");
    const most = (r) => r.basis === "limit" ? `at most ${db(r.high_db)}` : r.peak_limit_db == null ? "not known" : `at most ${db(r.peak_limit_db)} in short peaks`;
    const land = m.layers.manmade_db?.[c]?.[c];
    $("rm-lines-about").textContent = `Estimates for ${hz(m.freq)} at ${rows[0].at_m} m, in dB above thermal noise.` +
      (land == null ? "" : ` The land use at the map centre makes ${Math.round(land)} dB.`);
    $("rm-lines-table").innerHTML = "<tr><th>Source</th><th>On this map</th><th>Estimate</th><th>Range</th><th>Upper bound</th><th>Rests on</th></tr>" +
      rows.map((r) => `<tr><td>${esc(r.label)}</td><td>${esc(r.count)}</td><td>${db(r.db)}</td><td>${range(r)}</td><td>${most(r)}</td>
        <td class="small" style="min-width:14em"><b>${esc(BASIS[r.basis] || r.basis)}</b>: ${esc(r.note)}</td></tr>`).join("");
  }

  function fillResults(m, ms) {
    fillLines(m);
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
    const w = m.wifi;
    const wifi = !w ? `${m.scene.wifi} WiFi cells in the data` : w.networks || w.tiles || w.cells
      ? `WiFi ${wifiBasis(w)}` : w.basis === "estimated" ? "WiFi typical for the land use" : "no WiFi numbers";
    $("rm-summary").innerHTML = `<b>${esc(hz(m.freq))}</b>: score at map centre <b>${m.here.score}</b>, noise ${m.here.noise_db} dB above thermal ·
      ${m.scene.emitters} transmitters, ${m.scene.lines} lines, ${m.scene.areas} built-up areas, ${esc(wifi)} ·
      <b>${ms.points.length}</b> measured point${ms.points.length === 1 ? "" : "s"} in this band${ms.used ? ` (${ms.used} shaping the map)` : ms.points.length ? " (one per radio and gain: two or more shape the map)" : ""}${ms.other_band ? `, ${ms.other_band} in other bands` : ""} ·
      <span class="muted">${esc(env)}</span>`;
    $("rm-sites").innerHTML = m.sites.length
      ? "<tr><th>#</th><th>Where</th><th>Score</th><th>Environment</th><th>Noise</th><th>Overload</th><th>In band</th></tr>" +
        m.sites.map((s, k) => `<tr data-site="${k}" style="cursor:pointer"><td><b>${k + 1}</b></td>
          <td class="small"><a href="https://www.openstreetmap.org/?mlat=${s.lat}&mlon=${s.lon}#map=15/${s.lat}/${s.lon}" target="_blank" rel="noopener noreferrer">${s.lat.toFixed(4)}, ${s.lon.toFixed(4)}</a></td>
          <td>${s.score.toFixed(2)}</td><td class="small">${esc(s.environment)}</td><td>${s.noise_db.toFixed(1)} dB${s.lines_high_db > s.noise_db + 3 ? ` <span class="small muted">up to ${Math.round(s.lines_high_db)} beside a line or plant</span>` : ""}</td><td>${s.overload_dbm.toFixed(1)} dBm</td>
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

  // What the kept lists are called, in the panel's own words.
  const KEPT = {transmitters: "transmitters", repeaters: "repeaters", opencellid: "OpenCelliD cells", wifi: "WiFi counts",
    wifi_tiles: "WiGLE squares"};

  // Official transmitter registers: offered where they apply, got whole on
  // request (so they learn no position), then kept.
  function showRegisters() {
    const rows = window.SDRBOX_REPLAY || $("rm-demo").checked ? [] : (data?.registers || []).filter((r) => r.here || r.kept);
    say("rm-registers", rows.map((r) => `<div class="row"><span>${esc(r.title)} <a href="${esc(r.link)}" target="_blank" rel="noopener noreferrer">${esc(r.credit.split(": ").pop())}</a>
      <span class="${r.stale ? "warn-text" : "muted"}">${r.kept ? `${esc(r.sites)} site${r.sites === 1 ? "" : "s"}, got ${esc(ago(r.age_days))}` : "not on the box"}</span></span>
      ${r.by_hand ? `<button class="small" data-by-hand="${esc(r.by_hand)}" title="No program can download it: open the link, get the files there and import them here">Import a file…</button>`
        : `<button class="small" data-register="${esc(r.id)}" title="Download the whole register once; nothing about this place is sent">${r.kept ? "Refresh" : "Get"}</button>`}
      ${r.kept ? `<button class="small" data-forget="${esc(r.id)}">Forget</button>` : ""}</div>`).join(""), true);
  }

  function showData() {
    showRegisters();
    const cov = map && map.data, has = map && (map.has_location || spot);
    if (has && !$("rm-demo").checked) $("rm-query").href = "/api/rfmap/query?" + where();
    else $("rm-query").removeAttribute("href");
    $("rm-fetch").disabled = !has || $("rm-demo").checked;
    $("rm-fetch").title = has ? "Ask OpenStreetMap (Overpass) once for the masts, power lines, railways and land use of this area; kept on the box"
      : "Set the box's position or pick a spot first";
    if (!data) { $("rm-data-text").textContent = "Could not read stored areas. Check the dashboard connection and sdrdsp installation."; return; }
    const n = data.areas.length, imp = Object.entries(data.imports || {}).filter(([, c]) => c);
    let text = n ? `Open data on the box: ${n} area${n > 1 ? "s" : ""}` : "No open data on the box yet";
    if (imp.length) text += (n ? ", " : " · imported: ") + imp.map(([k, c]) => `${c} ${KEPT[k] || k}`).join(", ");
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
          <td class="small">${esc(a.centre[0].toFixed(3))}, ${esc(a.centre[1].toFixed(3))}${a.radius_m ? ` · ${units.dist(a.radius_m / 1000)}` : ""} <span class="muted">${esc(a.source)}</span></td>
          <td class="small ${a.stale ? "warn-text" : ""}">${esc(ago(a.age_days))}</td>
          <td class="small">${a.counts.emitters} / ${a.counts.lines} / ${a.counts.areas}</td>
          <td><button class="small" data-forget="${esc(a.id)}">Forget</button></td></tr>`).join("") + "</table>"
      : `<div class="empty">No areas kept yet.</div>`) +
      (imp.length ? `<div style="margin-top:6px">Imported: ${imp.map(([k, c]) => `${c} ${esc(KEPT[k] || k)} <button class="small" data-forget="${esc(k)}">Forget</button>`).join(" · ")}</div>` : "") +
      (meas.count ? `<div style="margin-top:6px">Measured: ${meas.count} points${meas.simulated ? ` (${meas.simulated} simulated)` : ""} <a href="/api/rfmap/measurements.csv" download>CSV</a> <button class="small" data-forget="measurements">Forget all</button></div>` : "") +
      `<div class="muted" style="margin-top:4px">Kept in ${esc(data.folder)}.</div>`;
  }

  // Runs one change of the kept data; the button counts the seconds. Null when
  // it failed: `where` says why.
  async function dataCall(url, opts, busyText, button = $("rm-fetch"), where = "rm-data-err") {
    $(where).textContent = "";
    const stop = sdrbox.running ? sdrbox.running(button, busyText) : () => {};
    if (where === "rm-data-err") $("rm-data-text").textContent = busyText + "…";
    try {
      const r = await api(url, opts);
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { $(where).textContent = j.detail || r.statusText; return null; }
      return j;
    } catch (e) { $(where).textContent = "sdrbox did not answer: " + e.message; return null; }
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
      $("rm-note").textContent = `Imported ${j.added} ${j.kind} records (${j.total} kept).${j.left_out ? ` ${j.left_out} rows without a position or a clear frequency were left out.` : ""}`;
      load();
    }
  });
  async function forget(e) {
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
  }
  $("rm-areas").addEventListener("click", forget);
  $("rm-registers").addEventListener("click", async (e) => {
    const hand = e.target.closest("button[data-by-hand]");
    if (hand) {
      $("rm-import").hidden = false;
      $("rm-import-kind").value = hand.dataset.byHand;
      return $("rm-import-file").focus();
    }
    const b = e.target.closest("button[data-register]");
    if (!b) return forget(e);
    const j = await dataCall("/api/rfmap/register", {method: "POST", json: {id: b.dataset.register}}, "Getting the register", b);
    if (j) load();
  });

  // ---- WiFi: how many networks there are, never whose ----
  // The box's own card, or a WiGLE account. Both answer with numbers per place.
  let wifiCard = null, wigleSaved = null;
  function showWifi() {
    const real = !noClick(), busy = $("rm-wifi-live").getAttribute("aria-busy") === "true";
    $("rm-wifi-live").hidden = !!window.SDRBOX_REPLAY;
    $("rm-wifi-go").disabled = busy || !wifiCard?.available;
    $("rm-wifi-go").title = wifiCard?.why || "Listens for a few seconds with the WiFi card of the box itself, not of this device";
    say("rm-wifi-card", wifiCard && !wifiCard.available ? "This box cannot count: " + wifiCard.why : "");
    $("rm-wigle-go").disabled = busy || wigleSaved === null || !real;
    $("rm-wigle-go").title = real ? "" : "Set the box's position or pick a spot first";
    $("rm-wigle-account").hidden = wigleSaved === true;
    $("rm-wigle-forget").hidden = wigleSaved !== true;
  }
  async function checkWifi() {
    if (window.SDRBOX_REPLAY || !$("rm-wifi").open) return showWifi();
    const ask = (url) => api(url).then((r) => (r.ok ? r.json() : null)).catch(() => null);
    const [card, account] = await Promise.all([ask("/api/rfmap/wifi"), ask("/api/rfmap/wigle")]);
    wifiCard = card || {available: false, why: "sdrbox did not answer."};
    wigleSaved = account ? account.saved === true : null;
    showWifi();
  }
  async function wifiCall(button, busyText, url, json) {
    say("rm-wifi-status", "");
    $("rm-wifi-live").setAttribute("aria-busy", "true");
    showWifi();
    const j = await dataCall(url, {method: "POST", json}, busyText, button, "rm-wifi-err");
    $("rm-wifi-live").removeAttribute("aria-busy");
    showWifi();
    return j;
  }
  // Which networks the card cannot have heard, when the box could read its bands.
  function bandText(bands) {
    const deaf = ["2.4", "5", "6"].filter((b) => bands?.length && !bands.includes(b));
    if (!deaf.length) return "";
    return ` The card hears ${bands.join(" and ")} GHz${bands.length === 1 ? " only" : ""}: networks that only use ${deaf.join(" or ")} GHz are missing from the number.`;
  }
  async function countWifi(at) {
    const j = await wifiCall($("rm-wifi-go"), "Counting", "/api/rfmap/wifi", at);
    if (!j) return;
    say("rm-wifi-status", `${j.heard} network${j.heard === 1 ? "" : "s"} heard at ${j.position.lat.toFixed(5)}, ${j.position.lon.toFixed(5)}.`
      + (j.fresh === false ? " This is the card's last list, some minutes old: sdrbox may not ask it to look again (see the docs)." : "") + bandText(j.bands));
    load();
  }
  $("rm-wifi-go").addEventListener("click", async () => {
    const how = $("rm-wifi-where").value;
    $("rm-wifi-err").textContent = "";
    if (how === "box") return countWifi({});
    if (how === "click") {
      $("rm-wifi-err").textContent = noClick();
      if (noClick()) return;
      armClick((at) => countWifi({...at, source: "picked"}));
      return say("rm-wifi-status", "Click the map where the box is.");
    }
    try {
      const at = deviceFix(await sdrboxLocation.current());
      await countWifi(at);
    } catch (e) { $("rm-wifi-err").textContent = e.message + " You can click the map instead."; }
  });
  $("rm-wigle").addEventListener("submit", async (e) => {
    e.preventDefault();
    const at = where(), json = {lat: +at.get("lat"), lon: +at.get("lon"), radius: at.get("radius")};
    if (!wigleSaved) {
      Object.assign(json, {name: $("rm-wigle-name").value.trim(), token: $("rm-wigle-token").value.trim(), remember: $("rm-wigle-keep").checked});
      if (!json.name || !json.token) { $("rm-wifi-err").textContent = "Enter the API name and token of your WiGLE account."; return; }
    }
    const j = await wifiCall($("rm-wigle-go"), "Asking WiGLE", "/api/rfmap/wigle", json);
    if (!j) return checkWifi();
    const got = j.wigle;
    say("rm-wifi-status", `WiGLE knows ${got.networks} networks in ${got.tiles} of ${got.wanted} squares.`);
    $("rm-wifi-err").textContent = [got.error, j.remember_error].filter(Boolean).join(" ");
    if (json.remember) $("rm-wigle-token").value = "";
    await checkWifi();
    load();
  });
  $("rm-wigle-forget").addEventListener("click", async () => {
    const r = await api("/api/rfmap/wigle", {method: "DELETE"}).catch(() => null);
    $("rm-wifi-err").textContent = r?.ok ? "" : "Could not forget the account.";
    checkWifi();
  });
  $("rm-wifi").addEventListener("toggle", checkWifi);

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
    if ($("rm-terrain-area").value !== "map") params.set("radius", $("rm-terrain-area").value);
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
      : query ? `${target.get("lat")}, ${target.get("lon")} · ${units.dist(parseInt(target.get("radius"), 10))} radius`
      : "Choose Pick a spot, then Map this spot, or set the box position. Turn off the demo town.";
    $("rm-terrain-check").disabled = terrainBusy || !query;
    $("rm-terrain-fetch").disabled = terrainBusy || !terrainInfo?.missing;
    $("rm-terrain-clear").hidden = !terrainInfo?.removable;
    $("rm-terrain-clear").disabled = terrainBusy;
    // The coarse tiles of the 200 km around are for the 3D reception map only.
    $("rm-elevation").disabled = terrainBusy || !terrainInfo?.available || terrainInfo.cell_m === 90;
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
      if (download && j.available && j.cell_m !== 90) showElevation();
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
    feeds.forEach(feed => feed.check());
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
    const timer = setTimeout(() => ctl.abort(new DOMException("timeout", "TimeoutError")), 250000);  // its turn, then the calculation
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
      // This page did not cancel, or it would not be waiting for the answer.
      if (r.status === 499) return clearMap("Stopped from another page or a script. To get this map, press Show.");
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
      const area = [next.source === "demo", next.radius_m, ...(next.centre || [])].join();
      if (area !== mapped) view = null;
      mapped = area;
      map = next;
      map.cached = r.headers?.get("X-RFMap-Cache") === "hit";
      hiSite = -1;
      if ($("rm-survey").checked) loadSurvey();
      fill();
      checkTerrain();
      showWifi();
      loadData();
    } catch (e) {
      if (inflight !== ctl) return;
      clearMap(ctl.signal.aborted
        ? (ctl.signal.reason && ctl.signal.reason.name === "TimeoutError" ? "No map after 250 s: try less detail or without terrain." : "Cancelled.")
        : "sdrbox did not answer: " + e.message);
    } finally {
      if (!ctl.signal.aborted) stopProgress();
      if (inflight === ctl) inflight = null;
    }
  }

  // The box stops the calculation once no other page waits for the same map.
  function cancel() {
    if (inflight) inflight.abort();
  }

  $("rm-band").addEventListener("change", () => { if ($("rm-band").value) { $("rm-freq").value = $("rm-band").value; load(); } else $("rm-freq").focus(); });
  $("rm-freq").addEventListener("keydown", (e) => { if (e.key === "Enter") { $("rm-band").value = BANDS.some(([f]) => f === $("rm-freq").value.trim()) ? $("rm-freq").value.trim() : ""; load(); } });
  $("rm-go").addEventListener("click", load);
  $("rm-cancel").addEventListener("click", cancel);
  for (const id of ["rm-cells", "rm-demo", "rm-terrain"]) $(id).addEventListener("change", load);
  // While picking, the radius is the size of the dashed area: nothing to load.
  $("rm-radius").addEventListener("change", () => (pick ? queueDraw() : load()));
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
  $("rm-sites").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-site]"); if (tr && !e.target.closest("a")) showSite(+tr.dataset.site); });

  // A chosen quiet place is brought into view when a closer look left it out.
  function showSite(k) {
    hiSite = k;
    const s = map?.sites[k], b = s && view && !pick ? shown() : null;
    if (b && (s.lat > b.north || s.lat < b.south || s.lon < b.west || s.lon > b.east)) setView({...view, lat: s.lat, lon: s.lon});
    draw();
  }

  // What the map shows, for other scripts and the browser tests.
  sdrbox.rfmap = {
    view() {
      const v = current();
      return v ? {lat: v.lat, lon: v.lon, r: v.r, whole: !pick && !view, bounds: shown(), map: map?.bounds} : null;
    },
  };

  // Each section stays open or closed as it was left. On a phone the long ones
  // start closed, so the results are within reach.
  const OPEN_KEY = "sdrbox.rfmap.open";
  const open = (() => { try { return JSON.parse(localStorage.getItem(OPEN_KEY)) || {}; } catch { return {}; } })();
  const small = matchMedia("(max-width: 600px)").matches;
  for (const part of box.querySelectorAll("#rm-tools > details")) {
    if (small && ["rm-sec-display", "rm-sec-survey"].includes(part.id)) part.open = false;
    if (typeof open[part.id] === "boolean") part.open = open[part.id];
    part.querySelector("summary").addEventListener("click", () => {
      open[part.id] = !part.open;  // the click has not changed it yet
      try { localStorage.setItem(OPEN_KEY, JSON.stringify(open)); } catch { /* private mode */ }
    });
  }

  // The map is computed on demand (Show, or a change of band), not on every
  // live update: the first time the panel appears it shows the default band.
  let started = false;
  // The demo website has no open data of a real place: begin with the made-up town.
  if (window.SDRBOX_REPLAY) $("rm-demo").checked = true;
  sdrbox.panels.push({ render() { if (!started) { started = true; loadBasemap(); load(); } } });
})();
