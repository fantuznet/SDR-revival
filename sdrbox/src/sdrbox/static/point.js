// The Point page (/point): a directional antenna turned by hand, with a phone
// as its instrument panel (docs/pointing.md, pointing.py).
//
//   the meter    how far one channel is over the noise, large, with a tone
//   the rose     where the antenna points: tapped or dragged, typed, or read
//                from the phone's compass
//   Hunt         keep a bearing; two or more from different places cross at
//                the transmitter (the Fox hunt panel's readings)
//   Pattern      the level all around, turned slowly or in steps
//   Satellite    where to point through a pass, live
//
// Every bearing here is from true north. A phone's compass counts from
// magnetic north: the declination of the place is added. Nothing transmits,
// and nothing turns the antenna but the person who holds it.
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const {measure, listen, tone, MAX_AGE_MS} = sdrboxMeter;
  const patch = sdrboxPatch, units = sdrboxUnits;
  const rad = (d) => d * Math.PI / 180, deg = (r) => r * 180 / Math.PI;
  const wrap = (d) => ((d % 360) + 360) % 360;
  const diff = (a, b) => wrap(a - b + 180) - 180;  // how far a is to the right of b
  const SIDES = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];
  const side = (d) => SIDES[Math.round(wrap(d) / 22.5) % 16];
  const whole = (d) => Math.round(wrap(d)) % 360;
  const clock = (t) => new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  const span = (s) => { s = Math.max(0, Math.round(s)); const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
    return h ? `${h} h ${String(m).padStart(2, "0")} min` : `${m}:${String(s % 60).padStart(2, "0")}`; };
  const GRID = 5, BINS = 360 / GRID;  // as pointing.py
  const C = 299792.458;  // km/s
  const ON_AIM = 4;  // degrees: nobody holds an antenna steadier

  function say(id, text, bad) {
    $(id).textContent = text || "";
    $(id).className = "small " + (bad ? "err" : "muted");
  }

  async function api(url, opts = {}) {
    const method = opts.method || "GET", headers = {};
    if (method !== "GET") headers["X-Sdrbox"] = "1";
    let body;
    if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(opts.json); }
    const r = await fetch(url, {method, headers, body});
    if (r.status === 401 && !url.startsWith("/api/login")) { $("login").hidden = false; $("login-token").focus(); throw new Error("login required"); }
    return r;
  }
  // The answer, or an error with the box's own words.
  async function ask(url, opts) {
    const r = await api(url, opts);
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : `the box answered ${r.status}`);
    return d;
  }

  // ---- what this browser remembers ----
  const KEY = "sdrbox.point";
  const kept = (() => { try { return JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch { return {}; } })();
  const prefs = {radio: "", freq: 145.5, width: 12500, span: 40, gain: 30, lastGain: 30, tone: "off", mode: "hunt",
    mount: "top", correction: 0, step: 30, up: "north", hunt: "", ...kept};
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(prefs)); } catch { /* private mode */ } };

  let box = null;  // /api/point: home, declination, sun, sweeps, demo
  let skew = 0;  // ms the box's clock is ahead of the phone's
  const now = () => (Date.now() + skew) / 1000;
  let place = null;  // where the person is, {lat, lon, where}; null: at the box
  const here = () => place || (box?.home ? {...box.home, where: "box"} : null);
  // An address of the box, with the place when it is not the box's own.
  const from = (path, more = {}) => {
    const q = String(new URLSearchParams({...more, ...(place ? {lat: place.lat, lon: place.lon} : {})}));
    return path + (q ? "?" + q : "");
  };

  let bearing = 0, tilt = null;  // degrees; the tilt only from a phone on the antenna
  let mode = prefs.mode;
  let aims = null, aim = null;  // what the box knows to point at; the choice, {label, bearing, freq?}
  let sat = null;  // the chosen pass, from /api/point/pass

  // ---- the meter ----
  let meter = null, cur = null, hist = [], peak = null, beep = null, gone = 0, held = null;
  const fresh = () => !!cur && !!meter?.live && performance.now() - cur.at < MAX_AGE_MS;
  const speed = () => satAt(now())?.away || 0;
  // The frequency to measure: a satellite's is shifted by its speed.
  const tuned = () => prefs.freq * 1e6 * (1 - (mode === "sat" ? speed() / C : 0));

  // The demo's radio hears the same from every side: a made-up Yagi and
  // transmitter shape the level, so that the page can be tried at a desk.
  function madeUp(m) {
    const spot = mode === "sat" ? satAt(now())?.az : box.demo.bearing;
    if (spot === undefined) return m;
    const x = wrap(bearing - spot) / GRID, i = Math.floor(x), p = box.demo.pattern;
    const db = p[i % BINS] + (p[(i + 1) % BINS] - p[i % BINS]) * (x - i);
    const signal = m.noise + 32 + db + Math.random() * 0.6;
    return {noise: m.noise, level: 10 * Math.log10(10 ** (signal / 10) + 10 ** (m.noise / 10))};
  }

  // The scale's lower end: the noise, or higher when the signal would run off
  // the top. So the strongest direction is always near the top of a fine scale.
  const low = () => Math.max(cur.noise, Math.max(...hist.map((h) => h[1])) + 1 - prefs.span);
  const height = (level) => Math.min(1, Math.max(0, (level - low()) / prefs.span));

  function onRow(row, head) {
    let m = measure(head, row, tuned(), prefs.width);
    if (m.noise === null || !Number.isFinite(m.level)) return;
    if (box?.demo && head.source === "simulated") m = madeUp(m);
    const at = performance.now();
    cur = {...m, at, over: m.level - m.noise, hot: m.level > -10 || row.peak_dbfs > -6};
    hist.push([at, m.level]);
    hist = hist.filter((h) => at - h[0] < 20000);
    peak = Math.max(m.level, (peak ?? m.level) - 0.3);  // falls 3 dB a second
    clearTimeout(gone);
    gone = setTimeout(noLevel, MAX_AGE_MS);
    $("m-level").textContent = cur.over < 0.5 ? "0" : `+${cur.over.toFixed(cur.over < 9.95 ? 1 : 0)}`;
    $("m-abs").textContent = `${m.level.toFixed(1)} dB`;
    $("m-bar").style.width = `${(height(m.level) * 100).toFixed(1)}%`;
    $("m-peak").hidden = false;
    $("m-peak").style.left = `calc(${(height(peak) * 100).toFixed(1)}% - 3px)`;
    sing();
    onLevel();
  }

  function sing() {
    if (!beep) return;
    if (prefs.tone === "aim") { const off = offAim(); beep.set(off === null ? 0 : 1 - Math.min(1, off / 60)); }
    else if (cur) beep.set(height(cur.level));
  }

  function noLevel() {
    clearTimeout(gone);
    cur = peak = null; hist = [];
    $("m-level").textContent = "–";
    $("m-abs").textContent = meter ? "waiting…" : "";
    $("m-bar").style.width = "0";
    $("m-peak").hidden = true;
    actions();
  }

  function stop(text, bad) {
    meter?.close();
    meter = null;
    noLevel();
    $("m-go").textContent = "Start"; $("m-go").classList.add("primary");
    if (text !== undefined) say("m-info", text, bad);
    awake();
  }

  function start() {
    if (!prefs.radio) { say("m-info", "No radio is free: stop a station on the Overview page first.", true); $("m-set").open = true; return; }
    if (!(prefs.freq > 0)) { say("m-info", "Type the frequency in MHz.", true); $("m-set").open = true; return; }
    stop();
    const mine = meter = listen({radio: prefs.radio, freq: prefs.freq * 1e6, gain: prefs.gain}, {
      start(head) { noLevel(); say("m-info", head.source === "simulated" ? (box?.demo ? `Simulated: a made-up Yagi, and a transmitter at ${box.demo.bearing}°.` : "Simulated radio.") : ""); },
      row: onRow,
      lost() { noLevel(); say("m-info", "Connection lost. Trying again…", true); },
      over: () => { if (meter === mine) stop(); },
      why(text, bad) { if (!meter) say("m-info", text, bad); radios(); },
    }, api);
    $("m-go").textContent = "Stop"; $("m-go").classList.remove("primary");
    $("m-abs").textContent = "waiting…";
    say("m-info", "Starting the radio…");
    awake();
  }
  // A change of radio, frequency or gain needs the stream anew. Not at every tap.
  let again = 0;
  function restart() { clearTimeout(again); if (meter) again = setTimeout(() => { if (meter) start(); }, 500); }

  async function radios() {
    let r;
    try { r = await api("/api/spectrum/sources"); } catch { return; }
    if (!r.ok) { say("m-info", "The live spectrum is off on this box (--no-spectrum), so there is no meter. Bearings can still be saved.", true); return; }
    const list = (await r.json()).devices;
    patch($("m-radio"), list.map((d) => `<option value="${esc(d.name)}" ${d.ok ? "" : "disabled"}>${esc(d.name)} (${esc(d.driver)})${d.ok ? "" : " · " + esc(d.why)}</option>`).join("") || `<option value="" disabled>no radios</option>`);
    if (!list.some((d) => d.ok && d.name === prefs.radio)) prefs.radio = list.find((d) => d.ok)?.name || "";
    $("m-radio").value = prefs.radio;
    settings();
  }

  function settings() {
    for (const [id, v] of [["m-freq", prefs.freq], ["m-width", prefs.width], ["m-span", prefs.span], ["m-tone", prefs.tone]]) {
      if (document.activeElement !== $(id)) $(id).value = v;
    }
    const auto = prefs.gain === "auto";
    $("g-auto").checked = auto;
    $("g-now").textContent = auto ? "auto" : `${prefs.gain} dB`;
    $("m-what").textContent = `${+prefs.freq.toFixed(4)} MHz · ${prefs.radio || "no radio"} · ${$("m-width").selectedOptions[0]?.textContent || ""}`;
    const busy = !!sweep;  // a sweep is measured with one setting
    for (const id of ["m-radio", "m-freq", "m-width", "g-auto", "g-up", "g-down"]) $(id).disabled = busy;
    if (auto) $("g-up").disabled = $("g-down").disabled = true;
  }

  $("m-go").onclick = () => { if (meter) stop("Stopped."); else start(); };
  $("m-tone").onchange = (e) => { prefs.tone = e.target.value; save(); sound(true); };
  function sound(tapped) {
    beep?.stop();
    beep = null;
    if (prefs.tone !== "off" && tapped) beep = tone(() => prefs.tone === "aim" ? offAim() !== null : fresh());
  }
  // A page may make sound only after a tap: a tone chosen last time starts with the first one.
  document.addEventListener("click", () => { if (prefs.tone !== "off" && !beep) sound(true); });
  $("m-radio").onchange = (e) => { prefs.radio = e.target.value; save(); settings(); restart(); };
  $("m-freq").onchange = (e) => { const f = parseFloat(e.target.value); if (f > 0) { prefs.freq = f; save(); settings(); forgetTrace(); restart(); } };
  $("m-width").onchange = (e) => { prefs.width = +e.target.value; save(); settings(); forgetTrace(); };
  $("m-span").onchange = (e) => { prefs.span = +e.target.value; save(); };
  $("g-auto").onchange = (e) => { prefs.gain = e.target.checked ? "auto" : prefs.lastGain; save(); settings(); forgetTrace(); restart(); };
  const step = (by) => { prefs.gain = prefs.lastGain = Math.min(80, Math.max(0, prefs.gain + by)); save(); settings(); forgetTrace(); restart(); };
  $("g-down").onclick = () => step(-5);
  $("g-up").onclick = () => step(5);

  // The screen stays on while something is measured or the compass runs.
  async function awake() {
    const want = !document.hidden && (!!meter || compass.on);
    if (!want) { held?.release?.().catch(() => {}); held = null; return; }
    if (held || !navigator.wakeLock) return;
    held = true;  // asked for: not twice
    held = await navigator.wakeLock.request("screen").catch(() => null);
    held?.addEventListener("release", () => { held = null; });
  }
  let paused = false;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { if (meter && !beep) { paused = true; stop("Paused while the page was hidden."); } }
    else if (paused) { paused = false; start(); }
    awake();
  });
  window.addEventListener("pagehide", () => { if (meter) stop("Stopped."); });

  // ---- where the antenna points ----
  function point(to, up = null) {
    bearing = wrap(to); tilt = up;
    sing();
    draw();
  }

  // The phone's compass. Its axes: x to the right edge, y to the top edge, z out
  // of the screen. alpha, beta and gamma turn them from the earth's (east,
  // north, up): first about z, then x, then y (W3C Device Orientation).
  const compass = {on: false, seen: 0, offset: null, vector: null, sure: null, wait: 0};
  function heading(a, b, g, mount) {
    const [ca, sa, cb, sb, cg, sg] = [Math.cos(rad(a)), Math.sin(rad(a)), Math.cos(rad(b)), Math.sin(rad(b)), Math.cos(rad(g)), Math.sin(rad(g))];
    return mount === "camera"
      ? [-ca * sg - sa * sb * cg, -sa * sg + ca * sb * cg, -cb * cg]  // out of the back: -z
      : [-sa * cb, ca * cb, sb];  // the top edge: y
  }
  function turned(e) {
    if (!compass.on || e.alpha === null || e.beta === null || e.gamma === null) return;
    let a = e.alpha;
    if (typeof e.webkitCompassHeading === "number") {
      // An iPhone: alpha counts from anywhere, and a separate heading says where
      // the top edge points. Read it while the phone lies flat, and keep the difference.
      compass.sure = e.webkitCompassAccuracy;
      if (Math.abs(e.beta) < 40 && Math.abs(e.gamma) < 40 && compass.sure >= 0) compass.offset = wrap(-e.webkitCompassHeading - a);
      if (compass.offset === null) { compass.seen = performance.now(); say("c-info", "Hold the phone flat for a moment."); return; }
      a += compass.offset;
    } else if (!e.absolute) return;  // counts from wherever it started: no compass
    const v = heading(a, e.beta, e.gamma, prefs.mount), before = compass.vector;
    // Steadier than one reading, and still quick: about a fifth of a second.
    const at = performance.now(), k = before ? 1 - Math.exp(-(at - compass.seen) / 200) : 1;
    compass.vector = before ? before.map((x, i) => x + (v[i] - x) * k) : v;
    compass.seen = at;
    const [x, y, z] = compass.vector;
    if (Math.hypot(x, y) < 0.05) return;  // straight up or down: no direction
    point(deg(Math.atan2(x, y)) + (box?.declination || 0) + prefs.correction, deg(Math.atan2(z, Math.hypot(x, y))));
    compassSays();
  }
  function compassSays() {
    const d = box?.declination, parts = [];
    if (compass.sure !== null && (compass.sure < 0 || compass.sure > 20)) parts.push("The compass is unsure: move the phone in a figure of eight, away from metal.");
    parts.push(d === null || d === undefined ? `${here() ? "The box cannot work out the declination without sdrdsp" : "Your position is not known"}, so this is magnetic north.` : `Declination ${d > 0 ? "+" : ""}${d}° added.`);
    if (prefs.correction) parts.push(`Corrected by ${prefs.correction > 0 ? "+" : ""}${prefs.correction}°.`);
    else parts.push("Metal near the phone pulls it: check it against a known direction.");
    say("c-info", parts.join(" "));
    $("c-reset").hidden = !prefs.correction;
  }
  function compassStop(text, bad) {
    compass.on = false; compass.vector = null; clearTimeout(compass.wait);
    window.removeEventListener("deviceorientationabsolute", turned);
    window.removeEventListener("deviceorientation", turned);
    tilt = null;
    $("c-go").textContent = "Use this phone's compass"; $("c-go").setAttribute("aria-pressed", "false");
    $("c-more").hidden = true;
    say("c-info", text, bad);
    awake(); draw(); actions();
  }
  async function compassGo() {
    if (compass.on) { compassStop(""); return; }
    if (!window.isSecureContext) { say("c-info", "The compass needs the box's https address (normally port 8080), with its certificate accepted. Bearings can still be tapped or typed.", true); return; }
    if (!window.DeviceOrientationEvent) { say("c-info", "This browser has no compass. Tap the rose or type the direction.", true); return; }
    try {
      // iPhones and Chrome (since 151) ask, and only after a tap. true: the magnetometer
      // too, without which Chrome sends no deviceorientationabsolute.
      const may = await DeviceOrientationEvent.requestPermission?.(true);
      if (may && may !== "granted") throw new Error();
    } catch { say("c-info", "The compass was not allowed. Allow motion and orientation for this site, then try again.", true); return; }
    Object.assign(compass, {on: true, seen: 0, offset: null, vector: null, sure: null});
    window.addEventListener("deviceorientationabsolute", turned);
    window.addEventListener("deviceorientation", turned);
    $("c-go").textContent = "Compass on: stop it"; $("c-go").setAttribute("aria-pressed", "true");
    $("c-more").hidden = false;
    say("c-info", "Waiting for the compass…");
    compass.wait = setTimeout(() => { if (!compass.seen) compassStop("This device sends no compass readings. Tap the rose or type the direction.", true); }, 3000);
    awake(); actions();
  }
  $("c-go").onclick = compassGo;
  $("c-mount").onchange = (e) => { prefs.mount = e.target.value; compass.vector = null; save(); };
  $("c-set").onclick = () => {
    const to = target();
    if (!to || !compass.on) return;
    prefs.correction = Math.round(diff(prefs.correction + diff(to.bearing, bearing), 0) * 10) / 10;
    save(); point(to.bearing, tilt); compassSays();
  };
  $("c-reset").onclick = () => { prefs.correction = 0; save(); compassSays(); };

  // ---- the rose ----
  const R = 100;
  const turn = () => prefs.up === "antenna" ? bearing : 0;
  const at = (b, r) => { const a = rad(b - turn()); return [Math.sin(a) * r, -Math.cos(a) * r]; };
  const xy = (b, r) => at(b, r).map((v) => v.toFixed(1)).join(" ");
  const sky = (el) => R * (90 - Math.max(0, el)) / 90;  // the zenith is the middle
  const FLOOR = 30;  // dB from the rim to the middle
  const depth = (db) => R * Math.max(0, 1 + db / FLOOR);

  // The level of every direction pointed to in the last minute.
  let trace = [];
  const forgetTrace = () => { trace = []; };
  function remember() {
    const i = Math.round(bearing / GRID) % BINS, t = now(), old = trace[i];
    const db = old && t - old.t < 1 ? old.db + (cur.level - old.db) * 0.3 : cur.level;
    trace[i] = {db, t, noise: cur.noise};
  }
  const recent = () => { const t = now(); return trace.map((v, i) => v && t - v.t < 60 ? {...v, i} : null).filter(Boolean); };
  // The middle of the loud ones, once the antenna was swung over at least 30
  // degrees and past the signal on both sides.
  function loudest() {
    const seen = recent();
    if (seen.length < 7) return null;
    const best = seen.reduce((a, b) => b.db > a.db ? b : a), top = best.i * GRID;
    if (best.db - best.noise < 3) return null;
    const near = seen.map((v) => ({off: diff(v.i * GRID, top), db: v.db})).filter((v) => Math.abs(v.off) <= 90);
    const quiet = near.filter((v) => v.db < best.db - 3).map((v) => v.off);
    const left = Math.max(...quiet.filter((x) => x < 0)), right = Math.min(...quiet.filter((x) => x > 0));
    return Number.isFinite(left) && Number.isFinite(right) ? whole(top + (left + right) / 2) : null;
  }

  // A pattern as an outline: gaps in the measured part stay open.
  function outline(curve, cls) {
    let d = "", pen = false;
    for (let k = 0; k <= BINS; k++) {
      const v = curve[k % BINS];
      if (v === null || v === undefined) { pen = false; continue; }
      d += `${pen ? "L" : "M"}${xy(k % BINS * GRID, depth(v))}`;
      pen = true;
    }
    const whole = curve.every((v) => v !== null && v !== undefined);
    return cls === "two"
      ? `<path d="${d}" fill="none" style="stroke:var(--warn)" stroke-width="1.8" stroke-dasharray="4 3"/>`
      : `<path d="${d}" style="stroke:var(--accent);fill:var(--accent)" fill-opacity="${whole ? 0.18 : 0}" stroke-width="2" stroke-linejoin="round"/>`;
  }

  function rose() {
    let out = `<circle r="${R}" class="grid" style="fill:var(--bg)" stroke-width="1.5"/>`;
    const rings = mode === "sat" ? [[60, sky(60), "60°"], [30, sky(30), "30°"]] : [[-10, depth(-10), "−10 dB"], [-20, depth(-20), "−20 dB"]];
    for (const [, r] of rings) out += `<circle r="${r.toFixed(1)}" class="grid"/>`;
    for (let b = 0; b < 360; b += 10) out += `<path class="grid" d="M${xy(b, R)}L${xy(b, b % 30 ? R - 4 : R - 8)}"/>`;
    for (let b = 0; b < 360; b += 30) {
      const [x, y] = at(b, R + 9);
      out += `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}"${b % 90 ? "" : ' class="side"'}>${b % 90 ? b : SIDES[b / 22.5]}</text>`;
    }
    // Rings are named beside the needle's usual places.
    if (!(mode === "hunt" && !recent().length)) for (const [, r, name] of rings) { const [x, y] = at(turn() + 65, r); out += `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}" font-size="8">${name}</text>`; }
    return out;
  }

  function drawn() {
    let out = rose();
    const to = target();
    if (mode === "sat") {
      out += skyline();
      if (sat?.track.length) {
        const up = sat.track.filter((p) => p[2] >= 0);
        out += `<path d="${up.map((p, i) => (i ? "L" : "M") + xy(p[1], sky(p[2]))).join("")}" fill="none" style="stroke:var(--accent)" stroke-width="2.5" stroke-linejoin="round"/>`;
        if (up.length && !sat.slow) for (const [p, name] of [[up[0], "rises"], [up.at(-1), "sets"]]) {
          const [x, y] = at(p[1], sky(p[2]) - 12);
          out += `<circle cx="${at(p[1], sky(p[2]))[0].toFixed(1)}" cy="${at(p[1], sky(p[2]))[1].toFixed(1)}" r="3" style="fill:var(--accent)"/><text x="${x.toFixed(1)}" y="${y.toFixed(1)}">${name}</text>`;
        }
        const s = satAt(now());
        if (s) { const [x, y] = at(s.az, sky(s.el)); out += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="7" style="fill:var(--accent);stroke:var(--card)" stroke-width="2"><title>${esc(sat.name)}</title></circle>`; }
      }
    } else if (mode === "sweep") {
      if (compared) out += outline(compared.result.curve, "two");
      if (sweep) out += outline(live(), "one");
      else if (shown?.result.curve) {
        out += outline(shown.result.curve, "one");
        if (shown.result.ok) out += `<path d="M0 0L${xy(shown.result.bearing, R)}" style="stroke:var(--accent)" stroke-width="1.5" stroke-dasharray="2 3"/>`;
      }
    } else {
      const seen = recent();
      const top = Math.max(...seen.map((v) => v.db));
      for (const v of seen) out += `<path d="M0 0L${xy(v.i * GRID - 2.2, depth(v.db - top))}L${xy(v.i * GRID + 2.2, depth(v.db - top))}Z" style="fill:var(--accent)" fill-opacity="${(0.5 - 0.35 * (now() - v.t) / 60).toFixed(2)}"/>`;
    }
    if (to) { const [x, y] = at(to.bearing, R - 1); out += `<g transform="translate(${x.toFixed(1)} ${y.toFixed(1)}) rotate(${(to.bearing - turn()).toFixed(1)})"><path d="M0 2L-7 -12L7 -12Z" style="fill:var(--ok);stroke:var(--card)" stroke-width="1.5"><title>${esc(to.label)}</title></path></g>`; }
    if (mode === "sat" && tilt !== null) {
      const [x, y] = at(bearing, sky(tilt));
      out += `<path d="M0 0L${x.toFixed(1)} ${y.toFixed(1)}" class="needle" stroke-opacity=".35"/><circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="10" fill="none" class="needle"/>`;
    } else out += `<path d="M0 0L${xy(bearing, R - 12)}" class="needle"/><path d="M${xy(bearing, R - 3)}L${xy(bearing - 4, R - 15)}L${xy(bearing + 4, R - 15)}Z" style="fill:var(--text)"/><circle r="4" style="fill:var(--text)"/>`;
    return out;
  }

  // The terrain from the box's antenna (3D reception map): below it the sky is hidden.
  const ridge = (az) => (here()?.where === "box" && aims?.skyline ? aims.skyline[whole(az)]?.[0] ?? null : null);
  function skyline() {
    if (here()?.where !== "box" || !aims?.skyline) return "";
    let edge = "", rim = "";
    for (let b = 0; b <= 360; b += 3) { edge += `${b ? "L" : "M"}${xy(b, sky(ridge(b) ?? 0))}`; rim = `L${xy(b, R)}` + rim; }
    return `<path d="${edge}${rim}Z" style="fill:var(--muted)" fill-opacity=".3"><title>Hidden by the terrain</title></path>`;
  }

  let queued = false;
  function draw() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; render(); });
  }
  function render() {
    $("dial").innerHTML = drawn();
    const b = whole(bearing), to = target();
    $("d-bearing").textContent = `${b}°${tilt !== null && mode === "sat" ? ` ↑${Math.round(tilt)}°` : ""}`;
    $("d-side").textContent = side(bearing);
    $("dial").setAttribute("aria-valuenow", b);
    $("dial").setAttribute("aria-valuetext", `${b} degrees, ${side(bearing)}`);
    if (document.activeElement !== $("d-typed")) $("d-typed").value = b;
    let text = "", sub = "";
    if (to) {
      const off = diff(to.bearing, bearing), up = tilt !== null && to.el !== undefined ? to.el - tilt : null;
      const ways = [];
      if (Math.abs(off) > ON_AIM) ways.push(`${off > 0 ? "right" : "left"} ${Math.round(Math.abs(off))}°`);
      if (up !== null && Math.abs(up) > ON_AIM) ways.push(`${up > 0 ? "up" : "down"} ${Math.round(Math.abs(up))}°`);
      text = ways.length ? `Turn ${ways.join(", ")}` : "On the aim";
      sub = to.label;
    }
    patch($("d-turn"), text ? `<span class="${text === "On the aim" ? "ok-text" : ""}">${text}</span><div class="small">${esc(sub)}</div>` : "");
    $("c-set").hidden = !to;
    if (to) $("c-set").textContent = `It points at ${Math.round(to.bearing)}° now: correct the compass`;
    $("d-up").textContent = prefs.up === "north" ? "North up" : "Antenna up";
    actions();
  }
  $("d-up").onclick = () => { prefs.up = prefs.up === "north" ? "antenna" : "north"; save(); draw(); };

  // By hand: tap or drag the needle, the buttons, the keys, or a number.
  function byHand(to) {
    if (compass.on) { say("c-info", "The compass turns the needle. Stop it to set the direction by hand.", true); return; }
    point(to);
  }
  let grabbed = null;
  const under = (e) => { const r = $("dial").getBoundingClientRect(), x = e.clientX - r.left - r.width / 2, y = e.clientY - r.top - r.height / 2;
    return Math.hypot(x, y) < 12 ? null : deg(Math.atan2(x, -y)); };
  $("dial").addEventListener("pointerdown", (e) => {
    const a = under(e);
    if (a === null || compass.on) { if (compass.on) byHand(0); return; }
    e.preventDefault();
    $("dial").setPointerCapture(e.pointerId);
    grabbed = {a, from: bearing, moved: false};
    if (prefs.up === "north") byHand(Math.round(a));
  });
  $("dial").addEventListener("pointermove", (e) => {
    const a = grabbed && under(e);
    if (a === null || !grabbed) return;
    // With the antenna up the rose turns under the finger, else the needle follows it.
    if (Math.abs(diff(a, grabbed.a)) > 3) grabbed.moved = true;
    byHand(Math.round(prefs.up === "north" ? a : grabbed.from - diff(a, grabbed.a)));
  });
  $("dial").addEventListener("pointerup", (e) => {
    if (grabbed && !grabbed.moved && prefs.up === "antenna") byHand(Math.round(grabbed.from + (under(e) ?? 0)));
    grabbed = null;
  });
  $("dial").addEventListener("pointercancel", () => { grabbed = null; });
  $("dial").addEventListener("keydown", (e) => {
    const by = {ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageDown: -10, PageUp: 10}[e.key];
    if (by === undefined && e.key !== "Home") return;
    e.preventDefault();
    byHand(e.key === "Home" ? 0 : Math.round(bearing) + by);
  });
  $("nudge").addEventListener("click", (e) => { const by = e.target.dataset.nudge; if (by) byHand(Math.round(bearing) + +by); });
  $("d-typed").addEventListener("change", (e) => { const v = parseFloat(e.target.value); if (Number.isFinite(v)) byHand(v); });
  $("d-typed").addEventListener("keydown", (e) => { if (e.key === "Enter") e.target.blur(); });

  // ---- what to point at ----
  let fox = null;  // the hunt's answer: readings, estimate
  function target() {
    if (mode === "sat") {
      if (!sat?.track.length) return null;
      const s = satAt(now());
      return s ? {label: sat.name, bearing: s.az, el: s.el} : {label: `${sat.name} rises here`, bearing: sat.track[0][1], el: 0};
    }
    return aim;
  }
  // Degrees between the antenna and the aim, or null without one.
  function offAim() {
    const to = target();
    if (!to) return null;
    const flat = Math.abs(diff(to.bearing, bearing));
    return tilt !== null && to.el !== undefined ? Math.hypot(flat * Math.cos(rad(to.el)), to.el - tilt) : flat;
  }
  const toward = (lat, lon) => { const me = here(); return me ? sdrboxPlace.between([me.lat, me.lon], [lat, lon]) : null; };

  function choices() {
    const out = [["", "Nothing"]];
    if (fox?.estimate?.ok && here()) out.push(["fox", `The crossing of hunt “${fox.hunt}”`]);
    if (box?.sun && box.sun.el > 0) out.push(["sun", "The sun, to check the compass"]);
    if (aims?.weak && here()?.where === "box") out.push(["weak", "The weak side of the 3D reception map"]);
    out.push(["typed", "A direction or a place…"]);
    let html = out.map(([k, t]) => `<option value="${k}">${esc(t)}</option>`).join("");
    if (aims?.stations.length && here()?.where === "box") html += `<optgroup label="Known stations, seen from the box">${aims.stations.map((s, i) =>
      `<option value="s${i}">${esc(s.name)} · ${(s.freq / 1e6).toFixed(4)} MHz · ${units.dist(s.km, 0)} ${side(s.bearing)}</option>`).join("")}</optgroup>`;
    const was = $("a-what").value;
    patch($("a-what"), html);
    if ([...$("a-what").options].some((o) => o.value === was)) $("a-what").value = was;
    aimed();
  }

  function aimed() {
    const what = $("a-what").value;
    $("a-typed-row").hidden = what !== "typed";
    let info = "";
    aim = null;
    if (what === "sun" && box?.sun) { aim = {label: "Sun", bearing: box.sun.az, el: box.sun.el}; info = `The sun is at ${box.sun.az}°, ${box.sun.el}° high. Its shadow falls the other way.`; }
    else if (what === "weak" && aims?.weak) { aim = {label: "Weak side", bearing: aims.weak.heading}; info = `An antenna with a beam of ${aims.weak.beam}° would gain about ${units.area(aims.weak.km2)} here.`; }
    else if (what === "fox" && fox?.estimate?.ok) { const [km, b] = toward(fox.estimate.lat, fox.estimate.lon) || []; if (b !== undefined) { aim = {label: "Crossing", bearing: b}; info = `${units.near(km * 1000)} away.`; } }
    else if (what[0] === "s" && aims?.stations[+what.slice(1)]) { const s = aims.stations[+what.slice(1)]; aim = {label: s.name, bearing: s.bearing, freq: s.freq}; info = `${units.dist(s.km, 1)} away at ${Math.round(s.bearing)}°.`; }
    else if (what === "typed") {
      const text = $("a-typed").value.trim(), n = /^-?\d+(\.\d+)?\s*°?$/.test(text) ? parseFloat(text) : NaN;
      const spot = Number.isFinite(n) || !text ? null : sdrboxPlace.parse(text), way = spot && toward(...spot);
      if (Number.isFinite(n)) aim = {label: `${whole(n)}°`, bearing: wrap(n)};
      else if (way) { aim = {label: "Place", bearing: way[1]}; info = `${units.near(way[0] * 1000)} away at ${Math.round(way[1])}°.`; }
      else if (spot) info = "Your own position is needed for this: set it below.";
      else if (text) info = "Not a direction or a place. Try 214, JN36, or 46.5, 7.0.";
    }
    say("a-info", info);
    $("a-tune").hidden = !aim?.freq || Math.abs(aim.freq - prefs.freq * 1e6) < 1;
    if (aim?.freq) $("a-tune").textContent = `Listen to ${(aim.freq / 1e6).toFixed(4)}`;
    draw();
  }
  $("a-what").onchange = () => { aimed(); if ($("a-what").value === "typed") $("a-typed").focus(); };
  $("a-typed").oninput = aimed;
  $("a-tune").onclick = () => { prefs.freq = aim.freq / 1e6; save(); settings(); forgetTrace(); restart(); aimed(); };

  // ---- the large button, and what each new level feeds ----
  function actions() {
    let label, off = false, why = "";
    if (mode === "hunt") {
      const at = here();
      label = `Save ${whole(bearing)}° as a bearing`;
      if (!at) { off = true; why = "Say where you are first (below): a bearing starts at a place."; }
      else if (!fresh()) why = "Without the meter only the direction is saved.";
      const loud = loudest();
      $("h-loud").hidden = loud === null || !at;
      if (loud !== null) patch($("h-loud"), `<span class="grow small">Strongest in the last minute at <b>${loud}°</b> ${side(loud)}</span><button data-loud="${loud}">Save ${loud}°</button>`);
    } else if (mode === "sweep") {
      if (!sweep) label = compass.on ? "Start, then turn slowly around" : "Start at " + whole(bearing) + "°";
      else if (sweep.by === "compass") { label = `Turning: ${sweep.seen.size * GRID}° of 360°`; off = true; }
      else if (sweep.left) { label = `Measuring at ${whole(bearing)}°…`; off = true; }
      else label = `Measure at ${whole(bearing)}°`;
      if (sweep && !fresh()) why = "Waiting for the meter…";
      else if (sweep?.by === "hand" && !sweep.left) why = `Turn the antenna to ${whole(bearing)}°, hold it, then tap. ${sweep.spots} of ${sweep.of} done.`;
      else if (sweep) why = "About a minute for the whole circle. Go on past the start.";
      $("s-done").hidden = !sweep || sweep.spots < 3 || !!sweep.left;
      $("s-cancel").hidden = !sweep;
    }
    $("act").hidden = mode === "sat";
    if (label && $("act").textContent !== label) $("act").textContent = label;
    $("act").disabled = off;
    if ($("act-why").textContent !== why) say("act-why", why);
  }
  $("act").onclick = () => {
    if (mode === "hunt") saveBearing(bearing, +$("h-sure").value);
    else if (mode === "sweep") { if (!sweep) sweepStart(); else if (sweep.by === "hand") { sweep.left = ROWS; actions(); } }
  };

  function onLevel() {
    if (mode === "hunt") remember();
    if (sweep) sweepRow();
    if (cur.hot) say("m-info", "Too strong for the radio: less gain, or an attenuator.", true);
    else if ($("m-info").textContent.startsWith("Too strong")) say("m-info", "");
    if (mode === "sat") draw(); else if (mode === "hunt") draw(); else actions();
  }

  // ---- hunt ----
  const huntName = () => $("h-name").value.trim() || "fox";
  async function loadHunt(name) {
    try { fox = await ask("/api/fox" + (name ? "?hunt=" + encodeURIComponent(name) : "")); } catch (e) { say("h-info", e.message, true); return; }
    if (!name) $("h-name").value = fox.hunt;  // none chosen here yet: the newest one
    hunt();
  }
  function hunt() {
    patch($("h-names"), fox.hunts.map((h) => `<option value="${esc(h.name)}">`).join(""));
    const rows = fox.readings.map((r, i) => ({...r, i})).filter((r) => r.bearing !== undefined);
    const e = fox.estimate, way = e?.ok ? toward(e.lat, e.lon) : null;
    let html = "";
    if (e?.ok) {
      const area = e.ellipse ? `, 95\u00a0% sure within ${units.near(e.ellipse.a_m)} by ${units.near(e.ellipse.b_m)} of it` : "";
      html = `<div class="note">${e.lines} bearings cross ${way ? `<b>${units.near(way[0] * 1000)} from you at ${Math.round(way[1])}°</b> ${side(way[1])}` : `at ${e.lat.toFixed(5)}, ${e.lon.toFixed(5)}`}${area}.${e.why ? `<div class="warn-text">${esc(e.why)}</div>` : ""}</div>`;
    } else if (e) html = `<div class="note warn">${esc(e.why)}</div>`;
    else if (rows.length) html = `<div class="muted small" style="margin-top:8px">One more bearing, from another place, gives a crossing.</div>`;
    patch($("h-found"), html);
    patch($("h-list"), rows.slice(-8).reverse().map((r) => `<li><span><b>${Math.round(r.bearing)}°</b> ${side(r.bearing)}${r.accuracy ? ` ± ${Math.round(r.accuracy)}°` : ""}
      <span class="small muted">${sdrboxWhen(r.time)}${r.level !== undefined && r.floor !== undefined ? ` · +${(r.level - r.floor).toFixed(0)} dB` : ""}${r.lat === undefined ? " · no place" : ""}${r.note ? ` · ${esc(r.note)}` : ""}</span></span>
      <button class="small" data-forget="${r.i}" aria-label="Forget the bearing ${Math.round(r.bearing)}°">×</button></li>`).join(""));
    const q = encodeURIComponent(fox.hunt);
    $("h-links").innerHTML = rows.some((r) => r.lat !== undefined) ? `<a href="/map?hunt=${q}">On the map</a> · <a href="/track#p-foxhunt">All readings</a>` : `<a href="/track#p-foxhunt">Fox hunt panel</a>`;
    choices();
  }
  async function saveBearing(b, sure, extra = {}) {
    const me = here();
    if (!me) return;
    const body = {hunt: huntName(), freq: Math.round(prefs.freq * 1e6), bearing: +wrap(b).toFixed(1), accuracy: sure,
      lat: me.lat, lon: me.lon, where: me.where, radio: prefs.radio || undefined, ...extra};
    if (fresh() && !extra.level) Object.assign(body, {level: +cur.level.toFixed(1), floor: +cur.noise.toFixed(1), peak: +peak.toFixed(1), bandwidth_hz: prefs.width});
    try { fox = await ask("/api/fox/reading", {method: "POST", json: body}); } catch (e) { say("h-info", e.message, true); return; }
    prefs.hunt = fox.hunt; save();
    say("h-info", `Saved ${Math.round(body.bearing)}° in hunt “${fox.hunt}”, from ${me.where === "box" ? "the box" : "your position"}.`);
    navigator.vibrate?.(40);
    hunt();
  }
  $("h-loud").onclick = (e) => { const b = e.target.dataset.loud; if (b) saveBearing(+b, +$("h-sure").value); };
  $("h-name").onchange = () => { prefs.hunt = huntName(); save(); loadHunt(huntName()); };
  $("h-list").onclick = async (e) => {
    const i = e.target.dataset.forget;
    if (i === undefined) return;
    try { fox = await ask("/api/fox/forget", {method: "POST", json: {hunt: fox.hunt, index: +i}}); hunt(); } catch (err) { say("h-info", err.message, true); }
  };

  // ---- pattern ----
  const ROWS = 15;  // levels averaged at each stop of a sweep in steps: 1.5 s
  const MAX_SAMPLES = 6000;  // as pointing.py
  let sweep = null, shown = null, compared = null;
  function sweepStart() {
    sweep = {by: compass.on ? "compass" : "hand", samples: [], bins: [], seen: new Set(), t0: now(), spots: 0, left: 0, from: Math.round(bearing), of: 360 / prefs.step + 1};
    shown = null;
    patch($("s-result"), "");
    if (!meter) start();
    if (sweep.by === "hand") { point(sweep.from); sweep.left = ROWS; }
    settings(); panes(); draw();
  }
  function sweepRow() {
    if (sweep.by === "hand" && !sweep.left) return;
    const i = Math.round(bearing / GRID) % BINS;
    sweep.samples.push([+bearing.toFixed(1), +cur.level.toFixed(1), +cur.noise.toFixed(1), +(now() - sweep.t0).toFixed(2)]);
    (sweep.bins[i] ||= []).push(cur.level);
    sweep.seen.add(i);
    if (sweep.by === "hand") {
      if (--sweep.left === 0) {
        sweep.spots++;
        navigator.vibrate?.(40);
        // The last stop is the first one again: it shows whether the signal held.
        if (sweep.spots >= sweep.of) { sweepDone(); return; }
        point(sweep.from + sweep.spots * prefs.step);
      }
    } else {
      sweep.spots = sweep.seen.size;
      // The whole circle, and 15 degrees more to compare.
      if (sweep.seen.size === BINS && !sweep.full) sweep.full = {b: bearing, t: now()};
      if ((sweep.full && (Math.abs(diff(bearing, sweep.full.b)) > 15 || now() - sweep.full.t > 5)) || sweep.samples.length >= MAX_SAMPLES) { sweepDone(); return; }
    }
    draw();
  }
  // The pattern so far, relative to its strongest direction.
  function live() {
    const db = Array.from({length: BINS}, (_, i) => sweep.bins[i]?.length ? sweep.bins[i].reduce((a, b) => a + b, 0) / sweep.bins[i].length : null);
    const top = Math.max(...db.filter((v) => v !== null));
    const known = db.map((v, i) => i).filter((i) => db[i] !== null);
    const out = db.map((v) => v === null ? null : v - top);
    known.forEach((i, k) => {  // straight lines between two stops
      const gap = known.length > 1 ? wrap((known[(k + 1) % known.length] - i) * GRID) / GRID : 0, end = out[(i + gap) % BINS];
      if (gap * GRID <= 60) for (let j = 1; j < gap; j++) out[(i + j) % BINS] = out[i] + (end - out[i]) * j / gap;
    });
    return out;
  }
  async function sweepDone() {
    const me = here(), s = sweep;
    const body = {samples: s.samples, freq: Math.round(prefs.freq * 1e6), bandwidth_hz: prefs.width, gain: prefs.gain, by: s.by,
      radio: prefs.radio, name: $("s-name").value.trim() || undefined, ...(me ? {lat: me.lat, lon: me.lon} : {})};
    sweep = null;
    settings(); panes();
    try { shown = await ask("/api/point/sweep", {method: "POST", json: body}); } catch (e) { say("act-why", e.message, true); draw(); return; }
    if (shown.result.ok && s.by === "hand") point(shown.result.bearing);
    result();
    const {samples: _, ...row} = shown;
    box.sweeps.unshift(row);
    saved();
    draw();
  }
  $("s-done").onclick = sweepDone;
  $("s-cancel").onclick = () => { sweep = null; settings(); panes(); draw(); };
  $("s-step").onchange = (e) => { prefs.step = +e.target.value; save(); };

  const known = (v, unit) => (v === undefined || v === null ? "–" : `${v}${unit}`);
  function result() {
    if (!shown) { patch($("s-result"), ""); return; }
    const r = shown.result, two = compared?.result;
    const cell = (name, a, b) => `<div><span>${name}</span><b>${a}</b>${two ? `<span>${b}</span>` : ""}</div>`;
    const beam = (x) => known(x?.beam, "°"), back = (x) => x?.front_back_db === undefined ? "–" : `${x.front_back_least ? "≥ " : ""}${x.front_back_db} dB`;
    let html = `<h2>${esc(shown.name || "This sweep")} <span class="sub">${(shown.freq / 1e6).toFixed(4)} MHz · ${esc(shown.radio || "")} · ${shown.gain === "auto" ? "automatic gain" : shown.gain === undefined ? "" : shown.gain + " dB gain"} · ${sdrboxWhen(shown.time)}</span></h2>`;
    if (!r.ok) html += `<div class="note warn">${esc(r.why)}</div>`;
    if (two) html += `<div class="small"><span class="key"></span>${esc(shown.name || "this sweep")} &nbsp; <span class="key two"></span>${esc(compared.name || sdrboxWhen(compared.time))}</div>`;
    if (r.ok) html += `<div class="stats">${cell("Signal from", `${Math.round(r.bearing)}° <small>${side(r.bearing)}</small>`, two?.ok ? `${Math.round(two.bearing)}°` : "–")}${cell("Sure to about", `± ${Math.round(r.accuracy)}°`, two?.ok ? `± ${Math.round(two.accuracy)}°` : "–")}
      ${cell("Beam, 3 dB down", beam(r), beam(two))}${cell("Front to back", back(r), back(two))}${cell("Over the noise", known(r.snr_db, " dB"), known(two?.snr_db, " dB"))}</div>`;
    if (two) {
      const same = ["freq", "radio", "gain", "bandwidth_hz"].every((k) => shown[k] === compared[k]) && shown.gain !== "auto", d = r.peak_db - two.peak_db;
      html += `<div class="small">${same ? `Its strongest direction is ${Math.abs(d).toFixed(1)} dB ${d < 0 ? "weaker" : "stronger"} than the other's, with the same radio, gain and frequency.` : "Measured with another radio, gain, width or frequency, so only the shapes compare."}</div>`;
    }
    html += (r.lobes || []).filter((x) => x.db > -10).map((x) => `<div class="small muted">Also from ${x.bearing}° ${side(x.bearing)}, ${Math.abs(x.db)} dB weaker.</div>`).join("");
    html += (r.notes || []).map((n) => `<div class="note warn">${esc(n)}</div>`).join("");
    html += `<div class="row" style="margin-top:8px">${r.ok ? `<button data-do="bearing" class="primary">Save ${Math.round(r.bearing)}° as a bearing</button>` : ""}<a class="small" href="/api/point/sweep/${esc(shown.id)}.csv" download>CSV</a></div>`;
    if (r.curve) html += `<details class="small" style="margin-top:8px"><summary>The levels as a table</summary><table><tr><th>Direction</th><th>dB below the strongest</th></tr>${r.curve.map((v, i) => [v, i]).filter(([, i]) => i % 2 === 0).map(([v, i]) => `<tr><td>${i * GRID}° ${side(i * GRID)}</td><td>${v === null ? "not measured" : Math.abs(v)}</td></tr>`).join("")}</table></details>`;
    patch($("s-result"), html);
  }
  $("s-result").onclick = (e) => {
    if (e.target.dataset.do !== "bearing") return;
    const r = shown.result, me = shown.lat === undefined ? here() : {lat: shown.lat, lon: shown.lon, where: here()?.where === "box" && !place ? "box" : "typed"};
    if (!me) { say("act-why", "Say where you are first (below): a bearing starts at a place.", true); return; }
    setMode("hunt");
    saveBearing(r.bearing, r.accuracy, {lat: me.lat, lon: me.lon, where: me.where, freq: shown.freq, level: r.peak_db, floor: r.noise_db ?? undefined, bandwidth_hz: shown.bandwidth_hz, note: "from a sweep"});
  };
  function saved() {
    const rows = box.sweeps;
    patch($("s-list"), rows.length ? rows.map((s) => `<li class="${shown?.id === s.id ? "sel" : ""}"><span><button class="link" data-show="${esc(s.id)}">${esc(s.name || "Sweep")}</button>
      <span class="small muted">${sdrboxWhen(s.time)} · ${(s.freq / 1e6).toFixed(4)} MHz · ${s.result.ok ? `${Math.round(s.result.bearing)}° ± ${Math.round(s.result.accuracy)}°` : "no bearing"}</span></span>
      ${shown && shown.id !== s.id && s.result.curve ? `<button class="small" data-with="${esc(s.id)}" aria-pressed="${compared?.id === s.id}">${compared?.id === s.id ? "Compared" : "Compare"}</button>` : ""}
      <button class="small" data-drop="${esc(s.id)}" aria-label="Delete this sweep">×</button></li>`).join("") : `<li><span class="empty">None yet.</span></li>`);
  }
  $("s-list").onclick = async (e) => {
    const {show, with: other, drop} = e.target.dataset, find = (id) => box.sweeps.find((s) => s.id === id);
    if (show) { shown = find(show); if (compared?.id === show) compared = null; }
    else if (other) compared = compared?.id === other ? null : find(other);
    else if (drop) {
      if (!e.target.dataset.sure) { e.target.dataset.sure = "1"; e.target.textContent = "Delete?"; return; }
      try { await ask(`/api/point/sweep/${drop}`, {method: "DELETE"}); } catch (err) { say("act-why", err.message, true); return; }
      box.sweeps = box.sweeps.filter((s) => s.id !== drop);
      if (shown?.id === drop) shown = null;
      if (compared?.id === drop) compared = null;
    } else return;
    result(); saved(); draw();
  };

  // ---- satellite ----
  let passes = null, passAt = 0;
  // Where the chosen satellite is at a time, between two points of its track.
  function satAt(t) {
    const tr = sat?.track;
    if (!tr?.length || t < tr[0][0] || t > tr.at(-1)[0]) return null;
    let i = Math.min(tr.length - 2, Math.floor((t - tr[0][0]) / (tr.at(-1)[0] - tr[0][0]) * (tr.length - 1)));
    while (i > 0 && tr[i][0] > t) i--;
    while (i < tr.length - 2 && tr[i + 1][0] < t) i++;
    const a = tr[i], b = tr[i + 1], k = (t - a[0]) / (b[0] - a[0] || 1), mix = (j) => a[j] + (b[j] - a[j]) * k;
    return {az: wrap(a[1] + diff(b[1], a[1]) * k), el: mix(2), km: mix(3), away: mix(4)};
  }
  async function loadPasses() {
    passAt = Date.now();
    try { passes = await ask(from("/api/point/passes")); say("p-info", passes.passes.length ? "" : passes.errors[0] || "The box knows no satellite that rises here in the next 24 hours."); }
    catch (e) { passes = null; say("p-info", e.message, true); }
    passList();
  }
  function passList() {
    const t = now();
    patch($("p-list"), (passes?.passes || []).filter((p) => p.los > t).slice(0, 12).map((p) => `<li class="${sat?.name === p.name ? "sel" : ""}"><span><button class="link" data-sat="${esc(p.name)}">${esc(p.name)}</button>
      <span class="small muted">${p.slow ? `${Math.round(p.max_elevation)}° high, up for hours` : `${p.aos <= t ? "up now" : `in ${span(p.aos - t)} (${clock(p.aos)})`} · up to ${Math.round(p.max_elevation)}° · ${side(p.aos_az)} over ${side(p.max_az)} to ${side(p.los_az)}`}</span></span></li>`).join(""));
  }
  async function pick(name) {
    try { sat = await ask(from("/api/point/pass", {sat: name})); } catch (e) { sat = null; say("p-info", e.message, true); follow(); return; }
    say("p-info", sat.why || "");
    follow(); passList(); draw();
  }
  $("p-list").onclick = (e) => { const n = e.target.dataset.sat; if (n) pick(n); };
  function follow() {
    if (!sat?.track.length) { patch($("p-now"), `<div class="muted small">Choose a satellite:</div>`); return; }
    const t = now(), s = satAt(t);
    if (!s && t > sat.track.at(-1)[0]) { pick(sat.name); loadPasses(); return; }  // it has set: the next pass
    const cell = (name, v) => `<div><span>${name}</span><b>${v}</b></div>`, way = (az) => `${whole(az)}° <small>${side(az)}</small>`;
    let html = `<h2 style="margin-top:0">${esc(sat.name)} <span class="sub">${s ? (sat.slow ? "up for hours" : `up for another ${span(sat.los - t)}`) : `rises in ${span(sat.aos - t)}, at ${clock(sat.aos)}`}</span></h2>`;
    if (s) {
      const shift = -s.away / C * prefs.freq * 1e6, hill = ridge(s.az);
      html += `<div class="stats">${cell("Direction", way(s.az))}${cell("Height", `${Math.round(s.el)}°`)}${cell("Distance", units.dist(s.km, 0))}${cell("Doppler", `${shift < 0 ? "−" : "+"}${(Math.abs(shift) / 1e3).toFixed(2)} kHz`)}</div>
        <div class="small muted">The meter listens at ${(tuned() / 1e6).toFixed(4)} MHz, for ${+prefs.freq.toFixed(4)} MHz sent.${hill !== null && s.el < hill ? ` <span class="warn-text">Behind the terrain, which is ${Math.round(hill)}° high there.</span>` : ""}</div>`;
    } else html += `<div class="stats">${cell("Rises at", way(sat.aos_az))}${cell("Up to", `${Math.round(sat.max_elevation)}°`)}${cell("Highest at", way(sat.max_az))}${cell("Sets at", way(sat.los_az))}</div>`;
    patch($("p-now"), html);
  }

  // ---- where the person is ----
  function stand(to, text) {
    place = to;
    say("w-info", text || "");
    refresh().then(() => {
      passes = null;
      if (mode === "sat") { loadPasses(); if (sat) pick(sat.name); } else sat = null;
      if (fox) hunt(); else choices();
    });
  }
  function whereabouts() {
    const me = here();
    if (!$("w-info").classList.contains("err")) say("w-info", !me ? box?.why || "" : `${me.where === "box" ? "At the box" : me.where === "phone" ? "This phone's position" : "Typed"}: ${sdrboxPlace.locator(me.lat, me.lon)} (${me.lat.toFixed(4)}, ${me.lon.toFixed(4)}).`);
    $("w-box").disabled = !box?.home;
  }
  $("w-box").onclick = () => { $("w-typed").value = ""; stand(null); };
  $("w-phone").onclick = async () => {
    $("w-phone").disabled = true;
    say("w-info", "Waiting for this phone's position…");
    try {
      const {latitude, longitude, accuracy} = (await sdrboxLocation.current()).coords;
      stand({lat: +latitude.toFixed(6), lon: +longitude.toFixed(6), where: "phone"});
      if (accuracy > 100) say("w-info", `Only known to about ${units.near(accuracy)}. Wait for a better fix before you save a bearing.`, true);
    } catch (e) { say("w-info", e.message, true); } finally { $("w-phone").disabled = false; }
  };
  $("w-typed").onchange = (e) => {
    const spot = sdrboxPlace.parse(e.target.value);
    if (!spot) { if (e.target.value.trim()) say("w-info", "Not a place. Try JN36, or 46.5, 7.0.", true); return; }
    stand({lat: spot[0], lon: spot[1], where: "typed"});
  };

  // ---- modes, and what comes from the box ----
  function panes() {
    for (const p of document.querySelectorAll(".pane")) p.hidden = p.dataset.pane !== mode;
    for (const b of document.querySelectorAll("[data-mode]")) b.setAttribute("aria-pressed", String(b.dataset.mode === mode));
    $("s-how").textContent = compass.on
      ? "Turn once around in about a minute, with a fixed gain and a signal that stays on: a beacon, a repeater or a broadcast station."
      : "Stop at each step and tap the large button. A fixed gain and a signal that stays on give a true pattern: a beacon, a repeater or a broadcast station.";
    $("s-step-l").hidden = compass.on;
    $("s-step").disabled = $("s-name").disabled = !!sweep;
    for (const id of ["a-what", "a-typed", "a-tune"]) $(id).disabled = mode === "sat";
    if (mode === "sat") say("a-info", "The antenna is guided to the satellite.");
  }
  function setMode(to) {
    if (sweep) { say("act-why", "Finish or cancel the sweep first.", true); return; }
    mode = prefs.mode = to; save();
    panes(); draw();
    if (mode === "sat") { follow(); if (!passes) loadPasses(); } else aimed();
  }
  document.querySelector(".tabs").onclick = (e) => { if (e.target.dataset.mode) setMode(e.target.dataset.mode); };

  async function refresh() {
    let got;
    try { got = await ask(from("/api/point")); } catch (e) { say("w-info", e.message, true); return; }
    box = got;
    skew = got.time * 1000 - Date.now();
    units.use(got.units);
    $("demo-tag").hidden = !got.demo;
    if (compared) compared = got.sweeps.find((s) => s.id === compared.id) || null;
    whereabouts(); saved(); draw();
  }

  // A link can bring the frequency, a satellite, a hunt or a direction with it.
  function fromLink() {
    if (location.search.length > 1024) return;
    const q = new URLSearchParams(location.search), f = parseFloat(q.get("freq"));
    if (f > 0 && f < 7e9) prefs.freq = f > 1e5 ? f / 1e6 : f;
    if (q.get("radio")) prefs.radio = q.get("radio").slice(0, 80);
    if (/^[A-Za-z0-9][\w.-]{0,39}$/.test(q.get("hunt") || "")) { prefs.hunt = q.get("hunt"); mode = "hunt"; }
    if (["hunt", "sweep", "sat"].includes(q.get("mode"))) mode = q.get("mode");
    if (q.get("sat")) mode = "sat";
    const b = parseFloat(q.get("bearing"));
    if (Number.isFinite(b) && Math.abs(b) <= 360) { $("a-typed").value = whole(b); return {sat: q.get("sat"), aim: true}; }
    return {sat: q.get("sat")};
  }

  fetch("/api/auth").then((r) => r.json()).then((a) => { $("logout").hidden = !a.required; }).catch(() => {});
  $("logout").onclick = async () => { stop("Logged out."); try { await api("/api/logout", {method: "POST"}); } catch { /* the form shows */ } $("login").hidden = false; };

  let timers = [];
  async function begin() {
    timers.forEach(clearInterval);
    await Promise.all([refresh(), radios(), loadHunt(prefs.hunt), ask("/api/point/aims").then((a) => { aims = a; }).catch(() => {})]);
    choices();
    if (link?.aim) { $("a-what").value = "typed"; aimed(); }
    if (link?.sat) await pick(link.sat);
    link = null;
    setMode(mode);
    timers = [
      setInterval(() => { if (!document.hidden && !sweep) refresh().then(aimed); }, 60000),  // the sun moves
      setInterval(() => {
        if (document.hidden) return;
        if (mode === "sat") { follow(); passList(); draw(); if (Date.now() - passAt > 300000) loadPasses(); }
        else if (mode === "hunt" && trace.length) draw();  // what was heard fades
      }, 1000),
    ];
  }
  let link = fromLink();
  $("h-name").value = prefs.hunt || "fox";
  $("c-mount").value = prefs.mount;
  $("s-step").value = prefs.step;
  settings(); panes(); draw();
  bindDashboardLogin(begin);
  begin();

  // For the browser tests.
  window.sdrpoint = {heading, state: () => ({bearing, tilt, mode, cur, sat, aim: target(), place: here(), sweep, shown, trace: recent().length})};
})();
