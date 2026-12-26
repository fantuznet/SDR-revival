// Satellites worth recording: the passes of the next 24 hours of amateur satellites
// and the ISS (satplan.py), how promising each is and why, what the schedule will
// record, and buttons to record another one or to leave one out.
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
      const mark = svg("polyline", {points, fill: "none", "stroke-width": 2, "stroke-linejoin": "round",
        style: `stroke:var(${on ? "--accent" : "--line"})`, "data-on": on ? 1 : 0});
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
    $("key").textContent = `Height above the horizon. Blue: ${res.schedules.length ? "recorded" : "the best ones"} (${n}). Grey: the others.`;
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
  let width = 0;
  new ResizeObserver(() => {
    const now = $("sky").clientWidth;
    if (state && state.passes.length && now && now !== width) { width = now; draw(); }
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
