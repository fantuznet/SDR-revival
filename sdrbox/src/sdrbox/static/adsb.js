// ADS-B receivers panel: every ADS-B station feeds one merged readsb (the
// map on :8078 reads it), and this panel puts the receivers side by side:
// message rate, aircraft, aircraft only one receiver heard, furthest range
// per direction (coverage of each antenna) and signal against the others
// on the same aircraft (sensitivity). Data: GET /api/adsb/compare (adsb.py).
(() => {
  const {esc, api, units} = sdrbox;
  const patch = (el, html) => (sdrbox.patch ? sdrbox.patch(el, html) : (el.innerHTML = html));
  const box = document.createElement("div");
  box.innerHTML = `<style>
    .adsbv { --s1:#257de0; --s2:#f47230; --s3:#00b894; --s4:#f2a600; --s5:#ee7fac; --s6:#008a17; --s7:#6a4ce2; --s8:#ec4647; }
    :root:not([data-theme="light"]) .adsbv { --s1:#338ced; --s2:#e76624; --s3:#00a888; --s4:#d28e05; --s5:#e24d8b; --s6:#0aac23; --s7:#9887ef; --s8:#eb6263; }
    .adsbv svg text { fill: var(--muted); font-size: 11px; paint-order: stroke; stroke: var(--card); stroke-width: 3px; }
    .adsbv .key { display:inline-block; width:12px; height:3px; border-radius:2px; vertical-align:middle; margin-right:5px; }
    .adsbv td.num { text-align:right; font-variant-numeric: tabular-nums; }
    .adsbv circle.hit { fill: transparent; }
    .adsbv circle.hit:hover { fill: currentColor; }
  </style>
  <h2>ADS-B receivers <span class="sub">all radios on one map, compared</span></h2>
  <div class="card adsbv" id="ab-card">
    <div class="small" id="ab-notes"></div>
    <div style="display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,560px),1fr));align-items:start;margin-top:8px">
      <div style="overflow:auto"><table id="ab-table" style="white-space:nowrap"></table>
        <div class="row small" style="margin-top:6px"><button id="ab-reset" style="flex:none" title="Start counting again, e.g. after changing an antenna">Reset comparison</button><span class="muted" id="ab-since"></span></div>
      </div>
      <figure style="margin:0">
        <svg id="ab-polar" viewBox="-190 -190 380 380" role="img" aria-label="Furthest aircraft position per direction, per receiver" style="width:100%;max-width:380px;display:block;margin:auto"></svg>
        <figcaption class="small muted" id="ab-legend" style="text-align:center"></figcaption>
      </figure>
    </div>
  </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  // Colour follows the receiver's name (its place in the stations file),
  // never its rank, so a receiver keeps its colour when others stop.
  const colourOf = (rep, name) => {
    const order = [...(rep.stations || [])];
    for (const r of rep.receivers) if (!order.includes(r.name)) order.push(r.name);
    return `var(--s${(order.indexOf(name) % 8) + 1})`;
  };
  let last = 0, rep = null, live = new Set();
  const LIVE = ["running", "starting", "restarting"];

  const far = (km) => (km == null ? "–" : units.num(km, 0));
  const fmt = (v, d = 0) => (v === null || v === undefined ? "–" : Number(v).toFixed(d));
  const pct = (v) => `${Math.round((v || 0) * 100)}%`;

  function polar(rep) {
    const rows = rep.receivers;
    const R = 150;
    const all = [...rows.flatMap((r) => r.sectors_km), ...rep.merged.sectors_km];
    const {name: unit, km: unitKm} = units.far;
    const top = Math.max(50, ...all) / unitKm;
    const step = top > 300 ? 100 : top > 120 ? 50 : 25;
    const scaleMax = Math.ceil(top / step) * step;
    const k = R / scaleMax / unitKm;
    const deg = rep.sector_deg;
    const pt = (i, km) => {
      const a = ((i + 0.5) * deg - 90) * Math.PI / 180;
      return [Math.cos(a) * km * k, Math.sin(a) * km * k];
    };
    let svg = "", labels = "";
    for (let n = step; n <= scaleMax; n += step) {
      const r = n * R / scaleMax;
      svg += `<circle r="${r}" fill="none" stroke="var(--line)" stroke-width="1"/>`;
      labels += `<text x="3" y="${-r - 2}">${n} ${unit}</text>`;
    }
    for (const [lab, x, y] of [["N", 0, -R - 16], ["E", R + 12, 4], ["S", 0, R + 22], ["W", -R - 12, 4]])
      labels += `<text x="${x}" y="${y}" text-anchor="middle">${lab}</text>`;
    const shape = (secs, attrs) => {
      const p = secs.map((km, i) => pt(i, km).map((v) => v.toFixed(1)).join(",")).join(" ");
      return `<polygon points="${p}" ${attrs}/>`;
    };
    svg += shape(rep.merged.sectors_km, `fill="var(--line)" fill-opacity="0.35" stroke="var(--muted)" stroke-width="1" stroke-dasharray="3 3"`);
    for (const r of rows) {
      const c = colourOf(rep, r.name);
      svg += shape(r.sectors_km, `fill="none" stroke="${c}" stroke-width="2" stroke-linejoin="round"`);
      svg += r.sectors_km.map((km, i) => {
        if (!km) return "";
        const [x, y] = pt(i, km);
        return `<circle class="hit" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" style="color:${c}"><title>${esc(r.name)}: ${units.dist(km, 0)}, bearing ${i * deg}–${(i + 1) * deg}°</title></circle>`;
      }).join("");
    }
    return svg + labels;  // labels last, with a halo, over the lines
  }

  function draw(res) {
    rep = res;
    const hub = res.hub || {};
    const mapUrl = `${location.protocol}//${location.hostname}:${hub.map_port || 8078}/`;
    const hubText = {
      running: `merged readsb running: Beast on port ${hub.beast_port}, input for other feeders on ${hub.beast_in}`,
      simulated: "simulated radios: made-up aircraft, to show how the comparison looks",
      none: "each station decodes by itself; the box's map page shows them together",
      idle: "merged readsb starts with the first ADS-B station",
      restarting: "merged readsb is restarting",
      problem: (hub.detail && hub.detail.problem) || "merged readsb has a problem",
    }[hub.state] || "";
    const map = res.map || {};
    const mapText = hub.state === "none"  // Windows: no Beast for a map container
      ? `<a href="/map" style="color:inherit">open the map</a>`
      : map.state === "off"
      ? `<span class="muted">no map on port ${esc(map.port)} (sudo scripts/06-adsb.sh starts it)</span>`
      : `<a href="${esc(mapUrl)}" target="_blank" rel="noopener" style="color:inherit">open the map</a>`;
    const notes = [`<div>${esc(hubText)} · ${mapText}</div>`];
    if (map.problem) notes.push(`<div class="warn-text">Map: ${esc(map.problem)}</div>`);
    for (const r of res.receivers) {
      if (Number.isFinite(r.high_noise_dbfs)) {
        notes.push(`<div class="warn-text">${esc(r.name)} has high noise at 1090 MHz (${fmt(r.high_noise_dbfs, 1)} dBFS). Try lower RTL-SDR gain and compare messages per second.</div>`);
      }
    }
    const running = (res.stations || []).filter((n) => live.has(n));
    if (!res.receivers.length && running.length) {
      notes.push(`<div class="muted">Counting again: ${esc(running.join(", "))} ${running.length > 1 ? "show up" : "shows up"} with ${running.length > 1 ? "their" : "its"} next aircraft messages.</div>`);
    } else if (!res.receivers.length) {
      notes.push(`<div class="muted">No ADS-B station is running. Start Aircraft (ADS-B) on two or more radios (RTL-SDR, Airspy, HackRF, bladeRF): each decodes on its own and all of them feed the one map.</div>`);
    } else if (res.receivers.length === 1) {
      notes.push(`<div class="muted">One receiver running: start ADS-B on a second radio to compare antennas, directions and sensitivity.</div>`);
    }
    if (!res.has_location) notes.push(`<div class="muted">No <code>location:</code> in the stations file, so no ranges.</div>`);
    patch($("ab-notes"), notes.join(""));
    const head = `<tr><th>Receiver</th><th title="Its own Beast port, to look at this radio alone">Port</th><th class="num">msg/s</th><th class="num" title="Heard in the last minute (with a position)">Now</th><th class="num" title="Different aircraft in the window">Seen</th><th class="num" title="Aircraft no other receiver heard">Only here</th><th class="num">Max ${units.far.name}</th><th class="num" title="Median signal on the same aircraft, against the other receivers' average">Signal</th></tr>`;
    const rows = res.receivers.map((r) => `<tr>
      <td><span class="key" style="background:${colourOf(res, r.name)}"></span>${esc(r.name)}</td>
      <td class="small">${esc((res.ports || {})[r.name] ?? "")}</td>
      <td class="num">${fmt(r.msg_rate)}</td>
      <td class="num">${r.aircraft} <span class="muted">(${r.positions})</span></td>
      <td class="num">${r.seen} <span class="muted">${res.receivers.length > 1 ? pct(r.share_of_all) : ""}</span></td>
      <td class="num">${res.receivers.length > 1 ? `${r.only} <span class="muted">${pct(r.only_share)}</span>` : "–"}</td>
      <td class="num">${res.has_location ? far(r.max_km) : "–"}</td>
      <td class="num" title="${r.signal_n} comparisons on shared aircraft">${r.signal_db === null ? "–" : `${r.signal_db > 0 ? "+" : ""}${fmt(r.signal_db, 1)} dB`}</td></tr>`).join("");
    const m = res.merged;
    const merged = res.receivers.length > 1 ? `<tr><td><b>All merged</b></td><td class="small">${esc(hub.beast_port ?? "")}</td><td class="num">${fmt(m.msg_rate)}</td><td class="num">${m.aircraft}</td>
      <td class="num">${m.seen} <span class="muted small" title="Best single receiver">(best ${m.best_single})</span></td><td></td><td class="num">${res.has_location ? far(m.max_km) : "–"}</td><td></td></tr>` : "";
    patch($("ab-table"), res.receivers.length ? head + rows + merged : "");
    const mins = Math.round(res.window_s / 60);
    $("ab-since").textContent = ` window ${mins} min, counting since ${new Date(res.since * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"})}`;
    // Right after a reset the receivers are not counted yet: keep the empty rings.
    $("ab-polar").innerHTML = res.has_location && (res.receivers.length || running.length) ? polar(res) : "";
    $("ab-legend").innerHTML = res.has_location && res.receivers.length
      ? "Furthest position per 15° direction · " + res.receivers.map((r) => `<span style="white-space:nowrap"><span class="key" style="background:${colourOf(res, r.name)}"></span>${esc(r.name)}</span>`).join(" ") +
        (res.receivers.length > 1 ? ` <span style="white-space:nowrap"><span class="key" style="background:var(--muted)"></span>all merged (shaded)</span>` : "")
      : "";
  }

  async function load(force) {
    if (!force && Date.now() - last < 4000) return;
    last = Date.now();
    try {
      const r = await api("/api/adsb/compare");
      if (r.ok) draw(await r.json());
    } catch (e) { /* login form shown, or offline */ }
  }
  $("ab-reset").addEventListener("click", async () => {
    await api("/api/adsb/compare/reset", {method: "POST"});
    load(true);
  });
  sdrbox.panels.push({render: (status) => {
    if (status && status.stations) live = new Set(status.stations.filter((x) => LIVE.includes(x.state)).map((x) => x.name));
    load(false);
  }});
})();
