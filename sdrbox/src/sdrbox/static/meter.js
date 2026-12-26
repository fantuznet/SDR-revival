// The level of one channel, from the live spectrum of a radio that no station
// uses (/api/spectrum/stream), and a tone that follows a level. The Fox hunt
// panel (fox.js) and the Point page (point.js) measure with it.
window.sdrboxMeter = (() => {
  const OFFSET = 250e3;  // tune beside the signal: no DC spike on it
  const MAX_AGE_MS = 1500;  // a level older than this says nothing: ten rows a second are asked for
  const BINS = 2048;

  // One row's level: the mean power (dB) of the bins `width` Hz around `freq`,
  // and the noise beside it, the median of all other bins.
  function measure(head, row, freq, width) {
    const bytes = Uint8Array.from(atob(row.data), (c) => c.charCodeAt(0));
    const n = bytes.length, lo = head.frequency - head.sample_rate / 2, hz = head.sample_rate / n;
    let a = Math.floor((freq - width / 2 - lo) / hz), b = Math.ceil((freq + width / 2 - lo) / hz);
    a = Math.max(0, a); b = Math.min(n - 1, Math.max(a, b));
    const db = (v) => row.min_db + v / 255 * (row.max_db - row.min_db);
    let p = 0;
    for (let i = a; i <= b; i++) p += 10 ** (db(bytes[i]) / 10);
    const rest = new Uint8Array(n - (b - a + 1));
    rest.set(bytes.subarray(0, a)); rest.set(bytes.subarray(b + 1), a);
    rest.sort();
    return {level: 10 * Math.log10(p / (b - a + 1)), noise: rest.length ? db(rest[rest.length >> 1]) : null};
  }

  // Listen to `radio` beside `freq` (Hz). `on` has:
  //   start(head)      a stream began (again): older levels no longer count
  //   row(row, head)   ten times a second
  //   lost()           the connection broke, the browser tries again
  //   over()           the stream ended, for good
  //   why(text, bad)   ... and the reason, which may take a moment to find out
  function listen({radio, freq, gain}, on, api) {
    const q = new URLSearchParams({source: "device:" + radio, freq: String(Math.round(freq + OFFSET)), bins: String(BINS), fps: "10"});
    if (gain !== undefined) q.set("gain", String(gain));
    const url = "/api/spectrum/stream?" + q;
    const es = new EventSource(url);
    let head = null, open = true;
    const close = () => { open = false; head = null; es.close(); };
    es.addEventListener("start", (e) => {
      if (!open) return;
      head = JSON.parse(e.data);
      on.start(head);
    });
    es.addEventListener("row", (e) => { if (open && head) on.row(JSON.parse(e.data), head); });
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

  // A beep, eight times a second, whose pitch climbs from 300 Hz to 2 kHz: the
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

  return {OFFSET, MAX_AGE_MS, measure, listen, tone};
})();
