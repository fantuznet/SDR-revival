// How many of the messages arrive: a chapter under the 3D reception map, and
// patches on its land (/api/reception/count, sdrbox/reachcount.py).
//
// Aircraft and ships send at known rates. What arrives over what was sent is the
// share received, by distance, by direction and by how strong the sender comes in.
// The strongest aircraft tell which part is lost at any level (two messages at
// once), the others which part is lost because their signal is weak.
//
// Every part has a pattern besides its colour: at night all colours are red.
"use strict";
(window.sdrboxReach ||= []).push((r3) => {
  const {$, esc, num, away, compass, units} = r3;
  const DOCS = "https://github.com/fantuznet/sdr-revival/blob/main/docs/";
  const PARTS = {
    always: ["lost at any level", "Even the strongest aircraft lose these. Two messages came at the same moment, something else disturbs, or the computer is too slow. A better antenna does not bring them back, and they grow with the traffic."],
    weak: ["lost because the signal is weak", "The strongest aircraft would not lose these. A better antenna, a shorter cable, an amplifier at the antenna or a clearer place brings some of them back."],
    over: ["lost because the signal is too strong", "The radio is overdriven by aircraft near by. Try less gain."],
  };
  const HATCH = {always: "M-1 7L7 -1M-1 1L1 -1M5 7L7 5", weak: "M0 3H6", over: "M3 0V6"};
  const colour = (k) => ({got: r3.T.path.direct, always: r3.T.why.chance, weak: r3.T.why.far, over: r3.T.why.weak})[k];
  const defs = () => `<defs>${Object.entries(HATCH).map(([k, d]) => `<pattern id="rc-${k}" width="6" height="6" patternUnits="userSpaceOnUse"><path d="${d}" stroke="${r3.T.card}" stroke-width="1.3" opacity=".7"/></pattern>`).join("")}</defs>`;
  const key = (k) => `<svg width="12" height="12" aria-hidden="true" style="margin-right:5px;vertical-align:-1px">${defs()}<rect width="12" height="12" rx="2" fill="${colour(k)}"/>${HATCH[k] ? `<rect width="12" height="12" fill="url(#rc-${k})"/>` : ""}</svg>`;
  const pct = (v) => (v > 0 && v < 0.01 ? "< 1" : num(100 * v)) + " %";
  const chance = (v) => (v > 0.99 ? "over 99 %" : pct(v));
  const seconds = (s) => (s < 9.95 ? num(s, 1) : s < 120 ? num(s) : num(s / 60)) + (s < 120 ? " s" : " min");
  const db = (v) => `${v < 0 ? "−" : ""}${num(Math.abs(v))} dB`;
  const km0 = (km) => num(km / units.far.km);
  const span = (r) => `${km0(r.from_km)} to ${away(r.to_km)}`;
  const f1 = (v) => v.toFixed(1);
  const svg = (W, H, id, words, inner) => `<svg viewBox="0 0 ${W} ${H}" id="${id}" role="img" aria-label="${esc(words)}" style="display:block;width:100%;max-width:${W}px;height:auto;font-size:11px;fill:${r3.T.muted}">${defs()}${inner}</svg>`;
  const scale = (W, L, Y) => [0, 0.25, 0.5, 0.75, 1].map((v) => `<line x1="${L}" x2="${W - 8}" y1="${f1(Y(v))}" y2="${f1(Y(v))}" stroke="${r3.T.line}"/><text x="${L - 5}" y="${f1(Y(v) + 4)}" text-anchor="end">${100 * v} %</text>`).join("");
  const block = (x, y, w, h, k, words) => (h < 0.3 ? "" : `<rect x="${f1(x)}" y="${f1(y)}" width="${f1(w)}" height="${f1(h)}" fill="${colour(k)}"><title>${esc(words)}</title></rect>${HATCH[k] ? `<rect x="${f1(x)}" y="${f1(y)}" width="${f1(w)}" height="${f1(h)}" fill="url(#rc-${k})" pointer-events="none"/>` : ""}`);

  // What arrives in every ring, and what becomes of the rest.
  function distances(d, id, room, who) {
    const rows = d.rings, W = Math.max(290, Math.min(560, room)), H = 230, L = 46, B = 40, top = 14, wide = (W - L - 8) / rows.length;
    const Y = (v) => top + (H - B - top) * (1 - v), X = (i) => L + i * wide, each = Math.ceil(52 / wide);
    const bars = rows.map((r, i) => {
      if (!r.enough) return `<text x="${f1(X(i) + wide / 2)}" y="${H - B - 6}" text-anchor="middle">?<title>${esc(span(r))}: too little heard to say</title></text>`;
      const parts = r.parts || {got: r.share}, x = X(i) + 1.5, w = wide - 3;
      let from = 0;
      const out = ["got", "weak", "over", "always"].filter((k) => parts[k] > 0).map((k) => {
        const y = Y(from + parts[k]), h = Y(from) - y;
        from += parts[k];
        return block(x, y, w, h - (k === "got" ? 0 : 0.8), k, `${span(r)}: ${pct(parts[k])} ${k === "got" ? "arrived" : PARTS[k][0]}`);
      });
      const y = Y(parts.got), inside = Y(0) - y > 20;
      return `${out.join("")}<text x="${f1(X(i) + wide / 2)}" y="${f1(inside ? y + 13 : y - 4)}" text-anchor="middle" style="font-weight:600" fill="${inside ? r3.T.onbar : r3.T.text}">${wide > 34 ? pct(r.share) : num(100 * r.share)}</text>`;
    }).join("");
    const ends = rows.map((r) => r.from_km).concat(rows.at(-1).to_km);
    const sure = rows.filter((r) => r.enough), words = `Share of the messages of ${who} received by distance: ${sure.map((r) => `${span(r)} ${pct(r.share)}`).join(", ")}`;
    return svg(W, H, id, words, `${scale(W, L, Y)}${bars}${ends.map((km, i) => ((i % each || (rows.length - i) * wide < 62) && i < rows.length ? "" : `<text x="${f1(X(i))}" y="${H - B + 14}" text-anchor="${i === rows.length ? "end" : "middle"}">${away(km)}</text>`)).join("")}
      <text x="${(L + W - 8) / 2}" y="${H - 6}" text-anchor="middle">distance from the antenna${wide > 34 ? "" : ", shares in %"}</text>`);
  }

  // The share against the level: where the curve is flat, the level no longer matters.
  function levels(d, room) {
    const rows = d.levels, W = Math.max(290, Math.min(560, room)), H = 240, L = 46, B = 52, top = 14;
    const low = rows[0].from_db, high = rows.at(-1).to_db, X = (v) => L + (W - L - 12) * (v - low) / (high - low), Y = (v) => top + (H - B - top) * (1 - v);
    const at = rows.map((r) => [X((r.from_db + r.to_db) / 2), Y(r.share)]), line = at.map((p) => p.map(f1).join(",")).join(" "), T = r3.T, ok = d.why.state === "ok", yTop = Y(d.why.top ?? 1);
    // Up to the level where the radio is overdriven, the space under the line is weak signal.
    const until = d.why.over_db == null ? rows.length : rows.findIndex((r) => r.from_db >= d.why.over_db), flat = ok ? rows.findIndex((r) => r.from_db >= d.why.from_db) : -1, weak = at.slice(0, Math.max(1, Math.min(until, flat + 1)));
    const area = !ok ? "" : `${block(L, Y(1), W - 12 - L, yTop - Y(1), "always", `${pct(1 - d.why.top)} lost at any level`)}
      ${["fill", "hatch"].map((k) => `<polygon points="${f1(at[0][0])},${f1(yTop)} ${weak.map((p) => `${f1(p[0])},${f1(Math.max(yTop, p[1]))}`).join(" ")} ${f1(weak.at(-1)[0])},${f1(yTop)}" fill="${k === "fill" ? colour("weak") : "url(#rc-weak)"}"/>`).join("")}`;
    const step = W < 420 ? 2 : 1, tag = (x, y, text, anchor = "end") => `<text x="${f1(x)}" y="${f1(y)}" text-anchor="${anchor}" style="font-weight:600;paint-order:stroke" stroke="${T.card}" stroke-width="4" fill="${T.text}">${text}</text>`;
    const words = ok ? `From ${best(d)} ${pct(d.why.top)} of the messages arrive, whatever their level is above ${db(d.why.from_db)}. Weaker ones: ${rows.filter((r) => r.to_db <= d.why.from_db).map((r) => `${db(r.from_db)} ${pct(r.share)}`).join(", ")}` : `Share received by level: ${rows.map((r) => `${db(r.from_db)} ${pct(r.share)}`).join(", ")}`;
    return svg(W, H, "rc-levels", words, `${scale(W, L, Y)}${area}
      ${ok ? `<line x1="${L}" x2="${W - 12}" y1="${f1(yTop)}" y2="${f1(yTop)}" stroke="${T.text}" stroke-width="1.5" stroke-dasharray="6 4"/>` : ""}
      <polyline points="${line}" fill="none" stroke="${T.path.direct}" stroke-width="2.5"/>
      ${rows.map((r, i) => `<line x1="${f1(at[i][0])}" x2="${f1(at[i][0])}" y1="${f1(Y(Math.min(1, r.share + r.error)))}" y2="${f1(Y(Math.max(0, r.share - r.error)))}" stroke="${T.text}" stroke-width="1.2"/><circle cx="${f1(at[i][0])}" cy="${f1(at[i][1])}" r="4" fill="${T.path.direct}" stroke="${T.card}" stroke-width="1.5"><title>${db(r.from_db)} to ${db(r.to_db)}: ${pct(r.share)} arrived, ${num(r.aircraft)} aircraft, ${num(r.minutes)} minutes</title></circle>`).join("")}
      ${ok ? tag(W - 16, yTop + 17, `${d.why.over_db == null ? "the strongest" : "at best"}: ${pct(d.why.top)} arrive`) : ""}
      ${ok && yTop - Y(1) > 14 ? tag((L + W - 12) / 2, (yTop + Y(1)) / 2 + 4, "lost at any level", "middle") : ""}
      ${!ok || d.why.top - rows[0].share > 0.05 ? tag(at[0][0] + 9, at[0][1] + 5, `${pct(rows[0].share)}${ok ? ": too weak" : ""}`, "start") : ""}
      ${rows.map((r, i) => (i % step ? "" : `<text x="${f1(X(r.from_db))}" y="${H - B + 14}" text-anchor="middle">${db(r.from_db)}</text>`)).join("")}
      <text x="${(L + W - 12) / 2}" y="${H - B + 31}" text-anchor="middle">level of the aircraft here, weak to strong</text><text x="${(L + W - 12) / 2}" y="${H - B + 45}" text-anchor="middle">(0 dB is the strongest the radio can take)</text>`);
  }

  // Each direction against all of them at the distances of its traffic.
  function directions(d, id, room, who) {
    const W = Math.max(290, Math.min(560, room)), H = 190, L = 46, B = 38, top = 14, wide = (W - L - 8) / d.ways.length, T = r3.T;
    const Y = (v) => top + (H - B - top) * (1 - v), X = (i) => L + i * wide;
    const bars = d.ways.map((r, i) => {
      if (!r) return `<text x="${f1(X(i) + wide / 2)}" y="${H - B - 6}" text-anchor="middle">?<title>${compass(i * 22.5)}: too little heard to say</title></text>`;
      const words = `${compass(i * 22.5)}: ${pct(r.share)} arrived, ${pct(r.usual)} is usual at these distances`, y = Y(r.share), u = Y(r.usual);
      return `${block(X(i) + 1.5, y, wide - 3, Y(0) - y, "got", words)}${r.share < r.usual - 0.1 ? block(X(i) + 1.5, u, wide - 3, y - u, "weak", words) : ""}<line x1="${f1(X(i) + 0.5)}" x2="${f1(X(i) + wide - 0.5)}" y1="${f1(u)}" y2="${f1(u)}" stroke="${T.text}" stroke-width="2.5"/>`;
    }).join("");
    const each = W < 420 ? 2 : 1, known = d.ways.map((r, i) => r && `${compass(i * 22.5)} ${pct(r.share)}, usual ${pct(r.usual)}`).filter(Boolean);
    return svg(W, H, id, `Share of the messages of ${who} received by direction, and what is usual at the distances of the traffic there: ${known.join("; ")}`, `${scale(W, L, Y)}${bars}
      ${d.ways.map((_, i) => (i % each ? "" : `<text x="${f1(X(i) + wide / 2)}" y="${H - B + 14}" text-anchor="middle" ${i % 4 ? "" : `style="font-weight:600" fill="${T.text}"`}>${compass(i * 22.5)}</text>`)).join("")}
      <text x="${(L + W - 8) / 2}" y="${H - 6}" text-anchor="middle">direction · thick line: usual at that distance</text>`);
  }
  function wayWords(d) {
    const rows = d.ways.map((r, i) => r && {...r, i, less: r.usual - r.share}).filter(Boolean);
    const bad = rows.filter((r) => r.less > 0.1).sort((a, b) => b.less - a.less).slice(0, 3);
    if (!bad.length) return "No direction falls behind the others by more than 10 of 100 messages.";
    return `Toward ${bad.map((r) => `<b>${compass(r.i * 22.5)}</b> ${pct(r.share)} arrive where ${pct(r.usual)} is usual`).join(", toward ")}. Either the terrain is in the way there, or something near the antenna.`;
  }

  const byWay = (d, id, room, who, words) => {
    const known = d.ways.filter(Boolean).length;
    return known < 4 ? `<p class="muted" style="margin:4px 0">Too little yet to compare directions: ${known ? `${num(known)} of 16 have` : "none has"} enough traffic.</p>` : `${directions(d, id, room, who)}<p style="margin:4px 0" id="${words}">${wayWords(d)}</p>`;
  };
  const minutes = (n) => `${num(n)} ${n === 1 ? "minute" : "minutes"}`;
  function verdict(d) {
    const w = d.why, p = d.parts, lost = 1 - d.share, all = `<b>${pct(d.share)}</b> of the messages from ${d.senders >= 250 ? "250 and more" : num(d.senders)} aircraft arrived, counted over ${minutes(d.minutes)} of flight on ${esc(d.device)}.`;
    if (w.state === "rising") return `${all} The strongest aircraft heard so far still gain with every dB, so the antenna is what limits it. How many are lost to two messages at once cannot be told yet: at most ${num(100 * (1 - w.top))} of 100.`;
    if (!p) return `${all} Too few aircraft came in strong to say why the others are lost. That takes ten of them, over twenty minutes, at levels where the share no longer grows.`;
    const says = lost < 0.1 ? "Nearly everything arrives." : p.weak > 1.5 * p.always ? "Most of the others are lost because the signal is weak: a better antenna, cable or place would help." : p.always > 1.5 * p.weak ? "Most of the others are lost however strong the aircraft is: a better antenna would bring little." : "Of the others, about as many are lost because the signal is weak as are lost however strong the aircraft is.";
    return `${all} ${says}${p.over >= 0.005 ? " Aircraft near by overdrive the radio: try less gain." : ""}`;
  }
  const best = (d) => (d.why.over_db == null ? "the strongest aircraft" : "aircraft that come in neither weak nor too strong");
  const why = (d) => `<h3>Where the messages go</h3><div style="overflow:auto"><table id="rc-why"><tr><th>Messages sent</th><th style="text-align:right;white-space:nowrap">Share</th><th>What it means</th></tr>
    <tr><td style="white-space:nowrap">${key("got")}arrived</td><td style="text-align:right;white-space:nowrap">${pct(d.parts.got)}</td><td>From ${best(d)} ${pct(d.why.top)} arrive, give or take ${pct(Math.max(0.01, d.why.error))}. With this much traffic that is about the most to be had here.</td></tr>
    ${["weak", "always", "over"].filter((k) => k !== "over" || d.parts.over >= 0.005).map((k) => `<tr><td>${key(k)}${PARTS[k][0]}</td><td style="text-align:right;white-space:nowrap">${pct(d.parts[k])}</td><td>${PARTS[k][1]}</td></tr>`).join("")}</table></div>`;
  function practice(d) {
    const far = d.rings.filter((r) => r.enough).at(-1);
    return far ? `${far.share >= 0.2 ? "Even at" : "At"} ${span(far)}, where ${pct(far.share)} arrive, a new position comes every ${seconds(0.5 / Math.max(0.001, far.share))} on average, and with a chance of ${chance(far.soon)} within 10 s.` : "";
  }
  const table = (d, id, ship) => `<details style="margin:4px 0" id="${id}"><summary>The same as a table</summary><div style="overflow:auto"><table style="white-space:nowrap"><tr><th>Distance</th><th style="text-align:right">Arrived</th><th style="text-align:right">${ship ? "A report every" : "A position every"}</th><th style="text-align:right">${ship ? "They send one every" : "One within 10 s"}</th><th style="text-align:right">${ship ? "Ships" : "Aircraft"}</th><th style="text-align:right">${ship ? "Reports" : "Minutes"}</th></tr>
    ${d.rings.map((r) => `<tr><td>${span(r)}</td>${r.enough ? `<td style="text-align:right">${pct(r.share)}</td><td style="text-align:right">${seconds(ship ? r.every_s : 0.5 / Math.max(0.001, r.share))}</td><td style="text-align:right">${ship ? seconds(r.sends_s) : chance(r.soon)}</td>` : `<td colspan="3" class="muted">too little to say</td>`}<td style="text-align:right">${r.senders >= 250 ? "250+" : num(r.senders)}</td><td style="text-align:right">${num(r.n)}</td></tr>`).join("")}</table></div></details>`;
  const others = (d) => (d.radios.length < 2 ? "" : `<p class="muted" style="margin:4px 0">Shown is ${esc(d.device)}, which heard most. ${d.radios.filter((r) => r.device !== d.device).map((r) => `${esc(r.device)}: ${r.share == null ? "too little to say" : pct(r.share)}`).join(", ")}. Choose another one under Radio.</p>`);

  function aircraft(d, room) {
    const heard = r3.data.sources.some((s) => s.kind === "adsb");
    if (!d) return !heard ? "" : `<h3>Aircraft</h3><div class="empty" id="rc-none">Aircraft are heard, but nobody counted their messages by kind. readsb and dump1090 tell only the sum, and it holds the answers to radars, which come at no known rate. The box's own decoder counts them, from the day it runs: <code>own_decoder: true</code> on the station (<a href="${DOCS}adsb.md#with-the-boxs-own-decoder" target="_blank" rel="noopener">how, and what it costs</a>).</div>`;
    if (!d.enough) return `<h3>Aircraft</h3><div class="empty">Too little yet: ${minutes(d.n)} of flight from ${num(d.senders)} aircraft counted. From ${num(d.needs[0])} minutes and ${num(d.needs[1])} aircraft on, this shows how many of their messages arrive.</div>`;
    const half = room >= 1000 ? (room - 24) / 2 : room;
    return `<p style="margin:4px 0" id="rc-words">${verdict(d)}</p><p style="margin:4px 0" id="rc-compare"><b>To compare two antennas or gains</b>, take the same distance, and see how many aircraft and minutes each of them counted in the same time. A weaker one loses whole aircraft, and those are not in the share.</p>${others(d)}
      <div style="display:flex;flex-wrap:wrap;gap:4px 24px"><div style="flex:1 1 440px;min-width:0;max-width:580px"><h3>What arrives at every distance <span class="sub">of the aircraft that were heard at all</span></h3>${distances(d, "rc-rings", half, "aircraft")}<p style="margin:4px 0">${practice(d)}</p>${table(d, "rc-table", false)}</div>
      ${d.levels.length > 1 ? `<div style="flex:1 1 440px;min-width:0;max-width:580px"><h3>Two at once, or too weak? <span class="sub">share received by the level of the aircraft</span></h3>${levels(d, half)}${d.why.over_db == null ? "" : `<p style="margin:4px 0">Above ${db(d.why.over_db)} less arrives again: the radio is overdriven. Try less gain.</p>`}</div>` : ""}</div>
      <div style="display:flex;flex-wrap:wrap;gap:4px 24px">${d.parts ? `<div style="flex:1 1 440px;min-width:0;max-width:580px">${why(d)}</div>` : ""}
      <div style="flex:1 1 440px;min-width:0;max-width:580px"><h3>By direction <span class="sub">against all directions at the same distance</span></h3>${byWay(d, "rc-ways", half, "aircraft", "rc-way-words")}</div></div>`;
  }
  function ships(d, room) {
    if (!d) return "";
    const head = `<h3>Ships <span class="sub">position reports on 162 MHz (AIS)</span></h3>`;
    if (!d.enough) return `${head}<div class="empty">Too little yet: ${num(d.n)} position ${d.n === 1 ? "report" : "reports"} from ${num(d.senders)} ${d.senders === 1 ? "ship" : "ships"} counted. From ${num(d.needs[0])} reports and ${num(d.needs[1])} ships on, this shows how many of them arrive.</div>`;
    const half = room >= 1000 ? (room - 24) / 2 : room, one = d.channels.one, on = d.channels.a > d.channels.b ? "A (161.975 MHz)" : "B (162.025 MHz)";
    return `${head}<p style="margin:4px 0" id="rc-ships"><b>${pct(d.share)}</b> of the position reports of ${d.senders >= 250 ? "250 and more" : num(d.senders)} ships arrived on ${esc(d.device)}, ${num(d.got)} of ${num(d.sent)}. ${one ? `All of them came on channel ${on}. Ships take turns on two channels, so half is the most this radio can get: listen to both.` : "Both channels were heard."}</p>${others(d)}
      <div style="display:flex;flex-wrap:wrap;gap:4px 24px"><div style="flex:1 1 440px;min-width:0;max-width:580px">${distances(d, "rc-ship-rings", half, "ships")}${table(d, "rc-ship-table", true)}</div>
      <div style="flex:1 1 440px;min-width:0;max-width:580px">${byWay(d, "rc-ship-ways", half, "ships", "rc-ship-way-words")}</div></div>`;
  }

  // ---- asking the box: once for a question, for the chapter and for the picture ----
  let got = null, asking = null;
  async function ask() {
    const q = r3.query({survey: null}), mark = q + r3.data.now;
    if (got && got.mark === mark) return got;
    if (asking && asking.mark === mark) return asking.answer;
    const answer = (async () => {
      const r = await r3.api(`/api/reception/count?${q}`);
      if (!r.ok) throw new Error(await r3.detail(r));
      return (got = {...await r.json(), mark});
    })();
    asking = {mark, answer};
    try { return await answer; } finally { asking = null; }
  }
  let painted = null;  // the colours the chapter was drawn in
  const fold = r3.fold("rc-fold", "Messages received", "how many of what aircraft and ships send arrives, and why the rest is lost", async (body) => {
    painted = r3.T;
    if (r3.survey) { body.innerHTML = `<div class="empty">A survey keeps no counts. Go back to the long history to see them.</div>`; return; }
    const d = await ask(), kind = $("r3-kind").value, room = body.clientWidth || 560;
    const text = kind && !["adsb", "ais"].includes(kind) ? "" : aircraft(kind === "ais" ? null : d.aircraft, room) + ships(d.ships, room);
    const patches = [d.aircraft, d.ships].some((k) => k && k.enough);
    body.innerHTML = !text ? `<div class="empty">Counted are aircraft and ships only, since they send at a known rate. ${kind ? "Choose one of them, or all, under Traffic." : "None of them was heard in this period."}</div>`
      : `${text}${patches ? `<p style="margin:8px 0"><button type="button" class="small" id="rc-show">Show it on the land</button></p>` : ""}
      <p class="muted" style="margin:6px 0;max-width:760px">Counted from known rates: in the air an aircraft sends its position twice and its speed twice a second, a ship its position every 2 s to 3 min, by its speed. Aircraft and ships that were never heard are not in it, nor what one sent before its first and after its last message here, so far out the true share is lower. What is missed, and why, above, counts whether an aircraft was heard at all in a minute.</p>`;
  });
  fold.body.addEventListener("click", (e) => { if (e.target.id === "rc-show") { on = true; look("top"); show().catch(r3.fail); $("r3-stage").scrollIntoView({block: "center"}); } });
  r3.on("show", () => { if (painted && painted !== r3.T) { painted = r3.T; fold.again(); } });  // light, dark or night
  const look = (how) => { if (r3.view !== "space") r3.look("space"); document.querySelector(`[data-look="${how}"]`).click(); };

  // ---- on the land: every patch is filled as far as the messages arrive ----
  let on = false;
  const bar = r3.bar("rc-bar");
  bar.innerHTML = `<label><input type="checkbox" id="rc-on"> messages received</label> <label id="rc-who-box">from <select id="rc-who"><option value="aircraft">aircraft</option><option value="ships">ships</option></select></label>`;
  r3.layer("arrived", {before: "points", ontop: true});
  const shown = () => { const k = $("rc-who").value, d = got && !r3.survey ? got : null; return !on || !d ? null : d[k] && d[k].enough ? d[k] : [d.aircraft, d.ships].find((v) => v && v.enough) || null; };
  const HALF = 10.4;  // degrees to each side of the middle: a gap stays between two directions
  function mesh() {
    const d = shown(), out = [], edge = [];
    if (d) {
      const fill = r3.rgb(r3.T.path.direct), rim = r3.rgb(r3.T.text), up = 0.004 * r3.R / r3.stretch;
      const p = (deg, km) => r3.at(deg, km, r3.zOf((deg + 360) % 360, km) + up);
      for (const [way, ring, share] of d.patches) {
        const mid = way * 22.5, a = Math.max(d.edges_km[ring], 0.02 * r3.R), b = Math.min(d.edges_km[ring + 1], r3.R), wide = HALF * share / 100, inner = a + 0.06 * (b - a), outer = b - 0.06 * (b - a);
        if (outer <= inner) continue;
        const steps = Math.max(2, Math.min(10, Math.ceil((outer - inner) / 8))), turns = 6;
        for (let i = 0; i < steps; i++) for (let k = 0; k < turns; k++) {
          const [u, v] = [i, i + 1].map((s) => inner + (outer - inner) * s / steps), [l, r] = [k, k + 1].map((s) => mid - wide + 2 * wide * s / turns);
          r3.quad(out, p(l, u), p(l, v), p(r, v), p(r, u), fill, fill, fill, fill, 0.72);
        }
        // The whole patch as a frame: filled to its sides, every message arrives.
        const line = (x, y) => { r3.vert(edge, x, rim, 0.55); r3.vert(edge, y, rim, 0.55); };
        for (let k = 0; k < 8; k++) for (const km of [inner, outer]) line(p(mid - HALF + 2 * HALF * k / 8, km), p(mid - HALF + 2 * HALF * (k + 1) / 8, km));
        for (let i = 0; i < steps; i++) for (const side of [-HALF, HALF]) line(p(mid + side, inner + (outer - inner) * i / steps), p(mid + side, inner + (outer - inner) * (i + 1) / steps));
      }
    }
    r3.upload("arrived", "blend", out); r3.upload("arrived-rim", "line", edge);
  }
  r3.layer("arrived-rim", {before: "points", ontop: true});
  async function show() {
    if (on) await ask();
    const d = shown();
    $("rc-on").checked = on; bar.hidden = !on && !got;
    $("rc-who-box").hidden = !got || ![got.aircraft, got.ships].every((k) => k && k.enough);
    if (d && got) $("rc-who").value = d === got.ships ? "ships" : "aircraft";
    if (d) r3.take("count", () => { on = false; show(); }); else r3.leave("count");
    r3.quiet("count", !!d);
    if (r3.gl) mesh();
    r3.hide(["skin", "reach", "ideal"], !!d);
  }
  $("rc-on").addEventListener("change", (e) => { on = e.target.checked; show().catch(r3.fail); });
  $("rc-who").addEventListener("change", () => show().catch(r3.fail));
  r3.on("load", () => { if (on) show().catch(r3.fail); });
  r3.on("build", mesh);
  r3.key(() => (shown() ? `<span id="rc-key"><svg width="30" height="12" aria-hidden="true" style="margin-right:5px;vertical-align:-1px"><rect x=".5" y=".5" width="29" height="11" fill="none" stroke="${r3.T.muted}"/><rect x="8" y="1" width="14" height="10" fill="${r3.T.path.direct}"/></svg>messages received: a frame filled from side to side stands for all of them, one half filled for half</span>` : ""));
  r3.dots(() => {
    const d = shown();
    if (!d) return [];
    const who = d === got.ships ? ["ships", "reports"] : ["aircraft", "minutes"];
    return d.patches.map(([way, ring, share, n]) => {
      const km = (d.edges_km[ring] + d.edges_km[ring + 1]) / 2, deg = way * 22.5;
      return {pos: r3.at(deg, km, r3.zOf(deg, km)), tip: () => `<b>${share} % of the messages arrived</b><br>${who[0]} ${km0(d.edges_km[ring])} to ${away(d.edges_km[ring + 1])} ${compass(deg)}<br><span class="muted">counted over ${num(n)} ${who[1]}</span>`};
    });
  });
});
