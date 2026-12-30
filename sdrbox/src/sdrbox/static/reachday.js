// Two parts of the 3D reception map (reception.js) that look at the clock
// (reachhours.py answers them):
//   By hour of the day   a chapter: does the antenna hear less at certain hours
//                        than one would expect from where the aircraft are?
//   Play a day           the aircraft of the last week, heard and missed, move
//                        through the picture as they flew
// Times are those of the browser's clock. Flights are read hour by hour, the next
// ones ahead. Nothing is drawn while the picture is out of sight.
(window.sdrboxReach ||= []).push((r3) => {
  const {$, esc, api, num, where, RAD} = r3;
  const REPLAY = !!window.SDRBOX_REPLAY, HOUR = 3600;
  const zone = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; } })();
  const clock = (t) => { const d = new Date(t * 1000); return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`; };
  const dayName = (t) => new Date(t * 1000).toLocaleDateString([], {weekday: "short", day: "numeric", month: "short"});
  const pct = (v, d = 0) => `${num(100 * v, d)} %`;
  // At night all is red, and blue would be nearly black: what was heard takes the ink of the text.
  const ink = (T) => (sdrboxTheme.now === "night" ? T.text : T.path.direct);

  // ---------------------------------------------------------------- by hour of the day
  r3.fold("r3-hours", "By hour of the day", "is something switched on at certain hours that makes the reception worse?", async (body) => {
    const r = await api(`/api/reception/hours?${r3.query({kind: null, survey: null, ...(REPLAY || !zone ? {} : {zone})})}`);
    if (!r.ok) { body.innerHTML = `<div class="empty">${esc(REPLAY ? "This recorded demo has the hours for the last 30 days and all radios only." : await r3.detail(r))}</div>`; return; }
    hoursBox(body, await r.json());
  });
  const STATE = {worse: "clearly worse", usual: "as expected", little: "too little"};
  function hoursBox(body, got) {
    const known = got.hours.some((h) => h.state !== "little"), past = String(got.past).padStart(2, "0"), at = (h) => `${h}:${past}`;
    const whose = got.zone ? `your clock (${esc(got.zone)})` : "the clock of the box";
    const words = got.verdict.map((v, i) => `<p style="margin:4px 0;max-width:760px"${i ? "" : ' id="r3-hours-words"'}>${got.worse[i] ? `<b>${esc(v.slice(0, v.indexOf(". ") + 1))}</b>${esc(v.slice(v.indexOf(". ") + 1))}` : esc(v)}</p>`).join("");
    if (!known) { body.innerHTML = words; return; }
    const span = `${num(got.minutes)} aircraft minutes on ${esc(got.device)}, ${dayName(got.from)} to ${dayName(got.until)}`;
    const T = r3.T, level = (v) => (v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${num(Math.abs(v), 1)} dB`);
    const row = (h) => (h.state === "little" ? `<tr class="muted"><td>${at(h.hour)}</td><td colspan="7">too little: ${num(h.minutes)} minutes</td></tr>`
      : `<tr><td>${at(h.hour)}</td><td>${num(h.aircraft)} on ${h.days} ${h.days === 1 ? "day" : "days"}</td><td>${num(h.at_once, 1)}</td><td>${pct(h.share)}</td><td>${pct(h.low)} to ${pct(h.high)}</td><td>${pct(h.expected)}</td><td>${level(h.level_db)}</td><td>${h.state === "worse" ? "<b>clearly worse</b>" : STATE[h.state]}</td></tr>`);
    const play = got.worse.length ? `<button type="button" class="small" id="r3-hours-play" data-at="${got.worse[0].last}">Play ${got.zone ? `${at(got.worse[0].from)} to ${at(got.worse[0].to)}` : "these hours"} in the picture</button>` : "";
    body.innerHTML = `${words}${play ? `<p style="margin:6px 0">${play}</p>` : ""}${chart(got, Math.max(300, Math.min(760, body.clientWidth || 560)), T, whose)}
      <p class="muted" style="margin:4px 0;max-width:760px">Hours on ${whose}. ${span}. Dots: heard, and the range in which the true share lies almost surely. Dashed: expected, by what the same antenna hears at the other hours of aircraft at the same distance, direction and height.${got.worse.length ? " Hatched, with an open dot: clearly worse." : ""} An hour with fewer than ${got.need.aircraft} aircraft stays empty. The last ${got.kept_days / 7} weeks are kept.</p>
      <details id="r3-hours-table"><summary>Every hour in a table</summary><div style="overflow:auto"><table style="width:auto;white-space:nowrap"><tr><th>From</th><th>Aircraft</th><th>At once</th><th>Heard</th><th>Range</th><th>Expected</th><th>Level against usual</th><th></th></tr>${got.hours.map(row).join("")}</table></div></details>`;
    const b = $("r3-hours-play");
    if (b) b.addEventListener("click", () => enter(Number(b.dataset.at) - 900).catch(r3.fail));
  }

  function chart(got, W, T, whose) {
    const H = 268, L = 46, B = 40, top = 14, low = 172, hours = got.hours, known = hours.filter((h) => h.state !== "little");
    const floor = Math.max(0, Math.floor(10 * Math.min(...known.map((h) => Math.min(h.low, h.expected))) - 0.5) / 10), roof = Math.min(1, Math.ceil(10 * Math.max(...known.map((h) => Math.max(h.high, h.expected))) + 0.2) / 10);
    const wide = (W - L - 8) / 24, X = (h) => L + h * wide, Y = (v) => top + (low - top) * (roof - v) / (roof - floor), f = (v) => v.toFixed(1);
    const step = r3.SHAPE.tidy(roof - floor, 5), ticks = [];
    for (let k = Math.ceil(floor / step - 0.001); k * step <= roof + 0.001; k++) ticks.push(k * step);
    const grid = ticks.map((v) => `<line x1="${L}" x2="${W - 8}" y1="${f(Y(v))}" y2="${f(Y(v))}" stroke="${T.line}"/><text x="${L - 5}" y="${f(Y(v) + 4)}" text-anchor="end">${pct(v)}</text>`).join("");
    const past = String(got.past).padStart(2, "0"), every = W < 480 ? 6 : 3;
    const across = [...Array(24 / every + 1).keys()].map((k) => k * every).map((h) => `<line x1="${f(X(h))}" x2="${f(X(h))}" y1="${H - B}" y2="${H - B + 4}" stroke="${T.muted}"/><text x="${f(X(h))}" y="${H - B + 16}" text-anchor="${h === 24 ? "end" : h ? "middle" : "start"}">${h}:${past}</text>`).join("");
    let line = "", before = false;  // the dashed line of what is expected, one step per hour
    for (const h of hours) {
      if (h.state === "little") { before = false; continue; }
      line += `${before ? "L" : "M"}${f(X(h.hour))} ${f(Y(h.expected))}H${f(X(h.hour + 1))}`; before = true;
    }
    const most = Math.max(1, ...known.map((h) => h.at_once)), tall = 30, base = H - B;
    const each = hours.map((h) => {
      const x = X(h.hour), mid = x + wide / 2, name = `${h.hour}:${past} to ${(h.hour + 1) % 24}:${past}`;
      if (h.state === "little") return `<rect x="${f(x)}" y="${top}" width="${f(wide)}" height="${base - top}" fill="transparent"><title>${name}: too little, ${num(h.minutes)} minutes</title></rect>`;
      const bad = h.state === "worse", c = bad ? T.limit.blocked : ink(T), title = `${name}: ${pct(h.share)} heard (${pct(h.low)} to ${pct(h.high)}), ${pct(h.expected)} expected, ${STATE[h.state]}. ${num(h.aircraft)} aircraft on ${h.days} days, ${num(h.at_once, 1)} at once`;
      return `${bad ? `<rect x="${f(x)}" y="${f(Y(h.expected))}" width="${f(wide)}" height="${f(Y(h.share) - Y(h.expected))}" fill="url(#r3-hours-gap)"/>` : ""}
        <line x1="${f(mid)}" x2="${f(mid)}" y1="${f(Y(h.high))}" y2="${f(Y(h.low))}" stroke="${c}" stroke-width="2" opacity=".55"/><circle cx="${f(mid)}" cy="${f(Y(h.share))}" r="${bad ? 4.5 : 3.5}" fill="${bad ? T.card : c}" stroke="${c}" stroke-width="${bad ? 2.5 : 1}"/>
        <rect x="${f(x + 1)}" y="${f(base - tall * h.at_once / most)}" width="${f(wide - 2)}" height="${f(tall * h.at_once / most)}" fill="${T.muted}" opacity=".45"/>
        <rect x="${f(x)}" y="${top}" width="${f(wide)}" height="${base - top}" fill="transparent" data-hour="${h.hour}"><title>${title}</title></rect>`;
    }).join("");
    // Straight at the marks: what they are, and how much is missing.
    const halo = r3.halo(), room = Math.ceil(56 / wide), calm = (h) => Array.from({length: room}, (_, k) => hours[h.hour + k]).filter((q) => q && q.state === "usual");
    const mark = known.find((h) => h.hour >= 6 && calm(h).length === room) || known[0], beside = calm(mark).length ? calm(mark) : [mark];
    const worst = got.worse.slice(0, 3).map((t) => {
      const n = (t.to - t.from + 24) % 24 || 24, inside = Array.from({length: n}, (_, k) => hours[(t.from + k) % 24]), x = X(Math.min(23, t.from) + Math.min(n, 24 - t.from) / 2), y = Math.max(...inside.map((h) => Y(h.low)));
      return `<text x="${f(Math.max(L + 40, Math.min(W - 50, x)))}" y="${f(Math.min(low + 4, y + 14))}" text-anchor="middle" fill="${T.text}" style="font-weight:600" ${halo}>${pct(t.share)}, not ${pct(t.expected)}</text>`;
    }).join("");
    const say = got.worse.length ? got.worse.map((t) => `from ${t.from}:${past} to ${t.to}:${past} ${pct(t.share)} instead of ${pct(t.expected)}`).join(", ") : "no hour is clearly worse than expected";
    return `<svg viewBox="0 0 ${W} ${H}" id="r3-hours-chart" role="img" aria-label="Share of the aircraft minutes heard at every hour of the day against what is expected: ${say}. The table below holds the numbers." style="width:100%;max-width:${W}px;height:auto;font-size:11px;fill:${T.muted}">
      <defs><pattern id="r3-hours-gap" width="6" height="6" patternUnits="userSpaceOnUse"><path d="M-1 7L7 -1M-1 1L1 -1M5 7L7 5" stroke="${T.limit.blocked}" stroke-width="1.4"/></pattern></defs>
      ${grid}${each}<path d="${line}" fill="none" stroke="${T.text}" stroke-width="1.8" stroke-dasharray="5 3" pointer-events="none"/>${worst}
      <text x="${f(X(mark.hour) + 2)}" y="${f(Math.min(...beside.map((q) => Math.min(Y(q.expected), Y(q.high)))) - 6)}" fill="${T.text}" ${halo}>expected</text><text x="${f(X(mark.hour) + 2)}" y="${f(Math.max(...beside.map((q) => Math.max(Y(q.expected), Y(q.low)))) + 14)}" fill="${T.text}" ${halo}>heard</text>
      ${across}<text x="${L}" y="${base - tall - 6}">up to ${num(most)} aircraft at once, as far as this antenna knows</text>
      <text x="${(L + W - 8) / 2}" y="${H - 6}" text-anchor="middle">hour of the day on ${whose}</text></svg>`;
  }

  // ---------------------------------------------------------------- play a day
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  const SPEEDS = [[1, "1 minute"], [5, "5 minutes"], [15, "15 minutes"]];
  const NEAR_S = 150, EDGE_S = 45, TRAIL_S = 480;  // two minutes apart: one way; seen this long before its first and after its last minute
  $("r3-live-box").insertAdjacentHTML("afterend", `<label id="r3-day-box" title="The aircraft of the last 7 days, heard and missed, move through the picture as they flew"><input type="checkbox" id="r3-day-on"> play a day</label>`);
  const bar = r3.bar("r3-day"), box = $("r3-day-on");
  bar.innerHTML = `<button type="button" class="small primary" id="r3-day-play" style="min-width:58px">Play</button>
    <label>Day <select id="r3-day-day"></select></label>
    <label>Speed <select id="r3-day-speed">${SPEEDS.map(([v, l]) => `<option value="${v}"${v === 5 ? " selected" : ""}>${l} a second</option>`).join("")}</select></label>
    <label id="r3-day-radios" hidden>Radio <select id="r3-day-radio"></select></label>
    <span id="r3-day-now" style="font-variant-numeric:tabular-nums;flex:1 1 280px"></span>
    <div style="flex:1 1 100%;min-width:0"><div id="r3-day-about" class="muted" style="margin:0 8px 2px;font-size:11px"></div><div id="r3-day-profile" style="position:relative;height:38px;margin:0 8px"></div>
      <input type="range" id="r3-day-at" min="0" max="1439" step="1" value="0" aria-label="Time of the day" style="display:block;width:100%;margin:0;height:24px;touch-action:pan-y">
      <div id="r3-day-axis" class="muted" style="position:relative;height:16px;margin:0 8px"></div></div>
    <div id="r3-day-note" class="muted" style="flex:1 1 100%"></div>`;

  let on = false, playing = false, seen = true, index = null, radio = null, day = null, t = 0, before = null;
  let hours = new Map(), ways = [], built = "", shown = [], stateAt = {}, spoken = "";
  const speed = () => Number($("r3-day-speed").value) * 60;

  // ---- what is asked of the box: one hour at a time, the next ones ahead ----
  const key = (h) => `${radio.device}/${h}`;
  const has = (h) => radio.hours.some((r) => r[0] === h);
  function ask(h) {
    const k = key(h);
    if (hours.has(k) || !has(h)) return;
    hours.set(k, null);  // on its way
    const q = new URLSearchParams({hour: h, ...(radio === index.radios[0] ? {} : {device: radio.device})});
    api(`/api/reception/day?${q}`).then(async (r) => {
      if (!hours.has(k)) return;
      if (!r.ok && !REPLAY) { hours.delete(k); throw new Error(await r3.detail(r)); }
      hours.set(k, r.ok ? unpack(await r.json()) : {missing: true});
      while (hours.size > 14) hours.delete([...hours.keys()].reduce((a, b) => (Math.abs(b.split("/").pop() - t / HOUR) > Math.abs(a.split("/").pop() - t / HOUR) ? b : a)));
      built = ""; frame();
    }).catch((e) => { setPlaying(false); r3.fail(e); });
  }
  function unpack(got) {
    return got.tracks.map(([name, ...rows]) => {
      const flags = rows.pop(), sum = [0, 0, 0, 0];
      return {name, pts: [...flags].map((heard, i) => {
        rows.forEach((r, c) => { sum[c] += r[i]; });
        const x = sum[1] * got.xy_km, y = sum[2] * got.xy_km;
        return {t: sum[0], x, y, alt: sum[3] * got.alt_m, km: Math.hypot(x, y), heard: heard === "1"};
      })};
    });
  }
  const loaded = (h) => !has(h) || !!hours.get(key(h));
  // The hours around the clock put together: an aircraft flies on from one into the next.
  function join() {
    const h = Math.floor(t / HOUR), list = [h - 1, h, h + 1].map(key), now = `${list}|${list.map((k) => !!hours.get(k))}|${r3.eye()}`;
    if (now === built) return;
    built = now;
    const all = new Map();
    for (const k of list) for (const w of Array.isArray(hours.get(k)) ? hours.get(k) : []) all.set(w.name, (all.get(w.name) || []).concat(w.pts));
    ways = [...all].map(([name, pts]) => ({name, pts}));
    for (const w of ways) for (const p of w.pts) p.pos = [p.x, p.y, (p.alt - r3.eye()) / 1000 - r3.drop(p.km)];
  }

  // ---- one moment ----
  const mix = (a, b, f) => a + (b - a) * f;
  function placeOf(w) {  // where it is at t, or nothing
    const p = w.pts;
    let lo = 0, hi = p.length;  // the first point after t
    while (lo < hi) { const m = (lo + hi) >> 1; if (p[m].t <= t) lo = m + 1; else hi = m; }
    const a = p[lo - 1], b = p[lo];
    if (a && b && b.t - a.t <= NEAR_S) {
      const f = (t - a.t) / (b.t - a.t), near = f < 0.5 ? a : b;
      return {w, i: f < 0.5 ? lo - 1 : lo, heard: near.heard, x: mix(a.x, b.x, f), y: mix(a.y, b.y, f), alt: mix(a.alt, b.alt, f), pos: a.pos.map((v, k) => mix(v, b.pos[k], f))};
    }
    const q = a && t - a.t <= EDGE_S ? a : b && b.t - t <= EDGE_S ? b : null;
    return q ? {w, i: q === a ? lo - 1 : lo, heard: q.heard, x: q.x, y: q.y, alt: q.alt, pos: q.pos} : null;
  }
  // Since when it was there, and heard or missed, without a break.
  function since(s) {
    const p = s.w.pts;
    let i = s.i, k = s.i;
    while (i > 0 && p[i].t - p[i - 1].t <= NEAR_S) i--;
    while (k > i && p[k - 1].heard === s.heard) k--;
    const begin = (Math.floor(t / HOUR) - 1) * HOUR, cut = i === 0 && p[0].t < begin + 90;  // it was there before the hours that are here
    return {there: (cut ? "before " : "") + clock(p[i].t), same: (cut && k === i ? "before " : "") + clock(p[k].t)};
  }
  function tip(s) {
    const km = Math.hypot(s.x, s.y), q = since(s), z = (s.alt - r3.eye()) / 1000 - r3.drop(km);
    const name = s.w.name.startsWith("?") ? "Aircraft" : esc(s.w.name.toUpperCase());
    return `<b>${name}</b> ${s.heard ? "heard" : "<b>not heard</b>"} on ${esc(radio.device)}<br>${where({km, az: (Math.atan2(s.x, s.y) / RAD + 360) % 360, alt: s.alt, el: Math.atan2(z, km) / RAD})}<br><span class="muted">there since ${q.there}, ${s.heard ? "heard" : "not heard"} since ${q.same}</span>`;
  }
  const quietAt = () => (radio ? radio.quiet.find(([a, b]) => t >= a && t < b) : null);
  function frame() {
    if (!on || !radio) return;
    const h = Math.floor(t / HOUR);
    for (const k of [h, h - 1, h + 1, ...(playing ? [h + 2] : [])]) ask(k);
    join();
    const gap = quietAt(), missing = hours.get(key(h)) && hours.get(key(h)).missing;
    shown = gap || missing ? [] : ways.map(placeOf).filter(Boolean);
    const heard = shown.filter((s) => s.heard).length, wait = !loaded(h);
    stateAt = {gap, missing, wait, heard, there: shown.length};
    words(); r3.draw();
  }
  function words() {
    const {gap, missing, wait, heard, there} = stateAt, el = $("r3-day-now"), at = $("r3-day-at");
    const text = gap ? `${clock(t)}, nothing was recorded from ${clock(gap[0])} to ${clock(gap[1])}` : missing ? `${clock(t)}, this hour is not in the recording` : wait ? `${clock(t)}, reading the flights…` : `${clock(t)}, ${there} aircraft there, ${heard} heard, ${there - heard} missed`;
    const why = gap ? "The box or its radio was off, or no aircraft came by." : missing ? "This recorded demo holds a few hours only. A box of your own has all hours of the last 7 days." : "Filled dots: heard. Rings: there and not heard. Flights stay on the box.";
    if (text !== spoken) { spoken = text; el.textContent = text; at.setAttribute("aria-valuetext", text); }
    if ($("r3-day-note").textContent !== why) $("r3-day-note").textContent = why;
    const v = String(Math.floor((t - day.from) / 60));
    if (at.value !== v) at.value = v;
  }

  // ---- on the picture: aircraft with the way of their last minutes, and the clock ----
  // Drawn on the canvas over the 3D one, where a line may be thick and have light around it.
  r3.on("label", (put, g) => {
    if (!on || !radio || r3.view !== "space") return;
    const T = r3.T, paint = (heard) => (heard ? T.ideal : T.weak), spots = [];
    g.save(); g.lineCap = "round";
    for (const s of shown) {
      const here = r3.project(s.pos), km = Math.hypot(s.x, s.y), foot = r3.project([s.x, s.y, r3.zOf((Math.atan2(s.x, s.y) / RAD + 360) % 360, km)]);
      if (!here) continue;
      spots.push([s, here]);
      const way = [];  // back from where it is
      for (let k = s.i; k >= 0; k--) {
        const p = s.w.pts[k], next = s.w.pts[k + 1];
        if (p.t > t) continue;
        if (t - p.t > TRAIL_S || (next && next.t - p.t > NEAR_S)) break;
        way.push([p, r3.project(p.pos)]);
      }
      if (foot) { g.strokeStyle = T.muted; g.lineWidth = 1; g.globalAlpha = 0.35; g.setLineDash([]); g.beginPath(); g.moveTo(here[0], here[1]); g.lineTo(foot[0], foot[1]); g.stroke(); }
      for (const under of [true, false]) {
        let from = here, heard = s.heard;
        for (const [p, to] of way) {
          if (from && to) {
            g.strokeStyle = under ? T.bg : paint(heard); g.lineWidth = under ? 5 : 2;
            g.globalAlpha = (under ? 0.6 : 0.85) * (1 - (t - p.t) / TRAIL_S) + 0.05; g.setLineDash(heard ? [] : [1, 5]);
            g.beginPath(); g.moveTo(from[0], from[1]); g.lineTo(to[0], to[1]); g.stroke();
          }
          from = to; heard = p.heard;
        }
      }
    }
    g.setLineDash([]); g.globalAlpha = 1;
    for (const [s, q] of spots.sort((a, b) => b[1][2] - a[1][2])) {  // the nearest last
      g.beginPath(); g.arc(q[0], q[1], s.heard ? 6.5 : 8, 0, 7); g.fillStyle = T.bg; g.fill();
      g.beginPath(); g.arc(q[0], q[1], 5, 0, 7);
      if (s.heard) { g.fillStyle = paint(true); g.fill(); } else { g.strokeStyle = paint(false); g.lineWidth = 2.5; g.stroke(); }
    }
    g.textAlign = "left"; g.textBaseline = "alphabetic"; g.lineWidth = 4; g.lineJoin = "round"; g.strokeStyle = T.bg;
    const {gap, missing, wait, heard, there} = stateAt, say = (text, x, y, font, colour) => { g.font = font; g.strokeText(text, x, y); g.fillStyle = colour; g.fillText(text, x, y); };
    say(clock(t), 12, 32, "600 24px system-ui, sans-serif", T.text);
    say(dayName(t), 84, 31, "12px system-ui, sans-serif", T.muted);
    say(gap ? "nothing recorded" : missing ? "not in this recording" : wait ? "reading…" : `${heard} heard, ${there - heard} missed`, 12, 50, "12px system-ui, sans-serif", T.text);
    g.restore();
  });
  r3.dots(() => (on && r3.view === "space" ? shown.map((s) => ({pos: s.pos, tip: () => tip(s)})) : []));
  r3.key(() => {
    if (!on) return "";
    return `<span style="flex-basis:100%;height:0"></span><span>Play a day:</span><span><span class="dot" style="background:${r3.T.ideal}"></span>heard</span><span>${r3.ring(r3.T.weak)}there and not heard</span><span class="muted">with the way of the last ${TRAIL_S / 60} minutes, dotted where it was not heard</span>`;
  });
  r3.on("build", () => { if (on && radio && day) frame(); });  // heights may count from another antenna now

  // ---- the clock runs ----
  let raf = 0, timer = 0, last = 0, cost = 0, seenAt = 0, step = 0;
  const LONGEST_REST = 3000;
  function setPlaying(v) {
    playing = v && on;
    $("r3-day-play").textContent = playing ? "Pause" : "Play";
    $("r3-day-now").setAttribute("aria-live", playing ? "off" : "polite");
    cancelAnimationFrame(raf); clearTimeout(timer); raf = timer = last = step = 0;
    if (playing) run();
  }
  function run(rest = 0) {
    if (!playing || !seen || raf || timer) return;
    if (still.matches) timer = setTimeout(() => { timer = 0; if (!document.hidden) advance(1); run(); }, 1000);
    else if (rest > 50) timer = setTimeout(() => { timer = 0; run(); }, rest - 16);
    else raf = requestAnimationFrame(tick);
  }
  function tick(now) {
    raf = 0;
    if (!playing || !seen) { last = step = 0; return; }
    // The picture is drawn in the next frame, and the browser calls again once it is out: so
    // long it took. 25 pictures a second, and half of what a slow computer manages, however
    // slow that is: the page needs the other half for its buttons.
    if (step === 1) { step = 2; seenAt = now; run(); return; }
    if (step === 2) { const took = now - seenAt; cost = took > cost ? took : 0.8 * cost + 0.2 * took; step = 0; }
    const rest = last + Math.min(LONGEST_REST, cost > 45 ? 2 * cost : 38) - now;
    if (last && rest > 0) { run(rest); return; }
    const dt = last ? Math.min(1, (now - last) / 1000) : 0;
    last = now; step = 1;
    advance(dt);
    run();
  }
  function advance(seconds) {
    if (!loaded(Math.floor(t / HOUR))) { frame(); return; }  // the clock waits for the flights
    const gap = quietAt(), rate = gap ? Math.max(speed(), (gap[1] - gap[0]) / 2) : stateAt.missing ? HOUR : speed();
    let to = t + seconds * rate;
    if (still.matches) to = Math.round(to / 60) * 60;
    if (gap && to > gap[1]) to = gap[1];
    const end = Math.min(day.to, index.until);
    if (to >= end) {
      const next = days().find((d) => d.from === day.to);
      if (!next || to >= index.until) { t = end - 1; frame(); setPlaying(false); return; }
      setDay(next); to = day.from;
    }
    t = to; frame();
  }
  if (window.IntersectionObserver) new IntersectionObserver((e) => { seen = e.at(-1).isIntersecting; if (seen) run(); }).observe($("r3-stage"));
  still.addEventListener?.("change", () => { if (playing) setPlaying(true); });

  // ---- days, and what they hold ----
  function days() {  // from midnight to midnight on this clock, those with something in them
    const out = [];
    for (let d = new Date(index.from * 1000), k = 0; k < 20; k++) {
      const from = new Date(d.getFullYear(), d.getMonth(), d.getDate() + k).getTime() / 1000, to = new Date(d.getFullYear(), d.getMonth(), d.getDate() + k + 1).getTime() / 1000;
      if (from > index.until) break;
      if (radio.hours.some((h) => h[0] * HOUR < to && (h[0] + 1) * HOUR > from)) out.push({from, to});
    }
    return out;
  }
  function setDay(d) {
    day = d;
    $("r3-day-day").value = String(d.from);
    $("r3-day-at").max = String(Math.round((d.to - d.from) / 60) - 1);
    profile();
  }
  // How many were there at each hour, over the slider: heard ones filled, missed ones open.
  function profile() {
    const T = r3.T, span = day.to - day.from, x = (s) => 1000 * Math.max(0, Math.min(1, (s - day.from) / span)), H = 38;
    const list = radio.hours.filter((h) => (h[0] + 1) * HOUR > day.from && h[0] * HOUR < day.to), once = (h, n) => n / Math.max(1, h[3]), most = Math.max(1, ...radio.hours.map((h) => once(h, h[1])));
    const bars = list.map((h) => {
      const a = x(h[0] * HOUR) + 1.5, b = x((h[0] + 1) * HOUR) - 1.5, all = H * once(h, h[1]) / most, heard = H * once(h, h[2]) / most;
      return `<rect x="${a.toFixed(1)}" y="${(H - heard).toFixed(1)}" width="${(b - a).toFixed(1)}" height="${heard.toFixed(1)}" fill="${ink(T)}" opacity=".6"/><rect x="${a.toFixed(1)}" y="${(H - all).toFixed(1)}" width="${(b - a).toFixed(1)}" height="${(all - heard).toFixed(1)}" fill="none" stroke="${T.muted}" vector-effect="non-scaling-stroke"/>`;
    }).join("");
    const off = [...radio.quiet, [index.until, Infinity], [0, index.from]].filter(([a, b]) => b > day.from && a < day.to && Math.min(b, day.to) - Math.max(a, day.from) >= 900).map(([a, b]) => `<span title="nothing recorded" style="position:absolute;left:${x(a) / 10}%;width:${(x(b) - x(a)) / 10}%;top:0;height:38px;background:repeating-linear-gradient(135deg, transparent 0 4px, ${T.line} 4px 5px)"></span>`).join("");
    const [there, heard] = [1, 2].map((i) => list.reduce((s, h) => s + h[i], 0));
    $("r3-day-about").textContent = `Up to ${num(most)} aircraft at once: filled part heard, open part missed${off ? ", hatched: nothing recorded" : ""}`;
    $("r3-day-profile").innerHTML = `${off}<svg viewBox="0 0 1000 ${H}" preserveAspectRatio="none" role="img" aria-label="Aircraft at once by hour on ${esc(dayName(day.from))}: ${num(there)} aircraft minutes, ${num(heard)} of them heard" style="position:absolute;left:0;top:0;width:100%;height:38px">${bars}</svg>`;
    $("r3-day-axis").innerHTML = [0, 6, 12, 18, 24].map((h) => {
      const d = new Date(day.from * 1000), s = new Date(d.getFullYear(), d.getMonth(), d.getDate(), h).getTime() / 1000;
      return `<span style="position:absolute;white-space:nowrap;left:${x(s) / 10}%;transform:translateX(${h === 0 ? "-6px" : h === 24 ? "calc(-100% + 6px)" : "-50%"})">${h}:00</span>`;
    }).join("");
  }
  function lists() {
    const list = days(), today = (d) => index.now >= d.from && index.now < d.to;
    $("r3-day-day").innerHTML = list.slice().reverse().map((d) => `<option value="${d.from}">${esc(dayName(d.from))}${today(d) ? " (today)" : ""}</option>`).join("");
    $("r3-day-radios").hidden = index.radios.length < 2;
    $("r3-day-radio").innerHTML = index.radios.map((r) => `<option value="${esc(r.device)}"${r === radio ? " selected" : ""}>${esc(r.device)}</option>`).join("");
    return list;
  }
  function go(when) {  // to a moment, on its day
    const list = days(), d = list.find((q) => when >= q.from && when < q.to) || list.at(-1);
    t = Math.max(d.from, Math.min(Math.min(d.to, index.until) - 1, when));
    setDay(d); frame();
  }

  // ---- in and out: everything else is put back as it was ----
  const flip = (id, v) => { if ($(id).checked === v) return; $(id).checked = v; $(id).dispatchEvent(new Event("change", {bubbles: true})); };
  async function read() {
    const r = await api("/api/reception/day");
    if (!r.ok) throw new Error(await r3.detail(r));
    return r.json();
  }
  async function enter(when = null) {
    if (!on) {
      before = {live: $("r3-live").checked, miss: $("r3-miss").checked, view: r3.view};
      on = box.checked = true; bar.hidden = false;
      r3.take("day", () => leave());
      flip("r3-live", false); flip("r3-miss", false);
      if (r3.view !== "space") r3.look("space");
      r3.quiet("day", true); r3.hide([], false);
    }
    $("r3-stage").scrollIntoView({block: "nearest"});
    const got = await read();
    if (!on) return;
    index = got; hours = new Map(); built = "";
    const mine = r3.data && r3.data.judged ? r3.data.judged.device : "";
    radio = index.radios.find((r) => r.device === (radio ? radio.device : mine)) || index.radios[0] || null;
    const empty = !radio || !radio.hours.length;
    for (const el of bar.children) el.hidden = empty ? el.id !== "r3-day-note" : el.id === "r3-day-radios" && index.radios.length < 2;
    if (empty) { radio = null; $("r3-day-note").textContent = `Nothing to play yet. The box keeps every minute of the aircraft of the last ${index.days} days from now on, heard and missed.`; return; }
    lists(); go(when ?? radio.start * HOUR);
    setPlaying(!still.matches);
  }
  function leave(live = null) {
    if (!on) return;
    setPlaying(false);
    r3.leave("day");
    on = box.checked = false; bar.hidden = true; shown = []; ways = []; hours = new Map(); built = "";
    r3.quiet("day", false); r3.hide([], false);
    if (before.miss) flip("r3-miss", true);
    if (live === null && before.live) flip("r3-live", true);
    if (live === null && before.view !== r3.view) r3.look(before.view);
  }
  box.addEventListener("change", () => (box.checked ? enter().catch((e) => { leave(); r3.fail(e); }) : leave()));
  $("r3-live").addEventListener("change", () => { if ($("r3-live").checked) leave(true); });
  $("r3-day-play").addEventListener("click", () => {
    if (!playing && t >= Math.min(day.to, index.until) - 60) go(day.from);  // from the start again
    setPlaying(!playing);
  });
  $("r3-day-at").addEventListener("input", () => { t = Math.min(index.until - 1, day.from + 60 * Number($("r3-day-at").value)); frame(); });
  $("r3-day-day").addEventListener("change", () => { const d = days().find((q) => String(q.from) === $("r3-day-day").value); go(d.from + (t - day.from)); });
  $("r3-day-radio").addEventListener("change", () => { radio = index.radios.find((r) => r.device === $("r3-day-radio").value); hours = new Map(); built = ""; lists(); go(t); });
  for (const el of [$("r3-gl"), $("r3-day-at")]) el.addEventListener("keydown", (e) => { if (on && radio && e.key === " ") { e.preventDefault(); $("r3-day-play").click(); } });
  // The panel asked again: the hours that still ran have more in them now.
  r3.on("load", async () => {
    if (!on || !radio || REPLAY) return;
    try {
      const got = await read(), device = radio.device, open = Math.floor(index.until / HOUR) - 1, r = got.radios.find((q) => q.device === device);
      if (!on || !r) return;
      for (const k of [...hours.keys()]) if (Number(k.split("/").pop()) >= open && hours.get(k)) hours.delete(k);
      index = got; radio = r; built = "";
      lists(); setDay(days().find((d) => d.from === day.from) || days().at(-1)); frame();
    } catch { /* the next time */ }
  });
  r3.on("show", () => {
    const d = r3.data, s = r3.site, here = !r3.survey && !!d && !(s && (s.home.lat !== d.home.lat || s.home.lon !== d.home.lon));
    $("r3-day-box").hidden = r3.view === "dome" || !here;
    if (on && !here) leave();
    else if (on) {
      if (r3.view === "dome") setPlaying(false);
      bar.hidden = r3.view === "dome";
      if (radio && day) profile();  // another theme
    }
  });
});
