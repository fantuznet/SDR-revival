// GPS panel: the sky (satellites heard on L1), each radio's clock error measured
// against GPS next to the ppm it runs with, and the latest position fix.
// Snapshots run by themselves on idle radios; the buttons ask for one now.
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>GPS</h2>
    <div class="card">
      <div class="muted small">GPS L1 (1575.42 MHz) on idle radios: satellites, each radio's clock
        error against GPS (a reference to a few parts per billion, no 10 MHz input needed) and the
        box's position. Receive only. An active GPS antenna needs the radio's bias tee
        (<code>gps: bias_tee: [radio]</code> in the stations file; the bladeRF x115 has none).</div>
      <div style="display:flex;gap:16px;flex-wrap:wrap;align-items:flex-start;margin-top:8px">
        <div id="gps-sky" aria-label="GPS sky view"></div>
        <div style="flex:1;min-width:280px">
          <div id="gps-fix" class="small"></div>
          <table id="gps-radios" style="margin-top:8px"></table>
          <div id="gps-note" class="small muted" style="margin-top:6px"></div>
          <div id="gps-msg" class="small" role="status" style="margin-top:6px"></div>
        </div>
      </div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, view = null, wasRunning = false;

  const ago = (t) => {
    if (!t) return "never";
    const s = Date.now() / 1000 - t;
    return s < 90 ? `${Math.round(s)} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`;
  };
  const sign = (v, d = 3) => (v >= 0 ? "+" : "") + v.toFixed(d);

  // Polar plot: zenith in the middle, horizon on the rim, north up.
  function sky(sats) {
    const R = 90, c = 100;
    const pos = (az, el) => {
      const r = (90 - Math.max(0, el)) / 90 * R, a = az * Math.PI / 180;
      return [c + r * Math.sin(a), c - r * Math.cos(a)];
    };
    let svg = `<svg width="200" height="200" viewBox="0 0 200 200" role="img" aria-label="satellites in the sky">
      <circle cx="${c}" cy="${c}" r="${R}" fill="none" style="stroke:var(--muted)"/>
      <circle cx="${c}" cy="${c}" r="${R * 2 / 3}" fill="none" style="stroke:var(--line)"/>
      <circle cx="${c}" cy="${c}" r="${R / 3}" fill="none" style="stroke:var(--line)"/>
      <line x1="${c}" y1="${c - R}" x2="${c}" y2="${c + R}" style="stroke:var(--line)"/>
      <line x1="${c - R}" y1="${c}" x2="${c + R}" y2="${c}" style="stroke:var(--line)"/>
      <text x="${c}" y="9" font-size="9" text-anchor="middle" style="fill:var(--muted)">N</text>
      <text x="196" y="${c + 3}" font-size="9" text-anchor="end" style="fill:var(--muted)">E</text>`;
    for (const s of sats || []) {
      const [x, y] = pos(s.azimuth, s.elevation);
      const fill = s.heard ? "var(--ok)" : "var(--card)";
      svg += `<g><title>PRN ${s.prn}: elevation ${s.elevation}°, azimuth ${s.azimuth}°${s.heard ? ", heard" : ", not heard"}</title>
        <circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="7" class="${s.heard ? "heard" : ""}" style="fill:${fill};stroke:var(--ok)"/>
        <text x="${x.toFixed(1)}" y="${(y + 3).toFixed(1)}" font-size="8" text-anchor="middle" style="fill:${s.heard ? "var(--card)" : "var(--ok)"}">${s.prn}</text></g>`;
    }
    svg += "</svg>";
    if (!sats || !sats.length) svg += '<div class="small muted" style="width:200px">The sky appears after a snapshot with an ephemeris (one position fix brings it) and a station location.</div>';
    return svg;
  }

  function clockCell(r) {
    if (r.measured_ppm === undefined || r.measured_ppm === null) return '<span class="muted">-</span>';
    const precise = r.method === "ephemeris";
    let s = `${sign(r.measured_ppm, precise ? 3 : 1)}${precise ? ` <span class="muted">± ${r.sigma_ppm < 0.001 ? "0.001" : r.sigma_ppm.toFixed(3)}</span>` : ' <span class="muted">(rough)</span>'}`;
    if (r.clock === "external") s += r.locked ? ' <span class="tag"><span class="dot ok"></span>locked</span>' : ' <span class="tag"><span class="dot fail"></span>not locked</span>';
    else if (precise && Math.abs(r.measured_ppm - (r.ppm || 0)) > 0.05) s += ` <span class="tag" title="the ppm: this radio runs with">uses ${sign(r.ppm || 0, 2)}</span>`;
    return s;
  }

  function render() {
    const v = view;
    if (!v) return;
    sdrbox.patch($("gps-sky"), sky(v.sky));
    const f = v.fix;
    const loc = v.location;
    let fix = f
      ? `<b>Position fix</b> ${f.lat.toFixed(6)}, ${f.lon.toFixed(6)}, ${Math.round(f.alt)} m · ${f.sats} satellites · spread ${f.spread_m} m · ${esc(f.device)} · ${ago(f.time)}${f.simulated ? ' <span class="tag">simulated</span>' : ""}`
      : '<b>Position fix</b> <span class="muted">none yet</span>';
    if (f && v.editable && !f.simulated) fix += ` <button data-gps-use="1" type="button">Use as station location</button>`;
    if (loc) fix += `<div class="muted">Station location: ${loc.lat.toFixed(5)}, ${loc.lon.toFixed(5)}</div>`;
    sdrbox.patch($("gps-fix"), fix);
    const run = v.running;
    const rows = (v.radios || []).map((r) => {
      const l = r.last || {};
      const heard = l.error ? `<span class="small">${esc(l.error)}</span>` : l.heard !== undefined ? `${l.heard}` : '<span class="muted">-</span>';
      const busy = run && run.device === r.name;
      const can = r.idle && !run;
      const why = r.why ? `<div class="small muted">${esc(r.why)}</div>` : "";
      let act = busy ? `<span class="small">${run.fix ? "fixing" : "listening"}… ${Math.round(run.seconds)} s</span> <button data-gps-cancel="1" type="button">Stop</button>`
        : `<button data-gps-snap="${esc(r.name)}" type="button" ${can ? "" : "disabled"}>Measure clock</button>
           <button data-gps-fix="${esc(r.name)}" type="button" ${can && v.gnss_sdr ? "" : "disabled"} title="${v.gnss_sdr ? "60 s of L1, then GNSS-SDR" : "needs GNSS-SDR (sdrbox extras install more-decoders)"}">Get position</button>`;
      if (r.method === "ephemeris" && !l.simulated && v.editable && r.clock !== "external" && Math.abs(r.measured_ppm - (r.ppm || 0)) > 0.05)
        act += ` <button data-gps-apply="${esc(r.name)}" type="button">Apply ${sign(r.measured_ppm, 3)} ppm</button>`;
      return `<tr><td>${esc(r.name)} <span class="muted small">${esc(r.driver)}${r.bias_tee ? ", bias tee" : ""}</span>${why}</td>
        <td>${heard}</td><td>${clockCell(r)}</td><td class="small" style="white-space:nowrap">${ago(l.time)}</td><td style="white-space:nowrap">${act}</td></tr>`;
    });
    sdrbox.patch($("gps-radios"), rows.length
      ? "<tr><th>Radio</th><th>Satellites</th><th>Clock (ppm)</th><th>Last</th><th></th></tr>" + rows.join("")
      : '<tr><td class="empty">No radio here reaches 1575.42 MHz (Airspy, HackRF, bladeRF or RTL-SDR).</td></tr>');
    const s = v.settings || {};
    const every = s.every_s ? `every ${Math.round(s.every_s / 60)} min on idle radios` : "only on demand";
    sdrbox.patch($("gps-note"), `Snapshots ${every}; fixes ${s.fix_every_s ? `every ${Math.round(s.fix_every_s / 3600)} h` : "on demand"} when 4+ satellites are heard.
      Ephemeris: ${v.simulated ? "made-up, for the current hour" : v.nav_files ? `${v.nav_files} file(s), newest ${ago(v.nav_newest)}` : "none yet (a position fix brings it; until then the clock is rough, ±1-2 ppm)"}.
      ${v.simulated ? '<span class="tag">simulated radios: made-up satellites</span>' : ""}`);
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/gps");
    if (!r.ok) return;
    const before = view && view.running;
    view = await r.json();
    // The capture the message announced is over: its result is in the table.
    if (before && !view.running && /…$/.test($("gps-msg").textContent)) $("gps-msg").textContent = "";
    render();
  }

  async function act(url, json, okText) {
    const r = await api(url, {method: "POST", json}).catch((e) => ({ok: false, statusText: e.message}));
    let msg = okText;
    if (!r.ok) { try { msg = (await r.json()).detail || r.statusText; } catch { msg = r.statusText; } }
    $("gps-msg").textContent = msg;
    await load();
  }

  box.addEventListener("click", async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.gpsSnap) await act("/api/gps/capture", {device: b.dataset.gpsSnap, fix: false}, `Listening on ${b.dataset.gpsSnap}…`);
    else if (b.dataset.gpsFix) await act("/api/gps/capture", {device: b.dataset.gpsFix, fix: true}, `Recording 60 s on ${b.dataset.gpsFix} for a fix…`);
    else if (b.dataset.gpsCancel) await act("/api/gps/cancel", {}, "Stopped.");
    else if (b.dataset.gpsApply) await act("/api/gps/apply-ppm", {device: b.dataset.gpsApply}, `ppm of ${b.dataset.gpsApply} written to the stations file.`);
    else if (b.dataset.gpsUse && view && view.fix) {
      const f = view.fix;
      const r = await api("/api/location", {method: "PUT", json: {lat: f.lat, lon: f.lon, alt: f.alt}}).catch((er) => ({ok: false, statusText: er.message}));
      $("gps-msg").textContent = r.ok ? "Station location set from the GPS fix." : (await r.json().catch(() => ({}))).detail || r.statusText;
      await load();
    }
  });

  sdrbox.panels.push({
    render(status) {
      const running = !!(status && status.gps && status.gps.running);
      // Fetch again when a capture starts or ends, else once a minute.
      if (running !== wasRunning || running || Date.now() - last > 60000) { wasRunning = running; return load(); }
    },
  });
})();
