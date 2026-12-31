// Senders that never move in the 3D reception map (reachfixed.py): FM and DAB+ transmitters,
// repeaters, beacons, VOR, APRS digipeaters and AIS base stations. As pins on the land,
// and as a chapter: what should be heard and is, what should be and is not, and
// what is heard although the land hides it.
"use strict";
(window.sdrboxReach ||= []).push((r3) => {
  const {$, esc, api, num, away, tall, compass, detail, fail, signed} = r3;
  // The name of the band, one of its senders, more of them, and the head of its pin.
  const KIND = {
    fm: ["FM radio", "FM transmitter", "FM transmitters", "circle"],
    dmr: ["DMR repeaters", "DMR repeater", "DMR repeaters", "square"],
    tetra: ["TETRA repeaters", "TETRA repeater", "TETRA repeaters", "diamond"],
    aprs: ["APRS digipeaters", "APRS digipeater", "APRS digipeaters", "triangle"],
    ais: ["AIS base stations", "AIS base station", "AIS base stations", "flag"],
    dab: ["DAB+ radio", "DAB+ transmitter", "DAB+ transmitters", "circle"],
    nav: ["VOR of airports", "VOR", "VOR", "diamond"],
    beacon: ["Amateur beacons", "amateur beacon", "amateur beacons", "triangle"],
    repeater: ["FM repeaters", "FM repeater", "FM repeaters", "square"],
  };
  const WHOLE = {fm: "88 to 108", dab: "174 to 240", nav: "108 to 118"};  // told as a band
  const WAY = {direct: "direct", bent: "bent over the land", reflected: "reflected off a slope", scattered: "scattered in the air"};
  const STATE = {
    heard: "heard", missing: "not heard, and it should be", unsure: "not heard, uncertain", hidden: "hidden by the land",
    masked: "under a stronger station", few: "listened to for too short", never: "never looked for",
  };
  const SOME = 5, WORSE = 0.3, WEAK_DB = -6;  // to compare bands; of the share heard; a weak direction
  const NAMES = 24, ROWS = 8, FEW = 4;  // names in the picture; rows in the open, on a wide page and on a phone
  let got = null, key = "", on = false, pins = [];

  const mhz = (hz) => `${num(hz / 1e6, hz % 1e5 ? (hz % 1e3 ? 4 : 3) : 1)} MHz`;
  const power = (dbm) => { const w = Number((10 ** (dbm / 10) / 1000).toPrecision(2)); return w >= 1000 ? `${num(w / 1000, w < 1e4 ? 1 : 0)} kW` : `${num(w, w < 10 ? 1 : 0)} W`; };
  const span = (b) => (b.low_hz === b.high_hz ? mhz(b.low_hz) : `${num(b.low_hz / 1e6, 1)} to ${num(b.high_hz / 1e6, 1)} MHz`);
  const band = (b) => `${KIND[b.kind][0]} at ${WHOLE[b.kind] || num((b.low_hz + b.high_hz) / 2e6)} MHz`;
  const odd = (s) => s.n > 0 && s.margin < 0;
  const list = (words) => (words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words.at(-1)}`);
  const extra = (s) => `${WAY[s.way]}${s.extra_db >= 1 ? `, ${num(s.extra_db)} dB more loss than in free space` : ""}`;

  async function ask() {
    const q = r3.query({kind: null}), now = q + (r3.data ? r3.data.now : "");
    if (got && key === now) return got;
    const r = await api(`/api/reception/fixed?${q}`);
    if (!r.ok) throw new Error(await detail(r));
    got = await r.json(); key = now;
    place();
    return got;
  }

  // Heard: at night all is one colour, so the brightest there.
  const full = () => (sdrboxTheme.now === "night" ? r3.T.text : r3.T.path.direct);

  // ---- pins on the land ----
  const shown = () => on && got && !r3.survey;
  function place() {
    const up = 0.045 * r3.R / r3.stretch / Math.max(1, r3.cam.space.zoom / 2);
    pins = shown() ? got.senders.map((s) => {
      const foot = r3.at(s.az, s.km, r3.zOf(s.az, s.km));
      return {s, foot, pos: [foot[0], foot[1], foot[2] + up], up};
    }) : [];
  }
  // How much a pin wants to be read: what is missing first, then what surprises.
  const weight = (s) => ({missing: 0, heard: odd(s) ? 1 : 2, unsure: 3, few: 4, never: 5}[s.state] ?? 6) * 1000 + s.km;
  function head(g, kind, x, y, r) {
    g.beginPath();
    if (KIND[kind][3] === "square") g.rect(x - r, y - r, 2 * r, 2 * r);
    else if (KIND[kind][3] === "triangle") { g.moveTo(x, y - r * 1.2); g.lineTo(x + r * 1.15, y + r); g.lineTo(x - r * 1.15, y + r); g.closePath(); }
    else if (KIND[kind][3] === "diamond") { g.moveTo(x, y - r * 1.3); g.lineTo(x + r * 1.3, y); g.lineTo(x, y + r * 1.3); g.lineTo(x - r * 1.3, y); g.closePath(); }
    else if (KIND[kind][3] === "flag") { g.moveTo(x, y + r); g.lineTo(x, y - r); g.lineTo(x + 2 * r, y); g.closePath(); }
    else g.arc(x, y, r, 0, 7);
  }
  function pin(g, s, x, y, T) {
    const missing = s.state === "missing", r = s.n || missing ? 5.5 : 4, ink = s.n ? full() : missing ? T.weak : T.muted;
    head(g, s.kind, x, y, r);
    g.lineWidth = 3; g.strokeStyle = T.bg; g.stroke();
    g.fillStyle = s.n ? ink : T.card; g.fill();
    g.lineWidth = missing ? 2.5 : 1.5; g.strokeStyle = s.n ? T.bg : ink; g.setLineDash(s.state === "never" ? [2, 2] : []); g.stroke(); g.setLineDash([]);
    if (odd(s)) { head(g, s.kind, x, y, r + 3.5); g.strokeStyle = ink; g.lineWidth = 1.5; g.stroke(); }
    if (missing) { g.beginPath(); g.moveTo(x - 2.5, y - 2.5); g.lineTo(x + 2.5, y + 2.5); g.moveTo(x + 2.5, y - 2.5); g.lineTo(x - 2.5, y + 2.5); g.lineWidth = 1.5; g.stroke(); }
  }
  r3.on("label", (put, g) => {
    if (!shown()) return;
    place();
    const T = r3.T, taken = [], drawn = pins.map((p) => [p, r3.project(p.pos), r3.project(p.foot)]).filter(([, a, b]) => a && b);
    g.save();
    drawn.sort((a, b) => weight(b[0].s) - weight(a[0].s));  // the important ones on top
    for (const [p, a, b] of drawn) {
      g.strokeStyle = p.s.n || p.s.state === "missing" ? T.text : T.muted; g.lineWidth = 1.5;
      g.beginPath(); g.moveTo(b[0], b[1]); g.lineTo(a[0], a[1]); g.stroke();
      pin(g, p.s, a[0], a[1], T);
      taken.push([a[0] - 8, a[1] - 8, a[0] + 8, a[1] + 8]);
    }
    g.font = "12px system-ui, sans-serif"; g.textAlign = "left";
    let names = 0;
    for (const [p, a] of drawn.reverse()) {
      if (names >= NAMES || (!p.s.n && p.s.state !== "missing")) continue;
      const w = g.measureText(p.s.name).width, free = [a[0] + 10, a[0] - 10 - w].find((x) => !taken.some((t) => x < t[2] && x + w > t[0] && a[1] - 7 < t[3] && a[1] + 7 > t[1]));
      if (free === undefined) continue;
      taken.push([free, a[1] - 7, free + w, a[1] + 7]); names++;
      g.lineWidth = 3; g.strokeStyle = T.bg; g.strokeText(p.s.name, free, a[1]); g.fillStyle = T.text; g.fillText(p.s.name, free, a[1]);
    }
    g.restore();
  });
  const what = (s) => `${KIND[s.kind][1]}${s.site ? ` ${esc(s.site)}` : ""}, ${mhz(s.hz)}${s.power_dbm == null ? "" : `, ${power(s.power_dbm)}`}`;
  const heard = (s) => (s.n ? `heard${odd(s) ? " although the land hides it" : ""}${s.level == null ? "" : `, ${num(s.level)} dB${s.kind === "ais" ? "" : " over the noise"}`}${s.against == null ? "" : `, ${signed(s.against)} dB against the usual level of its band`}` : STATE[s.state]);
  function choose(s) {
    const up = got.mast_m[s.kind], alt = r3.ground(s.az, s.km) + up, z = (alt - r3.eye()) / 1000 - r3.drop(s.km), b = got.bands.find((x) => x.kind === s.kind && x.part === s.part);
    r3.choose({
      lat: s.lat, lon: s.lon, kind: "other", freq: s.hz, alt, km: s.km, az: s.az, el: Math.atan2(z, s.km) / r3.RAD, n: s.n, ts: s.ts,
      device: (b && b.device) || (r3.data.judged ? r3.data.judged.device : ""), path: {direct: "direct", bent: "edge"}[s.way] || "beyond", pos: r3.at(s.az, s.km, z),
      title: `${esc(s.name)}, ${what(s)}`, note: `${heard(s)}${s.ts ? `, last ${sdrbox.when(s.ts)}` : ""}`,
    });
  }
  r3.dots(() => (shown() ? pins.map(({s, pos}) => ({
    pos, pick: () => choose(s),
    tip: () => `<b>${esc(s.name)}</b><br>${what(s)}<br>${away(s.km, s.km < 20 ? 1 : 0)}, ${Math.round(s.az)}° ${compass(s.az)}${s.rough ? " (about)" : ""}<br>${extra(s)}<br>${heard(s)}<br><span class="muted">click for the profile</span>`,
  })) : []));
  const mark = (kind, state, s = {}) => {  // the same head in the words, as SVG
    const T = r3.T, n = state === "heard", miss = state === "missing", ink = n ? full() : miss ? T.weak : T.muted, shape = {
      circle: `<circle cx="8" cy="8" r="5"`, square: `<rect x="3.5" y="3.5" width="9" height="9"`, triangle: `<path d="M8 2L13.5 13H2.5Z"`, diamond: `<path d="M8 1.5L14.5 8L8 14.5L1.5 8Z"`, flag: `<path d="M4 13V3L14 8Z"`,
    }[KIND[kind][3]];
    return `<svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" style="vertical-align:-3px;margin-right:4px">${shape} fill="${n ? ink : "none"}" stroke="${ink}" stroke-width="${miss ? 2 : 1.5}" ${state === "never" ? 'stroke-dasharray="2 2"' : ""}/>${miss ? `<path d="M6 6L10 10M10 6L6 10" stroke="${ink}" stroke-width="1.5"/>` : ""}${s.odd ? `<circle cx="8" cy="8" r="7.3" fill="none" stroke="${ink}"/>` : ""}</svg>`;
  };
  r3.key(() => (shown() && got.senders.length ? [...new Set(got.senders.map((s) => s.kind))].map((k) => `<span>${mark(k, "heard")}${KIND[k][2]}</span>`).join("")
    + `<span>filled: heard · with a cross: not heard, and it should be · empty: hidden, uncertain or never looked for</span>` : ""));

  $("r3-bands-box").insertAdjacentHTML("afterend", ` <label id="r3-fixed-box" title="Transmitters whose place is known: FM and DAB+ radio, VOR, beacons, repeaters, digipeaters"><input type="checkbox" id="r3-fixed"> fixed senders</label>`);
  r3.on("show", () => { $("r3-fixed-box").hidden = r3.view === "dome" || !!r3.survey; });
  async function turn(to) {
    on = to; $("r3-fixed").checked = to;
    if (to) try {
      $("r3-fixed-box").setAttribute("aria-busy", "true");
      if (!(await ask()).senders.length) { on = false; $("r3-fixed").checked = false; fold.el.open = true; fold.el.scrollIntoView({block: "nearest"}); }
    } catch (e) { on = false; $("r3-fixed").checked = false; fail(e); }
    finally { $("r3-fixed-box").removeAttribute("aria-busy"); }
    if (on) r3.take("fixed", () => turn(false)); else r3.leave("fixed");
    place();
    r3.quiet("fixed", on);
    r3.hide(["skin", "reach", "ideal"], on);  // they stand on the land, under it
  }
  $("r3-fixed").addEventListener("change", (e) => turn(e.target.checked));
  r3.on("load", () => { if (on) ask().then(() => r3.draw()).catch(fail); });

  // ---- the chapter ----
  const share = (b) => b.due_heard / b.due;
  function words(d) {
    const out = [], due = d.bands.filter((b) => b.due), able = due.filter((b) => b.due >= SOME).sort((a, b) => share(b) - share(a));
    if (due.length) out.push(`Of the senders that should be heard near the ground, this antenna hears ${list(due.map((b) => `<b>${num(b.due_heard)} of ${num(b.due)}</b> ${KIND[b.kind][2]}`))}.`);
    else out.push("No sender on the lists is near enough and free enough to be surely heard, so nothing can be said about what is missing.");
    const [best, worst] = [able[0], able.at(-1)];
    if (able.length > 1 && share(best) - share(worst) >= WORSE) out.push(`The hills are counted for every band by itself. So the difference between ${band(best)} and ${band(worst)} hardly comes from the land: look at the antenna, its cable and the receiver for ${num((worst.low_hz + worst.high_hz) / 2e6)} MHz, and whether those senders still exist.`);
    else if (able.length > 1) out.push("The bands do about equally well, so neither the antenna nor the cable is bad for one of them.");
    for (const b of d.bands) {
      const weak = b.sectors.filter((s) => s.against != null && s.against <= WEAK_DB), deaf = b.due >= SOME && share(b) >= 0.6 ? b.sectors.filter((s) => s.due >= 3 && s.heard / s.due <= 1 / 3 && !weak.includes(s)) : [];
      for (const s of weak) out.push(`<b>Toward ${compass(s.az)} ${KIND[b.kind][2]} arrive ${num(-s.against)} dB weaker</b> than the usual level of their band (the middle of ${num(s.levels)} senders), beyond what the land takes. Look for a wall, a mast or a roof on that side.`);
      for (const s of deaf) out.push(`<b>Toward ${compass(s.az)} only ${num(s.heard)} of ${num(s.due)} ${KIND[b.kind][2]} are heard</b> that should be, and more elsewhere. Look for a wall, a mast or a roof on that side.`);
    }
    const strange = d.bands.reduce((n, b) => n + b.odd, 0);
    if (strange) out.push(`${num(strange)} ${strange === 1 ? "is" : "are"} heard although the land hides ${strange === 1 ? "it" : "them"}: a reflection, special weather, or a wrong place on the list.`);
    if (due.length && !able.length) out.push(`These are few: at least ${SOME} in a band are needed to compare bands.`);
    return out;
  }
  // One bar for each band: heard, missing, and those nobody can expect.
  function chart(d, room) {
    const T = r3.T, W = Math.max(290, Math.min(620, room)), line = 46, top = 6, H = top + d.bands.length * line + 4, most = Math.max(...d.bands.map((b) => b.due + b.odd), 1), X = (n) => 4 + (W - 60) * n / most;
    const rows = d.bands.map((b, i) => {
      const y = top + i * line + 18, miss = b.due - b.due_heard, seg = (from, n, fill, text, ink, line) => (n ? `<rect x="${X(from)}" y="${y}" width="${Math.max(2, X(n) - X(0) - 2).toFixed(1)}" height="18" rx="2" fill="${fill}" ${line ? `stroke="${line}" stroke-width="1.5"` : ""}><title>${text}</title></rect>${X(n) - X(0) > 18 ? `<text x="${(X(from) + X(from + n)) / 2 - 1}" y="${y + 13}" text-anchor="middle" fill="${ink}" style="font-weight:600">${num(n)}</text>` : ""}` : "");
      return `<text x="4" y="${y - 5}" fill="${T.text}" style="font-weight:600">${band(b)}<tspan fill="${T.muted}" style="font-weight:400">${b.due ? "" : "  none that surely should be heard"}</tspan></text>
        ${seg(0, b.due_heard, T.path.direct, `${num(b.due_heard)} heard, as they should be`, T.onbar)}${seg(b.due_heard, miss, "url(#r3-f-miss)", `${num(miss)} not heard, and they should be`, T.text, T.weak)}${seg(b.due, b.odd, "none", `${num(b.odd)} heard although the land hides them`, T.text, T.path.direct)}`;
    }).join("");
    const said = d.bands.map((b) => `${band(b)}: ${num(b.due_heard)} of ${num(b.due)} heard that should be${b.odd ? `, ${num(b.odd)} more although hidden` : ""}`).join("; ");
    const box = (fill, line) => `<svg width="14" height="12" aria-hidden="true" style="margin-right:5px;vertical-align:-1px"><rect x="1" y="1" width="12" height="10" rx="2" fill="${fill}" ${line ? `stroke="${line}" stroke-width="1.5"` : ""}/></svg>`;
    return `<svg viewBox="0 0 ${W} ${H}" id="r3-fixed-bars" role="img" aria-label="${esc(said)}" style="width:100%;max-width:${W}px;height:auto;font-size:11px;fill:${T.muted}"><defs><pattern id="r3-f-miss" width="6" height="6" patternUnits="userSpaceOnUse"><path d="M-1 7L7 -1M-1 1L1 -1M5 7L7 5" stroke="${T.weak}" stroke-width="1" opacity=".55"/></pattern></defs>${rows}</svg>
      <div class="muted" style="display:flex;flex-wrap:wrap;gap:2px 14px"><span>${box(T.path.direct)}heard, as it should be</span><span>${box("url(#r3-f-miss)", T.weak)}not heard, and it should be</span>${d.bands.some((b) => b.odd) ? `<span>${box("none", T.path.direct)}heard although the land hides it</span>` : ""}</div>`;
  }
  // By direction: how many of those due are heard, and how strong.
  function directions(d) {
    const rows = d.bands.filter((b) => b.sectors.some((s) => s.due || s.against != null));
    if (!rows.length) return "";
    return `<h3>By direction <span class="sub">heard of those that should be, and the level against the usual one of the band</span></h3>
      <div style="overflow:auto"><table class="small" id="r3-fixed-ways" style="white-space:nowrap;width:auto"><tr><th></th>${rows[0].sectors.map((s) => `<th>${compass(s.az)}</th>`).join("")}</tr>
      ${rows.map((b) => `<tr><td>${band(b)}</td>${b.sectors.map((s) => `<td>${s.due ? `${num(s.heard)} of ${num(s.due)}` : `<span class="muted">none</span>`}${s.against == null ? "" : `<br><span${s.against <= WEAK_DB ? ' style="font-weight:600"' : ' class="muted"'}>${signed(s.against)} dB</span>`}</td>`).join("")}</tr>`).join("")}</table></div>`;
  }
  const row = (s, i) => `<tr><td>${mark(s.kind, s.state, {odd: odd(s)})}${s.state === "heard" ? (odd(s) ? "heard although hidden" : "heard") : STATE[s.state]}</td><td><button class="link" data-fixed="${i}" title="The profile of the way">${esc(s.name)}</button>${s.site ? ` <span class="muted">${esc(s.site)}</span>` : ""}</td><td style="text-align:right">${mhz(s.hz)}</td><td>${s.rough ? "about " : ""}${away(s.km, s.km < 20 ? 1 : 0)} ${compass(s.az)}</td><td style="text-align:right">${s.power_dbm == null ? `<span class="muted">not known</span>` : power(s.power_dbm)}</td><td>${WAY[s.way]}${s.extra_db >= 1 ? `, ${num(s.extra_db)} dB` : ""}</td><td style="text-align:right">${s.margin >= 0 ? `${num(s.margin)} dB to spare` : `${num(-s.margin)} dB too weak`}</td><td>${s.ts ? `${sdrbox.when(s.ts)}${s.level == null ? "" : `, ${num(s.level)} dB`}${s.against == null ? "" : ` <span class="muted">(${signed(s.against)} dB)</span>`}` : ""}</td></tr>`;
  const sheet = (rows) => `<div style="overflow:auto"><table class="small" style="white-space:nowrap"><tr><th>Heard?</th><th>Sender</th><th style="text-align:right">Frequency</th><th>Where</th><th style="text-align:right">Power</th><th>Way here, extra loss</th><th style="text-align:right">Worked out</th><th>Last heard, level</th></tr>${rows}</table></div>`;
  function tables(d) {
    return d.bands.map((b) => {
      const mine = d.senders.map((s, i) => [s, i]).filter(([s]) => s.kind === b.kind && s.part === b.part), told = mine.filter(([s]) => s.n || s.state === "missing"), rest = mine.length - told.length, c = b.count;
      const worth = told.filter(([s]) => s.state === "missing" || odd(s)).length, most = matchMedia("(max-width: 700px)").matches ? FEW : ROWS, open = told.length <= most + 2 ? told.length : Math.max(most, Math.min(worth, 3 * most)), more = told.length - open, id = `${b.kind}${b.part}`;
      const looked = b.device ? `${esc(b.device)} ${b.kind === "aprs" || b.kind === "ais" ? "received this band" : `looked for them ${num(b.looks)} ${b.looks === 1 ? "time" : "times"}, ${b.seconds >= 7200 ? `${num(b.seconds / 3600, 1)} hours` : b.seconds >= 120 ? `${num(b.seconds / 60)} minutes` : `${num(b.seconds)} s`} in all`}, last ${sdrbox.when(b.last)}.` : `<b>No radio looked at this band.</b> ${HOW[b.kind]}`;
      const left = [[c.hidden, "hidden by the land"], [c.unsure, "uncertain, hardly strong enough"], [c.masked, "under a stronger station"], [c.few, `listened to for less than ${num(d.enough_s / 3600)} hour, and a repeater only sends when somebody talks`], [c.never, "never looked for, on frequencies no radio covered"]].filter(([n]) => n).map(([n, t]) => `${num(n)} ${t}`);
      return `<h3>${band(b)} <span class="sub">${num(b.known)} known within ${away(200)}, ${span(b)}</span></h3><div class="muted" style="margin:2px 0">${looked}${left.length ? ` Not counted: ${left.join("; ")}.` : ""}</div>
        ${told.length ? sheet(told.slice(0, open).map(([s, i]) => row(s, i)).join("")) : ""}${more ? `<details data-rows="${told.slice(open).map(([, i]) => i)}" data-of="${id}" style="margin-top:4px"><summary>${num(more)} more</summary><div></div></details>` : ""}${rest ? `<details data-rows="${mine.filter((m) => !told.includes(m)).map(([, i]) => i)}" data-rest="${id}" style="margin-top:4px"><summary>${num(rest)} that cannot be expected</summary><div></div></details>` : ""}`;
    }).join("");
  }
  const LISTS = `<a href="#p-rf-map">RF map</a>`;
  const HOW = {
    fm: `<a href="#p-fm-stations">FM stations</a> on this page, "Find stations", listens to one slice of the band.`,
    dmr: `<a href="/decode#p-dmr-networks">Decoders, DMR networks</a>, "Monitor", listens to one slice of the band.`,
    tetra: `<a href="/decode#p-tetra-networks">Decoders, TETRA networks</a>, "Monitor", listens to one slice of the band.`,
    aprs: "A station with Dire Wolf on the APRS frequency hears digipeaters.", ais: "A station with AIS-catcher hears base stations at the coast.",
    dab: `<a href="/lab#p-invent">Lab, Invent</a>, "Known senders", on a DAB+ block looks for them.`,
    nav: `<a href="/lab#p-invent">Lab, Invent</a>, "Known senders", between 108 and 118 MHz looks for them.`,
    beacon: `<a href="/lab#p-invent">Lab, Invent</a>, "Known senders", on a beacon segment looks for them.`,
    repeater: `<a href="/lab#p-invent">Lab, Invent</a>, "Known senders", on a band with repeaters looks for them.`,
  };
  const NONE = `<div class="empty">Nothing yet: the box has not looked for senders with a known place in this period. It takes two things.<br>
    <b>Listen:</b> ${HOW.fm} One look of some seconds at each slice from 88 to 108 MHz is enough. ${HOW.dmr} ${HOW.aprs}<br>
    <b>Know who stands where:</b> ${LISTS}, "Open data" has the registers of FM transmitters, and "HAM repeaters and sites" the repeaters. Both are downloaded only when you press the button.</div>`;
  const LACK = `<div class="empty">The box has listened, but no list says who stands around here. ${LISTS}, "Open data" has the registers of FM transmitters, and "HAM repeaters and sites" the repeaters. Both are downloaded only when you press the button.</div>`;
  const fold = r3.fold("r3-fixed-fold", "Fixed senders", "transmitters whose place is known: what this antenna should hear near the ground, and does it", async (body) => {
    if (!body.firstChild) body.innerHTML = `<div class="empty">Working out the way from every sender. The first time this takes some seconds.</div>`;
    let d;
    try { d = await ask(); } catch (e) {  // no terrain here, for one: it is asked again with the next numbers
      if (e.message === "login required") throw e;
      body.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
      return;
    }
    if (!d.senders.length) { body.innerHTML = d.looked ? LACK : NONE; return; }
    body.innerHTML = `<p style="margin:4px 0" id="r3-fixed-words">${words(d).join(" ")}</p>
      <div id="r3-fixed-chart">${chart(d, body.clientWidth || 600)}</div>
      <div style="margin:6px 0"><button class="small" id="r3-fixed-look">Show them in the picture</button></div>
      ${directions(d)}${tables(d)}
      <div class="muted" style="margin-top:8px">Worked out: the power on the list, or 25 W where none says it, less the loss on the way in normal air, against the noise of a usual place and receiver. "Should be heard" has ${num(10)} dB to spare. The extra loss counts the bending over the land and what low masts lose along the ground; the profile of a way shows the bending alone. An estimate: trees, houses and the weather are not in it. Levels are dB over the noise as the decoder saw them, not calibrated: what counts is the difference to the middle of their band, in brackets. Times are on the clock of this browser.${d.bands.some((b) => !b.power) ? " Where the power is not known, a stronger or weaker sender looks like a better or worse direction." : ""}${d.unplaced ? ` ${num(d.unplaced)} more were heard whose place no list on this box tells.` : ""}${d.more ? ` ${num(d.more)} more are counted but not listed.` : ""}${d.credits.length ? ` ${esc(d.credits.join(" · "))}.` : ""}</div>`;
    $("r3-fixed-look").onclick = async () => {
      await turn(true);
      const known = got.senders.filter((s) => s.n || s.state === "missing").map((s) => s.km).sort((a, b) => a - b), far = Math.max(20, known[Math.floor(0.85 * known.length)] || 0);  // most of them
      Object.assign(r3.cam.space, {x: 0, y: 0, pitch: 42, zoom: Math.max(1, Math.min(8, r3.R / (1.25 * far)))});
      r3.draw(true);
      $("r3-stage").scrollIntoView({block: "center", behavior: "smooth"});
    };
    for (const el of body.querySelectorAll("details[data-rows]")) el.addEventListener("toggle", () => {
      if (el.open) el.querySelector("div").innerHTML = sheet(el.dataset.rows.split(",").map((i) => row(d.senders[i], i)).join(""));
    });
  });
  fold.body.addEventListener("click", (e) => {
    const b = e.target.closest("[data-fixed]");
    if (!b) return;
    choose(got.senders[b.dataset.fixed]);
    $("r3-point").scrollIntoView({block: "center", behavior: "smooth"});
  });
  let ink = null;  // other colours: the chart again
  r3.on("show", () => {
    if (ink === sdrboxTheme.now) return;
    ink = sdrboxTheme.now;
    if (fold.el.open && got && got.senders.length) fold.again().catch(fail);
  });
});
