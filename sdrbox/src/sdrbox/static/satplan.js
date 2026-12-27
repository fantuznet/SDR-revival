// Satellites worth recording: the passes of the next 24 hours of amateur satellites
// and the ISS (satplan.py), how promising each is and why, what the schedule will
// record, and buttons to record another one or to leave one out. One pass by itself:
// its way across the sky, where its signal will be, and the same live while it runs.
(() => {
  const {api, when} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Satellites worth recording <span class="sub">amateur satellites and the ISS, next 24 hours</span></h2>
    <div class="card" id="pl-card" style="overflow-wrap:anywhere">
      <div class="muted small" id="pl-info"></div>
      <div id="pl-error" role="alert" class="err small" hidden></div>
      <div id="pl-view" hidden>
        <div class="small muted" id="pl-key" style="margin-top:8px"></div>
        <div id="pl-sky" style="position:relative"></div>
        <label class="small" style="display:inline-flex;gap:6px;align-items:center;margin:4px 0"><input type="checkbox" id="pl-all"> <span id="pl-count"></span></label>
        <div style="max-height:340px;overflow:auto;overflow-wrap:break-word"><table id="pl-list" aria-label="Satellite passes"></table></div>
        <div id="pl-one" hidden style="margin-top:12px">
          <div class="row small" style="flex-wrap:wrap;align-items:center"><h3 id="pl-name" tabindex="-1" style="margin:0"></h3>
            <label id="pl-freqs">Frequency <select id="pl-freq"></select></label><button class="small" id="pl-close">Close</button></div>
          <div id="pl-live" class="small" style="margin:6px 0"></div>
          <div style="display:flex;flex-wrap:wrap;gap:16px;align-items:flex-start">
            <div id="pl-way" style="flex:0 0 210px"></div>
            <div id="pl-shift" style="flex:1 1 320px;min-width:0"></div>
          </div>
          <div id="pl-facts" class="muted small" style="margin-top:6px"></div>
          <details class="small" style="margin-top:6px"><summary>Every half minute as a table</summary>
            <div style="max-height:260px;overflow:auto"><table id="pl-steps" aria-label="Where the satellite is and where to tune"></table></div></details>
        </div>
      </div>
      <div class="muted small" id="pl-credit" style="margin-top:8px"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("pl-" + id);
  const MIN = 60000, HEIGHT = 112, TOP = 16, BOTTOM = 18, LEFT = 24;
  let last = 0, seen = "", state = null;

  const taken = (p) => ["planned", "retrying", "running", "done", "best"].includes(p.status);
  const hour = (t) => new Date(t).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  const mhz = (f) => `${(f / 1e6).toFixed(4).replace(/0{1,3}$/, "")} MHz`;
  const mins = (p) => Math.round((new Date(p.end) - new Date(p.start)) / MIN);
  const PLAN = {
    planned: () => "will be recorded", running: () => "recording now", done: () => "recorded",
    best: () => "one of the best", left: (p) => p.why || "left out", skipped: (p) => p.why || "left out",
    retrying: (p) => `cannot start yet: ${p.why || "the radio is busy"}`, failed: (p) => p.why || "failed",
  };
  const plan = (p) => (p.picked && p.status === "planned" ? "will be recorded, as you asked" : PLAN[p.status] ? PLAN[p.status](p) : p.status);

  function el(tag, text, cls) {
    const e = document.createElement(tag);
    if (text != null) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  }

  // The night at a glance: each pass as the arc it draws in the sky.
  const NS = "http://www.w3.org/2000/svg";
  function svg(tag, attrs, text) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text) e.textContent = text;
    return e;
  }
  function draw() {
    const wide = Math.max(280, Math.floor($("sky").clientWidth || 0));
    const from = new Date(state.now).getTime() - 30 * MIN, to = from + (state.hours + 0.5) * 60 * MIN;
    const x = (t) => LEFT + ((t - from) / (to - from)) * (wide - LEFT), y = (up) => TOP + (1 - up / 90) * (HEIGHT - TOP - BOTTOM);
    const root = svg("svg", {width: wide, height: HEIGHT, viewBox: `0 0 ${wide} ${HEIGHT}`, role: "img", style: "display:block",
      "aria-label": "Height above the horizon of each pass; the table below lists them"});
    for (const up of [0, 45, 90]) {
      root.append(svg("line", {x1: LEFT, x2: wide, y1: y(up), y2: y(up), style: "stroke:var(--line)"}),
        svg("text", {x: LEFT - 4, y: y(up) + 3, "font-size": 10, "text-anchor": "end", style: "fill:var(--muted)"}, `${up}°`));
    }
    const every = wide < 500 ? 6 : 3, first = new Date(from);
    first.setMinutes(0, 0, 0);
    for (let t = first.getTime(); t < to; t += 60 * MIN) {
      if (t < from || new Date(t).getHours() % every) continue;
      const at = Math.min(wide - 24, Math.max(LEFT + 8, x(t)));
      root.append(svg("line", {x1: x(t), x2: x(t), y1: y(0), y2: y(0) + 4, style: "stroke:var(--muted)"}),
        svg("text", {x: at, y: HEIGHT - 3, "font-size": 10, "text-anchor": "middle", style: "fill:var(--muted)"}, hour(t)));
    }
    const now = x(new Date(state.now).getTime());
    root.append(svg("line", {x1: now, x2: now, y1: TOP, y2: y(0), "stroke-dasharray": "2 3", style: "stroke:var(--muted)"}));
    let free = LEFT - 6;  // the names of the chosen passes, where there is room
    const passes = [...state.passes].sort((a, b) => taken(a) - taken(b) || new Date(a.start) - new Date(b.start));
    for (const p of passes) {
      const a = new Date(p.start).getTime(), on = taken(p);
      const track = p.track.length ? p.track : [[0, 0, 0], [mins(p) * 30, 0, p.max_elevation], [mins(p) * 60, 0, 0]];
      const points = track.map(([s, , up]) => `${x(a + s * 1000).toFixed(1)},${y(Math.max(0, up)).toFixed(1)}`).join(" ");
      const mark = svg("polyline", {points, fill: "none", "stroke-width": on ? 3 : 1, "stroke-linejoin": "round",
        style: `stroke:var(${on ? "--accent" : "--muted"})`, "data-on": on ? 1 : 0});
      const middle = x(a + mins(p) * 30000), hit = svg("rect", {x: middle - 7, y: 0, width: 14, height: HEIGHT - BOTTOM, fill: "transparent"});
      hit.append(svg("title", {}, `${p.satellite}, ${hour(p.start)}, ${Math.round(p.max_elevation)}° high: ${plan(p)}`));
      root.append(mark, hit);
      const half = p.satellite.length * 3 + 3;
      if (on && middle - half > free && middle + half < wide) {
        root.append(svg("text", {x: middle, y: 10, "font-size": 10, "text-anchor": "middle", style: "fill:var(--text)"}, p.satellite));
        free = middle + half;
      }
    }
    $("sky").replaceChildren(root);
  }

  async function choose(p, record, b) {
    b.disabled = true;
    try {
      const r = await api("/api/satplan/choose", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({satellite: p.satellite, start: p.start, record})});
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
      await load();
    } catch (e) { fail(e); b.disabled = false; }
  }
  function button(text, label, act) {
    const b = el("button", text, "small");
    b.style.whiteSpace = "nowrap"; b.setAttribute("aria-label", label);
    b.addEventListener("click", () => act(b));
    return b;
  }
  function fail(e) {
    if (e && e.message === "login required") return;
    $("error").hidden = !e;
    $("error").textContent = e ? e.message || String(e) : "";
  }

  // -- one pass by itself ------------------------------------------------------------
  const S = 0, AZ = 1, UP = 2, KM = 3, HIGH = 4, SHARE = 5, SUN = 6;  // the columns of its rows
  const WINDS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
  const wind = (az) => WINDS[Math.round(az / 45) % 8];
  let one = null, ticking = null;
  const clock = (s, more = {second: "2-digit"}) => new Date(new Date(one.start).getTime() + s * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", ...more});
  // Where it is at a second of the pass, between two rows.
  function at(s) {
    const rows = one.rows, step = rows[1][S] - rows[0][S], i = Math.max(0, Math.min(rows.length - 2, Math.floor(s / step)));
    const [a, b] = [rows[i], rows[i + 1]], u = (s - a[S]) / step;
    return a.map((v, k) => (k === AZ ? (v + (((b[k] - v + 540) % 360) - 180) * u + 360) % 360 : k === SUN ? v : v + (b[k] - v) * u));
  }
  const length = () => (new Date(one.end) - new Date(one.start)) / 1000;

  async function details(p) {
    try {
      const r = await api(`/api/satplan/pass?satellite=${encodeURIComponent(p.satellite)}&start=${encodeURIComponent(p.start)}`);
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
      one = await r.json();
      fail(null);
    } catch (e) { return fail(e); }
    $("one").hidden = false;
    $("name").textContent = `${one.satellite}, ${hour(one.start)} to ${hour(one.end)}`;
    $("freq").replaceChildren(...one.downlinks.map((d) => new Option(`${mhz(d.freq)}, ${d.what}`, d.freq)));
    $("freqs").hidden = !one.downlinks.length;
    const high = one.rows.map((x) => x[HIGH]), lit = one.rows.map((x) => x[SUN]);
    const change = lit.findIndex((v, i) => i && v !== lit[i - 1]);
    const facts = [`${[...new Set([Math.min(...high), Math.max(...high)])].join(" to ")} km above the ground at ${one.speed_kms} km/s, once around the Earth in ${one.period_min} minutes, orbit inclined by ${one.inclination}°.`,
      change < 0 ? (lit[0] ? "In the sun all the time." : "In the Earth's shadow all the time: a satellite without a good battery may be silent.")
        : `${lit[0] ? "In the sun until" : "In the Earth's shadow until"} ${clock(one.rows[change][S])}, then in ${lit[0] ? "the Earth's shadow" : "the sun"}.`];
    if (one.visible) facts.push(`From ${clock(one.visible[0])} to ${clock(one.visible[1])} the sky is dark and the satellite is not${one.satellite === "ISS" ? ": you can see it with your eyes, brighter than the stars" : ""}.`);
    facts.push(`Orbit measured ${one.age_days < 1.5 ? "about a day" : `${Math.round(one.age_days)} days`} before the pass.`);
    $("facts").textContent = facts.join(" ");
    charts();
    clearInterval(ticking);
    ticking = setInterval(live, 1000);
    $("name").focus({preventScroll: true});
    $("one").scrollIntoView({block: "nearest"});
  }
  function close() {
    clearInterval(ticking);
    one = null;
    $("one").hidden = true;
  }

  const shifted = (row, f) => f * (1 + row[SHARE]);
  function charts() {
    if (!one) return;
    const f = +$("freq").value || 0;
    // The way across the sky: the middle is overhead, the edge the horizon.
    const R = 88, mid = 105, xy = (row) => { const r = R * (1 - Math.max(0, row[UP]) / 90), a = row[AZ] * Math.PI / 180; return [mid + r * Math.sin(a), mid - r * Math.cos(a)]; };
    const top = one.rows.reduce((a, b) => (b[UP] > a[UP] ? b : a)), last = one.rows[one.rows.length - 1];
    const sky = svg("svg", {width: 210, height: 210, viewBox: "0 0 210 210", role: "img",
      "aria-label": `Way across the sky: rises in the ${wind(one.rows[0][AZ])}, ${Math.round(top[UP])}° high in the ${wind(top[AZ])}, sets in the ${wind(last[AZ])}`});
    for (const up of [0, 30, 60]) sky.append(svg("circle", {cx: mid, cy: mid, r: R * (1 - up / 90), fill: "none", style: "stroke:var(--line)"}));
    for (const [text, x, y] of [["N", mid, 12], ["E", 203, mid + 4], ["S", mid, 208], ["W", 7, mid + 4]]) sky.append(svg("text", {x, y, "font-size": 11, "text-anchor": "middle", style: "fill:var(--muted)"}, text));
    const line = (rows) => rows.map((row) => xy(row).map((v) => v.toFixed(1)).join(",")).join(" ");
    sky.append(svg("polyline", {points: line(one.rows), fill: "none", "stroke-width": 2, "stroke-linecap": "round", style: "stroke:var(--accent)"}));
    const [sx, sy] = xy(one.rows[0]);
    sky.append(svg("circle", {cx: sx, cy: sy, r: 4, "stroke-width": 2, style: "fill:var(--card);stroke:var(--accent)"}));
    const [hx, hy] = xy(top);
    sky.append(svg("text", {x: hx + (hx > mid ? -8 : 8), y: hy - 6, "font-size": 11, "text-anchor": hx > mid ? "end" : "start", "paint-order": "stroke", "stroke-width": 4, style: "fill:var(--text);stroke:var(--card)"}, `${Math.round(top[UP])}°, ${clock(top[S], {})}`));
    sky.append(svg("circle", {id: "pl-dot", r: 6, "stroke-width": 2, visibility: "hidden", style: "fill:var(--accent);stroke:var(--card)"}));
    $("way").replaceChildren(sky);
    $("shift").replaceChildren();
    if (f) $("shift").append(curve(f));
    sdrbox.table($("steps"), ["Time", "Direction", "Height", "Distance", ...(f ? ["Tune to", "Shift"] : []), "Light"], half().map((row) => [clock(row[S]), `${Math.round(row[AZ])}° ${wind(row[AZ])}`, `${Math.round(row[UP])}°`,
      `${Math.round(row[KM])} km`, ...(f ? [`${(shifted(row, f) / 1e6).toFixed(4)} MHz`, `${row[SHARE] > 0 ? "+" : ""}${(f * row[SHARE] / 1000).toFixed(1)} kHz`] : []), row[SUN] ? "sun" : "shadow"]));
    live();
  }
  function half() {
    const out = [];
    for (let s = 0; s <= length(); s += 30) out.push(at(s));
    return out;
  }
  // Where the signal will be: high while it comes, low when it goes.
  function curve(f) {
    const wide = Math.max(260, Math.floor($("shift").clientWidth || 0)), high = 210, left = 58, foot = 20, end = length();
    const most = Math.max(...one.rows.map((r) => Math.abs(f * r[SHARE]))) * 1.08, step = [500, 1000, 2000, 5000, 10000].find((k) => most / k <= 3) || 20000;
    const x = (s) => left + (s / end) * (wide - left - 6), y = (hz) => 6 + (1 - (hz + most) / (2 * most)) * (high - foot - 6);
    const root = svg("svg", {width: wide, height: high, viewBox: `0 0 ${wide} ${high}`, role: "img", style: "display:block",
      "aria-label": `Doppler shift: received at ${(shifted(one.rows[0], f) / 1e6).toFixed(4)} MHz when it rises and ${(shifted(one.rows[one.rows.length - 1], f) / 1e6).toFixed(4)} MHz when it sets`});
    for (let hz = -Math.floor(most / step) * step; hz <= most; hz += step) {
      root.append(svg("line", {x1: left, x2: wide - 6, y1: y(hz), y2: y(hz), style: "stroke:var(--line)"}),
        svg("text", {x: left - 5, y: y(hz) + 3, "font-size": 10, "text-anchor": "end", style: "fill:var(--muted)"}, ((f + hz) / 1e6).toFixed(4)));
    }
    const every = [60, 120, 180, 300].find((k) => (end / k) * 56 < wide - left) || 600, first = new Date(one.start);
    for (let s = (60 - first.getSeconds()) % 60; s < end; s += every) if (x(s) > left + 14 && x(s) < wide - 20) root.append(svg("text", {x: x(s), y: high - 4, "font-size": 10, "text-anchor": "middle", style: "fill:var(--muted)"}, clock(s, {})));
    root.append(svg("polyline", {points: one.rows.map((r) => `${x(r[S]).toFixed(1)},${y(f * r[SHARE]).toFixed(1)}`).join(" "), fill: "none", "stroke-width": 2, "stroke-linejoin": "round", style: "stroke:var(--accent)"}));
    const cross = svg("line", {y1: 6, y2: high - foot, "stroke-width": 1, style: "stroke:var(--text)", visibility: "hidden"});
    const said = svg("text", {y: 16, "font-size": 11, "paint-order": "stroke", "stroke-width": 4, style: "fill:var(--text);stroke:var(--card)"});
    root.append(svg("line", {id: "pl-line", y1: 6, y2: high - foot, "stroke-width": 1, "stroke-dasharray": "2 3", style: "stroke:var(--muted)", visibility: "hidden"}),
      svg("circle", {id: "pl-mark", r: 5, "stroke-width": 2, visibility: "hidden", style: "fill:var(--accent);stroke:var(--card)"}), cross, said);
    root.addEventListener("pointermove", (ev) => {
      const px = ev.clientX - root.getBoundingClientRect().left, s = ((px - left) / (wide - left - 6)) * end;
      if (s < 0 || s > end) return root.dispatchEvent(new Event("pointerleave"));
      const row = at(s), right = px > (left + wide) / 2;
      cross.setAttribute("visibility", "visible"); cross.setAttribute("x1", px); cross.setAttribute("x2", px);
      said.setAttribute("x", right ? px - 6 : px + 6); said.setAttribute("text-anchor", right ? "end" : "start"); said.setAttribute("y", right ? 16 : high - foot - 8);
      said.textContent = `${clock(s)}  ${(shifted(row, f) / 1e6).toFixed(4)} MHz, ${Math.round(row[UP])}° high, ${Math.round(row[KM])} km`;
    });
    root.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); said.textContent = ""; });
    root.plot = {x, y};
    return root;
  }
  // Now: once a second while the pass runs.
  function live() {
    if (!one) return;
    const s = (Date.now() - new Date(one.start)) / 1000, end = length(), f = +$("freq").value || 0, on = s >= 0 && s <= end;
    const marks = [document.getElementById("pl-dot"), document.getElementById("pl-line"), document.getElementById("pl-mark")];
    for (const m of marks) if (m) m.setAttribute("visibility", on ? "visible" : "hidden");
    if (!on) {
      $("live").textContent = s > end ? "This pass is over." : s > -3600 ? `Rises in ${s > -90 ? `${Math.ceil(-s)} s` : `${Math.round(-s / 60)} minutes`} in the ${wind(one.rows[0][AZ])}.` : `Rises at ${clock(0)} in the ${wind(one.rows[0][AZ])}.`;
      return;
    }
    const row = at(s), near = row[SHARE] > 0;
    const R = 88, r = R * (1 - Math.max(0, row[UP]) / 90), a = row[AZ] * Math.PI / 180;
    marks[0].setAttribute("cx", 105 + r * Math.sin(a)); marks[0].setAttribute("cy", 105 - r * Math.cos(a));
    const chart = $("shift").querySelector("svg");
    if (chart && marks[1]) {
      const px = chart.plot.x(s);
      marks[1].setAttribute("x1", px); marks[1].setAttribute("x2", px);
      marks[2].setAttribute("cx", px); marks[2].setAttribute("cy", chart.plot.y(f * row[SHARE]));
    }
    $("live").replaceChildren(el("b", `Now ${Math.round(row[UP])}° high in the ${wind(row[AZ])} (${Math.round(row[AZ])}°)`), `, ${Math.round(row[KM])} km away and ${near ? "coming nearer" : "going away"}.`,
      ...(f ? [" Tune to ", el("b", `${(shifted(row, f) / 1e6).toFixed(4)} MHz`), "."] : []));
  }

  function row(p) {
    const label = `${p.satellite}, ${when(p.start)}`, coming = new Date(p.start) > new Date(state.now);
    const name = [el("b", p.satellite), el("div", `${Math.round(p.max_elevation)}° high`, "small")];
    if (p.about) name.push(el("div", p.about, "muted small"));
    const sends = p.downlinks.map((d) => {
      const line = el("div", `${d.what}, ${mhz(d.freq)}`);
      if (d.note) line.append(el("div", d.note, "muted small"));
      return line;
    });
    const stars = el("span", "★".repeat(p.stars) + "☆".repeat(3 - p.stars));
    stars.setAttribute("role", "img"); stars.setAttribute("aria-label", `${p.stars} of 3 stars`);
    const does = [plan(p)];
    if (state.schedules.length && coming) {
      if (p.why === "left out by hand") does.push(" ", button("Undo", `Let the schedule decide on ${label}`, (b) => choose(p, null, b)));
      else if (p.picked) does.push(" ", button("Undo", `Let the schedule decide on ${label}`, (b) => choose(p, null, b)));
      else if (taken(p)) does.push(" ", button("Leave out", `Do not record ${label}`, (b) => choose(p, false, b)));
      else does.push(" ", button("Record", `Record ${label}`, (b) => choose(p, true, b)));
    }
    if (state.pointing && new Date(p.end) > new Date(state.now)) {
      const a = el("a", "Point at it");
      a.href = `/point?sat=${encodeURIComponent(p.satellite)}${p.downlinks[0] ? `&freq=${p.downlinks[0].freq}` : ""}`;
      does.push(" ", a);
    }
    does.push(" ", button("Details", `Details of ${label}`, () => details(p)));
    return [[when(p.start), el("div", `${mins(p)} min`, "muted small")], name, does, sends,
      [stars, el("div", p.reasons.join("; "), "muted small")]];
  }

  function table() {
    const all = $("all").checked, ahead = state.passes.filter((p) => all || taken(p) || p.picked || p.why === "left out by hand");
    sdrbox.table($("list"), ["Pass", "Satellite", "Plan", "Sends", "Worth"], ahead.map(row));
  }

  function render(res) {
    state = res;
    $("view").hidden = !res.passes.length;
    if (res.error) {
      $("info").textContent = `No passes to show: ${res.error}.`;
      $("credit").textContent = "";
      return;
    }
    const said = [];
    if (res.loading && !res.passes.length) said.push("The orbits of the satellites are being loaded.");
    else if (res.schedules.length) said.push(`${res.schedules.join(", ")} records the most promising passes by itself and decodes them afterwards.`);
    else said.push("Nothing records them yet: these are the passes a schedule would take. The example stations file has one, amateur-satellites.");
    said.push(...res.errors.map((e) => `${e[0].toUpperCase()}${e.slice(1)}.`));
    $("info").textContent = said.join(" ");
    const r = res.reports, credit = [];
    if (r.at) {
      const a = el("a", "status.amsat.org");
      a.href = "https://status.amsat.org"; a.target = "_blank"; a.rel = "noopener";
      credit.push("Satellite status data: AMSAT, ", a, ` (CC BY 4.0), asked ${when(r.at)}. `);
    } else if (r.on && r.error) credit.push(`No reports from AMSAT: ${r.error}. `);
    if (res.checked) credit.push(`List of ${res.satellites} satellites checked ${new Date(res.checked).toLocaleDateString([], {year: "numeric", month: "long", day: "numeric"})}, with SatNOGS (CC BY-SA 4.0).`);
    $("credit").replaceChildren(...credit);
    if (!res.passes.length) return;
    const n = res.passes.filter(taken).length;
    $("key").textContent = `Height above the horizon. Thick: ${res.schedules.length ? "recorded" : "the best ones"} (${n}). Thin: the others.`;
    $("count").textContent = `Show all ${res.passes.length} passes`;
    draw();
    table();
  }

  async function load() {
    last = Date.now();
    try {
      const r = await api("/api/satplan");
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      render(await r.json());
      fail(null);
    } catch (e) { fail(e); }
  }
  $("all").addEventListener("change", table);
  $("freq").addEventListener("change", charts);
  $("close").addEventListener("click", close);
  let width = 0;
  sdrboxResized(() => {
    const now = $("sky").clientWidth;
    if (state && state.passes.length && now && now !== width) { width = now; draw(); charts(); }
  }).observe($("sky"));
  sdrbox.panels.push({
    render(status) {
      const s = status.schedule || {}, sig = JSON.stringify([s.active, s.next && s.next.id, status.satplan]);
      const wait = state && state.loading ? 3000 : 60000;
      if (sig === seen && Date.now() - last < wait) return;
      seen = sig;
      return load();
    },
  });
})();
