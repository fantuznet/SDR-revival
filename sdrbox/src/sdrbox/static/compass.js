// Where a phone points, from its compass and its gyroscope (the Point page).
//
// A compass alone is slow, jumps about, and is pulled by the metal of the
// antenna. The gyroscope is quick and smooth and knows no metal, but it does not
// know where north is, and drifts by some degrees a minute. Browsers give both:
//
//   Android   `deviceorientation` counts from anywhere (gyroscope and gravity),
//             `deviceorientationabsolute` from magnetic north (with the compass)
//   iPhone    alpha counts from anywhere; webkitCompassHeading, beside it, says
//             where the top edge points, and is only right while the phone lies flat
//
// So the gyroscope turns the needle, and the compass, averaged over some
// seconds, says where its zero is. A browser that has only the one or the other
// still works: the compass alone is smoothed, the gyroscope alone is no compass.
//
// Bearings here are magnetic. Kept for ten seconds with their time, because a
// level arrives a moment after it was measured.
window.sdrboxCompass = (() => {
  const rad = (d) => d * Math.PI / 180, deg = (r) => r * 180 / Math.PI;
  const wrap = (d) => ((d % 360) + 360) % 360;
  const diff = (a, b) => wrap(a - b + 180) - 180;
  const TAU_MS = 4000;  // the compass is averaged over this long
  const ALONE_MS = 200;  // ... and without a gyroscope over this long
  const TOGETHER_MS = 150;  // readings of the two within this belong together
  const KEEP_MS = 10000;
  const JUMP = 45;  // degrees: the gyroscope's zero was moved (the page slept, the sensor restarted)

  // The axes of a phone: x to the right edge, y to the top edge, z out of the
  // screen. alpha, beta and gamma turn them from the earth's (east, north, up):
  // first about z, then x, then y (W3C Device Orientation). The direction that
  // points forward, as (east, north, up):
  function heading(a, b, g, mount) {
    const [ca, sa, cb, sb, cg, sg] = [Math.cos(rad(a)), Math.sin(rad(a)), Math.cos(rad(b)), Math.sin(rad(b)), Math.cos(rad(g)), Math.sin(rad(g))];
    return mount === "camera"
      ? [-ca * sg - sa * sb * cg, -sa * sg + ca * sb * cg, -cb * cg]  // out of the back: -z
      : [-sa * cb, ca * cb, sb];  // the top edge: y
  }

  function make(mount = "top") {
    let gyro = null;  // the last reading: {t, b, el, turn}, turn without a jump at 360
    let zero = null, since = 0, odd = 0;  // what to add to the gyroscope's bearing
    let alone = null;  // the compass without a gyroscope: a smoothed direction
    let mag = null;  // the last compass reading, as it came
    let sure = null, needsFlat = false, last = 0;
    let past = [];

    function look(e) {
      const v = heading(e.alpha, e.beta, e.gamma, mount), flat = Math.hypot(v[0], v[1]);
      return {v, flat, b: wrap(deg(Math.atan2(v[0], v[1]))), el: deg(Math.atan2(v[2], flat))};
    }

    function keep(t, b, el) {
      last = t;
      past.push({t, b: wrap(b), el, turn: gyro && t - gyro.t < 500 ? gyro.turn : null, mag: mag && t - mag.t < 500 ? mag.b : null});
      while (past.length > 2 && (t - past[0].t > KEEP_MS || past.length > 1500)) past.shift();
      return true;
    }

    // The difference between the two, averaged. The first ones count at once.
    function set(t, off) {
      if (zero === null) { zero = off; since = last = t; odd = 0; return; }
      const d = diff(off, zero);
      if (Math.abs(d) > JUMP) { odd ||= t; if (t - odd > 1000) { zero = null; set(t, off); } return; }
      odd = 0;
      const dt = Math.min(500, Math.max(1, t - (mag?.t ?? t)));
      zero = wrap(zero + d * dt / (Math.min(TAU_MS, t - since) + dt));
    }

    // One event, at performance.now() t. True when there is a new bearing.
    function feed(e, t) {
      if (e.alpha === null || e.beta === null || e.gamma === null) return false;
      const now = look(e), up = now.flat < 0.05;  // straight up or down: no direction
      const iphone = typeof e.webkitCompassHeading === "number";
      if (iphone || !e.absolute) {
        if (up) return false;
        const turn = gyro ? gyro.turn + diff(now.b, gyro.b) : now.b;
        gyro = {t, b: now.b, el: now.el, turn};
        if (iphone) {
          sure = e.webkitCompassAccuracy;
          // The heading is that of the top edge: how much the top edge is off is how much all of it is.
          if (Math.abs(e.beta) < 40 && Math.abs(e.gamma) < 40 && sure >= 0) {
            const off = wrap(e.webkitCompassHeading + e.alpha);
            set(t, off);
            mag = {t, b: wrap(now.b + off)};
          }
          needsFlat = zero === null;
        }
        if (zero === null) { return false; }
        return keep(t, now.b + zero, now.el);
      }
      if (up) return false;
      if (gyro && t - gyro.t < TOGETHER_MS) {
        set(t, diff(now.b, gyro.b));
        mag = {t, b: now.b};
        return keep(t, gyro.b + zero, gyro.el);
      }
      // No gyroscope: smooth what the compass says.
      const k = alone ? 1 - Math.exp(-(t - alone.t) / ALONE_MS) : 1;
      alone = {t, v: alone ? alone.v.map((x, i) => x + (now.v[i] - x) * k) : now.v};
      mag = {t, b: now.b};
      const [x, y, z] = alone.v;
      return keep(t, deg(Math.atan2(x, y)), deg(Math.atan2(z, Math.hypot(x, y))));
    }

    // Where it pointed at a time in the last seconds: {b, el, turn, mag}.
    function at(t) {
      if (!past.length) return null;
      let i = past.length - 1;
      if (t >= past[i].t) return past[i];
      while (i > 0 && past[i - 1].t > t) i--;
      if (i === 0) return past[0];
      const a = past[i - 1], b = past[i], k = (t - a.t) / (b.t - a.t || 1);
      const mix = (p, q) => p === null || q === null ? null : p + (q - p) * k;
      return {t, b: wrap(a.b + diff(b.b, a.b) * k), el: mix(a.el, b.el), turn: mix(a.turn, b.turn),
        mag: a.mag === null || b.mag === null ? null : wrap(a.mag + diff(b.mag, a.mag) * k)};
    }

    // Degrees it moved within the last ms: is it held still?
    function moved(ms) {
      const end = past.at(-1), rows = past.filter((p) => end.t - p.t <= ms);
      return rows.length ? Math.max(...rows.map((p) => Math.abs(diff(p.b, end.b)))) : 0;
    }

    return {
      feed, at, moved,
      get last() { return past.at(-1) || null; },
      get seen() { return last; },
      get gyro() { return !!gyro && last - gyro.t < 500; },
      get sure() { return sure; },
      get needsFlat() { return needsFlat; },
      get north() { return mag?.t ?? 0; },  // when the compass was last heard
    };
  }

  return {heading, make, diff, wrap};
})();
