// Live spectrum panel: the power spectrum of a free radio (or a recording,
// or a simulated band) with a scrolling waterfall under it. Rows arrive as
// server-sent events from /api/spectrum/stream (sdrdsp spectrum on the box).
// Measuring: trace averaging, max/min hold, two markers with a delta, the
// noise floor, a channel power around marker 1 and CSV export of the trace.
// A closer look at part of the span: drag across the overview strip to pick it,
// or use the buttons, Ctrl + wheel, a drag, two fingers or the keyboard. It
// shows the rows already here: the radio is not touched.
(() => {
  const {esc, api} = sdrbox;
  // The maths behind the readouts, kept free of the DOM (the UI tests call it).
  // Bin i of an fft-shifted row of n bins sits at lo + i * rate / n, lo being
  // the centre minus half the rate; it is drawn centred on pixel column i.
  const LOSS_OVER_S = 20;  // so long after the last loss it is over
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
    // A closer look is a window {a, b} on the span, as fractions of it.
    window(a, width) {
      const w = Math.min(1, width), from = Math.max(0, Math.min(1 - w, a));
      return {a: from, b: from + w};
    },
    // The window f times as wide, never under `least`, with what is at `at`
    // (0..1 of the window) staying where it is.
    zoom(win, f, at, least) {
      const w = win.b - win.a, next = Math.max(Math.min(1, least), Math.min(1, w * f));
      return math.window(win.a + at * (w - next), next);
    },
    // The part a..b of a row in so many columns. Several bins in one column
    // show their strongest (or weakest), so a narrow carrier never vanishes.
    pool(row, a, b, columns, weakest = false) {
      const out = new Float32Array(columns), n = row.length, step = (b - a) * n / columns;
      for (let c = 0; c < columns; c++) {
        if (step <= 1) { out[c] = row[Math.min(n - 1, Math.floor(a * n + (c + 0.5) * step))]; continue; }
        const from = Math.floor(a * n + c * step + 1e-6), to = Math.min(n, Math.ceil(a * n + (c + 1) * step - 1e-6));
        let v = row[from];
        for (let i = from + 1; i < to; i++) if (weakest ? row[i] < v : row[i] > v) v = row[i];
        out[c] = v;
      }
      return out;
    },
    // Round frequencies inside low..high, at most so many steps apart, clear of the edges.
    ticks(low, high, most) {
      const raw = (high - low) / most, ten = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map((k) => k * ten).find((k) => k >= raw * 0.999);
      const edge = 0.04 * (high - low), out = [];
      for (let k = Math.ceil((low + edge) / step); k * step <= high - edge; k++) out.push(k * step);
      return out;
    },
    // What a row says the radio lost: null for nothing, else whether it still
    // goes on, how often, how much and between which two moments (ms).
    lost(row, now) {
      const times = row.overflows || 0, seconds = row.lost_s || 0;
      if (!(times || seconds) || !Number.isFinite(row.lost_first_t)) return null;
      const at = (t) => now - (row.t - t) * 1000, share = row.t > 0 ? 100 * seconds / row.t : 0;
      return {times, seconds, share, from: at(row.lost_first_t), last: at(row.lost_last_t), goesOn: row.t - row.lost_last_t < LOSS_OVER_S};
    },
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
        <select id="sp-band" title="Tune to the middle of a band, as wide as this radio shows it" aria-label="Band" style="flex:0 1 auto;width:150px"><option value="">Band…</option></select>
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
      <div class="small" id="sp-loss" hidden style="margin-top:6px"><b class="warn-text" id="sp-loss-now" role="status"></b>
        <span id="sp-loss-how"></span><div class="muted" id="sp-loss-help"></div></div>
      <div class="row small" style="margin-top:6px;align-items:center;gap:8px;flex-wrap:wrap">
        <label title="Average the trace over rows, in power (not dB), for steadier levels">trace <select id="sp-mode" style="width:auto">
          <option value="1">live</option><option value="4">average 4</option><option value="16">average 16</option><option value="64">average 64</option></select></label>
        <label title="Keep the strongest level of each bin"><input type="checkbox" id="sp-peak"> max hold</label>
        <label title="Keep the weakest level of each bin"><input type="checkbox" id="sp-min"> min hold</label>
        <button id="sp-reset" title="Start averaging and holds again">Reset</button>
        <button id="sp-pk" title="Put marker 1 on the strongest bin on screen">Peak</button>
        <label title="Channel power is measured over this width around marker 1">channel <input id="sp-chbw" type="number" min="0.1" step="0.1" value="12.5" style="width:64px"> kHz</label>
        <button id="sp-mclear" title="Remove the markers">Clear markers</button>
        <button id="sp-csv" title="Download the trace (and holds) of the whole span as CSV" disabled>CSV</button>
        <span id="sp-levels"><label title="The level range follows the band"><input type="checkbox" id="sp-auto" checked> auto levels</label>
          <span id="sp-fixed" hidden><input id="sp-low" type="number" step="5" aria-label="Lowest level shown, dB" style="width:68px"> to
          <input id="sp-top" type="number" step="5" aria-label="Highest level shown, dB" style="width:68px"> dB</span></span>
      </div>
      <div class="small" id="sp-meas" style="margin-top:4px;min-height:1.2em;font-variant-numeric:tabular-nums" title="Click the spectrum for marker 1, shift-click for marker 2"></div>
      <div class="muted small" id="sp-info" style="margin-top:6px">Pick a radio no station is using, or a recording, and press Start.</div>
      <div id="sp-zoom" class="row" role="group" aria-label="Zoom" hidden>
        <button id="sp-zout" aria-label="Zoom out" title="Zoom out (−)">−</button>
        <button id="sp-zin" aria-label="Zoom in" title="Zoom in (+)">+</button>
        <button id="sp-zfit" aria-label="Show the whole span" title="Show the whole span (Home)">⤢</button>
        <button id="sp-zmark" title="A closer look around marker 1">to marker 1</button>
        <canvas id="sp-over" aria-hidden="true" title="The whole span. Drag across a part to look closer, drag that part to move it"></canvas>
      </div>
      <div style="position:relative;margin-top:8px" id="sp-wrap">
        <canvas id="sp-trace" tabindex="0" aria-label="Spectrum" title="Click for marker 1, shift-click for marker 2. Ctrl + wheel, + and − zoom; drag or the arrow keys move">Spectrum</canvas>
        <canvas id="sp-wf" hidden>Waterfall</canvas>
        <div id="sp-cursor" class="small"></div>
      </div>
      <div class="muted small" id="sp-axis"></div>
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
  let win = {a: 0, b: 1};  // the part of the span on screen
  let rows = [];           // the waterfall's rows, newest first: {bytes, lo, hi} in dB
  const DEPTH = 260;       // rows kept and shown
  let fixed = null;        // [lowest, highest] dB shown, null: follow the band
  const fps = 10;
  let overflows = null;    // the radio's count in the row before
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
    if ($("sp-band").options.length < 2 && sources.bands) {
      const groups = [...new Set(sources.bands.map((b) => b.group))];
      $("sp-band").innerHTML = '<option value="">Band…</option>' + groups.map((g) => `<optgroup label="${esc(g)}">` +
        sources.bands.filter((b) => b.group === g).map((b) => `<option value="${esc(b.id)}">${esc(b.label)}</option>`).join("") + "</optgroup>").join("");
      offerBands();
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

  // Only bands this radio reaches; the widest rate it has when a band is wider.
  function offerBands() {
    const s = sel(), item = s?.kind === "device" ? s.item : null;
    $("sp-band").disabled = !item;
    for (const o of $("sp-band").querySelectorAll("option[value]:not([value=''])")) {
      const b = sources.bands.find((x) => x.id === o.value), mid = (b.start + b.stop) / 2;
      o.disabled = !item || (item.min_freq != null && mid < item.min_freq) || (item.max_freq != null && mid > item.max_freq);
    }
  }
  function tuneBand() {
    const b = sources?.bands?.find((x) => x.id === $("sp-band").value), rates = [...$("sp-rate").options].map((o) => Number(o.value));
    $("sp-band").value = "";
    if (!b || sel()?.kind !== "device") return;
    $("sp-freq").value = mhz((b.start + b.stop) / 2);
    $("sp-rate").value = String(rates.find((r) => r * 0.9 >= b.stop - b.start) ?? rates.at(-1));
    timing();
    start();
  }

  function pickDefaults() {
    const s = sel();
    const isDev = s && s.kind === "device";
    if (sources?.bands) offerBands();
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
    $("sp-loss").hidden = true;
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

  // One canvas pixel per screen pixel, drawn in CSS pixels: sharp lines, and
  // text that keeps its size on a phone.
  function prepare(cv) {
    const W = cv.clientWidth, H = cv.clientHeight, k = Math.min(2, window.devicePixelRatio || 1);
    if (!W || !H) return null;
    const w = Math.round(W * k), h = Math.round(H * k);
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
    const c = cv.getContext("2d");
    c.setTransform(w / W, 0, 0, h / H, 0, 0);
    c.fillStyle = "#0b0e13"; c.fillRect(0, 0, W, H);
    return {c, W, H};
  }

  // Before the first Start: a short hint on the trace instead of 420 px of black.
  function placeholder() {
    const p = prepare($("sp-trace"));
    if (!p) return;
    p.c.fillStyle = "#8a93a6"; p.c.textAlign = "center"; p.c.textBaseline = "middle";
    p.c.font = "14px system-ui, sans-serif";
    p.c.fillText("Pick a radio and press Start", p.W / 2, p.H / 2);
    p.c.textAlign = "start"; p.c.textBaseline = "alphabetic";
  }

  // Samples that never came from the radio: how much, since when and what helps.
  function loss(row) {
    const lost = math.lost(row, Date.now()), put = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };
    $("sp-loss").hidden = !lost;
    if (!lost) return;
    const time = (ms) => new Date(ms).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    const {times, seconds, share, from, last} = lost, since = time(from), until = time(last);
    put("sp-loss-now", lost.goesOn ? "The radio is losing samples." : "The radio lost samples.");
    const much = seconds >= 0.05 ? `about ${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} s of signal is missing (${share < 0.1 ? "under 0.1" : share < 10 ? share.toFixed(1) : Math.round(share)} %)` : "";
    put("sp-loss-how", (times ? `${times} time${times === 1 ? "" : "s"} since ${since}${until === since ? "" : `, last at ${until}`}${much ? `: ${much}` : ""}.`
      : `Since ${since} ${much}. The radio's driver did not report it.`) + " A short signal can be missing here." +
      (times ? " An orange mark at the left edge of the waterfall shows each loss." : ""));
    // The view's own rate, not the one picked for the next start.
    const slower = [...$("sp-rate").options].map((o) => Number(o.value)).filter((r) => r < head.sample_rate * 0.99).at(-1);
    put("sp-loss-help", "What helps: " + (slower ? `a lower sample rate (${+(slower / 1e6).toFixed(3)} MS/s is the next one)` : "fewer FFTs per row") +
      ", another USB port (on the computer itself, not on a hub), or less work for the computer.");
  }

  let before = null;  // the span shown last: a retune keeps the closer look if it still fits
  function setup() {
    overflows = null; $("sp-loss").hidden = true;
    $("sp-wf").hidden = $("sp-zoom").hidden = false; started = true;
    rows = [];
    if (before) {
      const at = (f) => (f - math.lo(head)) / head.sample_rate, a = at(before.low), b = at(before.high);
      win = !whole() && a >= 0 && b <= 1 && b - a >= least() ? {a, b} : {a: 0, b: 1};
    }
    before = {low: freqOf(0), high: freqOf(1)};
    show();
    const what = head.source === "simulated" ? "simulated band" : head.source === "recording" ? "recording, looped" : "radio";
    const gain = head.source !== "radio" ? "" : head.gain === "auto" || head.gain === undefined
      ? " · AGC (levels move with it)" : ` · gain ${head.gain} dB`;
    const speed = head.source === "radio" ? Math.min(head.fps, head.sample_rate / (head.bins * (head.average || 1))) : head.fps;
    info(`${head.label} · ${mhz(head.frequency)} MHz · ${(head.sample_rate / 1e6).toFixed(3)} MS/s · ` +
         `${head.bins} bins (${(head.sample_rate / head.bins / 1e3).toFixed(2)} kHz) · ` +
         `${head.average || 1} FFTs/row · up to ${+speed.toFixed(2)} rows/s · ${what}${gain}`);
    $("sp-csv").disabled = true;
  }

  // ---- the closer look ----
  const least = () => Math.min(1, 16 / head.bins);  // 16 bins across is as close as it gets
  const whole = () => win.b - win.a > 0.9999;
  const freqOf = (at) => math.lo(head) + (win.a + at * (win.b - win.a)) * head.sample_rate;  // 0..1 across the screen
  const widthText = (w) => (w >= 999500 ? +(w / 1e6).toFixed(3) + " MHz" : +(w / 1e3).toFixed(w < 1e4 ? 2 : 1) + " kHz");

  let queued = false;
  function setWindow(next) {
    if (!head) return;
    win = next;
    before = {low: freqOf(0), high: freqOf(1)};
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; if (head) show(); });
  }
  const zoomBy = (f, at = 0.5) => head && setWindow(math.zoom(win, f, at, least()));

  // Everything that depends on the window, from the rows already here.
  function show() {
    const w = win.b - win.a;
    $("sp-zin").disabled = w <= least() * 1.001;
    $("sp-zout").disabled = $("sp-zfit").disabled = whole();
    paintWaterfall();
    axis();
    redraw();
  }

  function axis() {
    const from = freqOf(0), to = freqOf(1), W = $("sp-axis").clientWidth || 800;
    const at = math.ticks(from, to, Math.max(2, Math.floor(W / 90))), step = at.length > 1 ? at[1] - at[0] : to - from;
    const digits = Math.max(0, Math.min(6, 6 - Math.floor(Math.log10(step) + 1e-6)));
    const across = Math.round((win.b - win.a) * head.bins), finer = $("sp-bins").options.length && Math.max(...[...$("sp-bins").options].map((o) => +o.value)) > head.bins;
    $("sp-axis").innerHTML = `<div class="sp-ticks" aria-hidden="true">${at.map((f) => `<span style="left:${((f - from) / (to - from) * 100).toFixed(3)}%">${(f / 1e6).toFixed(digits)}</span>`).join("")}</div>
      <div>${whole() ? `${mhz(from)} to ${mhz(to)} MHz` : `<b>${mhz(from)} to ${mhz(to)} MHz</b>, ${widthText(to - from)} of ${widthText(head.sample_rate)}`} · centre ${mhz(head.frequency)} MHz${
      !whole() && across < 100 ? ` · ${across} bins across${finer ? ": a larger FFT size shows more" : ""}` : ""}</div>`;
  }

  // One row of the waterfall into an image, in the colours of the level range.
  function paintRow(img, y, r, W) {
    const v = math.pool(r.bytes, win.a, win.b, W), [L, H] = fixed || [r.lo, r.hi];
    const gain = (r.hi - r.lo) / (H - L), offset = (r.lo - L) / (H - L) * 255;
    for (let x = 0, k = 4 * W * y; x < W; x++, k += 4) {
      const [R, G, B] = ramp[Math.max(0, Math.min(255, Math.round(v[x] * gain + offset)))];
      img.data[k] = R; img.data[k + 1] = G; img.data[k + 2] = B; img.data[k + 3] = 255;
    }
    // Samples were lost in this row: a mark at its left edge.
    if (r.gap) for (let x = 0, k = 4 * W * y; x < Math.max(4, W / 100); x++, k += 4) img.data.set([255, 140, 0, 255], k);
  }
  function waterfall() {
    const wf = $("sp-wf"), W = Math.round(wf.clientWidth * Math.min(2, window.devicePixelRatio || 1));
    return W ? {wf, W, c: wf.getContext("2d")} : null;
  }
  function paintWaterfall() {
    const to = waterfall();
    if (!to) return;
    to.wf.width = to.W; to.wf.height = DEPTH;
    to.c.fillStyle = "#000"; to.c.fillRect(0, 0, to.W, DEPTH);
    if (!rows.length) return;
    const img = to.c.createImageData(to.W, rows.length);
    rows.forEach((r, y) => paintRow(img, y, r, to.W));
    to.c.putImageData(img, 0, 0);
  }

  // The whole span, with the part on screen lit.
  function overview(db, lo, hi) {
    const p = prepare($("sp-over"));
    if (!p) return;
    const {c, W, H} = p, top = math.pool(db, 0, 1, Math.round(W));
    c.beginPath(); c.moveTo(0, H);
    top.forEach((v, x) => c.lineTo(x + 0.5, H - 1 - Math.max(0, Math.min(1, (v - lo) / (hi - lo))) * (H - 3)));
    c.lineTo(W, H); c.closePath();
    c.fillStyle = "rgba(122,162,255,.55)"; c.fill();
    if (whole()) return;
    c.fillStyle = "rgba(11,14,19,.72)";
    c.fillRect(0, 0, win.a * W, H); c.fillRect(win.b * W, 0, W - win.b * W, H);
    c.strokeStyle = "#ffe678"; c.lineWidth = 1.5;
    c.strokeRect(win.a * W + 0.75, 0.75, Math.max(3, (win.b - win.a) * W - 1.5), H - 1.5);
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
    const n = bytes.length, to = waterfall();
    rows.unshift({bytes, lo: row.min_db, hi: row.max_db, gap: overflows !== null && row.overflows > overflows});
    overflows = row.overflows ?? null;
    loss(row);
    if (rows.length > DEPTH) rows.pop();
    if (to && to.wf.width !== to.W) paintWaterfall();
    else if (to) {
      // Shift everything down one row, the new one goes on top.
      to.c.drawImage(to.wf, 0, 0, to.W, DEPTH - 1, 0, 1, to.W, DEPTH - 1);
      const img = to.c.createImageData(to.W, 1);
      paintRow(img, 0, rows[0], to.W);
      to.c.putImageData(img, 0, 0);
    }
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
    redraw();
  }

  function trace(lo, hi, db) {
    const p = prepare($("sp-trace"));
    if (!p) return;
    const {c, W, H} = p, n = db.length, wide = win.b - win.a;
    const y = (v) => H - (v - lo) / (hi - lo) * H;
    const x = (at) => (at - win.a) / wide * W;             // from 0..1 of the span
    const xBin = (i) => x((i + 0.5) / n);
    const from = freqOf(0), to = freqOf(1);
    c.strokeStyle = "rgba(255,255,255,.08)"; c.lineWidth = 1; c.font = "11px system-ui, sans-serif";
    for (const f of math.ticks(from, to, Math.max(2, Math.floor(W / 90)))) {
      const X = (f - from) / (to - from) * W;
      c.beginPath(); c.moveTo(X, 0); c.lineTo(X, H); c.stroke();
    }
    c.fillStyle = "rgba(255,255,255,.45)";
    for (let v = Math.ceil(lo / 10) * 10; v < hi; v += 10) {
      c.beginPath(); c.moveTo(0, y(v)); c.lineTo(W, y(v)); c.stroke();
      c.fillText(`${v} ${units()}`, 4, y(v) - 2);
    }
    // Stations of this radio, where they sit in the span.
    c.fillStyle = "rgba(245,165,36,.9)"; c.strokeStyle = "rgba(245,165,36,.45)";
    for (const st of markers()) {
      const X = x(math.xOf(head, st.freq, 1, n));
      if (X < 0 || X > W) continue;
      c.beginPath(); c.moveTo(X, 0); c.lineTo(X, H); c.stroke(); c.fillText(st.name, X + 3, 12);
    }
    // The channel-power band around marker 1.
    const ch = marks[0] !== null ? math.channel(head, db, marks[0], chanHz(), enbw(), last.floor) : null;
    if (ch) {
      const x0 = x(ch.i0 / n), x1 = x((ch.i1 + 1) / n);
      c.fillStyle = "rgba(122,162,255,.12)"; c.fillRect(x0, 0, Math.max(1, x1 - x0), H);
    }
    const line = (arr, color) => {
      c.strokeStyle = color; c.lineWidth = 1.2; c.beginPath();
      if (wide * n > 1.5 * W) {
        // Several bins to a pixel: from the weakest to the strongest of them.
        const columns = Math.round(W), top = math.pool(arr, win.a, win.b, columns), foot = math.pool(arr, win.a, win.b, columns, true);
        for (let k = 0; k < columns; k++) { c.lineTo(k + 0.5, y(foot[k])); c.lineTo(k + 0.5, y(top[k])); }
      } else {
        for (let i = Math.max(0, Math.floor(win.a * n) - 1); i <= Math.min(n - 1, Math.ceil(win.b * n)); i++) c.lineTo(xBin(i), y(arr[i]));
      }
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
      const X = xBin(i), Y = Math.min(H - 2, Math.max(12, y(db[i])));
      if (X < -1 || X > W + 1) return;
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

  const levels = () => fixed || (last ? [last.row.min_db, last.row.max_db] : null);
  function redraw() {
    $("sp-zmark").disabled = !head || marks[0] === null || Math.abs(marks[0] - head.frequency) > head.sample_rate / 2;
    if (!last || !head) return;
    trace(...levels(), last.db);
    overview(last.db, ...levels());
    measure();
  }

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
  const across = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    return (e.clientX - r.left) / r.width;
  };
  const posFreq = (e) => math.freqAt(head, win.a + across(e) * (win.b - win.a), 1, head.bins);
  // Fingers or the mouse on the picture: drag moves a closer look, two fingers
  // zoom. `dragged`: the last press did that, so its click sets no marker.
  const touching = new Map();
  let grab = null, dragged = false;
  const grip = () => {
    const at = [...touching.values()].slice(0, 2);
    return {mid: at.reduce((sum, v) => sum + v, 0) / at.length, apart: at.length > 1 ? Math.abs(at[0] - at[1]) : 0};
  };
  const hold = () => { grab = touching.size ? {...grip(), win} : null; };
  for (const id of ["sp-trace", "sp-wf"]) {
    const cv = $(id);
    cv.addEventListener("pointerdown", (e) => {
      if (!head || e.button > 0) return;
      if (!touching.size) dragged = false;
      touching.set(e.pointerId, across(e));
      hold();
    });
    cv.addEventListener("pointermove", (e) => {
      if (!grab || !touching.has(e.pointerId)) return;
      touching.set(e.pointerId, across(e));
      const now = grip(), w = grab.win.b - grab.win.a;
      if (!dragged) {
        if (touching.size < 2 && (whole() || Math.abs(now.mid - grab.mid) * cv.clientWidth < 4)) return;
        dragged = true;
        try { cv.setPointerCapture(e.pointerId); } catch { /* already lifted */ }
        cv.style.cursor = "grabbing";
      }
      const f = now.apart ? grab.apart / Math.max(0.02, now.apart) : 1;
      const next = Math.max(least(), Math.min(1, w * f));
      setWindow(math.window(grab.win.a + grab.mid * w - now.mid * next, next));
    });
    const release = (e) => {
      if (!touching.delete(e.pointerId)) return;
      if (touching.size) dragged = true;
      hold();
      cv.style.cursor = "";
    };
    cv.addEventListener("pointerup", release);
    cv.addEventListener("pointercancel", release);
    cv.addEventListener("wheel", (e) => {
      if (!head || !(e.ctrlKey || e.metaKey)) return;  // the plain wheel scrolls the page
      e.preventDefault();
      const d = e.deltaMode ? e.deltaY * 33 : e.deltaY;
      zoomBy(2 ** Math.max(-1, Math.min(1, d * (e.ctrlKey && Math.abs(d) < 40 ? 0.015 : 0.005))), across(e));
    }, {passive: false});
    cv.addEventListener("mousemove", (e) => {
      if (!head) return;
      const f = posFreq(e);
      let lvl = "";
      if (last) {
        const i = math.nearestBin(head, f, last.db.length);
        if (i >= 0 && i < last.db.length) lvl = ` · ${last.db[i].toFixed(1)} ${units()}`;
      }
      $("sp-cursor").textContent = `${fmtF(f)} MHz${lvl}`;
    });
    cv.addEventListener("click", (e) => {
      if (!head || dragged) return;
      marks[e.shiftKey ? 1 : 0] = posFreq(e);
      redraw();
    });
    cv.addEventListener("mouseleave", () => { $("sp-cursor").textContent = ""; });
    cv.addEventListener("dblclick", (e) => {
      const s = sel();
      if (!head || !s || s.kind !== "device" || head.source === "recording") return;
      $("sp-freq").value = mhz(posFreq(e)); start();
    });
  }
  $("sp-trace").addEventListener("keydown", (e) => {
    if (!head || e.ctrlKey || e.metaKey || e.altKey) return;
    const w = win.b - win.a;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") setWindow(math.window(win.a + (e.key === "ArrowLeft" ? -0.2 : 0.2) * w, w));
    else if (e.key === "+" || e.key === "=") zoomBy(1 / 2);
    else if (e.key === "-" || e.key === "_") zoomBy(2);
    else if (e.key === "Home" || e.key === "0") setWindow({a: 0, b: 1});
    else return;
    e.preventDefault();
  });

  // The overview: drag across a part to look closer there, drag that part or
  // one of its edges, or click elsewhere to go there.
  let picking = null;
  $("sp-over").addEventListener("pointerdown", (e) => {
    if (!head || e.button > 0) return;
    const at = across(e), near = 7 / $("sp-over").clientWidth;
    const edge = whole() ? null : Math.abs(at - win.a) < near ? win.b : Math.abs(at - win.b) < near ? win.a : null;
    picking = {at: edge ?? at, down: e.clientX, move: edge === null && !whole() && at > win.a && at < win.b, win, moved: false};
    $("sp-over").setPointerCapture(e.pointerId);
  });
  $("sp-over").addEventListener("pointermove", (e) => {
    if (!picking || (!picking.moved && Math.abs(e.clientX - picking.down) < 4)) return;
    picking.moved = true;
    const at = Math.max(0, Math.min(1, across(e))), {a, b} = picking.win;
    if (picking.move) setWindow(math.window(a + at - picking.at, b - a));
    else setWindow(math.window(Math.min(at, picking.at), Math.max(least(), Math.abs(at - picking.at))));
  });
  $("sp-over").addEventListener("pointerup", (e) => {
    if (picking && !picking.moved && !whole()) { const w = win.b - win.a; setWindow(math.window(across(e) - w / 2, w)); }
    picking = null;
  });
  $("sp-over").addEventListener("pointercancel", () => { picking = null; });

  $("sp-zin").addEventListener("click", () => zoomBy(1 / 2));
  $("sp-zout").addEventListener("click", () => zoomBy(2));
  $("sp-zfit").addEventListener("click", () => setWindow({a: 0, b: 1}));
  $("sp-zmark").addEventListener("click", () => {
    if (!head || marks[0] === null) return;
    const w = Math.max(least(), Math.min(1 / 8, win.b - win.a));
    setWindow(math.window(math.xOf(head, marks[0], 1, head.bins) - w / 2, w));
  });
  $("sp-band").addEventListener("change", tuneBand);

  // The level range: following the band, or fixed so that two pictures compare.
  function setLevels() {
    const auto = $("sp-auto").checked;
    if (auto) fixed = null;
    else if (!fixed) fixed = (levels() || [-110, -30]).map((v, k) => 5 * (k ? Math.ceil(v / 5) : Math.floor(v / 5)));
    else {
      const next = [parseFloat($("sp-low").value), parseFloat($("sp-top").value)];
      if (next.every((v) => Math.abs(v) <= 250) && next[1] - next[0] >= 5) fixed = next;
    }
    $("sp-fixed").hidden = auto;
    [$("sp-low").value, $("sp-top").value] = fixed || ["", ""];
    if (head) { paintWaterfall(); redraw(); }
  }
  for (const id of ["sp-auto", "sp-low", "sp-top"]) $(id).addEventListener("change", setLevels);

  // What is on screen, for other scripts and the browser tests.
  sdrbox.spectrum = {
    view: () => (head ? {low: freqOf(0), high: freqOf(1), whole: whole()} : null),
    levels,
  };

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
    const n = last.db.length;  // of the bins whose middle is on screen
    marks[0] = math.binFreq(head, math.peak(last.db, Math.ceil(win.a * n - 0.5), Math.floor(win.b * n - 0.5)), n);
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

  new ResizeObserver(() => { if (head) show(); else if (!started) placeholder(); }).observe($("sp-wrap"));
  let lastLoad = Date.now();
  sdrbox.panels.push({
    async render() {
      // The radios' busy state changes with the stations; refresh now and then.
      if (Date.now() - lastLoad > 10000 && !es) { lastLoad = Date.now(); await loadSources(); }
    },
  });
  placeholder();
  loadSources();
})();
