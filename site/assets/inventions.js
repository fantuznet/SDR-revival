// Inventions catalogue: data/inventions.json (tools/make_site.py). Every
// invention gets a card; a few get a chart, two share the map.
"use strict";

const CATEGORY = {tpms: "#9467bd", weather: "#2ca02c", energy: "#ff7f0e", security: "#d62728", "doorbell-remote": "#17becf"};

// Tiny SVG charts: bars [{label, value}] and lines [[x, y], ...].
function bars(items, unit = "") {
  const w = 300, h = 22 * items.length + 6, max = Math.max(1, ...items.map((i) => i.value));
  return `<svg viewBox="0 0 ${w} ${h}" width="100%" role="img">${items.map((it, k) => {
    const bw = (it.value / max) * (w - 130);
    return `<text x="0" y="${22 * k + 16}" font-size="12" fill="currentColor">${esc(it.label)}</text>
      <rect x="90" y="${22 * k + 5}" width="${bw.toFixed(1)}" height="14" rx="3" fill="var(--accent)"/>
      <text x="${(95 + bw).toFixed(1)}" y="${22 * k + 16}" font-size="12" fill="currentColor">${it.value}${unit}</text>`;
  }).join("")}</svg>`;
}

function line(points, {logx = false, logy = false, xlabel = "", ylabel = ""} = {}) {
  const w = 300, h = 150, p = 30;
  const fx = (v) => (logx ? Math.log10(v) : v), fy = (v) => (logy ? Math.log10(v) : v);
  const xs = points.map((q) => fx(q[0])), ys = points.map((q) => fy(q[1]));
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const X = (v) => p + ((fx(v) - x0) / (x1 - x0 || 1)) * (w - p - 8);
  const Y = (v) => h - p + 8 - ((fy(v) - y0) / (y1 - y0 || 1)) * (h - p - 8);
  const pts = points.map((q) => `${X(q[0]).toFixed(1)},${Y(q[1]).toFixed(1)}`).join(" ");
  return `<svg viewBox="0 0 ${w} ${h}" width="100%" role="img">
    <path d="M${p},8 V${h - p + 8} H${w - 4}" stroke="currentColor" stroke-opacity=".4" fill="none"/>
    <polyline points="${pts}" fill="none" stroke="var(--accent)" stroke-width="2"/>
    ${points.map((q) => `<circle cx="${X(q[0]).toFixed(1)}" cy="${Y(q[1]).toFixed(1)}" r="2.5" fill="var(--accent)"/>`).join("")}
    <text x="${w / 2}" y="${h - 4}" font-size="11" text-anchor="middle" fill="currentColor">${esc(xlabel)}</text>
    <text x="10" y="${h / 2}" font-size="11" text-anchor="middle" fill="currentColor" transform="rotate(-90 10 ${h / 2})">${esc(ylabel)}</text></svg>`;
}

// Charts for the inventions that have something to draw.
const CHARTS = {
  "aircraft-weather": (r) => `<table><tr><th>Layer (ft)</th><th>Wind</th><th>Temp</th></tr>${r.profile.map((l) =>
    `<tr><td>${esc(l.layer_ft)}</td><td>${l.wind_kt.toFixed(0)} kt from ${l.wind_from_deg.toFixed(0)}°</td><td>${l.temp_c.toFixed(1)} °C</td></tr>`).join("")}</table>`,
  "clocks": (r) => line(r.adev.map((a) => [a.tau_s, a.adev]), {logx: true, logy: true, xlabel: "averaging time τ (s)", ylabel: "Allan dev."}),
  "sferics": (r) => bars(Object.entries(r.strength_histogram_db).map(([k, v]) => ({label: `${k} dB`, value: v}))),
  "meteors": (r) => `<p class="small">Found ${r.found.length} pings (truth ${r.truth.length}):</p>` +
    bars(r.found.map((m) => ({label: `t=${m.t_s.toFixed(0)} s`, value: Math.round(m.peak_snr_db)})), " dB"),
  "sid": (r) => `<table><tr><th>Flare start</th><th>Peak</th><th>Rise</th></tr>${r.flares.map((f) =>
    `<tr><td>${hms(f.start_s)}</td><td>${hms(f.peak_s)}</td><td>${f.rise_db.toFixed(1)} dB</td></tr>`).join("")}</table>`,
  "spectrum-watch": (r) => `<table><tr><th>MHz</th><th>Width</th><th>Guess</th></tr>${r.emitters.map((e) =>
    `<tr><td>${e.centre_mhz}</td><td>${e.width_mhz} MHz</td><td>${esc(e.label)}</td></tr>`).join("")}</table>`,
  "presence": (r) => strip(r.labels),
  "ism-census": (r) => bars(Object.entries(r.by_category).map(([k, v]) => ({label: k, value: v}))),
};

function hms(s) { const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60); return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`; }

function strip(labels) {
  const col = {empty: "#98a2b3", motion: "#d62728", still: "#2ca02c"};
  return `<svg viewBox="0 0 ${labels.length * 12} 18" width="100%" role="img">${labels.map((l, i) =>
    `<rect x="${i * 12}" y="0" width="11" height="18" fill="${col[l] || "#2457c5"}"><title>${esc(l)}</title></rect>`).join("")}</svg>
    <div class="legend">${Object.entries(col).map(([k, c]) => `<span><i style="background:${c}"></i>${k}</span>`).join("")}</div>`;
}

// The headline numbers of a result: its top-level plain values.
function facts(r) {
  return Object.entries(r || {}).filter(([k, v]) => k !== "ok" && (typeof v !== "object" || v === null))
    .slice(0, 6).map(([k, v]) => `<span>${esc(k.replace(/_/g, " "))}</span><span>${esc(typeof v === "number" ? (Math.abs(v) >= 1e6 ? v.toExponential(3) : +v.toPrecision(5)) : v)}</span>`).join("");
}

function card(x) {
  const m = x.meta, r = x.result;
  const ok = x.error ? `<span class="bad">demo failed: ${esc(x.error)}</span>` : r && r.ok === false ? '<span class="bad">self-check failed</span>' : '<span class="ok">self-check passed</span>';
  let chart = "";
  try { chart = CHARTS[x.name] && r ? CHARTS[x.name](r) : ""; } catch (e) { console.error(x.name, e); }
  return `<div class="card" id="inv-${esc(x.name)}">
    <b>${esc(m.title)}</b> <span class="tag">${esc(x.name)}</span>
    <p class="small muted" style="margin:6px 0">${esc(m.summary || "")}</p>
    <div class="small">inventive <span class="stars">${stars(m.inventiveness)}</span>
      useful <span class="stars">${stars(m.usefulness)}</span> difficulty <span class="stars">${stars(m.difficulty)}</span></div>
    <div class="small" style="margin:6px 0">${ok}</div>
    ${chart}
    <div class="kv" style="margin-top:6px">${facts(r)}</div>
    <details class="small" style="margin-top:6px"><summary>Hardware and full output</summary>
      <p>${esc(m.hardware || "")}</p><pre>${esc(JSON.stringify(r, null, 1))}</pre>
      <code>python3 -m sdrdsp invent demo ${esc(x.name)}</code></details>
  </div>`;
}

function drawMap(list, census) {
  const rid = list.find((x) => x.name === "remote-id");
  const ink = getComputedStyle(document.body).color;
  const pts = [], layers = [];
  for (const n of census.nodes) {
    pts.push([n.lat, n.lon]);
    layers.push(L.circleMarker([n.lat, n.lon], {radius: 6, color: ink, fillColor: ink, fillOpacity: 1})
      .bindTooltip(n.name, {permanent: true, direction: "right", offset: [8, 0]}));
  }
  for (const t of census.devices) {
    const c = CATEGORY[t.category] || "#666";
    pts.push(t.estimate);
    if (t.truth) {
      pts.push(t.truth);
      layers.push(L.polyline([t.estimate, t.truth], {color: c, weight: 1, dashArray: "2 4"}));
      layers.push(L.circleMarker(t.truth, {radius: 3, color: c, fill: false, weight: 1}).bindTooltip(`${esc(t.model)}: true position`));
    }
    layers.push(L.circleMarker(t.estimate, {radius: 6, weight: 1, color: c, fillColor: c, fillOpacity: 0.8})
      .bindTooltip(`${esc(t.model)} (${esc(t.category)}, ${t.band} MHz)<br>${t.messages} messages in the hour<br>estimated from signal strength`));
  }
  if (rid && rid.result) {
    for (const dr of rid.result.drones) {
      const p = [dr.last.lat, dr.last.lon];
      pts.push(p);
      layers.push(L.marker(p, {icon: L.divIcon({className: "", html: '<div class="plane" style="color:#d62728">✚</div>', iconSize: [20, 20], iconAnchor: [10, 10]})})
        .bindTooltip(`Drone ${esc(dr.uas_id)}<br>${dr.last.height_m} m up, ${dr.last.speed_ms} m/s`));
      if (dr.operator) {
        layers.push(L.polyline([p, [dr.operator.lat, dr.operator.lon]], {color: "#d62728", dashArray: "3 4", weight: 1.5}));
        layers.push(L.circleMarker([dr.operator.lat, dr.operator.lon], {radius: 4, color: "#d62728"}).bindTooltip("its operator (broadcast by the drone)"));
      }
    }
  }
  const map = makeMap($("map"), pts[0], 15);
  layers.forEach((l) => l.addTo(map));
  map.fitBounds(L.latLngBounds(pts).pad(0.1));
  $("map-legend").innerHTML = Object.entries(CATEGORY).map(([k, c]) => `<span><i style="background:${c}"></i>${k}</span>`).join("") +
    '<span>small ring: true position</span><span><b style="color:#d62728">✚</b> drone (Remote ID), dashed to its operator</span>';
  const r = census.summary;
  $("map-side").innerHTML = `<h2 style="margin-top:0">ISM census</h2>
    <p class="small">Three receivers (box, pi-north, pi-east) log every 315/433/868 MHz transmitter that
    rtl_433 decodes for an hour. Signal strength at each gives a rough position: tens to hundreds of metres
    off, as the dashed lines to the true positions show.</p>
    <div class="kv"><span>Transmitters</span><span>${r.devices}</span><span>Tyre sensors</span><span>${r.tyre_sensors_seen} (≈ ${r.cars_estimate} cars passing)</span>
    ${Object.entries(r.by_band).map(([b, n]) => `<span>${b} MHz</span><span>${n}${b === "915" ? " (a US meter: should not be here)" : ""}</span>`).join("")}</div>` +
    (rid && rid.result ? `<h2>Drone Remote ID</h2><p class="small">Drones broadcast their ID, position and their
    operator's position over Bluetooth or WiFi (required for most drones in the EU). ${rid.result.drones.length} drones in this scene.</p>` : "");
}

(async () => {
  const [list, census] = await Promise.all([loadJSON("data/inventions.json"), loadJSON("data/ism-census.json")]);
  list.sort((a, b) => b.score - a.score);
  $("cards").innerHTML = list.map(card).join("");
  drawMap(list, census);
})();
