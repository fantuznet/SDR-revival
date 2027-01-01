// Replays a recorded sdrbox session in the real dashboard page.
//
// tools/site_record.py records `sdrbox serve --simulate demo` (data/dashboard.json:
// what each /api/ URL answered, every 1.5 s) and tools/make_site.py puts this
// script in front of the dashboard's own. Here fetch() answers /api/ requests
// from the recording at the replay clock, EventSource plays the recorded live
// spectrum, and the clock reads the time of the recording. The self-tests give
// their recorded answer; buttons that would change something only say so.
"use strict";
(() => {
  const DATA = "../data/dashboard.json";
  const realFetch = window.fetch.bind(window);
  // ?capture=coverage-0: the 3D reception map alone, with what a real antenna
  // heard (tools/site_real.py), in place of the simulated receptions.
  const capture = new URLSearchParams(location.search).get("capture")?.match(/^coverage-\d$/)?.[0];
  const real = capture ? realFetch(`../data/${capture}.json`).then((r) => r.json()) : null;
  const recording = realFetch(DATA).then((r) => r.json()).then(async (rec) => {
    if (!real) return rec;
    const {answers} = await real, ours = (url) => url.startsWith("/api/reception");
    for (const part of [rec.once, ...rec.frames.map((f) => f.get)])
      for (const url of Object.keys(part)) if (ours(url)) delete part[url];
    rec.real = answers;
    return rec;
  });
  // Asked for, but not in the recording: the browser test reads this list.
  const missing = window.SDRBOX_MISSING = new Set();

  // Every panel draws at once (the live dashboard draws only the ones on screen).
  window.SDRBOX_EAGER = true;
  // Page tabs link to the copies of the page (track.html ...), not to /track.
  window.SDRBOX_REPLAY = true;

  // ---- the replay clock: seconds since the recording began ----
  const RealDate = Date;
  const started = performance.now();
  let speed = 1, paused = false, pausedAt = 0, offset = 0;
  const elapsed = () => paused ? pausedAt : ((performance.now() - started) / 1000) * speed + offset;
  const spanOf = (rec) => rec.frames[rec.frames.length - 1].t + 1.5;

  // "3 minutes ago" must stay true months later: the page's clock runs on from
  // the moment of the recording (make_site.py writes it into the page).
  const epoch = Number(window.SDRBOX_RECORDED) || RealDate.now() / 1000;
  const now = () => Math.round((epoch + elapsed()) * 1000);
  window.Date = new Proxy(RealDate, {
    construct: (target, args) => args.length ? new target(...args) : new target(now()),
    apply: () => new RealDate(now()).toString(),
    get: (target, key) => key === "now" ? now : target[key],
  });

  // The recording starts over at its end while the clock goes on: times inside
  // the recording move along, older ones stay.
  function moved(value, from, to, by) {
    if (typeof value === "number") return value >= from && value <= to ? value + by : value;
    if (Array.isArray(value)) return value.map((v) => moved(v, from, to, by));
    if (value && typeof value === "object") {
      const out = {};
      for (const k of Object.keys(value)) out[k] = moved(value[k], from, to, by);
      return out;
    }
    return value;
  }

  // Frames keep only the answers that changed: take the newest one at or before t.
  function lookup(rec, url) {
    const span = spanOf(rec), at = elapsed(), t = at % span, path = url.split("?")[0];
    const live = (v) => at < span ? v : moved(v, rec.started - 5, rec.started + span + 5, Math.floor(at / span) * span);
    if (rec.real && path in rec.real) return rec.real[path];
    let i = rec.frames.length - 1;
    while (i > 0 && rec.frames[i].t > t) i--;
    for (let k = i; k >= 0; k--) if (url in rec.frames[k].get) return live(rec.frames[k].get[url]);
    if (url in rec.once) return rec.once[url];
    // A whole-recording waterfall would give the wrong time scale for a zoom.
    if (path.endsWith("/waterfall") && /[?&](start|seconds)=/.test(url)) return undefined;
    // Another place's terrain, another sender or filter would be a wrong answer here.
    if (path.startsWith("/api/reception") || path.startsWith("/api/point/pass") || path === "/api/satplan/pass" || path.startsWith("/api/tracks/")) return undefined;
    // Same path, other query (message filters, log lengths): the closest we have.
    for (let k = i; k >= 0; k--) {
      for (const u of Object.keys(rec.frames[k].get)) if (u.split("?")[0] === path) return live(rec.frames[k].get[u]);
    }
    for (const u of Object.keys(rec.once)) if (u.split("?")[0] === path) return rec.once[u];
    return undefined;
  }

  const json = (body, status = 200) => new Response(JSON.stringify(body), {status, headers: {"Content-Type": "application/json"}});

  window.fetch = async (input, init = {}) => {
    const url = typeof input === "string" ? input : input.url;
    if (!url.startsWith("/api/")) return realFetch(input, init);
    // Street maps: a box keeps the tiles it fetched; here the browser asks for them.
    const tile = url.match(/^\/api\/basemap\/(\d+\/\d+\/\d+)$/);
    if (tile) return realFetch(`https://tile.openstreetmap.org/${tile[1]}.png`).catch(() => new Response(null, {status: 204}));
    const rec = await recording;
    if ((init.method || "GET").toUpperCase() !== "GET") {
      const path = url.split("?")[0], demo = path.match(/^\/api\/invent\/([^/]+)\/demo$/);
      const answer = demo ? await experiment(decodeURIComponent(demo[1])) : rec.posts[path];
      if (answer) { notice("Recorded answer of this self-test."); return json(answer); }
      notice();
      return json({detail: "This is a recorded demo: buttons do not change anything here."}, 403);
    }
    // Large answers are files of their own, read by the page that asks for them.
    if (!real && url in (rec.files || {})) return realFetch(`../data/${rec.files[url]}`);
    const body = lookup(rec, url);
    if (body === null) return new Response(null, {status: 204});
    if (body !== undefined) return json(body);
    missing.add(url);
    return json({detail: "not in this recording"}, 404);
  };

  // The Lab's experiments: the same results as on the experiments page.
  async function experiment(name) {
    const all = await (await realFetch("../data/inventions.json")).json();
    const e = all.find((x) => x.name === name);
    return e?.result && {name, how: "demo", ok: e.result.ok !== false, seconds: e.seconds, warnings: [], result: e.result, time: now() / 1000};
  }

  // Server-sent events: only the live spectrum. Without the status stream the
  // dashboard asks every 2 s, which is what the recording answers.
  class Stream extends EventTarget {
    constructor(url) {
      super();
      this.url = url; this.readyState = 0; this.onerror = null;
      setTimeout(() => this.open(url), 0);
    }
    async open(url) {
      const rec = await recording;
      if (this.readyState === 2) return;
      if (!url.startsWith("/api/spectrum/stream") || !rec.spectrum.start) {
        this.readyState = 2;
        const e = new Event("error");
        this.dispatchEvent(e);
        if (this.onerror) this.onerror(e);
        return;
      }
      // The simulated box draws the same made-up band wherever it is tuned.
      const q = new URLSearchParams(url.split("?")[1]);
      const head = {...rec.spectrum.start, label: (q.get("source") || "").split(":")[1] || rec.spectrum.start.label};
      if (Number(q.get("freq"))) head.frequency = Number(q.get("freq"));
      if (Number(q.get("rate"))) head.sample_rate = Number(q.get("rate"));
      this.readyState = 1;
      this.say("start", head);
      let k = 0;
      this.timer = setInterval(() => {
        if (paused || document.hidden) return;
        const row = rec.spectrum.rows[k % rec.spectrum.rows.length];
        this.say("row", {...row, t: k / head.fps});
        k++;
      }, 1000 / head.fps);
    }
    say(type, data) { this.dispatchEvent(new MessageEvent(type, {data: JSON.stringify(data)})); }
    close() { this.readyState = 2; clearInterval(this.timer); }
  }
  Object.assign(Stream, {CONNECTING: 0, OPEN: 1, CLOSED: 2});
  window.EventSource = Stream;

  function notice(text = "Read-only replay: nothing changes.") {
    const n = document.getElementById("replay-notice");
    if (!n) return;
    n.textContent = text;
    n.hidden = false;
    clearTimeout(notice.timer);
    notice.timer = setTimeout(() => { n.hidden = true; }, 4000);
  }

  // A bar above the dashboard: what this is, pause and speed, the way back.
  document.addEventListener("DOMContentLoaded", async () => {
    const bar = document.createElement("div");
    const project = '<a href="https://github.com/fantuznet/SDR-revival" style="color:#fff">GitHub</a>';
    bar.id = "replay-bar";
    bar.style.cssText = "display:flex;gap:6px 12px;align-items:center;flex-wrap:wrap;padding:8px 24px;background:#2457c5;color:#fff;font:13px system-ui,sans-serif";
    bar.innerHTML = `<b>Simulated replay</b><span>The real dashboard on simulated radios: made-up traffic, names and places.</span>
      <span style="flex:1"></span><span id="replay-notice" hidden style="background:#fff;color:#1d2330;padding:2px 8px;border-radius:5px"></span>
      <span id="replay-clock"></span>
      <button id="replay-pause" style="font:inherit;padding:2px 10px;border-radius:5px;border:0;cursor:pointer">Pause</button>
      <select id="replay-speed" aria-label="Replay speed" style="flex:none;font:inherit;border-radius:5px;border:0;padding:2px 4px"><option value="1">1×</option><option value="2">2×</option><option value="4">4×</option></select>
      <a href="../index.html" style="color:#fff">All demos</a>${project}`;
    if (real) {
      bar.style.background = "#12805c";
      bar.innerHTML = `<b>Real capture</b><span style="flex:1 1 300px"></span><a href="../measured.html#coverage" style="color:#fff">Back to the measurements</a>${project}`;
      const style = document.createElement("style");
      // The land, the levels, the times and the single flights are not in the file: nothing that needs them.
      style.textContent = `[id^="p-"]:not(#p-3d-reception-map), nav, #r3-controls, #r3-colour-box, #r3-live-box, #r3-day-box, #r3-land-box, #r3-point, #r3-chapters, #r3-look, #r3-bars,
        #r3-helper, #r3-plan, #r3-manage, #r3-paths, #r3-trend, #r3-now, #r3-judged, #r3-notes a, body > header, h3:has(+ #r3-paths), h3:has(+ #r3-helper) { display: none !important; }`;
      document.head.append(style);
      document.body.prepend(bar);
      bar.children[1].textContent = (await real).about;
      return;
    }
    if (document.getElementById("clock") && document.getElementById("saver")) {
      // The touch screen fills the window: the bar goes above it, not into it.
      const style = document.createElement("style");
      style.textContent = `#replay-bar button, #replay-bar select { min-height: 0; color: #1d2330; background: #fff; }
        #replay-bar span:nth-of-type(1) { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        #replay-bar { flex-wrap: nowrap !important; } #replay-bar > * { flex: none; } #replay-bar span:nth-of-type(1) { flex: 0 1 auto; }
        @media (max-width: 600px) { #replay-bar span:nth-of-type(1) { display: none; } }
        #replay-notice { position: fixed; top: 42px; left: 6px; z-index: 1000; }
        @media (max-width: 520px) {
          #replay-bar { display: grid !important; grid-auto-flow: column; grid-template-rows: 1fr 1fr;
            padding: 0 6px !important; gap: 0 6px !important; font-size: 12px !important; }
          #replay-bar span:nth-of-type(2) { display: none; }
          #replay-bar button, #replay-bar select { grid-row: span 2; }
        }
        body { position: relative; height: calc(100% - 40px) !important; }
        .map-wrap { height: calc(100vh - var(--bar) - var(--nav) - 68px) !important; }`;
      document.head.append(style);
      bar.style.height = "40px";
      bar.style.overflow = "hidden";
      document.body.before(bar);
    } else document.body.prepend(bar);
    const rec = await recording;
    const span = spanOf(rec);
    document.getElementById("replay-pause").onclick = (e) => {
      if (paused) { offset = pausedAt - ((performance.now() - started) / 1000) * speed; paused = false; e.target.textContent = "Pause"; }
      else { pausedAt = elapsed(); paused = true; e.target.textContent = "Play"; }
    };
    document.getElementById("replay-speed").onchange = (e) => {
      const t = elapsed();
      speed = Number(e.target.value);
      offset = t - ((performance.now() - started) / 1000) * speed;
    };
    setInterval(() => {
      document.getElementById("replay-clock").textContent = `${(elapsed() % span).toFixed(0)} s / ${span.toFixed(0)} s`;
      const live = document.getElementById("live");
      if (live && live.textContent !== "replay") { live.textContent = "replay"; live.classList.add("on"); }
    }, 500);
    // The live spectrum starts by itself once its panel knows the radios.
    const go = setInterval(() => {
      const b = document.getElementById("sp-go");
      if (!b || b.disabled || !b.offsetParent) return;
      clearInterval(go);
      if (b.textContent === "Start") b.click();
    }, 400);
    setTimeout(() => clearInterval(go), 20000);
  });

  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a[href^='/']");
    if (!a) return;
    const [, page, rest] = a.getAttribute("href").match(/^\/([a-z]*)(.*)$/);
    e.preventDefault();
    // Links to /api/ files (CSV export) have nothing behind them here; links to
    // the box's pages lead to their copies.
    if (page === "api") { notice(); return; }
    location.assign((page || "index") + ".html" + rest);
  }, true);
})();
