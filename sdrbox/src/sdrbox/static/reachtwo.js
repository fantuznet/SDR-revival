// Two antennas in one picture: a chapter of the 3D reception map. Two radios of the
// same time, or one radio before and after a change (/api/reception/two). It draws
// both covered spaces in the place of the one, a compass with both reaches, and for
// two radios the minutes in which an aircraft was heard by one of them only.
//
// A is full and has a solid edge, B is striped and has a dashed one, and the words
// stand in the picture: at night every colour is red.
"use strict";
(window.sdrboxReach ||= []).push((r3) => {
  const {$, esc, num, away, tall, compass, SHAPE, RAD, rgb} = r3, farKm = r3.units.far.km;
  const WHAT = {half: "heard half of the time", most: "heard 9 times of 10", far: "furthest heard"};
  const LAYERS = ["two-both", "two-only", "two-lines"], HIDDEN = ["skin", "reach", "ideal", "points"];  // the points are those of one antenna
  let got = null, on = false, what = "half", level = null, chosen = {a: null, b: null}, rims = [], words3d = [], asked = "";
  const inks = () => [r3.T.path.direct, r3.T.path.edge];
  const shown = () => (got && got.shapes && (got.shapes[what] || got.shapes.far)) || null;
  const kind = () => (got.shapes[what] ? what : "far");
  const day = (t) => new Date(t * 1000).toLocaleDateString();
  const side = (k) => got.sides[k === "a" ? 0 : 1];
  // What tells the two apart: the radio, or for one radio the setup.
  const name = (k) => { const [a, b] = got.sides, s = side(k); return a.device !== b.device && a.label === b.label ? s.device : a.device === b.device ? s.label : `${s.device}, ${s.label}`; };
  const inner = (s) => s.inner || s.outer.map((row) => row.map(() => 0));
  const pick = (f) => { const s = shown(), rows = (x, y) => x.map((row, j) => row.map((km, i) => f(km, y[j][i]))); return rows(s.a.outer, s.b.outer); };

  for (const l of LAYERS) r3.layer(l);
  const bar = r3.bar("r3-two-bar");

  // ---- the picture ----
  function build() {
    const both = [], only = [], lines = [];
    rims = []; words3d = [];
    const s = on && !r3.survey ? shown() : null;
    if (s) {
      const H = got.heights, last = H.length - 1, near = {outer: pick(Math.min), inner: inner(s.a).map((row, j) => row.map((km, i) => Math.max(km, inner(s.b)[j][i])))}, far = pick(Math.max);
      r3.body(both, lines, near, H, () => rgb(r3.T.muted), 0.24);
      const ink = inks().map(rgb), step = 2.5, p = (deg, km, j) => r3.at(deg, km, r3.lid(km, H[j]));
      const sector = (deg) => Math.floor((((deg % 360) + 360) % 360) / 10) % 36, lo = (deg, j) => SHAPE.smooth(near.outer[j], deg), hi = (deg, j) => Math.max(lo(deg, j), SHAPE.smooth(far[j], deg));
      for (let deg = 0; deg < 360; deg += step) {
        const mid = deg + step / 2, i = sector(mid);
        for (let j = 0; j <= last; j++) {
          const who = s.a.outer[j][i] >= s.b.outer[j][i] ? 0 : 1, to = who ? deg + step / 2 : deg + step, c = ink[who], a = who ? 0.8 : 0.5;  // B: one stripe of two
          if (hi(mid, j) - lo(mid, j) < Math.max(5, 0.04 * hi(mid, j))) continue;  // nearly the same: no crumbs
          if (j) r3.quad(only, p(deg, hi(deg, j - 1), j - 1), p(deg, hi(deg, j), j), p(to, hi(to, j), j), p(to, hi(to, j - 1), j - 1), c, c, c, c, 0.7 * a);
          if (j === last) for (let k = 0; k < 4; k++) {
            const on2 = (d, t) => p(d, lo(d, j) + (hi(d, j) - lo(d, j)) * t, j);
            r3.quad(only, on2(deg, k / 4), on2(deg, (k + 1) / 4), on2(to, (k + 1) / 4), on2(to, k / 4), c, c, c, c, a);
          }
        }
      }
      rims = [s.a, s.b].map((x) => [...Array(181).keys()].map((i) => p(2 * i, SHAPE.smooth(x.outer[last], 2 * i), last)));
      // The words stand over the largest piece that only one of them covers.
      [[s.a, s.b, "only A"], [s.b, s.a, "only B"]].forEach(([x, y, text], k) => {
        const land = x.outer[last].map((km, i) => Math.max(0, km * km - y.outer[last][i] ** 2)), sum = land.map((v, i) => v + land[(i + 35) % 36] + land[(i + 1) % 36]), i = sum.indexOf(Math.max(...sum));
        if (s.pct[k ? "b" : "a"] >= 2) words3d.push([text, p(i * 10 + 5, 0.5 * (x.outer[last][i] + y.outer[last][i]), last)]);
      });
    }
    r3.upload("two-both", "blend", both); r3.upload("two-only", "blend", only); r3.upload("two-lines", "line", lines);
  }
  r3.on("build", build);
  r3.on("label", (put, g) => {
    if (!rims.length || r3.inside) return;
    // Nearer to the colour of the words than the space under them, or they drown in it at night.
    const [a, b] = inks().map((c) => r3.hex(r3.mix(rgb(c), rgb(r3.T.text), 0.4)));
    for (const [i, ink, dash] of [[0, a, []], [1, b, [9, 6]]]) { r3.trace(g, rims[i], r3.T.bg, dash, 6); r3.trace(g, rims[i], ink, dash, 3); }
    for (const [text, at] of words3d) put(text, at, "600 14px system-ui, sans-serif", r3.T.text);
    if (r3.cam.space.pitch >= 60) return;
    // How high this edge is, on the side where no other words stand.
    const top = got.heights.at(-1), taken = words3d.map(([, at]) => r3.project(at)).filter(Boolean);
    for (const turn of [90, -90]) {
      const deg = r3.cam.space.yaw + turn, km = Math.max(...[shown().a, shown().b].map((x) => SHAPE.smooth(x.outer.at(-1), deg))), at = r3.at(deg, km * 1.03, r3.lid(km, top)), q = r3.project(at);
      if (km < 1 || !q || taken.some((t) => Math.abs(t[1] - q[1]) < 22 && Math.abs(t[0] - q[0]) < 160)) continue;
      g.textAlign = turn > 0 ? "left" : "right"; put(`${tall(top)} up`, at); g.textAlign = "center";
      break;
    }
  });
  r3.key(() => (on && shown() && r3.view === "space" ? `<span>${SHAPE.edge(inks()[0])}solid edge and full: A (${esc(name("a"))})</span><span>${SHAPE.edge(inks()[1], "dashed")}dashed edge and striped: B (${esc(name("b"))})</span><span class="muted">pale: both · ${WHAT[kind()]}</span>` : ""));

  function show3d(want) {
    on = want && !!shown();
    if (on) r3.take("two", () => show3d(false)); else r3.leave("two");
    r3.hide(HIDDEN, on); r3.quiet("two", on);  // and they do not answer the pointer
    controls(); r3.draw(true);
  }
  const options = (now) => Object.entries(WHAT).filter(([k]) => got.shapes[k]).map(([k, w]) => `<option value="${k}"${k === now ? " selected" : ""}>${w}</option>`).join("");
  function controls() {
    bar.hidden = !on || r3.view !== "space";
    if (on) r3.patch(bar, `<span><b>Two antennas</b>: A ${esc(name("a"))}, B ${esc(name("b"))}</span><label>Space <select data-two="what">${options(kind())}</select></label><button class="small" data-two="off">Back to one antenna</button>`);
    const b = $("r3-two-3d");
    if (b) { b.setAttribute("aria-pressed", on); b.classList.toggle("primary", !on); b.textContent = on ? "Back to one antenna in the 3D picture" : "Show both in the 3D picture"; }
  }

  // ---- the chapter ----
  const pct = (v, all) => (all < (got.pair ? got.pair.few : 20) ? "too few" : v && v / all < 0.01 ? "< 1 %" : `${num(100 * v / all)} %`);
  const PARTS = [["only_a", "only A"], ["both", "both"], ["only_b", "only B"], ["neither", "neither"]];
  const fill = (k) => { const [a, b] = inks(), T = r3.T; return {only_a: [a, ""], both: [T.muted, 0.35], only_b: ["url(#r3-two-b)", ""], neither: ["none", ""]}[k]; };
  const stripes = () => { const b = inks()[1]; return `<defs><pattern id="r3-two-b" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="6" fill="${b}" opacity=".15"/><path d="M0 1.5H6" stroke="${b}" stroke-width="2.4"/></pattern></defs>`; };
  const swatch = (k) => { const [c, o] = fill(k); return `<svg width="14" height="12" aria-hidden="true" style="margin-right:5px;vertical-align:-1px"><rect x=".5" y=".5" width="13" height="11" fill="${c}"${o ? ` fill-opacity="${o}"` : ""} stroke="${r3.T.muted}"/></svg>`; };
  // How many of the aircraft each of them hears at every distance.
  function rings(room) {
    const p = got.pair, T = r3.T, W = Math.max(290, Math.min(520, room)), H = 230, L = 46, B = 40, top = 10, n = p.rings.length, wide = (W - L - 6) / n, Y = (v) => top + (H - B - top) * (1 - v), f = Object.fromEntries(p.fields.map((k, i) => [k, i]));
    const edge = (i) => (i === n - 1 ? `over ${away(p.ring_km[i])}` : `${num(p.ring_km[i] / farKm)} to ${away(p.ring_km[i + 1])}`);
    const cols = p.rings.map((r, i) => {
      const all = r.reduce((a, b) => a + b, 0), x = L + i * wide;
      if (all < p.few) return `<text x="${x + wide / 2}" y="${Y(0.5)}" text-anchor="middle">too few</text>`;
      let from = 0;
      return PARTS.map(([k, w]) => {
        const v = r[f[k]] / all, y = Y(from + v), h = Y(from) - y, [c, o] = fill(k);
        from += v;
        return v ? `<rect x="${(x + 3).toFixed(1)}" y="${y.toFixed(1)}" width="${(wide - 6).toFixed(1)}" height="${h.toFixed(1)}" fill="${c}"${o ? ` fill-opacity="${o}"` : ""} stroke="${T.muted}" stroke-width=".7"><title>${edge(i)}, ${w}: ${num(r[f[k]])} of ${num(all)} aircraft minutes</title></rect>${h > 15 ? `<text x="${(x + wide / 2).toFixed(1)}" y="${(y + h / 2 + 4).toFixed(1)}" text-anchor="middle" fill="${T.text}" stroke="${T.card}" stroke-width="3" paint-order="stroke">${num(100 * v)} %</text>` : ""}` : "";
      }).join("");
    }).join("");
    return `<svg viewBox="0 0 ${W} ${H}" id="r3-two-rings" role="img" aria-label="Aircraft minutes by distance: heard by A only, by both, by B only, by neither. ${esc(r3.units.words(p.words))}" style="width:100%;max-width:${W}px;height:auto;font-size:11px;fill:${T.muted}">${stripes()}${[0, 0.5, 1].map((v) => `<line x1="${L}" x2="${W - 6}" y1="${Y(v)}" y2="${Y(v)}" stroke="${T.line}"/><text x="${L - 5}" y="${Y(v) + 4}" text-anchor="end">${100 * v} %</text>`).join("")}${cols}
      ${p.rings.map((_, i) => `<text x="${(L + i * wide).toFixed(1)}" y="${H - B + 14}" text-anchor="middle">${away(p.ring_km[i])}</text>`).join("")}${wide > 70 ? `<text x="${W - 6}" y="${H - B + 14}" text-anchor="end">further</text>` : ""}<text x="${(L + W) / 2}" y="${H - 6}" text-anchor="middle">distance from the antenna</text></svg>
      <div class="muted" style="display:flex;flex-wrap:wrap;gap:2px 12px">${PARTS.map(([k, w]) => `<span>${swatch(k)}${k === "neither" ? "heard by neither at that moment" : `heard by ${w.replace(/^only (.)/, "$1 only")}`}</span>`).join("")}</div>`;
  }
  function byWay() {
    const s = shown(), p = got.pair && got.pair.sums ? got.pair : null, h = level;
    return `<tr><th>Direction</th><th>A reaches</th><th>B reaches</th>${p ? "<th>Aircraft minutes</th><th>A hears</th><th>B hears</th><th>only A</th><th>only B</th>" : ""}</tr>` + s.a.outer[h].map((km, i) => {
      const d = p ? p.directions[i] : null, all = d ? d.reduce((x, y) => x + y, 0) : 0;
      return `<tr><td>${i * 10}-${i * 10 + 10}° ${compass(i * 10 + 5)}</td><td>${away(km)}</td><td>${away(s.b.outer[h][i])}</td>${d ? `<td>${num(all)}</td><td>${pct(d[0] + d[1], all)}</td><td>${pct(d[0] + d[2], all)}</td><td>${pct(d[1], all)}</td><td>${pct(d[2], all)}</td>` : ""}</tr>`;
    }).join("");
  }
  const chooser = (k) => `<label>${k.toUpperCase()} <select data-two="${k}" style="max-width:min(420px,75vw)">${got.choices.map((c) => `<option value="${esc(c.id)}"${c.id === got[k] ? " selected" : ""}>${esc(c.device)}: ${esc(c.label)}${c.until ? ` (${c.started ? `${day(c.started)} ` : ""}to ${day(c.until)})` : " (now)"}</option>`).join("")}</select></label>`;
  function chapter(el) {
    if (!got) return;
    if (!got.a) { el.innerHTML = `<p style="margin:4px 0">${esc(got.why)}</p>`; return; }
    const s = shown(), p = got.pair, words = (t) => esc(r3.units.words(t)), wide = $("r3-two-ways")?.open;
    if (level === null || level >= got.heights.length) level = got.heights.length - 1;
    const share = got.sides.map((x, i) => (x.heard_pct == null ? "" : `${"AB"[i]} ${x.heard_pct} % of ${num(x.minutes)}`)).filter(Boolean).join(", ");
    el.innerHTML = `<div class="row" style="flex-wrap:wrap;align-items:center;gap:8px 12px">${chooser("a")}${chooser("b")}${s ? `<button class="primary small" id="r3-two-3d" data-two="3d" aria-pressed="false">Show both in the 3D picture</button>` : ""}</div>
      ${got.demo && p ? `<p class="muted" style="margin:6px 0">In this made-up demo the radio ${esc(got.sides.find((x) => x.receptions && !r3.data.sources.some((q) => q.kind === "adsb" && q.device === x.device))?.device || got.sides[1].device)} hears aircraft in this chapter only.</p>` : ""}
      ${p || s ? `<p style="margin:8px 0 2px;font-size:15px;font-weight:600" id="r3-two-verdict">${words(p ? p.verdict || "" : s.verdict)}</p>` : ""}${p ? `<p style="margin:2px 0" id="r3-two-words">${words(p.words)}</p>` : ""}
      ${s ? `<p style="margin:4px 0" id="r3-two-space">${words(s.words)}</p>` : ""}${got.unsure ? `<p class="muted" style="margin:4px 0">${words(got.unsure)}</p>` : ""}
      ${s ? `<div style="display:flex;flex-wrap:wrap;gap:10px 24px;align-items:flex-start;margin-top:8px"><div style="flex:1 1 300px;max-width:440px;min-width:0"><h3 style="margin:0 0 4px">Reach by direction</h3>
        <div class="row" style="flex-wrap:wrap;align-items:center;gap:8px"><label>Space <select data-two="what">${options(kind())}</select></label><label>at <select data-two="level">${got.heights.map((h, i) => `<option value="${i}"${i === level ? " selected" : ""}>${tall(h)}</option>`).join("")}</select></label></div>
        <div id="r3-two-compass">${SHAPE.duel(s.a.outer[level], s.b.outer[level], {T: r3.T, away, farKm, ink: inks(), only: ["only A", "only B"], title: `Reach of both antennas in every direction, aircraft at ${tall(got.heights[level])}, ${WHAT[kind()]}. ${words(s.words)}`})}</div>
        <div class="muted" style="display:flex;flex-wrap:wrap;gap:2px 12px"><span>${SHAPE.edge(inks()[0])}A: ${esc(name("a"))}</span><span>${SHAPE.edge(inks()[1], "dashed")}B: ${esc(name("b"))}</span></div></div>
        ${p && p.sums ? `<div style="flex:1 1 300px;max-width:540px;min-width:0"><h3 style="margin:0 0 4px">Who hears the aircraft at every distance <span class="sub">of ${num(p.minutes)} aircraft minutes</span></h3>${rings(el.clientWidth)}</div>` : ""}</div>
      <details style="margin-top:8px" id="r3-two-ways"><summary>By direction <span class="muted">both antennas in a table</span></summary><div style="overflow:auto;max-height:340px"><table id="r3-two-table" style="white-space:nowrap"></table></div></details>` : ""}
      <p class="muted" style="margin:8px 0">${p ? "An aircraft that one radio heard was certainly there for the other one, so this is a fairer test than the gaps in what each of them hears. A minute counts only while both radios were receiving. Aircraft that neither of them ever heard are unknown." : `The two saw the traffic of different days, so small differences say nothing: compare the directions, and leave each of them running for some days.${share ? ` Heard of the aircraft that were there, by its own count: ${share} aircraft minutes.` : ""}`}</p>`;
    controls();
    const ways = $("r3-two-ways");
    if (ways) { ways.addEventListener("toggle", () => { if (ways.open) $("r3-two-table").innerHTML = byWay(); }); ways.open = !!wide; }
  }
  async function ask() {
    const q = r3.query({kind: null, device: null, setup: null, survey: null, a: chosen.a, b: chosen.b});
    asked = q;
    const r = await r3.api(`/api/reception/two?${q}`);
    if (r.status === 409 && chosen.a) { chosen = {a: null, b: null}; return ask(); }  // that setup is gone
    if (!r.ok) throw new Error(await r3.detail(r));
    const d = await r.json();
    if (asked !== q) return;  // another choice was made meanwhile
    got = d;
    if (on && !shown()) show3d(false);
    if (on) r3.draw(true);
    controls();
  }
  const fold = r3.fold("r3-two", "Two antennas in one picture", "what does a second one add", async (el) => { await ask(); chapter(el); });
  r3.on("load", () => { if (r3.survey && on) show3d(false); if (on && !fold.el.open) ask().catch(r3.fail); });
  r3.on("show", () => { if (got && got.a) controls(); });
  async function change(e) {
    const k = e.target.dataset.two, v = e.target.value;
    if (k === "a" || k === "b") {
      // The other one of a pair cannot be the same: they change places.
      const other = k === "a" ? "b" : "a", was = chosen.a ? chosen : got;
      chosen = {[k]: v, [other]: was[other] === v ? was[k] : was[other]};
      await fold.again();
    } else if (k === "what") what = v;
    else if (k === "level") level = +v;
    else return;
    if (fold.el.open) chapter(fold.body);
    controls(); if (r3.data) r3.hide([], on); r3.draw(true);
  }
  const click = (e) => { const k = e.target.dataset.two; if (k === "3d") { show3d(!on); if (on) { r3.look("space"); $("r3-stage").scrollIntoView({block: "nearest"}); } } if (k === "off") show3d(false); };
  for (const el of [bar, fold.body]) { el.addEventListener("change", (e) => change(e).catch(r3.fail)); el.addEventListener("click", click); }
});
