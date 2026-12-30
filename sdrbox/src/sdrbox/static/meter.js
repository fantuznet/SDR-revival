// The level of one channel, from the live spectrum of a radio that no station
// uses (/api/spectrum/stream) or from the recording that a station makes, and a
// tone that follows a level. The Fox hunt panel (fox.js) and the Point page
// (point.js) measure with it.
window.sdrboxMeter = (() => {
  const OFFSET = 250e3;  // tune beside the signal: no DC spike on it
  const MAX_AGE_MS = 1500;  // a level older than this says nothing: ten rows a second are asked for
  const BINS = 2048;
  const WIDE = 200e3;  // Hz: a signal wider than this is a satellite's, not a voice channel
  const FULL = 0.001;  // share of samples at the converter's limit: the level is too low by then

  const mean = (cents, a, b) => { let p = 0; for (let i = a; i <= b; i++) p += 10 ** (cents[i] / 1000); return 10 * Math.log10(p / (b - a + 1)); };

  // One row's level: the mean power (dB) of the bins `width` Hz around `freq`,
  // and the noise, the median of the bins beside it. `peak` and `noisePeak` are
  // the same for the strongest 8 ms of the row, `hot` says that the radio is
  // overdriven. Null when the channel is not in the row.
  function measure(head, row, freq, width) {
    if (row.near) {
      const {hz, step, mean: all, peak} = row.near;
      let a = Math.round((freq - width / 2 - hz) / step), b = Math.max(a, Math.round((freq + width / 2 - hz) / step));
      // A satellite's signal may be wider than what the radio takes: then its middle counts.
      if (width > WIDE) { a = Math.max(0, a); b = Math.min(all.length - 1, b); }
      if (a < 0 || b >= all.length || b < a) return null;
      return {level: mean(all, a, b), noise: row.noise, peak: mean(peak, a, b), noisePeak: row.noise_peak,
        hot: row.full_scale > FULL};
    }
    // A row of the ordinary live spectrum (the recorded demo): a picture in 256 steps.
    const bytes = Uint8Array.from(atob(row.data), (c) => c.charCodeAt(0));
    const n = bytes.length, lo = head.frequency - head.sample_rate / 2, step = head.sample_rate / n;
    let a = Math.floor((freq - width / 2 - lo) / step), b = Math.ceil((freq + width / 2 - lo) / step);
    a = Math.max(0, a); b = Math.min(n - 1, Math.max(a, b));
    const db = (v) => row.min_db + v / 255 * (row.max_db - row.min_db);
    let p = 0;
    for (let i = a; i <= b; i++) p += 10 ** (db(bytes[i]) / 10);
    const rest = new Uint8Array(n - (b - a + 1));
    rest.set(bytes.subarray(0, a)); rest.set(bytes.subarray(b + 1), a);
    if (!rest.length) return null;
    rest.sort();
    const level = 10 * Math.log10(p / (b - a + 1)), noise = db(rest[rest.length >> 1]);
    return {level, noise, peak: level, noisePeak: noise, hot: row.peak_dbfs > -6};
  }

  // The strongest signal in the rows' span: its middle (Hz) and how far it is
  // over the noise. rows: the last second or so, so that a pause does not hide it.
  function strongest(rows) {
    const near = rows.map((r) => r.near).filter(Boolean);
    if (!near.length) return null;
    const {hz, step} = near[0], n = near[0].mean.length;
    const top = Array.from({length: n}, (_, i) => Math.max(...near.map((r) => r.mean[i]))), noise = Math.max(...rows.map((r) => r.noise));
    const best = top.indexOf(Math.max(...top)), over = top[best] / 100 - noise;
    // Its middle: the centre of what is within 15 dB of the top, side by side.
    let a = best, b = best, power = 0, moment = 0;
    const floor = Math.max(top[best] - 1500, noise * 100 + 300);
    for (let gap = 0; a > 0 && gap < 2; ) { gap = top[a - 1] < floor ? gap + 1 : 0; a--; }
    for (let gap = 0; b < n - 1 && gap < 2; ) { gap = top[b + 1] < floor ? gap + 1 : 0; b++; }
    for (let i = a; i <= b; i++) { if (top[i] < floor) continue; const p = 10 ** (top[i] / 1000); power += p; moment += p * i; }
    return {freq: hz + step * (moment / power), over};
  }

  // Rows come over a radio link in bunches, late by a different time each. Their
  // own clock (`at`, the middle of the samples) says when they were measured:
  // the row that was least late sets the two clocks against each other.
  function clock() {
    let ahead = null, last = 0;
    return (row, now) => {
      const at = row.at ?? row.t;
      if (at === undefined) return now;
      const late = now - at * 1000;
      // The box's clock and this one drift apart by less than half a millisecond a second.
      ahead = ahead === null ? late : Math.min(late, ahead + (now - last) * 5e-4);
      last = now;
      return at * 1000 + ahead;
    };
  }

  // Listen to `radio` beside `freq` (Hz), `width` wide. `on` has:
  //   start(head)           a stream began (again): older levels no longer count
  //   row(row, head, when)  ten times a second; when: performance.now() as it was measured
  //   lost()                the connection broke, the browser tries again
  //   over()                the stream ended, for good
  //   why(text, bad)        ... and the reason, which may take a moment to find out
  function listen({radio, freq, gain, width = 12500}, on, api) {
    // Room for a signal that is off by some kHz, and for the shift of a satellite.
    // The whole signal of a weather satellite is wide enough by itself.
    const span = width > WIDE ? width + 2 * 2.7e-5 * freq : Math.min(480e3, Math.max(100e3, 2 * width + 2 * 2.7e-5 * freq));
    const q = new URLSearchParams({source: "device:" + radio, freq: String(Math.round(freq + OFFSET)), bins: String(BINS), fps: "10",
      near: `${Math.round(freq)}:${Math.round(span)}`});
    if (gain !== undefined) q.set("gain", String(gain));
    const url = "/api/spectrum/stream?" + q;
    const es = new EventSource(url);
    let head = null, open = true, when = clock();
    const close = () => { open = false; head = null; es.close(); };
    es.addEventListener("start", (e) => {
      if (!open) return;
      head = JSON.parse(e.data);
      when = clock();
      on.start(head);
    });
    es.addEventListener("row", (e) => { if (open && head) { const row = JSON.parse(e.data); on.row(row, head, when(row, performance.now())); } });
    es.addEventListener("end", (e) => {
      if (!open) return;
      close();
      on.over();
      on.why(`Stopped: ${JSON.parse(e.data).reason}.`, false);
    });
    es.addEventListener("error", async (e) => {
      if (!open) return;
      if (!e.data && es.readyState !== EventSource.CLOSED) { head = null; on.lost(); return; }
      close();
      on.over();
      let why = "the meter stopped";
      if (e.data) why = JSON.parse(e.data).error;
      else {
        // The browser does not say why a stream was refused: ask once more, plainly.
        const r = await api(url + "&once=1").catch(() => null);
        if (r && !r.ok) { try { why = (await r.json()).detail; } catch { /* keep */ } }
      }
      on.why(why, true);
    });
    return {close, get live() { return open && es.readyState === EventSource.OPEN; }};
  }

  // Four beeps a second, whose pitch climbs from 300 Hz to 2 kHz: the
  // scale of `sdrdsp gadget fox`. `sounding` says whether there is something to
  // hear. Browsers let a page make sound only after a tap or a click.
  function tone(sounding) {
    const audio = new (window.AudioContext || window.webkitAudioContext)();
    const osc = audio.createOscillator(), gain = audio.createGain();
    gain.gain.value = 0;
    osc.connect(gain).connect(audio.destination);
    osc.start();
    let on = false;
    const timer = setInterval(() => {
      on = !on;
      gain.gain.setTargetAtTime(on && sounding() ? 0.15 : 0, audio.currentTime, 0.01);
    }, 125);
    return {
      // 0 (low) to 1 (high)
      set(x) { osc.frequency.setTargetAtTime(300 * (2000 / 300) ** Math.min(1, Math.max(0, x)), audio.currentTime, 0.05); },
      stop() { clearInterval(timer); audio.close(); },
    };
  }

  return {OFFSET, MAX_AGE_MS, WIDE, measure, strongest, clock, listen, tone};
})();
