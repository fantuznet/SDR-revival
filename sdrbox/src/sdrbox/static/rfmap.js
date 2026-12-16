// RF map panel: estimated noise and quietness around the box (`sdrdsp rfmap`)
// for one frequency: pick a band or type a frequency, a layer and a radius.
// Hover a cell for every layer's value there; the numbered rings are the
// suggested quiet sites, triangles transmitters (filled: in this band), grey
// lines power lines and railways. The strip below shows the box's own spot
// across the bands. Estimates from open data: a measurement settles it.
(() => {
  const {esc, api, hz} = sdrbox;
  const BANDS = [["3.6M", "80 m"], ["7.1M", "40 m"], ["14.2M", "20 m"], ["50.2M", "6 m"], ["98M", "FM broadcast"],
    ["125M", "Airband"], ["145M", "2 m"], ["435M", "70 cm"], ["1090M", "ADS-B"], ["1420.4M", "Hydrogen line"], ["2440M", "2.4 GHz"]];
  const LAYERS = {
    score: {label: "Quietness score (green = quiet)", unit: "", good: true},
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
  box.innerHTML = `<h2 style="margin-top:22px">RF map <span class="muted small" style="text-transform:none;letter-spacing:0">where it is noisy, where it is quiet</span></h2>
    <div class="card" id="rm-card">
      <div class="row" style="margin:0 0 8px;flex-wrap:wrap">
        ${sel("rm-band", "Band", BANDS.map(([f, n]) => `<option value="${f}" ${f === "145M" ? "selected" : ""}>${n} (${f.replace("M", " MHz")})</option>`).join("") + `<option value="">Other…</option>`)}
        <input id="rm-freq" value="145M" aria-label="Frequency" size="8"
          style="font:inherit;padding:5px 8px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--text);width:90px">
        ${sel("rm-radius", "Radius", ["2k", "5k", "10k", "15k", "25k", "40k"].map((r) => `<option value="${r}" ${r === "15k" ? "selected" : ""}>${r.replace("k", " km")} around</option>`).join(""))}
        ${sel("rm-cells", "Detail", [[41, "coarse"], [61, "normal"], [81, "fine"], [101, "finest"]].map(([c, n]) => `<option value="${c}" ${c === 61 ? "selected" : ""}>${n}</option>`).join(""))}
        <button class="primary" id="rm-go">Show</button>
        <button id="rm-cancel" hidden>Cancel</button>
      </div>
      <div class="row" style="margin:0 0 8px;flex-wrap:wrap;align-items:center">
        ${sel("rm-layer", "Layer", Object.entries(LAYERS).map(([k, l]) => `<option value="${k}">${l.label}</option>`).join(""))}
        <label class="small"><input type="checkbox" id="rm-overlay" checked> transmitters, lines, sites</label>
        <label class="small"><input type="checkbox" id="rm-demo"> demo scene</label>
        <label class="small" title="Shadow transmitters behind hills with the terrain tiles (sdrdsp terrain)"><input type="checkbox" id="rm-terrain"> terrain <span class="muted">(slow)</span></label>
      </div>
      <div class="muted small" id="rm-note" role="status"></div>
      <div class="err small" id="rm-err" role="alert"></div>
      <div class="busy-note" id="rm-busy" hidden></div>
      <div style="position:relative;max-width:560px">
        <canvas id="rm-canvas" width="560" height="560" style="width:100%;height:auto;display:block;border-radius:8px;background:var(--bg);touch-action:none"></canvas>
        <div id="rm-tip" class="small" hidden style="position:absolute;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:6px 8px;max-width:260px;box-shadow:0 2px 6px rgb(0 0 0 / .15)"></div>
      </div>
      <div id="rm-legend" class="small" style="max-width:560px;margin-top:4px"></div>
      <div class="small" id="rm-summary" style="margin-top:6px"></div>
      <h3 style="margin:10px 0 4px;font-size:13px">Quietest places</h3>
      <div style="max-height:200px;overflow:auto"><table id="rm-sites"></table></div>
      <h3 style="margin:10px 0 4px;font-size:13px">This spot across the bands</h3>
      <div style="overflow:auto"><table id="rm-strip"></table></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let map = null, hiSite = -1;

  function colour(t, good) {
    // 0..1 -> green (quiet) .. yellow .. red (noisy); good: high values are quiet.
    t = Math.max(0, Math.min(1, good ? 1 - t : t));
    const stops = [[26, 152, 80], [254, 224, 139], [215, 48, 39]];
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
    if (!map) return;
    const key = $("rm-layer").value, L = LAYERS[key], grid = map.layers[key], n = grid.length;
    const [lo, hi] = range(grid), cw = cv.width / n;
    for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) {
      const v = grid[i][j];
      ctx.fillStyle = v == null ? "rgba(128,128,128,.15)" : L.discrete ? CAT_COLOURS[v] : colour(hi > lo ? (v - lo) / (hi - lo) : 0.5, L.good);
      ctx.fillRect(j * cw, i * cw, cw + 0.6, cw + 0.6);
    }
    const p = project(map, cv);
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
    // The box itself.
    const cx = p.x(map.centre[1]), cy = p.y(map.centre[0]);
    ctx.strokeStyle = "#000"; ctx.lineWidth = 2.5;
    ctx.beginPath(); ctx.moveTo(cx - 8, cy); ctx.lineTo(cx + 8, cy); ctx.moveTo(cx, cy - 8); ctx.lineTo(cx, cy + 8); ctx.stroke();
    const fmt = (v) => (L.discrete ? "" : (+v.toFixed(2)) + (L.unit ? " " + L.unit : ""));
    $("rm-legend").innerHTML = L.discrete
      ? Object.entries(map.categories).map(([c, name]) => `<span style="display:inline-block;width:10px;height:10px;background:${CAT_COLOURS[c]};margin:0 4px 0 10px"></span>${esc(name)}`).join("")
      : `<div style="display:flex;align-items:center;gap:6px"><span>${esc(fmt(lo))}</span>
          <span style="flex:1;height:10px;border-radius:5px;background:linear-gradient(90deg,${[0, 0.25, 0.5, 0.75, 1].map((t) => colour(t, L.good)).join(",")})"></span>
          <span>${esc(fmt(hi))}</span></div><div class="muted">${esc(L.label)}${L.good ? "" : ": green is quieter"} · ${map.cell_m} m cells</div>`;
  }

  function cellAt(ev) {
    const cv = $("rm-canvas"), r = cv.getBoundingClientRect(), n = map.cells;
    const j = Math.floor((ev.clientX - r.left) / r.width * n), i = Math.floor((ev.clientY - r.top) / r.height * n);
    return i >= 0 && j >= 0 && i < n && j < n ? [i, j, ev.clientX - r.left, ev.clientY - r.top, r.width] : null;
  }

  $("rm-canvas").addEventListener("mousemove", (ev) => {
    const tip = $("rm-tip");
    if (!map) return;
    const c = cellAt(ev);
    if (!c) { tip.hidden = true; return; }
    const [i, j, x, y, w] = c, b = map.bounds, n = map.cells;
    const lat = b.north - (i / (n - 1)) * (b.north - b.south), lon = b.west + (j / (n - 1)) * (b.east - b.west);
    const v = (k) => map.layers[k][i][j];
    const show = (k, u) => (v(k) == null ? "none" : `${v(k)}${u}`);
    tip.innerHTML = `<b>${lat.toFixed(4)}, ${lon.toFixed(4)}</b><br>
      Score ${show("score", "")} · ${esc(map.categories[v("category")] || "")}<br>
      Noise ${show("noise_db", " dB")} (land use ${show("manmade_db", " dB")}, lines ${show("lines_db", " dB")})<br>
      In band ${show("inband_dbm", " dBm")} · overload ${show("overload_dbm", " dBm")}<br>
      WiFi ${show("wifi_per_km2", "/km²")}`;
    tip.hidden = false;
    tip.style.left = Math.min(x + 12, w - 200) + "px";
    tip.style.top = y + 12 + "px";
  });
  $("rm-canvas").addEventListener("mouseleave", () => { $("rm-tip").hidden = true; });

  function fill() {
    const m = map;
    $("rm-note").textContent = m.note || (m.source === "demo" ? "Made-up demo town, not your surroundings." : "");
    const env = Object.entries(m.environment_cells).filter(([, c]) => c).map(([k, c]) => `${k} ${Math.round(100 * c / (m.cells * m.cells))} %`).join(", ");
    $("rm-summary").innerHTML = `<b>${esc(hz(m.freq))}</b>: at the box score <b>${m.here.score}</b>, noise ${m.here.noise_db} dB above thermal ·
      ${m.scene.emitters} transmitters, ${m.scene.lines} lines, ${m.scene.areas} built-up areas, ${m.scene.wifi} WiFi cells in the data ·
      <span class="muted">${esc(env)}</span>`;
    $("rm-sites").innerHTML = m.sites.length
      ? "<tr><th>#</th><th>Where</th><th>Score</th><th>Environment</th><th>Noise</th><th>Overload</th><th>In band</th></tr>" +
        m.sites.map((s, k) => `<tr data-site="${k}" style="cursor:pointer"><td><b>${k + 1}</b></td>
          <td class="small"><a href="https://www.openstreetmap.org/?mlat=${s.lat}&mlon=${s.lon}#map=15/${s.lat}/${s.lon}" target="_blank" rel="noopener noreferrer">${s.lat.toFixed(4)}, ${s.lon.toFixed(4)}</a></td>
          <td>${s.score.toFixed(2)}</td><td class="small">${esc(s.environment)}</td><td>${s.noise_db.toFixed(1)} dB</td><td>${s.overload_dbm.toFixed(1)} dBm</td>
          <td>${s.inband_dbm == null ? "—" : s.inband_dbm.toFixed(1) + " dBm"}</td></tr>`).join("")
      : `<tr><td class="muted">No suggestions.</td></tr>`;
    $("rm-strip").innerHTML = "<tr><th>Band</th>" + m.strip.map((b) => `<th>${esc(b.band)}</th>`).join("") + "</tr>" +
      "<tr><td class='small muted'>Score here</td>" + m.strip.map((b) => `<td style="background:${colour(b.score, true)};color:#000">${b.score}</td>`).join("") + "</tr>" +
      "<tr><td class='small muted'>Noise dB</td>" + m.strip.map((b) => `<td>${b.noise_db}</td>`).join("") + "</tr>" +
      "<tr><td class='small muted'>Best nearby</td>" + m.strip.map((b) => `<td>${b.best}</td>`).join("") + "</tr>";
    draw();
  }

  // One map at a time: a new request (Show, or a changed band or option)
  // replaces the one still being computed, here and on the server, and
  // Cancel stops it. Terrain shading can take minutes on a slow PC, so the
  // panel says how long it has been working.
  let inflight = null, stopBusy = null;
  async function load() {
    if (inflight) inflight.abort();
    const ctl = new AbortController();
    inflight = ctl;
    $("rm-err").textContent = "";
    const terrain = $("rm-terrain").checked;
    if (!stopBusy) stopBusy = sdrbox.running ? sdrbox.running($("rm-go"), "Working") : () => {};
    $("rm-cancel").hidden = false;
    $("rm-busy").hidden = false;
    $("rm-busy").textContent = terrain ? "Shading transmitters behind the terrain: this takes a while (up to a few minutes on a slow PC)." : "Computing the map…";
    $("rm-card").setAttribute("aria-busy", "true");
    const timer = setTimeout(() => ctl.abort(new DOMException("timeout", "TimeoutError")), 200000);
    try {
      const q = new URLSearchParams({freq: $("rm-freq").value.trim(), radius: $("rm-radius").value, cells: $("rm-cells").value,
        demo: $("rm-demo").checked ? "1" : "0", terrain: terrain ? "1" : "0"});
      const r = await api("/api/rfmap?" + q, {signal: ctl.signal});
      if (inflight !== ctl) return;  // a newer request took over
      if (r.status === 499) { $("rm-err").textContent = "Cancelled."; return; }
      if (!r.ok) { $("rm-err").textContent = (await r.json().catch(() => ({}))).detail || r.statusText; return; }
      map = await r.json();
      hiSite = -1;
      fill();
    } catch (e) {
      if (inflight !== ctl) return;
      $("rm-err").textContent = ctl.signal.aborted
        ? (ctl.signal.reason && ctl.signal.reason.name === "TimeoutError" ? "No map after 200 s: try less detail or without terrain." : "Cancelled.")
        : "sdrbox did not answer: " + e.message;
    } finally {
      clearTimeout(timer);
      if (inflight === ctl) {
        inflight = null; stopBusy(); stopBusy = null;
        $("rm-cancel").hidden = true; $("rm-busy").hidden = true;
        $("rm-card").removeAttribute("aria-busy");
      }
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
  $("rm-layer").addEventListener("change", draw);
  $("rm-overlay").addEventListener("change", draw);
  $("rm-sites").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-site]"); if (tr && !e.target.closest("a")) { hiSite = +tr.dataset.site; draw(); } });

  // The map is computed on demand (Show, or a change of band), not on every
  // live update: the first time the panel appears it shows the default band.
  let started = false;
  sdrbox.panels.push({ render() { if (!started) { started = true; load(); } } });
})();
