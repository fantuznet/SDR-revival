// Fox hunt panel: find a hidden transmitter. The live meter measures the
// level in a channel around the fox's frequency from the live spectrum of a
// free radio (/api/spectrum/stream), with the floor of the last minute, a
// decaying peak and an optional beep whose pitch rises with the level (the
// scale of `sdrdsp gadget fox`). "Mark" keeps a reading: level, bearing and
// place. The box works out where the bearings cross, and lists what else it
// saw near that frequency: hunter catches, decodes, TDOA fixes (foxhunt.py).
(() => {
  const {esc, api, units} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Fox hunt <span class="sub">find a hidden transmitter: level meter, bearings, where they cross</span></h2>
    <div class="card">
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
        <select id="fx-radio" title="A radio no station uses" style="flex:2;min-width:150px"></select>
        <label class="small">MHz <input id="fx-freq" type="number" step="0.0001" value="145.5" style="width:110px" title="The fox's frequency"></label>
        <select id="fx-bw" title="Channel width measured">
          <option value="6250">6.25 kHz</option><option value="12500" selected>12.5 kHz</option>
          <option value="25000">25 kHz</option><option value="100000">100 kHz</option><option value="200000">200 kHz</option></select>
        <button class="primary" id="fx-go">Start meter</button>
        <button id="fx-stop" disabled>Stop</button>
        <label class="small" title="A beep whose pitch rises with the level, for walking with a directional antenna"><input type="checkbox" id="fx-beep"> beep</label>
      </div>
      <div class="muted small" id="fx-info" style="margin-top:6px">Pick a free radio and the fox's frequency, then Start.</div>
      <div style="display:flex;gap:14px;align-items:center;margin-top:8px;flex-wrap:wrap">
        <div style="min-width:150px"><div id="fx-level" style="font-size:28px;font-weight:600;font-variant-numeric:tabular-nums">— dB</div>
          <div class="small muted" id="fx-rise">over floor —</div></div>
        <div style="flex:1;min-width:200px">
          <div style="position:relative;height:16px;border:1px solid var(--line);border-radius:4px;background:var(--bg)">
            <div id="fx-bar" style="position:absolute;left:0;top:0;bottom:0;width:0;background:var(--accent);border-radius:3px"></div>
            <div id="fx-peak" style="position:absolute;top:-2px;bottom:-2px;width:2px;left:0;background:var(--warn)"></div></div>
          <svg id="fx-spark" viewBox="0 0 300 40" preserveAspectRatio="none" style="width:100%;height:40px;display:block;margin-top:4px" aria-label="Level, last minute"></svg>
        </div>
      </div>
      <h3>Mark a reading</h3>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
        <label class="small">Hunt <input id="fx-hunt" list="fx-hunts" value="fox" style="width:110px" pattern="[A-Za-z0-9][A-Za-z0-9_.\\-]{0,39}"></label><datalist id="fx-hunts"></datalist>
        <label class="small" title="Where the antenna pointed when the level was highest (0 = north, 90 = east)">Bearing ° <input id="fx-bearing" type="number" min="0" max="359" step="1" style="width:70px"></label>
        <label class="small">Lat <input id="fx-lat" type="number" step="0.00001" style="width:100px"></label>
        <label class="small">Lon <input id="fx-lon" type="number" step="0.00001" style="width:100px"></label>
        <button class="small" id="fx-here" title="This device's position (needs https or localhost)">My position</button>
        <button class="small" id="fx-home" title="The box's own position">Box position</button>
        <input id="fx-note" placeholder="note" aria-label="Note for this reading" style="flex:1;min-width:100px">
        <button class="primary" id="fx-mark">Mark</button>
      </div>
      <div class="small muted" id="fx-mark-why"></div>
      <div id="fx-finder" class="row small" style="gap:8px;align-items:center;margin-top:6px" hidden>
        <button id="fx-take" class="small" title="Average a few seconds of bearings and keep them as a reading">Take bearing</button>
        <label title="A reading whenever the bearing or the place changes, for two hours at most"><input type="checkbox" id="fx-auto"> keep taking bearings</label>
        <span id="fx-finder-state" role="status"></span></div>
      <div class="small muted" id="fx-location" role="status"></div>
      <div class="err small" id="fx-err"></div>
      <div style="display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px;margin-top:8px" id="fx-grid">
        <div><div id="fx-est" class="small"></div>
          <label id="fx-heat-option" class="small" hidden><input type="checkbox" id="fx-heat"> Level by place (no bearing)</label>
          <div class="small" id="fx-scale" style="overflow-wrap:anywhere"></div>
          <svg id="fx-plot" viewBox="0 0 300 300" style="width:100%;max-width:360px;height:auto;border:1px solid var(--line);border-radius:6px" role="img" aria-label="Readings and bearings" hidden></svg></div>
        <div style="max-height:340px;overflow:auto"><table id="fx-readings"></table>
          <div class="small" id="fx-export" style="margin-top:6px"></div></div>
      </div>
      <h3>Seen near this frequency <span class="sub">since the hunt began</span></h3>
      <div id="fx-related" class="small"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const SPAN = 40, OFFSET = 250e3;  // tune beside the fox: no DC spike on it
  const MAX_LEVEL_AGE_MS = 1500;  // the meter requests 10 rows per second
  let es = null, head = null, hist = [], peak = -200, cur = null, view = null, last = 0, sources = null;
  let levelTimer = 0;
  let audio = null, osc = null, gainNode = null, beepTimer = 0;
  const when = (t) => sdrbox.when(t, {seconds: true});
  const info = (t, bad) => { $("fx-info").textContent = t; $("fx-info").className = bad ? "err small" : "muted small"; };

  async function loadSources() {
    let r;
    try { r = await api("/api/spectrum/sources"); } catch (e) { return; }
    if (!r.ok) { info("The live spectrum is off on this box (--no-spectrum): the meter needs it. Readings can still be typed in.", true); return; }
    sources = await r.json();
    sdrbox.patch($("fx-radio"), sources.devices.map((d) =>
      `<option value="${esc(d.name)}" ${d.ok ? "" : "disabled"}>${esc(d.name)} (${esc(d.driver)})${d.ok ? "" : " · " + esc(d.why)}</option>`).join("") ||
      `<option value="" disabled>no radios</option>`);
    if ($("fx-radio").selectedOptions[0]?.disabled) {
      const ok = [...$("fx-radio").options].find((o) => !o.disabled);
      if (ok) $("fx-radio").value = ok.value;
    }
  }

  function level(row) {
    const bytes = Uint8Array.from(atob(row.data), (c) => c.charCodeAt(0));
    const n = bytes.length, f = parseFloat($("fx-freq").value) * 1e6, bw = parseFloat($("fx-bw").value);
    const lo = head.frequency - head.sample_rate / 2, hz = head.sample_rate / n;
    let a = Math.floor((f - bw / 2 - lo) / hz), b = Math.ceil((f + bw / 2 - lo) / hz);
    a = Math.max(0, a); b = Math.min(n - 1, Math.max(a, b));
    let p = 0;
    for (let i = a; i <= b; i++) p += Math.pow(10, (row.min_db + bytes[i] / 255 * (row.max_db - row.min_db)) / 10);
    return 10 * Math.log10(p / (b - a + 1));
  }

  function freshLevel() {
    return !!cur && es?.readyState === EventSource.OPEN && performance.now() - cur.at < MAX_LEVEL_AGE_MS;
  }

  function clearLevel() {
    clearTimeout(levelTimer);
    cur = null;
    hist = [];
    peak = -200;
    $("fx-level").textContent = "— dB";
    $("fx-rise").textContent = es ? "Waiting for a fresh reading" : "over floor —";
    $("fx-bar").style.width = $("fx-peak").style.left = "0";
    $("fx-spark").replaceChildren();
    canMark();
  }

  function show(lv) {
    if (!Number.isFinite(lv)) { clearLevel(); return; }
    const now = Date.now() / 1000;
    hist.push([now, lv]);
    hist = hist.filter((h) => now - h[0] <= 60);
    const floor = Math.min(...hist.map((h) => h[1]));
    peak = Math.max(lv, peak - 0.3);  // ~3 dB/s at 10 rows/s
    cur = {level: lv, floor, peak, at: performance.now()};
    clearTimeout(levelTimer);
    levelTimer = setTimeout(clearLevel, MAX_LEVEL_AGE_MS);
    const x = (v) => Math.min(1, Math.max(0, (v - floor) / SPAN));
    $("fx-level").textContent = `${lv.toFixed(1)} dB`;
    $("fx-rise").textContent = `+${(lv - floor).toFixed(1)} dB over the floor of the last minute · peak ${peak.toFixed(1)}`;
    $("fx-bar").style.width = `${(x(lv) * 100).toFixed(1)}%`;
    $("fx-peak").style.left = `${(x(peak) * 100).toFixed(1)}%`;
    const t0 = now - 60, lo = floor - 1, hi = Math.max(floor + 6, ...hist.map((h) => h[1])) + 1;
    $("fx-spark").innerHTML = `<polyline fill="none" style="stroke:var(--accent)" stroke-width="1.5" points="${hist.map((h) =>
      `${((h[0] - t0) / 60 * 300).toFixed(1)},${(40 - (h[1] - lo) / (hi - lo) * 40).toFixed(1)}`).join(" ")}"/>`;
    if (osc) osc.frequency.setTargetAtTime(300 * Math.pow(2000 / 300, x(lv)), audio.currentTime, 0.05);
  }

  function beepOn(on) {
    if (on && !audio) {
      audio = new (window.AudioContext || window.webkitAudioContext)();
      osc = audio.createOscillator(); gainNode = audio.createGain();
      gainNode.gain.value = 0; osc.connect(gainNode).connect(audio.destination); osc.start();
      let s = false;
      beepTimer = setInterval(() => { s = !s; gainNode.gain.setTargetAtTime(s && freshLevel() ? 0.15 : 0, audio.currentTime, 0.01); }, 125);
    } else if (!on && audio) {
      clearInterval(beepTimer); audio.close(); audio = osc = gainNode = null;
    }
  }

  function stop(msg) {
    if (es) { es.close(); es = null; }
    head = null;
    clearLevel();
    $("fx-stop").disabled = true; $("fx-go").textContent = "Start meter";
    if (msg) info(msg);
  }

  // Mark needs something to keep: a level from the meter, a bearing, a place or a note.
  function canMark() {
    const typed = ["bearing", "lat", "lon", "note"].some((k) => $("fx-" + k).value.trim() !== "");
    const ok = typed || freshLevel();
    $("fx-mark").disabled = !ok;
    $("fx-mark").title = ok ? "Keep this reading" : "Nothing to mark yet: start the meter, or type a bearing, a position or a note";
    $("fx-mark-why").textContent = ok ? "" : "Start the meter for a level, or type a bearing, a position or a note, then Mark.";
  }

  function start() {
    const radio = $("fx-radio").value, f = parseFloat($("fx-freq").value);
    if (!radio || !(f > 0)) { info("Pick a radio and the fox's frequency.", true); return; }
    stop();
    const q = new URLSearchParams({source: "device:" + radio, freq: String(Math.round(f * 1e6 + OFFSET)), bins: "2048", fps: "10"});
    const url = "/api/spectrum/stream?" + q;
    es = new EventSource(url);
    $("fx-stop").disabled = false; $("fx-go").textContent = "Retune";
    info("starting…");
    es.addEventListener("start", (e) => {
      if (e.currentTarget !== es) return;
      clearLevel();
      head = JSON.parse(e.data);
      info(`${head.label} · fox at ${f} MHz (tuned ${(head.frequency / 1e6).toFixed(3)}) · ${(head.sample_rate / head.bins / 1e3).toFixed(1)} kHz per bin` +
        (head.source === "simulated" ? " · simulated band" : ""));
    });
    es.addEventListener("row", (e) => {
      if (e.currentTarget !== es || !head) return;
      show(level(JSON.parse(e.data)));
      if ($("fx-mark").disabled) canMark();
    });
    es.addEventListener("end", (e) => {
      if (e.currentTarget !== es) return;
      stop(`Stopped: ${JSON.parse(e.data).reason}.`); loadSources();
    });
    es.addEventListener("error", async (e) => {
      if (e.currentTarget !== es) return;
      if (e.data) { stop(); info(JSON.parse(e.data).error, true); return; }
      if (es.readyState === EventSource.CLOSED) {
        stop();
        const r = await api(url + "&once=1").catch(() => null);
        let why = "the meter stopped";
        if (r && !r.ok) { try { why = (await r.json()).detail; } catch { /* keep */ } }
        if (!es) { info(why, true); loadSources(); }
      } else {
        head = null;
        clearLevel();
        info("Meter disconnected. Reconnecting…", true);
      }
    });
  }

  async function load(hunt) {
    last = Date.now();
    const q = hunt ? "?hunt=" + encodeURIComponent(hunt) : "";
    let r;
    try { r = await api("/api/fox" + q); } catch (e) { return; }
    if (!r.ok) return;
    view = await r.json();
    draw();
  }

  // One pass over the hunt's last 2,000 readings, at most 30 × 30 cells.
  // Retain the strongest sample in each occupied cell. Empty cells stay blank.
  function heatmap(points, project, extent) {
    const cell = 10, cells = new Map();
    const colours = ["#414487", "#2a788e", "#22a884", "#7ad151", "#fde725"];
    for (const p of points) {
      const [x, y] = project(p).map((v) => Math.floor(v / cell) * cell);
      const key = x + "," + y, prev = cells.get(key);
      if (!prev || p.level >= prev.p.level) cells.set(key, {x, y, p});
    }
    const levels = [...cells.values()].map(({p}) => p.level);
    const low = Math.min(...levels), high = Math.max(...levels);
    const last = points.at(-1);
    const bw = last.bandwidth_hz ? `${last.bandwidth_hz / 1000} kHz` : "width unknown";
    const scale = low === high ? `${low} dB` :
      `${low} to ${high} dB ${colours.map((c) => `<span style="color:${c}" aria-hidden="true">■</span>`).join("")}`;
    $("fx-scale").innerHTML = `${last.freq / 1e6} MHz · ${esc(last.radio || "radio unknown")} · ${bw}
      <div>${points.length} reading${points.length === 1 ? "" : "s"} · highest level per ${units.tall(extent * cell / 140, 1)} cell · ${scale}</div>`;
    let svg = "";
    for (const {x, y, p} of cells.values()) {
      const fraction = low === high ? 0.5 : (p.level - low) / (high - low);
      const colour = colours[Math.round(fraction * (colours.length - 1))];
      svg += `<rect x="${x}" y="${y}" width="${cell}" height="${cell}" fill="${colour}" stroke="var(--muted)" stroke-width=".5">
        <title>#${p.i + 1} · ${p.level} dB · ${p.lat.toFixed(5)}, ${p.lon.toFixed(5)}</title></rect>`;
    }
    return svg;
  }

  let heatChoice = null, heatHunt = null;
  function plot() {
    const placed = view.readings.map((r, i) => ({...r, i})).filter((r) => sdrboxMapLink.position(r.lat, r.lon));
    const samples = placed.filter((r) => r.bearing == null && Number.isFinite(r.level) && Number.isFinite(r.freq));
    const last = samples.at(-1);
    if (heatHunt !== view.hunt) { heatHunt = view.hunt; heatChoice = null; }
    const heat = !!last && (heatChoice ?? !placed.some((p) => p.bearing != null));
    $("fx-heat-option").hidden = !last;
    $("fx-heat").checked = heat;
    $("fx-scale").textContent = "";
    $("fx-plot").setAttribute("aria-label", heat ? "Measured levels by place" : "Readings and bearings");
    // Use only comparable measurements, including when revisiting a hunt
    // whose older readings did not record channel width.
    const pts = heat ? samples.filter((r) => r.freq === last.freq && r.radio === last.radio &&
      r.bandwidth_hz === last.bandwidth_hz) : placed;
    const est = !heat && view.estimate && view.estimate.ok ? view.estimate : null;
    const all = pts.map((p) => [p.lat, p.lon]);
    if (est) all.push([est.lat, est.lon]);
    // The box only when it is near the hunt: 50 km away it would shrink the
    // readings to a dot (the line above says where it is).
    const km = (a, b) => Math.hypot((a[0] - b[0]) * 111.32, (a[1] - b[1]) * 111.32 * Math.cos(a[0] * Math.PI / 180));
    const homeNear = !heat && view.home && all.length && Math.max(...all.map((p) => km(p, [view.home.lat, view.home.lon]))) <
      3 * Math.max(0.2, ...all.map((p) => Math.max(...all.map((q) => km(p, q)))));
    if (homeNear) all.push([view.home.lat, view.home.lon]);
    if (!pts.length) return "";
    const lat0 = all.reduce((s, p) => s + p[0], 0) / all.length, lon0 = all.reduce((s, p) => s + p[1], 0) / all.length;
    const k = Math.cos(lat0 * Math.PI / 180);
    const xy = (lat, lon) => [(lon - lon0) * k * 111320, (lat - lat0) * 111320];
    const m = all.map((p) => xy(...p));
    let ext = Math.max(50, ...m.map(([x, y]) => Math.max(Math.abs(x), Math.abs(y)))) * 1.25;
    if (est) ext = Math.max(ext, est.spread_m * 1.2);
    const P = ([x, y]) => [150 + x / ext * 140, 150 - y / ext * 140];
    const scale = ext >= 2000 ? units.dist(ext / 1000, 1) : units.tall(ext);
    const caption = `<text x="6" y="294" font-size="10" style="fill:var(--muted)">edge ≈ ${scale} · north up</text>`;
    if (heat) return heatmap(pts, (p) => P(xy(p.lat, p.lon)), ext) + caption;
    const rise = (r) => r.level !== undefined && r.floor !== undefined ? r.level - r.floor : 0;
    const maxRise = Math.max(1, ...pts.map(rise));
    let svg = "";
    for (const p of pts) {
      const [x, y] = P(xy(p.lat, p.lon));
      if (p.bearing !== undefined) {
        const b = p.bearing * Math.PI / 180, L = 420;
        svg += `<line x1="${x.toFixed(1)}" y1="${y.toFixed(1)}" x2="${(x + Math.sin(b) * L).toFixed(1)}" y2="${(y - Math.cos(b) * L).toFixed(1)}" style="stroke:var(--accent)" stroke-opacity=".55" stroke-width="1.2"/>`;
      }
      svg += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${(3 + 4 * rise(p) / maxRise).toFixed(1)}" style="fill:var(--accent)"><title>#${p.i + 1} ${when(p.time)}${p.level !== undefined ? ` ${p.level} dB` : ""}${p.bearing !== undefined ? ` → ${p.bearing}°` : ""}</title></circle>`;
    }
    if (homeNear) {
      const [x, y] = P(xy(view.home.lat, view.home.lon));
      svg += `<rect x="${(x - 4).toFixed(1)}" y="${(y - 4).toFixed(1)}" width="8" height="8" style="fill:var(--muted)"><title>The box</title></rect>`;
    }
    if (est) {
      const [x, y] = P(xy(est.lat, est.lon)), r = Math.max(4, est.spread_m / ext * 140);
      svg += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${r.toFixed(1)}" style="fill:var(--fail);stroke:var(--fail)" fill-opacity=".12"/>
        <path d="M${x - 7} ${y - 7}L${x + 7} ${y + 7}M${x - 7} ${y + 7}L${x + 7} ${y - 7}" style="stroke:var(--fail)" stroke-width="2.5"><title>Where the bearings cross</title></path>`;
    }
    return svg + caption;
  }

  function draw() {
    sdrbox.patch($("fx-hunts"), view.hunts.map((h) => `<option value="${esc(h.name)}">${h.readings} readings</option>`).join(""));
    if (document.activeElement !== $("fx-hunt")) $("fx-hunt").value = view.hunt;
    $("fx-home").disabled = !view.home;
    finder();
    const e = view.estimate, s = view.strongest;
    let est = "";
    if (e && e.ok) {
      est = `<b>Fox about here:</b> ${e.lat.toFixed(5)}, ${e.lon.toFixed(5)} · ${e.lines} bearings, lines within ±${units.tall(e.spread_m)}` +
        (view.from_box ? ` · ${units.dist(view.from_box.km)} from the box at ${view.from_box.bearing}°` : "") +
        (e.why ? `<div class="warn-text">${esc(e.why)}</div>` : "");
    } else if (e) est = `<span class="warn-text">${esc(e.why)}</span>`;
    else est = `<span class="muted">Two bearings from different places give a crossing.</span>`;
    if (s) est += `<div>Reading #${s.index + 1} had the highest rise in this hunt (+${s.rise_db} dB over its floor)${s.lat !== undefined ? ` at ${s.lat.toFixed(5)}, ${s.lon.toFixed(5)}` : ""}.</div>`;
    $("fx-est").innerHTML = est;
    const drawn = plot();
    $("fx-plot").innerHTML = drawn;
    // No empty 300 px box before the first reading with a place: the line above says what comes.
    $("fx-plot").toggleAttribute("hidden", !drawn);
    if (!drawn) $("fx-est").innerHTML += `<div class="muted">Mark a position with a level or bearing to plot readings here.</div>`;
    const rows = view.readings;
    sdrbox.patch($("fx-readings"), rows.length
      ? "<tr><th>#</th><th>When</th><th>dB</th><th>+floor</th><th>°</th><th>Place</th><th></th></tr>" + rows.map((r, i) => `<tr>
          <td>${i + 1}</td><td class="small">${when(r.time)}</td><td>${r.level ?? ""}</td>
          <td>${r.level !== undefined && r.floor !== undefined ? "+" + (r.level - r.floor).toFixed(1) : ""}</td>
          <td>${r.bearing ?? ""}</td>
          <td class="small">${r.lat !== undefined ? `${r.lat.toFixed(4)}, ${r.lon.toFixed(4)}` : ""}${r.to_estimate_m !== undefined ? ` <span class="muted">${units.tall(r.to_estimate_m)} to fox</span>` : ""}${r.note ? ` · ${esc(r.note)}` : ""}</td>
          <td><button class="small" data-forget="${i}" title="Forget this reading">×</button></td></tr>`).join("")
      : `<tr><td class="empty">No readings in hunt “${esc(view.hunt)}” yet: start the meter, point the antenna, and press Mark.</td></tr>`);
    $("fx-export").innerHTML = rows.length
      ? `<a href="/api/fox/export?hunt=${encodeURIComponent(view.hunt)}&format=geojson">GeoJSON</a> · <a href="/api/fox/export?hunt=${encodeURIComponent(view.hunt)}&format=csv">CSV</a> · <button class="small" id="fx-drop">Forget this hunt</button>`
      : "";
    const rel = view.related;
    if (!rel) { $("fx-related").innerHTML = `<div class="empty">After the first reading: hunter catches, decodes and TDOA fixes near the fox's frequency.</div>`; return; }
    const parts = [];
    if (rel.catches.length) parts.push(`<b>Hunter catches</b><ul style="margin:2px 0;padding-left:18px">${rel.catches.map((c) =>
      `<li>${when(c.time)} ${(c.freq / 1e6).toFixed(4)} MHz +${c.snr_db} dB ${esc(c.summary || "")}</li>`).join("")}</ul>`);
    if (rel.decodes.length) parts.push(`<b>Decoded senders</b><ul style="margin:2px 0;padding-left:18px">${rel.decodes.map((t) =>
      `<li><a href="/track?focus=${encodeURIComponent(t.kind + ":" + t.ident)}#p-tracks">${esc(t.kind)} ${esc(t.ident)}</a> ${esc(t.label || "")} ${(t.freq / 1e6).toFixed(4)} MHz, last ${when(t.last)}</li>`).join("")}</ul>`);
    if (rel.tdoa.length) parts.push(`<b>TDOA fixes</b><ul style="margin:2px 0;padding-left:18px">${rel.tdoa.map((f) =>
      `<li>${when(f.time)} ${Number(f.lat).toFixed(5)}, ${Number(f.lon).toFixed(5)}${f.sigma_m ? ` ±${units.tall(f.sigma_m)}` : ""}</li>`).join("")}</ul>`);
    $("fx-related").innerHTML = parts.join("") || `<div class="empty">Nothing else near ${(rows[rows.length - 1].freq / 1e6).toFixed(4)} MHz since the hunt began.</div>`;
  }

  async function mark() {
    $("fx-err").textContent = "";
    const body = {hunt: $("fx-hunt").value.trim() || "fox", freq: Math.round(parseFloat($("fx-freq").value) * 1e6),
      radio: $("fx-radio").value || undefined, note: $("fx-note").value.trim() || undefined};
    if (freshLevel()) Object.assign(body, {level: +cur.level.toFixed(1), floor: +cur.floor.toFixed(1),
      peak: +cur.peak.toFixed(1), bandwidth_hz: +$("fx-bw").value});
    else if (cur) {
      // Background tabs can delay the expiry timer beyond the next click.
      clearLevel();
      if ($("fx-mark").disabled) return;
    }
    for (const k of ["bearing", "lat", "lon"]) { const v = $("fx-" + k).value; if (v !== "") body[k] = parseFloat(v); }
    if (body.lat !== undefined) body.where = $("fx-lat").dataset.where || "typed";
    // Cleared now, not after the answer: the next bearing may be typed meanwhile.
    const typed = {note: $("fx-note").value, bearing: $("fx-bearing").value};
    $("fx-note").value = ""; $("fx-bearing").value = "";
    canMark();
    const r = await api("/api/fox/reading", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    const d = await r.json();
    if (!r.ok) {
      $("fx-err").textContent = d.detail || "not saved";
      if (!$("fx-note").value && !$("fx-bearing").value) { $("fx-note").value = typed.note; $("fx-bearing").value = typed.bearing; }
      canMark();
      return;
    }
    view = d; draw();
  }

  // A direction finder (direction_finder: in the stations file) takes the bearing itself.
  let taking = false;
  function finder() {
    const f = view.finder;
    $("fx-finder").hidden = !f;
    if (!f || taking) return;
    $("fx-take").disabled = f.auto.on;
    if (document.activeElement !== $("fx-auto")) $("fx-auto").checked = f.auto.on;
    const a = f.auto, n = `${a.kept} reading${a.kept === 1 ? "" : "s"} kept in “${a.hunt}”`;
    $("fx-finder-state").textContent = `${f.name}: ` + (a.on ? n + (a.error ? ` · ${a.error}` : "") : a.ended || (a.hunt ? `off, ${n}` : "ready"));
  }
  async function useFinder(path, extra) {
    if (taking) return;
    taking = true;
    $("fx-take").disabled = $("fx-auto").disabled = true;
    $("fx-finder-state").textContent = extra ? "…" : "Reading the direction finder…";
    let why = "";
    try {
      const r = await api("/api/fox/" + path, {method: "POST", json: {
        hunt: $("fx-hunt").value.trim() || "fox", freq: Math.round(parseFloat($("fx-freq").value) * 1e6), ...extra}});
      const d = await r.json();
      if (r.ok) view = d; else why = d.detail || "no bearing";
    } catch (e) { why = String(e.message || e); }
    taking = false;
    $("fx-auto").disabled = false;
    draw();
    if (why) $("fx-finder-state").textContent = why;
  }
  $("fx-take").addEventListener("click", () => useFinder("bearing"));
  $("fx-auto").addEventListener("change", (e) => useFinder("auto", {on: e.target.checked}));

  async function forget(index) {
    const r = await api("/api/fox/forget", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({hunt: view.hunt, index})});
    if (r.ok) { view = await r.json(); draw(); }
  }

  $("fx-go").addEventListener("click", start);
  $("fx-stop").addEventListener("click", () => stop("Stopped."));
  // Do not attach an old sample to new receiver settings.
  for (const id of ["fx-freq", "fx-radio", "fx-bw"]) $(id).addEventListener("input", () => {
    if (es) stop("Settings changed. Start the meter again to measure at these settings.");
  });
  $("fx-heat").addEventListener("change", () => { heatChoice = $("fx-heat").checked; draw(); });
  $("fx-mark").addEventListener("click", mark);
  $("fx-beep").addEventListener("change", (e) => beepOn(e.target.checked));
  $("fx-hunt").addEventListener("change", () => load($("fx-hunt").value.trim()));
  // Manual input wins if a position request is still waiting for permission.
  let positionRevision = 0;
  function positionSource(source) {
    positionRevision++;
    $("fx-location").textContent = "";
    $("fx-lat").dataset.where = source;
  }
  for (const k of ["lat", "lon"]) $("fx-" + k).addEventListener("input", () => positionSource("typed"));
  for (const k of ["bearing", "lat", "lon", "note"]) $("fx-" + k).addEventListener("input", canMark);
  canMark();
  $("fx-home").addEventListener("click", () => {
    if (!view || !view.home) return;
    $("fx-lat").value = view.home.lat; $("fx-lon").value = view.home.lon; positionSource("box"); canMark();
  });
  $("fx-here").addEventListener("click", async () => {
    const revision = positionRevision;
    $("fx-here").disabled = true;
    $("fx-location").textContent = "Waiting for this device's position…";
    try {
      const pos = await sdrboxLocation.current();
      if (positionRevision !== revision) return;
      $("fx-lat").value = pos.coords.latitude.toFixed(6);
      $("fx-lon").value = pos.coords.longitude.toFixed(6);
      positionSource("phone"); canMark();
    } catch (e) {
      if (positionRevision === revision) $("fx-location").textContent = e.message +
        (view?.home ? " Enter coordinates or choose Box position." : " Enter coordinates manually.");
    } finally { $("fx-here").disabled = false; }
  });
  box.addEventListener("click", (e) => {
    const b = e.target.closest("[data-forget]");
    if (b) { forget(parseInt(b.dataset.forget, 10)); return; }
    if (e.target.id === "fx-drop") {
      if (e.target.dataset.sure) forget(null);
      else { e.target.dataset.sure = "1"; e.target.textContent = "Sure? Click again"; }
    }
  });
  // Other panels (signal hunter catches) send a frequency to hunt.
  document.addEventListener("sdrbox-fox", (e) => {
    if (es) stop();
    $("fx-freq").value = (e.detail.freq / 1e6).toFixed(4);
    box.scrollIntoView({block: "start"});
    info(`Fox frequency set to ${$("fx-freq").value} MHz: pick a free radio and press Start meter.`);
  });
  document.addEventListener("visibilitychange", () => { if (document.hidden && es && !$("fx-beep").checked) stop("Paused while the page was hidden."); });
  window.addEventListener("pagehide", () => { if (es) stop("Stopped."); });

  sdrbox.panels.push({ render() {
    if (!sources) loadSources();
    if (Date.now() - last > (view?.finder?.auto.on ? 5000 : 30000) && !taking) return load(view ? view.hunt : null);
  } });
})();
