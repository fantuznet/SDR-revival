// TDOA panel: a live map of the nodes, the reference transmitters and the
// track of fixes (newest strongest, with its 1-sigma ellipse), and the hunt
// mode switch. Drawn locally in SVG: no map tiles, so nothing leaves the LAN.
(() => {
  const {esc, api, hz} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2 style="margin-top:22px">TDOA</h2>
    <div class="card">
      <div class="row" style="align-items:center;gap:8px;flex-wrap:wrap">
        <span id="tdoa-state" class="small" style="flex:1"></span>
        <button id="tdoa-check">Check nodes</button>
        <button id="tdoa-run">Locate once</button>
        <button id="tdoa-hunt" class="primary">Start hunting</button>
      </div>
      <div id="tdoa-err" class="small" style="color:#c0392b"></div>
      <svg id="tdoa-map" viewBox="0 0 600 420" style="width:100%;max-width:720px;background:var(--bg,#fafafa);border:1px solid var(--line);border-radius:6px;margin-top:8px" role="img" aria-label="TDOA map"></svg>
      <div id="tdoa-last" class="small" style="margin-top:6px"></div>
      <div id="tdoa-nodes" class="small" style="margin-top:6px"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, state = null;

  // Local metres around the nodes' centre (equirectangular: fine over tens of km).
  function projector(points) {
    const lat0 = points.reduce((a, p) => a + p.lat, 0) / points.length;
    const lon0 = points.reduce((a, p) => a + p.lon, 0) / points.length;
    const k = Math.cos(lat0 * Math.PI / 180);
    const m = (p) => [(p.lon - lon0) * 111320 * k, (p.lat - lat0) * 111320];
    const xy = points.map(m);
    const xs = xy.map((p) => p[0]), ys = xy.map((p) => p[1]);
    let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    const pad = Math.max(300, 0.15 * Math.max(x1 - x0, y1 - y0));
    x0 -= pad; x1 += pad; y0 -= pad; y1 += pad;
    const s = Math.min(600 / (x1 - x0), 420 / (y1 - y0));
    const ox = (600 - (x1 - x0) * s) / 2, oy = (420 - (y1 - y0) * s) / 2;
    return {
      s, span: Math.max(x1 - x0, y1 - y0),
      at: (p) => { const [x, y] = m(p); return [ox + (x - x0) * s, 420 - oy - (y - y0) * s]; },
    };
  }

  function draw(res) {
    const svg = $("tdoa-map");
    const fixes = res.fixes.filter((f) => Number.isFinite(f.lat));
    const places = [...res.nodes, ...res.references];
    if (!places.length) { svg.innerHTML = '<text x="20" y="40" fill="currentColor">No nodes: check the nodes file.</text>'; return; }
    const pr = projector([...places, ...fixes.slice(-50)]);
    const out = [];
    // Track: older fixes fade.
    const track = fixes.slice(-50);
    if (track.length > 1) {
      out.push(`<polyline fill="none" stroke="#d62728" stroke-opacity=".35" stroke-width="1.5" points="${track.map((f) => pr.at(f).map((v) => v.toFixed(1)).join(",")).join(" ")}"/>`);
    }
    track.forEach((f, i) => {
      const [x, y] = pr.at(f);
      const o = 0.2 + 0.8 * (i + 1) / track.length;
      out.push(`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${i === track.length - 1 ? 6 : 3}" fill="#d62728" fill-opacity="${o.toFixed(2)}"><title>${esc(f.time || "")} ${f.lat.toFixed(5)}, ${f.lon.toFixed(5)}</title></circle>`);
    });
    const newest = track[track.length - 1];
    if (newest && newest.ellipse_m) {
      const [a, b, ang] = newest.ellipse_m;
      const [x, y] = pr.at(newest);
      out.push(`<ellipse cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" rx="${Math.max(2, a * pr.s).toFixed(1)}" ry="${Math.max(2, b * pr.s).toFixed(1)}" transform="rotate(${(-ang).toFixed(1)} ${x.toFixed(1)} ${y.toFixed(1)})" fill="#d62728" fill-opacity=".12" stroke="#d62728"/>`);
    }
    for (const n of res.nodes) {
      const [x, y] = pr.at(n);
      out.push(`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="currentColor"/><text x="${(x + 8).toFixed(1)}" y="${(y + 4).toFixed(1)}" font-size="12" fill="currentColor">${esc(n.name)}</text>`);
    }
    for (const r of res.references) {
      const [x, y] = pr.at(r);
      out.push(`<path d="M${x.toFixed(1)},${(y - 7).toFixed(1)} l6,11 h-12 z" fill="#ff7f0e"/><text x="${(x + 8).toFixed(1)}" y="${(y + 4).toFixed(1)}" font-size="12" fill="#ff7f0e">${esc(r.name)}</text>`);
    }
    // Scale bar: a round length about a fifth of the map.
    let bar = Math.pow(10, Math.floor(Math.log10(pr.span / 5)));
    for (const mult of [5, 2, 1]) if (bar * mult <= pr.span / 5) { bar *= mult; break; }
    out.push(`<path d="M12,405 h${(bar * pr.s).toFixed(1)}" stroke="currentColor" stroke-width="3"/><text x="${(16 + bar * pr.s).toFixed(1)}" y="409" font-size="11" fill="currentColor">${bar >= 1000 ? bar / 1000 + " km" : bar + " m"}</text>`);
    svg.innerHTML = out.join("");
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/tdoa?last=200");
    if (!r.ok) return;
    state = await r.json();
    sdrbox.patch($("tdoa-state"), `${state.hunting ? '<span class="tag">hunting</span> every ' + state.every + " s" : "Hunt mode off"}
      · ${esc(hz(state.freq))} · ${state.runs} runs this session${state.simulate ? ' · <span class="tag">simulated</span>' : ""}`);
    $("tdoa-hunt").textContent = state.hunting ? "Stop hunting" : "Start hunting";
    $("tdoa-run").disabled = state.hunting;
    $("tdoa-err").textContent = state.last_error ? "Last run: " + state.last_error : (state.error || "");
    draw(state);
    const f = state.fixes[state.fixes.length - 1];
    sdrbox.patch($("tdoa-last"), f ? `Latest: <b>${f.lat.toFixed(5)}, ${f.lon.toFixed(5)}</b> ${f.ellipse_m ? "±" + Math.round(f.ellipse_m[0]) + " m" : ""}
      ${f.ambiguous ? ' <span class="tag">ambiguous</span>' : ""}${f.error_m !== undefined ? ` · ${f.error_m} m from the simulated truth` : ""}
      · ${esc(f.time || "")} · <a href="https://www.openstreetmap.org/?mlat=${f.lat}&mlon=${f.lon}#map=15/${f.lat}/${f.lon}" target="_blank" rel="noopener">open in OpenStreetMap</a>`
      : '<span class="muted">No fixes yet: press Locate once, or start hunting.</span>');
  }

  // Node health on demand: it contacts every node (round trip, clock, radio).
  $("tdoa-check").onclick = async () => {
    $("tdoa-nodes").textContent = "Checking nodes...";
    const r = await api("/api/tdoa/nodes");
    if (!r.ok) { $("tdoa-nodes").textContent = "Cannot check the nodes: " + (await r.text()); return; }
    const rows = (await r.json()).nodes.map((n) => `<tr><td>${esc(n.name)}</td><td>${esc(n.mode)}</td>
      <td>${n.ok ? '<span class="tag">ok</span>' : '<span class="tag" style="background:#c0392b;color:#fff">fail</span>'}</td>
      <td>${n.rtt_ms !== undefined ? Math.round(n.rtt_ms) + " ms" : ""}</td>
      <td>${n.clock_offset_ms !== undefined ? (n.clock_offset_ms > 0 ? "+" : "") + n.clock_offset_ms.toFixed(1) + " ms" : ""}</td>
      <td>${esc(n.error || "")}</td></tr>`);
    sdrbox.patch($("tdoa-nodes"), `<table><tr><th>Node</th><th>How</th><th></th><th>Round trip</th><th>Clock vs this PC</th><th></th></tr>${rows.join("")}</table>`);
  };
  $("tdoa-hunt").onclick = async () => {
    await api(`/api/tdoa/hunt?on=${state && state.hunting ? "false" : "true"}`, {method: "POST"});
    load();
  };
  $("tdoa-run").onclick = async () => {
    $("tdoa-run").disabled = true;
    await api("/api/tdoa/run", {method: "POST"});
    setTimeout(load, 3000);
  };
  // Refresh on every dashboard update while hunting, otherwise every 30 s.
  sdrbox.panels.push({ render() { if (Date.now() - last > (state && state.hunting ? 5000 : 30000)) return load(); } });
})();
