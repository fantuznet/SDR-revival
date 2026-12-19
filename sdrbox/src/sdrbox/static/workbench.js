// Capture workbench panel: recordings with their waterfall and decodes on top,
// replay through a station's decoder, and two runs side by side.
(() => {
  const {esc, hz, api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Captures <span class="sub" id="wb-count"></span></h2>
    <div class="card">
      <div class="muted small" id="wb-info">Recordings (SigMF) under the data directory.</div>
      <div style="max-height:260px;overflow:auto;margin-top:6px"><table id="wb-caps"></table></div>
      <div id="wb-detail" hidden style="margin-top:12px">
        <div class="row" style="margin-top:0;align-items:center;gap:8px;flex-wrap:wrap">
          <b id="wb-name"></b>
          <select id="wb-station" title="Station whose decoder and settings the replay uses"></select>
          <label class="small"><input type="checkbox" id="wb-realtime"> real time</label>
          <button class="primary" id="wb-replay">Replay</button>
          <span class="err small" id="wb-err" style="margin:0"></span>
        </div>
        <div style="position:relative;margin-top:8px">
          <canvas id="wb-wf" width="1024" height="300" style="width:100%;height:300px;border-radius:6px;background:#000;image-rendering:pixelated"></canvas>
          <canvas id="wb-ov" width="1024" height="300" style="position:absolute;left:0;top:0;width:100%;height:300px;pointer-events:none"></canvas>
        </div>
        <div class="muted small" id="wb-axis" style="display:flex;justify-content:space-between"></div>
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
  let current = null, wf = null, overlayRun = null, lastRuns = 0;
  const picked = new Set(), knownStations = new Set();

  const fmtTime = (t) => sdrbox.when(t, {seconds: true});
  const fmtBytes = (n) => n > 1e9 ? (n / 1e9).toFixed(1) + " GB" : n > 1e6 ? (n / 1e6).toFixed(1) + " MB" : (n / 1e3).toFixed(0) + " kB";
  const label = (m) => m.label || m.data?.text || m.ident || m.kind;

  // A perceptual-ish dark-blue -> yellow ramp, 256 entries.
  const ramp = Array.from({length: 256}, (_, i) => {
    const x = i / 255;
    return [Math.round(255 * Math.min(1, Math.max(0, 1.6 * x - 0.4))),
            Math.round(255 * Math.min(1, Math.max(0, 1.3 * x - 0.05))),
            Math.round(255 * Math.min(1, Math.max(0, x < 0.5 ? 0.25 + x : 1.4 - 1.4 * x)))];
  });

  async function loadCaptures() {
    const r = await api("/api/captures");
    if (!r.ok) return;
    const res = await r.json();
    $("wb-info").textContent = `Recordings (SigMF) in ${res.dirs.join(", ")}` + (res.items.length ? `: ${res.items.length}` : "");
    if (!res.items.length) {
      sdrbox.patch($("wb-caps"), `<tr><td class="empty">No recordings yet (sdrdsp record stations save here).</td></tr>`);
      return;
    }
    sdrbox.patch($("wb-caps"), "<tr><th>Start</th><th>Frequency</th><th>Rate</th><th>Length</th><th>Size</th><th>Radio / station</th><th>Notes</th></tr>" +
      res.items.map((c) => `<tr data-id="${esc(c.id)}" style="cursor:pointer${current?.id === c.id ? ";background:var(--bg)" : ""}">
        <td class="small">${esc((c.start || "").replace("T", " ").slice(0, 19))}</td><td>${esc(hz(c.frequency))}</td>
        <td>${esc(hz(c.sample_rate).replace("Hz", "S/s"))}</td><td>${c.seconds != null ? c.seconds.toFixed(1) + " s" : "-"}</td>
        <td>${fmtBytes(c.bytes)}</td><td>${esc(c.station || c.sdrbox?.device || c.hw || "")}</td>
        <td class="small">${c.annotations ? `<span class="tag">${c.annotations} annotations</span> ` : ""}${esc(c.description || "")}</td></tr>`).join(""));
    for (const tr of $("wb-caps").querySelectorAll("tr[data-id]")) tr.onclick = () => open(tr.dataset.id);
  }

  async function open(id) {
    $("wb-err").textContent = "";
    const r = await api(`/api/captures/${id}`);
    if (!r.ok) { $("wb-err").textContent = (await r.json()).detail; return; }
    current = await r.json();
    overlayRun = null;
    $("wb-detail").hidden = false;
    $("wb-name").textContent = current.name;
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
    const cv = $("wb-wf"), ctx = cv.getContext("2d");
    ctx.fillStyle = "#000"; ctx.fillRect(0, 0, cv.width, cv.height);
    $("wb-axis").innerHTML = "<span>computing waterfall…</span>";
    const r = await api(`/api/captures/${current.id}/waterfall?rows=300&bins=1024`);
    if (!r.ok) { $("wb-axis").innerHTML = `<span class="err">${esc((await r.json()).detail)}</span>`; return; }
    wf = await r.json();
    const bytes = Uint8Array.from(atob(wf.data), (c) => c.charCodeAt(0));
    const img = ctx.createImageData(wf.bins, wf.rows);
    for (let i = 0; i < bytes.length; i++) {
      const [R, G, B] = ramp[bytes[i]];
      img.data[4 * i] = R; img.data[4 * i + 1] = G; img.data[4 * i + 2] = B; img.data[4 * i + 3] = 255;
    }
    cv.width = wf.bins; cv.height = wf.rows;
    ctx.putImageData(img, 0, 0);
    const lo = wf.frequency - wf.sample_rate / 2, hi = wf.frequency + wf.sample_rate / 2;
    $("wb-axis").innerHTML = `<span>${(lo / 1e6).toFixed(4)} MHz</span><span>${wf.seconds.toFixed(1)} s top to bottom, ${wf.min_db}…${wf.max_db} dB</span><span>${(hi / 1e6).toFixed(4)} MHz</span>`;
    drawOverlay();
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
      ctx.strokeRect(x0, y(t0), Math.max(3, x1 - x0), Math.max(3, y(t1) - y(t0)));
      ctx.fillStyle = color; ctx.font = "12px system-ui"; ctx.fillText(text.slice(0, 40), x0 + 3, y(t0) + 12);
    };
    for (const a of current.meta.annotations || []) {
      const t0 = a["core:sample_start"] / wf.sample_rate;
      const t1 = t0 + (a["core:sample_count"] || 0) / wf.sample_rate;
      mark(t0, t1, a["core:freq_lower_edge"], a["core:freq_upper_edge"], a["core:label"] || "", "#ffffff");
    }
    for (const m of overlayRun?.items || []) {
      const d = m.data || {};
      if (typeof d.t !== "number" || (d.event === "signal" && d.state === "open")) continue;
      const t1 = d.t, t0 = d.state === "close" ? d.t - (d.duration_s || 0) : d.t;
      mark(t0, d.state === "close" ? t1 : t0 + (d.duration_s || 0), d.freq ? d.freq - 6250 : null, d.freq ? d.freq + 6250 : null, label(m), "#ff9f1c");
    }
  }

  $("wb-ov").width = 1024;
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
        <td>${x.messages}</td><td>${esc(x.state)}${x.stats?.realtime_x ? ` <span class="muted small">${x.stats.realtime_x}×</span>` : ""}</td></tr>`).join(""));
    for (const cb of $("wb-runs").querySelectorAll("input[data-run]")) cb.onchange = () => {
      const id = Number(cb.dataset.run);
      cb.checked ? picked.add(id) : picked.delete(id);
      $("wb-compare").disabled = picked.size !== 2;
    };
    for (const a of $("wb-runs").querySelectorAll("a[data-show]")) a.onclick = (e) => { e.preventDefault(); clearTimeout(showTimer); showRun(Number(a.dataset.show)); };
  }

  let showTimer = null;

  async function showRun(id) {
    const r = await api(`/api/runs/${id}?limit=300`);
    if (!r.ok) return;
    const run = await r.json();
    if (current && run.source === current.path) { overlayRun = run; drawOverlay(); }
    $("wb-out").innerHTML = `<b>Run ${run.id}</b> <span class="muted">${esc(run.kind)} of ${esc(run.station)} · ${esc(run.state)}
      · ${run.messages} decodes${run.meta?.host ? ` · ${esc(run.meta.host.os)} ${esc(run.meta.host.arch)}` : ""}</span>
      <div style="max-height:220px;overflow:auto;margin-top:6px"><table>
      <tr><th>Time</th><th>Kind</th><th>Ident</th><th>Decode</th></tr>${run.items.length ? "" : `<tr><td colspan="4" class="empty">${run.state === "running" ? "No decodes yet." : "This run decoded nothing."}</td></tr>`}${run.items.map((m) =>
        `<tr title="${esc(JSON.stringify(m.data))}"><td class="small">${typeof m.data.t === "number" ? m.data.t.toFixed(2) + " s" : esc(sdrbox.when(m.time, {seconds: true}))}</td>
        <td><span class="tag">${esc(m.kind)}</span></td><td><b>${esc(m.ident)}</b></td><td>${esc(label(m))}</td></tr>`).join("")}</table></div>`;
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
      <div class="muted" style="margin-top:6px">${c.common} decodes in both${c.overlap_s != null ? `, over the ${c.overlap_s} s both ran` : ""}${c.level_delta_db != null ? `; run ${c.a.id} hears common signals ${c.level_delta_db > 0 ? "+" : ""}${c.level_delta_db} dB vs run ${c.b.id}` : ""}.</div>`;
  };

  $("wb-filter").onchange = () => loadRuns();
  loadCaptures();
  sdrbox.panels.push({
    render(status) {
      for (const st of status.stations || []) if (st.name && !st.name.startsWith("invent-")) knownStations.add(st.name);
      if (status.workbench) $("wb-count").textContent = `${status.workbench.captures} recordings`;
      if (Date.now() - lastRuns > 10000) { loadRuns(); loadCaptures(); }
    },
  });
})();
