// TDOA hunt replay: data/tdoa-hunt.json (tools/make_site.py) on a Leaflet map.
"use strict";

// Points of an ellipse (semi-axes a, b metres, a at `deg` counter-clockwise
// from east) around [lat, lon].
function ellipse(lat, lon, a, b, deg, n = 48) {
  const k = 111320, c = Math.cos((lat * Math.PI) / 180), th = (deg * Math.PI) / 180;
  const pts = [];
  for (let i = 0; i < n; i++) {
    const u = (2 * Math.PI * i) / n;
    const x = a * Math.cos(u) * Math.cos(th) - b * Math.sin(u) * Math.sin(th);
    const y = a * Math.cos(u) * Math.sin(th) + b * Math.sin(u) * Math.cos(th);
    pts.push([lat + y / k, lon + x / (k * c)]);
  }
  return pts;
}

function planImage(plan) {
  const rows = plan.error_m.length, cols = plan.error_m[0].length;
  const c = document.createElement("canvas");
  c.width = cols; c.height = rows;
  const g = c.getContext("2d");
  plan.error_m.forEach((row, j) => row.forEach((v, i) => {
    const step = plan.steps.find(([lim]) => lim === null || (v !== null && v < lim)) || plan.steps[plan.steps.length - 1];
    g.fillStyle = v === null ? "rgba(0,0,0,0)" : step[1];
    g.fillRect(i, rows - 1 - j, 1, 1);  // row 0 is the south edge
  }));
  return c.toDataURL();
}

(async () => {
  const d = await loadJSON("data/tdoa-hunt.json");
  const lat0 = d.nodes.reduce((a, n) => a + n.lat, 0) / d.nodes.length;
  const lon0 = d.nodes.reduce((a, n) => a + n.lon, 0) / d.nodes.length;
  const map = makeMap($("map"), [lat0, lon0], 12);
  const ink = getComputedStyle(document.body).color;

  const planLayer = L.imageOverlay(planImage(d.plan), [d.plan.south_west, d.plan.north_east], {opacity: 0.45});
  $("show-plan").onchange = (e) => (e.target.checked ? planLayer.addTo(map) : map.removeLayer(planLayer));

  L.polyline(d.runs.map((r) => r.truth), {color: "#2ca02c", weight: 2, dashArray: "4 6", opacity: 0.7}).addTo(map)
    .bindTooltip("the car's true route");
  for (const n of d.nodes) {
    L.circleMarker([n.lat, n.lon], {radius: 7, color: ink, fillColor: ink, fillOpacity: 1, weight: 1})
      .bindTooltip(n.name, {permanent: true, direction: "right", offset: [8, 0]}).addTo(map);
  }
  for (const r of d.references) {
    L.circleMarker([r.lat, r.lon], {radius: 7, color: "#ff7f0e", fillColor: "#ff7f0e", fillOpacity: 1})
      .bindTooltip(`${r.name} (reference)`, {permanent: true, direction: "right", offset: [8, 0]}).addTo(map);
  }
  const dyn = L.layerGroup().addTo(map);

  const s = d.summary;
  $("summary").innerHTML = `<span>Fixes</span><span>${s.runs}</span>
    <span>Median error</span><span>${s.median_error_m} m</span>
    <span>Worst error</span><span>${s.max_error_m} m</span>
    <span>Recording</span><span>${d.seconds} s at ${(d.rate / 1e6).toFixed(1)} MS/s per node</span>
    <span>Computed in</span><span>${s.seconds_to_compute} s (all runs, at build time)</span>`;
  const ps = d.plan.stats;
  $("plan").innerHTML = `<p>With ${d.plan.sigma_ns} ns of timing noise per node, the error to expect
    is about <b>${ps.inside_1km.median_m} m</b> within 1 km of the nodes' centre and
    <b>${ps.inside_radius.median_m} m</b> (median) out to ${ps.radius_km} km.
    Tick "expected-error map" to see it: green under 30 m, yellow 100-300 m, red over 1 km.</p>
    <table><tr><th>Distance</th><th>Median error</th></tr>${ps.by_distance.map((r) =>
      `<tr><td>${r.km} km</td><td>${r.median_m} m</td></tr>`).join("")}</table>`;

  let shown = -1;
  function draw(k) {
    if (k === shown) return;
    shown = k;
    dyn.clearLayers();
    const run = d.runs[k];
    for (const h of run.hyperbolas) {
      L.polyline(h.line, {color: "#9467bd", weight: 1.5, opacity: 0.8}).bindTooltip(h.pair).addTo(dyn);
    }
    const past = d.runs.slice(Math.max(0, k - 12), k + 1);
    if (past.length > 1) L.polyline(past.map((r) => r.fix), {color: "#d62728", weight: 2, opacity: 0.5}).addTo(dyn);
    past.forEach((r, i) => {
      const last = i === past.length - 1;
      L.circleMarker(r.fix, {radius: last ? 7 : 3, color: "#d62728", fillColor: "#d62728",
        fillOpacity: 0.25 + 0.75 * (i + 1) / past.length, weight: 1}).addTo(dyn);
    });
    if (run.ellipse_m) {
      const [a, b, ang] = run.ellipse_m;
      // Drawn 10x larger: a 10 m ellipse is invisible at this zoom.
      L.polygon(ellipse(run.fix[0], run.fix[1], a * 10, b * 10, ang), {color: "#d62728", weight: 1, fillOpacity: 0.12})
        .bindTooltip("1-sigma ellipse, drawn 10× larger").addTo(dyn);
    }
    L.circleMarker(run.truth, {radius: 5, color: "#2ca02c", fillColor: "#2ca02c", fillOpacity: 1}).addTo(dyn);
    const e = run.ellipse_m;
    $("fix").innerHTML = `<span>Run</span><span>${k + 1} of ${d.runs.length}</span>
      <span>Fix</span><span>${run.fix[0].toFixed(5)}, ${run.fix[1].toFixed(5)}</span>
      <span>True position</span><span>${run.truth[0].toFixed(5)}, ${run.truth[1].toFixed(5)}</span>
      <span>Error</span><span><b>${run.error_m} m</b></span>
      <span>Residual</span><span>${run.residual_m} m</span>
      <span>1-sigma ellipse</span><span>${e ? `${e[0]} × ${e[1]} m` : "n/a"}</span>
      <span>Ambiguous</span><span>${run.ambiguous ? "yes" : "no"}</span>`;
    $("delays").innerHTML = "<tr><th>Node</th><th>Measured</th><th>Clock offset</th><th>Time difference</th><th>Path</th></tr>" +
      Object.entries(run.delays_us).map(([n, us]) => {
        const off = run.offsets_us[n] || 0, td = us - off;
        return `<tr><td>${esc(n)}</td><td>${us.toFixed(3)} µs</td><td>${off.toFixed(3)} µs</td>
          <td><b>${td.toFixed(3)} µs</b></td><td>${(td * 299.792458).toFixed(0)} m</td></tr>`;
      }).join("");
  }
  const player = new Player($("player"), d.runs.length * 60, (t) => draw(Math.min(d.runs.length - 1, Math.floor(t / 60))), {
    speed: 30, speeds: [10, 30, 60, 120],
    format: (t) => `minute ${Math.floor(t / 60) + 1} of ${d.runs.length}`,
  });
  player.play();
})();
