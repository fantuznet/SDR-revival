// ADS-B replay: data/adsb.json (tools/make_site.py) on a Leaflet map.
"use strict";

// Position of one aircraft at time t (s), interpolated; null outside its track.
function at(points, t) {
  if (!points.length || t < points[0][0] || t > points[points.length - 1][0]) return null;
  let i = points.findIndex((p) => p[0] >= t);
  if (i <= 0) return {lat: points[0][1], lon: points[0][2], alt: points[0][3], hdg: heading(points[0], points[1] || points[0])};
  const a = points[i - 1], b = points[i], f = (t - a[0]) / (b[0] - a[0] || 1);
  return {lat: a[1] + f * (b[1] - a[1]), lon: a[2] + f * (b[2] - a[2]), alt: Math.round(a[3] + f * (b[3] - a[3])), hdg: heading(a, b)};
}

// A plane seen from above, nose up (north); the marker turns it to its heading.
const PLANE = '<path d="M0,-9 L1.6,-3 L9,1.5 L9,3 L1.6,1 L1,6 L3.5,8 L3.5,9 L0,8 L-3.5,9 L-3.5,8 L-1,6 L-1.6,1 L-9,3 L-9,1.5 L-1.6,-3 Z" fill="#2457c5" stroke="#fff" stroke-width=".8"/>';

function heading(a, b) {
  const dy = b[1] - a[1], dx = (b[2] - a[2]) * Math.cos((a[1] * Math.PI) / 180);
  return ((Math.atan2(dx, dy) * 180) / Math.PI + 360) % 360;
}

function km(lat1, lon1, lat2, lon2) {
  const k = 111.32, c = Math.cos((((lat1 + lat2) / 2) * Math.PI) / 180);
  return Math.hypot((lat2 - lat1) * k, (lon2 - lon1) * k * c);
}

(async () => {
  const d = await loadJSON("data/adsb.json");
  const map = makeMap($("map"), d.centre, 8);
  const ink = getComputedStyle(document.body).color;
  for (const r of [25, 50, 100]) {
    L.circle(d.centre, {radius: r * 1000, color: ink, weight: 1, opacity: 0.35, fill: false, dashArray: "3 5"})
      .bindTooltip(`${r} km`).addTo(map);
  }
  for (const n of d.nodes) {
    L.circleMarker([n.lat, n.lon], {radius: 4, color: ink, fillColor: ink, fillOpacity: 1}).bindTooltip(n.name).addTo(map);
  }
  const dyn = L.layerGroup().addTo(map);
  const end = Math.max(...d.aircraft.map((a) => a.points[a.points.length - 1][0]));

  const s = d.sync, v = s.validation;
  $("sync").innerHTML = `<p>${d.position_frames} position frames heard at the reference node in ${d.seconds} s;
    ${s.sightings} frames heard by two nodes or more. Each node's counter runs on its own
    crystal: fitting the aircraft's known positions gives its offset and drift.</p>
    <table><tr><th>Node</th><th>Drift fitted</th><th>Drift true</th><th>Timing noise</th></tr>${Object.entries(s.clocks).map(([n, c]) =>
      `<tr><td>${esc(n)}</td><td>${c.drift_ppm.toFixed(4)} ppm</td><td>${(s.truth_drift_ppm[n] ?? 0).toFixed(4)} ppm</td><td>${c.rms_ns} ns</td></tr>`).join("")}</table>
    <p>Then aircraft held out of the fit are located by multilateration and compared with
    what they broadcast. Nodes a few km apart place nearby aircraft well and far ones poorly:</p>
    <table><tr><th>Aircraft range</th><th>Fixes</th><th>Median error</th></tr>${v.by_range.map((r) =>
      `<tr><td>${r.from_km}-${r.to_km ?? "∞"} km</td><td>${r.fixes}</td><td>${r.median_m >= 1000 ? (r.median_m / 1000).toFixed(1) + " km" : r.median_m + " m"}</td></tr>`).join("")}</table>`;

  function draw(t) {
    dyn.clearLayers();
    const rows = [];
    for (const a of d.aircraft) {
      const p = at(a.points, t);
      if (!p) continue;
      const trail = a.points.filter((q) => q[0] <= t && q[0] >= t - 60).map((q) => [q[1], q[2]]);
      trail.push([p.lat, p.lon]);
      L.polyline(trail, {color: "#2457c5", weight: 2, opacity: 0.5}).addTo(dyn);
      const icon = L.divIcon({className: "", iconSize: [20, 20], iconAnchor: [10, 10],
        html: `<svg width="20" height="20" viewBox="-10 -10 20 20" style="transform:rotate(${p.hdg.toFixed(0)}deg)">${PLANE}</svg>`});
      L.marker([p.lat, p.lon], {icon}).bindTooltip(`${a.callsign} · ${a.icao} · ${p.alt} ft`).addTo(dyn);
      rows.push([a, p, km(d.centre[0], d.centre[1], p.lat, p.lon)]);
    }
    rows.sort((x, y) => x[2] - y[2]);
    $("planes").innerHTML = "<tr><th>Callsign</th><th>ICAO</th><th>Altitude</th><th>Heading</th><th>Range</th></tr>" +
      rows.map(([a, p, r]) => `<tr><td><b>${esc(a.callsign)}</b></td><td><code>${esc(a.icao)}</code></td>
        <td>${p.alt.toLocaleString("en")} ft</td><td>${p.hdg.toFixed(0)}°</td><td>${r.toFixed(1)} km</td></tr>`).join("");
  }
  const player = new Player($("player"), end, draw, {speed: 5, speeds: [1, 5, 10, 20]});
  player.seek(end * 0.3);
  player.play();
})();
