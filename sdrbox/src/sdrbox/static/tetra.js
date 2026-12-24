// TETRA panel: which TETRA networks and cells the box hears. Monitor a band
// slice live on a radio (the `tetra` experiment, one scan per 2.5 s block),
// scan a SigMF recording, or run the self-test (two made-up networks).
// Receive only: network and cell identity, neighbour cells, load and security
// class from the broadcast signalling; no voice, no messages, no addresses.
//
// The controls are built once; refreshes only rewrite the tables (radio and
// file lists go through sdrbox.patch, which leaves a select alone in use).
(() => {
  const {esc, api, hz} = sdrbox;
  const patch = (el, html) => (sdrbox.patch ? sdrbox.patch(el, html) : (el.innerHTML = html));
  const box = document.createElement("div");
  box.innerHTML = `<h2>TETRA networks <span class="sub">network, cell, load and encryption flags, receive only</span></h2>
    <div class="card" id="tt-card">
      <div class="small" id="tt-notes"></div>
      <div style="display:grid;gap:8px;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));margin:6px 0 10px">
        <div class="job" style="margin:0">
          <b class="small">Monitor live</b> <span class="muted small">scans a band slice every 2.5 s</span>
          <div class="row"><select id="tt-radio" aria-label="Radio for the TETRA monitor"></select></div>
          <div class="row"><input id="tt-freq" aria-label="Centre frequency" title="Centre of the slice, e.g. 420M (410-430 MHz civil TETRA)" style="width:130px"></div>
          <div class="row"><button class="primary" id="tt-start">Monitor</button><button id="tt-stop">Stop</button></div>
          <div class="small" id="tt-live"></div>
        </div>
        <div class="job" style="margin:0">
          <b class="small">Scan a recording</b> <span class="muted small">SigMF over a TETRA band</span>
          <div class="row"><select id="tt-file" aria-label="Recording to scan"></select></div>
          <div class="row" style="align-items:center"><button id="tt-scan">Scan</button><button id="tt-cancel" class="small" hidden>Cancel</button>
            <span class="muted small" id="tt-hint"></span></div>
        </div>
        <div class="job" style="margin:0">
          <b class="small">Self-test</b> <span class="muted small">two made-up networks, three carriers</span>
          <div class="row"><button id="tt-demo">Run self-test</button></div>
          <div class="small" id="tt-demores"></div>
        </div>
      </div>
      <div class="err small" id="tt-err" role="alert" style="white-space:pre-wrap"></div>
      <div id="tt-result"></div>
      <h3>Networks heard <span class="muted small" id="tt-count"></span></h3>
      <div style="max-height:200px;overflow:auto"><table id="tt-nets"></table></div>
      <div id="tt-near"></div>
      <h3>Carriers heard</h3>
      <div class="row small" style="margin:0 0 6px">
        <select id="tt-hours" aria-label="How far back" style="flex:none"><option value="1">last hour</option><option value="24" selected>last day</option><option value="168">last 7 days</option></select>
      </div>
      <div style="max-height:300px;overflow:auto"><table id="tt-carriers"></table></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const when = (t, o) => (sdrbox.when ? sdrbox.when(t, o) : new Date(t * 1000).toLocaleString());
  const pct = (v) => (Number.isFinite(v) ? `${Math.round(v * 100)} %` : "");
  const mhz = (f) => (f / 1e6).toFixed(5);
  let last = 0, state = null, filesAt = 0, freqSet = false;

  async function detail(r) { try { return (await r.json()).detail || r.statusText; } catch { return r.statusText; } }

  function encBadge(text) {
    if (!text) return "";
    const cls = text.startsWith("clear") ? "ok" : text.startsWith("signalling") ? "fail" : "warn";
    return `<span class="dot ${cls}"></span>${esc(text)}`;
  }

  function carrierTable(rows, live) {
    if (!rows.length) return "";
    return `<tr><th>MHz</th><th>Network</th><th>Country</th><th>LA</th><th>Main</th><th>Traffic</th><th>Encryption</th><th>${live ? "Last heard" : "Level"}</th></tr>` +
      rows.map((c) => `<tr><td>${mhz(c.frequency_hz)}</td><td>${esc(c.network || "?")}${c.colour_code != null ? ` <span class="muted small">cc ${c.colour_code}</span>` : ""}</td>
        <td class="small">${esc(c.country || "")}</td><td>${c.location_area ?? ""}</td><td>${c.main_carrier ? "yes" : ""}</td>
        <td>${pct(c.traffic_share)}</td><td class="small">${encBadge(c.encryption)}</td>
        <td class="small">${live ? when(c.last) : Number.isFinite(c.level_db) ? `${c.level_db} dB` : ""}</td></tr>`).join("");
  }

  // The network's own list of cells, so a map of it from one receiver.
  function nearTable(networks) {
    const rows = networks.flatMap((n) => (n.neighbours || []).map((c) => ({...c, by: n.network})));
    if (!rows.length) return "";
    return `<h3>Neighbour cells they announce <span class="muted small">${rows.length}, ${rows.filter((c) => c.heard).length} of them heard here</span></h3>
      <div style="max-height:200px;overflow:auto"><table><tr><th>MHz</th><th>Network</th><th>LA</th><th>Load</th><th>Heard here</th></tr>` +
      rows.map((c) => `<tr><td>${mhz(c.main_carrier_hz)}</td><td>${esc(c.network)}</td><td>${c.location_area ?? "?"}</td>
        <td>${esc(c.load === "unknown" ? "" : c.load)}</td><td>${c.heard ? "yes" : "no"}</td></tr>`).join("") + "</table></div>";
  }

  // A scan result (recording or self-test) in the panel's row shape.
  function scanRows(res) {
    return (res.carriers || []).filter((c) => c.tetra).map((c) => ({
      frequency_hz: c.frequency_hz,
      network: c.network ? `${c.network.mcc}-${c.network.mnc}` : null,
      country: c.network && c.network.country,
      colour_code: c.network && c.network.colour_code,
      location_area: c.cell && c.cell.location_area,
      main_carrier: c.cell && c.cell.is_main_carrier,
      traffic_share: c.traffic_share,
      encryption: c.encryption,
      level_db: c.level_db,
    }));
  }

  function showScan(res, title) {
    const rows = scanRows(res);
    const ppm = Number.isFinite(res.radio_error_ppm) ? ` · radio ${res.radio_error_ppm > 0 ? "+" : ""}${res.radio_error_ppm} ppm` : "";
    $("tt-result").innerHTML = `<h3>${esc(title)} <span class="muted small">${rows.length} TETRA carriers of ${res.candidates} signals${res.capped ? " (strongest only)" : ""}${ppm}</span></h3>` +
      (rows.length ? `<div style="max-height:240px;overflow:auto"><table>${carrierTable(rows, false)}</table></div>` : `<div class="muted small">No TETRA carrier found.</div>`) +
      nearTable((res.networks || []).map((n) => ({...n, network: `${n.mcc}-${n.mnc}`,
        neighbours: (n.neighbours || []).map((c) => ({...c, heard: n.main_carriers.includes(c.main_carrier_hz)}))})));
  }

  // What a running monitor really receives (a radio may cover less than asked), or why it does not.
  function word(r, latest) {
    const w = ["running", "starting", "restarting"].includes(r.state) && (latest || {})[r.station];
    if (!w) return "";
    const at = when(w.time, {seconds: true});
    return w.note ? ` · no scan at ${at}: ${w.note}`
      : ` · hears ${(w.low_hz / 1e6).toFixed(2)}-${(w.high_hz / 1e6).toFixed(2)} MHz, last scan ${at}`;
  }

  function render(res) {
    state = res;
    if (!freqSet) { $("tt-freq").value = (res.default_hz / 1e6) + "M"; freqSet = true; }
    $("tt-notes").innerHTML = [
      "Reads only what TETRA networks broadcast so that terminals can find them: network and cell identity, neighbour cells, load and encryption. Never voice, messages or who is talking.",
      ...res.notes,
    ].map((n) => `<div class="muted">${esc(n)}</div>`).join("");
    const radios = res.receivers.filter((r) => r.device);
    patch($("tt-radio"), radios.length
      ? radios.map((r) => `<option value="${esc(r.device)}" ${r.ok ? "" : "disabled"} title="${esc(r.why || "")}">${esc(r.device)}${r.ok ? "" : " · " + esc(r.why || "")}</option>`).join("")
      : `<option disabled>${esc((res.receivers[0] || {}).why || "no radios configured")}</option>`);
    const live = res.running.filter((r) => ["running", "starting", "restarting"].includes(r.state));
    $("tt-live").innerHTML = res.running.length
      ? res.running.map((r) => `<div><span class="dot ${r.state === "running" ? "ok" : r.state === "failed" ? "fail" : "warn"}"></span>
          ${esc(r.station)} · ${esc(hz(r.freq))} · ${esc(r.state + word(r, res.latest))}</div>`).join("")
      : `<span class="muted">No TETRA monitor running.</span>`;
    $("tt-stop").disabled = !live.length;
    $("tt-cancel").hidden = !res.scanning;
    if (!res.store) {
      $("tt-count").textContent = "";
      $("tt-nets").innerHTML = "";
      $("tt-near").innerHTML = "";
      $("tt-carriers").innerHTML = `<tr><td class="empty">The message store is off (--no-store): live results are not kept.</td></tr>`;
      return;
    }
    $("tt-count").textContent = res.scans ? `${res.scans} scan${res.scans === 1 ? "" : "s"}${res.capped ? ", not all carriers shown" : ""}` : "";
    $("tt-nets").innerHTML = res.networks.length
      ? "<tr><th>Network</th><th>Country</th><th>Carriers</th><th>Location areas</th><th>Security offered</th></tr>" +
        res.networks.map((n) => `<tr><td>${esc(n.network)}</td><td class="small">${esc(n.country || "")}</td><td>${n.carriers}</td>
          <td class="small">${esc(n.location_areas.join(", "))}</td><td class="small">${esc(n.security.join("; ") || (n.air_encryption ? "air encryption" : "no air encryption"))}</td></tr>`).join("")
      : `<tr><td class="empty">No TETRA network heard yet. Start a monitor on a band slice, or scan a recording above.</td></tr>`;
    $("tt-near").innerHTML = nearTable(res.networks);
    $("tt-carriers").innerHTML = carrierTable(res.carriers, true) || `<tr><td class="empty">No carriers in this period.</td></tr>`;
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/tetra?" + new URLSearchParams({hours: $("tt-hours").value}));
    if (r.ok) render(await r.json());
    if (Date.now() - filesAt > 60000) loadFiles();
  }

  async function loadFiles() {
    filesAt = Date.now();
    const r = await api("/api/tetra/files");
    if (!r.ok) return;
    const res = await r.json();
    $("tt-scan").disabled = !res.files.length;
    $("tt-hint").textContent = res.files.length ? "" : "No recordings yet: make a SigMF capture on the Lab page.";
    patch($("tt-file"), res.files.length
      ? res.files.map((f) => `<option value="${esc(f.path)}">${esc(f.path)}</option>`).join("")
      : `<option value="" disabled selected>No SigMF recordings in ${esc(res.data_dir)}</option>`);
  }

  async function run(btn, label, url, json) {
    $("tt-err").textContent = "";
    const done = sdrbox.running ? sdrbox.running(btn, label) : () => {};
    try {
      const r = await api(url, {method: "POST", json});
      if (!r.ok) { $("tt-err").textContent = await detail(r); return null; }
      return await r.json();
    } catch (e) { $("tt-err").textContent = String(e.message || e); return null; }
    finally { done(); }
  }

  $("tt-start").addEventListener("click", async () => {
    await run($("tt-start"), "Starting", "/api/tetra/listen", {device: $("tt-radio").value, freq: $("tt-freq").value.trim()});
    load();
  });
  $("tt-stop").addEventListener("click", async () => {
    $("tt-err").textContent = "";
    const done = sdrbox.running($("tt-stop"), "Stopping");
    try {
      for (const r of (state ? state.running : []).filter((x) => ["running", "starting", "restarting"].includes(x.state))) {
        const res = await api(`/api/stations/${encodeURIComponent(r.station)}/stop`, {method: "POST"});
        if (!res.ok) $("tt-err").textContent = await detail(res);
      }
    } catch (e) {
      if (e.message !== "login required") $("tt-err").textContent = String(e.message || e);
    } finally { done(); }
    await load();
  });
  $("tt-scan").addEventListener("click", async () => {
    if (!$("tt-file").value) { $("tt-err").textContent = "No recording picked."; return; }
    $("tt-cancel").hidden = false;
    const res = await run($("tt-scan"), "Scanning", "/api/tetra/scan", {path: $("tt-file").value});
    $("tt-cancel").hidden = true;
    if (res) showScan(res, `${res.input} · ${mhz(res.centre_hz)} MHz`);
  });
  $("tt-cancel").addEventListener("click", () => api("/api/tetra/cancel", {method: "POST"}).catch(() => {}));
  $("tt-demo").addEventListener("click", async () => {
    const res = await run($("tt-demo"), "Testing", "/api/tetra/demo");
    if (!res) return;
    $("tt-demores").innerHTML = res.ok
      ? `<span class="dot ok"></span> Decoder works: both networks, all three carriers, the neighbour cells, the encrypted carrier and the traffic found.`
      : `<span class="dot fail"></span> Some checks failed: ${esc(Object.entries(res.checks).filter(([, v]) => !v).map(([k]) => k).join(", "))}`;
    showScan(res.scan, "Self-test scene");
  });
  $("tt-hours").addEventListener("change", load);

  sdrbox.panels.push({ render() { if (Date.now() - last > 15000) return load(); } });
})();
