// Live spectrum panel: the power spectrum of a free radio (or a recording,
// or a simulated band) with a scrolling waterfall under it. Rows arrive as
// server-sent events from /api/spectrum/stream (sdrdsp spectrum on the box).
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Live spectrum</h2>
    <div class="card" id="sp-card">
      <div class="row" style="margin-top:0;align-items:center;gap:8px;flex-wrap:wrap">
        <select id="sp-source" title="A radio no station uses, or a recording" style="flex:2;min-width:160px"></select>
        <label class="small">MHz <input id="sp-freq" type="number" step="0.001" style="width:110px" title="Centre frequency"></label>
        <select id="sp-rate" title="Sample rate = width shown" style="flex:0 0 auto"></select>
        <select id="sp-bins" title="FFT size" style="flex:0 0 auto"></select>
        <button class="primary" id="sp-go">Start</button>
        <button id="sp-stop" disabled>Stop</button>
        <label class="small" title="Keep the strongest level of each bin"><input type="checkbox" id="sp-peak"> peak hold</label>
      </div>
      <div class="muted small" id="sp-info" style="margin-top:6px">Pick a radio no station is using, or a recording, and press Start.</div>
      <div style="position:relative;margin-top:8px" id="sp-wrap">
        <canvas id="sp-trace" width="1024" height="160" style="width:100%;height:160px;display:block;border-radius:6px 6px 0 0;background:#0b0e13"></canvas>
        <canvas id="sp-wf" width="1024" height="260" hidden style="width:100%;height:260px;display:block;border-radius:0 0 6px 6px;background:#000;image-rendering:pixelated"></canvas>
        <div id="sp-cursor" class="small" style="position:absolute;top:4px;right:8px;color:#cfd6e4;pointer-events:none"></div>
      </div>
      <div class="muted small" id="sp-axis" style="display:flex;justify-content:space-between"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const RATES = [0.25e6, 1.024e6, 2.048e6, 2.4e6, 2.5e6, 5e6, 8e6, 10e6, 20e6];
  const ramp = Array.from({length: 256}, (_, i) => {
    const x = i / 255;
    return [Math.round(255 * Math.min(1, Math.max(0, 1.6 * x - 0.4))),
            Math.round(255 * Math.min(1, Math.max(0, 1.3 * x - 0.05))),
            Math.round(255 * Math.min(1, Math.max(0, x < 0.5 ? 0.25 + x : 1.4 - 1.4 * x)))];
  });
  let sources = null, es = null, head = null, peak = null, last = null, wanted = false, started = false;
  // A receiver chosen on Overview preselects the source, never starts it.
  let requested = null;
  if (location.hash.startsWith("#p-live-spectrum?")) {
    requested = new URLSearchParams(location.hash.slice("#p-live-spectrum?".length)).get("radio");
    history.replaceState(null, "", "#p-live-spectrum");
  }

  const mhz = (f) => (f / 1e6).toFixed(3);
  const sel = () => {
    const v = $("sp-source").value, [kind, ...rest] = v.split(":"), ref = rest.join(":");
    if (!sources) return null;
    return kind === "device" ? {kind, item: sources.devices.find((d) => d.name === ref), v}
      : {kind, item: sources.captures.find((c) => c.id === ref), v};
  };

  async function loadSources() {
    let r;
    try { r = await api("/api/spectrum/sources"); } catch (e) { return; }  // login form shown
    if (!r.ok) return;
    sources = await r.json();
    const keep = $("sp-source").value;
    const dev = sources.devices.map((d) => `<option value="device:${esc(d.name)}" ${d.ok ? "" : "disabled"} title="${esc(d.why || "")}">` +
      `${esc(d.name)} (${esc(d.driver)})${d.ok ? (d.station ? " · " + esc(d.station) : "") : " · " + esc(d.why)}</option>`).join("");
    const caps = sources.captures.map((c) => `<option value="capture:${esc(c.id)}">${esc(c.name)} · ${mhz(c.frequency || 0)} MHz</option>`).join("");
    sdrbox.patch($("sp-source"), (dev ? `<optgroup label="Radios${sources.simulated ? " (simulated)" : ""}">${dev}</optgroup>` : "") +
      (caps ? `<optgroup label="Recordings">${caps}</optgroup>` : ""));
    if (requested) {
      const radio = sources.devices.find((d) => d.name === requested);
      if (radio?.ok) {
        $("sp-source").value = "device:" + radio.name;
        requested = null;
        info("Press Start to view the selected radio.");
        pickDefaults();
      } else {
        // Do not quietly offer to start some other radio.
        $("sp-source").selectedIndex = -1;
        info((radio?.why || "Requested radio unavailable") + ". Choose another source or free the radio.", true);
      }
    } else if (keep && [...$("sp-source").options].some((o) => o.value === keep && !o.disabled)) $("sp-source").value = keep;
    else {
      const first = [...$("sp-source").options].find((o) => !o.disabled);
      if (first) $("sp-source").value = first.value;
      pickDefaults();
    }
    if (!$("sp-bins").options.length) {
      $("sp-bins").innerHTML = sources.bins.map((b) => `<option value="${b}">${b} bins</option>`).join("");
      $("sp-bins").value = "1024";
    }
    $("sp-go").disabled = !$("sp-source").value;
  }

  function pickDefaults() {
    const s = sel();
    const isDev = s && s.kind === "device";
    $("sp-freq").disabled = $("sp-rate").disabled = !isDev;
    if (!s || !s.item) return;
    if (isDev) {
      $("sp-freq").value = (s.item.freq / 1e6).toFixed(3);
      const rates = [...new Set([...(s.item.rates || RATES), s.item.rate])].sort((a, b) => a - b);  // the radio's own rates
      $("sp-rate").innerHTML = rates.map((r) => `<option value="${r}">${(r / 1e6).toFixed(3).replace(/\.?0+$/, "")} MS/s</option>`).join("");
      $("sp-rate").value = String(s.item.rate);
    } else {
      $("sp-freq").value = ((s.item.frequency || 0) / 1e6).toFixed(3);
      $("sp-rate").innerHTML = `<option>${((s.item.sample_rate || 0) / 1e6).toFixed(3)} MS/s</option>`;
    }
  }

  function info(text, err) {
    $("sp-info").innerHTML = err ? `<span class="err" style="margin:0">${esc(text)}</span>` : esc(text);
  }

  function stop(msg) {
    wanted = false;
    if (es) { es.close(); es = null; }
    $("sp-stop").disabled = true; $("sp-go").textContent = "Start";
    if (msg) info(msg);
  }

  async function start() {
    const s = sel(); if (requested || !s?.item) return;
    if (es) { es.close(); es = null; }
    const q = new URLSearchParams({source: s.v, bins: $("sp-bins").value, fps: "10"});
    if (s.kind === "device") {
      q.set("freq", String(Math.round(parseFloat($("sp-freq").value) * 1e6)));
      q.set("rate", $("sp-rate").value);
    }
    wanted = true; peak = null; head = null;
    $("sp-stop").disabled = false; $("sp-go").textContent = "Retune";
    info("starting…");
    const url = "/api/spectrum/stream?" + q;
    es = new EventSource(url);
    es.addEventListener("start", (e) => { head = JSON.parse(e.data); setup(); });
    es.addEventListener("row", (e) => { if (head) draw(JSON.parse(e.data)); });
    es.addEventListener("end", (e) => { const d = JSON.parse(e.data); stop(`Stopped: ${d.reason}.`); loadSources(); });
    es.addEventListener("error", async (e) => {
      if (e.data) { stop(); info(JSON.parse(e.data).error, true); return; }
      if (!wanted) return;
      if (es && es.readyState === EventSource.CLOSED) {
        stop();
        const r = await api(url + "&once=1").catch(() => null);
        let why = "the view stopped";
        if (r && !r.ok) { try { why = (await r.json()).detail; } catch { /* keep */ } }
        info(why, true); loadSources();
      }
    });
  }

  // Before the first Start: a short hint on the trace instead of 420 px of black.
  function placeholder() {
    const tr = $("sp-trace"), c = tr.getContext("2d");
    if (tr.clientWidth) tr.width = tr.clientWidth;  // 1:1 pixels: the text is not stretched
    c.fillStyle = "#0b0e13"; c.fillRect(0, 0, tr.width, tr.height);
    c.fillStyle = "#8a93a6"; c.textAlign = "center"; c.textBaseline = "middle";
    c.font = "14px system-ui, sans-serif";
    c.fillText("Pick a radio and press Start", tr.width / 2, tr.height / 2);
    c.textAlign = "start"; c.textBaseline = "alphabetic";
  }

  function setup() {
    const wf = $("sp-wf"), tr = $("sp-trace");
    wf.hidden = false; started = true;
    wf.width = tr.width = head.bins;
    const ctx = wf.getContext("2d"); ctx.fillStyle = "#000"; ctx.fillRect(0, 0, wf.width, wf.height);
    const lo = head.frequency - head.sample_rate / 2, hi = head.frequency + head.sample_rate / 2;
    $("sp-axis").innerHTML = `<span>${mhz(lo)} MHz</span><span>${mhz(head.frequency)} MHz</span><span>${mhz(hi)} MHz</span>`;
    const what = head.source === "simulated" ? "simulated band" : head.source === "recording" ? "recording, looped" : "radio";
    info(`${head.label} · ${mhz(head.frequency)} MHz · ${(head.sample_rate / 1e6).toFixed(3)} MS/s · ` +
         `${head.bins} bins (${(head.sample_rate / head.bins / 1e3).toFixed(2)} kHz) · ${head.fps} rows/s · ${what}`);
  }

  function markers() {
    const s = sources && head && sources.devices.find((d) => d.name === head.label);
    return s ? s.stations : [];
  }

  function draw(row) {
    const bytes = Uint8Array.from(atob(row.data), (c) => c.charCodeAt(0));
    const n = bytes.length, wf = $("sp-wf"), ctx = wf.getContext("2d");
    // Waterfall: shift everything down one row, the new one goes on top.
    ctx.drawImage(wf, 0, 0, n, wf.height - 1, 0, 1, n, wf.height - 1);
    const img = ctx.createImageData(n, 1);
    for (let i = 0; i < n; i++) {
      const [R, G, B] = ramp[bytes[i]];
      img.data[4 * i] = R; img.data[4 * i + 1] = G; img.data[4 * i + 2] = B; img.data[4 * i + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
    // Trace, in dB: lo + byte / 255 * (hi - lo).
    const db = new Float32Array(n);
    for (let i = 0; i < n; i++) db[i] = row.min_db + bytes[i] / 255 * (row.max_db - row.min_db);
    if ($("sp-peak").checked) {
      if (!peak || peak.length !== n) peak = db.slice();
      else for (let i = 0; i < n; i++) peak[i] = Math.max(peak[i], db[i]);
    } else peak = null;
    last = {row, db};
    trace(row.min_db, row.max_db, db);
  }

  function trace(lo, hi, db) {
    const tr = $("sp-trace"), c = tr.getContext("2d"), W = tr.width, H = tr.height, n = db.length;
    const y = (v) => H - (v - lo) / (hi - lo) * H;
    c.fillStyle = "#0b0e13"; c.fillRect(0, 0, W, H);
    c.strokeStyle = "rgba(255,255,255,.08)"; c.fillStyle = "rgba(255,255,255,.45)"; c.font = `${Math.max(10, W / 90)}px system-ui`;
    for (let v = Math.ceil(lo / 10) * 10; v < hi; v += 10) {
      c.beginPath(); c.moveTo(0, y(v)); c.lineTo(W, y(v)); c.stroke();
      c.fillText(`${v} dB`, 4, y(v) - 2);
    }
    // Stations of this radio, where they sit in the span.
    const lo_f = head.frequency - head.sample_rate / 2;
    c.fillStyle = "rgba(245,165,36,.9)"; c.strokeStyle = "rgba(245,165,36,.45)";
    for (const st of markers()) {
      const x = (st.freq - lo_f) / head.sample_rate * W;
      if (x < 0 || x > W) continue;
      c.beginPath(); c.moveTo(x, 0); c.lineTo(x, H); c.stroke(); c.fillText(st.name, x + 3, 12);
    }
    const line = (arr, color) => {
      c.strokeStyle = color; c.lineWidth = Math.max(1, W / 800); c.beginPath();
      for (let i = 0; i < n; i++) { const X = i / (n - 1) * W, Y = y(arr[i]); i ? c.lineTo(X, Y) : c.moveTo(X, Y); }
      c.stroke();
    };
    if (peak) line(peak, "rgba(242,102,90,.75)");
    line(db, "#7aa2ff");
  }

  // Frequency and level under the pointer; double-click a radio's view to centre there.
  const posFreq = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    return head.frequency - head.sample_rate / 2 + (e.clientX - r.left) / r.width * head.sample_rate;
  };
  for (const id of ["sp-trace", "sp-wf"]) {
    $(id).addEventListener("mousemove", (e) => {
      if (!head) return;
      const f = posFreq(e);
      let lvl = "";
      if (last) {
        const i = Math.round((f - (head.frequency - head.sample_rate / 2)) / head.sample_rate * (last.db.length - 1));
        if (i >= 0 && i < last.db.length) lvl = ` · ${last.db[i].toFixed(1)} dB`;
      }
      $("sp-cursor").textContent = `${mhz(f)} MHz${lvl}`;
    });
    $(id).addEventListener("mouseleave", () => { $("sp-cursor").textContent = ""; });
    $(id).addEventListener("dblclick", (e) => {
      const s = sel();
      if (!head || !s || s.kind !== "device" || head.source === "recording") return;
      $("sp-freq").value = mhz(posFreq(e)); start();
    });
  }

  $("sp-source").addEventListener("change", () => {
    if (requested) {
      requested = null;
      $("sp-go").disabled = !$("sp-source").value;
      info("Press Start to view the selected source.");
    }
    pickDefaults();
  });
  $("sp-go").addEventListener("click", start);
  $("sp-stop").addEventListener("click", () => stop("Stopped."));
  $("sp-freq").addEventListener("keydown", (e) => { if (e.key === "Enter") start(); });
  // A hidden tab lets go of the radio; it comes back when the tab does.
  let resume = false;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && es) { resume = true; stop("Paused while the tab is hidden."); }
    else if (!document.hidden && resume) { resume = false; start(); }
  });
  window.addEventListener("pagehide", () => { if (es) es.close(); });

  let lastLoad = Date.now();
  sdrbox.panels.push({
    async render() {
      // The radios' busy state changes with the stations; refresh now and then.
      if (!started && $("sp-trace").clientWidth && $("sp-trace").width !== $("sp-trace").clientWidth) placeholder();
      if (Date.now() - lastLoad > 10000 && !es) { lastLoad = Date.now(); await loadSources(); }
    },
  });
  placeholder();
  loadSources();
})();
