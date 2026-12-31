// GPS panel: the sky (satellites heard on L1), each radio's clock error measured
// against GPS next to the ppm it runs with, and the latest position fix.
// Snapshots run by themselves on idle radios; the buttons ask for one now.
(() => {
  const {esc, api, units} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<style>#gps-radios td { vertical-align: middle; }</style>
    <h2>GPS</h2>
    <div class="card">
      <div class="muted small">Use an idle radio on GPS L1 (1575.42 MHz) to check its clock or find the station.
        Power an active antenna externally or with a compatible bias tee.
        Check the radio and GPS <code>bias_tee</code> settings before connecting an antenna. Explicit off wins.</div>
      <div style="display:flex;gap:16px;flex-wrap:wrap;align-items:flex-start;margin-top:8px">
        <div id="gps-sky" aria-label="GPS sky view"></div>
        <div style="flex:1 1 420px;min-width:0">
          <div id="gps-fix" class="small"></div>
          <div id="gps-moving" class="small" style="margin-top:8px"></div>
          <div style="overflow-x:auto"><table id="gps-radios" style="margin-top:8px"></table></div>
          <div id="gps-note" class="small muted" style="margin-top:6px"></div>
          <div id="gps-msg" class="small" role="status" style="margin-top:6px"></div>
        </div>
      </div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, view = null, wasRunning = false;
  let locationPolicy = null, generation = 0;
  const fixSeconds = () => Number(view?.settings?.fix_seconds) || 60;

  // Six characters are a square of about 5 km, the eight of the tooltip one of 500 m.
  const square = ({lat, lon}) => `<abbr title="${sdrboxPlace.locator(lat, lon, 8)}">${sdrboxPlace.locator(lat, lon)}</abbr>`;
  const ago = (t) => {
    if (!t) return "never";
    const age = Date.now() / 1000 - t;
    if (!Number.isFinite(age) || age < -60) return "check clock";
    const s = Math.max(0, age);
    return s < 90 ? `${Math.round(s)} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`;
  };
  // A snapshot can disagree with the saved station without proving motion.
  // This comparison never writes a location, starts a capture or keeps a track.
  function offsetNote(v) {
    const f = v.fix, loc = v.location;
    if (!loc || moving?.on || v.location_from_fix || v.simulated || f?.simulated) return "";
    const saved = "The station stays at its saved location.";
    if (!f || v.fix_failure) return `No current fix to compare. ${saved}`;
    const age = Date.now() / 1000 - f.time;
    if (!Number.isFinite(f.time) || age < -60 || age > 600)
      return `Check the fix time or get a fresh position before comparing. ${saved}`;
    const metres = 1000 * sdrboxPlace.distanceKm([f.lat, f.lon], [loc.lat, loc.lon]);
    if (metres < 100) return `GPS within ${units.tall(100)} of the saved station.`;
    return `GPS offset ${units.near(metres)}. Check the fix and antenna position. ${saved}`;
  }
  // A car, a boat, a camper: the place follows the GPS all the time (docs/gps.md).
  let moving = null, movingAt = 0;
  function movingRow() {
    if (!moving) return;
    const m = moving;
    let now = "";
    if (m.on) {
      const here = Number.isFinite(m.lat) ? `${m.lat.toFixed(4)}, ${m.lon.toFixed(4)}` : "no place yet";
      const from = {gpsd: "by GPS", radio: "by a radio's fix", saved: "the saved position", last: "the last place"}[m.source] || "";
      const sure = m.fresh && Number.isFinite(m.sure_m) ? `, within ${units.tall(m.sure_m)}` : "";
      const old = !m.fresh && Number.isFinite(m.age_s) ? `, last fix ${ago(Date.now() / 1000 - m.age_s)}` : "";
      now = `<div><b>${m.moving ? "Under way" : "Standing"}</b> at ${here}, ${from}${sure}${old}.${
        m.moving ? " The reception map, surveys and comparisons count nothing until it has stood still for ten minutes." : ""}</div>`;
      if (m.why) now += `<div class="muted">${esc(m.why)}</div>`;
    } else now = `<div class="muted">For a car, a boat or a camper: the place follows a GPS receiver on ${esc(m.gpsd)}. Nothing is sent and no track is kept.</div>`;
    sdrbox.patch($("gps-moving"), `<label><input type="checkbox" id="gps-moves" ${m.on ? "checked" : ""} ${m.editable ? "" : "disabled"}> This station moves</label>${
      !m.editable && m.reason ? ` <span class="muted">(${esc(m.reason)})</span>` : ""}${now}`);
  }
  async function loadMoving() {
    movingAt = Date.now();
    const r = await api("/api/moving").catch(() => null);
    if (r?.ok) { moving = await r.json(); movingRow(); }
  }
  const sign = (v, d = 3) => (v >= 0 ? "+" : "") + v.toFixed(d);

  // Polar plot: zenith in the middle, horizon on the rim, north up.
  function sky(v) {
    let sats = v.sky || [], device = v.sky_device, time = v.sky_time;
    const snapshot = (name) => v.radios?.find((r) => r.name === name)?.last;
    // The first fix can yield GSV angles before we have an ephemeris for
    // predicted satellites. This view is deliberately separate from survey
    // statistics, which also need to count satellites the receiver missed.
    const gsv = !sats.length && !v.fix_failure && v.fix && snapshot(v.fix.device)?.fix?.satellites;
    if (gsv?.length) {
      device = v.fix.device;
      time = v.fix.time;
      sats = gsv.map((s) => ({...s, heard: s.cn0_dbhz > 0}));
    }
    const levels = new Map((snapshot(device)?.satellites || []).map((s) => [s.prn, s.cn0_dbhz]));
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
      <text x="196" y="${c + 3}" font-size="9" text-anchor="end" style="fill:var(--muted)">E</text>
      ${[30, 60].map((el) => { const [x, y] = pos(45, el); return `<text x="${x.toFixed(1)}" y="${(y + 3).toFixed(1)}" font-size="8" text-anchor="middle" style="fill:var(--muted)">${el}°</text>`; }).join("")}`;
    for (const s of sats || []) {
      if (![s.prn, s.azimuth, s.elevation].every(Number.isFinite)) continue;
      const [x, y] = pos(s.azimuth, s.elevation);
      const fill = s.heard ? "var(--ok)" : "var(--card)";
      const level = gsv ? s.cn0_dbhz : levels.get(s.prn);
      const signal = Number.isFinite(level) ? `, C/N₀ ${level.toFixed(1)} dB-Hz` : "";
      svg += `<g><title>PRN ${s.prn}: elevation ${s.elevation}°, azimuth ${s.azimuth}°${s.heard ? ", heard" : ", not heard"}${signal}</title>
        <circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="7" class="${s.heard ? "heard" : ""}" style="fill:${fill};stroke:var(--ok)"/>
        <text x="${x.toFixed(1)}" y="${(y + 3).toFixed(1)}" font-size="8" text-anchor="middle" style="fill:${s.heard ? "var(--card)" : "var(--ok)"}">${s.prn}</text></g>`;
    }
    svg += "</svg>";
    if (!sats.length) svg += '<div class="small muted" style="width:200px">Get a position fix, then measure the clock for a sky prediction.</div>';
    else svg += `<div class="small muted" style="width:200px">${esc(device)} · ${ago(time)}<br>${gsv ? "NMEA GSV · receiver view" : "Predicted sky"}</div>`;
    return svg;
  }

  function clockCell(r) {
    if (!Number.isFinite(r.measured_ppm)) return '<span class="muted">-</span>';
    const precise = r.method === "ephemeris";
    let s = sign(r.measured_ppm, precise ? 3 : 1);
    if (!precise) return s + (r.clock === "external" ? ' (rough, lock unknown)' : ' (rough)');
    if (Number.isFinite(r.sigma_ppm)) s += ` <span class="muted">${r.sigma_ppm < 0.001 ? "σ &lt;0.001" : "± " + r.sigma_ppm.toFixed(3)}</span>`;
    if (r.clock === "external") s += r.locked ? ' <span class="tag"><span class="dot ok"></span>within tolerance</span>' : ' <span class="tag"><span class="dot fail"></span>outside tolerance</span>';
    else if (Math.abs(r.measured_ppm - (r.ppm || 0)) > 0.05) s += ` <span class="tag" title="the ppm: this radio runs with">uses ${sign(r.ppm || 0, 2)}</span>`;
    return s;
  }

  function render() {
    const v = view;
    if (!v) return;
    sdrbox.patch($("gps-sky"), sky(v));
    const f = v.fix;
    const loc = v.location;
    let fix = '<b>Position fix</b> <span class="muted">none yet</span>';
    if (f) {
      fix = `<b>${v.fix_failure ? "Previous fix" : "Position fix"}</b> ${f.lat.toFixed(6)}, ${f.lon.toFixed(6)}, ${square(f)}, ${units.tall(f.alt)} · ${esc(f.device)} · ${ago(f.time)}`;
      if (f.simulated) fix += ' <span class="tag">simulated</span>';
      const quality = [esc(f.sats) + " satellites"];
      if (f.source === "nmea-gga") quality.push("NMEA GGA");
      if (Number.isFinite(f.fixes)) quality.push(f.fixes === 1 ? "single reading" : `${f.fixes} readings`);
      if (f.fixes > 1 && Number.isFinite(f.spread_m)) quality.push(`spread ${units.miles ? units.near(f.spread_m) : `${f.spread_m} m`}`);
      if (Number.isFinite(f.hdop)) quality.push(`<abbr title="Horizontal dilution of precision. Lower is better.">HDOP</abbr> ${f.hdop}`);
      fix += `<div>${quality.join(" · ")}</div>`;
      if (locationPolicy?.editable && !v.simulated && !f.simulated && !v.fix_failure)
        fix += ' <button data-gps-use="1" type="button">Use as station location</button>';
      else if (locationPolicy?.reason && !v.simulated && !f.simulated)
        fix += `<div class="muted">${esc(locationPolicy.reason)}</div>`;
    }
    const failure = v.fix_failure;
    if (failure) fix += `<div><b>Last attempt failed</b> · ${esc(failure.device)} · ${ago(failure.time)} · ${esc(failure.why)}</div>`;
    if (loc) {
      const map = v.location_from_fix ? "" : ` · <a href="${sdrboxNav.href("spectrum")}#p-rf-map">Open RF map</a>`;
      fix += `<div class="muted">${v.location_from_fix ? "Clock reference only" : "Station location"}: ${loc.lat.toFixed(5)}, ${loc.lon.toFixed(5)}, ${square(loc)}${map}</div>`;
      const note = offsetNote(v);
      if (note) fix += `<div id="gps-offset">${esc(note)}</div>`;
    }
    sdrbox.patch($("gps-fix"), fix);
    const run = v.running;
    const rows = (v.radios || []).map((r) => {
      const l = r.last || {};
      const heard = l.error ? `<span class="small">${esc(l.error)}</span>` : l.heard !== undefined ? esc(l.heard) : '<span class="muted">-</span>';
      const busy = run && run.device === r.name;
      const can = r.idle && !run;
      let why = r.why ? `<div class="small muted">${esc(r.why)}</div>` : "";
      if (r.bias_warning)
        why += `<div class="small"><b>Check antenna power.</b> ${esc(r.bias_warning)}</div>`;
      else if (typeof r.radio_bias_tee === "boolean" && r.radio_bias_tee !== r.bias_tee)
        why += `<div class="small"><b>Check antenna power.</b> GPS requests bias ${r.bias_tee ? "on" : "off"}, radio default ${r.radio_bias_tee ? "on" : "off"}.</div>`;
      let act = busy ? `<span class="small">${run.fix ? "fixing" : "listening"}… ${Math.round(run.seconds)} s</span> <button data-gps-cancel="${esc(run.id || "")}" type="button" ${run.id ? "" : "disabled"}>Stop</button>`
        : `<button data-gps-snap="${esc(r.name)}" type="button" ${can ? "" : "disabled"}>Measure clock</button>
           <button data-gps-fix="${esc(r.name)}" type="button" ${can && v.gnss_sdr ? "" : "disabled"} title="${v.gnss_sdr ? fixSeconds() + " s of L1, then GNSS-SDR" : "needs GNSS-SDR (sdrbox extras install more-decoders)"}">Get position</button>`;
      if (r.method === "ephemeris" && !l.simulated && !v.simulated && v.editable && r.clock !== "external" && Math.abs(r.measured_ppm - (r.ppm || 0)) > 0.05) {
        if (r.apply_receipt && r.idle && !busy)
          act += ` <button data-gps-apply="${esc(r.name)}" data-receipt="${esc(r.apply_receipt)}" type="button">Apply ${sign(r.measured_ppm, 3)} ppm</button>`;
        else if (can)
          why += '<div class="small muted">Applying requires a fresh precise measurement on this radio with a serial number.</div>';
      }
      return `<tr><td>${esc(r.name)} <span class="muted small">${esc(r.driver)}${r.bias_tee ? ", bias tee" : ""}</span>${why}</td>
        <td>${heard}</td><td>${clockCell(r)}</td><td class="small" style="white-space:nowrap">${ago(l.time)}</td><td style="white-space:nowrap">${act}</td></tr>`;
    });
    sdrbox.patch($("gps-radios"), rows.length
      ? "<tr><th>Radio</th><th>Satellites</th><th>Clock (ppm)</th><th>Last</th><th></th></tr>" + rows.join("")
      : '<tr><td class="empty">No radio here reaches 1575.42 MHz (Airspy, HackRF, bladeRF or RTL-SDR).</td></tr>');
    const s = v.settings || {};
    const automatic = s.enabled && s.every_s;
    const every = automatic ? `every ${Math.round(s.every_s / 60)} min on idle radios` : "only on demand";
    const fixPolicy = !v.gnss_sdr ? "Install GNSS-SDR for position fixes." : automatic && s.fix_every_s
      ? `Position fixes every ${Math.round(s.fix_every_s / 3600)} h when 4+ satellites are heard.` : "Position fixes on demand.";
    sdrbox.patch($("gps-note"), `Snapshots ${every}. ${fixPolicy}
      Ephemeris: ${v.simulated ? "made-up, for the current hour" : v.nav_files ? `${v.nav_files} file(s), newest ${ago(v.nav_newest)}` : "none yet (a position fix brings it; until then the clock is rough, ±1-2 ppm)"}.
      ${v.simulated ? '<span class="tag">simulated radios: made-up satellites</span>' : ""}`);
  }

  async function load() {
    last = Date.now();
    const request = ++generation;
    const r = await api("/api/gps");
    if (!r.ok) return;
    const next = await r.json();
    // The RF map can save to the dashboard location file even when station
    // configuration edits are disabled. Ask its endpoint before offering a save.
    if (next.fix && !next.fix.simulated && !next.simulated && !next.fix_failure &&
        (!locationPolicy || next.fix.time !== view?.fix?.time)) {
      const policy = await api("/api/location").then((res) => res.ok ? res.json() : null).catch(() => null);
      if (request === generation) locationPolicy = policy;
    }
    if (request !== generation) return;
    const before = view && view.running;
    view = next;
    // The capture the message announced is over: its result is in the table.
    if (before && !view.running && /…$/.test($("gps-msg").textContent)) $("gps-msg").textContent = "";
    render();
  }

  async function act(url, json, okText) {
    const r = await api(url, {method: "POST", json}).catch((e) => ({ok: false, statusText: e.message}));
    let msg = okText;
    const said = r.json ? await r.json().catch(() => ({})) : {};
    if (!r.ok) msg = said.detail || r.statusText;
    else if (said.note) msg += " " + said.note;
    $("gps-msg").textContent = msg;
    await load();
  }

  box.addEventListener("click", async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.gpsSnap) await act("/api/gps/capture", {device: b.dataset.gpsSnap, fix: false}, `Listening on ${b.dataset.gpsSnap}…`);
    else if (b.dataset.gpsFix) await act("/api/gps/capture", {device: b.dataset.gpsFix, fix: true}, `Recording ${fixSeconds()} s on ${b.dataset.gpsFix} for a fix…`);
    else if (b.dataset.gpsCancel) await act("/api/gps/cancel", {id: b.dataset.gpsCancel}, "Stopped.");
    else if (b.dataset.gpsApply) await act("/api/gps/apply-ppm", {device: b.dataset.gpsApply, receipt: b.dataset.receipt}, `ppm of ${b.dataset.gpsApply} written to the stations file.`);
    else if (b.dataset.gpsUse && locationPolicy?.editable && view?.fix && !view.fix_failure && !view.fix.simulated && !view.simulated) {
      const f = view.fix;
      const r = await api("/api/location", {method: "PUT", json: {lat: f.lat, lon: f.lon, alt: f.alt}}).catch((er) => ({ok: false, statusText: er.message}));
      const said = r.json ? await r.json().catch(() => ({})) : {};
      $("gps-msg").textContent = r.ok ? ["Station location set from the GPS fix.", (said.receiving || {}).after_restart, said.note].filter(Boolean).join(" ") : said.detail || r.statusText;
      if (!r.ok) locationPolicy = null;
      await load();
    }
  });

  box.addEventListener("change", async (e) => {
    if (e.target.id !== "gps-moves") return;
    const r = await api("/api/moving", {method: "PUT", json: {on: e.target.checked}}).catch((er) => ({ok: false, statusText: er.message}));
    const said = r.json ? await r.json().catch(() => ({})) : {};
    if (r.ok) moving = said;
    else $("gps-msg").textContent = said.detail || r.statusText;
    movingRow();
    if (moving) $("gps-moves").checked = moving.on;  // a refusal takes the tick back
  });

  sdrbox.panels.push({
    render(status) {
      if (Date.now() - movingAt > (moving?.on ? 5000 : 60000)) loadMoving();
      const running = !!(status && status.gps && status.gps.running);
      // Fetch again when a capture starts or ends, else once a minute.
      if (running !== wasRunning || running || Date.now() - last > 60000) { wasRunning = running; return load(); }
    },
  });
})();
