// Radio log panel: WSPR spots per band and recent decodes, APRS stations with
// distance, path and weather, and a small polar plot of where the APRS stations are.
(() => {
  const {esc, api, units} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>WSPR and APRS <span class="sub">spots, bands and stations heard</span></h2>
    <div class="card">
      <div class="muted small" id="rl-note"></div>
      <div id="rl-body" hidden>
      <h3>WSPR bands</h3><table id="rl-bands"></table>
      <h3>Latest WSPR spots</h3><table id="rl-spots"></table>
      <h3>APRS stations</h3>
      <div style="display:flex;gap:16px;flex-wrap:wrap"><div id="rl-polar"></div><table id="rl-aprs"></table></div>
      </div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0;
  const utc = (t) => new Date(t * 1000).toISOString().slice(11, 16);

  // Stations as dots around the antenna: bearing is the angle, distance the radius.
  function polar(rows) {
    const pts = rows.filter((s) => s.km !== undefined && s.bearing !== undefined);
    if (!pts.length) return "";
    const size = 180, c = size / 2, max = Math.max(...pts.map((s) => s.km), 1);
    const dots = pts.map((s) => {
      const r = (s.km / max) * (c - 8), a = (s.bearing - 90) * Math.PI / 180;
      return `<circle cx="${(c + r * Math.cos(a)).toFixed(1)}" cy="${(c + r * Math.sin(a)).toFixed(1)}" r="3"><title>${esc(s.call)} ${units.dist(s.km, 0)}</title></circle>`;
    }).join("");
    return `<svg width="${size}" height="${size}" role="img" aria-label="APRS stations around the antenna">
      <circle cx="${c}" cy="${c}" r="${c - 8}" fill="none" style="stroke:var(--muted)"/><circle cx="${c}" cy="${c}" r="${(c - 8) / 2}" fill="none" style="stroke:var(--line)"/>
      <text x="${c}" y="10" font-size="9" text-anchor="middle" style="fill:var(--muted)">N</text><text x="${size - 4}" y="${c + 3}" font-size="9" text-anchor="end" style="fill:var(--muted)">${units.dist(max, 0)}</text><g style="fill:var(--accent)">${dots}</g></svg>`;
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/radiolog");
    if (!r.ok) return;
    const res = await r.json();
    $("rl-body").hidden = !res.available;
    $("rl-note").className = res.available ? "muted small" : "empty";
    // An older server sends its reason in lower case.
    if (!res.available) { const why = String(res.why || ""); $("rl-note").textContent = why.charAt(0).toUpperCase() + why.slice(1); return; }
    const w = res.wspr, a = res.aprs, km = units.far.name;
    $("rl-note").innerHTML = `WSPR from <code>${esc(res.wspr_log)}</code>, APRS from <code>${esc(res.aprs_log)}</code>.`;
    const bands = w ? Object.entries(w.bands) : [];
    $("rl-bands").innerHTML = bands.length
      ? "<tr><th>Band</th><th>Spots</th><th>Stations</th><th>Farthest</th><th>Best " + km + "/W</th><th>Day / night / greyline</th></tr>" +
        bands.map(([b, s]) => `<tr><td>${esc(b)}</td><td>${s.spots}</td><td>${s.stations}</td>
          <td>${esc(s.farthest.tx_call)} ${units.dist(s.farthest.km, 0)}</td><td>${units.num(s.best_km_per_w.km_per_w, 0)}</td>
          <td class="small">${s.light.day || 0} / ${s.light.night || 0} / ${s.light.greyline || 0}</td></tr>`).join("")
      : `<tr><td class="empty">${w ? "Set --wspr-locator for distances." : "No WSPR log yet."}</td></tr>`;
    $("rl-spots").innerHTML = w && w.recent.length
      ? "<tr><th>UTC</th><th>Band</th><th>Call</th><th>Locator</th><th>SNR</th><th>dBm</th><th>" + km + "</th></tr>" +
        w.recent.map((s) => `<tr><td>${utc(s.time)}</td><td>${esc(s.band)}</td><td>${esc(s.call)}</td><td>${esc(s.locator)}</td>
          <td>${s.snr ?? ""}</td><td>${s.dbm}</td><td>${s.km == null ? "" : units.num(s.km)}</td></tr>`).join("")
      : "";
    $("rl-aprs").innerHTML = a && a.table.length
      ? "<tr><th>Station</th><th>Packets</th><th>Heard</th><th>" + km + "</th><th>Weather</th></tr>" +
        a.table.map((s) => {
          const wx = s.weather ? [s.weather.temp_c !== undefined ? `${s.weather.temp_c} °C` : "", s.weather.pressure_hpa ? `${s.weather.pressure_hpa} hPa` : "", s.weather.wind_kmh !== undefined ? units.speed(s.weather.wind_kmh) : ""].filter(Boolean).join(", ") : "";
          return `<tr><td>${esc(s.call)}</td><td>${s.packets}</td><td class="small">${s.direct} direct, ${s.digipeated} digi</td>
            <td>${s.km !== undefined ? units.num(s.km, 1) : ""}</td><td class="small">${esc(wx)}</td></tr>`;
        }).join("")
      : `<tr><td class="empty">${a ? "No APRS stations yet." : "No APRS log yet."}</td></tr>`;
    $("rl-polar").innerHTML = a ? polar(a.table) : "";
  }

  sdrbox.panels.push({ render() { if (Date.now() - last > 30000) return load(); } });
})();
