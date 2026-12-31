// Side by side: two free radios on the same band, which one hears it better
// (docs/side-by-side.md). Rows come from /api/spectrum/stream, one stream for each
// radio, as in the live spectrum. The dBFS of two radios say nothing about each other:
// everything here is in dB over the radio's own noise, in the same width for both.
(() => {
  const {esc, api} = sdrbox;
  const HEARD = 6, ALSO = 3;   // dB over the noise: a signal, and the same one at the other radio
  const FULL = 0.5;            // more of the band than this over the noise: the floor is a guess
  const SAME = 1;              // dB: less is no difference
  const EDGE = 0.4;            // of the sample rate to each side of the middle, before filters fall off
  const MIDDLE = 3.5;          // bins beside the middle, where many radios have a line of their own
  const APART = 4000;          // Hz between two signals; closer ones count as one
  const OFF_PPM = 40, OFF_ALONE = 10;  // how far two crystals may differ; with one signal to go by
  const SHORT = 0.05;          // of the time on the air: less is a matter of luck at each radio
  const MOST = 40;             // signals in the table

  // ---- the maths, free of the page (the browser tests call it) ----
  const middleOf = (list) => {
    const a = [...list].sort((x, y) => x - y), m = a.length >> 1;
    return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
  };
  const dB = (x) => 10 * Math.log10(x);

  // A spectrum {frequency, rate, power: [power per Hz of each bin]} in n cells of `step`
  // Hz from `lo`. Whole power is kept, however wide the bins are. NaN: nothing known.
  function cells(s, lo, step, n) {
    const m = s.power.length, wide = s.rate / m, first = s.frequency - s.rate / 2 - wide / 2;
    const sum = new Float64Array(m + 1);
    for (let i = 0; i < m; i++) sum[i + 1] = sum[i] + s.power[i];
    const upTo = (f) => {
      const at = Math.max(0, Math.min(m, (f - first) / wide)), i = Math.min(m - 1, Math.floor(at));
      return sum[i] + (at - i) * s.power[i];
    };
    return Float64Array.from({length: n}, (_, c) => {
      const from = lo + c * step, to = from + step;
      if (from < s.frequency - EDGE * s.rate - step || to > s.frequency + EDGE * s.rate + step) return NaN;
      if (to > s.frequency - MIDDLE * wide && from < s.frequency + MIDDLE * wide) return NaN;
      return (upTo(to) - upTo(from)) * wide / step;
    });
  }
  // How often each cell had a signal: the most of its bins. A spectrum without it had them always.
  function often(s, lo, step, n) {
    if (!s.often) return new Float64Array(n).fill(1);
    const m = s.often.length, bin = (f) => Math.round((f - s.frequency) / s.rate * m + m / 2);
    return Float64Array.from({length: n}, (_, c) => {
      let most = 0;
      for (let i = Math.max(0, bin(lo + c * step)); i <= Math.min(m - 1, bin(lo + (c + 1) * step)); i++) most = Math.max(most, s.often[i]);
      return most;
    });
  }
  // The noise: what a tenth of the band lies under, so that signals may fill most of it.
  function floor(row) {
    const known = row.filter((v) => v > 0).sort();
    return known.length ? known[Math.floor(known.length / 10)] : NaN;
  }
  // How many cells B stands above A: two crystals never agree. The two pictures are laid
  // on each other where most of their signals meet; a small distance wins over a large one.
  function offset(a, b, most) {
    const cut = (row) => row.map((v) => (v > 2 ? Math.min(20, dB(v)) : 0));
    const x = cut(a), y = cut(b);
    let best = 0, top = 0;
    for (let lag = -most; lag <= most; lag++) {
      let sum = 0;
      for (let i = Math.max(0, -lag); i < Math.min(x.length, y.length - lag); i++) sum += Math.min(x[i], y[i + lag]);
      sum *= 1 - 0.3 * Math.abs(lag) / (most + 1);
      if (sum > top * 1.001 || (sum > 0 && sum >= top * 0.999 && Math.abs(lag) < Math.abs(best))) { best = lag; top = Math.max(top, sum); }
    }
    return best;
  }
  function runs(a, b, gap) {
    const out = [];
    let now = null;
    for (let i = 0; i < a.length; i++) {
      if (!(Math.max(a[i], b[i]) >= 10 ** (HEARD / 10))) continue;
      if (now && i - now.to <= gap) now.to = i; else out.push(now = {from: i, to: i});
    }
    return out;
  }
  // Two spectra {frequency, rate, power, often: share of the time with a signal} -> their
  // traces over the noise and the signals in them. Short ones are counted, not compared.
  function compare(a, b) {
    const step = Math.max(a.rate / a.power.length, b.rate / b.power.length);
    const low = Math.max(a.frequency - EDGE * a.rate, b.frequency - EDGE * b.rate);
    const high = Math.min(a.frequency + EDGE * a.rate, b.frequency + EDGE * b.rate);
    const n = Math.floor((high - low) / step);
    if (!(n >= 16)) return null;
    const over = (s, lo) => { const row = cells(s, lo, step, n), f = floor(row); return row.map((v) => v / f); };
    const A = over(a, low);
    let B = over(b, low), lag = offset(A, B, Math.min(n >> 3, Math.ceil(OFF_PPM * 1e-6 * a.frequency / step)));
    const gap = Math.max(1, Math.round(APART / step));
    if (lag) {
      const moved = over(b, low + lag * step), near = Math.abs(lag * step) <= OFF_ALONE * 1e-6 * a.frequency;
      const both = runs(A, moved, gap).filter((r) => [A, moved].every((row) => row.subarray(r.from, r.to + 1).some((v) => v >= 10 ** (ALSO / 10))));
      if (both.length > 1 || near) B = moved; else lag = 0;
    }
    const oftenA = often(a, low, step, n), oftenB = often(b, low + lag * step, step, n), all = runs(A, B, gap);
    const steady = all.filter(({from, to}) => [oftenA, oftenB].some((row) => row.subarray(from, to + 1).some((v) => v >= SHORT)));
    const signals = steady.map(({from, to}) => {
      const lo = Math.max(0, from - 1), hi = Math.min(n - 1, to + 1);
      const one = (row) => {
        let sum = 0, known = 0, top = 0, at = 0, weight = 0;
        for (let i = lo; i <= hi; i++) {
          if (!Number.isFinite(row[i])) continue;
          known++; sum += row[i] - 1; top = Math.max(top, row[i]);
          const w = Math.max(0, row[i] - 1); weight += w; at += w * i;
        }
        return {heard: top >= 10 ** (ALSO / 10) && sum > 0, level: known && sum > 0 ? dB(sum / known) : null, at, weight};
      };
      const x = one(A), y = one(B), loud = !y.heard || (x.heard && x.level >= y.level) ? x : y;
      return {hz: low + (loud.at / loud.weight + 0.5) * step, width: (to - from + 1) * step,
              a: x.heard ? x.level : null, b: y.heard ? y.level : null,
              diff: x.heard && y.heard ? x.level - y.level : null};
    });
    const known = [...A.keys()].filter((i) => A[i] > 0 && B[i] > 0);
    const busy = known.filter((i) => Math.max(A[i], B[i]) >= 2).length / Math.max(1, known.length);
    const db = (row) => Float32Array.from(row, (v) => (v > 0 ? Math.max(-6, dB(v)) : NaN));
    return {low, step, n, a: db(A), b: db(B), shift: lag * step, signals, short: all.length - signals.length, full: busy > FULL};
  }
  // What it comes to: which signals both hear, by how much one is better, and for how many.
  function summary(signals) {
    const both = signals.filter((s) => s.diff !== null), diffs = both.map((s) => s.diff);
    return {both: both.length, onlyA: signals.filter((s) => s.b === null).length, onlyB: signals.filter((s) => s.a === null).length,
            diff: both.length ? middleOf(diffs) : null, least: Math.min(...diffs), most: Math.max(...diffs)};
  }
  function verdict(res, A, B) {
    const {both, onlyA, onlyB, diff, least, most} = summary(res.signals), out = [];
    if (!res.signals.length) return ["No signal stands out of the noise at either radio. Choose a busier band, or measure longer."];
    const many = (n) => (n === 1 ? "1 signal" : `${n} signals`);
    if (!both) out.push("No signal is heard by both.");
    else if (Math.abs(diff) < SAME) out.push(`No clear difference: ${both === 1 ? "the signal" : `the ${both} signals`} that both hear ${both === 1 ? "comes" : "come"} out within 1 dB${both === 1 ? "" : " in the middle"}.`);
    else {
      const [low, high] = diff > 0 ? [least, most] : [-most, -least], spread = both > 1 && high - low >= 1;
      out.push(`${diff > 0 ? A : B} hears ${both === 1 ? "the signal" : `the ${both} signals`} that both have ${Math.abs(diff).toFixed(1)} dB better` +
        (spread ? ` in the middle (from ${low.toFixed(1)} to ${high.toFixed(1)} dB).` : "."));
    }
    for (const [n, who] of [[onlyA, A], [onlyB, B]]) if (n) out.push(`${many(n)} ${n === 1 ? "was" : "were"} heard by ${who} only.`);
    if (both && both < 3) out.push("That is little to go by: take it as a hint.");
    if (res.full) out.push("Signals fill most of this band, so the noise under them is a guess.");
    return out;
  }
  // The antennas were changed over between two results of the same radios. What changed its
  // sign belongs to the antennas, what stayed belongs to the radios. Both in dB:
  // antenna > 0: the one that was on A first is better; radio > 0: A is the better radio.
  function swapped(first, second) {
    const near = Math.max(first.step, second.step) * 4, antenna = [], radio = [];
    for (const s of first.signals) {
      if (s.diff === null) continue;
      const t = second.signals.filter((o) => o.diff !== null && Math.abs(o.hz - s.hz) <= Math.max(near, s.width / 2))
        .sort((x, y) => Math.abs(x.hz - s.hz) - Math.abs(y.hz - s.hz))[0];
      if (t) { antenna.push((s.diff - t.diff) / 2); radio.push((s.diff + t.diff) / 2); }
    }
    return antenna.length ? {signals: antenna.length, antenna: middleOf(antenna), radio: middleOf(radio)} : null;
  }
  sdrbox.sideMath = {compare, summary, verdict, swapped};

  // ---- the panel ----
  const FPS = 5, HEIGHT = 110;
  const box = document.createElement("div");
  const side = (k) => `<label>Radio ${k.toUpperCase()} <select id="sb-${k}" style="width:auto;max-width:100%"></select></label>
        <label title="Gain in dB, or auto: the radio sets it by itself">gain <input id="sb-gain-${k}" placeholder="auto" aria-label="Gain of radio ${k.toUpperCase()}" style="width:58px"></label>`;
  box.innerHTML = `<h2>Side by side <span class="sub">two radios on one band: which hears it better</span></h2>
    <div class="card" id="sb-card">
      <style>
        #sb-card .row { margin-top: 0; margin-bottom: 8px; align-items: center; gap: 8px 12px; flex-wrap: wrap; }
        #sb-card .row > * { flex: 0 1 auto; }
        #sb-card canvas { display: block; width: 100%; background: #0b0e13; }
        #sb-trace { height: 190px; border-radius: 6px 6px 0 0; } #sb-diff { height: 90px; border-top: 1px solid #39404e; }
        .sb-wf { position: relative; margin-top: 6px; } .sb-wf canvas { height: ${HEIGHT}px; border-radius: 6px; image-rendering: pixelated; }
        .sb-wf span { position: absolute; left: 6px; top: 4px; padding: 0 6px; border-radius: 4px; background: rgb(0 0 0 / .65); color: #e6e9ef; font-size: 12px; }
        .sb-key { display: inline-block; width: 26px; height: 10px; vertical-align: -1px; background: #0b0e13; }
        .sb-key.a { background: #5674bb; } .sb-key.b { height: 0; border-top: 2px solid #f5a524; background: none; vertical-align: 4px; }
      </style>
      <div class="row small">${side("a")}</div>
      <div class="row small">${side("b")}</div>
      <div class="row small">
        <select id="sb-band" aria-label="Band" title="The middle of a band that both radios reach" style="width:150px"><option value="">Band…</option></select>
        <label>MHz <input id="sb-freq" type="number" step="0.001" min="0" style="width:112px"></label>
        <label title="Sample rate: how much of the band each radio takes">width <select id="sb-rate" style="width:auto"></select></label>
        <label title="Levels are averaged over so long. Longer finds weaker signals">average <select id="sb-time" style="width:auto">
          <option value="5">5 s</option><option value="15" selected>15 s</option><option value="60">1 min</option><option value="600">10 min</option></select></label>
        <button class="primary" id="sb-go" disabled>Start</button><button id="sb-stop" disabled>Stop</button>
      </div>
      <div class="muted small" id="sb-info" role="status">Two radios that no station uses are needed.</div>
      <div id="sb-out" hidden>
        <p id="sb-verdict" role="status" style="margin:10px 0 6px"></p>
        <div class="small" id="sb-keys" style="margin:4px 0"><span class="sb-key a"></span> <span id="sb-name-a"></span> (filled) &nbsp;
          <span class="sb-key b"></span> <span id="sb-name-b"></span> (line) &nbsp; <span class="muted">dB over each radio's own noise</span></div>
        <canvas id="sb-trace" role="img" aria-label="Both spectra over their noise"></canvas>
        <canvas id="sb-diff" role="img" aria-label="Difference between the two radios"></canvas>
        <div class="sp-ticks muted small" id="sb-axis" aria-hidden="true"></div>
        <div class="sb-wf"><canvas id="sb-wf-a" aria-hidden="true"></canvas><span id="sb-wn-a"></span></div>
        <div class="sb-wf"><canvas id="sb-wf-b" aria-hidden="true"></canvas><span id="sb-wn-b"></span></div>
        <h3>Signals</h3>
        <div style="max-height:300px;overflow:auto"><table id="sb-table"></table></div>
        <h3>Antenna or radio?</h3>
        <p class="small" style="margin:4px 0">Keep this result, change the two antenna cables over and start again. What moves with the cables comes from the antennas, what stays comes from the radios.</p>
        <button class="small" id="sb-keep">Keep this result</button> <span class="small" id="sb-kept" role="status"></span>
      </div>
      <div class="muted small" style="margin-top:8px">The levels of two radios in dBFS cannot be compared, their gain and converters differ. So each is measured from its own noise.
        A radio with too much gain can look worse than its antenna is.</div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("sb-" + id);
  const mhz = (f) => (f / 1e6).toFixed(3);
  const put = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };
  const ramp = Array.from({length: 256}, (_, i) => {
    const x = i / 255, c = (v) => Math.round(255 * Math.min(1, Math.max(0, v)));
    return [c(1.6 * x - 0.4), c(1.3 * x - 0.05), c(x < 0.5 ? 0.25 + x : 1.4 - 1.4 * x)];
  });
  let sources = null, feeds = [], result = null, kept = null, drawn = 0;
  let ended = false;  // the line under the buttons says why the last one ended: it stays
  let run = null;  // {a, b: {name, es, head, power, rows, noise}, wanted Hz}

  function info(text, err) { $("info").className = err ? "err" : "muted small"; $("info").textContent = text; }
  const radio = (k) => sources?.devices.find((d) => d.name === $(k).value);

  async function load() {
    if (window.SDRBOX_REPLAY) return info("This panel needs two live radios: it does not play in the recorded demo.");
    let r;
    try { r = await api("/api/spectrum/sources"); } catch { return; }  // login form shown
    if (!r.ok) return;
    sources = await r.json();
    const free = sources.devices.filter((d) => d.ok);
    for (const k of ["a", "b"]) {
      const keep = $(k).value;
      sdrbox.patch($(k), sources.devices.map((d) => `<option value="${esc(d.name)}" ${d.ok ? "" : "disabled"}>${esc(d.name)} (${esc(d.driver)})${d.ok ? "" : " · " + esc(d.why)}</option>`).join(""));
      if (free.some((d) => d.name === keep)) $(k).value = keep; else $(k).selectedIndex = -1;
    }
    if (!radio("a") || !radio("b")) {
      // Two of a kind first: they differ in the antenna and little else.
      const first = radio("a") || free.find((d) => d !== radio("b") && free.some((o) => o !== d && o.driver === d.driver)) || free.find((d) => d !== radio("b"));
      $("a").value = first?.name ?? "";
      const second = radio("b") || free.find((d) => d !== first && d.driver === first?.driver) || free.find((d) => d !== first);
      $("b").value = second?.name ?? "";
      if (!$("freq").value && first) $("freq").value = mhz(first.freq);
    }
    if ($("band").options.length < 2) {
      const groups = [...new Set(sources.bands.map((b) => b.group))];
      $("band").innerHTML = '<option value="">Band…</option>' + groups.map((g) => `<optgroup label="${esc(g)}">` +
        sources.bands.filter((b) => b.group === g).map((b) => `<option value="${esc(b.id)}">${esc(b.label)}</option>`).join("") + "</optgroup>").join("");
    }
    offer();
  }

  // Rates that go together: the same, or each radio's nearest to the other's.
  function pairs(a, b) {
    const out = new Map();
    for (const x of a.rates) {
      const y = b.rates.reduce((best, r) => (Math.abs(Math.log(r / x)) < Math.abs(Math.log(best / x)) ? r : best));
      if (Math.max(x, y) / Math.min(x, y) <= 1.5) out.set(`${x},${y}`, [x, y]);
    }
    if (!out.size) out.set(`${a.rate},${b.rate}`, [a.rate, b.rate]);
    return [...out.values()];
  }
  const MS = (r) => +(r / 1e6).toFixed(3);
  function offer() {
    const a = radio("a"), b = radio("b"), ready = a && b && a !== b;
    $("go").disabled = !ready;
    if (!ready) {
      if (run || ended) return;
      const free = sources.devices.filter((d) => d.ok), busy = sources.devices.filter((d) => !d.ok);
      info(a && a === b ? "Choose two different radios." : `Two free radios are needed, ${free.length ? `only ${free.map((d) => d.name).join(", ")} is free` : "none is free"}.` +
        (busy.length ? " " + busy.map((d) => `${d.name}: ${d.why}`).join(". ") + "." : " Plug in a second one."));
      return;
    }
    const all = pairs(a, b), keep = $("rate").value;
    sdrbox.patch($("rate"), all.map(([x, y]) => `<option value="${x},${y}">${x === y ? MS(x) : `${MS(x)} and ${MS(y)}`} MS/s</option>`).join(""));
    const usual = all.find(([x]) => x === a.rate) || all.find(([x, y]) => Math.min(x, y) >= 2e6) || all.at(-1);
    $("rate").value = all.some((p) => p.join() === keep) ? keep : usual.join();
    for (const o of $("band").querySelectorAll("option[value]:not([value=''])")) {
      const s = sources.bands.find((x) => x.id === o.value), mid = (s.start + s.stop) / 2;
      o.disabled = [a, b].some((d) => mid < d.min_freq || mid > d.max_freq);
    }
    if (run || ended) return;
    const seen = feeds.filter((f) => [a, b].some((d) => f.source === "device:" + d.name) && f.viewers);
    info(seen.length ? `${seen.map((f) => f.label).join(" and ")} ${seen.length > 1 ? "are" : "is"} open in a live spectrum: Start tunes it there, too.` : "Press Start. Both radios are held until you stop.");
  }

  function stop(text, err) {
    if (run) for (const k of ["a", "b"]) run[k].es?.close();
    run = null;
    $("stop").disabled = true; $("go").textContent = "Start";
    ended = !!text;
    if (text) info(text, err);
  }

  function start() {
    const a = radio("a"), b = radio("b"), wanted = parseFloat($("freq").value) * 1e6;
    if (!a || !b || a === b) return;
    if (!(wanted > 0)) return info("Type a frequency in MHz.", true);
    stop();
    const rates = $("rate").value.split(",").map(Number);
    // A little beside what was asked for: the very middle is cut out (MIDDLE).
    const tuned = Math.round(wanted + 0.04 * Math.min(...rates));
    result = null; drawn = 0;
    run = {wanted, a: {name: a.name}, b: {name: b.name}};
    const mine = run;
    for (const [i, k] of ["a", "b"].entries()) {
      const s = run[k], rate = rates[i];
      // Bins of about 1 kHz, and as many samples in a row as the radio has.
      const bins = sources.bins.find((n) => n >= 1024 && rate / n <= 1300) ?? 8192, size = Math.min(8192, bins);
      const average = Math.max(1, Math.min(32, Math.floor(rate / FPS / size)));
      const q = new URLSearchParams({source: "device:" + s.name, freq: String(tuned), rate: String(rate), bins: String(size), fps: String(FPS), average: String(average)});
      const gain = $("gain-" + k).value.trim();
      if (gain && gain.toLowerCase() !== "auto") q.set("gain", gain);
      const url = "/api/spectrum/stream?" + q, es = s.es = new EventSource(url);
      const over = (why, err) => { if (run === mine) { stop(`${s.name} stopped: ${why}. ${run[k === "a" ? "b" : "a"].name} was let go, too.`, err); load(); } };
      es.addEventListener("start", (e) => { s.head = JSON.parse(e.data); s.power = null; s.rows = 0; });
      es.addEventListener("row", (e) => { if (run === mine && s.head) row(k, s, JSON.parse(e.data)); });
      es.addEventListener("end", (e) => over(JSON.parse(e.data).reason));
      es.addEventListener("error", async (e) => {
        if (e.data) return over(JSON.parse(e.data).error, true);
        if (run !== mine || es.readyState !== EventSource.CLOSED) return;
        const r = await api(url + "&once=1").catch(() => null);
        let why = "the view ended";
        if (r && !r.ok) { try { why = (await r.json()).detail; } catch { /* keep */ } }
        over(why, true);
      });
    }
    for (const k of ["a", "b"]) { put("name-" + k, run[k].name); put("wn-" + k, run[k].name); }
    $("stop").disabled = false; $("go").textContent = "Start again";
    info("starting…");
  }

  // One row of one radio into its average, in power, and onto its waterfall.
  function row(k, s, r) {
    const bytes = Uint8Array.from(atob(r.data), (c) => c.charCodeAt(0)), n = bytes.length;
    const hz = (s.head.enbw_bins || 1.5) * s.head.sample_rate / n, now = new Float64Array(n);
    for (let i = 0; i < n; i++) now[i] = 10 ** ((r.min_db + bytes[i] / 255 * (r.max_db - r.min_db)) / 10) / hz;
    if (!s.power) { s.power = new Float64Array(n); s.often = new Float64Array(n); }
    const share = 1 / Math.min(s.rows + 1, FPS * Number($("time").value));  // a plain mean at first
    const signal = 2.5 * floor(now);
    for (let i = 0; i < n; i++) {
      s.power[i] += share * (now[i] - s.power[i]);
      s.often[i] += share * ((now[i] > signal ? 1 : 0) - s.often[i]);
    }
    s.rows++;
    s.lost = r.overflows || 0;
    s.now = {frequency: s.head.frequency, rate: s.head.sample_rate, power: now};
    if (run.a.head && run.b.head) $("out").hidden = false;
    waterfall(k, s);
    if (run.a.power && run.b.power && Date.now() - drawn > 700) { drawn = Date.now(); work(); }
  }

  function work() {
    const of = (s) => ({frequency: s.head.frequency, rate: s.head.sample_rate, power: s.power, often: s.often});
    result = compare(of(run.a), of(run.b));
    if (!result) return stop("The two radios have too little of the band in common.", true);
    result.names = [run.a.name, run.b.name];
    result.wanted = run.wanted; result.run = run;
    const seconds = Math.min(run.a.rows, run.b.rows) / FPS, all = Number($("time").value);
    const lost = [run.a, run.b].filter((s) => s.lost).map((s) => s.name);
    const mine = Math.abs(result.shift) >= result.step ? ` ${run.b.name} shows signals ${(Math.abs(result.shift) / 1e3).toFixed(1)} kHz ${result.shift > 0 ? "higher" : "lower"} (${Math.abs(result.shift / run.wanted * 1e6).toFixed(1)} ppm): evened out here, Calibration corrects it.` : "";
    info(`${mhz(result.low)} to ${mhz(result.low + result.n * result.step)} MHz · ${seconds < all ? `averaged over ${Math.round(seconds)} of ${all} s` : `average of the last ${all} s`}.` +
      mine + (lost.length ? ` ${lost.join(" and ")} lost samples: try a smaller width.` : "") +
      (sources.simulated && run.a.head.sample_rate !== run.b.head.sample_rate ? " Made-up radios with other rates may have other signals." : ""));
    draw();
  }

  function prepare(cv) {
    const W = cv.clientWidth, H = cv.clientHeight, k = Math.min(2, window.devicePixelRatio || 1);
    if (!W || !H) return null;
    const w = Math.round(W * k), h = Math.round(H * k);
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
    const c = cv.getContext("2d");
    c.setTransform(w / W, 0, 0, h / H, 0, 0);
    c.fillStyle = "#0b0e13"; c.fillRect(0, 0, W, H);
    c.font = "11px system-ui, sans-serif"; c.lineWidth = 1;
    return {c, W, H};
  }
  // The strongest cell of each column, so that a narrow carrier never vanishes.
  function columns(cell, W) {
    const n = cell.length;
    return Float32Array.from({length: W}, (_, x) => {
      let v = NaN;
      for (let i = Math.floor(x * n / W); i < Math.max(Math.floor(x * n / W) + 1, Math.floor((x + 1) * n / W)); i++) if (!(cell[i] <= v) && !Number.isNaN(cell[i])) v = cell[i];
      return v;
    });
  }

  function draw() {
    const [A, B] = result.names, p = prepare($("trace")), q = prepare($("diff"));
    put("verdict", verdict(result, A, B).join(" "));
    if (p && q) { traces(p); difference(q, A, B); axis(p.W); }
    table(A, B);
    swap();
  }
  function lines({c, W, H}, y, from, to, step, unit) {
    c.strokeStyle = "rgba(255,255,255,.1)"; c.fillStyle = "rgba(255,255,255,.8)";
    for (let v = from; v <= to; v += step) {
      c.beginPath(); c.moveTo(0, y(v)); c.lineTo(W, y(v)); c.stroke();
      c.lineWidth = 3; c.strokeStyle = "#0b0e13";  // a rim: the words stay readable on a trace
      if (y(v) > 11 && y(v) < H) c.strokeText(`${unit && v > 0 ? "+" : ""}${v} dB`, 4, y(v) - 2);
      c.lineWidth = 1; c.strokeStyle = "rgba(255,255,255,.1)";
      if (y(v) > 11 && y(v) < H) c.fillText(`${unit && v > 0 ? "+" : ""}${v} dB`, 4, y(v) - 2);
    }
  }
  function traces(p) {
    const {c, W, H} = p, cols = Math.round(W), a = columns(result.a, cols), b = columns(result.b, cols);
    const top = Math.max(30, 10 * Math.ceil((Math.max(...a.filter(Number.isFinite), ...b.filter(Number.isFinite)) + 3) / 10));
    const y = (v) => H - (v + 6) / (top + 6) * H;
    c.fillStyle = "#5674bb";
    a.forEach((v, x) => { if (!Number.isNaN(v)) c.fillRect(x, y(v), 1.05, H - y(v)); });
    for (const style of ["#0b0e13", "#f5a524"]) {
      c.strokeStyle = style; c.lineWidth = style === "#f5a524" ? 1.6 : 3.4; c.beginPath();
      let pen = false;
      b.forEach((v, x) => { if (Number.isNaN(v)) pen = false; else if (pen) c.lineTo(x + 0.5, y(v)); else { c.moveTo(x + 0.5, y(v)); pen = true; } });
      c.stroke();
    }
    lines(p, y, 0, top, top > 45 ? 20 : 10);
  }
  function difference(p, A, B) {
    const {c, W, H} = p, cols = Math.round(W), n = result.n;
    // Only where there is a signal: between two noises there is nothing to compare.
    const d = Float32Array.from(result.a, (v, i) => (Math.max(v, result.b[i]) >= ALSO ? Math.max(0, v) - Math.max(0, result.b[i]) : 0));
    const most = Math.min(30, Math.max(10, 10 * Math.ceil(d.reduce((m, v) => Math.max(m, Math.abs(v) || 0), 0) / 10)));
    const y = (v) => H / 2 - Math.max(-1, Math.min(1, v / most)) * (H / 2 - 4);
    lines(p, y, -most, most, most, true);
    c.fillStyle = "#e6e9ef";
    for (let x = 0; x < cols; x++) {
      let v = 0;
      for (let i = Math.floor(x * n / cols); i < Math.max(Math.floor(x * n / cols) + 1, Math.floor((x + 1) * n / cols)); i++) if (Math.abs(d[i]) > Math.abs(v)) v = d[i];
      if (v) c.fillRect(x, Math.min(y(0), y(v)), 1.05, Math.max(1, Math.abs(y(v) - y(0))));
    }
    c.fillStyle = "rgba(255,255,255,.75)"; c.textAlign = "right";
    c.fillText(`${A} better ↑`, W - 6, 13); c.fillText(`${B} better ↓`, W - 6, H - 5);
    c.textAlign = "start";
  }
  function axis(W) {
    const {low, step, n} = result, high = low + n * step;
    sdrbox.patch($("axis"), sdrbox.spectrumMath.ticks(low, high, Math.max(2, Math.floor(W / 70))).map((f) =>
      `<span style="left:${((f - low) / (high - low) * 100).toFixed(2)}%">${mhz(f)}</span>`).join(""));
  }
  function waterfall(k, s) {
    const cv = $("wf-" + k), W = Math.round(cv.clientWidth), other = run[k === "a" ? "b" : "a"];
    if (!W || !other.head) return;
    if (cv.width !== W || cv.height !== HEIGHT) { cv.width = W; cv.height = HEIGHT; }
    const c = cv.getContext("2d"), heads = [s.head, other.head];
    const low = Math.max(...heads.map((h) => h.frequency - EDGE * h.sample_rate)), high = Math.min(...heads.map((h) => h.frequency + EDGE * h.sample_rate));
    const cell = cells(s.now, low, (high - low) / W, W), noise = floor(cell);
    c.drawImage(cv, 0, 0, W, HEIGHT - 1, 0, 1, W, HEIGHT - 1);
    const img = c.createImageData(W, 1);
    for (let x = 0; x < W; x++) img.data.set([...(cell[x] > 0 ? ramp[Math.max(0, Math.min(255, Math.round((dB(cell[x] / noise) + 4) * 5)))] : [0, 0, 0]), 255], 4 * x);
    c.putImageData(img, 0, 0);
  }
  function table(A, B) {
    const strong = [...result.signals].sort((x, y) => Math.max(y.a ?? -99, y.b ?? -99) - Math.max(x.a ?? -99, x.b ?? -99)).slice(0, MOST).sort((x, y) => x.hz - y.hz);
    const level = (v) => (v === null ? '<span class="muted">not heard</span>' : `${v.toFixed(1)} dB`);
    const width = (w) => (w >= 1e6 ? `${(w / 1e6).toFixed(2)} MHz` : `${Math.round(w / 1e3) || 1} kHz`);
    sdrbox.patch($("table"), strong.length
      ? `<tr><th>MHz</th><th>Width</th><th>${esc(A)}, over noise</th><th>${esc(B)}, over noise</th><th>Better</th></tr>` + strong.map((s) =>
        `<tr><td>${mhz(s.hz)}</td><td>${width(s.width)}</td><td>${level(s.a)}</td><td>${level(s.b)}</td><td>${s.diff === null ? `${esc(s.a === null ? B : A)} only`
          : Math.abs(s.diff) < SAME ? "the same" : `${esc(s.diff > 0 ? A : B)} by ${Math.abs(s.diff).toFixed(1)} dB`}</td></tr>`).join("") +
        (result.signals.length > MOST ? `<tr><td class="muted" colspan="5">${result.signals.length - MOST} weaker ones are not listed.</td></tr>` : "") +
        (result.short ? `<tr><td class="muted" colspan="5">${result.short} shorter than a twentieth of the time: left out, each radio catches them by luck.</td></tr>` : "")
      : '<tr><td class="empty">No signal over the noise yet.</td></tr>');
  }
  // After the cables were changed over: whose difference is it?
  function swap() {
    $("keep").disabled = !result.signals.some((s) => s.diff !== null);
    if (!kept) return;
    if (kept.names.join() !== result.names.join() || kept.wanted !== result.wanted) return put("kept", "The kept result is of other radios or another frequency.");
    if (kept.run === result.run) return put("kept", "Kept. Press Stop, change the two cables over, then press Start.");
    const [A, B] = result.names, s = swapped(kept, result);
    if (!s) return put("kept", "No signal is in both results yet.");
    const say = (v, first, second, what) => (Math.abs(v) < SAME ? `the ${what} come out the same` : `${v > 0 ? first : second} is ${Math.abs(v).toFixed(1)} dB better`);
    put("kept", `With the cables changed over (${s.signals} signal${s.signals === 1 ? "" : "s"}): of the antennas, ${say(s.antenna, `the one that was on ${A} first`, `the one that was on ${B} first`, "two")}; of the radios, ${say(s.radio, A, B, "two")}.`);
  }

  for (const k of ["a", "b"]) $(k).addEventListener("change", () => { stop(); offer(); });
  $("band").addEventListener("change", () => {
    const b = sources?.bands.find((x) => x.id === $("band").value), all = [...$("rate").options].map((o) => o.value);
    $("band").value = "";
    if (!b) return;
    $("freq").value = mhz((b.start + b.stop) / 2);
    const least = (v) => 2 * EDGE * Math.min(...v.split(",").map(Number));
    $("rate").value = all.find((v) => least(v) >= b.stop - b.start) ?? all.at(-1);
    if (!$("go").disabled) start();
  });
  $("go").addEventListener("click", start);
  $("stop").addEventListener("click", () => { stop("Stopped. The radios are free again."); load(); });
  for (const id of ["freq", "gain-a", "gain-b"]) $(id).addEventListener("keydown", (e) => { if (e.key === "Enter" && !$("go").disabled) start(); });
  $("keep").addEventListener("click", () => { if (result) { kept = result; swap(); } });
  // Out of sight, the radios go back: another tab, another page, or Hide.
  document.addEventListener("visibilitychange", () => { if (document.hidden && run) stop("Stopped, because the page was hidden."); });
  window.addEventListener("pagehide", () => stop());
  new MutationObserver(() => { if (run && box.classList.contains("folded")) stop("Stopped, because the panel was hidden."); })
    .observe(box, {attributes: true, attributeFilter: ["class"]});
  sdrboxResized(() => { if (result && !$("out").hidden) draw(); }).observe($("card"));

  let last = 0;
  sdrbox.panels.push({
    async render(st) {
      feeds = st?.spectrum?.feeds || [];
      if (!run && Date.now() - last > 10000) { last = Date.now(); await load(); }
    },
  });
})();
