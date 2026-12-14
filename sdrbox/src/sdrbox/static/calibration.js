// Calibration panel: each radio's clock error over time (from `sdrbox calibrate ppm`)
// with a small drift chart, and the antenna ranking from `sdrbox calibrate noise`.
(() => {
  const {esc, api, hz} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2 style="margin-top:22px">Calibration</h2>
    <div class="card">
      <div class="muted small">Clock error per radio (ppm, positive = clock fast). Measure with
        <code>sudo sdrbox calibrate ppm --dab scan</code>.</div>
      <table id="cal-clocks"></table>
      <div id="cal-antennas" class="small" style="margin-top:10px"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0;

  // A small line of the ppm history; the zero line is drawn when it is in range.
  function spark(history) {
    if (history.length < 2) return "";
    const w = 140, h = 28;
    const ts = history.map((p) => p[0]), ps = history.map((p) => p[1]);
    const t0 = Math.min(...ts), t1 = Math.max(...ts);
    let lo = Math.min(...ps), hi = Math.max(...ps);
    if (hi - lo < 0.2) { const m = (hi + lo) / 2; lo = m - 0.1; hi = m + 0.1; }
    const x = (t) => (t1 > t0 ? (t - t0) / (t1 - t0) : 0) * (w - 4) + 2;
    const y = (p) => h - 2 - (p - lo) / (hi - lo) * (h - 4);
    const pts = history.map((p) => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" ");
    const zero = lo <= 0 && hi >= 0 ? `<line x1="0" x2="${w}" y1="${y(0)}" y2="${y(0)}" stroke="#bbb" stroke-dasharray="2,2"/>` : "";
    return `<svg width="${w}" height="${h}" role="img" aria-label="ppm history">${zero}
      <polyline fill="none" stroke="currentColor" stroke-width="1.5" points="${pts}"/></svg>`;
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/calibration");
    if (!r.ok) return;
    const res = await r.json();
    const rows = Object.entries(res.clocks);
    $("cal-clocks").innerHTML = rows.length
      ? "<tr><th>Radio</th><th>Latest</th><th>Range</th><th>Drift/day</th><th>History</th></tr>" +
        rows.map(([dev, s]) => `<tr><td>${esc(dev)}</td><td>${s.latest >= 0 ? "+" : ""}${s.latest.toFixed(3)}</td>
          <td class="small">${s.min.toFixed(2)} … ${s.max.toFixed(2)} (${s.count})</td>
          <td class="small">${s.per_day === null ? "-" : s.per_day.toFixed(3)}</td><td>${spark(s.history)}</td></tr>`).join("")
      : '<tr><td class="muted">No measurements yet.</td></tr>';
    $("cal-antennas").innerHTML = res.antennas.length
      ? res.antennas.map((g) => `<div><b>${esc(hz(g.band[0]))} – ${esc(hz(g.band[1]))}</b> on ${esc(g.device)} at ${g.gain} dB:
          ${g.antennas.map((a, i) => `${i + 1}. ${esc(a.antenna)} (${a.signals} signals, +${a.margin_db} dB)`).join(" · ")}</div>`).join("")
      : '<span class="muted">Antenna ranking appears once two antennas are measured on one radio (<code>sdrbox calibrate noise</code>).</span>';
  }

  sdrbox.panels.push({ render() { if (Date.now() - last > 60000) return load(); } });
})();
