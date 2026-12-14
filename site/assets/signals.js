// Waterfall replay: data/signals.json (tools/make_site.py), rows scroll in at the top.
"use strict";

// Dark noise floor, signals from blue through yellow to white.
const STOPS = [[0, [0, 0, 16]], [0.35, [11, 42, 107]], [0.6, [31, 155, 209]], [0.8, [245, 215, 66]], [1, [255, 255, 255]]];
function colour(v) {
  const t = v / 255;
  let k = 1;
  while (k < STOPS.length - 1 && STOPS[k][0] < t) k++;
  const [t0, c0] = STOPS[k - 1], [t1, c1] = STOPS[k], f = (t - t0) / (t1 - t0);
  return c0.map((c, i) => c + f * (c1[i] - c));
}

(async () => {
  const d = await loadJSON("data/signals.json");
  const wf = d.waterfall;
  const raw = Uint8Array.from(atob(wf.data), (c) => c.charCodeAt(0));
  const lut = Array.from({length: 256}, (_, i) => colour(i));
  const cv = $("wf"), g = cv.getContext("2d");
  cv.width = wf.bins; cv.height = wf.rows;
  const img = g.createImageData(wf.bins, wf.rows);
  const lo = (wf.frequency - wf.sample_rate / 2) / 1e6, hi = (wf.frequency + wf.sample_rate / 2) / 1e6;
  $("axis").innerHTML = [0, 0.25, 0.5, 0.75, 1].map((f) => `<span>${(lo + f * (hi - lo)).toFixed(2)} MHz</span>`).join("");
  $("scene").innerHTML = "<tr><th>MHz</th><th>When</th><th>What</th></tr>" + d.emitters.map((e) =>
    `<tr><td>${e.mhz.toFixed(3)}</td><td>${e.start_s}-${e.end_s} s</td><td>${esc(e.label)}</td></tr>`).join("");

  let lastRow = -1;
  function draw(t) {
    const shown = Math.min(wf.rows, Math.floor(t / wf.row_seconds));
    if (shown === lastRow) return;
    lastRow = shown;
    // Row 0 of the recording is oldest; the newest shown row goes on top.
    for (let y = 0; y < wf.rows; y++) {
      const src = shown - 1 - y;
      for (let x = 0; x < wf.bins; x++) {
        const o = 4 * (y * wf.bins + x);
        const c = src >= 0 ? lut[raw[src * wf.bins + x]] : [0, 0, 20];
        img.data[o] = c[0]; img.data[o + 1] = c[1]; img.data[o + 2] = c[2]; img.data[o + 3] = 255;
      }
    }
    g.putImageData(img, 0, 0);
    const on = d.emitters.filter((e) => t >= e.start_s && t <= e.end_s);
    $("now").innerHTML = on.length ? on.map((e) => `<div><span class="tag">${e.mhz.toFixed(3)} MHz</span> ${esc(e.label)}</div>`).join("")
      : '<span class="muted">Only noise.</span>';
  }
  const player = new Player($("player"), wf.seconds, draw, {speed: 1, speeds: [0.25, 0.5, 1, 2]});
  player.play();
})();
