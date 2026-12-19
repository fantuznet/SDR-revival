// Sensors panel: one card per ISM sensor rtl_433 hears (temperature, humidity,
// pressure, wind, rain, power, battery...), with min/max, the trend over the
// last hour and a small chart. Sensors can be named or hidden.
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Sensors <span class="sub">ISM sensors rtl_433 hears</span></h2>
    <div class="card">
      <div class="row" style="margin-top:0;align-items:center;flex-wrap:wrap">
        <select id="sn-window" aria-label="Time window" style="flex:none;min-width:9em">
          <option value="1h">Last hour</option><option value="24h" selected>Last 24 hours</option>
          <option value="7d">Last 7 days</option><option value="30d">Last 30 days</option></select>
        <label class="small"><input type="checkbox" id="sn-all"> Passers-by and tyre sensors</label>
        <label class="small"><input type="checkbox" id="sn-hidden"> Hidden sensors</label>
        <span class="muted small" id="sn-info" style="margin-left:auto"></span>
      </div>
      <div id="sn-grid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:10px;margin-top:10px"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, editing = null;
  const ago = (t) => {
    const s = Math.max(0, Date.now() / 1000 - t);
    return s < 90 ? `${Math.round(s)} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 129600 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`;
  };
  const fmt = (m) => `${Number(m.value).toLocaleString(undefined, {maximumFractionDigits: 1})}${m.unit && !m.unit.startsWith("°") ? " " : ""}${esc(m.unit)}`;
  const arrow = (d) => d === undefined ? "" : Math.abs(d) < 0.05 ? " →" : d > 0 ? ` ↑${d.toFixed(1)}` : ` ↓${Math.abs(d).toFixed(1)}`;

  function spark(points, unit) {
    if (points.length < 2) return "";
    const w = 230, h = 40, t0 = points[0][0], t1 = points[points.length - 1][0] || t0 + 1;
    const vs = points.map((p) => p[1]), lo = Math.min(...vs), hi = Math.max(...vs), span = hi - lo || 1;
    const xy = points.map(([t, v]) => `${((t - t0) / (t1 - t0 || 1) * (w - 2) + 1).toFixed(1)},${(h - 3 - (v - lo) / span * (h - 6)).toFixed(1)}`);
    return `<svg width="${w}" height="${h}" role="img" aria-label="history" style="display:block;margin-top:6px">
      <polyline points="${xy.join(" ")}" fill="none" stroke="var(--accent)" stroke-width="1.5"/>
      <text x="${w - 2}" y="9" font-size="9" text-anchor="end" fill="var(--muted)">${hi.toFixed(1)}${esc(unit)}</text>
      <text x="${w - 2}" y="${h - 1}" font-size="9" text-anchor="end" fill="var(--muted)">${lo.toFixed(1)}${esc(unit)}</text></svg>`;
  }

  function card(s) {
    const metrics = Object.entries(s.metrics).filter(([k]) => k !== "rssi" && k !== "snr");
    const main = s.primary ? s.metrics[s.primary] : null;
    const rest = metrics.filter(([k]) => k !== s.primary);
    const sig = ["rssi", "snr"].filter((k) => s.metrics[k]).map((k) => `${k.toUpperCase()} ${s.metrics[k].value}`).join(" · ");
    const bat = s.battery ? `<span class="tag" style="${s.battery === "low" ? "color:var(--fail);border-color:var(--fail)" : ""}">battery ${esc(s.battery)}</span>` : "";
    const extras = Object.entries(s.extras || {}).map(([k, v]) => `${esc(k)} ${esc(v)}`).join(" · ");
    const title = s.name ? `<b>${esc(s.name)}</b> <span class="muted small">${esc(s.key)}</span>` : `<b>${esc(s.model)}</b> <span class="muted small">${esc(s.key.slice(s.model.length + 1))}</span>`;
    const editor = editing === s.key
      ? `<div class="row"><input id="sn-name" aria-label="Sensor name" value="${esc(s.name)}" placeholder="Name, e.g. Garden" style="flex:1;min-width:0;">
           <button class="primary" data-save="${esc(s.key)}">Save</button><button data-cancel="1">Cancel</button></div>`
      : "";
    return `<div class="card sn-card" data-key="${esc(s.key)}" style="padding:10px;${s.hidden ? "opacity:.55" : ""}">
      <div style="display:flex;justify-content:space-between;gap:6px"><div>${title}</div>
        <div class="small" style="white-space:nowrap"><button class="small" data-edit="${esc(s.key)}" title="Give this sensor a name">Name</button>
        <button class="small" data-hide="${esc(s.key)}" data-hidden="${s.hidden ? 1 : 0}" title="${s.hidden ? "Show this sensor again" : "Hide this sensor from the panel"}">${s.hidden ? "Show sensor" : "Hide sensor"}</button></div></div>
      ${main ? `<div style="font-size:26px;font-weight:600;margin-top:4px" title="min ${main.min} · max ${main.max}">${fmt(main)}<span class="small muted">${arrow(main.trend_1h)}</span></div>
        <div class="muted small">${esc(main.label)}: ${main.min} … ${main.max} in this window</div>` : ""}
      ${rest.length ? `<div class="small" style="margin-top:6px;display:flex;flex-wrap:wrap;gap:4px 10px">${rest.map(([, m]) =>
        `<span title="min ${m.min} · max ${m.max}">${esc(m.label)} <b>${fmt(m)}</b>${arrow(m.trend_1h)}</span>`).join("")}</div>` : ""}
      ${main ? spark(s.chart, main.unit) : ""}
      <div class="muted small" style="margin-top:4px">${ago(s.last)} · ${s.readings} readings${s.interval_s ? ` · every ~${s.interval_s} s` : ""} ${bat}</div>
      ${sig || extras ? `<div class="muted small">${[sig, extras].filter(Boolean).join(" · ")}</div>` : ""}
      ${editor}
    </div>`;
  }

  let shown = [];
  const byKey = () => new Map(shown.map((s) => [s.key, s]));
  function draw() {
    sdrbox.patch($("sn-grid"), shown.length ? shown.map(card).join("")
      : `<div class="muted small">No sensors heard in this window. A <code>decoder: rtl_433</code> station on 433.92 or 868.3 MHz fills this panel.</div>`);
  }
  async function load() {
    last = Date.now();
    if (editing) return;  // don't redraw under the name being typed
    const p = new URLSearchParams({window: $("sn-window").value});
    if ($("sn-all").checked) { p.set("tpms", "1"); p.set("min_count", "1"); }
    if ($("sn-hidden").checked) p.set("hidden", "1");
    const r = await api("/api/sensors?" + p);
    if (!r.ok) return;
    const res = await r.json();
    if (!res.available) { $("sn-info").textContent = res.why; return; }
    $("sn-info").textContent = `${res.sensors.length} sensor${res.sensors.length === 1 ? "" : "s"}` + (res.left_out ? `, ${res.left_out} more filtered out` : "");
    shown = res.sensors;
    draw();
  }
  async function save(key, body) {
    const r = await api("/api/sensors/name", {method: "POST", json: {key, ...body}});
    if (!r.ok) $("sn-info").textContent = "Could not save: " + r.statusText;
    editing = null;
    return load();
  }

  $("sn-grid").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    const s = byKey().get(b.dataset.edit || b.dataset.save || b.dataset.hide);
    if (b.dataset.edit) { editing = b.dataset.edit; draw(); const inp = $("sn-name"); if (inp) inp.focus(); return; }
    if (b.dataset.cancel) { editing = null; draw(); return; }
    if (b.dataset.save) return save(b.dataset.save, {name: $("sn-name").value, hidden: !!(s && s.hidden)});
    if (b.dataset.hide) return save(b.dataset.hide, {hidden: !(s && s.hidden), name: s ? s.name : ""});
  });
  $("sn-grid").addEventListener("keydown", (e) => {
    if (e.target.id !== "sn-name") return;
    if (e.key === "Enter") $("sn-grid").querySelector("[data-save]").click();
    if (e.key === "Escape") { editing = null; draw(); }
  });
  for (const id of ["sn-window", "sn-all", "sn-hidden"]) $(id).addEventListener("change", load);
  sdrbox.panels.push({ render() { if (Date.now() - last > 30000) return load(); } });
})();
