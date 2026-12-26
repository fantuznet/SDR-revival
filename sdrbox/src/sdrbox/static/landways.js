// The land around the antenna as sdrdsp measured it (/api/reception/land), and
// how a signal gets here from any place on it, for any band.
//
// The ridges on a way are the same for every band, so the box sends them once
// and the picture changes band without asking again: loss() is the sum that
// loss_db() in sdrdsp/propagation/land.py does. All of it is an estimate from
// the shape of the land: it knows no trees, no houses and no weather.
//
//   const land = sdrboxLand.unpack(answer);
//   land.at(deg, km)                height above the sea, or null
//   sdrboxLand.link(land, cell, mhz, budget) -> {way, extra, margin}
"use strict";
window.sdrboxLand = (() => {
  const NONE = -32768;
  // Amateur bands first: the table of open bands lists those.
  const BANDS = [
    [50.3, "6 m", true], [145, "2 m", true], [435, "70 cm", true], [1296, "23 cm", true],
    [70.2, "4 m"], [98, "FM radio"], [127, "air band"], [160, "marine, AIS"], [420, "TETRA, DMR"], [868, "868 MHz sensors"],
  ];
  // Who is at the other end: watts, antenna gain (dBi), antenna height (m).
  const STATIONS = {
    home: ["a home station, 50 W", 50, 8, 10],
    car: ["a car, 25 W", 25, 0, 2],
    hand: ["a hand-held, 5 W", 5, -2, 2],
    sensor: ["a sensor, 10 mW", 0.01, -2, 2],
    mast: ["a transmitter on a mast, 1 kW", 1000, 6, 50],
  };
  // What it sends: bandwidth (Hz) and the signal over noise it needs (dB).
  const MODES = {fm: ["FM or digital voice", 12500, 10], ssb: ["SSB voice", 2400, 6], ft8: ["FT8", 2500, -20], wide: ["FM radio", 200000, 25]};
  const HERE_DBI = 2, NOISE_FIGURE_DB = 6, OPEN_DB = 10;
  const WAYS = ["direct", "bent", "reflected", "scattered"];
  const db = (x) => 10 * Math.log10(x);

  const bytes = (text) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
  const words = (text) => new Int16Array(bytes(text).buffer);

  function unpack(got, heights) {
    const w = got.ways, grow = Math.log1p(got.radius_km * 1000 / got.ring_m) / (got.rings - 1), r0 = got.ring_m / 1000;
    const land = {
      km: got.radius_km, rings: got.rings, azimuths: got.azimuths, faces: got.faces,
      heights: got.heights ? words(got.heights) : heights, other: w.other_m, agl: w.agl_m, turns: w.azimuths,
      ring: (k) => r0 * Math.expm1(grow * k), index: (km) => Math.log1p(km / r0) / grow,
      echo: bytes(w.echo), face: bytes(w.face),
    };
    for (const name of ["v1", "v2", "v3", "theta", "need", "low"]) land[name] = words(w[name]);
    land.top = land.heights.reduce((a, b) => Math.max(a, b), 1);
    // Height above the sea; null where no tile is known or past the edge.
    land.at = (deg, km) => {
      const f = land.index(km), k = Math.min(land.rings - 2, Math.floor(f)), n = land.azimuths;
      if (!(f <= land.rings - 1 + 1e-6)) return null;
      const a = (((deg % 360) + 360) % 360) * n / 360, i = Math.floor(a), u = a - i, v = f - k;
      const h = (r, c) => land.heights[r * n + (c % n)], q = [h(k, i), h(k, i + 1), h(k + 1, i), h(k + 1, i + 1)];
      return q.includes(NONE) ? null : (q[0] * (1 - u) + q[1] * u) * (1 - v) + (q[2] * (1 - u) + q[3] * u) * v;
    };
    // The cell of the ways a place is in, -1 past the edge.
    land.cell = (deg, km) => {
      const k = Math.round(land.index(km));
      return k >= land.rings ? -1 : (Math.round((((deg % 360) + 360) % 360) * land.turns / 360) % land.turns) * land.rings + k;
    };
    return land;
  }

  // ITU-R P.526: one knife edge.
  const edge = (v) => (v > -0.78 ? 6.9 + 20 * Math.log10(Math.sqrt((v - 0.1) ** 2 + 1) + v - 0.1) : 0);
  const free = (km, mhz) => 32.45 + 20 * Math.log10(Math.max(km, 0.001) * mhz);
  const best = (list) => list.reduce((a, b) => (b[1] < a[1] ? b : a));

  // The cheapest way from one cell: [way, dB over free space].
  function loss(land, i, km, mhz) {
    const root = Math.sqrt(mhz / 1000) / 20, v1 = land.v1[i], f = mhz / 1000;
    let bend = v1 === NONE ? 0 : edge(v1 * root);
    if (v1 > 0) for (const v of [land.v2[i], land.v3[i]]) if (v !== NONE) bend += edge(v * root);
    const fs = free(km, mhz), plane = Math.max(0, 120 + 40 * Math.log10(Math.max(km, 0.001)) - land.low[i] / 10 - fs);
    const ways = [[v1 * root <= -0.85 ? "direct" : "bent", Math.hypot(bend, plane)]];
    if (land.echo[i] !== 255) ways.push(["reflected", land.echo[i]]);
    // ITU-R P.452 troposcatter, half of the time.
    if (v1 > 0) ways.push(["scattered", 190 + 25 * Math.log10(f) - 2.5 * Math.log10(f / 2) ** 2 + 20 * Math.log10(Math.max(km, 0.001)) + 0.0573 * land.theta[i] - 48 + 0.05 - fs]);
    return best(ways);
  }
  // How much loss over free space at 1 km and 1 MHz this pair of stations can
  // take: power and antennas against the noise (ITU-R P.372, residential).
  function budget(station, mode, mhz) {
    const [, watts, gain] = STATIONS[station], [, hz, snr] = MODES[mode];
    const noise = db(10 ** ((72.5 - 27.7 * Math.log10(mhz)) / 10) + 10 ** (NOISE_FIGURE_DB / 10));
    return db(watts) + 30 + gain + HERE_DBI - (-174 + db(hz) + noise + snr);
  }
  function link(land, i, mhz, allowed) {
    const km = land.ring(i % land.rings), [way, extra] = loss(land, i, km, mhz);
    return {way, extra, margin: allowed - free(km, mhz) - extra};
  }
  const state = (margin) => (margin >= OPEN_DB ? "open" : margin >= 0 ? "weak" : "closed");
  return {NONE, BANDS, STATIONS, MODES, WAYS, HERE_DBI, OPEN_DB, unpack, loss, link, budget, free, state};
})();
