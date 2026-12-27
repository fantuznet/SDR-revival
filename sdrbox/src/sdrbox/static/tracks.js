// Tracks panel: every sender (aircraft, ship, APRS station, pager address,
// sensor) followed over time, across the box's radios and decoders, and the
// links between them: an aircraft and its ACARS, one sender heard by several
// radios (which hears it best), hunter bursts a decoder understood, senders
// that always show up together. Data: /api/tracks (tracks.py).
(() => {
  const {esc, api, units} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Tracks <span class="sub">every sender over time, across radios and decoders</span> <span class="sub muted" id="tk-count"></span></h2>
    <div class="card">
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
        <select id="tk-window" title="How far back">
          <option value="1h">last hour</option><option value="6h" selected>last 6 hours</option>
          <option value="24h">last 24 hours</option><option value="7d">last 7 days</option></select>
        <select id="tk-kind" title="Which decoder"><option value="">all kinds</option></select>
        <input id="tk-q" type="search" placeholder="sender or name" aria-label="Find a sender or name" style="flex:1;min-width:120px">
        <label class="small" title="Tyre-pressure sensors are other people's cars: hidden unless asked for"><input type="checkbox" id="tk-tpms"> tyre sensors</label>
      </div>
      <div class="muted small" id="tk-note" style="margin-top:6px"></div>
      <div style="max-height:320px;overflow:auto;margin-top:6px"><table id="tk-table"></table></div>
      <div id="tk-detail" hidden></div>
    </div>
    <div class="card" style="margin-top:12px">
      <h3>Links <span class="sub">things that belong together</span></h3>
      <div id="tk-links"></div>
      <h3>Hunter bursts a decoder understood</h3>
      <div style="max-height:200px;overflow:auto"><table id="tk-catches"></table></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const KIND = {adsb: "ADS-B", ais: "AIS", aprs: "APRS", pager: "Pager", ism: "ISM", acars: "ACARS", other: "Other"};
  const LINK = {
    "same flight": "Aircraft and its ACARS messages",
    "same operator": "APRS stations of one callsign",
    "several radios": "Heard by several radios",
    "burst decoded": "Hunter bursts decoded",
    "together": "Always heard together",
  };
  const when = (t) => sdrbox.when(t);
  const focus = new URLSearchParams(location.search).get("focus");
  let last = 0, res = null, picked = focus, loading = false;

  const memberLink = (m) => {
    const [k, ...rest] = m.split(":");
    return `<a href="#" data-pick="${esc(m)}">${esc(KIND[k] || k)} ${esc(rest.join(":"))}</a>`;
  };

  async function load() {
    if (loading) return;
    loading = true;
    last = Date.now();
    try {
      const q = new URLSearchParams({window: $("tk-window").value, limit: "300"});
      if ($("tk-kind").value) q.set("kind", $("tk-kind").value);
      if ($("tk-q").value.trim()) q.set("q", $("tk-q").value.trim());
      const r = await api("/api/tracks?" + q);
      if (!r.ok) { $("tk-note").textContent = `Could not load tracks (${r.status}).`; return; }
      res = await r.json();
      draw();
      if (picked) pick(picked, false);
    } catch (e) { /* login form shown */ } finally { loading = false; }
  }

  function draw() {
    if (!res.available) {
      $("tk-note").className = "empty";
      $("tk-note").textContent = res.why;
      return;
    }
    const kinds = Object.keys(KIND).filter((k) => res.kinds[k] || $("tk-kind").value === k);
    const keep = $("tk-kind").value;
    sdrbox.patch($("tk-kind"), `<option value="">all kinds</option>` +
      kinds.map((k) => `<option value="${k}"${k === keep ? " selected" : ""}>${KIND[k]} (${res.kinds[k] || 0})</option>`).join(""));
    const rows = res.tracks.filter((t) => $("tk-tpms").checked || !t.tpms);
    const hidden = res.tracks.length - rows.length;
    $("tk-count").textContent = `${res.total} senders · ${res.links.length} links`;
    $("tk-note").className = "muted small";
    $("tk-note").textContent = (res.capped ? "Only the newest decodes were read: pick a shorter window. " : "") +
      (hidden ? `${hidden} tyre sensors hidden. ` : "") + "Click a sender for its timeline.";
    sdrbox.patch($("tk-table"), rows.length
      ? "<tr><th>Kind</th><th>Sender</th><th>Name</th><th>Heard</th><th>Last</th><th>Stations (level)</th><th>Where</th><th>Links</th></tr>" +
        rows.map((t) => {
          const key = `${t.kind}:${t.ident}`;
          const href = sdrboxMapLink.url(key, res.window_s);
          const pos = t.pos && sdrboxMapLink.position(t.pos.lat, t.pos.lon)
            ? `${t.pos.lat.toFixed(3)}, ${t.pos.lon.toFixed(3)}` : "";
          const stations = Object.entries(t.stations);
          if (t.kind !== "aprs" && t.kind !== "pager") stations.sort((a, b) => (b[1].level ?? -999) - (a[1].level ?? -999));
          const st = stations.map(([n, s]) => {
            const label = Number.isFinite(s.level) ? `${s.level} ${s.unit}` : s.level === null ? "unavailable" : "";
            return `${esc(n)} <span class="muted">${esc(label)}</span>`;
          }).join(", ");
          return `<tr data-track="${esc(key)}" style="cursor:pointer${key === picked ? ";background:var(--bg)" : ""}">
            <td><span class="tag">${KIND[t.kind] || esc(t.kind)}</span></td><td><code>${esc(t.ident)}</code></td>
            <td class="small">${esc(t.label || "")}</td>
            <td>${t.count}${t.rate_per_h ? ` <span class="muted small">${t.rate_per_h}/h</span>` : ""}</td>
            <td class="small">${when(t.last)}</td><td class="small">${st}</td>
            <td class="small">${href && pos ? `<a href="${esc(href)}" title="Show path on the map">${pos}</a>` : pos}</td>
            <td>${t.links ? `<span class="tag ok">${t.links}</span>` : ""}</td></tr>`;
        }).join("")
      : `<tr><td class="empty">Nothing decoded in this window yet: start a decoder station (readsb, rtl_433, direwolf, AIS-catcher, acarsdec, multimon-ng).</td></tr>`);
    const groups = {};
    for (const lk of res.links) (groups[lk.type] = groups[lk.type] || []).push(lk);
    sdrbox.patch($("tk-links"), Object.keys(groups).length
      ? Object.entries(groups).map(([type, list]) => `<div class="small" style="margin:6px 0">
          <b>${esc(LINK[type] || type)}</b> <span class="muted">(${list.length})</span>
          <ul style="margin:2px 0 0;padding-left:18px">${list.slice(0, 12).map((lk) =>
            `<li>${lk.members.map(memberLink).join(" + ")} <span class="muted">${esc(lk.why)}</span></li>`).join("")}</ul></div>`).join("")
      : `<div class="empty">No links yet: they show when an aircraft also sends ACARS, a sender is heard by two radios, or senders keep showing up together.</div>`);
    sdrbox.patch($("tk-catches"), res.catches.length
      ? "<tr><th>When</th><th>MHz</th><th>Hunter saw</th><th>Decoded as</th></tr>" + res.catches.map((c) =>
          `<tr><td class="small">${when(c.time)}</td><td>${c.freq ? (c.freq / 1e6).toFixed(3) : ""}</td>
           <td class="small">${esc(c.summary || "")}</td>
           <td class="small">${memberLink(c.decode.kind + ":" + c.decode.ident)} ${esc(c.decode.label || "")} <span class="muted">Δ${c.dt_s} s</span></td></tr>`).join("")
      : `<tr><td class="empty">None in this window: run the 433/868 MHz burst hunter next to an rtl_433 station.</td></tr>`);
  }

  function bars(counts, start, step) {
    const max = Math.max(1, ...counts), w = 480, h = 60, bw = w / counts.length;
    return `<svg viewBox="0 0 ${w} ${h + 14}" style="width:100%;max-width:560px;height:auto" role="img" aria-label="Decodes over time">
      ${counts.map((c, i) => c ? `<rect x="${(i * bw + 0.5).toFixed(1)}" y="${(h - c / max * h).toFixed(1)}" width="${(bw - 1).toFixed(1)}" height="${(c / max * h).toFixed(1)}" style="fill:var(--accent)"><title>${c} at ${when(start + i * step)}</title></rect>` : "").join("")}
      <line x1="0" x2="${w}" y1="${h}" y2="${h}" style="stroke:var(--line)"/>
      <text x="0" y="${h + 12}" font-size="10" style="fill:var(--muted)">${esc(when(start))}</text>
      <text x="${w}" y="${h + 12}" font-size="10" text-anchor="end" style="fill:var(--muted)">now</text></svg>`;
  }

  const COLORS = ["var(--accent)", "var(--ok)", "var(--warn)", "var(--fail)", "var(--muted)"];
  function levels(series, units, end) {
    const groups = new Map();
    for (const name of Object.keys(series)) {
      const unit = units?.[name] || "";
      if (!groups.has(unit)) groups.set(unit, []);
      groups.get(unit).push(name);
    }
    if (!groups.size) return `<div class="muted small">Level unavailable for this sender.</div>`;
    return Array.from(groups, ([unit, names]) => levelChart(series, names, unit, end)).join("");
  }
  function levelChart(series, names, unit, end) {
    let start = end - 60, lo = Infinity, hi = -Infinity;
    for (const n of names) for (const [time, value] of series[n]) {
      start = Math.min(start, time);
      lo = Math.min(lo, value);
      hi = Math.max(hi, value);
    }
    if (hi - lo < 3) { lo -= 2; hi += 2; }
    const w = 480, h = 80, X = (t) => (t - start) / Math.max(1, end - start) * w, Y = (v) => h - (v - lo) / (hi - lo) * h;
    return `<div class="small">${esc(unit)}</div><svg viewBox="0 0 ${w} ${h + 4}" style="width:100%;max-width:560px;height:auto" role="img" aria-label="Signal level per station ${esc(unit)}">
      ${names.map((n, i) => `<g style="stroke:${COLORS[i % COLORS.length]};fill:${COLORS[i % COLORS.length]}">${series[n].map((p) =>
        `<circle cx="${X(p[0]).toFixed(1)}" cy="${Y(p[1]).toFixed(1)}" r="1.8"><title>${esc(n)} ${p[1]} ${esc(unit)} at ${when(p[0])}</title></circle>`).join("")}</g>`).join("")}
      <text x="2" y="10" font-size="10" style="fill:var(--muted)">${hi.toFixed(1)} ${esc(unit)}</text>
      <text x="2" y="${h}" font-size="10" style="fill:var(--muted)">${lo.toFixed(1)} ${esc(unit)}</text>
      <text x="${w}" y="${h}" font-size="10" text-anchor="end" style="fill:var(--muted)">${esc(when(start))} – now</text></svg>
      <div class="small">${names.map((n, i) => `<span style="color:${COLORS[i % COLORS.length]}">●</span> ${esc(n)}`).join(" &nbsp; ")}</div>`;
  }

  async function pick(key, scroll = true) {
    picked = key;
    const [kind, ...rest] = key.split(":");
    const ident = rest.join(":");
    for (const tr of $("tk-table").querySelectorAll("tr[data-track]")) tr.style.background = tr.dataset.track === key ? "var(--bg)" : "";
    const r = await api(`/api/tracks/one?${new URLSearchParams({kind, ident, window: $("tk-window").value === "7d" ? "7d" : "24h"})}`);
    const d = $("tk-detail");
    d.hidden = false;
    if (!r.ok) {
      d.innerHTML = `<h3>${esc(KIND[kind] || kind)} <code>${esc(ident)}</code></h3><div class="empty">Not heard in the last 24 hours.</div>`;
      return;
    }
    const t = await r.json();
    const end = t.start + t.step * t.counts.length;
    const href = sdrboxMapLink.url(key, t.step * t.counts.length);
    const path = t.path.length ? `${t.path.length} position${t.path.length === 1 ? "" : "s"}${href ? ` · <a href="${esc(href)}">Show on map</a>` : ""}` : "No position in this window";
    const links = (res ? res.links : []).filter((lk) => lk.members.includes(key));
    const st = Object.entries(t.stations).map(([n, s]) =>
      `${esc(n)} <span class="muted">${esc([s.device, s.tuned ? (s.tuned / 1e6).toFixed(3) + " MHz" : "", s.decoder].filter(Boolean).join(" · "))}</span>`).join("<br>");
    d.innerHTML = `<h3>${esc(KIND[kind] || kind)} <code>${esc(ident)}</code> <span class="sub">${esc(t.latest.label || "")}</span>
        <button class="small" id="tk-close" style="float:right">Close</button></h3>
      <div class="small">${t.facts.map(([k, v]) => `<span class="muted">${esc(k)}</span> ${esc(units.fact(k, v))}`).join(" · ")}</div>
      <div class="small" style="margin:4px 0">Last from ${esc(t.latest.station)} at ${when(t.latest.time)} · ${path}</div>
      <h3>Heard over the last ${t.step * t.counts.length > 90000 ? "days" : "24 hours"}</h3>${bars(t.counts, t.start, t.step)}
      <h3>Signal level per station</h3>${levels(t.levels, t.level_units, end)}
      <h3>Stations</h3><div class="small">${st || "—"}</div>
      ${links.length ? `<h3>Linked</h3><ul class="small" style="margin:2px 0;padding-left:18px">${links.map((lk) =>
        `<li><b>${esc(lk.type)}</b>: ${lk.members.filter((m) => m !== key).map(memberLink).join(" + ") || "—"} <span class="muted">${esc(lk.why)}</span></li>`).join("")}</ul>` : ""}`;
    $("tk-close").onclick = () => { d.hidden = true; picked = null; };
    if (scroll) d.scrollIntoView({block: "nearest"});
  }

  box.addEventListener("click", (e) => {
    if (e.target.closest("a[href]:not([data-pick])")) return;
    const a = e.target.closest("[data-pick]");
    const tr = e.target.closest("tr[data-track]");
    if (a) { e.preventDefault(); pick(a.dataset.pick); } else if (tr) pick(tr.dataset.track);
  });
  for (const id of ["tk-window", "tk-kind"]) $(id).addEventListener("change", load);
  $("tk-tpms").addEventListener("change", () => res && draw());
  let typing = 0;
  $("tk-q").addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(load, 300); });
  if (focus && !location.hash) setTimeout(() => box.scrollIntoView(), 300);

  sdrbox.panels.push({ render() { if (Date.now() - last > 30000) return load(); } });
})();
