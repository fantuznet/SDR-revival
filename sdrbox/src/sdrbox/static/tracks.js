// Tracks panel: every sender (aircraft, ship, APRS station, pager address,
// sensor) followed over time, across the box's radios and decoders, and the
// links between them: an aircraft and its ACARS, one sender heard by several
// radios (which hears it best), hunter bursts a decoder understood, senders
// that always show up together. Data: /api/tracks (tracks.py). "Whole log" finds
// a sender as far back as the message log goes, and shows its visits
// (senderhistory.py).
(() => {
  const {esc, api, units} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Tracks <span class="sub">every sender over time, across radios and decoders</span> <span class="sub muted" id="tk-count"></span></h2>
    <div class="card">
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
        <select id="tk-window" title="How far back">
          <option value="1h">last hour</option><option value="6h" selected>last 6 hours</option>
          <option value="24h">last 24 hours</option><option value="7d">last 7 days</option><option value="log">whole log</option></select>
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
  const KIND = {adsb: "ADS-B", ais: "AIS", aprs: "APRS", pager: "Pager", ism: "ISM", acars: "ACARS", ham: "Amateur", other: "Other"};
  const LINK = {
    "same flight": "Aircraft and its ACARS messages",
    "same operator": "APRS stations of one callsign",
    "several radios": "Heard by several radios",
    "burst decoded": "Hunter bursts decoded",
    "together": "Always heard together",
  };
  const when = (t) => sdrbox.when(t);
  const focus = new URLSearchParams(location.search).get("focus");
  let last = 0, res = null, picked = focus, loading = false, again = false;
  let past = null; // {key, d}: the visits on the screen

  const memberLink = (m) => {
    const [k, ...rest] = m.split(":");
    return `<a href="#" data-pick="${esc(m)}">${esc(KIND[k] || k)} ${esc(rest.join(":"))}</a>`;
  };

  async function load() {
    if (loading) { again = true; return; } // typed on meanwhile: once more after this
    loading = true;
    last = Date.now();
    try {
      if ($("tk-window").value === "log") { await find(); return; }
      const q = new URLSearchParams({window: $("tk-window").value, limit: "300"});
      if ($("tk-kind").value) q.set("kind", $("tk-kind").value);
      if ($("tk-q").value.trim()) q.set("q", $("tk-q").value.trim());
      const r = await api("/api/tracks?" + q);
      if (!r.ok) { $("tk-note").textContent = `Could not load tracks (${r.status}).`; return; }
      res = await r.json();
      draw();
      if (picked) pick(picked, false);
    } catch (e) { /* login form shown */ } finally {
      loading = false;
      if (again) { again = false; load(); }
    }
  }

  // ---- the whole message log ----
  const stay = (s) => s < 90 ? "a moment" : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;
  async function find() {
    const q = $("tk-q").value.trim(), kind = $("tk-kind").value;
    $("tk-count").textContent = "";
    $("tk-note").className = "muted small";
    if (q.length < 2) {
      $("tk-note").textContent = "Type the start of a call, flight, ship's name or number: it is looked for in the whole message log.";
      sdrbox.patch($("tk-table"), "");
      return;
    }
    const r = await api("/api/tracks/find?" + new URLSearchParams(kind ? {q, kind} : {q}));
    if (!r.ok) { $("tk-note").textContent = `Could not search the log (${r.status}).`; return; }
    const d = await r.json();
    $("tk-note").textContent = (d.senders.length ? "Click a sender for all of its visits." : `Nobody called ${q} is in the message log.`) +
      (d.more ? " Only the newest are listed: type more letters." : "") + (d.tyres ? ` ${d.tyres} tyre sensors left out: they are other people's cars.` : "");
    sdrbox.patch($("tk-table"), !d.senders.length ? "" :
      "<tr><th>Kind</th><th>Sender</th><th>Name</th><th>Heard</th><th>First</th><th>Last</th><th>Stations</th></tr>" + d.senders.map((t) => {
        const key = `${t.kind}:${t.ident}`;
        return `<tr data-track="${esc(key)}" style="cursor:pointer${key === picked ? ";background:var(--bg)" : ""}">
          <td><span class="tag">${KIND[t.kind] || esc(t.kind)}</span></td><td><button class="small" data-pick="${esc(key)}"><code>${esc(t.ident)}</code></button></td>
          <td class="small">${esc(t.label || "")}</td><td>${t.count}</td><td class="small">${when(t.first)}</td><td class="small">${when(t.last)}</td>
          <td class="small">${esc(t.stations.join(", "))}</td></tr>`;
      }).join(""));
  }

  // A calendar: a row for each day, a column for each hour of this browser's clock.
  function calendar(d) {
    const counts = new Map(d.hours), heard = new Set(d.listened), most = Math.max(1, ...counts.values());
    const day = (t) => { const x = new Date(t * 1000); x.setHours(0, 0, 0, 0); return x; };
    const rows = [];
    for (let x = day(d.until); x.getTime() / 1000 >= day(d.since).getTime() / 1000; x.setDate(x.getDate() - 1)) rows.push(new Date(x));
    const W = 18, H = 14, L = 62, h = 16 + rows.length * H;
    const by = new Array(24).fill(0);
    const cells = rows.map((x, i) => {
      const y = 16 + i * H;
      let out = `<text x="${L - 6}" y="${y + 10}" text-anchor="end" font-size="10" style="fill:var(--muted)">${esc(x.toLocaleDateString([], {day: "numeric", month: "short"}))}</text>`;
      for (let c = 0; c < 24; c++) {
        const at = new Date(x); at.setHours(c);
        const hour = Math.floor(at.getTime() / 3600e3), n = counts.get(hour);
        const title = `<title>${esc(x.toLocaleDateString([], {weekday: "short", day: "numeric", month: "short"}))}, ${c}:00: ${n ? `${n} messages` : heard.has(hour) ? "not heard" : `nothing of this kind was received`}</title>`;
        if (n) {
          by[c]++;
          out += `<rect x="${L + c * W}" y="${y}" width="${W - 2}" height="${H - 2}" rx="2" style="fill:var(--accent);opacity:${(0.3 + 0.7 * Math.log(n + 1) / Math.log(most + 1)).toFixed(2)}">${title}</rect>`;
        } else if (heard.has(hour)) out += `<circle cx="${L + c * W + W / 2 - 1}" cy="${y + H / 2 - 1}" r="1.5" style="fill:var(--muted)">${title}</circle>`;
      }
      return out;
    }).join("");
    const top = by.indexOf(Math.max(...by));
    const heads = [0, 6, 12, 18].map((c) => `<text x="${L + c * W}" y="10" font-size="10" style="fill:var(--muted)">${c}:00</text>`).join("");
    return {top, days: by[top], html: `<div style="max-height:300px;overflow:auto"><svg viewBox="0 0 ${L + 24 * W} ${h}" style="width:100%;max-width:640px;height:auto" role="img" aria-label="Days and hours in which it was heard">${heads}${cells}</svg></div>
      <div class="muted small">Filled: heard, stronger with more messages. Dot: not heard, though others of its kind were. Blank: nothing of this kind was received.</div>`};
  }

  function drawPast(d) {
    if (d.tyre) return `<div class="empty">Tyre sensors are other people's cars: their visits are not listed.</div>`;
    const cal = calendar(d), days = new Set(d.hours.map(([h]) => new Date(h * 3600e3).toDateString())).size;
    const best = d.visits.flatMap((v) => Object.entries(v.stations).filter(([, s]) => Number.isFinite(s.best)).map(([n, s]) => ({n, ...s, at: v.start})));
    const level = (s) => Number.isFinite(s.best) ? ` <span class="muted">${s.best} ${esc(s.unit)}</span>` : "";
    const scales = new Set(best.map((b) => b.unit));
    const strong = best.length && scales.size === 1 && !scales.has("audio") ? best.reduce((a, b) => (b.best > a.best ? b : a)) : null;
    const series = {}, scale = {};
    for (const [n, s] of Object.entries(d.levels)) { series[n] = s.points.map(([t, , top]) => [t, top]); scale[n] = s.unit; }
    return `<h3>Every visit <span class="sub">since ${esc(when(d.since))}</span></h3>
      <p class="small" id="tk-sum" style="margin:4px 0"><b>${d.count}${d.capped ? " of its newest" : ""} messages in ${d.visits_total} visit${d.visits_total === 1 ? "" : "s"}, on ${days} day${days === 1 ? "" : "s"}.</b>
        First ${esc(when(d.first))}, last ${esc(when(d.last))}.${cal.days > 1 ? ` Most often from ${cal.top}:00 to ${(cal.top + 1) % 24}:00 (${cal.days} days).` : ""}${strong ? ` Strongest: ${strong.best} ${esc(strong.unit)} on ${esc(strong.n)}, ${esc(when(strong.at))}.` : ""}</p>
      ${cal.html}
      ${Object.keys(series).length ? `<h3>Strongest level over time</h3>${levels(series, scale, d.until)}` : ""}
      <div style="max-height:300px;overflow:auto;margin-top:8px"><table id="tk-visits"><tr><th>From</th><th>Stayed</th><th>Messages</th><th>Heard by (strongest)</th><th>Distance</th></tr>${d.visits.map((v) =>
        `<tr><td class="small">${esc(when(v.start))}</td><td class="small">${stay(v.end - v.start)}</td><td>${v.count}</td>
         <td class="small">${Object.entries(v.stations).map(([n, s]) => esc(n) + level(s)).join(", ")}</td>
         <td class="small">${v.km ? esc(v.km[1] - v.km[0] < 1 ? units.dist(v.km[1], 0) : `${units.num(v.km[0], 0)} to ${units.dist(v.km[1], 0)}`) : ""}</td></tr>`).join("")}</table></div>
      <div class="muted small">A visit ends after ${Math.round(d.pause_s / 60)} minutes of silence.${d.visits_total > d.visits.length ? ` The newest ${d.visits.length} are listed.` : ""} The message log decides how far back this goes.</div>`;
  }

  async function showPast(key) {
    const [kind, ...rest] = key.split(":");
    const place = $("tk-past");
    if (!place) return;
    if (past && past.key === key) { place.innerHTML = past.html; return; }
    place.innerHTML = `<div class="muted small">Reading the message log…</div>`;
    const r = await api("/api/tracks/history?" + new URLSearchParams({kind, ident: rest.join(":")}));
    if (picked !== key || !$("tk-past")) return; // another one was picked meanwhile
    if (!r.ok) {
      $("tk-past").innerHTML = `<div class="empty">${r.status === 404 ? "It is not in the message log." : r.status === 403 ? "Your role does not see pagers." : `Could not read the log (${r.status}).`}</div>`;
      return;
    }
    past = {key, html: drawPast(await r.json())};
    if ($("tk-past")) $("tk-past").innerHTML = past.html;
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
    const w = 480, h = 80, X = (t) => (t - start) / Math.max(1, end - start) * w, Y = (v) => h - 2 - (v - lo) / (hi - lo) * (h - 4);
    return `<div class="small">${esc(unit)}</div><svg viewBox="0 0 ${w} ${h + 14}" style="width:100%;max-width:560px;height:auto" role="img" aria-label="Signal level per station ${esc(unit)}">
      ${names.map((n, i) => `<g style="stroke:${COLORS[i % COLORS.length]};fill:${COLORS[i % COLORS.length]}">${series[n].map((p) =>
        `<circle cx="${X(p[0]).toFixed(1)}" cy="${Y(p[1]).toFixed(1)}" r="1.8"><title>${esc(n)} ${p[1]} ${esc(unit)} at ${when(p[0])}</title></circle>`).join("")}</g>`).join("")}
      <line x1="0" x2="${w}" y1="${h}" y2="${h}" style="stroke:var(--line)"/><text x="2" y="10" font-size="10" style="fill:var(--muted)">${hi.toFixed(1)} ${esc(unit)}</text>
      <text x="2" y="${h + 12}" font-size="10" style="fill:var(--muted)">${lo.toFixed(1)} ${esc(unit)}</text>
      <text x="${w}" y="${h + 12}" font-size="10" text-anchor="end" style="fill:var(--muted)">${esc(when(start))} – now</text></svg>
      <div class="small">${names.map((n, i) => `<span style="color:${COLORS[i % COLORS.length]}">●</span> ${esc(n)}`).join(" &nbsp; ")}</div>`;
  }

  async function pick(key, scroll = true) {
    if (scroll) past = null; // a click reads the log anew, a redraw does not
    picked = key;
    const [kind, ...rest] = key.split(":");
    const ident = rest.join(":");
    for (const tr of $("tk-table").querySelectorAll("tr[data-track]")) tr.style.background = tr.dataset.track === key ? "var(--bg)" : "";
    const all = $("tk-window").value === "log", d = $("tk-detail");
    const r = !all && await api(`/api/tracks/one?${new URLSearchParams({kind, ident, window: $("tk-window").value === "7d" ? "7d" : "24h"})}`);
    if (picked !== key) return;
    d.hidden = false;
    const close = () => { d.hidden = true; picked = past = null; };
    if (!r.ok) {
      d.innerHTML = `<h3>${esc(KIND[kind] || kind)} <code>${esc(ident)}</code> <button class="small" id="tk-close" style="float:right">Close</button></h3>
        ${all ? "" : `<div class="muted small">Not heard in the last ${$("tk-window").value === "7d" ? "7 days" : "24 hours"}.</div>`}<div id="tk-past"></div>`;
      $("tk-close").onclick = close;
      if (scroll) d.scrollIntoView({block: "nearest"});
      return showPast(key);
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
        `<li><b>${esc(lk.type)}</b>: ${lk.members.filter((m) => m !== key).map(memberLink).join(" + ") || "—"} <span class="muted">${esc(lk.why)}</span></li>`).join("")}</ul>` : ""}
      <div id="tk-past" style="margin-top:8px"><button id="tk-all">Every visit in the message log</button></div>`;
    $("tk-close").onclick = close;
    $("tk-all").onclick = () => showPast(key);
    if (past && past.key === key) showPast(key);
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

  // The whole log is asked when somebody asks, not every half minute.
  sdrbox.panels.push({ render() { if (Date.now() - last > 30000 && (!last || $("tk-window").value !== "log")) return load(); } });
})();
