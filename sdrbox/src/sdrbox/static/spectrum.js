// Live spectrum panel: the power spectrum of a free radio (or a recording,
// or a simulated band) with a scrolling waterfall under it. Rows arrive as
// server-sent events from /api/spectrum/stream (sdrdsp spectrum on the box).
// Measuring: trace averaging, max/min hold, two markers with a delta, the
// noise floor, a channel power around marker 1 and CSV export of the trace.
(() => {
  const {esc, api} = sdrbox;
  // The maths behind the readouts, kept free of the DOM (the UI tests call it).
  // Bin i of an fft-shifted row of n bins sits at lo + i * rate / n, lo being
  // the centre minus half the rate; it is drawn centred on pixel column i.
  const math = {
    lo: (h) => h.frequency - h.sample_rate / 2,
    binFreq: (h, i, n) => h.frequency - h.sample_rate / 2 + i * h.sample_rate / n,
    nearestBin: (h, f, n) => Math.round((f - (h.frequency - h.sample_rate / 2)) / h.sample_rate * n),
    xOf: (h, f, W, n) => ((f - (h.frequency - h.sample_rate / 2)) / h.sample_rate * n + 0.5) / n * W,
    freqAt: (h, x, W, n) => h.frequency - h.sample_rate / 2 + (x / W * n - 0.5) * h.sample_rate / n,
    // Legacy feeds have only display bytes. Approximate the floor by the
    // median shown bin when no pre-quantisation estimate is available.
    floor(db) {
      const a = Array.from(db).sort((x, y) => x - y), m = a.length >> 1;
      return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
    },
    peak(db, i0 = 0, i1 = db.length - 1) {
      let best = Math.max(0, i0);
      for (let i = best; i <= Math.min(i1, db.length - 1); i++) if (db[i] > db[best]) best = i;
      return best;
    },
    // Power in bins i0..i1 (inclusive): their linear sum over the window's
    // equivalent noise bandwidth, so a band of noise reads its true power.
    bandPower(db, i0, i1, enbw) {
      let p = 0;
      for (let i = Math.max(0, i0); i <= Math.min(i1, db.length - 1); i++) p += Math.pow(10, db[i] / 10);
      return 10 * Math.log10(p / enbw + 1e-30);
    },
    // Channel of width bw (Hz) centred on f: its bins, power, the noise floor
    // in the same width and the signal over that noise (S/N).
    channel(h, db, f, bw, enbw, floor = math.floor(db)) {
      const n = db.length, binHz = h.sample_rate / n;
      // An odd number of bins centred on f, never wider than asked (min. 1).
      const half = Math.max(0, Math.floor((bw / binHz - 1) / 2));
      const c = math.nearestBin(h, f, n), i0 = Math.max(0, c - half), i1 = Math.min(n - 1, c + half);
      if (c < 0 || c >= n) return null;
      const bins = i1 - i0 + 1;
      const power = math.bandPower(db, i0, i1, enbw);
      const noise = floor + 10 * Math.log10(bins / enbw);
      const nl = Math.pow(10, noise / 10), sig = Math.pow(10, power / 10) - nl;
      return {i0, i1, bins, width: bins * binHz, power, noise,
              snr: sig > 1e-3 * nl ? 10 * Math.log10(sig / nl) : null};
    },
    // dB per bin to dB per Hz: the bin's noise bandwidth is enbw bins wide.
    perHz: (dbBin, h, n, enbw) => dbBin - 10 * Math.log10(enbw * h.sample_rate / n),
    csv(h, cols) {
      const names = Object.keys(cols), n = cols[names[0]].length;
      const out = ["freq_hz," + names.join(",")];
      for (let i = 0; i < n; i++) {
        out.push(Math.round(math.binFreq(h, i, n)) + "," + names.map((k) => cols[k][i].toFixed(2)).join(","));
      }
      return out.join("\n") + "\n";
    },
  };
  sdrbox.spectrumMath = math;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Live spectrum</h2>
    <div class="card" id="sp-card">
      <div class="row" style="margin-top:0;align-items:center;gap:8px;flex-wrap:wrap">
        <select id="sp-source" title="A radio no station uses, or a recording" style="flex:2;min-width:160px"></select>
        <label class="small">MHz <input id="sp-freq" type="number" step="0.001" style="width:110px" title="Centre frequency"></label>
        <select id="sp-rate" title="Sample rate = width shown" style="flex:0 0 auto"></select>
        <select id="sp-bins" title="FFT size" style="flex:0 0 auto"></select>
        <label class="small" title="Average FFT power in each row before sending it to the browser">FFTs per row
          <select id="sp-average" style="width:auto">${Array.from({length: 32}, (_, i) =>
            `<option${i === 3 ? " selected" : ""}>${i + 1}</option>`).join("")}</select></label>
        <button class="primary" id="sp-go">Start</button>
        <button id="sp-stop" disabled>Stop</button>
        <label class="small" title="Gain in dB, or auto: the radio's AGC, whose levels move with the band">gain <input id="sp-gain" placeholder="auto" style="width:52px"></label>
      </div>
      <div class="small" id="sp-timing" role="status" hidden></div>
      <div class="row small" style="margin-top:6px;align-items:center;gap:8px;flex-wrap:wrap">
        <label title="Average the trace over rows, in power (not dB), for steadier levels">trace <select id="sp-mode" style="width:auto">
          <option value="1">live</option><option value="4">average 4</option><option value="16">average 16</option><option value="64">average 64</option></select></label>
        <label title="Keep the strongest level of each bin"><input type="checkbox" id="sp-peak"> max hold</label>
        <label title="Keep the weakest level of each bin"><input type="checkbox" id="sp-min"> min hold</label>
        <button id="sp-reset" title="Start averaging and holds again">Reset</button>
        <button id="sp-pk" title="Put marker 1 on the strongest bin">Peak</button>
        <label title="Channel power is measured over this width around marker 1">channel <input id="sp-chbw" type="number" min="0.1" step="0.1" value="12.5" style="width:64px"> kHz</label>
        <button id="sp-mclear" title="Remove the markers">Clear markers</button>
        <button id="sp-csv" title="Download the trace (and holds) as CSV" disabled>CSV</button>
      </div>
      <div class="small" id="sp-meas" style="margin-top:4px;min-height:1.2em;font-variant-numeric:tabular-nums" title="Click the spectrum for marker 1, shift-click for marker 2"></div>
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
  let avg = null, avgN = 0, avgFloor = 0, low = null;  // averaged trace (linear power), min hold
  const fps = 10;
  const marks = [null, null];  // marker frequencies (Hz): they stay put on a retune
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
    timing();
  }

  function timing() {
    const s = sel(), note = $("sp-timing");
    const rate = s?.kind === "device" ? Number($("sp-rate").value) : Number(s?.item?.sample_rate);
    const seconds = Number($("sp-bins").value) * Number($("sp-average").value) / rate;
    note.hidden = !(rate > 0 && seconds > 1 / fps);
    note.textContent = note.hidden ? "" : `Each row needs ${seconds.toFixed(3)} s of samples. ` +
      (s?.kind === "capture" ? "Recording rows will overlap. " :
        `A live radio can supply at most ${(1 / seconds).toFixed(2)} rows/s at this rate. `) +
      `Reduce FFT size or FFTs per row for ${fps} independent rows/s.`;
  }

  function pickDefaults() {
    const s = sel();
    const isDev = s && s.kind === "device";
    $("sp-freq").disabled = $("sp-rate").disabled = $("sp-gain").disabled = !isDev;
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
    const q = new URLSearchParams({source: s.v, bins: $("sp-bins").value, fps: String(fps), average: $("sp-average").value});
    if (s.kind === "device") {
      q.set("freq", String(Math.round(parseFloat($("sp-freq").value) * 1e6)));
      q.set("rate", $("sp-rate").value);
      const g = $("sp-gain").value.trim();
      if (g && g.toLowerCase() !== "auto") q.set("gain", g);
    }
    wanted = true; head = null; last = null; resetHolds();
    measure();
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
    const gain = head.source !== "radio" ? "" : head.gain === "auto" || head.gain === undefined
      ? " · AGC (levels move with it)" : ` · gain ${head.gain} dB`;
    const speed = head.source === "radio" ? Math.min(head.fps, head.sample_rate / (head.bins * (head.average || 1))) : head.fps;
    info(`${head.label} · ${mhz(head.frequency)} MHz · ${(head.sample_rate / 1e6).toFixed(3)} MS/s · ` +
         `${head.bins} bins (${(head.sample_rate / head.bins / 1e3).toFixed(2)} kHz) · ` +
         `${head.average || 1} FFTs/row · up to ${+speed.toFixed(2)} rows/s · ${what}${gain}`);
    $("sp-csv").disabled = true;
  }

  const units = () => (head && head.units) || "dB";
  const enbw = () => (head && head.enbw_bins) || 1.5;
  function resetHolds() { peak = null; low = null; avg = null; avgN = 0; avgFloor = 0; }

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
    const live = new Float32Array(n);
    for (let i = 0; i < n; i++) live[i] = row.min_db + bytes[i] / 255 * (row.max_db - row.min_db);
    // Averaging runs in linear power: averaging dB would read noise low.
    const N = Number($("sp-mode").value) || 1;
    let db = live, density = row.floor_dbfs_hz;
    if (N > 1) {
      if (!avg || avg.length !== n) { avg = new Float64Array(n); avgN = 0; }
      avgN = Math.min(avgN + 1, N);
      const a = 1 / avgN;  // a plain mean until N rows, then exponential
      if (Number.isFinite(density)) {
        avgFloor += a * (Math.pow(10, density / 10) - avgFloor);
        density = 10 * Math.log10(avgFloor);
      }
      db = new Float32Array(n);
      for (let i = 0; i < n; i++) {
        avg[i] += a * (Math.pow(10, live[i] / 10) - avg[i]);
        db[i] = 10 * Math.log10(avg[i] + 1e-30);
      }
    } else { avg = null; avgN = 0; }
    if ($("sp-peak").checked) {
      if (!peak || peak.length !== n) peak = db.slice();
      else for (let i = 0; i < n; i++) peak[i] = Math.max(peak[i], db[i]);
    } else peak = null;
    if ($("sp-min").checked) {
      if (!low || low.length !== n) low = db.slice();
      else for (let i = 0; i < n; i++) low[i] = Math.min(low[i], db[i]);
    } else low = null;
    const floor = Number.isFinite(density)
      ? density + 10 * Math.log10(enbw() * head.sample_rate / n) : math.floor(db);
    last = {row, db, density, floor};
    $("sp-csv").disabled = false;
    trace(row.min_db, row.max_db, db);
    measure();
  }

  function trace(lo, hi, db) {
    const tr = $("sp-trace"), c = tr.getContext("2d"), W = tr.width, H = tr.height, n = db.length;
    const y = (v) => H - (v - lo) / (hi - lo) * H;
    c.fillStyle = "#0b0e13"; c.fillRect(0, 0, W, H);
    c.strokeStyle = "rgba(255,255,255,.08)"; c.fillStyle = "rgba(255,255,255,.45)"; c.font = `${Math.max(10, W / 90)}px system-ui`;
    for (let v = Math.ceil(lo / 10) * 10; v < hi; v += 10) {
      c.beginPath(); c.moveTo(0, y(v)); c.lineTo(W, y(v)); c.stroke();
      c.fillText(`${v} ${units()}`, 4, y(v) - 2);
    }
    // Stations of this radio, where they sit in the span.
    c.fillStyle = "rgba(245,165,36,.9)"; c.strokeStyle = "rgba(245,165,36,.45)";
    for (const st of markers()) {
      const x = math.xOf(head, st.freq, W, n);
      if (x < 0 || x > W) continue;
      c.beginPath(); c.moveTo(x, 0); c.lineTo(x, H); c.stroke(); c.fillText(st.name, x + 3, 12);
    }
    // The channel-power band around marker 1.
    const ch = marks[0] !== null ? math.channel(head, db, marks[0], chanHz(), enbw(), last.floor) : null;
    if (ch) {
      const x0 = ch.i0 / n * W, x1 = (ch.i1 + 1) / n * W;
      c.fillStyle = "rgba(122,162,255,.12)"; c.fillRect(x0, 0, Math.max(1, x1 - x0), H);
    }
    const line = (arr, color) => {
      c.strokeStyle = color; c.lineWidth = Math.max(1, W / 800); c.beginPath();
      for (let i = 0; i < n; i++) { const X = (i + 0.5) / n * W, Y = y(arr[i]); i ? c.lineTo(X, Y) : c.moveTo(X, Y); }
      c.stroke();
    };
    if (low) line(low, "rgba(120,200,140,.75)");
    if (peak) line(peak, "rgba(242,102,90,.75)");
    line(db, "#7aa2ff");
    // Markers: a line at the bin and its number at the level.
    marks.forEach((f, k) => {
      if (f === null) return;
      const i = math.nearestBin(head, f, n);
      if (i < 0 || i >= n) return;
      const X = (i + 0.5) / n * W, Y = Math.min(H - 2, Math.max(12, y(db[i])));
      c.strokeStyle = k ? "rgba(120,220,200,.9)" : "rgba(255,230,120,.9)"; c.fillStyle = c.strokeStyle;
      c.beginPath(); c.moveTo(X, 0); c.lineTo(X, H); c.stroke();
      c.fillText(String(k + 1), X + 3, Y - 3);
    });
  }

  const chanHz = () => Math.max(100, (parseFloat($("sp-chbw").value) || 12.5) * 1e3);
  const fmtF = (f) => (f / 1e6).toFixed(f >= 1e9 ? 6 : 5);
  // The readout under the controls: text only.
  function measure() {
    if (!head || !last) { $("sp-meas").textContent = ""; return; }
    const db = last.db, n = db.length, u = units(), parts = [];
    const floor = last.floor;
    const lvl = (f) => { const i = math.nearestBin(head, f, n); return i >= 0 && i < n ? db[i] : null; };
    marks.forEach((f, k) => {
      if (f === null) return;
      const v = lvl(f);
      parts.push(v === null ? `M${k + 1} ${fmtF(f)} MHz out of span`
        : `M${k + 1} ${fmtF(math.binFreq(head, math.nearestBin(head, f, n), n))} MHz ${v.toFixed(1)} ${u} (${(v - floor).toFixed(1)} dB over floor)`);
    });
    if (marks[0] !== null && marks[1] !== null && lvl(marks[0]) !== null && lvl(marks[1]) !== null) {
      const at = (f) => math.binFreq(head, math.nearestBin(head, f, n), n);  // as shown above
      parts.push(`Δ ${((at(marks[1]) - at(marks[0])) / 1e3).toFixed(2)} kHz ${(lvl(marks[1]) - lvl(marks[0])).toFixed(1)} dB`);
    }
    if (Number.isFinite(last.density)) parts.push(`floor ${last.density.toFixed(1)} dBFS/Hz`);
    else if (last.density === null) parts.push("floor unavailable");
    else parts.push(`display floor ≈ ${math.perHz(floor, head, n, enbw()).toFixed(1)} ${u}/Hz`);
    if (Number.isFinite(last.row.peak_dbfs)) parts.push(`row peak ${last.row.peak_dbfs.toFixed(1)} dBFS`);
    const ch = marks[0] !== null ? math.channel(head, db, marks[0], chanHz(), enbw(), floor) : null;
    if (ch) {
      parts.push(`channel ${(ch.width / 1e3).toFixed(1)} kHz ${ch.power.toFixed(1)} ${u}` +
        (ch.snr === null ? " (no signal over the floor)" : `, S/N ${ch.snr.toFixed(1)} dB`));
    }
    $("sp-meas").textContent = parts.join(" · ");
  }

  function redraw() { if (last && head) { trace(last.row.min_db, last.row.max_db, last.db); measure(); } }

  function download() {
    if (!head || !last) return;
    const cols = {[`level_${units().toLowerCase()}`]: last.db};
    if (peak && peak.length === last.db.length) cols.max_hold = peak;
    if (low && low.length === last.db.length) cols.min_hold = low;
    const blob = new Blob([math.csv(head, cols)], {type: "text/csv"});
    const a = document.createElement("a");
    const label = String(head.label || "spectrum").replace(/[^A-Za-z0-9._-]+/g, "_").slice(0, 40);
    a.href = URL.createObjectURL(blob);
    a.download = `spectrum-${label}-${mhz(head.frequency)}MHz-${new Date().toISOString().replace(/[:.]/g, "-")}.csv`;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  // Frequency and level under the pointer; click for marker 1, shift-click
  // for marker 2; double-click a radio's view to centre there.
  const posFreq = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    return math.freqAt(head, e.clientX - r.left, r.width, head.bins);
  };
  for (const id of ["sp-trace", "sp-wf"]) {
    $(id).addEventListener("mousemove", (e) => {
      if (!head) return;
      const f = posFreq(e);
      let lvl = "";
      if (last) {
        const i = math.nearestBin(head, f, last.db.length);
        if (i >= 0 && i < last.db.length) lvl = ` · ${last.db[i].toFixed(1)} ${units()}`;
      }
      $("sp-cursor").textContent = `${fmtF(f)} MHz${lvl}`;
    });
    $(id).addEventListener("click", (e) => {
      if (!head) return;
      marks[e.shiftKey ? 1 : 0] = posFreq(e);
      redraw();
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
    timing();
  });
  for (const id of ["sp-rate", "sp-bins", "sp-average"]) $(id).addEventListener("change", timing);
  $("sp-go").addEventListener("click", start);
  $("sp-reset").addEventListener("click", () => { resetHolds(); redraw(); });
  $("sp-mode").addEventListener("change", () => { avg = null; avgN = 0; });
  // A hold starts from the trace shown now, so a CSV right away carries it.
  $("sp-peak").addEventListener("change", () => { peak = $("sp-peak").checked && last ? last.db.slice() : null; redraw(); });
  $("sp-min").addEventListener("change", () => { low = $("sp-min").checked && last ? last.db.slice() : null; redraw(); });
  $("sp-chbw").addEventListener("input", redraw);
  $("sp-pk").addEventListener("click", () => {
    if (!head || !last) return;
    marks[0] = math.binFreq(head, math.peak(last.db), last.db.length);
    redraw();
  });
  $("sp-mclear").addEventListener("click", () => { marks[0] = marks[1] = null; redraw(); });
  $("sp-csv").addEventListener("click", download);
  $("sp-gain").addEventListener("keydown", (e) => { if (e.key === "Enter") start(); });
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
