// Replays a recorded sdrbox session in the real dashboard page.
//
// tools/make_site.py records `sdrbox serve --simulate demo` (data/dashboard.json:
// what each /api/ URL answered, every 1.5 s) and puts this script in front of
// the dashboard's own. Here fetch() answers /api/ requests from the recording
// at the replay clock; buttons that would change something only say so.
"use strict";
(() => {
  const DATA = "../data/dashboard.json";
  const realFetch = window.fetch.bind(window);
  const recording = realFetch(DATA).then((r) => r.json());
  const started = performance.now();
  let speed = 1, paused = false, pausedAt = 0, offset = 0;

  // Every panel draws at once (the live dashboard draws only the ones on screen).
  window.SDRBOX_EAGER = true;
  // Page tabs link to the copies of the page (track.html ...), not to /track.
  window.SDRBOX_REPLAY = true;

  // No server-sent events: the dashboard falls back to asking every 2 s.
  try { delete window.EventSource; } catch (e) { /* read-only in some browsers */ }
  window.EventSource = undefined;

  function clock(rec) {
    const span = rec.frames[rec.frames.length - 1].t + 1.5;
    const t = paused ? pausedAt : ((performance.now() - started) / 1000) * speed + offset;
    return t % span;
  }

  // Frames keep only the answers that changed: take the newest one at or before t.
  function lookup(rec, url) {
    const t = clock(rec), path = url.split("?")[0];
    let i = rec.frames.length - 1;
    while (i > 0 && rec.frames[i].t > t) i--;
    for (let k = i; k >= 0; k--) if (url in rec.frames[k].get) return rec.frames[k].get[url];
    if (url in rec.once) return rec.once[url];
    // A whole-recording waterfall would give the wrong time scale for a zoom.
    if (path.endsWith("/waterfall") && /[?&](start|seconds)=/.test(url)) return undefined;
    // Another place's terrain or another filter would be a wrong answer here.
    if (path.startsWith("/api/reception")) return undefined;
    // Same path, other query (message filters, log lengths): the closest we have.
    for (let k = i; k >= 0; k--) {
      for (const u of Object.keys(rec.frames[k].get)) if (u.split("?")[0] === path) return rec.frames[k].get[u];
    }
    for (const u of Object.keys(rec.once)) if (u.split("?")[0] === path) return rec.once[u];
    return undefined;
  }

  const json = (body, status = 200) => new Response(JSON.stringify(body), {status, headers: {"Content-Type": "application/json"}});

  window.fetch = async (input, init = {}) => {
    const url = typeof input === "string" ? input : input.url;
    if (!url.startsWith("/api/")) return realFetch(input, init);
    const rec = await recording;
    if ((init.method || "GET").toUpperCase() !== "GET") {
      notice();
      return json({detail: "This is a recorded demo: buttons do not change anything here."}, 403);
    }
    const body = lookup(rec, url);
    return body === undefined || body === null ? json({detail: "not in this recording"}, 404) : json(body);
  };

  function notice() {
    const n = document.getElementById("replay-notice");
    if (!n) return;
    n.hidden = false;
    clearTimeout(notice.timer);
    notice.timer = setTimeout(() => { n.hidden = true; }, 4000);
  }

  // A bar above the dashboard: what this is, pause and speed, the way back.
  document.addEventListener("DOMContentLoaded", async () => {
    const bar = document.createElement("div");
    bar.style.cssText = "display:flex;gap:12px;align-items:center;flex-wrap:wrap;padding:8px 24px;background:#2457c5;color:#fff;font:13px system-ui,sans-serif";
    bar.innerHTML = `<b>Replay</b><span>A recorded session of <code>sdrbox serve --simulate demo</code>: simulated radios, made-up places.</span>
      <span style="flex:1"></span><span id="replay-clock"></span>
      <button id="replay-pause" style="font:inherit;padding:2px 10px;border-radius:5px;border:0;cursor:pointer">Pause</button>
      <select id="replay-speed" style="flex:none;font:inherit;border-radius:5px;border:0;padding:2px 4px"><option value="1">1×</option><option value="2">2×</option><option value="4">4×</option></select>
      <a href="../index.html" style="color:#fff">All demos</a>
      <span id="replay-notice" hidden style="background:#fff;color:#1d2330;padding:2px 8px;border-radius:5px">Read-only replay: nothing changes.</span>`;
    document.body.prepend(bar);
    const rec = await recording;
    const span = rec.frames[rec.frames.length - 1].t + 1.5;
    document.getElementById("replay-pause").onclick = (e) => {
      if (paused) { offset = pausedAt - ((performance.now() - started) / 1000) * speed; paused = false; e.target.textContent = "Pause"; }
      else { pausedAt = clock(rec); paused = true; e.target.textContent = "Play"; }
    };
    document.getElementById("replay-speed").onchange = (e) => {
      const t = clock(rec);
      speed = Number(e.target.value);
      offset = t - ((performance.now() - started) / 1000) * speed;
    };
    setInterval(() => {
      document.getElementById("replay-clock").textContent = `${clock(rec).toFixed(0)} s / ${span.toFixed(0)} s`;
      const live = document.getElementById("live");
      if (live && live.textContent !== "replay") { live.textContent = "replay"; live.classList.add("on"); }
    }, 500);
    // Links to /api/ files (CSV export) have nothing behind them here.
    document.addEventListener("click", (e) => {
      const a = e.target.closest && e.target.closest("a[href^='/api/']");
      if (a) { e.preventDefault(); notice(); }
    }, true);
  });
})();
