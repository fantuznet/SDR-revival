// Ham info panel: space weather (NOAA SWPC), the band outlook for the next
// 24 h, sun and grey line, aurora odds, the local magnetic field (model,
// nearest observatory, Hp30, Dst, solar wind), the local weather with its
// radio hints, satellite passes, what the box itself decoded, and the
// references an operator keeps at hand. The station position can be changed
// here (no --allow-edit needed), followed by a restart of the whole suite.
//
// The server refreshes everything in the background and /api/hamwx answers
// at once with the latest snapshot, so nothing here waits on a slow outside
// service. The page asks again every minute (with a timeout) and shows how
// old each part is; with no network it keeps showing the cached copy.
(() => {
  const {esc, api, units} = sdrbox;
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
    // National lists that state no licence for reuse: linked, never copied.
    ["Repeaters and beacons by country", [
      ["Austria: ÖVSV repeater database (CC BY 4.0)", "https://repeater.oevsv.at/"],
      ["France: REF list of repeaters and beacons", "https://www.r-e-f.org/index.php?option=com_content&view=article&id=1279&Itemid=492"],
      ["Germany: DARC regional lists, with CHIRP and CSV export", "https://relaislisten.darc.de/"],
      ["Great Britain: RSGB ETCC repeater list", "https://www.ukrepeater.net/"],
      ["Italy: ARI interactive repeater map", "https://www.ari.it/buono-a-sapersi/4427-mappa-interattiva-dei-ripetitori-radioamatoriali.html"],
      ["Spain: URE repeaters and beacons", "https://www.ure.es/repetidores/"],
      ["Switzerland: USKA repeater list", "https://uska.ch/de/funkamateure/repeater-liste-und-bandplaene/"],
      ["Americas and worldwide: RepeaterBook", "https://www.repeaterbook.com/"],
      ["IARU Region 1: coordinated VHF and microwave beacons", "https://github.com/IARU-R1-C5/beacons"],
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
      ["NCDXF and IARU HF beacon schedule", "https://www.ncdxf.org/beacon/"],
      ["WSPR.live: every WSPR spot, searchable", "https://wspr.live/"],
    ]],
    ["Magnetic field and weather", [
      ["NOAA SWPC real-time solar wind", "https://www.spaceweather.gov/products/solar-wind"],
      ["GFZ Potsdam: Hp30 and Hp60 indices", "https://kp.gfz.de/en/hp30-hp60"],
      ["INTERMAGNET data portal (magnetic observatories)", "https://intermagnet.org/data_download.html#intermagnet-data-portal"],
      ["NOAA NCEI: World Magnetic Model", "https://www.ncei.noaa.gov/products/world-magnetic-model"],
      ["Open-Meteo: weather forecast data", "https://open-meteo.com/"],
    ]],
    ["Satellites", [
      ["AMSAT: amateur satellite status", "https://status.amsat.org/"],
      ["SatNOGS DB: satellites and transmitters", "https://db.satnogs.org/"],
    ]],
  ];

  const box = document.createElement("div");
  box.innerHTML = `<h2>Ham info <span class="sub">space weather, bands, sun, passes, statistics</span></h2>
    <div class="card" id="hw-card">
      <style>
        #hw-card { overflow-wrap:anywhere; }
        #hw-card .tiles { display:grid; gap:8px; grid-template-columns:repeat(auto-fill,minmax(118px,1fr)); }
        #hw-card .tile { border:1px solid var(--line); border-radius:8px; padding:8px 10px; background:var(--bg); }
        #hw-card .tile b { display:block; font-size:20px; line-height:1.2; }
        #hw-card .tile .k { font-size:11px; color:var(--muted); text-transform:uppercase; letter-spacing:.4px; }
        #hw-card .tile.ok b { color:var(--ok); } #hw-card .tile.warn b { color:var(--warn); } #hw-card .tile.fail b { color:var(--fail); }
        #hw-card .banner { border-radius:8px; padding:6px 10px; margin:8px 0; font-size:13px; }
        #hw-card .banner.warn { background:color-mix(in srgb, var(--warn) 15%, transparent); }
        #hw-card .banner.fail { background:color-mix(in srgb, var(--fail) 18%, transparent); }
        #hw-card .banner.info { background:color-mix(in srgb, var(--accent) 12%, transparent); }
        #hw-card .grid td { padding:0; border:none; height:16px; min-width:12px; }
        #hw-card .grid th { padding:0 4px 0 0; border:none; font-weight:400; white-space:nowrap; }
        #hw-card .hw-list { max-height:18rem; overflow:auto; margin:6px 0; }
        #hw-card .hw-list th { position:sticky; top:0; background:var(--bg); }
        #hw-card .hw-list td { overflow-wrap:anywhere; }
        #hw-card .hw-list td a { white-space:nowrap; }
        #hw-sites table { min-width:38rem; }  /* on a phone the list scrolls sideways */
        #hw-local, #hw-beacons { padding:8px 10px; margin-bottom:8px; border-radius:8px; background:var(--bg); }
        #hw-local summary, #hw-beacons > summary { font-weight:600; }
        #hw-card .cols > div { min-width:0; }
        #hw-card .cols { display:grid; gap:16px; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); }
        #hw-card details summary { cursor:pointer; }
        #hw-card .age { font-size:11px; color:var(--muted); }
        #hw-card .stale { color:var(--warn); }
        #hw-where { border:1px solid var(--line); border-radius:8px; padding:6px 10px; margin:0 0 8px; }
        #hw-where input { width:8.5em; }
        #hw-where details summary { cursor:pointer; }
      </style>
      <div class="row" style="margin:0 0 6px;align-items:center;flex-wrap:wrap">
        <span class="muted small" id="hw-status" role="status">Loading…</span>
        <span style="flex:1"></span>
        <button id="hw-refresh" class="small" title="Fetch space weather now">Refresh now</button>
      </div>
      <div class="err small" id="hw-err" role="alert"></div>
      <div id="hw-where" class="small">
        <div class="row" style="margin:0;align-items:center;flex-wrap:wrap;gap:8px">
          <span>Station position: <b id="hw-pos">…</b> <span class="muted" id="hw-pos-src"></span></span>
          <span style="flex:1"></span>
          <button id="hw-restart" class="small" hidden title="Restart sdrbox, OpenWebRX+ and the ADS-B map so every part uses the new position">Restart SDR box suite</button>
        </div>
        <details id="hw-move"><summary>Change position…</summary>
          <form id="hw-form" class="row" style="margin:6px 0 2px;align-items:end;flex-wrap:wrap;gap:8px" autocomplete="off">
            <label>Latitude<br><input id="hw-lat" inputmode="decimal" placeholder="46.5"></label>
            <label>Longitude<br><input id="hw-lon" inputmode="decimal" placeholder="7.0"></label>
            <label>or locator<br><input id="hw-loc" placeholder="JN36" maxlength="10"></label>
            <label>Height (m)<br><input id="hw-alt" inputmode="decimal" placeholder="optional" style="width:6em"></label>
            <button type="button" id="hw-gps" class="small">This browser's position</button>
            <button type="submit" id="hw-save">Save</button>
            <button type="button" id="hw-forget" class="small" hidden title="Delete the position set here; the stations file's location: counts again">Use the stations file</button>
          </form>
          <div class="age">Saved by sdrbox in its own file (no restart option needed); it wins over <code>location:</code> in the stations file. The panels follow at once; running decoders, OpenWebRX+ and the ADS-B map after <b>Restart SDR box suite</b>.</div>
        </details>
        <div id="hw-country" class="age"></div>
        <div id="hw-where-msg" role="status"></div>
      </div>
      <details id="hw-local">
        <summary>Nearby repeaters <span class="muted small" id="hw-count"></span></summary>
        <div class="row small" style="margin:8px 0;gap:10px;flex-wrap:wrap">
          <input id="hw-filter" type="search" maxlength="64" placeholder="Call, MHz, mode or tone" aria-label="Filter repeaters">
          <a id="hw-directory" href="/spectrum#rm-ham">Manage directory in RF Map</a>
          <a id="hw-csv" href="/api/hamwx/repeaters.csv" download hidden
            title="CHIRP's CSV format, also for a spreadsheet or a scanner's software">Scan list (CHIRP CSV)</a>
          <span id="hw-local-note" role="status"></span>
        </div>
        <div class="hw-list" id="hw-sites"></div>
        <div class="small muted">Select an output to map its frequency around the box.
          <a href="https://hearham.com/repeaters" target="_blank" rel="noopener noreferrer">HearHam</a>
          positions are approximate. Austrian entries marked ÖVSV:
          <a href="https://repeater.oevsv.at/" target="_blank" rel="noopener noreferrer">ÖVSV repeater database</a>, CC BY 4.0. Others from areas fetched in RF Map:
          <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">© OpenStreetMap contributors</a>.
          Check shift and tone with the operator before you transmit. Callsign matches can be on any band.
          A survey measures the noise floor across 1 MHz. Neither confirms repeater activity.</div>
      </details>
      <details id="hw-beacons">
        <summary>Beacons <span class="muted small" id="hw-beacon-count"></span></summary>
        <h3>HF, sending now</h3>
        <div class="hw-list" id="hw-hf"></div>
        <details class="small"><summary>All 18 HF beacons</summary><div class="hw-list" id="hw-hf-all"></div></details>
        <div class="small muted">The <a href="https://www.ncdxf.org/beacon/" target="_blank" rel="noopener noreferrer">NCDXF/IARU beacons</a>
          send in turn, ten seconds each, by the clock: this is computed from the box's time, nothing is received here.
          Hearing one at its moment says the band is open that way.</div>
        <h3>VHF and up, within ${units.dist(500)}</h3>
        <div class="hw-list" id="hw-vhf"></div>
      </details>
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
  const far = (km, d = 0) => (km === null || km === undefined || Number.isNaN(+km) ? "—" : units.dist(+km, d));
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
  const host = (url) => { try { return ` (${new URL(url).hostname})`; } catch { return ""; } };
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
    const lines = [["C", -6, "1 µW/m²"], ["M", -5, "10 µW/m²"], ["X", -4, "100 µW/m²"]].map(([c, e, flux]) => `<line x1="0" x2="${w}" y1="${y(10 ** e)}" y2="${y(10 ** e)}" stroke="var(--line)"/><text x="${w - 2}" y="${y(10 ** e) - 2}" font-size="9" text-anchor="end" fill="var(--muted)">${c} ${flux}</text>`).join("");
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
      return `<tr><th class="small" title="${esc(units.words([r.edges, ...(now.why || [])].filter(Boolean).join("; ")))}">${esc(r.band)}</th>${r.scores.map((s, k) =>
        `<td title="${esc(r.band)} ${hrs[k].toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"})}: ${s === null ? "?" : s.toFixed(2)}" style="background:${scoreColour(s)}"></td>`).join("")}</tr>`;
    }).join("");
    const muf = (b.muf || []).map((m) => `${far(m.km)} <b>${m.muf_mhz}</b> MHz (LUF ${m.luf_mhz})`).join(" · ");
    const seen = new Set();
    const best = (b.best || []).filter((x) => !seen.has(x.band) && seen.add(x.band)).slice(0, 6).map((x) => `<li><b>${esc(x.band)}</b> ${local(x.from)}–${local(x.to)} ${esc((x.modes || []).join(", "))} <span class="muted">${esc(units.words((x.why || [])[0] || ""))}</span></li>`).join("");
    const iono = (sw.ionosonde || [])[0];
    return `<h3>Band outlook, next 24 h <span class="age">(local hours; the stronger, the more open; from the planning model)</span></h3>
      <div style="overflow:auto"><table class="grid" style="width:auto;border-collapse:separate;border-spacing:1px">${head}${sun}${rows}</table></div>
      ${b.rules ? `<div class="small muted" style="margin-top:4px">Amateur bands of ${esc(b.rules)}, ${esc(b.classes || "all licence classes")}. ${esc(units.words((b.notes || []).join(" ")))}</div>` : ""}
      <div class="small" style="margin-top:6px">MUF now: ${muf} · foF2 <b>${num(b.fof2_mhz, 1)}</b> MHz (${esc(b.fof2_source)})${iono ? ` · nearest ionosonde ${esc(iono.station)} ${far(iono.distance_km)}: foF2 ${iono.fof2} MHz, MUF(3000) ${num(iono.mufd, 1)} MHz at ${utc(iono.t)}` : ""}</div>
      ${best ? `<div class="small" style="margin-top:4px">Best openings:<ul style="margin:2px 0;padding-left:18px">${best}</ul></div>` : ""}`;
  }

  function sun(sw, hasLoc) {
    const s = sw.sun, a = sw.aurora;
    if (!s) return "";
    const ev = (s.next || []).map((e) => `<li>${esc(e.event)} ${local(e.time)} <span class="muted">${utc(e.time)}</span> ${day(e.time)}</li>`).join("");
    const grey = (s.grey_line || []).map((g) => `<li>${esc(g.kind)} ${local(g.from)}–${local(g.to)} <span class="muted">${utc(g.from)}–${utc(g.to)}</span> ${day(g.from)}</li>`).join("");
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

  // Directory and reception data stay on the box. Only pass a frequency
  // to the map, never a callsign, transmitter position or capture command.
  const spectrum = window.SDRBOX_REPLAY ? "spectrum.html" : "/spectrum";
  $("hw-directory").href = spectrum + "#rm-ham";
  const SOURCES = {hearham: "HearHam", oevsv: "ÖVSV", osm: "OpenStreetMap"};
  const mapLink = (hz) => hz > 6e9 ? `${hz / 1e6} MHz`
    : `<a href="${spectrum}?rx_hz=${hz}#p-rf-map" title="View frequency in RF Map">${hz / 1e6} MHz</a>`;
  const toneName = (t) => t === "1750" ? "1750 Hz burst"
    : t[0] === "D" ? `DCS ${t.slice(1, 4)}${t.endsWith("I") ? " inverted" : ""}` : t + " Hz";
  // What to set to talk through it, and the tone it sends itself.
  function access(s) {
    const shift = s.shift ? `<span title="Input ${s.input / 1e6} MHz">${s.shift > 0 ? "+" : "−"}${Math.abs(s.shift) / 1e6} MHz</span>` : "";
    const set = [s.tone ? toneName(s.tone) : "", s.cc === undefined ? "" : "CC" + s.cc].filter(Boolean).join(" · ");
    const own = s.tone_out && s.tone_out !== s.tone ? `<span class="muted">sends ${esc(toneName(s.tone_out))}</span>` : "";
    return [shift, esc(set), own].filter(Boolean).join("<br>") || "—";
  }
  function localSites(res) {
    const local = res?.nearby, sites = local?.sites || [];
    const filter = $("hw-filter").value.trim().toLowerCase();
    const rows = sites.filter(s => [s.name, s.freq / 1e6, s.mode, s.tone].join(" ").toLowerCase().includes(filter));
    $("hw-count").textContent = local ? "· " + sites.length + (sites.length < local.total ? " of " + local.total : "") + ` within ${units.dist(100)}` : "";
    $("hw-local-note").textContent = units.words(local?.note || "") || (local ? "" : "Checking the station directory…");
    $("hw-filter").hidden = !sites.length;
    $("hw-csv").hidden = !sites.length || !!window.SDRBOX_REPLAY;
    const table = rows.map(s => {
      const output = Number(s.freq);
      const reading = s.survey ? num(s.survey.floor_db, 1) + " dBFS · " + ago(s.survey.time, res.now) : "—";
      return `<tr><td><b>${esc(s.name)}</b><br><span class="muted">${SOURCES[s.source] || "CSV"}</span></td>
        <td>${mapLink(output)}</td><td>${access(s)}</td>
        <td>${esc(s.mode || "—")}</td><td>${far(s.km, 1)} · ${num(s.bearing)}°</td>
        <td>${esc(s.heard.join(", ") || "—")}</td><td>${reading}</td></tr>`;
    }).join("");
    sdrbox.patch($("hw-sites"), table
      ? `<table class="small"><tr><th>Call / site</th><th>Output</th><th title="From the listing: input shift, access tone or DMR colour code">Shift · tone</th><th>Mode</th><th>Range · true bearing</th>
        <th>Call in logs · 24 h</th><th>Latest local survey</th></tr>${table}</table>`
      : sites.length ? "No matching repeaters. Try a different filter." : "");
  }
  $("hw-filter").addEventListener("input", () => localSites(data));

  // The box's clock, not this device's, says which beacon sends.
  let dataAt = 0, beaconTimer = null;
  const way = (b) => b.km === undefined ? "—" : `${far(b.km)} · ${b.bearing}°`;
  function hfBeacons() {
    const b = data?.beacons;
    if (!b) return sdrbox.patch($("hw-hf"), data ? `<div class="small muted">Install sdrdsp for the beacon schedule.</div>` : "");
    const now = data.now + (performance.now() - dataAt) / 1000, n = b.beacons.length;
    const slot = Math.floor(now / b.slot_s), left = Math.ceil(b.slot_s - now % b.slot_s);
    const off = (x) => x.off ? ` <span class="muted" title="NCDXF status page, ${esc(b.status_date)}">reported off the air</span>` : "";
    const rows = b.bands.map((hz, band) => {
      const i = ((slot - band) % n + n) % n, on = b.beacons[i];
      return `<tr><td>${(hz / 1e6).toFixed(3)} MHz</td><td><b>${esc(on.call)}</b>${off(on)}<br><span class="muted">${esc(on.place)}</span></td>
        <td>${way(on)}</td><td>${left} s, then ${esc(b.beacons[(i + 1) % n].call)}</td></tr>`;
    }).join("");
    sdrbox.patch($("hw-hf"), `<table class="small"><tr><th>Band</th><th>Beacon</th><th>Range · true bearing</th><th>Time left</th></tr>${rows}</table>`);
    sdrbox.patch($("hw-hf-all"), `<table class="small"><tr><th>14.1 MHz at</th><th>Beacon</th><th>Range · true bearing</th></tr>${b.beacons.map((x, i) =>
      `<tr><td>${Math.floor(i * b.slot_s / 60)}:${String(i * b.slot_s % 60).padStart(2, "0")}</td><td><b>${esc(x.call)}</b> ${esc(x.place)}${off(x)}</td><td>${way(x)}</td></tr>`).join("")}</table>`);
  }
  function beacons(res) {
    const list = res.nearby?.beacons || [], total = res.nearby?.beacon_total || 0;
    $("hw-beacon-count").textContent = res.nearby ? `· HF schedule, ${list.length}${list.length < total ? " of " + total : ""} on VHF and up` : "";
    sdrbox.patch($("hw-vhf"), list.length
      ? `<table class="small"><tr><th>Beacon</th><th>Frequency</th><th>Mode</th><th>Range · true bearing</th></tr>${list.map(s =>
        `<tr><td><b>${esc(s.name)}</b><br><span class="muted">${SOURCES[s.source] || "CSV"}</span></td><td>${mapLink(Number(s.freq))}</td>
        <td>${esc(s.mode || "—")}</td><td>${far(s.km)} · ${num(s.bearing)}°</td></tr>`).join("")}</table>`
      : `<div class="small muted">None listed. Only Austria's list has beacons under an open licence. For others import a CSV with <code>kind</code> set to <code>beacon</code>.</div>`);
    hfBeacons();
  }
  $("hw-beacons").addEventListener("toggle", () => {
    clearInterval(beaconTimer);
    if (!$("hw-beacons").open) return;
    hfBeacons();
    beaconTimer = setInterval(() => { if (!document.hidden) hfBeacons(); }, 1000);
  });

  let lookingUp = false, catalogue = null;
  function passes(res) {
    const p = res.passes || [];
    const rows = p.map(x => `<tr><td>${esc(x.satellite)}</td><td>${local(x.aos)} ${day(x.aos)}</td><td>${num(x.max_elevation, 0)}°</td><td>${num(x.minutes, 0)} min</td></tr>`).join("");
    const satellites = new Map(p.filter(x => Number.isSafeInteger(x.norad)).map(x => [x.norad, x.satellite]));
    if (!satellites.has(catalogue?.norad) || !res.can_lookup_downlinks) catalogue = null;
    const controls = res.can_lookup_downlinks && !window.SDRBOX_REPLAY && satellites.size
      ? `<div class="small muted">Look up downlinks by NORAD number. SatNOGS DB sees the number and the box’s network address.</div>
        <div class="row" style="flex-wrap:wrap;gap:6px;margin:6px 0">
        ${[...satellites].map(([id, name]) => `<button class="small" data-downlinks="${id}" ${lookingUp ? "disabled" : ""}>Downlinks · ${esc(name)}</button>`).join("")}</div>` : "";
    const result = catalogue?.downlinks?.map(d => `<tr>
      <td>${d.freq / 1e6}${d.high ? "–" + d.high / 1e6 : ""} MHz</td>
      <td>${esc(d.mode || "—")}</td><td>${esc(d.description)}</td></tr>`).join("");
    const channels = catalogue
      ? `<b>${esc(satellites.get(catalogue.norad))} · NORAD ${catalogue.norad}</b> · ${esc(catalogue.note)}
        ${result ? `<div class="hw-list"><table class="small"><tr><th>Downlink</th><th>Mode</th><th>Description</th></tr>${result}</table></div>` : ""}
        ${catalogue.fetched ? `<div class="age">Filtered catalogue from <a href="https://db.satnogs.org/about/" target="_blank" rel="noopener noreferrer">SatNOGS DB</a>
        (<a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noopener noreferrer">CC BY-SA 4.0</a>) · fetched ${ago(catalogue.fetched, res.now)}</div>` : ""}` : "";
    return `<h3>Satellite passes, next 24 h</h3>
      ${rows ? `<div class="hw-list"><table class="small"><tr><th>Satellite</th><th>Rises</th><th>Max</th><th>Length</th></tr>${rows}</table></div>` : `<div class="small muted">${esc(res.passes_note || "No passes above the minimum elevation.")}</div>`}
      ${rows && res.passes_note ? `<div class="age">${esc(res.passes_note)}</div>` : ""}
      ${controls}<div class="small" id="hw-downlinks" role="status">${lookingUp ? "Looking up downlinks…" : channels}</div>`;
  }

  $("hw-body").addEventListener("click", async (event) => {
    const norad = Number(event.target.closest("button[data-downlinks]")?.dataset.downlinks);
    if (lookingUp || !data?.can_lookup_downlinks || !data.passes.some(p => p.norad === norad)) return;
    lookingUp = true;
    draw();
    try {
      const signal = window.AbortSignal?.timeout?.(TIMEOUT_MS);
      const r = await api("/api/hamwx/downlinks/" + norad, {method:"POST", signal});
      const reply = await r.json();
      if (!r.ok || reply.norad !== norad) throw new Error(reply.detail || "Downlinks unavailable.");
      catalogue = reply;
    } catch (e) {
      catalogue = {norad, note: e.message || "SatNOGS lookup failed. Try again later."};
    } finally {
      lookingUp = false;
      draw();
    }
  });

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

  function line(points, title, {w = 240, h = 40, lo = null, hi = null, zero = false, colour = "var(--accent)"} = {}) {
    const vals = points.map((p) => p[1]).filter((v) => v !== null && v !== undefined);
    if (vals.length < 2) return "";
    let a = lo ?? Math.min(...vals), b = hi ?? Math.max(...vals);
    if (zero) { a = Math.min(a, 0); b = Math.max(b, 0); }
    if (b - a < 1e-9) { a -= 1; b += 1; }
    const y = (v) => (h - 2 - ((v - a) / (b - a)) * (h - 4)).toFixed(1);
    const pts = points.map((p, i) => (p[1] === null || p[1] === undefined ? null : `${(i / (points.length - 1) * w).toFixed(1)},${y(p[1])}`)).filter(Boolean).join(" ");
    const axis = zero ? `<line x1="0" x2="${w}" y1="${y(0)}" y2="${y(0)}" stroke="var(--line)"/>` : "";
    return `<svg width="${w}" height="${h}" role="img" aria-label="${esc(title)}" style="display:block">${axis}<polyline points="${pts}" fill="none" stroke="${colour}" stroke-width="1.5"/><title>${esc(title)}</title></svg>`;
  }
  const kCls = (k) => (k === null || k === undefined ? "" : k >= 5 ? "fail" : k >= 4 ? "warn" : "ok");
  const signed = (v, d = 0) => (v === null || v === undefined ? "—" : (v > 0 ? "+" : "") + (+v).toFixed(d));

  function magnetic(sw, nowSec) {
    const g = sw.geomag;
    if (!g) return "";
    const f = g.field || {}, py = f.per_year || {}, ob = g.observatory || {}, hp = g.hp30 || {}, dst = g.dst || {}, wind = g.solar_wind || {}, src = sw.sources || {};
    const model = f.model ? `<div class="tiles">` +
      tile("Declination", esc(f.compass || "—"), "", `${signed(py.declination * 60, 1)}′ per year`) +
      tile("Inclination", num(f.inclination, 1) + "°", "", "dip, downward") +
      tile("Horizontal H", num(f.h_nt) + " nT", "", `${signed(py.h_nt)} nT/yr`) +
      tile("Vertical Z", num(f.z_nt) + " nT", "", `${signed(py.z_nt)} nT/yr`) +
      tile("Total F", num(f.f_nt) + " nT", "", `${esc(f.model)}${f.valid ? "" : " (outside its years)"}`) +
      `</div>` : "";
    const stale = ob.age_min !== undefined && ob.age_min > 90;
    const blocks = (ob.k_blocks || []).slice(-8);
    const kbars = blocks.length ? `<svg width="${blocks.length * 22}" height="46" role="img" aria-label="Local K per 3 hours" style="display:block">` + blocks.map((b, i) => {
      const hgt = Math.max(2, b.k / 9 * 40), col = b.k >= 5 ? "var(--fail)" : b.k >= 4 ? "var(--warn)" : "var(--ok)";
      return `<rect x="${i * 22 + 1}" y="${42 - hgt}" width="20" height="${hgt}" fill="${col}" opacity="${b.complete ? 1 : 0.5}"><title>${utc(b.t)} K ${b.k} (${num(b.range_nt)} nT${b.complete ? "" : ", block still running"})</title></rect><text x="${i * 22 + 11}" y="${40 - hgt}" font-size="9" text-anchor="middle" fill="var(--muted)">${b.k}</text>`;
    }).join("") + `</svg>` : "";
    const obsHtml = ob.code ? `<div><h3>Observatory ${esc(ob.code)} <span class="age">${esc(ob.name || "")}, ${far(ob.distance_km)} away · ${age(src.magobs, nowSec)}</span></h3>` +
      (ob.error ? `<div class="small muted">${esc(ob.error)}</div>` :
        `<div class="tiles">` +
        tile("Local K (est.)", num(ob.k_now), kCls(ob.k_now), `24 h max ${num(ob.k_max_24h)} · K9 ${num(ob.k9_nt)} nT`) +
        tile("H deviation", signed(ob.h_dev_nt) + " nT", Math.abs(ob.h_dev_nt) >= 100 ? "warn" : "", "from the 2-day median") +
        tile("Fastest change", num(ob.rate_nt_min, 1) + " nT/min", ob.rate_nt_min >= 10 ? "warn" : "", "last hour") +
        tile("Data", `${num(ob.age_min)} min`, stale ? "warn" : "", `old · ${local(ob.time)}`) +
        `</div><div style="display:flex;gap:16px;flex-wrap:wrap;align-items:end;margin-top:6px">
          <div><div class="age">Local K, 3-hour blocks (UTC)</div>${kbars}</div>
          <div><div class="age">H − median, last 24 h (nT)</div>${line(ob.h_series || [], "H deviation, last 24 hours", {zero: true})}</div></div>`) + `</div>` : "";
    const bzCls = (bz) => (bz === null || bz === undefined ? "" : bz <= -10 ? "fail" : bz <= -5 ? "warn" : "ok");
    const sp = wind.speed, dstv = dst.dst;
    const ind = `<div><h3>Planetary and solar wind <span class="age">${age(src.sw_mag, nowSec, "solar wind")} · ${age(src.hp30, nowSec, "Hp30")}</span></h3><div class="tiles">` +
      tile("Hp30", num(hp.hp30, 2), kpCls(hp.hp30), hp.max_24h !== undefined ? `24 h max ${num(hp.max_24h, 2)}` : "GFZ, half-hourly") +
      tile("Dst", dstv !== undefined ? num(dstv) + " nT" : "—", dstv <= -100 ? "fail" : dstv <= -50 ? "warn" : dstv !== undefined ? "ok" : "", esc(dst.level || "")) +
      tile("Bz (GSM)", wind.bz !== undefined ? num(wind.bz, 1) + " nT" : "—", bzCls(wind.bz_mean_1h ?? wind.bz), wind.bz_min_3h !== undefined && wind.bz_min_3h !== null ? `3 h min ${num(wind.bz_min_3h, 1)}` : "") +
      tile("Bt", wind.bt !== undefined && wind.bt !== null ? num(wind.bt, 1) + " nT" : "—", "", "field strength") +
      tile("Wind speed", sp !== undefined ? num(sp) + " km/s" : "—", sp >= 600 ? "warn" : sp !== undefined ? "ok" : "", wind.density !== undefined && wind.density !== null ? `${num(wind.density, 1)} p/cm³` : "") +
      `</div>${wind.outlook ? `<div class="small" style="margin-top:4px">${esc(wind.outlook)}</div>` : ""}
      <div style="display:flex;gap:16px;flex-wrap:wrap;margin-top:4px">
        <div><div class="age">Bz, last 6 h (nT; below 0 = south)</div>${line(wind.bz_series || [], "Bz, last 6 hours", {zero: true, colour: "var(--warn)"})}</div>
        <div><div class="age">Dst, last 72 h (nT)</div>${line(dst.series || [], "Dst, last 72 hours", {zero: true})}</div></div></div>`;
    return `<h3>Magnetic field here <span class="age">model ${esc(f.model || "")}: where a compass and a dip needle point</span></h3>${model}
      <div class="cols">${obsHtml}${ind}</div>
      <div class="age">Local K is an estimate from the observatory's 1-minute data (3-hour range after a straight-line trend), not the official K. INTERMAGNET data via BGS; Hp30 GFZ Potsdam (CC BY 4.0); Dst Kyoto WDC via NOAA SWPC.</div>`;
  }

  function weather(sw, nowSec) {
    const w = sw.weather;
    const ws = sw.sources && sw.sources.weather;
    // The error names the whole request URL (hundreds of characters): the
    // short line names the service, the tooltip keeps the details.
    if (!w || !w.now) return ws && ws.error ? `<h3>Weather</h3><div class="small muted" title="${esc(ws.error)}">Open-Meteo${host(ws.url)} not reachable yet.</div>` : "";
    const n = w.now, hrs = w.hours || [];
    const tend = n.tendency_hpa_3h;
    const wind = (v) => (v === null || v === undefined ? "— " : units.speed(v)).split(" ")[0], perHour = units.speed(0).split(" ")[1];
    const tiles = `<div class="tiles">` +
      tile(esc(n.text || "Weather"), num(n.temp_c, 1) + " °C", "", n.feels_c !== null && n.feels_c !== undefined ? `feels ${num(n.feels_c, 1)} °C` : "") +
      tile("Dew point", num(n.dew_c, 1) + " °C", "", `humidity ${num(n.rh_pct)} %`) +
      tile("Pressure", num(n.pressure_hpa, 1), Math.abs(tend || 0) > 3.5 ? "warn" : "", `hPa · ${esc(n.tendency)}${tend !== null && tend !== undefined ? ` ${signed(tend, 1)}/3 h` : ""}`) +
      tile("Wind", `${esc(n.wind_from)} ${wind(n.wind_kmh)}`, (n.gust_kmh || 0) >= 50 ? "warn" : "", `${perHour} · gusts ${wind(n.gust_kmh)}`) +
      tile("Cloud", num(n.cloud_pct) + " %", "", n.rain_mm ? `rain ${num(n.rain_mm, 1)} mm` : "no rain now") +
      (n.visibility_m !== null && n.visibility_m !== undefined ? tile("Visibility", units.miles ? units.near(n.visibility_m) : n.visibility_m >= 10000 ? num(n.visibility_m / 1000) + " km" : num(n.visibility_m) + " m", n.visibility_m < 1000 ? "warn" : "", "") : "") +
      `</div>`;
    const hints = (w.hints || []).map((x) => `<div class="banner ${esc(x.level)}">${esc(units.words(x.text))}</div>`).join("");
    const days = (w.days || []).map((d) => `<tr><td>${day(d.date + "T12:00:00Z")}</td><td>${esc(d.text)}</td><td>${num(d.t_min)}…${num(d.t_max)} °C</td><td>${num(d.rain_mm, 1)} mm${d.rain_pct !== null && d.rain_pct !== undefined ? ` (${num(d.rain_pct)} %)` : ""}</td><td>gusts ${wind(d.gust_max)} ${perHour}</td></tr>`).join("");
    const tr = (w.tropo || {}).best;
    const trHours = (w.tropo || {}).hours || [];
    const trStrip = trHours.length ? `<div style="display:flex;gap:1px;margin-top:2px">${trHours.map((x) => `<span title="${local(x.t + "Z")}: ${esc(x.state)} (${num(x.gradient)} N/km)" style="width:8px;height:12px;background:${x.state === "ducting" ? "var(--ok)" : x.state === "super-refractive" ? "color-mix(in srgb, var(--ok) 50%, transparent)" : "color-mix(in srgb, var(--idle) 25%, transparent)"}"></span>`).join("")}</div>` : "";
    return `<h3>Weather here <span class="age">${age(sw.sources.weather, nowSec)} · grid ${num((w.grid || {}).lat, 2)}, ${num((w.grid || {}).lon, 2)} at ${w.elevation_m == null ? "—" : units.tall(w.elevation_m)}</span></h3>
      ${tiles}${hints}
      <div class="cols" style="margin-top:6px">
        <div><div class="age">Temperature, next 24 h (°C)</div>${line(hrs.map((h) => [h.t, h.temp_c]), "Temperature, next 24 hours", {zero: true})}
          <div class="age">Rain chance (%)</div>${sparkBars(hrs.map((h) => h.rain_pct || 0), "Rain probability per hour", 240, 24)}
          <div class="age">Pressure (hPa)</div>${line(hrs.map((h) => [h.t, h.pressure_hpa]), "Pressure, next 24 hours", {h: 30})}</div>
        <div>${days ? `<table class="small">${days}</table>` : ""}
          <div class="small" style="margin-top:6px"><b>Tropo, next 24 h</b>${tr ? `: strongest bending ${local(tr.t + "Z")} (${esc(tr.state)}, ${num(tr.gradient)} N/km)` : ": no pressure-level data"}</div>${trStrip}
          <div class="age">strong = duct, light = super-refraction (VHF/UHF beyond the horizon)</div></div>
      </div>
      <div class="age">${esc(w.attribution || "")}</div>`;
  }

  // -- station position -------------------------------------------------
  let where = null, moved = false;
  function drawWhere() {
    const w = where;
    if (!w) return;
    const loc = w.location;
    $("hw-pos").textContent = loc ? `${loc.lat.toFixed(4)}, ${loc.lon.toFixed(4)} (${sdrboxPlace.locator(loc.lat, loc.lon)})${w.alt !== null && w.alt !== undefined ? `, ${units.miles ? units.tall(w.alt) : `${w.alt} m`}` : ""}` : "not set (example point)";
    $("hw-pos-src").textContent = w.source === "dashboard" ? "· set here" : w.source ? "· from the stations file" : "";
    $("hw-forget").hidden = w.source !== "dashboard";
    $("hw-save").disabled = !w.editable;
    $("hw-save").title = w.editable ? "" : (w.reason || "");
    const rx = w.receiving || {};
    $("hw-country").textContent = rx.after_restart || rx.now || "";
    $("hw-restart").hidden = !(moved || w.source === "dashboard" || rx.after_restart);
    $("hw-restart").disabled = !w.restart;
    $("hw-restart").title = w.restart ? "Restart sdrbox, OpenWebRX+ and the ADS-B map so every part uses the new position" : (w.restart_reason || "");
    if (loc && !$("hw-lat").value && document.activeElement && !$("hw-form").contains(document.activeElement)) {
      $("hw-lat").placeholder = loc.lat.toFixed(4); $("hw-lon").placeholder = loc.lon.toFixed(4);
    }
  }
  async function loadWhere() {
    try {
      const r = await api("/api/location");
      if (r.ok) { where = await r.json(); drawWhere(); }
    } catch (e) { /* the space weather part still works */ }
  }
  const say = (text, cls = "") => { $("hw-where-msg").className = cls; $("hw-where-msg").textContent = text; };
  $("hw-loc").addEventListener("input", () => {
    const ll = sdrboxPlace.centre($("hw-loc").value);
    if (ll) { $("hw-lat").value = ll[0]; $("hw-lon").value = ll[1]; }
  });
  // The square of what stands in the two fields; saved is the exact position.
  function drawSquare() {
    const [lat, lon] = ["hw-lat", "hw-lon"].map((id) => parseFloat($(id).value.replace(",", ".")));
    $("hw-loc").value = Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? sdrboxPlace.locator(lat, lon) : "";
  }
  for (const id of ["hw-lat", "hw-lon"]) $(id).addEventListener("input", drawSquare);
  let positionRequest = 0;
  $("hw-form").addEventListener("input", () => { positionRequest++; });
  $("hw-gps").addEventListener("click", async () => {
    const request = ++positionRequest;
    $("hw-gps").disabled = true;
    say("Asking the browser for its position…");
    try {
      const {coords} = await sdrboxLocation.current();
      if (request !== positionRequest) return;
      $("hw-lat").value = coords.latitude.toFixed(5);
      $("hw-lon").value = coords.longitude.toFixed(5);
      $("hw-alt").value = Number.isFinite(coords.altitude) ? Math.round(coords.altitude) : "";
      drawSquare();
      say("Check the browser position before saving.");
    } catch (e) {
      if (request === positionRequest) say(e.message + " You can enter coordinates or a grid locator here.", "err");
    } finally { $("hw-gps").disabled = false; }
  });
  $("hw-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    positionRequest++;
    const lat = parseFloat(String($("hw-lat").value).replace(",", ".")), lon = parseFloat(String($("hw-lon").value).replace(",", "."));
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) { say("Enter latitude and longitude (or a locator such as JN36dm).", "err"); return; }
    const body = {lat, lon};
    const alt = String($("hw-alt").value).trim();
    if (alt) body.alt = parseFloat(alt.replace(",", "."));
    $("hw-save").disabled = true;
    try {
      const r = await api("/api/location", {method: "PUT", json: body});
      if (!r.ok) { say((await r.json().catch(() => ({}))).detail || r.statusText, "err"); return; }
      where = await r.json(); moved = true;
      ["hw-lat", "hw-lon", "hw-loc", "hw-alt"].forEach((id) => { $(id).value = ""; });
      $("hw-move").open = false;
      say("Saved. Weather, magnetic field and passes follow in a few seconds; restart the suite so decoders, OpenWebRX+ and the ADS-B map use it too." + (where.note ? " " + where.note : ""));
      drawWhere();
      setTimeout(load, 4000); setTimeout(load, 15000);
    } finally { $("hw-save").disabled = !(where && where.editable); }
  });
  $("hw-forget").addEventListener("click", async () => {
    const r = await api("/api/location", {method: "DELETE"});
    if (!r.ok) { say((await r.json().catch(() => ({}))).detail || r.statusText, "err"); return; }
    where = await r.json(); moved = true;
    say("The stations file's position counts again.");
    drawWhere(); setTimeout(load, 4000);
  });
  $("hw-restart").addEventListener("click", async () => {
    const btn = $("hw-restart");
    btn.disabled = true;
    try {
      const r = await api("/api/suite/restart", {method: "POST", json: {reason: "station position changed"}});
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { say(j.detail || r.statusText, "err"); return; }
      moved = false;
      say(j.message || "Restarting…");
    } catch (e) {
      say("Restarting…");
    } finally { setTimeout(() => { btn.disabled = false; }, 30000); }
  });

  // -- load and render ---------------------------------------------------
  let last = 0, inflight = false, data = null;
  function draw() {
    const res = data;
    if (!res) return;
    localSites(res);
    beacons(res);
    compareHF();
    const sw = res.spacewx, nowSec = res.now;
    const failed = sw ? Object.values(sw.sources).filter((s) => s.error) : [];
    const cached = failed.filter((s) => s.fetched).length, never = failed.length - cached;
    const srcs = (n) => `${n} source${n > 1 ? "s" : ""}`;
    const fails = [cached ? `${srcs(cached)} not reachable, showing the cached copy` : "",
      never ? `${srcs(never)} not reachable, no data yet` : ""].filter(Boolean).join(" · ");
    $("hw-status").textContent = !sw
      ? (res.busy ? "Fetching space weather for the first time…" : "No space weather yet.")
      : `Space weather ${ago(res.spacewx_at, nowSec)}${res.busy ? " · refreshing…" : ""}${fails ? ` · ${fails}` : ""}${res.offline ? " · offline mode" : ""}`;
    $("hw-err").textContent = res.spacewx_error ? "sdrdsp: " + res.spacewx_error : "";
    const body = sw
      ? warnings(sw) + indices(sw, nowSec) + bands(sw) + sun(sw, res.has_location) + magnetic(sw, nowSec) + weather(sw, nowSec) + forecast(sw, nowSec) +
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
      dataAt = performance.now();
      draw();
      if (!where) loadWhere();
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
      $("hw-status").textContent = "Fetching space weather now…";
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

  // A separate jump target on /ham. Calculations use integer Hz so that
  // WSPR dial frequencies survive the trip through a converter.
  const hf = document.createElement("div");
  hf.id = "p-hf-listening";
  hf.innerHTML = `<h2>HF listening <span class="sub">3–30 MHz · receive only</span></h2>
    <div class="card" style="overflow-wrap:anywhere">
      <form id="hf-plan" class="row" style="flex-wrap:wrap;align-items:end;gap:10px;margin:0">
        <label>Listen for<br><select id="hf-mode">
          <option>FT8</option><option>WSPR</option><option>Time signals</option>
          <option>Shortwave broadcast</option><option>Custom</option></select></label>
        <label id="hf-band-label">Band or station<br><select id="hf-band"></select></label>
        <label>RF dial (MHz)<br><input id="hf-rf" type="number" min="3" max="30" step="0.000001" required style="width:9em"></label>
        <label>Receive path<br><select id="hf-path">
          <option value="direct">Direct</option><option value="up">Up · LO + RF</option>
          <option value="high">Inverted · LO − RF</option><option value="low">Down · RF − LO</option>
        </select></label>
        <label id="hf-lo-label" hidden>Oscillator (MHz)<br><input id="hf-lo" type="number" required disabled
          min="0.000001" max="10000" step="0.000001" value="125" style="width:9em"></label>
        <button type="reset" class="small">Reset</button>
      </form>
      <div role="status" id="hf-result" style="margin-top:12px"></div>
      <span id="hf-map" class="small"></span>
      <p class="small" id="hf-hint"></p>
      <div class="small muted" id="hf-wire"></div>
      <details id="hf-conditions" style="margin-top:10px">
        <summary>Compare propagation by distance</summary>
        <p class="small" id="hf-windows"></p>
        <div class="small muted">The model estimates the lower and upper usable frequencies for a path.
          Local noise, antenna gain and conditions along the route can change reception.</div>
      </details>
      <p class="small muted" style="margin-bottom:0">Check the receiver's tuning limits and the converter's selected output.
        Apply the offset only once. This planner leaves the radio and antenna power untouched.</p>
    </div>`;
  document.getElementById("panels-main").appendChild(hf);
  const hfBands = {
    FT8: [["80 m", 3573000], ["40 m", 7074000], ["30 m", 10136000], ["20 m", 14074000],
      ["17 m", 18100000], ["15 m", 21074000], ["12 m", 24915000], ["10 m", 28074000]],
    WSPR: [["80 m", 3568600], ["40 m", 7038600], ["30 m", 10138700], ["20 m", 14095600],
      ["17 m", 18104600], ["15 m", 21094600], ["12 m", 24924600], ["10 m", 28124600]],
    "Time signals": [["CHU", 3330000], ["WWV / WWVH", 5000000], ["CHU", 7850000],
      ["WWV / WWVH", 10000000], ["CHU", 14670000], ["WWV / WWVH", 15000000], ["WWV", 20000000]],
    "Shortwave broadcast": [["49 m", 6050000], ["41 m", 7350000], ["31 m", 9650000],
      ["25 m", 11850000], ["19 m", 15400000], ["16 m", 17700000], ["13 m", 21600000]],
    Custom: [],
  };
  const hfMode = $("hf-mode"), hfBand = $("hf-band"), rf = $("hf-rf"), lo = $("hf-lo");
  const mhz = hz => (hz / 1e6).toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
  function chooseHF() {
    const rows = hfBands[hfMode.value];
    const previous = hfBand.selectedOptions[0]?.dataset.band;
    hfBand.replaceChildren(...rows.map(([name, hz]) => {
      const option = new Option(name + " · " + mhz(hz), hz);
      option.dataset.band = name;
      return option;
    }));
    $("hf-band-label").hidden = !rows.length;
    if (rows.length) {
      const choice = rows.find(([name]) => name === previous) || rows.find(([name]) => name === "20 m") || rows[0];
      hfBand.value = String(choice[1]);
      rf.value = mhz(choice[1]);
    }
  }
  function compareHF() {
    const out = $("hf-windows");
    if (!$("hf-conditions").open) return;
    const freq = rf.valueAsNumber, rows = data?.spacewx?.bands?.muf;
    if (!rf.validity.valid) {
      out.textContent = "Enter a valid RF dial frequency first.";
      return;
    }
    if (!data?.has_location || !Array.isArray(rows) || !rows.length || !data.spacewx_at) {
      out.textContent = "A station position and band forecast are needed. Check Ham info above.";
      return;
    }
    const stamp = new Date(data.spacewx_at * 1000);
    const lines = rows.slice(0, 3).filter(r => [r?.km, r?.luf_mhz, r?.muf_mhz].every(Number.isFinite))
      .map(({km, luf_mhz: low, muf_mhz: high}) => {
        const state = high < low ? "closed" : freq < low ? "below window" : freq > high ? "above window" : "in window";
        return far(km) + " · " + low + "–" + high + " MHz · " + state;
      });
    out.replaceChildren();
    for (const line of ["RF " + mhz(Math.round(freq * 1e6)) + " MHz · model snapshot " + stamp.toUTCString(), ...lines]) {
      const row = document.createElement("div");
      row.textContent = line;
      out.appendChild(row);
    }
  }
  function planHF() {
    const mode = hfMode.value, path = $("hf-path").value;
    $("hf-lo-label").hidden = lo.disabled = path === "direct";
    const f = Math.round(rf.valueAsNumber * 1e6), osc = Math.round(lo.valueAsNumber * 1e6);
    const dial = path === "up" ? osc + f : path === "high" ? osc - f : path === "low" ? f - osc : f;
    const hint = $("hf-hint"), result = $("hf-result");
    hint.textContent = $("hf-map").textContent = $("hf-wire").textContent = "";
    compareHF();
    if (!rf.validity.valid || (!lo.disabled && !lo.validity.valid) || dial <= 0) {
      result.textContent = !rf.validity.valid ? "Enter 3 to 30 MHz, to the nearest Hz."
        : !lo.validity.valid ? "Enter a positive oscillator frequency up to 10000 MHz."
        : "This mixer choice produces zero or a negative frequency. Check the oscillator and path.";
      return;
    }
    const inverted = path === "high";
    result.textContent = "Receiver dial " + mhz(dial) + " MHz" + (inverted ? " · spectrum inverted" : "");
    const map = document.createElement("a");
    map.href = spectrum + "?rx_hz=" + f + "#p-rf-map";
    map.textContent = "Map " + mhz(f) + " MHz";
    $("hf-map").replaceChildren(map);
    if (mode === "FT8" || mode === "WSPR") {
      const side = inverted ? "LSB" : "USB";
      hint.textContent = mode === "WSPR"
        ? side + " · start at an even UTC minute. Allow two minutes. Tones are near 1500 Hz audio."
        : side + " · 15 s slots starting at 00, 15, 30 and 45 s UTC. Check the computer clock.";
    } else if (mode === "Time signals") {
      hint.textContent = "Listen in AM. Propagation and fading affect time and frequency comparisons.";
    } else if (mode === "Shortwave broadcast") {
      hint.textContent = "AM · search around this band marker in 5 kHz steps. Station schedules vary.";
    } else {
      hint.textContent = inverted ? "Swap USB and LSB at the receiver." : "The receiver preserves sideband order.";
    }
    const wave = 299792458 / f, leg = 0.95 * wave / 4;
    $("hf-wire").textContent = "Wavelength " + wave.toFixed(2) + " m · half-wave dipole starting length " +
      (2 * leg).toFixed(2) + " m total, " + leg.toFixed(2) + " m per leg (5% shortening).";
  }
  $("hf-plan").addEventListener("submit", e => e.preventDefault());
  $("hf-plan").addEventListener("input", e => {
    if (e.target === hfMode) chooseHF();
    if (e.target === hfBand) rf.value = mhz(Number(hfBand.value));
    if (e.target === rf) { hfMode.value = "Custom"; chooseHF(); }
    planHF();
  });
  $("hf-plan").addEventListener("reset", e => {
    e.preventDefault();
    hfMode.value = "FT8";
    $("hf-path").value = "direct";
    lo.value = lo.defaultValue;
    hfBand.replaceChildren();
    chooseHF();
    planHF();
  });
  $("hf-conditions").addEventListener("toggle", () => {
    compareHF();
    if ($("hf-conditions").open && Date.now() - last > REFRESH_MS) load();
  });
  chooseHF();
  planHF();
  sdrbox.panels.push({render() {}});
})();
