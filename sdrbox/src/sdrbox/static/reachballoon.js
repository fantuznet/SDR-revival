// Weather balloons in the 3D reception map (reachballoon.py): how much of the
// signal of each flight came through at every height above the horizon, and one
// flight as a line through the picture. Double where it was heard, dashed where
// a part of it was missed.
"use strict";
(window.sdrboxReach ||= []).push((r3) => {
  const {$, esc, api, units, num, away, tall, compass, detail, fail} = r3;
  const NEWEST = 6;
  let list = null, flight = null, pts = [], asked = 0;

  const part = (heard, sent) => (sent ? `${num(100 * heard / sent, heard < sent && heard / sent > 0.995 ? 1 : 0)} %` : "not counted");
  const clock = (ts) => new Date(ts * 1000).toLocaleString([], {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});
  const hour = (ts) => new Date(ts * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  const deg = (v) => `${num(v, 1).replace("-", "−")}°`;
  const name = (f) => `${f.model || "sonde"} ${f.serial}`;
  // Three of four frames since the point before came through, or, without a count, no long silence.
  const heard = (a, b) => (b.sent ? b.heard >= 0.75 * b.sent : b.t - a.t <= flight.gap_s) && b.t - a.t <= 4 * flight.gap_s;

  // ---- in the picture ----
  const place = (p) => r3.at(p.az, p.km, (p.alt - r3.eye()) / 1000 - r3.drop(p.km));
  function show(f) {
    flight = f;
    pts = f ? f.points.map((p) => ({...p, pos: place(p)})) : [];
    bar();
    if (f) r3.take("balloon", () => { show(null); table(); }); else r3.leave("balloon");
    r3.quiet("balloon", !!f);
    r3.hide([], true);  // hides nothing: draws, and writes the legend again
  }
  r3.on("load", () => { for (const p of pts) p.pos = place(p); });
  const row = r3.bar("r3-balloon-bar");
  function bar() {
    row.hidden = !flight;
    row.innerHTML = flight ? `<span>In the picture: weather balloon <b>${esc(name(flight))}</b>, ${clock(flight.first)}</span> <button class="small" id="r3-balloon-hide">Hide the balloon</button>` : "";
    if (flight) $("r3-balloon-hide").onclick = () => { show(null); table(); };
  }
  r3.on("label", (put, g) => {
    if (!pts.length) return;
    const T = r3.T, on = pts.map((p) => r3.project(p.pos)), foot = pts.map((p) => r3.project(r3.at(p.az, p.km, r3.zOf(p.az, p.km))));
    const line = (test, width, colour, dash = []) => {
      g.lineWidth = width; g.strokeStyle = colour; g.setLineDash(dash); g.lineCap = dash.length ? "butt" : "round";
      g.beginPath();
      for (let i = 1; i < pts.length; i++) if (test(i) && on[i - 1] && on[i]) { g.moveTo(on[i - 1][0], on[i - 1][1]); g.lineTo(on[i][0], on[i][1]); }
      g.stroke();
    };
    const good = (i) => heard(pts[i - 1], pts[i]), bad = (i) => !good(i);
    g.save();
    g.globalAlpha = 0.45; g.lineWidth = 1; g.strokeStyle = T.text; g.setLineDash([1, 4]);  // its way over the land
    g.beginPath(); foot.forEach((s, i) => { if (s && i && foot[i - 1]) { g.moveTo(foot[i - 1][0], foot[i - 1][1]); g.lineTo(s[0], s[1]); } }); g.stroke();
    g.globalAlpha = 1;
    line(good, 8, T.bg); line(good, 6, T.why.overhead); line(good, 2, T.bg);  // two lines side by side
    line(bad, 4, T.bg); line(bad, 2, T.text, [5, 5]);
    g.setLineDash([]);
    const taken = [], bold = "600 12px system-ui, sans-serif";
    const write = (text, p, dx, font) => {
      const s = r3.project(p);
      if (!s) return;
      g.font = font || "12px system-ui, sans-serif";
      const w = g.measureText(text).width, x = s[0] + dx + (dx < 0 ? -w : 0), box = [x - 2, s[1] - 8, x + w + 2, s[1] + 8];
      if (taken.some((b) => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1])) return;
      taken.push(box);
      g.textAlign = "left"; g.lineWidth = 3; g.strokeStyle = T.bg; g.strokeText(text, x, s[1]); g.fillStyle = font ? T.text : T.muted; g.fillText(text, x, s[1]); g.textAlign = "center";
    };
    const k = pts.reduce((m, p, i) => (p.alt > pts[m].alt ? i : m), 0), top = pts[k], s = on[k];
    if (s) {
      if (flight.burst) {  // a star where it burst
        g.lineWidth = 2; g.strokeStyle = T.text; g.beginPath();
        for (let a = 0; a < 4; a++) { const x = Math.cos(a * Math.PI / 4) * 9, y = Math.sin(a * Math.PI / 4) * 9; g.moveTo(s[0] - x, s[1] - y); g.lineTo(s[0] + x, s[1] + y); }
        g.stroke();
      }
      write(`${flight.burst ? "burst" : "highest heard"} ${tall(top.alt)}`, top.pos, 13, bold);
    }
    write(`first heard ${tall(pts[0].alt)}`, pts[0].pos, 10, bold);
    if (pts.length > 1) write(`last heard ${tall(pts.at(-1).alt)}`, pts.at(-1).pos, 10, bold);
    // Marks at round heights, up and down.
    const step = units.miles ? 20000 * 0.3048 : 5000;
    for (let i = 1; i < pts.length; i++) {
      const [a, b] = [pts[i - 1], pts[i]], m = (a.alt < b.alt ? Math.floor(b.alt / step) : Math.floor(a.alt / step)) * step;
      if (m <= 0 || m <= Math.min(a.alt, b.alt) || m > Math.max(a.alt, b.alt) || Math.abs(m - top.alt) < step / 4) continue;
      const t = (m - a.alt) / (b.alt - a.alt), p = a.pos.map((v, j) => v + t * (b.pos[j] - v)), q = r3.project(p);
      if (!q) continue;
      const side = i <= k ? -1 : 1;
      g.lineWidth = 2; g.strokeStyle = T.text; g.beginPath(); g.moveTo(q[0] - 6, q[1]); g.lineTo(q[0] + 6, q[1]); g.stroke();
      write(tall(m), p, 10 * side);
    }
    g.restore();
  });
  const spot = (p, i) => {
    const since = i && p.sent ? `${part(p.heard, p.sent)} of ${num(p.sent)} frames received since the point before` : "";
    return `<b>${esc(name(flight))}</b> on ${esc(flight.device)}<br>${away(p.km, p.km < 20 ? 1 : 0)}, ${Math.round(p.az)}° ${compass(p.az)}, ${tall(p.alt)}, elevation ${p.deg.toFixed(1)}°<br>${{direct: "in direct sight", edge: "land in the way, bent over it", beyond: "hidden behind the land"}[p.path]}${since ? `<br>${since}` : ""}<br><span class="muted">${clock(flight.first + p.t)} · click for the profile</span>`;
  };
  r3.dots(() => pts.map((p, i) => ({
    pos: p.pos, tip: () => spot(p, i),
    pick: () => r3.choose({lat: p.lat, lon: p.lon, kind: "other", device: flight.device, path: p.path, alt: p.alt, km: p.km, az: p.az, el: p.deg, n: 1, ts: flight.first + p.t, pos: p.pos}),
  })));
  r3.key(() => (flight ? `<span><svg width="26" height="10" aria-hidden="true" style="vertical-align:-1px;margin-right:5px"><path d="M1 3H25M1 7H25" stroke="${r3.T.why.overhead}" stroke-width="2"/></svg>balloon heard</span><span><svg width="26" height="10" aria-hidden="true" style="vertical-align:-1px;margin-right:5px"><path d="M1 5H25" stroke="${r3.T.text}" stroke-width="2" stroke-dasharray="5 4"/></svg>a quarter of its signal missed, or more</span>` : ""));

  // ---- the chapter ----
  const range = (r) => (r.from <= -90 ? `under ${r.to}°` : `${r.from} to ${r.to}°`);
  function words(d) {
    const v = d.verdict, out = [], s = v.sure;
    if (v.sent < d.enough) out.push(d.flights.length === d.uncounted ? "These flights were stored without a count of their frames, by an older version. The next ones have it." : `Too little to judge the antenna: ${num(v.sent)} frames so far. A flight has some thousand.`);
    else if (s) out.push(`<b>${s.from <= 0 ? `From the horizon up to ${s.to}°` : `Between ${s.from}° and ${s.to}° above the horizon`} this antenna hears 400 MHz surely</b>: ${part(s.share, 1)} of the frames came through.`);
    else if (v.best) out.push(`<b>At no height above the horizon does this antenna hear 400 MHz surely.</b> The best is ${range(v.best)}, with ${part(v.best.share, 1)} of the frames.`);
    if (s && v.weak) out.push(`Weakest ${v.weak.from < s.from ? "below" : "above"} that is ${range(v.weak)}: ${part(v.weak.share, 1)}, although no land is in the way there. Something beside the antenna may hide them there, or they were too far away.`);
    if (v.sent >= d.enough) {
      const o = v.overhead;
      out.push(o.share == null ? `No balloon was high enough over the antenna to say what it hears above ${o.from}°.`
        : o.weak ? `Overhead it loses them: above ${o.from}° only ${part(o.share, 1)} came through. An upright antenna hears little straight up, so this is normal.`
          : `Overhead it keeps them: ${part(o.share, 1)} above ${o.from}°.`);
    }
    if (v.down) out.push(`On the way down it follows them to about ${tall(v.down.alt)} above the sea, ${away(v.down.km, 1)} away: an elevation of ${deg(v.down.deg)}${v.down.flights > 1 ? `, in the middle of ${v.down.flights} flights` : ""}.`);
    return out;
  }
  // The share by elevation: the sky stands upright, straight up on top.
  function chart(d, room) {
    const T = r3.T, rows = d.elevation.slice().reverse(), W = Math.max(290, Math.min(560, room)), L = 74, top = 20, H = top + rows.reduce((h, r) => h + (r.sent ? 19 : 0) + (r.hidden_sent ? 15 : 0) + 5, 0) + 36, right = 112, X = (v) => L + (W - L - right) * v;
    let y = top;
    const bars = rows.map((r) => {
      const from = y, out = [];
      const one = (h, n, tallness, hidden) => {
        const few = n < d.enough, share = h / n;
        out.push(`<rect x="${L}" y="${y}" width="${Math.max(1, X(share) - L).toFixed(1)}" height="${tallness}" rx="2" fill="${hidden ? "url(#r3-b-land)" : T.path.direct}" ${hidden ? `stroke="${T.high}"` : ""} ${few ? 'opacity=".45"' : ""}><title>${range(r)} above the horizon, ${hidden ? "land in the way" : "direct sight"}: ${num(h)} of ${num(n)} frames</title></rect><text x="${W - right + 6}" y="${y + tallness / 2 + 4}" fill="${hidden ? T.muted : T.text}">${few ? "too few" : `${part(h, n)}${hidden ? " behind land" : ""}`}</text>`);
        y += tallness + 3;
      };
      if (r.sent) one(r.heard, r.sent, 16, false);
      if (r.hidden_sent) one(r.hidden_heard, r.hidden_sent, 12, true);
      out.push(`<text x="${L - 6}" y="${(from + y - 3) / 2 + 4}" text-anchor="end">${range(r)}</text>`);
      y += 5;
      return out.join("");
    }).join("");
    const v = d.verdict, say = v.sure ? `Surely heard from ${Math.max(0, v.sure.from)} to ${v.sure.to} degrees above the horizon, ${part(v.sure.share, 1)}${v.overhead.share == null ? "" : `; above ${v.overhead.from} degrees ${part(v.overhead.share, 1)}`}` : "No height is heard surely";
    return `<svg viewBox="0 0 ${W} ${H}" id="r3-balloon-shares" role="img" aria-label="Share of the frames received at every height above the horizon. ${say}." style="width:100%;max-width:${W}px;height:auto;font-size:11px;fill:${T.muted}">
      <defs><pattern id="r3-b-land" width="6" height="6" patternUnits="userSpaceOnUse"><path d="M-1 7L7 -1M-1 1L1 -1M5 7L7 5" stroke="${T.high}" stroke-width="1.5"/></pattern></defs>
      ${[0, 0.25, 0.5, 0.75, 1].map((s) => `<line x1="${X(s)}" x2="${X(s)}" y1="${top - 4}" y2="${H - 34}" stroke="${T.line}"/><text x="${X(s)}" y="${H - 20}" text-anchor="middle">${100 * s} %</text>`).join("")}
      <text x="${L - 6}" y="${top - 8}" text-anchor="end">elevation</text>${bars}
      <text x="${(L + W - right) / 2}" y="${H - 4}" text-anchor="middle">share of the frames received</text></svg>
      ${rows.some((r) => r.hidden_sent) ? `<div class="muted">Hatched: the balloon was behind the land at that moment, or just over its edge.</div>` : ""}`;
  }
  // The height of one flight over the time, and what the land hides under it.
  function profile(f, room) {
    const T = r3.T, p = f.points, W = Math.max(290, Math.min(760, room)), H = 230, L = 70, B = 38, top = 14, end = Math.max(60, p.at(-1).t), hi = 1.12 * f.top_m;
    const X = (t) => L + (W - L - 12) * t / end, Y = (m) => top + (H - B - top) * (1 - Math.max(0, m) / hi), at = (q) => `${X(q.t).toFixed(1)} ${Y(q.alt).toFixed(1)}`;
    const ys = r3.SHAPE.tidy(hi / units.short.m, 5) * units.short.m, xs = r3.SHAPE.tidy(end / 60, W < 480 ? 4 : 8);
    const runs = {good: "", bad: ""};
    for (let i = 1; i < p.length; i++) runs[heard(p[i - 1], p[i]) ? "good" : "bad"] += `M${at(p[i - 1])}L${at(p[i])}`;
    const land = p.filter((q) => q.clear_m != null), k = p.reduce((m, q, i) => (q.alt > p[m].alt ? i : m), 0), high = p[k], missed = p.slice(1).filter((q, i) => !heard(p[i], q)).length;
    const tag = (q, text, anchor, dx, dy) => `<text x="${X(q.t) + dx}" y="${Y(q.alt) + dy}" text-anchor="${anchor}" fill="${T.text}" ${r3.halo()}>${text}</text>`;
    let ticks = "";
    for (let m = 0; m <= hi; m += ys) ticks += `<line x1="${L}" x2="${W - 12}" y1="${Y(m)}" y2="${Y(m)}" stroke="${T.line}"/><text x="${L - 5}" y="${Y(m) + 4}" text-anchor="end">${tall(m)}</text>`;
    for (let m = 0; m * 60 <= end; m += xs) ticks += `<text x="${X(m * 60)}" y="${H - B + 15}" text-anchor="middle">${num(m)} min</text>`;
    return `<svg viewBox="0 0 ${W} ${H}" id="r3-balloon-profile" role="img" aria-label="Height of ${esc(name(f))} over the time: ${f.burst ? "burst at" : "heard up to"} ${tall(f.top_m)}, ${part(f.heard, f.sent)} of its frames received${missed ? ", with gaps" : ""}" style="width:100%;max-width:${W}px;height:auto;font-size:11px;fill:${T.muted}">${ticks}
      ${land.length > 1 ? `<path d="M${X(land[0].t)} ${Y(0)}${land.map((q) => `L${X(q.t).toFixed(1)} ${Y(q.clear_m).toFixed(1)}`).join("")}L${X(land.at(-1).t)} ${Y(0)}Z" fill="${T.high}" opacity=".85"><title>Hidden by the land from the antenna</title></path>` : ""}
      <path d="${runs.good}" fill="none" stroke="${T.why.overhead}" stroke-width="6" stroke-linecap="round"/><path d="${runs.good}" fill="none" stroke="${T.card}" stroke-width="2" stroke-linecap="round"/>
      <path d="${runs.bad}" fill="none" stroke="${T.text}" stroke-width="2" stroke-dasharray="5 4"/>
      ${tag(high, `${f.burst ? "burst" : "highest heard"} ${tall(high.alt)}`, X(high.t) > W - 90 ? "end" : "middle", 0, -8)}${tag(p[0], away(p[0].km), "start", 4, -18)}${p.length > 1 ? tag(p.at(-1), away(p.at(-1).km), "end", -4, -30) : ""}
      <text x="${(L + W) / 2}" y="${H - 5}" text-anchor="middle">time since ${hour(f.first)}, when it was first heard</text></svg>
      <div class="muted">${r3.sea}. Double line: received. Dashed: a quarter of the frames of that minute were missed, or more. At the ends: how far away it was.${land.length > 1 ? " Filled at the bottom: what the land hides from the antenna on the way there." : ""}</div>`;
  }
  const rows = (some) => some.map((f) => `<tr><td><button class="small${flight && flight.id === f.id ? " primary" : ""}" data-balloon="${f.id}" aria-pressed="${!!flight && flight.id === f.id}" aria-label="Show the flight of ${clock(f.first)} in the picture">Show</button></td><td>${clock(f.first)}</td><td>${esc(name(f))}</td><td style="text-align:right">${part(f.heard, f.sent)}</td><td style="text-align:right">${tall(f.top_m)}${f.burst ? "" : " *"}</td><td style="text-align:right">${away(f.far.km)}</td>${["up", "down"].map((w) => `<td>${f[w] ? `${deg(f[w].deg)}, ${away(f[w].km)} ${compass(f[w].az)} <span class="muted">(skyline ${deg(f[w].skyline)})</span>` : `<span class="muted">not heard</span>`}</td>`).join("")}<td style="text-align:right">${num(f.steepest)}°</td></tr>`).join("");
  const head = `<tr><th></th><th>First heard</th><th>Sonde</th><th>Received</th><th>Highest</th><th>Furthest</th><th>Lowest on the way up</th><th>Lowest on the way down</th><th>Steepest</th></tr>`;
  const sheet = (some) => `<div style="overflow:auto"><table class="small" style="white-space:nowrap">${head}${rows(some)}</table></div>`;
  function table() {
    const el = $("r3-balloon-list");
    if (!el || !list) return;
    const open = el.querySelector("details[open]");
    el.innerHTML = sheet(list.flights.slice(0, NEWEST)) + (list.flights.length > NEWEST ? `<details${open ? " open" : ""} style="margin-top:4px"><summary>${num(list.flights.length - NEWEST)} older flights</summary><div></div></details>` : "")
      + `<div class="muted">Times on the clock of this browser. ${list.flights.some((f) => !f.burst) ? "* not heard after its highest point, or still on its way up. " : ""}Skyline: how high the land stands in that direction.</div>`;
    const more = el.querySelector("details"), fill = () => { if (more.open) more.querySelector("div").innerHTML = sheet(list.flights.slice(NEWEST)); };
    if (more) { more.addEventListener("toggle", fill); fill(); }
  }
  async function pick(id) {
    const mine = ++asked, r = await api(`/api/reception/balloon?id=${id}`);
    if (mine !== asked) return;
    if (!r.ok) throw new Error(await detail(r));
    const got = await r.json();
    if (got.id !== id) throw new Error("This recorded demo has the newest flight only.");
    show(got);
    table(); one();
  }
  function one() {
    const el = $("r3-balloon-one");
    if (!el || !flight) return;
    el.innerHTML = `<h3>${esc(name(flight))} <span class="sub">${clock(flight.first)}, on ${esc(flight.device)}${flight.freq ? `, ${num(flight.freq / 1e6, 2)} MHz` : ""} · <button class="link" id="r3-balloon-look">look at it in the picture</button></span></h3>${profile(flight, el.clientWidth || 560)}`;
    $("r3-balloon-look").onclick = () => $("r3-stage").scrollIntoView({block: "center", behavior: "smooth"});
  }
  const NONE = `<div class="empty">No weather balloon was heard in this period. The box has to listen for them: <a href="/lab#p-invent">Lab, Invent</a>, choose "Weather balloons (radiosondes)" and a radio with an antenna for 400 to 406 MHz, then "Start live". Most stations launch about an hour before 0 and 12 UTC. One flight is enough for a first answer.</div>`;
  const fold = r3.fold("r3-balloons", "Weather balloons", `one steady signal from the ground to ${r3.away(30)} up, the best test at 400 MHz`, async (body) => {
    const q = new URLSearchParams(r3.query({kind: null})), r = await api(`/api/reception/balloons?${q}`);
    if (!r.ok) throw new Error(await detail(r));
    list = await r.json();
    if (!list.flights.length) { show(null); body.innerHTML = NONE; return; }
    const count = list.flights.length;
    body.innerHTML = `<p style="margin:4px 0" id="r3-balloon-words">${words(list).join(" ")}</p>
      ${list.elevation.length ? `<h3>How much comes through at every height <span class="sub">${num(count)} ${count === 1 ? "flight" : "flights"}, ${num(list.verdict.sent)} frames sent while the radio listened</span></h3><div id="r3-balloon-chart">${chart(list, body.clientWidth || 560)}</div>` : ""}
      <h3>Flights</h3><div id="r3-balloon-list"></div><div id="r3-balloon-one"></div>`;
    table();
    if (flight && list.flights.some((f) => f.id === flight.id)) one();
    else await pick(list.flights[0].id);
  });
  fold.body.addEventListener("click", (e) => { const b = e.target.closest("[data-balloon]"); if (b) pick(Number(b.dataset.balloon)).catch(fail); });
  // Other colours: the charts again. The numbers stay.
  let dark = null;
  r3.on("show", () => {
    if (dark === r3.T.card) return;
    dark = r3.T.card;
    if (!fold.el.open || !list || !$("r3-balloon-chart")) return;
    $("r3-balloon-chart").innerHTML = chart(list, fold.body.clientWidth || 560); one();
  });
});
