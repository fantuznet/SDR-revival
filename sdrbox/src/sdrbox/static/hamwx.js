// Ham info panel: space weather (NOAA SWPC), the band outlook for the next
// 24 h, sun and grey line, aurora odds, satellite passes, what the box itself
// decoded, and the references an operator keeps at hand.
//
// The server refreshes everything in the background and /api/hamwx answers
// at once with the latest snapshot, so nothing here waits on a slow outside
// service. The page asks again every minute (with a timeout) and shows how
// old each part is; with no network it keeps showing the cached copy.
(() => {
  const {esc, api} = sdrbox;
  const REFRESH_MS = 60000, TIMEOUT_MS = 15000;
  // Every link checked by hand (Dec 2026); docs/ham-info.md lists the same.
  const REFS = [
    ["Band plans and rules", [
      ["IARU Region 1 band plans (HF, VHF and up)", "https://www.iaru-r1.org/on-the-air/band-plans/"],
      ["USKA: band plans and repeater list (Switzerland)", "https://uska.ch/de/funkamateure/repeater-liste-und-bandplaene/"],
      ["OFCOM (BAKOM): amateur radio licence, rules, frequency table", "https://www.bakom.admin.ch/en/amateur-radio"],
      ["Swiss National Frequency Allocation Plan 2026 (PDF)", "https://www.bakom.admin.ch/dam/it/sd-web/Y3GtudExOtP2/Swiss_National_Frequency_Allocation_Plan_2026.pdf"],
      ["OFCOM: notify contest, remote, satellite or special stations", "https://www.egov.swiss/en/amateur-radio/special-frequency-usage"],
      ["CEPT T/R 61-01: operating abroad with the CEPT licence", "https://docdb.cept.org/document/925"],
      ["ITU Radio Regulations (2024 edition)", "https://www.itu.int/pub/R-REG-RR-2024"],
    ]],
    ["Space weather", [
      ["NOAA SWPC radio communications dashboard", "https://www.spaceweather.gov/communities/radio-communications"],
      ["NOAA space weather scales (R, S, G) explained", "https://www.spaceweather.gov/noaa-scales-explanation"],
      ["NOAA aurora 30-minute forecast", "https://www.spaceweather.gov/products/aurora-30-minute-forecast"],
      ["SWPC 3-day forecast (text)", "https://services.swpc.noaa.gov/text/3-day-forecast.txt"],
    ]],
    ["Propagation and spots", [
      ["KC2G: live MUF and foF2 maps from ionosondes", "https://prop.kc2g.com/"],
      ["GIRO: ionosonde data", "https://giro.uml.edu/"],
      ["PSKReporter: who hears whom, live map", "https://pskreporter.info/pskmap.html"],
      ["WSPR.live: every WSPR spot, searchable", "https://wspr.live/"],
    ]],
    ["Satellites", [
      ["AMSAT: amateur satellite status", "https://status.amsat.org/"],
      ["SatNOGS DB: satellites and transmitters", "https://db.satnogs.org/"],
    ]],
  ];

  const box = document.createElement("div");
  box.innerHTML = `<h2 style="margin-top:22px">Ham info <span class="muted small" style="text-transform:none;letter-spacing:0">space weather, bands, sun, passes, statistics</span></h2>
    <div class="card" id="hw-card">
      <style>
        #hw-card .tiles { display:grid; gap:8px; grid-template-columns:repeat(auto-fill,minmax(118px,1fr)); }
        #hw-card .tile { border:1px solid var(--line); border-radius:8px; padding:8px 10px; background:var(--bg); }
        #hw-card .tile b { display:block; font-size:20px; line-height:1.2; }
        #hw-card .tile .k { font-size:11px; color:var(--muted); text-transform:uppercase; letter-spacing:.4px; }
        #hw-card .tile.ok b { color:var(--ok); } #hw-card .tile.warn b { color:var(--warn); } #hw-card .tile.fail b { color:var(--fail); }
        #hw-card h3 { margin:14px 0 6px; font-size:13px; }
        #hw-card .banner { border-radius:8px; padding:6px 10px; margin:8px 0; font-size:13px; }
        #hw-card .banner.warn { background:color-mix(in srgb, var(--warn) 15%, transparent); }
        #hw-card .banner.fail { background:color-mix(in srgb, var(--fail) 18%, transparent); }
        #hw-card .banner.info { background:color-mix(in srgb, var(--accent) 12%, transparent); }
        #hw-card .grid td { padding:0; border:none; height:16px; min-width:12px; }
        #hw-card .grid th { padding:0 4px 0 0; border:none; font-weight:400; white-space:nowrap; }
        #hw-card .cols { display:grid; gap:16px; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); }
        #hw-card details summary { cursor:pointer; }
        #hw-card .age { font-size:11px; color:var(--muted); }
        #hw-card .stale { color:var(--warn); }
      </style>
      <div class="row" style="margin:0 0 6px;align-items:center;flex-wrap:wrap">
        <span class="muted small" id="hw-status" role="status">Loading…</span>
        <span style="flex:1"></span>
        <button id="hw-refresh" class="small" title="Fetch every space weather source now">Refresh now</button>
      </div>
      <div class="err small" id="hw-err" role="alert"></div>
      <div id="hw-body"></div>
      <h3>References</h3>
      <div class="cols small" id="hw-refs"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);

  $("hw-refs").innerHTML = REFS.map(([title, links]) => `<div><b>${esc(title)}</b><ul style="margin:4px 0 0;padding-left:18px">` +
    links.map(([label, url]) => `<li><a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a></li>`).join("") +
    "</ul></div>").join("");

  // -- formatting --------------------------------------------------------
  const num = (v, d = 0) => (v === null || v === undefined || Number.isNaN(+v) ? "—" : (+v).toFixed(d));
  const t = (iso) => (iso ? new Date(iso) : null);
  const local = (iso) => { const d = t(iso); return d ? d.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}) : "—"; };
  const utc = (iso) => { const d = t(iso); return d ? d.toISOString().slice(11, 16) + "Z" : ""; };
  const day = (iso) => { const d = t(iso); return d ? d.toLocaleDateString([], {weekday: "short", day: "numeric"}) : ""; };
  function ago(sec, nowSec) {
    if (!sec) return "never";
    const s = Math.max(0, nowSec - sec);
    if (s < 90) return "just now";
    if (s < 5400) return `${Math.round(s / 60)} min ago`;
    if (s < 172800) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} days ago`;
  }
  function age(src, nowSec, label = "updated") {
    if (!src) return "";
    const stale = !src.fetched || nowSec - src.fetched > 3 * src.refresh_s;
    const err = src.error ? ` · last try failed` : "";
    return `<span class="age ${stale ? "stale" : ""}" title="${esc(src.error || src.url || "")}">${label} ${ago(src.fetched, nowSec)}${err}</span>`;
  }
  const tile = (k, v, cls, sub) => `<div class="tile ${cls || ""}"><span class="k">${esc(k)}</span><b>${v}</b><span class="age">${sub || ""}</span></div>`;
  function scoreColour(s) {
    if (s === null || s === undefined) return "transparent";
    if (s <= 0.05) return "color-mix(in srgb, var(--idle) 25%, transparent)";
    const h = Math.round(10 + 110 * Math.min(1, s));  // red .. green
    return `hsl(${h} 65% 48% / ${0.35 + 0.65 * Math.min(1, s)})`;
  }
  const kpCls = (kp) => (kp === null || kp === undefined ? "" : kp >= 5 ? "fail" : kp >= 4 ? "warn" : "ok");
  const xrCls = (c) => (!c ? "" : c[0] === "X" ? "fail" : c[0] === "M" ? "warn" : "ok");
  const sfiCls = (v) => (v === null || v === undefined ? "" : v >= 120 ? "ok" : v >= 90 ? "" : "warn");
  const scaleCls = (v) => (!v ? "ok" : v >= 3 ? "fail" : "warn");

  function sparkBars(values, title, w = 240, h = 34) {
    if (!values || !values.length) return "";
    const max = Math.max(1, ...values), bw = w / values.length;
    return `<svg width="${w}" height="${h}" role="img" aria-label="${esc(title)}" style="display:block">` + values.map((v, i) =>
      `<rect x="${(i * bw + 0.5).toFixed(1)}" y="${(h - (v / max) * (h - 2)).toFixed(1)}" width="${Math.max(1, bw - 1).toFixed(1)}" height="${((v / max) * (h - 2)).toFixed(1)}" fill="var(--accent)"><title>${v}</title></rect>`).join("") + "</svg>";
  }
  function xraySpark(series) {
    if (!series || series.length < 2) return "";
    const w = 240, h = 40, lo = -8, hi = -3;  // log10 W/m², A .. X
    const y = (f) => h - ((Math.log10(Math.max(f, 1e-9)) - lo) / (hi - lo)) * h;
    const pts = series.map(([, f], i) => `${(i / (series.length - 1) * w).toFixed(1)},${y(f).toFixed(1)}`).join(" ");
    const lines = [["C", -6], ["M", -5], ["X", -4]].map(([c, e]) => `<line x1="0" x2="${w}" y1="${y(10 ** e)}" y2="${y(10 ** e)}" stroke="var(--line)"/><text x="${w - 2}" y="${y(10 ** e) - 2}" font-size="9" text-anchor="end" fill="var(--muted)">${c}</text>`).join("");
    return `<svg width="${w}" height="${h}" role="img" aria-label="X-ray flux, last 6 hours" style="display:block">${lines}<polyline points="${pts}" fill="none" stroke="var(--warn)" stroke-width="1.5"/></svg>`;
  }

  // -- sections ----------------------------------------------------------
  function indices(sw, nowSec) {
    const i = sw.indices, src = sw.sources, xr = i.xray || {}, pr = i.protons || {}, sc = (i.scales || {}).now || {};
    return `<div class="tiles">` +
      tile("Solar flux", num(i.sfi), sfiCls(i.sfi), age(src.f107, nowSec)) +
      tile("Sunspots", num(i.ssn), "", i.ssn_date ? esc(i.ssn_date) : "") +
      tile("Kp", num(i.kp, 1), kpCls(i.kp), esc(i.kp_level || "")) +
      tile("A index", num(i.a_index), i.a_index >= 30 ? "warn" : "", i.a_running !== null && i.a_running !== undefined ? `running ${num(i.a_running)}` : "") +
      tile("X-ray", esc(xr.class || "—"), xrCls(xr.class), xr.peak_class ? `6 h peak ${esc(xr.peak_class)}` : "") +
      tile("Protons ≥10 MeV", pr.pfu !== undefined ? num(pr.pfu, pr.pfu < 10 ? 2 : 0) : "—", pr.S ? "warn" : "ok", pr.pfu !== undefined ? `pfu · S${pr.S}` : "") +
      tile("Radio blackout", "R" + num(sc.R), scaleCls(sc.R), "NOAA scale now") +
      tile("Radiation storm", "S" + num(sc.S), scaleCls(sc.S), "") +
      tile("Geomag. storm", "G" + num(sc.G), scaleCls(sc.G), "") +
      `</div><div style="display:flex;gap:16px;flex-wrap:wrap;margin-top:6px;align-items:end">
        <div><div class="age">X-ray flux, last 6 h (log scale)</div>${xraySpark(xr.series)}</div>
        <div class="small muted">${age(src.kp, nowSec, "Kp")} · ${age(src.xray, nowSec, "X-ray")} · ${age(src.scales, nowSec, "scales")}</div>
      </div>`;
  }

  function warnings(sw) {
    const w = sw.warnings || [];
    if (!w.length) return `<div class="banner info">No space-weather warnings in effect.</div>`;
    return w.map((x) => `<div class="banner ${esc(x.level)}">${esc(x.text)}</div>`).join("");
  }

  function bands(sw) {
    const b = sw.bands;
    if (!b || !b.rows) return "";
    const hrs = b.hours.map((h) => new Date(h));
    const head = `<tr><th></th>${hrs.map((d, k) => `<th class="age" style="text-align:left">${k % 3 === 0 ? String(d.getHours()).padStart(2, "0") : ""}</th>`).join("")}</tr>`;
    const sun = `<tr><th class="age">sun</th>${(b.sun || []).map((e) => `<td title="Sun ${e}°" style="background:${e > 6 ? "#f5d76e" : e > -6 ? "#c58b4e" : "#2b3a55"}"></td>`).join("")}</tr>`;
    const rows = b.rows.map((r) => {
      const now = (b.now || {})[r.band] || {};
      return `<tr><th class="small" title="${esc((now.why || []).join("; "))}">${esc(r.band)}</th>${r.scores.map((s, k) =>
        `<td title="${esc(r.band)} ${hrs[k].toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"})}: ${s === null ? "?" : s.toFixed(2)}" style="background:${scoreColour(s)}"></td>`).join("")}</tr>`;
    }).join("");
    const muf = (b.muf || []).map((m) => `${m.km} km <b>${m.muf_mhz}</b> MHz (LUF ${m.luf_mhz})`).join(" · ");
    const seen = new Set();
    const best = (b.best || []).filter((x) => !seen.has(x.band) && seen.add(x.band)).slice(0, 6).map((x) => `<li><b>${esc(x.band)}</b> ${local(x.from)}–${local(x.to)} ${esc((x.modes || []).join(", "))} <span class="muted">${esc((x.why || [])[0] || "")}</span></li>`).join("");
    const iono = (sw.ionosonde || [])[0];
    return `<h3>Band outlook, next 24 h <span class="age">(local hours; green = open, from the planning model)</span></h3>
      <div style="overflow:auto"><table class="grid" style="width:auto;border-collapse:separate;border-spacing:1px">${head}${sun}${rows}</table></div>
      <div class="small" style="margin-top:6px">MUF now: ${muf} · foF2 <b>${num(b.fof2_mhz, 1)}</b> MHz (${esc(b.fof2_source)})${iono ? ` · nearest ionosonde ${esc(iono.station)} ${iono.distance_km} km: foF2 ${iono.fof2} MHz, MUF(3000) ${num(iono.mufd, 1)} MHz at ${utc(iono.t)}` : ""}</div>
      ${best ? `<div class="small" style="margin-top:4px">Best openings:<ul style="margin:2px 0;padding-left:18px">${best}</ul></div>` : ""}`;
  }

  function sun(sw, hasLoc) {
    const s = sw.sun, a = sw.aurora;
    if (!s) return "";
    const ev = (s.next || []).map((e) => `<li>${esc(e.event)} ${local(e.time)} <span class="muted">${utc(e.time)}</span> ${day(e.time)}</li>`).join("");
    const grey = (s.grey_line || []).map((g) => `<li>${esc(g.kind)} ${local(g.from)}–${local(g.to)} <span class="muted">${utc(g.from)}–${utc(g.to)}</span></li>`).join("");
    return `<div class="cols">
      <div><h3>Sun ${hasLoc ? "" : `<span class="age stale">(example point: set location:)</span>`}</h3>
        <div class="small">Now ${num(s.elevation, 1)}° (${esc(s.state)}) · noon ${local(s.solar_noon)} at ${num(s.noon_elevation, 0)}° · day ${num(s.day_length_h, 1)} h</div>
        <ul class="small" style="margin:4px 0;padding-left:18px">${ev}</ul></div>
      <div><h3>Grey line <span class="age">(sun between −6° and +6°)</span></h3>
        <ul class="small" style="margin:4px 0;padding-left:18px">${grey || "<li class='muted'>none in the next 36 h</li>"}</ul></div>
      <div><h3>Aurora</h3>
        <div class="small">Geomagnetic latitude ${num(a.geomagnetic_lat, 1)}° · radio aurora from Kp ≈ ${num(a.kp_radio, 1)} · visible from Kp ≈ ${a.beyond_scale ? "9+ (extreme storms only)" : num(a.kp_visible, 1)}</div>
        <div class="small">Now: <b>${esc(a.now)}</b><br>Next 3 days: <b>${esc(a.next_3_days)}</b></div>
        <div class="age">Rule of thumb from the Kp map lines; check the NOAA aurora forecast.</div></div>
    </div>`;
  }

  function forecast(sw, nowSec) {
    const f = sw.forecast || {}, sc = (sw.indices.scales || {}).days || [];
    if (!f.days || !f.days.length) return "";
    const g = (kp) => (kp >= 5 ? ` (G${Math.min(5, Math.floor(kp) - 4)})` : "");
    const row = (label, vals, fmt) => `<tr><td class="small muted">${label}</td>${f.days.map((_, i) => `<td>${vals && vals[i] !== undefined ? fmt(vals[i]) : "—"}</td>`).join("")}</tr>`;
    const slots = (f.kp || []).map((r) => `<tr><td class="small muted">${esc(r.slot)}</td>${r.values.map((v) => `<td class="${kpCls(v)}" style="color:var(--${kpCls(v) || "text"})">${v.toFixed(2)}</td>`).join("")}</tr>`).join("");
    const alerts = (sw.alerts || []).map((a) => `<details><summary class="small"><span class="tag">${esc(a.kind)}</span> ${esc(a.title)}${a.scale ? ` <b>${esc(a.scale)}</b>` : ""} <span class="muted">${local(a.issued)} ${day(a.issued)}</span></summary><pre class="small" style="white-space:pre-wrap;margin:4px 0">${esc(a.text)}</pre></details>`).join("");
    const flares = (sw.flares || {}).events || [];
    return `<div class="cols">
      <div><h3>NOAA 3-day forecast <span class="age">issued ${local(f.issued)} ${day(f.issued)} · ${age(sw.sources.forecast, nowSec)}</span></h3>
        <table class="small"><tr><th></th>${f.days.map((d) => `<th>${esc(d)}</th>`).join("")}</tr>
          ${row("Kp max", f.kp_max, (v) => `<b style="color:var(--${kpCls(v) || "text"})">${v.toFixed(2)}${g(v)}</b>`)}
          ${row("R1–R2", f.r12_pct, (v) => v + " %")}${row("R3+", f.r3_pct, (v) => v + " %")}${row("S1+", f.s1_pct, (v) => v + " %")}
          ${sc.length ? `<tr><td class="small muted">G (scales)</td>${f.days.map((_, i) => `<td>${sc[i] && sc[i].G !== null ? "G" + sc[i].G : "—"}</td>`).join("")}</tr>` : ""}
        </table>
        <details style="margin-top:4px"><summary class="small">Kp per 3 hours (UTC)</summary><table class="small">${slots}</table></details>
        ${(f.rationale || []).map((r) => `<div class="age">${esc(r)}</div>`).join("")}</div>
      <div><h3>Alerts, last 72 h <span class="age">${age(sw.sources.alerts, nowSec)}</span></h3>${alerts || "<div class='small muted'>None.</div>"}
        <h3>Flares ≥ C1, last 7 days <span class="age">${(sw.flares || {}).count_24h ?? 0} in 24 h · biggest ${esc((sw.flares || {}).biggest_7d || "—")}</span></h3>
        <table class="small">${flares.slice(0, 8).map((e) => `<tr><td><b style="color:var(--${xrCls(e.class) || "text"})">${esc(e.class)}</b></td><td>${local(e.peak)} ${day(e.peak)}</td><td class="muted">${e.ongoing ? "ongoing" : esc(utc(e.peak))}</td></tr>`).join("") || "<tr><td class='muted'>None.</td></tr>"}</table></div>
    </div>`;
  }

  function passes(res) {
    const p = res.passes || [];
    const rows = p.slice(0, 8).map((x) => `<tr><td>${esc(x.satellite)}</td><td>${local(x.aos)} ${day(x.aos)}</td><td>${num(x.max_elevation, 0)}°</td><td>${num(x.minutes, 0)} min</td></tr>`).join("");
    return `<h3>Satellite passes, next 24 h</h3>
      ${rows ? `<table class="small"><tr><th>Satellite</th><th>Rises</th><th>Max</th><th>Length</th></tr>${rows}</table>` : `<div class="small muted">${esc(res.passes_note || "No passes above the minimum elevation.")}</div>`}
      ${rows && res.passes_note ? `<div class="age">${esc(res.passes_note)}</div>` : ""}`;
  }

  function stats(res) {
    const s = res.stats, r = res.radio || {};
    let html = `<h3>This box, last 24 h <span class="age">${ago(res.stats_at, res.now)}</span></h3>`;
    if (!s) return html + `<div class="small muted">No message store.</div>`;
    if (s.error) return html + `<div class="small err">${esc(s.error)}</div>`;
    const kinds = Object.entries(s.kinds).sort((a, b) => b[1].reduce((x, y) => x + y, 0) - a[1].reduce((x, y) => x + y, 0));
    html += `<div class="small">${s.total_24h} decodes${s.busiest_hour ? ` · busiest hour ${new Date(s.busiest_hour * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"})}` : ""}</div>`;
    const spark = (v, label) => `<tr><td><b>${esc(label)}</b></td><td>${v.reduce((x, y) => x + y, 0)}</td><td>${sparkBars(v, label + " per hour", 200, 22)}</td></tr>`;
    let rows = kinds.map(([k, v]) => spark(v, k)).join("");
    if (s.aircraft_per_hour.some((x) => x)) rows += spark(s.aircraft_per_hour, "aircraft (distinct)");
    html += `<table class="small" style="width:auto"><tr><th>Kind</th><th>24 h</th><th>per hour</th></tr>${rows}</table>`;
    if (s.bands.length) html += `<table class="small" style="margin-top:6px"><tr><th>Band</th><th>Decodes</th><th>Kinds</th><th>Stations</th></tr>${s.bands.map((b) => `<tr><td>${esc(b.band)}</td><td>${b.count}</td><td>${esc(b.kinds.join(", "))}</td><td class="muted">${esc(b.stations.join(", "))}</td></tr>`).join("")}</table>`;
    if (r.wspr) html += `<div class="small" style="margin-top:6px"><b>WSPR</b> ${r.wspr.spots_24h} spots in 24 h: ${Object.entries(r.wspr.bands).map(([b, v]) => `${esc(b)} ${v.spots} (${v.stations} stations)`).join(", ") || "none"}</div>`;
    if (r.aprs) html += `<div class="small"><b>APRS</b> ${r.aprs.stations} stations, ${r.aprs.packets} packets in the log</div>`;
    if (r.error) html += `<div class="small err">${esc(r.error)}</div>`;
    return html;
  }

  // -- load and render ---------------------------------------------------
  let last = 0, inflight = false, data = null;
  function draw() {
    const res = data;
    if (!res) return;
    const sw = res.spacewx, nowSec = res.now;
    const fails = sw ? Object.values(sw.sources).filter((s) => s.error).length : 0;
    $("hw-status").textContent = !sw
      ? (res.busy ? "Fetching space weather for the first time…" : "No space weather yet.")
      : `Space weather ${ago(res.spacewx_at, nowSec)}${res.busy ? " · refreshing…" : ""}${fails ? ` · ${fails} source${fails > 1 ? "s" : ""} not reachable, showing the cached copy` : ""}${res.offline ? " · offline mode" : ""}`;
    $("hw-err").textContent = res.spacewx_error ? "sdrdsp: " + res.spacewx_error : "";
    const body = sw
      ? warnings(sw) + indices(sw, nowSec) + bands(sw) + sun(sw, res.has_location) + forecast(sw, nowSec) +
        `<div class="cols"><div>${passes(res)}</div><div>${stats(res)}</div></div>`
      : `<div class="cols"><div>${passes(res)}</div><div>${stats(res)}</div></div>`;
    sdrbox.patch($("hw-body"), body);
  }

  async function load() {
    if (inflight) return;
    inflight = true; last = Date.now();
    try {
      const opts = window.AbortSignal && AbortSignal.timeout ? {signal: AbortSignal.timeout(TIMEOUT_MS)} : {};
      const r = await api("/api/hamwx", opts);
      if (!r.ok) { $("hw-err").textContent = `Ham info: ${r.status} ${r.statusText}`; return; }
      data = await r.json();
      draw();
    } catch (e) {
      $("hw-err").textContent = e && e.name === "TimeoutError" ? "Ham info: sdrbox did not answer in time; trying again in a minute." : "";
    } finally { inflight = false; }
  }

  $("hw-refresh").addEventListener("click", async () => {
    const btn = $("hw-refresh");
    btn.disabled = true;
    try {
      const r = await api("/api/hamwx/refresh", {method: "POST"});
      if (!r.ok) { $("hw-err").textContent = (await r.json().catch(() => ({}))).detail || r.statusText; return; }
      $("hw-status").textContent = "Fetching every source now…";
      setTimeout(load, 8000); setTimeout(load, 25000);
    } finally { setTimeout(() => { btn.disabled = false; }, 5000); }
  });

  sdrbox.panels.push({
    render() {
      // Sooner while the first fetch runs or nothing is there yet.
      const every = !data || !data.spacewx || data.busy ? 10000 : REFRESH_MS;
      if (Date.now() - last > every) load();
    },
  });
})();
