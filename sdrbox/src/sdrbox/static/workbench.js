// Capture workbench panel: recordings with their waterfall and decodes on top,
// replay through a station's decoder, and two runs side by side.
// The waterfall is also a measuring tool (as in inspectrum): hover for the
// frequency, time and level under the pointer, drag a box to measure its
// time and bandwidth, split it into symbols for a symbol rate, and zoom into
// a time range (the server recomputes that slice at full resolution).
(() => {
  const {esc, hz, api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Captures <span class="sub" id="wb-count"></span></h2>
    <div class="card">
      <div class="muted small" id="wb-info">Recordings (SigMF) under the data directory.</div>
      <div style="max-height:260px;overflow:auto;margin-top:6px"><table id="wb-caps"></table></div>
      <div class="err small" id="wb-open-error" role="alert" tabindex="-1"></div>
      <div id="wb-detail" hidden style="margin-top:12px">
        <div class="row" style="margin-top:0;align-items:center;gap:8px;flex-wrap:wrap">
          <b id="wb-name" tabindex="-1"></b>
          <select id="wb-station" title="Station whose decoder and settings the replay uses"></select>
          <label class="small"><input type="checkbox" id="wb-realtime"> real time</label>
          <button class="primary" id="wb-replay">Replay</button>
          <span class="err small" id="wb-err" style="margin:0"></span>
        </div>
        <div class="row small" id="wb-zoom" style="margin-top:8px;align-items:center;gap:6px;flex-wrap:wrap">
          <span class="muted">Show from</span>
          <input id="wb-from" type="number" min="0" step="any" style="width:7em" aria-label="Start, seconds into the recording"><span class="muted">s for</span>
          <input id="wb-len" type="number" min="0" step="any" style="width:7em" aria-label="Length to show, seconds"><span class="muted">s</span>
          <button class="small" id="wb-show">Show</button>
          <button class="small" id="wb-full">Whole recording</button>
          <label class="muted" title="Split the box into this many equal symbols: ticks show where each one starts, and the readout gives the symbol rate">symbols in box
            <input id="wb-syms" type="number" min="1" max="200" step="1" value="1" style="width:4.5em"></label>
        </div>
        <details class="small" style="margin-top:6px">
          <summary>Set measuring box by time and frequency</summary>
          <form id="wb-box-form" novalidate>
            <fieldset id="wb-box-fields" class="row" style="align-items:center;gap:6px;flex-wrap:wrap;border:0;padding:0" disabled>
              <label>Start (s) <input id="wb-t0" type="number" step="any" required style="width:9em"></label>
              <label>End (s) <input id="wb-t1" type="number" step="any" required style="width:9em"></label>
              <label>Low (Hz) <input id="wb-f0" type="number" step="any" required style="width:11em"></label>
              <label>High (Hz) <input id="wb-f1" type="number" step="any" required style="width:11em"></label>
              <button type="submit" class="small" id="wb-place">Measure box</button>
            </fieldset>
            <div role="alert" class="err" id="wb-box-error"></div>
          </form>
        </details>
        <div style="position:relative;margin-top:6px">
          <canvas id="wb-wf" width="1024" height="300" style="width:100%;height:300px;border-radius:6px;background:#000;image-rendering:pixelated;cursor:crosshair" title="Hover to read frequency, time and level; drag a box to measure"></canvas>
          <canvas id="wb-ov" width="1024" height="300" style="position:absolute;left:0;top:0;width:100%;height:300px;pointer-events:none"></canvas>
          <canvas id="wb-sel" width="1024" height="300" style="position:absolute;left:0;top:0;width:100%;height:300px;pointer-events:none"></canvas>
        </div>
        <div class="muted small" id="wb-axis" style="display:flex;justify-content:space-between"></div>
        <div class="small" id="wb-cursor" aria-live="polite" style="font-variant-numeric:tabular-nums;min-height:1.3em"></div>
        <div class="small" id="wb-measure" aria-live="polite" style="font-variant-numeric:tabular-nums"></div>
        <details style="margin-top:6px"><summary class="small">Metadata</summary><table id="wb-meta" class="small"></table></details>
      </div>
    </div>
    <h2 id="wb-runs-head" style="margin-top:22px">Runs <span class="sub">every start of a station and every replay</span></h2>
    <div class="card">
      <div class="row" style="margin-top:0;align-items:center;gap:8px;flex-wrap:wrap">
        <span class="muted small" style="flex:1">Tick two runs to compare them.</span>
        <select id="wb-filter" aria-label="Show the runs of one station" title="Show the runs of one station" style="flex:0 0 auto;width:auto"><option value="">All stations</option></select>
        <button id="wb-compare" disabled>Compare</button>
      </div>
      <div style="max-height:260px;overflow:auto;margin-top:6px"><table id="wb-runs"></table></div>
      <div id="wb-out" class="small" style="margin-top:10px"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let current = null, wf = null, wfBytes = null, overlayRun = null, lastRuns = 0;
  // The time slice the waterfall shows (seconds into the recording; null
  // length = the whole recording) and the measuring box, in
  // recording coordinates {t0, t1, f0, f1}.
  let view = {start: 0, seconds: null}, sel = null, drag = null;
  let opening = 0, rendering = 0;
  const WF_ROWS = 300, WF_BINS = 1024;
  const picked = new Set(), knownStations = new Set();

  const fmtTime = (t) => sdrbox.when(t, {seconds: true});
  const fmtBytes = (n) => n > 1e9 ? (n / 1e9).toFixed(1) + " GB" : n > 1e6 ? (n / 1e6).toFixed(1) + " MB" : (n / 1e3).toFixed(0) + " kB";
  const label = (m) => m.label || m.data?.text || m.ident || m.kind;
  // Preserve narrow channel offsets and short intervals late in a recording.
  const fmtHz = (v) => {
    if (Math.abs(v) >= 1e6) return (v / 1e6).toFixed(v % 100 ? 7 : 4) + " MHz";
    if (Math.abs(v) >= 1e3) return (v / 1e3).toFixed(v % 10 ? 4 : 2) + " kHz";
    return v.toFixed(1) + " Hz";
  };
  const fmtS = (v) => {
    if (Math.abs(v) >= 1) return v.toFixed(Number.isInteger(v * 1e3) ? 3 : 6) + " s";
    return Math.abs(v) >= 1e-3 ? (v * 1e3).toFixed(3) + " ms" : (v * 1e6).toFixed(1) + " µs";
  };

  // A perceptual-ish dark-blue -> yellow ramp, 256 entries.
  const ramp = Array.from({length: 256}, (_, i) => {
    const x = i / 255;
    return [Math.round(255 * Math.min(1, Math.max(0, 1.6 * x - 0.4))),
            Math.round(255 * Math.min(1, Math.max(0, 1.3 * x - 0.05))),
            Math.round(255 * Math.min(1, Math.max(0, x < 0.5 ? 0.25 + x : 1.4 - 1.4 * x)))];
  });

  // The box looks through the recordings for one request at a time and refuses a second.
  let listing = false, listAgain = false;
  async function loadCaptures() {
    if (listing) { listAgain = true; return; }
    listing = true;
    try { await listCaptures(); } finally { listing = false; }
    if (listAgain) { listAgain = false; loadCaptures(); }
  }

  async function listCaptures() {
    const r = await api("/api/captures");
    if (r.status === 429) setTimeout(loadCaptures, 1000);  // another browser asked just before
    if (!r.ok) return;
    const res = await r.json();
    $("wb-info").textContent = `Recordings (SigMF) in ${res.dirs.join(", ")}` + (res.items.length ? `: ${res.items.length}` : "");
    if (!res.items.length) {
      sdrbox.patch($("wb-caps"), `<tr><td class="empty">No recordings yet (sdrdsp record stations save here).</td></tr>`);
      return;
    }
    sdrbox.patch($("wb-caps"), "<tr><th>Capture / start</th><th>Frequency</th><th>Rate</th><th>Length</th><th>Size</th><th>Radio / station</th><th>Notes</th></tr>" +
      res.items.map((c) => `<tr data-id="${esc(c.id)}" style="cursor:pointer${current?.id === c.id ? ";background:var(--bg)" : ""}">
        <td class="small"><button class="small">${esc(c.name)}</button> ${esc((c.start || "").replace("T", " ").slice(0, 19))}</td><td>${esc(c.frequency === 0 ? "0 Hz" : hz(c.frequency))}</td>
        <td>${esc(hz(c.sample_rate).replace("Hz", "S/s"))}</td><td>${c.seconds != null ? esc(fmtS(c.seconds)) : "-"}</td>
        <td>${fmtBytes(c.bytes)}</td><td>${esc(c.station || c.sdrbox?.device || c.hw || "")}</td>
        <td class="small">${c.annotations ? `<span class="tag">${c.annotations} annotations</span> ` : ""}${esc(c.description || "")}</td></tr>`).join(""));
    for (const tr of $("wb-caps").querySelectorAll("tr[data-id]")) tr.onclick = () => open(tr.dataset.id);
  }

  sdrbox.openCapture = (id) => {
    if (!/^[0-9a-f]{12}$/.test(id)) return;
    if (box.classList.contains("folded")) box.querySelector("button.fold").click();
    open(id, true);
  };

  async function open(id, reveal = false) {
    const request = ++opening;
    $("wb-err").textContent = "";
    $("wb-open-error").textContent = "";
    const r = await api(`/api/captures/${id}`);
    const result = await r.json();
    if (request !== opening) return;
    if (!r.ok) {
      $("wb-open-error").textContent = result.detail || r.statusText;
      $("wb-open-error").focus();
      return;
    }
    const switched = current?.id !== id;
    current = result;
    overlayRun = null;
    if (switched) { view = {start: 0, seconds: null}; sel = null; }
    $("wb-detail").hidden = false;
    $("wb-name").textContent = current.name;
    if (reveal) {
      $("wb-name").focus({preventScroll: true});
      $("wb-detail").scrollIntoView({block: "center"});
    }
    $("wb-station").innerHTML = current.stations.map((s) =>
      `<option value="${esc(s.name)}" ${s.ok ? "" : "disabled"} title="${esc(s.why || "")}">${esc(s.name)}${s.ok ? "" : " (n/a)"}</option>`).join("");
    const first = current.stations.find((s) => s.ok);
    if (first) $("wb-station").value = first.name;
    $("wb-replay").disabled = !first;
    const g = current.meta.global || {};
    const rows = Object.entries(g).map(([k, v]) => [k, typeof v === "object" ? JSON.stringify(v) : v]);
    $("wb-meta").innerHTML = rows.map(([k, v]) => `<tr><td class="muted">${esc(k)}</td><td>${esc(v)}</td></tr>`).join("") +
      `<tr><td class="muted">file</td><td>${esc(current.path)}</td></tr>`;
    loadCaptures();
    drawWaterfall();
  }

  async function drawWaterfall() {
    const request = ++rendering;
    wf = wfBytes = drag = null;
    $("wb-box-fields").disabled = true;
    $("wb-box-error").textContent = $("wb-cursor").textContent = "";
    drawSelection();
    drawOverlay();
    const cv = $("wb-wf"), ctx = cv.getContext("2d");
    ctx.fillStyle = "#000"; ctx.fillRect(0, 0, cv.width, cv.height);
    $("wb-axis").innerHTML = "<span>computing waterfall…</span>";
    const g = geometry(view.seconds ?? current.seconds);
    let q = `rows=${g.rows}&bins=${g.bins}`;
    if (view.start > 0) q += `&start=${view.start}`;
    if (view.seconds) q += `&seconds=${view.seconds}`;
    const r = await api(`/api/captures/${current.id}/waterfall?${q}`);
    const result = await r.json();
    if (request !== rendering) return;
    if (!r.ok) { $("wb-axis").innerHTML = `<span class="err">${esc(result.detail)}</span>`; return; }
    wf = result;
    const bytes = wfBytes = Uint8Array.from(atob(wf.data), (c) => c.charCodeAt(0));
    const img = ctx.createImageData(wf.bins, wf.rows);
    for (let i = 0; i < bytes.length; i++) {
      const [R, G, B] = ramp[bytes[i]];
      img.data[4 * i] = R; img.data[4 * i + 1] = G; img.data[4 * i + 2] = B; img.data[4 * i + 3] = 255;
    }
    cv.width = wf.bins; cv.height = wf.rows;
    ctx.putImageData(img, 0, 0);
    const lo = wf.frequency - wf.sample_rate / 2, hi = wf.frequency + wf.sample_rate / 2;
    // Say what one pixel is worth, so a measurement's precision is clear.
    const rowS = wf.row_seconds ?? wf.seconds / wf.rows;
    $("wb-axis").innerHTML = `<span>${esc(fmtHz(lo))}</span><span title="Each row averages up to 8 FFTs of its slice; colours span the 5th to 99.8th percentile of the levels">${esc(fmtS(wf.start_s))} to ${esc(fmtS(wf.start_s + wf.seconds))} top to bottom${wf.total_seconds && wf.seconds < wf.total_seconds - 1e-6 ? ` of ${esc(fmtS(wf.total_seconds))}` : ""}
      · ${esc(wf.min_db)}…${esc(wf.max_db)} ${esc(wf.units || "dB")} · ${esc(fmtHz(wf.sample_rate / wf.bins))} × ${esc(fmtS(rowS))} per pixel</span><span>${esc(fmtHz(hi))}</span>`;
    $("wb-from").value = wf.start_s;
    $("wb-len").value = wf.seconds;
    syncBoxFields();
    drawOverlay();
    drawSelection();
  }

  // Rows and bins for a slice: each row needs at least one FFT of `bins`
  // samples, so a short zoom gets fewer rows (and, if very short, a smaller
  // FFT) instead of blank rows. rows * bins stays within the server budget.
  function geometry(seconds) {
    const samples = (seconds || 0) * (current?.sample_rate || 0);
    if (!samples) return {rows: WF_ROWS, bins: WF_BINS};
    let bins = WF_BINS;
    while (bins > 16 && samples / bins < 32) bins /= 2;
    return {rows: Math.max(1, Math.min(WF_ROWS, Math.floor(samples / bins))), bins};
  }

  function showSlice(start, seconds) {
    const total = current?.seconds;
    start = Math.max(0, Number(start) || 0);
    seconds = Number(seconds) > 0 ? Number(seconds) : null;
    if (total) {
      start = Math.min(start, Math.max(0, total - 1e-6));
      if (seconds && start + seconds > total) seconds = total - start;
      if (!start && seconds && seconds >= total - 1e-9) seconds = null;
    }
    // Round relative to the value so a sub-microsecond zoom cannot become zero.
    view = {start: +start.toPrecision(15), seconds: seconds ? +seconds.toPrecision(15) : null};
    drawWaterfall();
  }

  // Pointer position as recording coordinates.
  function at(e) {
    const rc = $("wb-wf").getBoundingClientRect();
    const fx = Math.min(1, Math.max(0, (e.clientX - rc.left) / rc.width));
    const fy = Math.min(1, Math.max(0, (e.clientY - rc.top) / rc.height));
    const lo = wf.frequency - wf.sample_rate / 2;
    return {fx, fy, f: lo + fx * wf.sample_rate, t: wf.start_s + fy * wf.seconds};
  }

  function level(p) {
    if (!wfBytes) return "";
    const row = Math.min(wf.rows - 1, Math.floor(p.fy * wf.rows)), bin = Math.min(wf.bins - 1, Math.floor(p.fx * wf.bins));
    const v = wfBytes[row * wf.bins + bin];
    const db = wf.min_db + v / 255 * (wf.max_db - wf.min_db);
    const value = v === 0 ? `≤ ${wf.min_db}` : v === 255 ? `≥ ${wf.max_db}` : db.toFixed(1);
    return `${value} ${wf.units || "dB"}`;
  }

  // A keyboard selection and a pointer drag share recording coordinates.
  // Zoom changes the visible time bounds, never the recording's time origin.
  function boxLimits() {
    return {t0: wf.start_s, t1: wf.start_s + wf.seconds,
      f0: wf.frequency - wf.sample_rate / 2, f1: wf.frequency + wf.sample_rate / 2};
  }

  function syncBoxFields() {
    $("wb-box-error").textContent = "";
    if (!wf) return;
    const bounds = boxLimits();
    $("wb-box-fields").disabled = !(bounds.t1 > bounds.t0 && bounds.f1 > bounds.f0);
    const source = sel || bounds;
    for (const key of ["t", "f"]) {
      const start = $("wb-" + key + "0"), end = $("wb-" + key + "1");
      start.min = end.min = bounds[key + "0"];
      start.max = end.max = bounds[key + "1"];
      start.value = Math.min(source[key + "0"], source[key + "1"]);
      end.value = Math.max(source[key + "0"], source[key + "1"]);
    }
  }

  $("wb-box-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!wf || $("wb-box-fields").disabled) return;
    const {t0, t1, f0, f1} = boxLimits();
    const start = $("wb-t0").valueAsNumber, end = $("wb-t1").valueAsNumber;
    const low = $("wb-f0").valueAsNumber, high = $("wb-f1").valueAsNumber;
    const error = $("wb-box-error");
    if (!(t0 <= start && start < end && end <= t1)) {
      error.textContent = `Enter increasing times from ${t0} to ${t1} seconds into the recording.`;
      return;
    }
    if (!(f0 <= low && low < high && high <= f1)) {
      error.textContent = `Enter increasing frequencies from ${f0} to ${f1} Hz.`;
      return;
    }
    error.textContent = "";
    drag = null;
    sel = {t0: start, t1: end, f0: low, f1: high};
    drawSelection();
  });

  function clearBox() {
    sel = drag = null;
    syncBoxFields();
    drawSelection();
  }

  function drawSelection() {
    const cv = $("wb-sel"), ctx = cv.getContext("2d");
    ctx.clearRect(0, 0, cv.width, cv.height);
    const box = sel || drag;
    if (!wf || !box) { $("wb-measure").textContent = ""; return; }
    const lo = wf.frequency - wf.sample_rate / 2;
    const x = (f) => (f - lo) / wf.sample_rate * cv.width, y = (t) => (t - wf.start_s) / wf.seconds * cv.height;
    const x0 = x(Math.min(box.f0, box.f1)), x1 = x(Math.max(box.f0, box.f1));
    const y0 = y(Math.min(box.t0, box.t1)), y1 = y(Math.max(box.t0, box.t1));
    ctx.fillStyle = "rgba(80,200,255,0.12)"; ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
    ctx.strokeStyle = "#50c8ff"; ctx.lineWidth = 1; ctx.setLineDash([4, 3]);
    ctx.strokeRect(x0 + 0.5, y0 + 0.5, Math.max(1, x1 - x0), Math.max(1, y1 - y0));
    ctx.setLineDash([]);
    const n = symbols();
    for (let k = 1; k < n; k++) {
      const yy = y0 + (y1 - y0) * k / n;
      ctx.beginPath(); ctx.moveTo(x0, yy); ctx.lineTo(x1, yy); ctx.stroke();
    }
    measure(box, n);
  }

  function symbols() {
    const n = Math.round(Number($("wb-syms").value));
    return Number.isFinite(n) ? Math.max(1, Math.min(200, n)) : 1;
  }

  function measure(box, n) {
    const t0 = Math.min(box.t0, box.t1), t1 = Math.max(box.t0, box.t1);
    const f0 = Math.min(box.f0, box.f1), f1 = Math.max(box.f0, box.f1);
    const dt = t1 - t0, df = f1 - f0;
    const parts = [`Box ${fmtS(t0)} … ${fmtS(t1)}: Δt ${fmtS(dt)}${dt > 0 ? ` (1/Δt ${fmtHz(1 / dt)})` : ""}`,
      `Δf ${fmtHz(df)} centred on ${fmtHz((f0 + f1) / 2)}`];
    if (n > 1 && dt > 0) parts.push(`${n} symbols of ${fmtS(dt / n)}: ${(n / dt).toFixed(n / dt >= 100 ? 0 : 2)} Bd`);
    const el = $("wb-measure");
    el.innerHTML = `<span>${esc(parts.join(" · "))}</span> <button class="small" id="wb-zoomsel" ${dt * wf.sample_rate >= 16 ? "" : 'disabled title="A zoom needs at least 16 samples"'}>Zoom to box</button> <button class="small" id="wb-clear">Clear</button>`;
    $("wb-zoomsel").onclick = () => { const s = sel; sel = null; if (s) showSlice(Math.min(s.t0, s.t1), Math.abs(s.t1 - s.t0)); };
    $("wb-clear").onclick = clearBox;
  }

  // Annotations of the file (white) and decodes of the chosen replay run (orange).
  function drawOverlay() {
    const ov = $("wb-ov"), ctx = ov.getContext("2d");
    ctx.clearRect(0, 0, ov.width, ov.height);
    if (!wf || !current) return;
    const lo = wf.frequency - wf.sample_rate / 2;
    const x = (f) => (f - lo) / wf.sample_rate * ov.width;
    const y = (t) => (t - wf.start_s) / wf.seconds * ov.height;
    const mark = (t0, t1, f0, f1, text, color) => {
      const x0 = f0 != null ? x(f0) : 0, x1 = f1 != null ? x(f1) : ov.width;
      ctx.strokeStyle = color; ctx.lineWidth = 2;
      ctx.strokeRect(x0, y(t0), x1 - x0, Math.max(3, y(t1) - y(t0)));
      ctx.fillStyle = color; ctx.font = "12px system-ui"; ctx.fillText(String(text).slice(0, 40), x0 + 3, y(t0) + 12);
    };
    for (const a of current.meta.annotations || []) {
      const t0 = a["core:sample_start"] / wf.sample_rate;
      const t1 = t0 + (a["core:sample_count"] || 0) / wf.sample_rate;
      mark(t0, t1, a["core:freq_lower_edge"], a["core:freq_upper_edge"], a["core:label"] || "", "#ffffff");
    }
    for (const m of overlayRun?.items || []) {
      const d = m.data || {};
      if (typeof d.t !== "number" || (d.event === "signal" && d.state === "open")) continue;
      const duration = Number.isFinite(d.duration_s) && d.duration_s > 0 ? d.duration_s : 0;
      const t0 = d.state === "close" ? Math.max(0, d.t - duration) : d.t;
      const [low, high] = m.freq_edges_hz || [];
      mark(t0, t0 + duration, low, high, label(m), "#ff9f1c");
    }
  }

  $("wb-ov").width = 1024;
  const wfc = $("wb-wf");
  wfc.addEventListener("pointermove", (e) => {
    if (!wf) return;
    const p = at(e);
    $("wb-cursor").textContent = `${fmtHz(p.f)} · ${fmtS(p.t)} · ${level(p)}`;
    if (drag) { drag.f1 = p.f; drag.t1 = p.t; drawSelection(); }
  });
  wfc.addEventListener("pointerleave", () => { $("wb-cursor").textContent = ""; });
  wfc.addEventListener("pointerdown", (e) => {
    if (!wf || e.button !== 0) return;
    const p = at(e);
    wfc.setPointerCapture?.(e.pointerId);
    drag = {t0: p.t, t1: p.t, f0: p.f, f1: p.f};
    sel = null;
  });
  const finish = () => {
    if (!drag) return;
    const tiny = Math.abs(drag.t1 - drag.t0) < wf.seconds / wf.rows && Math.abs(drag.f1 - drag.f0) < wf.sample_rate / wf.bins;
    sel = tiny ? null : drag;
    drag = null;
    syncBoxFields();
    drawSelection();
  };
  wfc.addEventListener("pointerup", finish);
  wfc.addEventListener("pointercancel", () => { drag = null; drawSelection(); });
  $("wb-syms").addEventListener("input", drawSelection);
  $("wb-show").onclick = () => { sel = null; showSlice($("wb-from").value, $("wb-len").value); };
  $("wb-full").onclick = () => { sel = null; showSlice(0, null); };
  for (const id of ["wb-from", "wb-len"]) $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") $("wb-show").click(); });
  $("wb-detail").addEventListener("keydown", (e) => { if (e.key === "Escape" && (sel || drag)) clearBox(); });
  $("wb-replay").onclick = async () => {
    $("wb-err").textContent = "";
    const r = await api(`/api/captures/${current.id}/replay`, {method: "POST", json: {station: $("wb-station").value, realtime: $("wb-realtime").checked}});
    if (!r.ok) { $("wb-err").textContent = (await r.json()).detail; return; }
    const {run} = await r.json();
    $("wb-err").textContent = `run ${run} started`;
    // Show the new run shortly, unless the user opens something else first
    // (a later Compare or run link must not be overwritten by this).
    clearTimeout(showTimer);
    showTimer = setTimeout(() => showRun(run), 1500);
    loadRuns();
  };

  async function loadRuns() {
    lastRuns = Date.now();
    const only = $("wb-filter").value;
    const r = await api("/api/runs?limit=40" + (only ? "&station=" + encodeURIComponent(only) : ""));
    if (!r.ok) { sdrbox.patch($("wb-runs"), `<tr><td class="empty">${esc((await r.json()).detail)}</td></tr>`); return; }
    const {items} = await r.json();
    for (const x of items) knownStations.add(x.station);
    sdrbox.patch($("wb-filter"), `<option value="">All stations</option>` + [...knownStations].sort().map((st) =>
      `<option value="${esc(st)}"${st === only ? " selected" : ""}>${esc(st)}</option>`).join(""));
    if (!items.length) {
      sdrbox.patch($("wb-runs"), `<tr><td class="empty">${only ? `No runs of ${esc(only)} yet.` : "No runs yet: start a station or replay a recording."}</td></tr>`);
      return;
    }
    sdrbox.patch($("wb-runs"), "<tr><th></th><th>#</th><th>Kind</th><th>Station</th><th>Source</th><th>Started</th><th>Length</th><th>Decodes</th><th>State</th></tr>" +
      items.map((x) => `<tr><td><input type="checkbox" data-run="${x.id}" aria-label="Pick run ${x.id} to compare" ${picked.has(x.id) ? "checked" : ""}></td>
        <td><a href="#" data-show="${x.id}" style="color:var(--accent)">${x.id}</a></td><td><span class="tag">${esc(x.kind)}</span></td>
        <td>${esc(x.station)}</td><td class="small">${esc(x.kind === "replay" ? x.source.split("/").pop() : x.source)}</td>
        <td class="small">${fmtTime(x.started)}</td><td>${(((x.ended || Date.now() / 1000) - x.started)).toFixed(0)} s</td>
        <td${x.deleted_to ? ` title="${esc(gone(x))}"` : ""}>${x.messages}${x.deleted_to ? " left" : ""}</td><td>${esc(x.state)}${x.stats?.realtime_x ? ` <span class="muted small">${x.stats.realtime_x}×</span>` : ""}
          ${x.kind === "replay" && x.state === "running" ? `<button class="small" data-stop="${x.id}" title="Stop this replay">Stop</button>` : ""}</td></tr>`).join(""));
    for (const cb of $("wb-runs").querySelectorAll("input[data-run]")) cb.onchange = () => {
      const id = Number(cb.dataset.run);
      cb.checked ? picked.add(id) : picked.delete(id);
      $("wb-compare").disabled = picked.size !== 2;
    };
    for (const a of $("wb-runs").querySelectorAll("a[data-show]")) a.onclick = (e) => { e.preventDefault(); clearTimeout(showTimer); showRun(Number(a.dataset.show)); };
    for (const b of $("wb-runs").querySelectorAll("button[data-stop]")) b.onclick = () => stopRun(Number(b.dataset.stop), b);
  }

  async function stopRun(id, button) {
    if (button) button.disabled = true;
    const r = await api(`/api/runs/${id}/stop`, {method: "POST"});
    if (!r.ok) $("wb-out").textContent = (await r.json()).detail;
    setTimeout(loadRuns, 500);
  }

  // Write a replay run's decodes into the open recording as SigMF
  // annotations (or take them out again), then redraw the overlay.
  async function annotate(run, remove) {
    const msg = $("wb-ann-msg");
    msg.textContent = remove ? "removing…" : "writing…";
    const r = await api(`/api/captures/${current.id}/annotate`, {method: "POST", json: {run: run.id, remove}});
    const res = await r.json();
    if (!r.ok) { msg.textContent = res.detail || r.statusText; msg.className = "err small"; return; }
    msg.className = "muted small";
    msg.textContent = remove ? `Run ${run.id}'s annotations removed; ${res.total} left in the file.`
      : `${res.written} annotations written${res.skipped ? ` (${res.skipped} decodes had no time in the recording)` : ""}; ${res.total} in the file.`;
    const d = await api(`/api/captures/${current.id}`);
    if (d.ok) { const fresh = await d.json(); if (current && fresh.id === current.id) { current.meta = fresh.meta; drawOverlay(); loadCaptures(); } }
  }

  // Decodes go when they are too old or the message log is full: the run stays.
  const gone = (run) => `Decodes up to ${sdrbox.when(run.deleted_to)} are no longer in the message log.`;
  let showTimer = null;

  async function showRun(id) {
    const r = await api(`/api/runs/${id}?limit=300`);
    if (!r.ok) return;
    const run = await r.json();
    const mine = current && run.kind === "replay" && run.source === current.path;
    if (mine) { overlayRun = run; drawOverlay(); }
    const replaying = run.kind === "replay" && run.state === "running";
    const actions = replaying ? `<button class="small" id="wb-run-stop">Stop replay</button>`
      : mine ? `<button class="small" id="wb-ann" title="Save these decodes in the recording's SigMF annotations, so inspectrum, SigMF tools and this page show them (sdrbox captures annotate)">Write into recording</button>
        <button class="small" id="wb-ann-rm" title="Take this run's annotations out of the recording again; other annotations stay">Remove from recording</button>` : "";
    $("wb-out").innerHTML = `<b>Run ${run.id}</b> <span class="muted">${esc(run.kind)} of ${esc(run.station)} · ${esc(run.state)}
      · ${run.messages} decodes${run.meta?.host ? ` · ${esc(run.meta.host.os)} ${esc(run.meta.host.arch)}` : ""}</span>
      ${actions} <span class="muted small" id="wb-ann-msg"></span>
      ${run.deleted_to ? `<div class="muted small">${esc(gone(run))}</div>` : ""}
      <div style="max-height:220px;overflow:auto;margin-top:6px"><table>
      <tr><th>Time</th><th>Kind</th><th>Ident</th><th>Decode</th></tr>${run.items.length ? "" : `<tr><td colspan="4" class="empty">${run.deleted_to ? "No decodes left." : run.state === "running" ? "No decodes yet." : "This run decoded nothing."}</td></tr>`}${run.items.map((m) =>
        `<tr title="${esc(JSON.stringify(m.data))}"><td class="small">${typeof m.data.t === "number" ? m.data.t.toFixed(2) + " s" : esc(sdrbox.when(m.time, {seconds: true}))}</td>
        <td><span class="tag">${esc(m.kind)}</span></td><td><b>${esc(m.ident)}</b></td><td>${esc(label(m))}</td></tr>`).join("")}</table></div>`;
    if (replaying) $("wb-run-stop").onclick = async (e) => { await stopRun(run.id, e.target); setTimeout(() => showRun(run.id), 800); };
    if (mine && !replaying) {
      $("wb-ann").onclick = () => annotate(run, false);
      $("wb-ann-rm").onclick = () => annotate(run, true);
    }
  }

  $("wb-compare").onclick = async () => {
    clearTimeout(showTimer);
    const [a, b] = [...picked].sort((x, y) => x - y);
    const r = await api(`/api/runs/compare?a=${a}&b=${b}`);
    if (!r.ok) { $("wb-out").textContent = (await r.json()).detail; return; }
    const c = await r.json();
    const side = (s) => `<td>${esc(s.station)}<br><span class="muted small">${esc(s.source)}</span></td>`;
    const list = (items) => items.length ? items.map((m) => `<div title="${esc(JSON.stringify(m.data))}"><span class="tag">${esc(m.kind)}</span> ${esc(label(m))}</div>`).join("") : '<span class="muted">none</span>';
    $("wb-out").innerHTML = `<table>
      <tr><th></th><th>Run ${c.a.id} (${esc(c.a.kind)})</th><th>Run ${c.b.id} (${esc(c.b.kind)})</th></tr>
      <tr><td class="muted">Station / source</td>${side(c.a)}${side(c.b)}</tr>
      <tr><td class="muted">Machine</td><td>${esc(c.a.host?.os || "-")} ${esc(c.a.host?.arch || "")}</td><td>${esc(c.b.host?.os || "-")} ${esc(c.b.host?.arch || "")}</td></tr>
      <tr><td class="muted"${c.overlap_s != null ? ' title="Two live runs: only the decodes while both were running count"' : ""}>Decodes${c.overlap_s != null ? " while both ran" : ""}</td><td><b>${c.a.messages}</b> (${c.a.per_minute}/min)</td><td><b>${c.b.messages}</b> (${c.b.per_minute}/min)</td></tr>
      ${Object.entries(c.by_kind).map(([k, v]) => `<tr><td class="muted">${esc(k)}</td><td>${v.a}</td><td>${v.b}</td></tr>`).join("")}
      ${c.a.median_level != null || c.b.median_level != null ? `<tr><td class="muted">Median level</td><td>${c.a.median_level ?? "-"} dB</td><td>${c.b.median_level ?? "-"} dB</td></tr>` : ""}
      ${c.a.kind === "replay" || c.b.kind === "replay" ? `<tr><td class="muted">Replay speed</td><td>${c.a.kind === "replay" ? (c.a.stats?.realtime_x ?? "-") + "×" : "live"}</td><td>${c.b.kind === "replay" ? (c.b.stats?.realtime_x ?? "-") + "×" : "live"}</td></tr>` : ""}
      <tr><td class="muted">Only here</td><td>${c.only_a}</td><td>${c.only_b}</td></tr>
      <tr><td class="muted"></td><td>${list(c.only_a_items)}</td><td>${list(c.only_b_items)}</td></tr></table>
      <div class="muted" style="margin-top:6px">${c.common} decodes in both${c.overlap_s != null ? `, over the ${c.overlap_s} s both ran` : ""}${c.level_delta_db != null ? `; run ${c.a.id} hears common signals ${c.level_delta_db > 0 ? "+" : ""}${c.level_delta_db} dB vs run ${c.b.id}` : ""}.</div>
      ${[c.a, c.b].filter((s) => s.deleted_to).map((s) => `<div class="muted small">Run ${s.id}: ${esc(gone(s))} Only later ones are compared.</div>`).join("")}`;
  };

  $("wb-filter").onchange = () => loadRuns();
  loadCaptures();
  sdrbox.panels.push({
    render(status) {
      for (const st of status.stations || []) if (st.name && !st.name.startsWith("invent-")) knownStations.add(st.name);
      if (status.workbench) $("wb-count").textContent = `${status.workbench.captures} recordings`;
      if (Date.now() - lastRuns > 10000) { loadRuns(); if (!listing) loadCaptures(); }
    },
  });
})();
