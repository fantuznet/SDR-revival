// The Point page (/point): a directional antenna turned by hand, with a phone
// as its instrument panel (docs/pointing.md, pointing.py).
//
//   the meter    how far one channel is over the noise, large, with a tone
//   the rose     where the antenna points: tapped or dragged, typed, or read
//                from the phone's compass and gyroscope (compass.js)
//   Hunt         keep a bearing; two or more from different places cross at
//                the transmitter (the Fox hunt panel's readings)
//   Pattern      the level all around, turned slowly or in steps
//   Satellite    where to point through a pass, live
//   Check        something whose direction is known against what was read: how
//                far this antenna, phone and hand are off
//
// Outdoors the box may be out of reach for a while: bearings, sweeps and checks
// then wait in this browser and go to the box when it answers again.
//
// Every bearing here is from true north. A phone's compass counts from
// magnetic north: the declination of the place is added. Nothing transmits,
// and nothing turns the antenna but the person who holds it.
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const {measure, strongest, listen, tone, MAX_AGE_MS, WIDE} = sdrboxMeter;
  const patch = sdrboxPatch, units = sdrboxUnits;
  const rad = (d) => d * Math.PI / 180, deg = (r) => r * 180 / Math.PI;
  const {wrap, diff} = sdrboxCompass;  // diff(a, b): how far a is to the right of b
  const SIDES = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];
  const side = (d) => SIDES[Math.round(wrap(d) / 22.5) % 16];
  const whole = (d) => Math.round(wrap(d)) % 360;
  const clock = (t) => new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  const span = (s) => { s = Math.max(0, Math.round(s)); const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
    return h ? `${h} h ${String(m).padStart(2, "0")} min` : `${m}:${String(s % 60).padStart(2, "0")}`; };
  const GRID = 5, BINS = 360 / GRID;  // as pointing.py
  const C = 299792.458;  // km/s
  const ON_AIM = 4;  // degrees: nobody holds an antenna steadier
  const LOSES_1DB = 0.29;  // of a dish's beam width: so far off costs 1 dB
  const PULSE_MS = 1500;  // a signal that comes and goes counts with its strongest moment in this time
  const POST_MS = 8000;  // no answer in this time: the box is out of reach
  const OLD_DAYS = 14;  // orbital elements older than this may be a beam's width off

  function say(id, text, bad) {
    $(id).textContent = text || "";
    $(id).className = "small " + (bad ? "err" : "muted");
  }

  function showLogin() { $("login").hidden = false; $("login-token").focus(); }
  async function api(url, opts = {}) {
    const method = opts.method || "GET", headers = {};
    if (method !== "GET") headers["X-Sdrbox"] = "1";
    let body;
    if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(opts.json); }
    const signal = opts.within ? AbortSignal.timeout?.(opts.within) : undefined;
    return dashboardFetch(url, {method, headers, body, signal}, showLogin);
  }
  // The answer, or an error with the box's own words.
  async function ask(url, opts) {
    const r = await api(url, opts);
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(typeof d.detail === "string" ? d.detail : `the box answered ${r.status}`), {status: r.status});
    return d;
  }

  // ---- what waits for the box ----
  const OUTBOX = "sdrbox.point.outbox";
  let outbox = (() => { try { const v = JSON.parse(localStorage.getItem(OUTBOX) || "[]"); return Array.isArray(v) ? v : []; } catch { return []; } })();
  let sending = false;
  const newKey = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10).padEnd(8, "0")}`;
  function keepOutbox() {
    try { localStorage.setItem(OUTBOX, JSON.stringify(outbox)); } catch { /* private mode, or full: it waits as long as the page is open */ }
    const names = {"/api/fox/reading": ["bearing", "bearings"], "/api/point/sweep": ["sweep", "sweeps"], "/api/point/check": ["check", "checks"]};
    const parts = Object.entries(names).map(([url, [one, more]]) => { const n = outbox.filter((o) => o.url === url).length; return n ? `${n} ${n === 1 ? one : more}` : ""; }).filter(Boolean);
    patch($("o-info"), outbox.length ? `<span class="grow">The box is out of reach. ${parts.join(" and ")} kept on this phone, sent when it answers.</span><button class="small" data-send="1">Try now</button>` : "");
    $("o-info").hidden = !outbox.length;
  }
  // The box's answer, or null when it cannot be reached: then it is kept. A
  // refusal is an error as ever. The key lets the box know a second copy.
  async function deliver(url, json) {
    const item = {url, json: {...json, [url === "/api/fox/reading" ? "id" : "key"]: newKey(), time: now()}};
    try { return await ask(url, {method: "POST", json: item.json, within: POST_MS}); } catch (e) {
      if (e.status && e.status < 500) throw e;
      outbox.push(item);
      keepOutbox();
      return null;
    }
  }
  async function send() {
    if (sending || !outbox.length) return;
    sending = true;
    const refused = [];
    let sent = 0;
    while (outbox.length) {
      const {url, json} = outbox[0];
      try { await ask(url, {method: "POST", json, within: POST_MS}); sent++; } catch (e) {
        if (!e.status || e.status >= 500) break;
        refused.push(e.message);
      }
      outbox.shift();
    }
    sending = false;
    keepOutbox();
    if (sent) { await refresh(); await loadHunt(huntName()); say("h-info", `The box has what was kept: ${sent} sent.`); }
    if (refused.length) say("h-info", `The box refused what was kept: ${refused[0]}`, true);
  }
  $("o-info").onclick = (e) => { if (e.target.dataset.send) send(); };
  window.addEventListener("online", send);

  // ---- what this browser remembers ----
  const KEY = "sdrbox.point";
  const kept = (() => { try { return JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch { return {}; } })();
  const prefs = {radio: "", freq: 145.5, width: 12500, span: 40, gain: 30, lastGain: 30, tone: "off", mode: "hunt",
    signal: "steady", mount: "top", correction: 0, step: 30, turns: 1, up: "north", hunt: "", sure: "8", dish: 0, lift: 0, ...kept};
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
  let aims = null, aim = null;  // what the box knows to point at; the choice, {label, bearing, freq?, guess?}
  let sat = null;  // the chosen pass, from /api/point/pass

  // ---- the meter ----
  let meter = null, cur = null, hist = [], peak = null, beep = null, gone = 0, held = null;
  let rows = [], loud = 0;  // the last second of rows; how many in a row overdrove the radio
  let pointed = 0;  // when the direction was last set by hand
  const fresh = () => !!cur && !!meter?.live && performance.now() - cur.at < MAX_AGE_MS;
  const speed = () => satAt(now())?.away || 0;
  // The frequency to measure: a satellite's is shifted by its speed.
  const shift = () => 1 - (mode === "sat" ? speed() / C : 0);
  const tuned = () => prefs.freq * 1e6 * shift();

  // The demo's radio hears the same from every side: a made-up Yagi and
  // transmitter shape the level, so that the page can be tried at a desk.
  function madeUp(m, b) {
    const spot = mode === "sat" ? satAt(now())?.az : box.demo.bearing;
    if (spot === undefined) return m;
    const x = wrap(b - spot) / GRID, i = Math.floor(x), p = box.demo.pattern;
    const db = p[i % BINS] + (p[(i + 1) % BINS] - p[i % BINS]) * (x - i);
    const signal = m.noise + 32 + db + Math.random() * 0.6;
    const level = 10 * Math.log10(10 ** (signal / 10) + 10 ** (m.noise / 10));
    return {noise: m.noise, level, noisePeak: m.noise, peak: level};
  }

  // The scale's lower end: the noise, or higher when the signal would run off
  // the top. So the strongest direction is always near the top of a fine scale.
  const low = () => Math.max(cur.noise, Math.max(...hist.map((h) => h[1])) + 1 - prefs.span);
  const height = (level) => Math.min(1, Math.max(0, (level - low()) / prefs.span));

  // A row, and when it was measured (performance.now()): the radio's samples, the
  // box and the Wi-Fi take a moment, and the antenna turns on meanwhile. So its
  // direction is the one of that time, from the compass's memory.
  function onRow(row, head, when) {
    let m = measure(head, row, tuned(), prefs.width);
    if (!m) { restart(); return; }  // a satellite's shift left the span: tune anew
    const was = compass.on ? compass.made.at(when) : null, b = was ? truly(was.b) : bearing;
    const made = !!box?.demo && head.source === "simulated";
    if (made) m = madeUp(m, b);
    const pulsed = prefs.signal === "pulsed", raw = pulsed ? m.peak : m.level, noise = pulsed ? m.noisePeak : m.noise;
    if (!Number.isFinite(raw) || !Number.isFinite(noise)) return;
    const at = performance.now();
    hist.push([at, raw]);
    hist = hist.filter((h) => at - h[0] < 20000);
    const level = pulsed ? Math.max(...hist.filter((h) => at - h[0] <= PULSE_MS).map((h) => h[1])) : raw;
    cur = {at, when, level, raw, noise, over: level - noise, hot: !!m.hot, b,
      turn: was?.turn ?? null, mag: was && was.mag !== null ? truly(was.mag) : null, stale: !was && when < pointed};
    rows = [...rows.slice(-9), row];
    peak = Math.max(level, (peak ?? level) - 0.3);  // falls 3 dB a second
    clearTimeout(gone);
    gone = setTimeout(noLevel, MAX_AGE_MS);
    $("m-level").textContent = cur.over < 0.5 ? "0" : `+${cur.over.toFixed(cur.over < 9.95 ? 1 : 0)}`;
    $("m-abs").textContent = `${level.toFixed(1)} dB`;
    $("m-bar").style.width = `${(height(level) * 100).toFixed(1)}%`;
    $("m-peak").hidden = false;
    $("m-peak").style.left = `calc(${(height(peak) * 100).toFixed(1)}% - 3px)`;
    sing();
    if (!made) beside();
    if (tooStrong()) return;
    onLevel();
  }

  // Cheap radios are some kHz off, and so are cheap transmitters: the strongest
  // signal near the channel, when it is not in the middle of it.
  let near = null;
  function beside() {
    const found = rows.length < 10 || sweep || prefs.width > WIDE ? null : strongest(rows), off = found ? found.freq - tuned() : 0;
    const reach = Math.max(15e3, tuned() * 3e-5);
    near = found && found.over > 10 && Math.abs(off) > prefs.width * 0.3 && Math.abs(off) <= reach ? Math.round(found.freq / shift() / 100) / 1e4 : null;
    $("m-near").hidden = near === null;
    if (near !== null) patch($("m-near"), `<span class="grow small">A signal is ${(Math.abs(off) / 1e3).toFixed(1)} kHz ${off < 0 ? "lower" : "higher"} than the meter listens.</span><button class="small">Centre on it</button>`);
  }
  $("m-near").onclick = (e) => { if (e.target.tagName === "BUTTON" && near) { prefs.freq = near; save(); settings(); forgetTrace(); restart(); } };

  // An overdriven radio shows less than there is, and the strongest direction the
  // least. Half a second of it: less gain, by itself. True when it starts anew.
  let warned = false, along = false;  // along: the meter reads what a station records
  function tooStrong() {
    loud = cur.hot ? loud + 1 : 0;
    if (!loud) { if (warned) { warned = false; say("m-info", ""); } return false; }
    if (sweep || along || prefs.gain === "auto" || prefs.gain <= 0) {
      warned = true;
      say("m-info", `Too strong for the radio: ${along ? "lower the gain of the station" : prefs.gain === 0 ? "put an attenuator in the cable" : "less gain, or an attenuator"}.`, true);
      return false;
    }
    if (loud < 5) return false;
    prefs.gain = prefs.lastGain = Math.max(0, prefs.gain - 10);
    save(); settings(); forgetTrace();
    start(`Too strong for the radio: its gain went down to ${prefs.gain} dB.`);
    return true;
  }

  function sing() {
    if (!beep) return;
    if (prefs.tone === "aim") { const off = offAim(); beep.set(off === null ? 0 : 1 - Math.min(1, off / 60)); }
    else if (cur) beep.set(height(cur.level));
  }

  function noLevel() {
    clearTimeout(gone);
    cur = peak = null; hist = []; rows = []; loud = 0;
    $("m-near").hidden = true;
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

  function start(because = "") {
    if (!prefs.radio) { say("m-info", "No radio is free: stop a station on the Overview page first.", true); $("m-set").open = true; return; }
    if (!(prefs.freq > 0)) { say("m-info", "Type the frequency in MHz.", true); $("m-set").open = true; return; }
    stop();
    const mine = meter = listen({radio: prefs.radio, freq: prefs.freq * 1e6, gain: prefs.gain, width: prefs.width}, {
      start(head) { noLevel(); along = head.source === "growing"; say("m-info", because || (along ? "The radio records: the meter reads along, with the gain of its station." : "") || (head.source === "simulated" ? (box?.demo ? `Simulated: a made-up Yagi, and a transmitter at ${box.demo.bearing}°.` : "Simulated radio.") : "")); if (outbox.length) send(); },
      row: onRow,
      lost() { noLevel(); say("m-info", "Connection lost. Trying again…", true); },
      over: () => { if (meter === mine) stop(); },
      why(text, bad) { if (!meter) say("m-info", text, bad); radios(); },
    }, api);
    $("m-go").textContent = "Stop"; $("m-go").classList.remove("primary");
    $("m-abs").textContent = "waiting…";
    say("m-info", because || "Starting the radio…");
    awake();
  }
  // A change of radio, frequency or gain needs the stream anew. Not at every tap.
  let again = 0;
  function restart() { if (meter && !again) again = setTimeout(() => { again = 0; if (meter) start(); }, 500); }

  const usable = (d) => d.ok || !!d.recording;
  async function radios() {
    let r;
    try { r = await api("/api/spectrum/sources"); } catch { return; }
    if (!r.ok) { say("m-info", "The live spectrum is off on this box (--no-spectrum), so there is no meter. Bearings can still be saved.", true); return; }
    const list = (await r.json()).devices;
    patch($("m-radio"), list.map((d) => `<option value="${esc(d.name)}" ${usable(d) ? "" : "disabled"}>${esc(d.name)} (${esc(d.driver)})${d.ok ? "" : d.recording ? ` · records ${+(d.recording.freq / 1e6).toFixed(4)} MHz, the meter reads along` : " · " + esc(d.why)}</option>`).join("") || `<option value="" disabled>no radios</option>`);
    // A recording in which the frequency lies comes first: that is the pass somebody aims for.
    const holds = (d) => d.recording && Math.abs(prefs.freq * 1e6 - d.recording.freq) < d.recording.rate / 2;
    if (!list.some((d) => usable(d) && d.name === prefs.radio)) prefs.radio = (list.find(holds) || list.find((d) => d.ok))?.name || "";
    $("m-radio").value = prefs.radio;
    settings();
  }

  function settings() {
    for (const [id, v] of [["m-freq", prefs.freq], ["m-width", prefs.width], ["m-span", prefs.span], ["m-tone", prefs.tone], ["m-signal", prefs.signal]]) {
      if (document.activeElement !== $(id)) $(id).value = v;
    }
    const auto = prefs.gain === "auto";
    $("g-auto").checked = auto;
    $("g-now").textContent = auto ? "auto" : `${prefs.gain} dB`;
    $("m-what").textContent = `${+prefs.freq.toFixed(4)} MHz · ${prefs.radio || "no radio"} · ${$("m-width").selectedOptions[0]?.textContent || ""}`;
    const busy = !!sweep;  // a sweep is measured with one setting
    for (const id of ["m-radio", "m-freq", "m-width", "m-signal", "g-auto", "g-up", "g-down"]) $(id).disabled = busy;
    if (auto) $("g-up").disabled = $("g-down").disabled = true;
  }

  $("m-go").onclick = () => { clearTimeout(again); again = 0; if (meter) stop("Stopped."); else start(); };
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
  $("m-width").onchange = (e) => { prefs.width = +e.target.value; save(); settings(); forgetTrace(); restart(); };
  $("m-signal").onchange = (e) => { prefs.signal = e.target.value; save(); forgetTrace(); hist = []; panes(); };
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

  // The phone's compass, with its gyroscope (compass.js). It counts from magnetic
  // north; `truly` makes it a bearing from true north, with the person's correction.
  const compass = {on: false, made: null, wait: 0, said: 0};
  const truly = (magnetic) => wrap(magnetic + (box?.declination || 0) + prefs.correction);
  function byCompass() { const at = compass.made?.last; if (at) point(truly(at.b), at.el === null || at.el === undefined ? at.el : at.el + prefs.lift); }
  function turned(e) {
    if (!compass.on) return;
    const t = performance.now(), got = compass.made.feed(e, t);
    if (compass.made.needsFlat) { clearTimeout(compass.wait); say("c-info", "Hold the phone flat for a moment."); return; }
    if (!got) return;
    clearTimeout(compass.wait);
    byCompass();
    if (t - compass.said > 300) { compass.said = t; compassSays(); }
  }
  function compassSays() {
    const d = box?.declination, parts = [], {sure, north} = compass.made || {};
    if (north && performance.now() - north > 120000) parts.push("The compass was last read some minutes ago: hold the phone flat for a moment.");
    if (sure !== null && sure !== undefined && (sure < 0 || sure > 20)) parts.push("The compass is unsure: move the phone in a figure of eight, away from metal.");
    parts.push(d === null || d === undefined ? `${here() ? "The box cannot work out the declination without sdrdsp" : "Your position is not known"}, so this is magnetic north.` : `Declination ${d > 0 ? "+" : ""}${d}° added.`);
    if (prefs.correction) parts.push(`Corrected by ${prefs.correction > 0 ? "+" : ""}${prefs.correction}°.`);
    else parts.push("Metal near the phone pulls it: check it against a known direction.");
    say("c-info", parts.join(" "));
    $("c-reset").hidden = !prefs.correction;
  }
  function compassStop(text, bad) {
    compass.on = false; compass.made = null; clearTimeout(compass.wait);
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
    Object.assign(compass, {on: true, made: sdrboxCompass.make(prefs.mount), said: -1000});
    window.addEventListener("deviceorientationabsolute", turned);
    window.addEventListener("deviceorientation", turned);
    $("c-go").textContent = "Compass on: stop it"; $("c-go").setAttribute("aria-pressed", "true");
    $("c-more").hidden = false;
    say("c-info", "Waiting for the compass…");
    compass.wait = setTimeout(() => { if (compass.on && !compass.made.seen) compassStop("This device sends no compass readings. Tap the rose or type the direction.", true); }, 3000);
    awake(); actions();
  }
  $("c-go").onclick = compassGo;
  $("c-mount").onchange = (e) => { prefs.mount = e.target.value; if (compass.on) compass.made = sdrboxCompass.make(prefs.mount); save(); checks(); };
  $("c-set").onclick = () => {
    const to = target();
    if (!to || !compass.on) return;
    prefs.correction = Math.round(diff(prefs.correction + diff(to.bearing, bearing), 0) * 10) / 10;
    save(); point(to.bearing, tilt); compassSays(); checks();
  };
  $("c-reset").onclick = () => { prefs.correction = 0; save(); byCompass(); compassSays(); checks(); };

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
    if (cur.stale) return;  // measured before the antenna was turned here
    const i = Math.round(cur.b / GRID) % BINS, t = now(), old = trace[i];
    const db = !old || t - old.t > 3 ? cur.raw : prefs.signal === "pulsed" ? Math.max(old.db, cur.raw) : old.db + (cur.raw - old.db) * 0.3;
    trace[i] = {db, t, noise: cur.noise};
  }
  const recent = () => { const t = now(); return trace.map((v, i) => v && t - v.t < 60 ? {...v, i} : null).filter(Boolean); };
  // The direction around which the loud ones mirror best (as pointing.py's
  // _centre), once the antenna was swung past the signal on both sides.
  function loudest() {
    const seen = recent();
    if (seen.length < 7) return null;
    const best = seen.reduce((a, b) => b.db > a.db ? b : a);
    if (best.db - best.noise < 3) return null;
    // The signal alone, the noise taken off, straight lines over gaps of up to 15 degrees.
    const line = new Array(BINS).fill(null), n = 10 ** (best.noise / 10);
    for (const v of seen) line[v.i] = Math.max(-12, 10 * Math.log10(Math.max(n / 2, 10 ** (v.db / 10) - n)) - best.db);
    const has = seen.map((v) => v.i);
    has.forEach((i, k) => {
      const gap = wrap((has[(k + 1) % has.length] - i) * GRID) / GRID, end = line[(i + gap) % BINS];
      if (gap <= 3) for (let j = 1; j < gap; j++) line[(i + j) % BINS] = line[i] + (end - line[i]) * j / gap;
    });
    const at = (b) => { const x = wrap(b) / GRID, i = Math.floor(x), p = line[i % BINS], q = line[(i + 1) % BINS]; return p === null || q === null ? null : p + (q - p) * (x - i); };
    let found = null, least = Infinity;
    for (let off = -30; off <= 30; off++) {
      let sum = 0, pairs = 0, left = 0, right = 0;
      for (let d = GRID; d <= 90; d += GRID, pairs++) {
        const l = at(best.i * GRID + off - d), r = at(best.i * GRID + off + d);
        if (l === null || r === null) break;
        sum += (l - r) ** 2; left = Math.min(left, l); right = Math.min(right, r);
      }
      // Weaker on both sides, or it was not past the signal.
      if (pairs >= 3 && left < -3 && right < -3 && (sum / pairs < least || (sum / pairs === least && Math.abs(off) < Math.abs(found)))) { least = sum / pairs; found = off; }
    }
    return found === null ? null : whole(best.i * GRID + found);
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
        if (s) { const [x, y] = at(s.az, sky(s.el)); out += (beam() ? `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${Math.max(9, R * beam() / 180).toFixed(1)}" fill="none" style="stroke:var(--ok)" stroke-dasharray="3 2"><title>The beam of the dish</title></circle>` : "") + `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="7" style="fill:var(--accent);stroke:var(--card)" stroke-width="2"><title>${esc(sat.name)}</title></circle>`; }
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
      if (Math.abs(off) * (up === null ? 1 : Math.cos(rad(to.el))) > within()) ways.push(`${off > 0 ? "right" : "left"} ${Math.round(Math.abs(off))}°`);
      if (up !== null && Math.abs(up) > within()) ways.push(`${up > 0 ? "up" : "down"} ${Math.round(Math.abs(up))}°`);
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
    pointed = performance.now();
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
    return mode === "check" ? null : aim;  // a check is fair only when the page does not tell
  }
  // Degrees between the antenna and the aim, or null without one.
  function offAim() {
    const to = target();
    if (!to) return null;
    const flat = Math.abs(diff(to.bearing, bearing));
    return tilt !== null && to.el !== undefined ? Math.hypot(flat * Math.cos(rad(to.el)), to.el - tilt) : flat;
  }
  // The beam of a dish (degrees between its 3 dB points), null without one.
  const beam = () => mode === "sat" && prefs.dish > 0 && prefs.freq > 1000 ? 70 * (C / 1e3 / prefs.freq) / (prefs.dish / 100) : null;
  const within = () => Math.min(12, Math.max(1.5, (beam() || ON_AIM / LOSES_1DB) * LOSES_1DB));
  const toward = (lat, lon) => { const me = here(); return me ? sdrboxPlace.between([me.lat, me.lon], [lat, lon]) : null; };

  function choices() {
    const out = [["", "Nothing"]];
    if (fox?.estimate?.ok && here()) out.push(["fox", `The crossing of hunt “${fox.hunt}”`]);
    if (fox?.estimate?.next && here()) out.push(["next", "Where the next bearing helps most"]);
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
    else if (what === "weak" && aims?.weak) { aim = {label: "Weak side", bearing: aims.weak.heading, guess: true}; info = `An antenna with a beam of ${aims.weak.beam}° would gain about ${units.area(aims.weak.km2)} here.`; }
    else if (what === "fox" && fox?.estimate?.ok) { const [km, b] = toward(fox.estimate.lat, fox.estimate.lon) || []; if (b !== undefined) { aim = {label: "Crossing", bearing: b, guess: true}; info = `${units.near(km * 1000)} away.`; } }
    else if (what === "next" && fox?.estimate?.next) { const n = fox.estimate.next, [km, b] = toward(n.lat, n.lon) || []; if (b !== undefined) { aim = {label: "Next place", bearing: b, guess: true}; info = `${units.near(km * 1000)} away.`; } }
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
    if (mode === "check") checks();
    draw();
  }
  $("a-what").onchange = () => { aimed(); if ($("a-what").value === "typed") $("a-typed").focus(); };
  $("a-typed").oninput = aimed;
  $("a-tune").onclick = () => { prefs.freq = aim.freq / 1e6; save(); settings(); forgetTrace(); restart(); aimed(); };

  // ---- the large button, and what each new level feeds ----
  function actions() {
    let label, off = false, why = "";
    const loud = mode === "hunt" || mode === "check" ? loudest() : null;
    if (mode === "hunt") {
      const at = here();
      label = `Save ${whole(bearing)}° as a bearing`;
      if (!at) { off = true; why = "Say where you are first (below): a bearing starts at a place."; }
      else if (!fresh()) why = "Without the meter only the direction is saved.";
      $("h-loud").hidden = loud === null || !at;
      if (loud !== null) patch($("h-loud"), `<span class="grow small">Strongest in the last minute at <b>${loud}°</b> ${side(loud)}</span><button data-loud="${loud}">Save ${loud}°</button>`);
    } else if (mode === "check") {
      const known = aim && !aim.guess;
      label = known ? `Compare ${whole(bearing)}° with ${aim.label}` : "Compare";
      if (!known) { off = true; why = aim ? "That is an estimate. Aim at something whose direction is known." : "First choose what you aim at, below."; }
      $("k-loud").hidden = loud === null || !known;
      if (loud !== null) patch($("k-loud"), `<span class="grow small">Strongest in the last minute at <b>${loud}°</b> ${side(loud)}</span><button data-loud="${loud}">Compare ${loud}°</button>`);
    } else if (mode === "sweep") {
      if (!sweep) label = compass.on ? "Start, then turn slowly around" : "Start at " + whole(bearing) + "°";
      else if (sweep.by === "compass") { label = sweep.full && prefs.turns > 1 ? `Now back the other way: ${Math.min(360, Math.round(Math.abs(sweep.far - sweep.turned)))}° of 360°` : `Turning: ${sweep.seen.size * GRID}° of 360°`; off = true; }
      else if (sweep.left) { label = `Measuring at ${whole(bearing)}°…`; off = true; }
      else label = `Measure at ${whole(bearing)}°`;
      if (sweep && !fresh()) why = "Waiting for the meter…";
      else if (sweep?.by === "hand" && !sweep.left) why = `Turn the antenna to ${whole(bearing)}°, hold it, then tap. ${sweep.spots} of ${sweep.of} done.`;
      else if (sweep) why = prefs.signal === "pulsed" ? "About two minutes for the whole circle, so that every direction hears a few pulses." : "About a minute for the whole circle. Go on past the start.";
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
    else if (mode === "check") compare(bearing);
    else if (mode === "sweep") { if (!sweep) sweepStart(); else if (sweep.by === "hand") measureHere(); }
  };

  function onLevel() {
    if (mode === "hunt" || mode === "check") remember();
    if (sweep) sweepRow();
    if (mode === "sweep") actions(); else draw();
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
      const n = e.next && toward(e.next.lat, e.next.lon);
      const next = n ? `<div class="small">The next bearing helps most from <b>${units.near(n[0] * 1000)} away at ${Math.round(n[1])}°</b> ${side(n[1])}: that area would shrink to about ${units.near(e.next.a_m)} by ${units.near(e.next.b_m)}.</div>` : "";
      const area = e.ellipse ? `, 95\u00a0% sure within ${units.near(e.ellipse.a_m)} by ${units.near(e.ellipse.b_m)} of it` : "";
      html = `<div class="note">${e.lines} bearings cross ${way ? `<b>${units.near(way[0] * 1000)} from you at ${Math.round(way[1])}°</b> ${side(way[1])}` : `at ${e.lat.toFixed(5)}, ${e.lon.toFixed(5)}`}${area}.${e.why ? `<div class="warn-text">${esc(e.why)}.</div>` : ""}${next}</div>`;
    } else if (e) html = `<div class="note warn">${esc(e.why)}</div>`;
    else if (rows.length) { const b = rows[0].bearing; html = `<div class="muted small" style="margin-top:8px">One more bearing, from another place, gives a crossing. Best from the side: go towards ${whole(b + 90)}° ${side(b + 90)} or ${whole(b - 90)}° ${side(b - 90)}.</div>`; }
    patch($("h-found"), html);
    const odd = new Set(e?.doubtful || []), waits = outbox.filter((o) => o.url === "/api/fox/reading" && o.json.hunt === fox.hunt);
    patch($("h-list"), waits.map((o) => `<li><span><b>${Math.round(o.json.bearing)}°</b> ${side(o.json.bearing)} <span class="small muted">waits for the box</span></span></li>`).join("") + rows.slice(-8).reverse().map((r) => `<li><span><b>${Math.round(r.bearing)}°</b> ${side(r.bearing)}${r.accuracy ? ` ± ${Math.round(r.accuracy)}°` : ""}
      <span class="small muted">${sdrboxWhen(r.time)}${r.level !== undefined && r.floor !== undefined ? ` · +${(r.level - r.floor).toFixed(0)} dB` : ""}${r.lat === undefined ? " · no place" : ""}${odd.has(r.i) ? ` · <span class="warn-text">does not fit the others</span>` : ""}${r.note ? ` · ${esc(r.note)}` : ""}</span></span>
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
    let got;
    try { got = await deliver("/api/fox/reading", body); } catch (e) { say("h-info", e.message, true); return; }
    navigator.vibrate?.(40);
    if (!got) { say("h-info", `${Math.round(body.bearing)}° is kept on this phone until the box answers.`); if (fox) hunt(); return; }
    fox = got; prefs.hunt = fox.hunt; save();
    say("h-info", `Saved ${Math.round(body.bearing)}° in hunt “${fox.hunt}”, from ${me.where === "box" ? "the box" : "your position"}.`);
    hunt();
  }
  $("h-loud").onclick = (e) => { const b = e.target.dataset.loud; if (b) saveBearing(+b, +$("h-sure").value); };
  $("h-sure").onchange = (e) => { prefs.sure = e.target.value; save(); };
  $("h-name").onchange = () => { prefs.hunt = huntName(); save(); loadHunt(huntName()); };
  $("h-list").onclick = async (e) => {
    const i = e.target.dataset.forget;
    if (i === undefined) return;
    try { fox = await ask("/api/fox/forget", {method: "POST", json: {hunt: fox.hunt, index: +i}}); hunt(); } catch (err) { say("h-info", err.message, true); }
  };

  // ---- pattern ----
  // Levels at each stop of a sweep in steps, ten a second; more when the signal has pauses.
  const stops = () => prefs.signal === "pulsed" ? 40 : 15;
  const MAX_SAMPLES = 6000;  // as pointing.py
  const HALF = "sdrbox.point.sweep";  // a sweep that is not finished, for when the page is loaded again
  const HALF_S = 1800;
  let sweep = null, shown = null, compared = null, half = null;
  const blank = () => ({by: "hand", samples: [], bins: [], seen: new Set(), t0: performance.now(), past: 0, since: performance.now(), spots: 0, left: 0,
    from: 0, of: 360 / prefs.step + 1, hot: 0, last: null, turned: 0, far: 0, full: null});
  function sweepStart() {
    sweep = {...blank(), by: compass.on ? "compass" : "hand", from: Math.round(bearing)};
    shown = half = null;
    patch($("s-result"), "");
    if (!meter) start();
    if (sweep.by === "hand") { point(sweep.from); measureHere(); }
    settings(); panes(); draw();
  }
  function measureHere() { sweep.left = stops(); sweep.since = performance.now(); actions(); }
  function sweepRow() {
    if (sweep.by === "hand" && !sweep.left) return;
    if (cur.when < sweep.since) return;  // measured before the tap, and only now here
    const i = Math.round(cur.b / GRID) % BINS, one = (v) => v === null ? null : +v.toFixed(1);
    const sample = [one(cur.b), +cur.raw.toFixed(2), one(cur.noise), +(sweep.past + (cur.when - sweep.t0) / 1000).toFixed(2)];
    if (sweep.by === "compass") sample.push(one(cur.turn), one(cur.mag));
    sweep.samples.push(sample);
    if (cur.hot) sweep.hot++;
    (sweep.bins[i] ||= []).push(cur.raw);
    sweep.seen.add(i);
    if (sweep.by === "hand") {
      if (--sweep.left === 0) {
        sweep.spots++;
        navigator.vibrate?.(40);
        // The last stop is the first one again: it shows whether the signal held.
        if (sweep.spots >= sweep.of) { sweepDone(); return; }
        point(sweep.from + sweep.spots * prefs.step);
        keepHalf();
      }
    } else {
      sweep.spots = sweep.seen.size;
      if (sweep.last !== null) sweep.turned += diff(cur.b, sweep.last);
      sweep.last = cur.b;
      if (Math.abs(sweep.turned) > Math.abs(sweep.far)) sweep.far = sweep.turned;
      if (sweep.seen.size === BINS && !sweep.full) { sweep.full = {b: cur.b, t: cur.when}; navigator.vibrate?.(80); }
      // The whole circle, and 15 degrees more to compare; or there and back.
      const beyond = sweep.full && (Math.abs(diff(cur.b, sweep.full.b)) > 15 || cur.when - sweep.full.t > 5000);
      const done = prefs.turns > 1 ? sweep.full && Math.abs(sweep.far - sweep.turned) >= 350 : beyond;
      if (done || sweep.samples.length >= MAX_SAMPLES) { sweepDone(); return; }
      if (sweep.samples.length % 20 === 0) keepHalf();
    }
    draw();
  }

  // A page that is loaded again (a phone that was locked, a browser that needed
  // the memory) goes on where it was.
  function keepHalf() {
    try {
      if (!sweep) sessionStorage.removeItem(HALF);
      else sessionStorage.setItem(HALF, JSON.stringify({time: now(), by: sweep.by, samples: sweep.samples, spots: sweep.spots, from: sweep.from, of: sweep.of, hot: sweep.hot,
        name: $("s-name").value, set: Object.fromEntries(["radio", "freq", "width", "gain", "signal", "step"].map((k) => [k, prefs[k]]))}));
    } catch { /* full, or private mode */ }
  }
  function halfSweep() {
    if (sweep || half === false) { patch($("s-half"), ""); return; }
    try { half ||= JSON.parse(sessionStorage.getItem(HALF) || "null"); } catch { half = null; }
    if (!half?.samples?.length || now() - half.time > HALF_S) { half = false; patch($("s-half"), ""); return; }
    patch($("s-half"), `<div class="note">A sweep was cut short after ${half.by === "hand" ? `${half.spots} of ${half.of} stops` : `${half.spots * GRID}° of 360°`}.
      <div class="row" style="margin-top:8px">${half.by === "hand" ? `<button data-half="on" class="primary">Go on</button>` : ""}${half.spots > 2 ? `<button data-half="end">Finish with it</button>` : ""}<button data-half="drop">Drop it</button></div></div>`);
  }
  $("s-half").onclick = (e) => {
    const what = e.target.dataset.half, h = half;
    if (!what) return;
    half = false;
    if (what === "drop") { sweep = null; keepHalf(); halfSweep(); return; }
    Object.assign(prefs, h.set); save();
    $("s-name").value = h.name; $("s-step").value = prefs.step;
    sweep = {...blank(), by: h.by, samples: h.samples, spots: h.spots, from: h.from, of: h.of, hot: h.hot,
      past: h.samples.at(-1)[3] + Math.max(0, now() - h.time)};
    for (const [b, level] of h.samples) { const i = Math.round(b / GRID) % BINS; (sweep.bins[i] ||= []).push(level); sweep.seen.add(i); }
    if (what === "end") { sweepDone(); return; }
    if (compass.on) compassStop("");
    point(sweep.from + sweep.spots * prefs.step);
    if (!meter) start();
    settings(); panes(); draw();
  };

  // The pattern so far, relative to its strongest direction.
  function live() {
    const db = Array.from({length: BINS}, (_, i) => sweep.bins[i]?.length ? (prefs.signal === "pulsed" ? Math.max(...sweep.bins[i]) : sweep.bins[i].reduce((a, b) => a + b, 0) / sweep.bins[i].length) : null);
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
    const body = {samples: s.samples, freq: Math.round(prefs.freq * 1e6), bandwidth_hz: prefs.width, gain: prefs.gain, by: s.by, signal: prefs.signal, hot: s.hot / s.samples.length,
      radio: prefs.radio, name: $("s-name").value.trim() || undefined, ...(me ? {lat: me.lat, lon: me.lon} : {})};
    sweep = null;
    keepHalf(); settings(); panes();
    try { shown = await deliver("/api/point/sweep", body); } catch (e) { say("act-why", e.message, true); draw(); return; }
    if (!shown) { say("act-why", "The sweep is kept on this phone. The box works out its bearing when it answers."); return; }
    if (shown.result.ok && s.by === "hand") point(shown.result.bearing);
    result();
    const {samples: _, ...row} = shown;
    box.sweeps.unshift(row);
    saved();
    draw();
  }
  $("s-done").onclick = sweepDone;
  $("s-cancel").onclick = () => { sweep = null; keepHalf(); settings(); panes(); draw(); };
  $("s-turns").onchange = (e) => { prefs.turns = +e.target.value; save(); };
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
    if (r.ok && aim && mode === "sweep") { const off = diff(r.bearing, aim.bearing); html += `<div class="small">${esc(aim.label)} is at ${Math.round(aim.bearing)}°: this sweep is ${Math.abs(off) < 0.5 ? "right on it" : `${Math.abs(off).toFixed(0)}° to the ${off > 0 ? "right" : "left"} of it`}.</div>`; }
    if (r.turns?.length > 1) html += `<div class="small muted">Each turn on its own: ${r.turns.map((b) => `${Math.round(b)}°`).join(", ")}.</div>`;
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

  // ---- check ----
  const WAYS = {"compass-top": "phone flat on the boom", "compass-camera": "phone upright", hand: "by hand"};
  const way = () => compass.on ? `compass-${prefs.mount}` : "hand";
  const apart = (e) => Math.abs(e) < 0.5 ? "right on" : `${Math.abs(e).toFixed(Math.abs(e) < 9.95 ? 1 : 0)}° too far ${e > 0 ? "right" : "left"}`;
  let judged = {rows: [], ways: {}};
  async function compare(b) {
    if (!aim) return;
    const off = diff(b, aim.bearing), body = {true: +wrap(aim.bearing).toFixed(1), measured: +wrap(b).toFixed(1), correction: compass.on ? prefs.correction : 0, by: way(),
      label: aim.label, freq: aim.freq && Math.abs(aim.freq - prefs.freq * 1e6) < 1e3 ? Math.round(aim.freq) : undefined};
    let got;
    try { got = await deliver("/api/point/check", body); } catch (e) { say("k-info", e.message, true); return; }
    navigator.vibrate?.(40);
    say("k-info", `${aim.label.endsWith("°") ? "It" : aim.label} is at ${Math.round(aim.bearing)}°, you read ${Math.round(b)}°: ${apart(off)}.${got ? "" : " Kept on this phone until the box answers."}`);
    if (got) { judged = got; checks(); }
  }
  function checks() {
    const which = judged.ways[way()] ? way() : compass.on ? null : Object.keys(judged.ways)[0], w = judged.ways[which];
    let html = "";
    if (w) {
      html = `<h2>${which === "hand" ? "Read by hand" : `With the compass, ${WAYS[which]}`}</h2><div class="stats"><div><span>Checks</span><b>${w.checks}</b></div><div><span>On average</span><b>${Math.abs(w.mean) < 0.5 ? "right" : `${Math.abs(w.mean)}° <small>${w.mean > 0 ? "too far right" : "too far left"}</small>`}</b></div><div><span>Varies by</span><b>${w.spread === undefined ? "–" : `± ${w.spread}°`}</b></div></div>`;
      if (w.spread === undefined) html += `<div class="small muted">Three or more, in different directions, also say how much it varies: metal pulls a compass one way in the north and another in the south.</div>`;
      const fix = compass.on && w.checks > 1 && Math.abs(w.mean + prefs.correction) >= 1, sure = w.accuracy === undefined ? null : [...$("h-sure").options].find((o) => +o.value >= w.accuracy)?.value;
      html += `<div class="row">${fix ? `<button data-fix="${-w.mean}">Correct the compass by ${-w.mean > 0 ? "+" : ""}${-w.mean}°</button>` : ""}${sure && sure !== $("h-sure").value ? `<button data-sure="${sure}">Take new bearings as ± ${sure}°</button>` : ""}</div>`;
    }
    patch($("k-result"), html);
    patch($("k-list"), judged.rows.slice(0, 10).map((c) => `<li><span><b>${esc(c.label || `${Math.round(c.true)}°`)}</b> ${apart(c.error)}
      <span class="small muted">${Math.round(c.true)}°, read ${whole(c.measured - c.correction)}° · ${WAYS[c.by]} · ${sdrboxWhen(c.time)}</span></span>
      <button class="small" data-drop="${c.id}" aria-label="Forget this check">×</button></li>`).join("") || `<li><span class="empty">None yet.</span></li>`);
  }
  $("k-loud").onclick = (e) => { const b = e.target.dataset.loud; if (b) compare(+b); };
  $("k-result").onclick = (e) => {
    const {fix, sure} = e.target.dataset;
    if (fix) { prefs.correction = +fix; save(); byCompass(); compassSays(); say("k-info", `The compass is corrected by ${prefs.correction > 0 ? "+" : ""}${prefs.correction}° from now on.`); }
    else if (sure) { prefs.sure = $("h-sure").value = sure; save(); say("k-info", `New bearings of a hunt are taken as ± ${sure}°.`); }
    else return;
    checks();
  };
  $("k-list").onclick = async (e) => {
    const id = e.target.dataset.drop;
    if (!id) return;
    try { judged = await ask(`/api/point/check/${id}`, {method: "DELETE"}); checks(); } catch (err) { say("k-info", err.message, true); }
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
  $("p-now").onclick = (e) => {
    const [freq, width] = (e.target.dataset.signal || "").split("|").map(Number);
    if (!freq || sweep) return;
    prefs.freq = freq / 1e6; prefs.width = width; save(); settings(); forgetTrace(); follow(); radios(); restart();
  };
  for (const [id, key, lo, hi] of [["p-dish", "dish", 0, 1000], ["p-lift", "lift", -60, 60]]) {
    $(id).value = prefs[key] || "";
    $(id).onchange = (e) => { prefs[key] = Math.min(hi, Math.max(lo, parseFloat(e.target.value) || 0)); e.target.value = prefs[key] || ""; save(); byCompass(); follow(); draw(); };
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
    if (sat.signals?.length) html += `<div class="row small" style="margin-top:6px">Listen to ${sat.signals.map((g) => `<button class="small" data-signal="${g.freq}|${g.width}" aria-pressed="${Math.abs(g.freq - prefs.freq * 1e6) < 1e3 && prefs.width === g.width}">${esc(g.name)}, ${+(g.freq / 1e6).toFixed(4)} MHz</button>`).join(" ")}</div>`;
    if (beam()) html += `<div class="small muted">A dish of ${prefs.dish} cm has a beam of ${beam().toFixed(0)}° here. Within ${within().toFixed(0)}° of the satellite it loses less than 1 dB.</div>`;
    if (sat.age_days > OLD_DAYS) html += `<div class="note warn">The orbit is ${Math.round(sat.age_days)} days old: the satellite may come some seconds earlier or later than this. The box reads new ones when it is online.</div>`;
    if (Math.abs(skew) > 3000) html += `<div class="note warn">The clocks of this phone and the box are ${Math.round(Math.abs(skew) / 1000)} s apart. This page goes by the box's: check it when the box has no internet.</div>`;
    patch($("p-now"), html);
  }

  // ---- where the person is ----
  function stand(to, text) {
    place = to;
    say("w-info", text || "");
    refresh().then(() => {
      passes = null;
      if (mode === "sat") { loadPasses(); if (sat) pick(sat.name); } else sat = null;
      seen();
    });
  }
  // What is drawn from the place and the time: the hunt's distances and what to aim at.
  const seen = () => { if (fox) hunt(); else choices(); };
  function whereabouts() {
    const me = here();
    if (!$("w-info").classList.contains("err")) say("w-info", !me ? box?.why || "" : `${me.where === "box" ? "At the box" : me.where === "phone" ? "This phone's position" : "Typed"}: ${sdrboxPlace.locator(me.lat, me.lon)} (${me.lat.toFixed(4)}, ${me.lon.toFixed(4)}).`);
    $("w-box").disabled = !box?.home;
  }
  // A permission prompt or a slow phone fix can outlive a manual choice.
  let placeRequest = 0;
  $("w-box").onclick = () => { placeRequest++; $("w-typed").value = ""; stand(null); };
  $("w-typed").oninput = () => { placeRequest++; };
  $("w-phone").onclick = async () => {
    const request = ++placeRequest;
    $("w-phone").disabled = true;
    say("w-info", "Waiting for this phone's position…");
    try {
      const {latitude, longitude, accuracy} = (await sdrboxLocation.current()).coords;
      if (request !== placeRequest) return;
      $("w-typed").value = "";
      stand({lat: +latitude.toFixed(6), lon: +longitude.toFixed(6), where: "phone"});
      if (accuracy > 100) say("w-info", `Only known to about ${units.near(accuracy)}. Wait for a better fix before you save a bearing.`, true);
    } catch (e) {
      if (request === placeRequest) say("w-info", e.message + " Choose At the box or type a locator or coordinates.", true);
    } finally { $("w-phone").disabled = false; }
  };
  $("w-typed").onchange = (e) => {
    const spot = sdrboxPlace.parse(e.target.value);
    if (!spot) { if (e.target.value.trim()) say("w-info", "Not a place. Try JN36, or 46.5, 7.0.", true); return; }
    stand({lat: spot[0], lon: spot[1], where: "typed"});
  };

  // ---- modes, and what comes from the box ----
  function panes() {
    for (const p of document.querySelectorAll(".pane")) p.hidden = p.dataset.pane !== mode;
    $("mode").classList.toggle("check", mode === "check");
    for (const b of document.querySelectorAll("[data-mode]")) b.setAttribute("aria-pressed", String(b.dataset.mode === mode));
    const steady = prefs.signal === "pulsed" ? "with a fixed gain, slowly enough that every direction hears a few pulses." : "with a fixed gain and a signal that stays on: a beacon, a repeater or a broadcast station.";
    $("s-how").textContent = compass.on ? `Turn once around in ${prefs.signal === "pulsed" ? "two minutes" : "about a minute"}, ${steady}` : `Stop at each step and tap the large button, ${steady}`;
    $("s-step-l").hidden = compass.on; $("s-turns-l").hidden = !compass.on;
    $("s-step").disabled = $("s-name").disabled = $("s-turns").disabled = !!sweep;
    halfSweep();
    for (const id of ["a-what", "a-typed", "a-tune"]) $(id).disabled = mode === "sat";
    if (mode === "sat") say("a-info", "The antenna is guided to the satellite.");
  }
  function setMode(to) {
    if (sweep) { say("act-why", "Finish or cancel the sweep first.", true); return; }
    mode = prefs.mode = to; save();
    panes(); draw();
    if (mode === "sat") { follow(); if (!passes) loadPasses(); } else aimed();
    if (mode === "sweep") result();
  }
  document.querySelector(".tabs").onclick = (e) => { if (e.target.dataset.mode) setMode(e.target.dataset.mode); };

  let lost = false;  // the box did not answer the last time, and the page says so
  async function refresh() {
    let got;
    try { got = await ask(from("/api/point")); } catch (e) { say("w-info", e.message, true); lost = true; return; }
    if (lost) { lost = false; say("w-info", ""); }
    box = got;
    skew = got.time * 1000 - Date.now();
    units.use(got.units);
    $("demo-tag").hidden = !got.demo;
    if (compared) compared = got.sweeps.find((s) => s.id === compared.id) || null;
    judged = got.checks || judged;  // an older recording of the box has none
    whereabouts(); saved(); checks(); draw();
  }

  // A link can bring the frequency, a satellite, a hunt or a direction with it.
  function fromLink() {
    if (location.search.length > 1024) return;
    const q = new URLSearchParams(location.search), f = parseFloat(q.get("freq"));
    if (f > 0 && f < 7e9) prefs.freq = f > 1e5 ? f / 1e6 : f;
    if (q.get("radio")) prefs.radio = q.get("radio").slice(0, 80);
    if (/^[A-Za-z0-9][\w.-]{0,39}$/.test(q.get("hunt") || "")) { prefs.hunt = q.get("hunt"); mode = "hunt"; }
    const w = parseFloat(q.get("width"));
    if ([...$("m-width").options].some((o) => +o.value === w)) prefs.width = w;
    if (["hunt", "sweep", "sat", "check"].includes(q.get("mode"))) mode = q.get("mode");
    if (q.get("sat")) mode = "sat";
    const b = parseFloat(q.get("bearing"));
    if (Number.isFinite(b) && Math.abs(b) <= 360) { $("a-typed").value = whole(b); return {sat: q.get("sat"), aim: true}; }
    return {sat: q.get("sat")};
  }

  fetch("/api/auth").then((r) => r.json()).then((a) => { $("logout").hidden = !a.required; }).catch(() => {});
  $("logout").onclick = async () => { stop("Logged out."); try { await api("/api/logout", {method: "POST"}); } catch { /* the form shows */ } $("login").hidden = false; };

  let timers = [], tried = 0;
  async function begin() {
    timers.forEach(clearInterval);
    // The box reads its whole reception for these, which can take long: nothing waits for them.
    ask("/api/point/aims").then((a) => { aims = a; seen(); }).catch(() => {});
    await Promise.all([refresh(), radios(), loadHunt(prefs.hunt)]);
    seen();  // the hunt may have come before the place it is seen from
    if (link?.aim) { $("a-what").value = "typed"; aimed(); }
    if (link?.sat) await pick(link.sat);
    link = null;
    setMode(mode);
    timers = [
      setInterval(() => { if (!document.hidden && !sweep) refresh().then(seen); }, 60000),  // the sun moves, rises and sets
      setInterval(() => {
        if (outbox.length && Date.now() - tried > 10000) { tried = Date.now(); send(); }
        if (document.hidden) return;
        if (mode === "sat") { follow(); passList(); draw(); if (Date.now() - passAt > 300000) loadPasses(); }
        else if (mode !== "sweep" && trace.length) draw();  // what was heard fades
      }, 1000),
    ];
  }
  let link = fromLink();
  $("h-name").value = prefs.hunt || "fox";
  $("c-mount").value = prefs.mount;
  $("s-step").value = prefs.step; $("s-turns").value = prefs.turns;
  $("h-sure").value = prefs.sure;
  keepOutbox();
  settings(); panes(); draw();
  bindDashboardLogin(begin);
  begin();

  // For the browser tests.
  window.sdrpoint = {state: () => ({bearing, tilt, mode, cur, sat, aim: target(), place: here(), sweep, shown, trace: recent().length, outbox, prefs: {...prefs}})};
})();
