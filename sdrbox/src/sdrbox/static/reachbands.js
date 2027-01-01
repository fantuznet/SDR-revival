// Every band and every source of one antenna site in one list (reachbands.py): for each
// band and radio a small compass with what was heard, what should have been and was not,
// how long the radio listened and with which gain, and the sources that brought nothing.
// A chapter of the 3D reception map; the result of an antenna survey uses it too.
"use strict";
window.sdrboxBands = {
  made: null,
  html(d) { return (this.made ||= this.make())(d); },  // the page's helpers come after this file
  make() {
    const {esc, units} = sdrbox;
    const RAD = Math.PI / 180, COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];
    const compass = (deg) => COMPASS[Math.round((((deg % 360) + 360) % 360) / 22.5) % 16];
    const num = (v, d = 0) => v.toLocaleString("en-US", {maximumFractionDigits: d, minimumFractionDigits: d});
    const away = (km) => units.dist(km, (v) => num(v, v < 10 ? 1 : 0));
    const count = (n, what) => `${num(n)} ${what}${n === 1 ? "" : "s"}`;
    const pct = (a, b) => `${num(100 * a / b)} %`;
    // What the share heard is a share of.
    const OF = {
      aircraft: (s) => `minutes in which an aircraft was in direct sight and within ${away(s.within_km)}`, gps: () => "times a satellite stood above the land", sat: () => "steps of 10 s with the satellite above the land",
      fm: () => "transmitters that should be heard here", dmr: () => "repeaters that should be heard here", tetra: () => "repeaters that should be heard here", digi: () => "digipeaters that should be heard here", base: () => "base stations that should be heard here",
      nav: () => "VOR that should be heard here", dab: () => "transmitters that should be heard here", repeater: () => "repeaters that should be heard here", beacon: () => "beacons that should be heard here",
      time: (s) => `looks for a sender within ${away(1000)}`, orbcomm: () => "looks at a satellite above the land", iridium: () => "looks at a satellite above the land", inmarsat: () => "looks at a satellite above the land",
    };
    const PLACE = {"outdoor-high": "outdoors above the roof line", "outdoor-low": "outdoors below the roof line", attic: "in the attic", window: "at a window", indoor: "indoors"};
    const long = (s) => (s >= 172800 ? `${num(s / 86400, 1)} days` : s >= 7200 ? `${num(s / 3600, 1)} hours` : s >= 120 ? `${num(s / 60)} minutes` : `${num(s)} s`);

    // At night all is one colour, so what is heard is bright there, and what is missed a pattern.
    function theme() {
      const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim(), night = sdrboxTheme.now === "night", d = sdrboxTheme.dark;
      return {text: css("--text"), muted: css("--muted"), line: css("--line"), card: css("--card"), heard: night ? "#ffffff" : d ? "#5b9cf0" : "#2a78d6", weak: night ? "#ffffff" : d ? "#f2665a" : "#c4321b"};
    }
    const wedge = (cx, cy, r0, r1, a, b) => {
      const at = (r, deg) => `${(cx + r * Math.sin(deg * RAD)).toFixed(1)} ${(cy - r * Math.cos(deg * RAD)).toFixed(1)}`;
      return `M${at(r0, a)}L${at(r1, a)}A${r1.toFixed(1)} ${r1.toFixed(1)} 0 0 1 ${at(r1, b)}L${at(r0, b)}${r0 ? `A${r0.toFixed(1)} ${r0.toFixed(1)} 0 0 0 ${at(r0, a)}` : ""}Z`;
    };
    let dials = 0;
    // Twelve directions. With a count of what should be heard: how much of it was, to the ring
    // that is all of it. Without: how far away it was heard, to the furthest of them.
    function dial(s, T) {
      const C = 66, R = 46, judged = s.due > 0, far = Math.max(...s.ways.map((w) => w.km || 0), 0.1), id = `bd-${++dials}`, step = 360 / s.ways.length;
      const said = [];
      const parts = s.ways.map((w, i) => {
        const a = i * step + 1.5, b = (i + 1) * step - 1.5, where = `${i * step}° to ${(i + 1) * step}° (${compass((i + 0.5) * step)})`, weak = s.weak.includes(i);
        const words = [judged && w.due ? `${num(w.heard)} of ${num(w.due)} heard, ${pct(w.heard, w.due)}` : w.n ? `${num(w.n)} ${s.counts}` : "nothing", w.km ? `up to ${away(w.km)}` : "", w.db == null ? "" : `${w.db > 0 ? "+" : ""}${num(w.db, 1)} dB against the usual level`, weak ? "weaker than elsewhere" : "", w.limit === "terrain" ? "hills end it there" : ""].filter(Boolean).join(", ");
        if (words !== "nothing") said.push(`${where}: ${words}`);
        const share = judged ? (w.due ? w.heard / w.due : null) : w.n && w.km ? w.km / far : w.n ? 1 : null, r = share == null ? 0 : Math.max(5, R * share);
        const all = judged && w.due ? `<path d="${wedge(C, C, 0, R, a, b)}" fill="url(#${id})" stroke="${T.weak}" stroke-width=".6" stroke-opacity=".6"/>` : "";
        const got = share ? `<path d="${wedge(C, C, 0, r, a, b)}" fill="${judged ? T.heard : T.card}" stroke="${judged ? T.card : T.heard}" stroke-width="${judged ? 1 : 1.6}"/>` : "";
        const mid = (a + b) / 2, tip = R + 4, mark = weak ? `<path transform="rotate(${mid} ${C} ${C})" d="M${C} ${C - tip}l4.5 8.5h-9z" fill="${T.weak}" stroke="${T.card}"/>` : "";
        const hill = w.limit === "terrain" ? `<path transform="rotate(${mid} ${C} ${C})" d="M${C - 6} ${C - R - 1.5}l4 -5l2.5 3l2 -2l3.5 4" fill="none" stroke="${T.muted}" stroke-width="1.3"/>` : "";
        return `<g><title>${esc(`${where}: ${words}`)}</title><path d="${wedge(C, C, 0, R + 8, a, b)}" fill="transparent"/>${all}${got}${hill}${mark.replace(`${C - tip}l4.5 8.5h-9z`, `${C - R + 6}l4.5 -10.5h-9z`)}</g>`;
      }).join("");
      const letters = [["N", C, 9], ["E", 129, C + 3.5], ["S", C, 130], ["W", 4, C + 3.5]].map(([t, x, y]) => `<text x="${x}" y="${y}" text-anchor="middle" fill="${T.muted}">${t}</text>`).join("");
      return `<svg viewBox="0 0 133 133" width="133" height="133" role="img" aria-label="${esc(`${s.label} by direction. ${said.join("; ") || "nothing"}`)}" style="font-size:10px;flex:none">
        <defs><pattern id="${id}" width="5" height="5" patternUnits="userSpaceOnUse"><path d="M-1 6L6 -1" stroke="${T.weak}" stroke-width=".9" opacity=".6"/></pattern></defs>
        <circle cx="${C}" cy="${C}" r="${R}" fill="none" stroke="${T.line}"/><circle cx="${C}" cy="${C}" r="${R / 2}" fill="none" stroke="${T.line}" stroke-dasharray="2 2"/>${parts}${letters}</svg>`;
    }

    function source(s, d, T) {
      const say = [];
      if (s.due) say.push(`<b>${num(s.heard)} of ${num(s.due)}</b> ${OF[s.id](s)} (${pct(s.heard, s.due)})`);
      if (s.who) say.push(`${s.who >= 250 ? "more than " : ""}${num(s.who)} ${s.who === 1 ? s.whom.replace(/s$/, "") : s.whom}${s.unplaced ? `, ${s.unplaced === s.who ? "place unknown" : `${num(s.unplaced)} of them at an unknown place`}` : ""}`);
      if (s.km != null) say.push(`up to ${away(s.km)}`);
      if (s.level != null) say.push(`typically ${num(s.level, s.unit === "dB-Hz" || s.unit.includes("over the noise") ? 0 : 1)} ${esc(units.words(s.unit))}`);
      if (!s.due) say.push(`${num(s.n)} ${s.counts}`);
      const rise = s.rise && s.rise.map(([heard, due], i) => (due ? `${i === 0 ? `below ${d.rise[1]}°` : i === s.rise.length - 1 ? `above ${d.rise[i]}°` : `${d.rise[i]} to ${d.rise[i + 1]}°`} ${pct(heard, due)}` : "")).filter(Boolean).join(" · ");
      return `<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:6px">${s.ways ? dial(s, T) : ""}<div style="flex:1 1 150px;min-width:150px"><b>${esc(s.label)}</b><div>${say.join("; ")}.</div>${rise ? `<div class="muted">Height above the horizon: ${rise}</div>` : ""}${s.last ? `<div class="muted">last ${sdrbox.when(s.last)}</div>` : ""}</div></div>`;
    }

    function card(r, d, T) {
      const a = r.antenna, on = r.seconds == null ? "" : `Listened ${long(r.seconds)}`;
      const gain = r.gains.length === 1 ? `, gain ${esc(r.gains[0].gain)}` : r.gains.length ? `, gain ${r.gains.map((g) => `${esc(g.gain)} (${long(g.seconds)})`).join(", ")}` : "";
      const antenna = r.log ? "from logs or OpenWebRX+, which do not name the radio" : a.answered ? `${esc(a.label.split(" (")[0])}${a.heading == null ? "" : ` toward ${num(a.heading)}° (${compass(a.heading)})`}, ${units.tall(a.height_m)}, ${PLACE[a.place] || ""}` : "antenna not described yet";
      return `<section class="card" data-band="${r.band}" data-device="${esc(r.device)}" style="padding:10px;margin:0 0 10px;break-inside:avoid"><div><b style="font-size:1.05em">${esc(r.name)}</b> <span class="muted">${esc(r.device)}</span></div>
        <div class="muted">${antenna}</div>${on ? `<div class="muted">${on}${gain}</div>` : ""}
        ${r.sources.length ? r.sources.map((s) => source(s, d, T)).join("") : `<div style="margin-top:6px">Nothing with a place, a direction or a level came from it.</div>`}</section>`;
    }

    const STATE = {never: "nobody listened", short: "listened for too short", silent: "listened, and heard none"};
    function nothing(rows) {
      if (!rows.length) return "";
      return `<h3>Sources without a result <span class="sub">each of them would say more about an antenna</span></h3><div style="overflow:auto"><table class="small" data-idle><tr><th>Source</th><th>Why</th><th>What to start</th></tr>
        ${rows.map((s) => `<tr><td>${esc(s.label)}</td><td>${STATE[s.state]}${s.seconds ? ` (${long(s.seconds)})` : ""}</td><td>${esc(s.start)}</td></tr>`).join("")}</table></div>`;
    }

    function key(d, T) {
      const box = (body) => `<svg width="16" height="14" aria-hidden="true" style="vertical-align:-2px;margin-right:4px">${body}</svg>`, some = d.rows.flatMap((r) => r.sources).filter((s) => s.ways);
      const parts = [
        some.some((s) => s.due) && `${box(`<rect x="1" y="1" width="14" height="12" fill="${T.heard}"/>`)}heard, of what should be: the ring is all of it`,
        some.some((s) => s.due && s.heard < s.due) && `${box(`<path d="M1 13V1h14v12z" fill="none" stroke="${T.weak}"/><path d="M1 8L8 1M1 13L13 1M7 13L15 5" stroke="${T.weak}" stroke-width=".9" opacity=".6"/>`)}not heard`,
        some.some((s) => !s.due) && `${box(`<rect x="2" y="2" width="12" height="10" fill="none" stroke="${T.heard}" stroke-width="1.6"/>`)}only how far away it was heard: the ring is the furthest`,
        some.some((s) => s.weak.length) && `${box(`<path d="M8 12l5 -10h-10z" fill="${T.weak}"/>`)}weaker than elsewhere`,
        some.some((s) => s.ways.some((w) => w.limit === "terrain")) && `${box(`<path d="M1 11l4 -7l3 4l2 -3l4 6" fill="none" stroke="${T.muted}" stroke-width="1.3"/>`)}hills end it there`,
      ].filter(Boolean);
      return parts.length ? `<div class="muted" style="display:flex;flex-wrap:wrap;gap:2px 14px;margin:6px 0">${parts.map((p) => `<span>${p}</span>`).join("")}</div>` : "";
    }

    // `d` as /api/reception/bands answers it.
    function html(d) {
      const T = theme(), heard = new Set(d.rows.flatMap((r) => r.sources.filter((s) => s.n).map((s) => s.id)));
      if (!d.rows.length) return `<div class="empty">Nothing yet for this antenna and time.</div>${nothing(d.idle)}`;
      return `<p style="margin:4px 0"><b>${count(heard.size, "kind")} of senders</b> on ${count(new Set(d.rows.filter((r) => r.sources.length).map((r) => r.band)).size, "band")}. Every band stands for itself: what an antenna does at 1090 MHz says nothing about 70 cm.</p>
        ${d.findings.length ? `<ul data-findings style="margin:4px 0 6px 18px;padding:0">${d.findings.map((f) => `<li data-kind="${f.kind}">${esc(units.words(f.text))}</li>`).join("")}</ul>` : ""}
        ${d.without ? `<p class="muted" data-without style="margin:4px 0">Transmitters, repeaters and coast stations are not judged this time: ${esc(d.without)}</p>` : ""}
        ${key(d, T)}<div style="columns:300px;column-gap:10px">${d.rows.map((r) => card(r, d, T)).join("")}</div>
        ${nothing(d.idle)}`;
    }
    return html;
  },
};
(window.sdrboxReach ||= []).push((r3) => {
  const {api, detail, fail, esc} = r3;
  const fold = r3.fold("r3-every-fold", "Every band", "all this station receives, band by band: heard, missed, how long it listened, with which gain", async (body) => {
    if (!body.firstChild) body.innerHTML = `<div class="empty">Putting every band together. The first time this takes some seconds.</div>`;
    const r = await api(`/api/reception/bands?${r3.query({kind: null, device: null})}`);
    if (!r.ok) { body.innerHTML = `<div class="empty">${esc(await detail(r))}</div>`; return; }
    body.innerHTML = `${window.sdrboxBands.html(await r.json())}
      <div class="muted" style="margin-top:8px">Aircraft, ships, APRS and balloons say where they are. FM and DAB+ transmitters, beacons and repeaters stand on registers and lists, the VOR of the airports on a list of the program, satellites on their orbits. A short-wave beacon sends with 100 W, 10 W, 1 W and 0.1 W in turn: its level is the weakest of these that was heard. Repeaters and networks without a published place count by their level alone, and what sends between 380 and 400 MHz is counted without a frequency or a name. Short wave is not judged: there the ionosphere decides what arrives. Levels are those of each decoder and not calibrated, so compare them within one band only.</div>`;
  });
  let ink = null;  // other colours: the compasses again
  r3.on("show", () => {
    if (ink === sdrboxTheme.now) return;
    ink = sdrboxTheme.now;
    if (fold.el.open) fold.again().catch(fail);
  });
});
