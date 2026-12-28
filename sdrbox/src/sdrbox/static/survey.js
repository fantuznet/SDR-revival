// Antenna survey panel: which antenna hears how far, in which direction.
// The wizard asks, per radio, what to listen to (aircraft, ships, APRS, what
// already runs, or only a noise check) and about the antenna (all-round or
// directional, where it points, height, where it sits). The survey listens
// for the chosen time; the map fills in while it does. At the end: coverage
// per antenna from the decodes with a position, the best radio per
// direction, gaps with their likely cause, the radio horizon (and terrain
// skyline when tiles are on the box), a noise check per band, a comparison
// with the previous survey, and advice. A radio can also take every source in
// turn (aircraft, GPS, networks, FM, APRS, ..): what each of them says about the
// antenna is listed band by band (reachbands.js). Receive only.
//
// The form is built once and only rebuilt when the radios change; refreshes
// rewrite the progress and result parts.
(() => {
  const {esc, api, units} = sdrbox;
  const patch = (el, html) => (sdrbox.patch ? sdrbox.patch(el, html) : (el.innerHTML = html));
  const box = document.createElement("div");
  box.innerHTML = `<h2>Antenna survey <span class="sub">which antenna hears how far, and where · receive only</span></h2>
    <div class="card" id="sv-card" style="overflow-wrap:anywhere">
      <div class="small" id="sv-notes"></div>
      <details id="sv-wizard" open>
        <summary><b>New survey</b> <span class="muted small">answer a few questions about each radio and antenna, then listen</span></summary>
        <div style="overflow:auto;margin-top:6px"><table id="sv-radios" class="small"></table></div>
        <div class="row small" style="flex-wrap:wrap;align-items:center;gap:10px">
          <label>Name <input id="sv-name" placeholder="e.g. collinear on the roof" style="width:200px"></label>
          <label>Listen for <select id="sv-dur" aria-label="How long to listen"></select></label>
          <label title="Short noise check per band on each radio the survey frees (sdrdsp noisemap)"><input type="checkbox" id="sv-noise" checked> noise check</label>
          <label title="Start:stop in MHz (144:146, 430-440), one frequency (1090), or a band name (2m, gps); several with commas">extra bands <input id="sv-bands" placeholder="144:146, 430-440, 1090" style="width:170px" aria-label="Extra bands for the noise check"></label>
          <label title="Use local elevation tiles for the skyline out to ${units.dist(50)}"><input type="checkbox" id="sv-terrain" checked> terrain</label>
          <a id="sv-tiles" href="#rm-terrain-tools" hidden>Check terrain tiles (${units.dist(50)})</a>
          <label>compare with <select id="sv-compare" aria-label="Survey to compare with"></select></label>
          <button class="primary" id="sv-start">Start survey</button>
        </div>
        <details id="sv-presets-box" style="margin-top:6px"><summary class="small">Bands for the noise check <span class="muted" id="sv-presets-count"></span></summary>
          <div id="sv-presets" class="small" style="display:grid;gap:4px 14px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));margin-top:4px"></div>
          <div class="muted small">Each radio checks the bands it reaches; the band of its own job is always checked.</div></details>
        <div class="muted small" style="margin-top:6px">Aircraft (ADS-B) show the antenna best: they are in every direction. Ships only show where there is water,
          APRS only where there are stations. GPS satellites show which part of the sky an antenna sees (for satellite antennas).
          With "Every source in turn" one radio goes through all of them, and through repeaters, networks and FM transmitters, in rounds of about a quarter of an hour: the result says for each band what the antenna does there. A radio busy with another station is left alone unless you tick "take over"; that station is started again afterwards.</div>
      </details>
      <div class="err small" id="sv-err" role="alert" style="white-space:pre-wrap"></div>
      <div id="sv-progress"></div>
      <div id="sv-view" hidden>
        <div class="row small" style="flex-wrap:wrap;align-items:center;gap:10px;margin:8px 0 4px">
          <b id="sv-title"></b>
          <span id="sv-terrain-status" class="muted"></span>
          <a id="sv-json" hidden>Survey JSON (includes positions)</a>
        </div>
        <div id="sv-controls" class="row small" style="flex-wrap:wrap;align-items:center;gap:10px;margin-bottom:8px">
          <label>Coverage <select id="sv-receiver" aria-label="Coverage by receiver"></select></label>
          <label><input type="checkbox" id="sv-expand"> large map</label>
          <label><input type="checkbox" id="sv-map" checked> street map under it</label>
          <label><input type="checkbox" id="sv-sectors" checked> direction ring</label>
          <label><input type="checkbox" id="sv-before"> previous survey (dashed)</label>
          <button id="sv-csv" class="small">Sectors CSV</button>
          <span class="muted" id="sv-mapnote" role="status"></span>
        </div>
        <div style="display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));align-items:start">
          <div id="sv-chart" style="position:relative;width:100%;max-width:1100px;justify-self:center">
            <canvas id="sv-canvas" aria-label="Coverage by bearing and distance. See Every direction for the table." width="560" height="560" style="width:100%;height:auto;display:block;border-radius:8px;background:var(--bg)"></canvas>
            <div id="sv-tip" class="small" hidden style="position:absolute;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:6px 8px;max-width:280px;box-shadow:0 2px 6px rgb(0 0 0 / .15)"></div>
            <div id="sv-legend" class="small" style="margin-top:4px"></div>
            <div id="sv-attrib" class="muted small" style="text-align:right"></div>
          </div>
          <div id="sv-result" class="small" style="min-width:0;overflow:auto"></div>
        </div>
        <div id="sv-each" class="small" hidden></div>
      </div>
      <h3>Earlier surveys</h3>
      <div style="max-height:220px;overflow:auto"><table id="sv-list" class="small"></table></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  // A question for each radio fills several screens of a phone: there the form waits to be opened.
  if (matchMedia("(max-width: 600px)").matches) $("sv-wizard").open = false;
  let ov = null, shown = null, shownId = null, radiosKey = "", last = 0, before = null, compareChosen = "auto";
  const mappedRadios = () => shown.receivers.filter((r) => !$("sv-receiver").value || r.device === $("sv-receiver").value);

  const VERDICT = {good: "ok", fair: "warn", poor: "fail", "no data": ""};
  const when = (t) => sdrbox.when(t, {none: ""});
  const mins = (s) => (s >= 3600 ? `${(s / 3600).toFixed(s % 3600 ? 1 : 0)} h` : s >= 60 ? `${Math.round(s / 60)} min` : `${s} s`);
  const first = (s) => s[0].toUpperCase() + s.slice(1);
  const km = (v) => (v == null ? "—" : units.dist(v, 0));
  const area = (km2) => units.area(km2, (v) => Math.round(v).toLocaleString());
  async function detail(r) { try { return (await r.json()).detail || r.statusText; } catch { return r.statusText; } }

  // ---- the wizard ----
  // What the form holds now: a rebuild (a station started or stopped on a
  // radio) keeps the answers being typed instead of going back to the last ones.
  let draft = null;
  function remembered(dev) {
    if (draft && draft.has(dev)) return draft.get(dev);
    const rows = (ov.last_setup && ov.last_setup.receivers) || [];
    return rows.find((r) => r.device === dev);
  }

  const pathLabels = {input: "Input / port", feed: "Feed line", filter: "Filter", gain_db: "External gain (dB)", calibration: "Calibration ID"};
  function pathForm(r, k, path = {}) {
    const choices = ov.receive_inputs?.[r.driver] || [];
    const list = `sv-inputs-${k}`;
    const fields = Object.entries(pathLabels).map(([key, label]) => {
      const attrs = key === "gain_db" ? 'inputmode="decimal"' : key === "input" && choices.length ? `list="${list}"` : "";
      return `<div><label>${label}<br><input class="sv-path-${key}" maxlength="64" ${attrs} style="width:180px" value="${esc(path[key] ?? "")}"></label></div>`;
    }).join("");
    return `<details class="sv-path" style="max-width:220px"><summary>Receive path (optional)</summary>
      <div class="muted">Notes only. Confirm the actual wiring before each run. No hardware settings change.</div>
      ${fields}<datalist id="${list}">${choices.map((v) => `<option value="${esc(v)}"></option>`).join("")}</datalist></details>`;
  }

  function radioRow(r, k) {
    const prev = remembered(r.device) || {};
    const ant = prev.antenna || {};
    const busy = r.running.filter((j) => j.state !== "stopped");
    const busyText = busy.length ? busy.map((j) => `${esc(j.station)}${j.kind && j.kind !== j.station ? ` (${esc(j.kind)})` : ""}`).join(", ") : "free";
    const jobOpts = Object.entries(ov.jobs).map(([id, label]) => {
      const can = r.can[id];
      const off = can && !can.ok;
      const sel = (prev.job || (busy.some((j) => ["adsb", "ais", "aprs"].includes(j.kind)) ? "running" : "adsb")) === id;
      return `<option value="${id}" ${off ? "disabled" : ""} ${sel && !off ? "selected" : ""} title="${esc(off ? can.why : "")}">${esc(label)}${off ? " · " + esc(can.why) : ""}</option>`;
    }).join("");
    const types = Object.entries(ov.antenna_types).map(([id, t]) => `<option value="${id}" ${(ant.type || "collinear") === id ? "selected" : ""}>${esc(t.label)}</option>`).join("");
    const places = Object.entries(ov.places).map(([id, l]) => `<option value="${id}" ${(ant.place || "outdoor-high") === id ? "selected" : ""}>${esc(l)}</option>`).join("");
    const val = (v) => (v == null ? "" : esc(String(v)));
    const picked = new Set(prev.sources || Object.keys(ov.sources).filter((id) => ov.sources[id].usual));
    const sources = Object.entries(ov.sources).map(([id, s]) => {
      const t = r.turns[id];
      return `<div><label ${t.ok ? "" : `class="muted" title="${esc(t.why)}"`}><input type="checkbox" class="sv-source" value="${id}" ${picked.has(id) && t.ok ? "checked" : ""} ${t.ok ? "" : "disabled"}> ${esc(first(s.label))}${t.ok ? "" : ` · ${esc(t.why)}`}</label></div>`;
    }).join("");
    return `<tr data-dev="${esc(r.device)}">
      <td><label><input type="checkbox" class="sv-use" ${!prev.off && (prev.device || !ov.last_setup) ? "checked" : ""} ${r.problem ? "disabled" : ""}> <b>${esc(r.device)}</b></label>
        <div class="muted">${esc(r.driver)}${r.problem ? " · " + esc(r.problem) : ""}</div><div class="muted">now: ${busyText}</div>
        ${busy.length ? `<label title="Stop ${esc(busyText)} for the survey and start it again afterwards"><input type="checkbox" class="sv-take" ${prev.take_over ? "checked" : ""}> take over</label>` : ""}
        ${r.bias_tee ? '<div class="note warn">Noise check uses antenna DC. Check the load before starting.</div>' : ""}</td>
      <td data-label="Listens to"><select class="sv-job" aria-label="What ${esc(r.device)} listens to" style="max-width:220px">${jobOpts}</select>
        <details class="sv-turns" hidden style="max-width:260px"><summary></summary>${sources}</details></td>
      <td data-label="Antenna"><select class="sv-type" aria-label="Antenna type on ${esc(r.device)}" style="max-width:270px">${types}</select>
        <div><input class="sv-label" placeholder="antenna name (optional)" aria-label="Name of the antenna on ${esc(r.device)} (optional)" value="${val(ant.label && ant.label !== (ov.antenna_types[ant.type] || {}).label ? ant.label : "")}" style="width:180px"></div>
        ${pathForm(r, k, ant.receive_path)}</td>
      <td class="sv-dir" data-label="Direction"><label>points <input class="sv-heading" inputmode="decimal" value="${val(ant.heading)}" placeholder="°" style="width:52px" aria-label="Heading in degrees from north"></label>
        <label>beam <input class="sv-beam" inputmode="decimal" value="${val(ant.beamwidth)}" placeholder="°" style="width:46px" aria-label="Beamwidth in degrees"></label></td>
      <td data-label="Height"><label><input class="sv-height" inputmode="decimal" value="${val(ant.height_m ?? 5)}" style="width:48px" aria-label="Height above ground in metres"> m</label></td>
      <td data-label="Where"><select class="sv-place" aria-label="Where the antenna sits" style="max-width:250px">${places}</select></td>
    </tr>`;
  }

  function syncDirectional(tr) {
    const t = ov.antenna_types[tr.querySelector(".sv-type").value];
    const dir = t && t.pattern === "directional";
    tr.querySelector(".sv-dir").style.visibility = dir ? "visible" : "hidden";
    const beam = tr.querySelector(".sv-beam");
    if (dir && !beam.value && t.beamwidth) beam.placeholder = `${t.beamwidth}°`;
    // A long choice may be cut off in a narrow select: the full text on hover.
    for (const sel of tr.querySelectorAll("select")) sel.title = sel.selectedOptions[0]?.textContent || "";
  }

  // Which sources take turns: asked only for a radio that takes them all.
  function syncTurns(tr) {
    const turns = tr.querySelector(".sv-turns"), all = [...turns.querySelectorAll(".sv-source:enabled")];
    turns.hidden = tr.querySelector(".sv-job").value !== "all";
    turns.querySelector("summary").textContent = `${all.filter((c) => c.checked).length} of ${all.length} sources`;
  }

  // The Direction column only when one of the antennas is directional.
  function syncDirectionColumn() {
    const rows = [...$("sv-radios").querySelectorAll("tr[data-dev]")];
    const any = rows.some((tr) => ov.antenna_types[tr.querySelector(".sv-type").value]?.pattern === "directional");
    for (const el of $("sv-radios").querySelectorAll(".sv-dir, .sv-dir-h")) el.hidden = !any;
  }

  function buildWizard() {
    const key = JSON.stringify(ov.radios.map((r) => [r.device, r.driver, r.problem, r.bias_tee, r.running.map((j) => j.station + j.state)]));
    if (key === radiosKey) return;
    const first = !radiosKey;
    radiosKey = key;
    if (!first) {
      draft = new Map();
      $("sv-radios").querySelectorAll("tr[data-dev]").forEach((tr) => draft.set(tr.dataset.dev, {off: true}));
      for (const r of answers(true).receivers) draft.set(r.device, r);
    }
    $("sv-radios").innerHTML = ov.radios.length
      ? `<tr><th>Radio</th><th>Listens to</th><th>Antenna</th><th class="sv-dir-h">Direction</th><th>Height</th><th>Where</th></tr>` + ov.radios.map(radioRow).join("")
      : `<tr><td class="empty">No radios in the stations file.</td></tr>`;
    $("sv-radios").querySelectorAll("tr[data-dev]").forEach((tr) => {
      syncDirectional(tr);
      syncTurns(tr);
      tr.querySelector(".sv-turns").addEventListener("change", () => syncTurns(tr));
      tr.querySelector(".sv-job").addEventListener("change", () => syncTurns(tr));
      tr.querySelector(".sv-type").addEventListener("change", () => { syncDirectional(tr); syncDirectionColumn(); });
      for (const sel of tr.querySelectorAll(".sv-job, .sv-place")) sel.addEventListener("change", () => syncDirectional(tr));
    });
    if (ov.radios.length) syncDirectionColumn();
    if (first) {
      const ls = ov.last_setup || {};
      const durs = ov.durations.map((s) => `<option value="${s}" ${(ls.duration_s || (ov.demo ? 60 : 900)) === s ? "selected" : ""}>${mins(s)}</option>`).join("");
      $("sv-dur").innerHTML = durs;
      if (ls.noise_bands) $("sv-bands").value = ls.noise_bands;
      const picked = new Set(ls.noise_presets || []);
      const groups = {};
      for (const [id, b] of Object.entries(ov.noise_bands)) (groups[b.group] = groups[b.group] || []).push([id, b]);
      $("sv-presets").innerHTML = Object.entries(groups).map(([g, list]) => `<div><b>${esc(g)}</b>${list.map(([id, b]) =>
        `<div><label><input type="checkbox" class="sv-preset" value="${esc(id)}" ${picked.has(id) ? "checked" : ""}> ${esc(b.label)}</label></div>`).join("")}</div>`).join("");
      const count = () => { const n = $("sv-presets").querySelectorAll(".sv-preset:checked").length; $("sv-presets-count").textContent = n ? `(${n} picked)` : ""; };
      $("sv-presets").addEventListener("change", count);
      count();
      if (ls.noise === false) $("sv-noise").checked = false;
      if (ls.terrain === false) $("sv-terrain").checked = false;
    }
  }

  // all: also the unticked radios (to keep what was typed for them).
  function answers(all = false) {
    const receivers = [];
    $("sv-radios").querySelectorAll("tr[data-dev]").forEach((tr) => {
      const off = !tr.querySelector(".sv-use").checked;
      if (off && !all) return;
      const q = (c) => tr.querySelector(c);
      const t = q(".sv-type").value, dir = ov.antenna_types[t].pattern === "directional";
      receivers.push({
        ...(off ? {off: true} : {}),
        device: tr.dataset.dev,
        job: q(".sv-job").value,
        ...(q(".sv-job").value === "all" ? {sources: [...tr.querySelectorAll(".sv-source:checked")].map((c) => c.value)} : {}),
        take_over: !!(q(".sv-take") && q(".sv-take").checked),
        antenna: {
          type: t,
          label: q(".sv-label").value.trim() || undefined,
          receive_path: Object.fromEntries(Object.keys(pathLabels).map((key) => [key, q(`.sv-path-${key}`).value.trim()]).filter(([, v]) => v)),
          heading: dir || all ? q(".sv-heading").value.trim() : undefined,
          beamwidth: dir || all ? q(".sv-beam").value.trim() || undefined : undefined,
          height_m: q(".sv-height").value.trim(),
          place: q(".sv-place").value,
        },
      });
    });
    return {
      name: $("sv-name").value.trim(),
      duration_s: +$("sv-dur").value,
      noise: $("sv-noise").checked,
      noise_bands: $("sv-bands").value.trim(),
      noise_presets: [...$("sv-presets").querySelectorAll(".sv-preset:checked")].map((c) => c.value),
      terrain: $("sv-terrain").checked,
      compare: $("sv-compare").value || "auto",
      receivers,
    };
  }

  // ---- the map: equirectangular around the box, km from the centre ----
  let basemap = null;
  const tiles = new Map();
  const tileLon = (x, z) => x / 2 ** z * 360 - 180;
  const tileLat = (y, z) => Math.atan(Math.sinh(Math.PI * (1 - 2 * y / 2 ** z))) * 180 / Math.PI;

  function proj(home, reachKm, size) {
    const c = size / 2, pxKm = (c - 14) / reachKm, cosl = Math.cos(home.lat * Math.PI / 180);
    return {
      pxKm,
      x: (lon) => c + (lon - home.lon) * 111.32 * cosl * pxKm,
      y: (lat) => c - (lat - home.lat) * 110.57 * pxKm,
      polar: (brg, d) => [c + Math.sin(brg * Math.PI / 180) * d * pxKm, c - Math.cos(brg * Math.PI / 180) * d * pxKm],
      bounds: {north: home.lat + c / pxKm / 110.57, south: home.lat - c / pxKm / 110.57,
        west: home.lon - c / pxKm / (111.32 * cosl), east: home.lon + c / pxKm / (111.32 * cosl)},
    };
  }

  // Resize, receiver selection and tile completion can coincide. Draw once
  // per frame and request only the tiles still visible on the next frame.
  let frame = 0, loading = 0;
  const MAX_LOADING = 4, MAX_TILES = 96, MAX_CANVAS = 2048;
  function scheduleDraw() {
    if (!frame) frame = requestAnimationFrame(() => { frame = 0; draw(); });
  }

  function tile(z, x, y) {
    const key = `${z}/${x}/${y}`;
    let t = tiles.get(key);
    if (t && !(t.state === "none" && Date.now() - t.at > 60000)) return t;
    if (loading >= MAX_LOADING) return {state: "loading"};
    loading++;
    t = {state: "loading"};
    tiles.set(key, t);
    if (tiles.size > MAX_TILES) {
      const oldest = tiles.keys().next().value;
      tiles.get(oldest).img?.close();
      tiles.delete(oldest);
    }
    api("/api/basemap/" + key)
      .then(async (r) => {
        if (r.status !== 200) throw new Error("no tile");
        t.img = await createImageBitmap(await r.blob(), {resizeWidth: 256, resizeHeight: 256});
        t.state = "ok";
      })
      .catch(() => { t.state = "none"; t.at = Date.now(); })
      .finally(() => { loading--; if (tiles.get(key) !== t) t.img?.close(); scheduleDraw(); });
    return t;
  }

  function drawTiles(ctx, size, p) {
    if (!basemap || !basemap.enabled) return basemap ? "Map tiles are off on this box (sdrbox serve --map-tiles)." : "";
    const b = p.bounds, maxZ = basemap.max_zoom ?? 19;
    let z = Math.max(1, Math.min(maxZ, Math.ceil(Math.log2(360 * size / ((b.east - b.west) * 256)))));
    let list;
    for (;;) {
      const n = 2 ** z, lim = (v) => Math.max(0, Math.min(n - 1, v));
      const ty = (lat) => { const r = lat * Math.PI / 180; return lim(Math.floor((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2 * n)); };
      const x0 = lim(Math.floor((b.west + 180) / 360 * n)), x1 = lim(Math.floor((b.east + 180) / 360 * n));
      const y0 = ty(b.north), y1 = ty(b.south);
      if ((x1 - x0 + 1) * (y1 - y0 + 1) <= 36 || z <= 1) {
        list = [];
        for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) list.push([z, x, y]);
        break;
      }
      z--;
    }
    let drawn = 0, waiting = 0;
    ctx.save();
    ctx.globalAlpha = 0.55;
    for (const [tz, x, y] of list) {
      const t = tile(tz, x, y);
      if (t.state === "loading") { waiting++; continue; }
      if (t.state !== "ok") continue;
      const x0 = p.x(tileLon(x, tz)), x1 = p.x(tileLon(x + 1, tz)), y0 = p.y(tileLat(y, tz)), y1 = p.y(tileLat(y + 1, tz));
      ctx.drawImage(sdrboxTheme.tile(t.img), x0, y0, x1 - x0, y1 - y0);
      drawn++;
    }
    ctx.restore();
    $("sv-attrib").innerHTML = drawn && basemap.attribution ? "Map " + basemap.attribution : "";
    return waiting ? "Loading the map…" : drawn ? "" : "No map tiles here (offline, or not cached yet).";
  }

  function polyline(ctx, p, ring) {
    ctx.beginPath();
    ring.forEach(([la, lo], k) => (k ? ctx.lineTo(p.x(lo), p.y(la)) : ctx.moveTo(p.x(lo), p.y(la))));
    ctx.closePath();
  }

  function draw() {
    const res = shown;
    if (!res || !res.receivers || !res.receivers.length) { $("sv-legend").innerHTML = ""; return; }
    const cv = $("sv-canvas"), ctx = cv.getContext("2d"), size = cv.clientWidth;
    if (size < 60) return;
    const pixels = Math.min(MAX_CANVAS, Math.round(size * (window.devicePixelRatio || 1)));
    if (cv.width !== pixels) cv.width = cv.height = pixels;
    ctx.setTransform(pixels / size, 0, 0, pixels / size, 0, 0);
    ctx.clearRect(0, 0, size, size);
    const radios = mappedRadios();
    const previous = (before?.receivers || []).filter((r) => radios.some((now) => now.device === r.device));
    $("sv-before").disabled = !previous.length;
    let reach = 10;
    for (const r of radios) for (const s of r.sectors) reach = Math.max(reach, s.range_km || 0);
    if ($("sv-before").checked) for (const r of previous) reach = Math.max(reach, r.reach);
    reach *= 1.08;
    const p = proj(res.home, reach, size), c = size / 2;
    $("sv-attrib").textContent = "";
    $("sv-mapnote").textContent = !$("sv-map").checked ? "" : res.demo ? "No street map under made-up traffic." : drawTiles(ctx, size, p);
    // range rings
    const {name, km: unit} = units.far;
    const rings = [1, 2, 5, 10, 25, 50, 100, 150, 200, 300, 400, 600, 800].filter((n) => n * unit < reach).slice(-4);
    ctx.strokeStyle = "rgba(128,128,128,.45)"; ctx.fillStyle = "rgba(128,128,128,.9)"; ctx.lineWidth = 1;
    ctx.font = "11px sans-serif"; ctx.textAlign = "left"; ctx.textBaseline = "bottom";
    for (const n of rings) {
      const k = n * unit;
      ctx.beginPath(); ctx.arc(c, c, k * p.pxKm, 0, 2 * Math.PI); ctx.stroke();
      ctx.fillText(`${n} ${name}`, c + 3, c - k * p.pxKm - 1);
    }
    for (const [lbl, b] of [["N", 0], ["E", 90], ["S", 180], ["W", 270]]) {
      const [x, y] = p.polar(b, reach * 0.97);
      ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.fillText(lbl, x, y);
    }
    // direction ring: composite status per sector, just inside the edge
    const ring = radios.length === 1 ? radios[0] : res.composite;
    if ($("sv-sectors").checked && ring) {
      const r0 = c - 12, r1 = c - 4;
      for (const s of ring.sectors) {
        const a0 = (s.from_deg - 90) * Math.PI / 180, a1 = (s.to_deg - 90) * Math.PI / 180;
        ctx.beginPath(); ctx.arc(c, c, r1, a0, a1); ctx.arc(c, c, r0, a1, a0, true); ctx.closePath();
        ctx.fillStyle = ov.status_colours[s.status] || "#999"; ctx.fill();
      }
    }
    // the previous survey, dashed
    if ($("sv-before").checked && previous.length) {
      ctx.setLineDash([6, 4]); ctx.lineWidth = 1.5;
      for (const r of previous) { ctx.strokeStyle = r.colour; polyline(ctx, p, r.polygon); ctx.stroke(); }
      ctx.setLineDash([]);
    }
    // each receiver: filled outline through its furthest target per sector
    for (const r of radios) {
      if (!r.decodes) continue;
      polyline(ctx, p, r.polygon);
      ctx.globalAlpha = 0.16; ctx.fillStyle = r.colour; ctx.fill();
      ctx.globalAlpha = 1; ctx.strokeStyle = r.colour; ctx.lineWidth = 2; ctx.stroke();
      // a directional antenna: where it is said to point (dotted) and where it hears best
      const pat = r.pattern || {};
      const arrow = (brg, dash) => {
        const [x, y] = p.polar(brg, reach * 0.45);
        ctx.setLineDash(dash); ctx.beginPath(); ctx.moveTo(c, c); ctx.lineTo(x, y); ctx.stroke(); ctx.setLineDash([]);
      };
      if (r.antenna.pattern === "directional") {
        ctx.lineWidth = 2;
        if (pat.declared_heading != null) arrow(pat.declared_heading, [2, 4]);
        if (pat.heading_deg != null) arrow(pat.heading_deg, []);
      }
    }
    // the box
    ctx.strokeStyle = sdrboxTheme.ink; ctx.lineWidth = 2.5;
    ctx.beginPath(); ctx.moveTo(c - 7, c); ctx.lineTo(c + 7, c); ctx.moveTo(c, c - 7); ctx.lineTo(c, c + 7); ctx.stroke();
    $("sv-legend").innerHTML = radios.map((r) =>
      `<span style="display:inline-block;max-width:100%;padding-right:12px"><span style="display:inline-block;width:12px;height:4px;background:${r.colour};vertical-align:middle"></span> ${esc(r.device)} <span class="muted">${esc(r.antenna.label)}</span></span>`).join("") +
      ($("sv-sectors").checked ? `<div class="muted">Edge ring: ${Object.entries({good: "normal", weak: "short", silent: "nothing heard", few: "too few", none: "no traffic"})
        .map(([k, l]) => `<span style="display:inline-block;width:10px;height:10px;background:${ov.status_colours[k]};margin:0 3px 0 8px"></span>${l}`).join("")}</div>` : "");
  }

  new ResizeObserver(scheduleDraw).observe($("sv-canvas"));
  window.addEventListener("sdrbox-theme", scheduleDraw);
  $("sv-canvas").addEventListener("pointermove", showBearing);
  $("sv-canvas").addEventListener("pointerdown", showBearing);
  function showBearing(ev) {
    const tip = $("sv-tip");
    if (!shown || !shown.receivers || !shown.receivers.length) { tip.hidden = true; return; }
    const cv = $("sv-canvas"), rect = cv.getBoundingClientRect(), k = cv.width / rect.width;
    const x = (ev.clientX - rect.left) * k - cv.width / 2, y = cv.height / 2 - (ev.clientY - rect.top) * k;
    const brg = (Math.atan2(x, y) * 180 / Math.PI + 360) % 360, i = Math.floor(brg / shown.step_deg) % shown.receivers[0].sectors.length;
    const s0 = shown.receivers[0].sectors[i];
    tip.innerHTML = `<b>${s0.from_deg}-${s0.to_deg}°</b><br>` + mappedRadios().map((r) => {
      const s = r.sectors[i];
      return `<span style="color:${r.colour}">■</span> ${esc(r.device)}: ${km(s.range_km)}${s.expected_km ? ` of ${km(s.expected_km)} horizon` : ""} · ${s.targets} heard · ${esc(s.status)}${s.skyline_deg != null ? ` · skyline ${s.skyline_deg}°` : ""}`;
    }).join("<br>");
    tip.hidden = false;
    tip.style.left = Math.max(0, Math.min(ev.clientX - rect.left + 12, rect.width - tip.offsetWidth)) + "px";
    tip.style.top = Math.max(0, Math.min(ev.clientY - rect.top + 12, rect.height - tip.offsetHeight)) + "px";
  }
  $("sv-canvas").addEventListener("mouseleave", () => { $("sv-tip").hidden = true; });
  $("sv-expand").addEventListener("change", () => {
    $("sv-chart").style.gridColumn = $("sv-expand").checked ? "1 / -1" : "";
    $("sv-result").style.gridColumn = $("sv-chart").style.gridColumn;
  });
  for (const id of ["sv-map", "sv-sectors", "sv-before", "sv-receiver"]) $(id).addEventListener("change", () => {
    $("sv-tip").hidden = true;
    draw();
  });
  $("sv-compare").addEventListener("change", () => { compareChosen = $("sv-compare").value; });
  $("sv-tiles").addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const area = $("rm-terrain-area"), tools = $("rm-terrain-tools");
    if (!tools || !area) return;
    if (!area.disabled) {
      area.value = "50k";
      area.dispatchEvent(new Event("change"));
    }
    tools.open = true;
  });

  // Keep coordinates and target identities out of the sector table. Quote text
  // and guard spreadsheet formula prefixes, including user-supplied labels.
  $("sv-csv").addEventListener("click", () => {
    if (!shown?.id) return;
    const fields = ["from_deg", "to_deg", "n", "targets", "range_km", "expected_km",
      "horizon_pct", "rssi_median", "skyline_deg", "status"];
    const cell = (v) => {
      if (v == null || typeof v === "number") return v ?? "";
      const s = String(v);
      return '"' + (/^\s*[=+@-]|^[\t\r\n]/.test(s) ? "'" : "") + s.replaceAll('"', '""') + '"';
    };
    const rows = [["survey", "demo", "receiver", "antenna", "traffic", ...fields].join(",")];
    let chars = 0;
    for (const r of mappedRadios()) {
      const base = [shown.id, shown.demo, r.device, r.antenna.label, Object.keys(r.kinds).join(" ")];
      for (const s of r.sectors) {
        const line = [...base, ...fields.map((f) => s[f])].map(cell).join(",");
        chars += line.length + 2;
        if (chars > 1024 * 1024) {
          $("sv-err").textContent = "This CSV exceeds one million characters. Select one receiver or download the survey JSON.";
          return;
        }
        rows.push(line);
      }
    }
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([rows.join("\r\n") + "\r\n"], {type: "text/csv;charset=utf-8"}));
    link.download = `survey-${shown.id}-sectors.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 0);
  });

  // ---- result text ----
  function noiseRows(noise) {
    return (noise || []).map((n) => n.error ? `<div class="muted">noise: ${esc(n.error)}</div>`
      : `<div>noise ${(n.band[0] / 1e6).toFixed(1)}-${(n.band[1] / 1e6).toFixed(1)} MHz: floor ${esc(n.floor_db)} dBFS · ${esc(n.signals)} signals · gain ${esc(n.gain)}${n.gain_stages ? ` (${esc(n.gain_stages.replaceAll(",", " "))})` : ""}${n.rate ? " · " + n.rate / 1e6 + " MS/s" : ""}${n.bias_tee == null ? "" : " · bias tee " + (n.bias_tee ? "on" : "off")}${n.adc_limited ? ` · <span class="muted">the radio's own floor, not the antenna's</span>` : ""}${n.clip_pct >= 0.01 ? ` · <b style="color:var(--fail)">clipping ${esc(n.clip_pct)} %</b>` : ""}</div>`).join("");
  }

  function receiverCard(r, noise) {
    const pat = r.pattern || {}, ant = r.antenna;
    const kinds = Object.entries(r.kinds).map(([k, n]) => `${n} ${k}`).join(", ") || "nothing";
    const dir = ant.pattern === "directional"
      ? `said to point ${ant.heading}°, hears best toward ${pat.heading_deg ?? "?"}°${pat.offset_deg != null ? ` (${pat.offset_deg > 0 ? "+" : ""}${pat.offset_deg}°)` : ""}, front/back ${pat.front_back ?? "—"}×`
      : pat.heading_deg != null ? `leans toward ${pat.heading_deg}° (${Math.round((pat.lean || 0) * 100)} %)` : "";
    const nz = noiseRows(noise);
    return `<div class="job" style="margin:6px 0;border-left:4px solid ${r.colour}">
      <div><span class="dot ${VERDICT[r.verdict] || ""}" style="display:inline-block"></span> <b>${esc(r.device)}</b> · ${esc(r.verdict)}
        <span class="muted">· ${esc(ant.label)}, ${ant.height_m} m, ${esc((ov.places[ant.place] || "").toLowerCase())}</span></div>
      <div>${kinds} · ${r.targets} targets · furthest ${km(r.furthest_km)} · median ${km(r.median_km)} · ${area(r.area_km2 || 0)}</div>
      ${dir ? `<div class="muted">${esc(dir)}</div>` : ""}
      ${r.gaps.length ? `<div>Gaps: ${r.gaps.map((g) => `${esc(g.label)} ${esc(g.toward)} (${g.status === "silent" ? "nothing heard" : "short"})`).join(", ")}</div>` : ""}
      ${r.advice.length ? `<ul style="margin:4px 0 0 18px;padding:0">${r.advice.map((a) => `<li>${esc(units.words(a))}</li>`).join("")}</ul>` : ""}
      ${nz}
    </div>`;
  }

  let shownNoise = null;
  function showResult(run) {
    shownNoise = run.noise || {};
    const res = run.result || run.preview;
    const sameRun = shown?.runId === run.id;
    shown = res && !res.error ? {...res, demo: run.demo, runId: run.id, due: !!run.bands_due} : null;
    $("sv-view").hidden = !shown;
    if (!shown) return;
    $("sv-title").textContent = `${run.name}${run.result ? "" : " (so far)"}`;
    $("sv-controls").hidden = $("sv-chart").hidden = !shown.receivers.length;
    // Leave an open receiver menu alone during live preview refreshes.
    if (!sameRun) {
      $("sv-receiver").replaceChildren(new Option("All receivers", ""), ...shown.receivers.map((r) => new Option(r.device, r.device)));
      $("sv-tip").hidden = true;
    }
    $("sv-json").hidden = $("sv-csv").hidden = !run.result || !!window.SDRBOX_REPLAY;
    $("sv-json").href = `/api/survey/${encodeURIComponent(run.id)}`;
    $("sv-json").download = `survey-${run.id}.json`;
    $("sv-terrain-status").textContent = run.demo ? "Simulated" : !run.result ? "" :
      "Terrain: " + (shown.terrain_status || (shown.terrain ? "unverified" : "off"));
    const comp = shown.composite || {advice: []};
    const paths = Object.entries(shown.receive_paths || {}).map(([device, path]) => {
      const fields = Object.entries(pathLabels).filter(([key]) => path[key] != null).map(([key, label]) => `${label}: ${esc(path[key])}`);
      return `<div><b>${esc(device)}</b> · receive path (manual) · ${fields.join(" · ")}</div>`;
    }).join("");
    const cmp = shown.compare;
    const cmpRows = cmp && cmp.receivers.length
      ? `<h3>Compared with “${esc(cmp.name || cmp.with)}” <span class="muted">${when(cmp.finished)}</span></h3><table>
          <tr><th>Radio</th><th>Area before</th><th>now</th><th>Change</th><th>Directions better / worse</th><th>Antenna or receive path changed</th></tr>
          ${cmp.receivers.map((c) => `<tr><td>${esc(c.device)}</td><td>${area(c.area_before)}</td><td>${area(c.area_after)}</td>
            <td><b style="color:${c.change_pct >= 0 ? "var(--ok)" : "var(--fail)"}">${c.change_pct > 0 ? "+" : ""}${c.change_pct} %</b></td>
            <td>${c.sectors_better} / ${c.sectors_worse}</td><td>${esc([...c.antenna_changed, ...(c.path_changed || []).map((k) => pathLabels[k])].join(", ") || "no")}</td></tr>`).join("")}</table>` : "";
    before = cmp ? {receivers: (shown.receivers || []).filter((r) => cmp.receivers.some((c) => c.device === r.device)).map((r) => {
      const c = cmp.receivers.find((x) => x.device === r.device);
      const ring = [];
      c.ranges_before.forEach((d, i) => { for (const f of [0.25, 0.75]) ring.push(dest(shown.home, (i + f) * shown.step_deg, d || 0)); });
      return {device: r.device, colour: r.colour, polygon: ring, reach: Math.max(...c.ranges_before)};
    })} : null;
    const tips = [...(comp.advice || []), ...(shown.noise_advice || [])];
    patch($("sv-result"), `
      ${paths}
      ${shown.receivers.length > 1 ? `<div><b>All radios together:</b> ${area(comp.area_km2 || 0)}</div>` : ""}
      ${tips.length ? `<ul style="margin:4px 0 6px 18px;padding:0">${tips.map((t) => `<li>${esc(units.words(t))}</li>`).join("")}</ul>` : ""}
      ${shown.receivers.map((r) => receiverCard(r, (run.noise || {})[r.device])).join("")}
      ${(shown.sky || []).map(skyCard).join("")}
      ${Object.entries(run.noise || {}).filter(([d]) => ![...shown.receivers, ...(shown.sky || [])].some((r) => r.device === d)).map(([d, rows]) =>
        `<div class="job" style="margin:6px 0"><b>${esc(d)}</b> <span class="muted">noise check only</span>${noiseRows(rows)}</div>`).join("")}
      ${cmpRows}
      ${(run.notes || []).length ? `<div class="muted" style="margin-top:6px">${run.notes.map((n) => `<div>${esc(units.words(n))}</div>`).join("")}</div>` : ""}
      ${!shown.receivers.length ? "" : `<details style="margin-top:6px"><summary>Every direction</summary><div style="overflow:auto"><table>
        <tr><th>Sector</th>${shown.receivers.map((r) => `<th style="color:${r.colour}">${esc(r.device)}</th>`).join("")}</tr>
        ${shown.receivers[0].sectors.map((s0, i) => `<tr><td>${s0.from_deg}-${s0.to_deg}°</td>${shown.receivers.map((r) => {
          const s = r.sectors[i];
          return `<td style="border-left:3px solid ${ov.status_colours[s.status]}">${km(s.range_km)}${s.horizon_pct != null ? ` <span class="muted">${s.horizon_pct} %</span>` : ""} · ${s.targets}</td>`;
        }).join("")}</tr>`).join("")}
      </table></div><div class="muted">Furthest target · share of the radio horizon · targets heard.</div></details>`}`);
    showBands();
    draw();
    (shown.sky || []).forEach((v, k) => drawSky($(`sv-sky-${k}`), v));
  }

  // Every source on every band, for the time of this survey. It comes a little later.
  function showBands() {
    const d = shown?.bands, el = $("sv-each"), due = !d && !!shown?.due;
    el.hidden = !d && !due;
    if (due) patch(el, `<h3>Band by band</h3><div class="muted" role="status">Working out what each source says about the antenna…</div>`);
    else if (d) patch(el, `<h3>Band by band <span class="sub">everything this survey heard, by source and direction</span></h3>${d.demo ? `<div class="muted">Made up, and of another antenna than the picture above: these are the bands of the demo of the 3D reception map.</div>` : ""}${window.sdrboxBands.html(d)}`);
  }
  window.addEventListener("sdrbox-theme", showBands);

  // What the radios that take turns do now, and how long each source had so far.
  function turnsNow(cur) {
    const rows = Object.entries(cur.rota || {}).map(([dev, p]) => `<div class="small">${esc(dev)}: ${p.now ? `now ${esc(p.now.sources.map((s) => ov.sources[s].label.split(":")[0]).join(" and "))}, ${mins(Math.max(0, Math.round(p.until - cur.now)))} more` : "waiting for the radio"}</div>`);
    const spent = Object.entries(cur.spent || {}).filter(([id, s]) => rows.length && ov.sources[id] && s >= 1);
    return rows.join("") + (spent.length ? `<div class="small muted">Listened so far: ${spent.map(([id, s]) => `${esc(ov.sources[id].label.split(":")[0])} ${mins(Math.round(s))}`).join(" · ")}</div>` : "");
  }

  function skyCard(v, k) {
    const ant = v.antenna;
    return `<div class="job" style="margin:6px 0;border-left:4px solid ${v.colour}">
      <div><span class="dot ${VERDICT[v.verdict] || ""}" style="display:inline-block"></span> <b>${esc(v.device)}</b> · GPS sky view · ${esc(v.verdict)}
        <span class="muted">· ${esc(ant.label)}, ${ant.height_m} m, ${esc((ov.places[ant.place] || "").toLowerCase())}</span></div>
      <div>${v.heard} of ${v.sightings} satellite sightings heard${v.heard_pct != null ? ` (${v.heard_pct} %)` : ""} in ${v.snapshots} snapshots</div>
      <div style="display:flex;gap:10px;align-items:flex-start;flex-wrap:wrap">
        <canvas id="sv-sky-${k}" width="220" height="220" style="width:180px;height:180px;flex:none" aria-label="Sky plot: satellites heard (filled) and not heard (hollow)"></canvas>
        <div style="flex:1;min-width:160px">
          ${v.gaps.length ? `<div>Blocked: ${v.gaps.map((g) => `${esc(g.label)} ${esc(g.toward)}`).join(", ")}</div>` : ""}
          ${v.advice.length ? `<ul style="margin:4px 0 0 18px;padding:0">${v.advice.map((a) => `<li>${esc(a)}</li>`).join("")}</ul>` : ""}
          <div class="muted">Centre: straight up; edge: the horizon; rings: 30° and 60° above it. Filled: heard, hollow: not heard.</div>
          ${shown.receivers.some((r) => r.device === v.device) ? "" : noiseRows((shownNoise || {})[v.device])}
        </div>
      </div>
    </div>`;
  }

  function drawSky(cv, v) {
    if (!cv) return;
    const ctx = cv.getContext("2d"), c = cv.width / 2, R = c - 14;
    ctx.clearRect(0, 0, cv.width, cv.height);
    ctx.lineWidth = 1;
    for (const s of v.sky_sectors) {
      const a0 = (s.from_deg - 90) * Math.PI / 180, a1 = (s.to_deg - 90) * Math.PI / 180;
      ctx.beginPath(); ctx.arc(c, c, R + 8, a0, a1); ctx.arc(c, c, R + 2, a1, a0, true); ctx.closePath();
      ctx.fillStyle = ov.status_colours[s.status] || "#999"; ctx.fill();
    }
    ctx.strokeStyle = "rgba(128,128,128,.5)";
    for (const el of [0, 30, 60]) { ctx.beginPath(); ctx.arc(c, c, R * (90 - el) / 90, 0, 2 * Math.PI); ctx.stroke(); }
    ctx.fillStyle = "rgba(128,128,128,.9)"; ctx.font = "10px sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    for (const [l, b] of [["N", 0], ["E", 90], ["S", 180], ["W", 270]]) ctx.fillText(l, c + Math.sin(b * Math.PI / 180) * (R - 8), c - Math.cos(b * Math.PI / 180) * (R - 8));
    for (const el of [30, 60]) ctx.fillText(`${el}°`, c + R * (90 - el) / 90 * 0.707, c - R * (90 - el) / 90 * 0.707);
    for (const p of v.sky) {
      const r = R * (90 - p.el) / 90, x = c + Math.sin(p.az * Math.PI / 180) * r, y = c - Math.cos(p.az * Math.PI / 180) * r;
      ctx.beginPath(); ctx.arc(x, y, 3, 0, 2 * Math.PI);
      if (p.heard) { ctx.fillStyle = "#1a9850"; ctx.fill(); } else { ctx.strokeStyle = "#d73027"; ctx.lineWidth = 1.5; ctx.stroke(); }
    }
  }

  function dest(home, brg, d) {
    const R = 6371, a = d / R, p1 = home.lat * Math.PI / 180, b = brg * Math.PI / 180;
    const p2 = Math.asin(Math.sin(p1) * Math.cos(a) + Math.cos(p1) * Math.sin(a) * Math.cos(b));
    const l2 = home.lon * Math.PI / 180 + Math.atan2(Math.sin(b) * Math.sin(a) * Math.cos(p1), Math.cos(a) - Math.sin(p1) * Math.sin(p2));
    return [p2 * 180 / Math.PI, l2 * 180 / Math.PI];
  }

  // ---- progress, list, refresh ----
  function render() {
    const notes = [];
    if (ov.demo) notes.push("Demo mode: the traffic is made up (an omni antenna with a house in the way to the south-east, a directional one pointing 25° off).");
    if (!ov.home) notes.push("The box has no position yet: set it in the RF map panel (Pick a spot…, then Save as position). The survey measures from there.");
    if (!ov.store && !ov.demo) notes.push("The message store is off (--no-store): the survey has no decodes to read.");
    $("sv-notes").innerHTML = notes.map((n) => `<div class="muted">${esc(n)}</div>`).join("");
    $("sv-tiles").hidden = !!window.SDRBOX_REPLAY || !$("rm-terrain-tools");
    buildWizard();
    const cur = ov.current;
    const active = cur && ["listening", "analysing"].includes(cur.state);
    $("sv-start").disabled = !!active || !ov.home || (!ov.demo && !ov.store);
    const pick = compareChosen;
    patch($("sv-compare"), `<option value="auto" ${pick === "auto" ? "selected" : ""}>last matching survey here</option><option value="none" ${pick === "none" ? "selected" : ""}>nothing</option>` +
      ov.surveys.filter((s) => s.state === "done").map((s) => `<option value="${esc(s.id)}" ${pick === s.id ? "selected" : ""}>${esc(s.name)} · ${when(s.finished)}</option>`).join(""));
    if (active) {
      if (shownId === null) shownId = cur.id;
      const left = Math.max(0, Math.round(cur.ends - cur.now)), total = cur.setup.duration_s, pct = Math.min(100, 100 * (1 - left / total));
      const counts = cur.preview && cur.preview.receivers ? cur.preview.receivers.map((r) => `${esc(r.device)} ${r.decodes}`).join(" · ") : "";
      patch($("sv-progress"), `<div class="job"><b>${esc(cur.name)}</b> · ${cur.state === "listening" ? `listening, ${mins(left)} left` : "analysing (noise check, terrain)…"}
        <div style="height:6px;background:var(--line);border-radius:3px;margin:6px 0"><div style="height:6px;width:${pct}%;background:var(--accent);border-radius:3px"></div></div>
        <div class="small">${counts ? "Decodes with a position so far: " + counts : "Waiting for the first positions…"}</div>
        ${cur.state === "listening" ? turnsNow(cur) : ""}
        ${(cur.notes || []).map((n) => `<div class="small muted">${esc(units.words(n))}</div>`).join("")}
        ${cur.state === "listening" ? `<div class="row"><button id="sv-finish" class="primary">Finish now and analyse</button><button id="sv-abandon">Abandon</button></div>` : ""}</div>`);
      if (cur.state === "listening" && cur.preview && shownId === cur.id) showResult(cur);
    } else patch($("sv-progress"), "");
    patch($("sv-list"), ov.surveys.length
      ? `<tr><th>When</th><th>Name</th><th>Radios</th><th>Listened</th><th>Area</th><th>Verdicts</th><th></th></tr>` + ov.surveys.map((s) => `<tr>
          <td>${when(s.started)}</td><td>${esc(s.name)}${s.demo ? ' <span class="tag">demo</span>' : ""}</td><td>${esc(s.radios.join(", "))}</td><td>${s.listened_s == null ? "—" : mins(s.listened_s)}</td>
          <td>${s.area_km2 != null ? area(s.area_km2) : esc(s.state)}</td>
          <td>${Object.entries(s.verdicts).map(([d, v]) => `<span class="dot ${VERDICT[v] || ""}" style="display:inline-block"></span> ${esc(d)}`).join(" ")}</td>
          <td style="white-space:nowrap">${s.state === "done" ? `<button data-show="${esc(s.id)}">Show</button> <button data-space="${esc(s.id)}" title="Its receptions in the 3D reception map below">3D</button>` : ""}
            ${["listening", "analysing"].includes(s.state) ? "" : `<button data-del="${esc(s.id)}" title="Delete this survey">✕</button>`}</td></tr>`).join("")
      : `<tr><td class="empty">No surveys yet.</td></tr>`);
  }

  let refresh = 0, selection = 0;
  async function load() {
    const ticket = ++refresh;
    last = Date.now();
    const r = await api("/api/survey");
    if (!r.ok) return;
    const next = await r.json();
    if (ticket !== refresh) return;
    ov = next;
    if (basemap === null) api("/api/basemap").then((x) => x.json()).then((b) => { basemap = b; draw(); }).catch(() => { basemap = {enabled: false}; });
    render();
    // Update a preview in place. Never steal focus from an earlier survey
    // or jump the page back to the map while someone is using another panel.
    const current = ov.current;
    if (current && shownId === current.id && !shown?.id) {
      if (current.state === "done") await open(current.id, false);
      if (["abandoned", "failed"].includes(current.state)) {
        $("sv-view").hidden = true;
        shown = null;
        shownId = null;
        if (current.state === "failed") $("sv-err").textContent = units.words(current.notes.join(" "));
      }
    }
    if (shown?.due && shown.runId === shownId) await open(shownId, false);
    // The demo website opens on a result, not on the questions.
    if (window.SDRBOX_REPLAY && shownId === null) {
      const done = ov.surveys.find((s) => s.state === "done");
      $("sv-wizard").open = false;
      if (done) await open(done.id, false);
    }
  }

  async function open(id, scroll = true) {
    const ticket = ++selection;
    const r = await api(`/api/survey/${encodeURIComponent(id)}`);
    const data = await (r.ok ? r.json() : detail(r));
    if (ticket !== selection) return;
    if (!r.ok) { $("sv-err").textContent = data; return; }
    shownId = id;
    showResult(data);
    if (scroll) $("sv-view").scrollIntoView({block: "nearest"});
  }

  $("sv-start").addEventListener("click", async () => {
    $("sv-err").textContent = "";
    const body = answers();
    if (!body.receivers.length) { $("sv-err").textContent = "Tick at least one radio."; return; }
    const done = sdrbox.running($("sv-start"), "Starting");
    try {
      const r = await api("/api/survey/start", {method: "POST", json: body});
      if (!r.ok) { $("sv-err").textContent = await detail(r); return; }
      const run = await r.json();
      const start = $("sv-start").getBoundingClientRect();
      selection++;
      shown = null;
      $("sv-view").hidden = true;
      shownId = run.id;
      $("sv-wizard").open = false;
      // Collapsing a tall form can move the entire panel above the viewport
      // and suspend its updates. Follow Start only if it was still on screen.
      if (start.bottom > 0 && start.top < innerHeight && $("sv-progress").getBoundingClientRect().top < 0) {
        $("sv-progress").scrollIntoView({block: "center"});
      }
    } finally { done(); }
    load();
  });
  box.addEventListener("click", async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.id === "sv-finish" || b.id === "sv-abandon") {
      const r = await api(`/api/survey/${b.id === "sv-finish" ? "finish" : "abandon"}`, {method: "POST"});
      if (!r.ok) $("sv-err").textContent = await detail(r);
      load();
    } else if (b.dataset.show) open(b.dataset.show);
    else if (b.dataset.space) {
      const run = ov.surveys.find((s) => s.id === b.dataset.space);
      window.dispatchEvent(new CustomEvent("sdrbox-reception", {detail: {id: run.id, name: run.name}}));
    }
    else if (b.dataset.del) {
      const r = await api(`/api/survey/${encodeURIComponent(b.dataset.del)}`, {method: "DELETE"});
      if (!r.ok) $("sv-err").textContent = await detail(r);
      else {
        selection++;
        if (shownId === b.dataset.del) { shownId = null; shown = null; $("sv-view").hidden = true; }
      }
      load();
    }
  });

  // Once, then every 30 s; every 3 s while a survey listens (the map fills in) or its
  // bands are still to come.
  sdrbox.panels.push({ render() {
    const active = ov && ov.current && ["listening", "analysing"].includes(ov.current.state) || shown?.due;
    if (Date.now() - last > (active ? 3000 : 30000)) return load();
  } });
})();
