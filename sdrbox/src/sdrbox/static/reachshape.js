// The covered space of the 3D reception map as a body, and the charts of what
// is missed (reception.js draws them, /api/reception/space holds the numbers).
//
// A body is a pile of slices: for every height above the sea how far aircraft
// are heard in each of 36 directions. Under the lowest slice it follows the
// lowest line of sight down to the antenna, so hills cut into it, and where the
// antenna is deaf overhead it has a hole.
"use strict";
window.sdrboxShape = (() => {
  const RAD = Math.PI / 180;
  const REASONS = {
    terrain: ["behind the terrain", "A hill or the curve of the Earth is in the way. Only a higher or another place helps."],
    far: ["too far away", "Further than this antenna reaches even in its good directions. More signal helps: a better cable, an amplifier at the antenna."],
    weak: ["weak side of the antenna", "Its good directions would hear them. Look for a wall, mast or roof on that side."],
    overhead: ["overhead", "An upright antenna hears little straight up."],
    chance: ["usually heard there", "Weak transmitters, aircraft that turn their antenna away, two messages at once, interference."],
  };
  const SHAPES = {nest: "all three", far: "furthest heard", half: "heard half of the time", most: "heard 9 times of 10"};
  const mod = (i, n) => ((i % n) + n) % n;
  // Between the middles of the directions, without corners (Catmull-Rom), but
  // never further than the two around it by more than a little.
  function smooth(row, deg) {
    const n = row.length, x = deg / 360 * n - 0.5, i = Math.floor(x), t = x - i, [a, b, c, d] = [-1, 0, 1, 2].map((k) => row[mod(i + k, n)]);
    const v = b + 0.5 * t * (c - a + t * (2 * a - 5 * b + 4 * c - d + t * (3 * (b - c) + d - a)));
    return Math.max(0, Math.min(b, c) * 0.94, Math.min(v, Math.max(b, c) * 1.06));
  }
  // The triangles: k.quad and k.vert put them in, k.at(deg, km, z) is a place in
  // the picture, k.lid(km, m) how high m above the sea stands there, k.sky(deg)
  // the slope of the lowest line of sight. tint(deg) colours a direction.
  function body(k, skin, lines, shape, heights, tint, alpha, step = 2.5) {
    const n = Math.round(360 / step), last = heights.length - 1;
    const point = (km, deg, h) => (km < 0.5 ? [0, 0, 0] : k.at(deg, km, k.lid(km, h)));
    const rows = heights.map((h, j) => [...Array(n + 1).keys()].map((i) => { const deg = (i % n) * step, km = smooth(shape.outer[j], deg); return {km, p: point(km, deg, h)}; }));
    // Light from the upper left, by the slope each facet has in the picture.
    const lit = (c, p, q, r) => {
      const a = q.map((v, i) => (v - p[i]) * (i === 2 ? k.stretch : 1)), b = r.map((v, i) => (v - p[i]) * (i === 2 ? k.stretch : 1));
      const m = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]], len = Math.hypot(...m) || 1;
      const light = 0.86 + 0.3 * Math.abs((-0.55 * m[0] + 0.35 * m[1] + 0.75 * m[2]) / len);
      return c.map((v) => Math.min(1, v * light));
    };
    const facet = (p, q, r, s, c, a) => { const l = lit(c, p, q, s); k.quad(skin, p, q, r, s, l, l, l, l, a); };
    for (let i = 0; i < n; i++) {
      const deg = i * step, next = (i + 1) * step, c = tint(deg + step / 2);
      const low = rows[0][i], low2 = rows[0][i + 1];
      if (low.km > 0.5 || low2.km > 0.5) {  // the bowl under the lowest slice
        const foot = (q, d) => k.at(d, q.km, Math.min(q.p[2], k.sky(d) * q.km)), f1 = foot(low, deg), f2 = foot(low2, next);
        facet([0, 0, 0], f1, f2, [0, 0, 0], c, alpha * 0.8);
        facet(f1, low.p, low2.p, f2, c, alpha);
      }
      for (let j = 1; j <= last; j++) facet(rows[j - 1][i].p, rows[j][i].p, rows[j][i + 1].p, rows[j - 1][i + 1].p, c, alpha);
      const top = heights[last], a = rows[last][i].km, b = rows[last][i + 1].km, a0 = smooth(shape.inner[last], deg), b0 = smooth(shape.inner[last], next);
      for (let m = 0; m < 5 && (a > 0.5 || b > 0.5); m++) {  // the lid bends down with the Earth
        const on = (from, to, t) => from + (to - from) * t, [t, u] = [m / 5, (m + 1) / 5];
        const s = (km, d) => k.at(d, km, k.lid(km, top));
        facet(s(on(a0, a, t), deg), s(on(a0, a, u), deg), s(on(b0, b, u), next), s(on(b0, b, t), next), c, alpha * 0.5);
      }
      if (lines) for (let j = 0; j <= last; j++) if (rows[j][i].km > 0.5 && rows[j][i + 1].km > 0.5) { const faint = j === last ? 1 : 0.38; k.vert(lines, rows[j][i].p, c, faint); k.vert(lines, rows[j][i + 1].p, c, faint); }
    }
    if (shape.inner.some((r) => r.some((v) => v > 0))) for (let j = 1; j <= last; j++) for (let i = 0; i < n; i++) {  // the hole overhead
      const p = (row, d, h) => point(smooth(shape.inner[row], d), d, h), deg = i * step, next = deg + step;
      facet(p(j - 1, deg, heights[j - 1]), p(j, deg, heights[j]), p(j, next, heights[j]), p(j - 1, next, heights[j - 1]), k.hole, alpha);
    }
  }

  // A round step for a scale of at most `most` parts.
  const tidy = (span, most) => { const e = 10 ** Math.floor(Math.log10(span / most)); return [1, 2, 5, 10].map((m) => m * e).find((v) => span / v <= most * 1.0001); };

  // How much is heard at every distance, and why the rest is not.
  // Each reason has a pattern besides its colour: at night all colours are red.
  const HATCH = {weak: "M-1 7L7 -1M-1 1L1 -1M5 7L7 5", far: "M0 3H6", overhead: "M3 0V6", chance: "M2 3h2"};
  const hatches = (T) => `<defs>${Object.entries(HATCH).map(([k, d]) => `<pattern id="r3-h-${k}" width="6" height="6" patternUnits="userSpaceOnUse"><path d="${d}" stroke="${T.card}" stroke-width="${k === "chance" ? 2 : 1.2}" opacity=".6"/></pattern>`).join("")}</defs>`;
  const swatch = (k, T) => `<svg width="12" height="12" aria-hidden="true" style="margin-right:5px;vertical-align:-1px"><rect width="12" height="12" rx="2" fill="${T.why[k]}"/>${HATCH[k] ? `<rect width="12" height="12" fill="url(#r3-h-${k})"/>` : ""}</svg>`;

  function shares(m, T, u, room = 560) {
    const rows = m.rings.map((r, i) => ({...r, i, all: Object.values(r).reduce((a, b) => a + b, 0)})), W = Math.max(290, Math.min(560, room)), H = 230, L = 48, B = 38, top = 12, keys = ["heard", ...Object.keys(REASONS)];
    const wide = (W - L - 8) / rows.length, Y = (v) => top + (H - B - top) * (1 - v), X = (i) => L + i * wide, colour = {heard: T.path.direct, ...T.why};
    const each = Math.ceil(58 / wide);  // as many numbers as there is room for
    const bars = rows.map((r) => {
      if (r.all < 5) return "";
      let from = 0;
      return keys.filter((k) => r[k]).map((k) => {
        const part = r[k] / r.all, y = Y(from + part), h = Y(from) - y;
        from += part;
        const words = `${k === "heard" ? "heard" : REASONS[k][0]}: ${u.num(r[k])} of ${u.num(r.all)} minutes`;
        return `<rect x="${(X(r.i) + 1.5).toFixed(1)}" y="${y.toFixed(1)}" width="${(wide - 3).toFixed(1)}" height="${Math.max(0, h - 1).toFixed(1)}" fill="${colour[k]}"><title>${u.whole(r.i * m.ring_km)} to ${u.away((r.i + 1) * m.ring_km)}, ${words}</title></rect>${HATCH[k] ? `<rect x="${(X(r.i) + 1.5).toFixed(1)}" y="${y.toFixed(1)}" width="${(wide - 3).toFixed(1)}" height="${Math.max(0, h - 1).toFixed(1)}" fill="url(#r3-h-${k})" pointer-events="none"/>` : ""}${k === "heard" && wide > 30 ? `<text x="${(X(r.i) + wide / 2).toFixed(1)}" y="${(h > 16 ? y + 13 : y - 4).toFixed(1)}" text-anchor="middle" style="font-weight:600" fill="${h > 16 ? T.onbar : T.text}">${Math.round(100 * part)} %</text>` : ""}`;
      }).join("");
    }).join("");
    return `<svg viewBox="0 0 ${W} ${H}" id="r3-shares" role="img" aria-label="Share of the aircraft heard at every distance, and why the others were not; the table below holds the sums" style="width:100%;max-width:${W}px;height:auto;font-size:11px;fill:${T.muted}">${hatches(T)}
      ${[0, 0.25, 0.5, 0.75, 1].map((v) => `<line x1="${L}" x2="${W - 8}" y1="${Y(v)}" y2="${Y(v)}" stroke="${T.line}"/><text x="${L - 5}" y="${Y(v) + 4}" text-anchor="end">${100 * v} %</text>`).join("")}${bars}
      ${rows.concat({i: rows.length}).filter((r) => r.i % each === 0).map((r) => `<text x="${X(r.i)}" y="${H - B + 14}" text-anchor="${r.i === rows.length ? "end" : "middle"}">${u.away(r.i * m.ring_km)}</text>`).join("")}
      <text x="${(L + W - 8) / 2}" y="${H - 6}" text-anchor="middle">distance from the antenna</text></svg>`;
  }

  // The antenna as its data sheet would show it: from above and from the side,
  // dB against its usual level.
  function patterns(rows, edges, way, T, compass) {
    const R = 105, W = 2 * R + 60, C = W / 2, LOW = -24, HIGH = 6, r = (db) => R * Math.max(0.02, Math.min(1, (db - LOW) / (HIGH - LOW)));
    const mean = (v) => { const w = v.filter((x) => x != null); return w.length ? w.reduce((a, b) => a + b, 0) / w.length : null; };
    const n = rows.length, step = 360 / n, flat = edges.map((e, k) => k).filter((k) => k < edges.length - 1 && edges[k] < 8);
    const round = rows.map((row) => mean(flat.map((k) => row[k])));
    const rings = (half) => [-20, -10, 0].map((db) => (half ? `<path d="M${C - r(db)} ${R + 20}A${r(db)} ${r(db)} 0 0 1 ${C + r(db)} ${R + 20}" fill="none" stroke="${T.line}"/>` : `<circle cx="${C}" cy="${C}" r="${r(db)}" fill="none" stroke="${T.line}"/>`) + `<text x="${half ? C + r(db) : C + 3}" y="${half ? R + 33 : C - r(db) - 2}" ${half ? 'text-anchor="middle"' : ""}>${half && db < -10 ? "" : `${db} dB`}</text>`).join("");
    const arc = (deg, db) => `${(C + Math.sin(deg * RAD) * r(db)).toFixed(1)},${(C - Math.cos(deg * RAD) * r(db)).toFixed(1)}`;
    const slices = round.map((db, i) => (db == null ? "" : `<polygon points="${C},${C} ${[0, 0.25, 0.5, 0.75, 1].map((t) => arc((i + t) * step, db)).join(" ")}" fill="${T.path.direct}" opacity=".55"><title>${i * step}-${(i + 1) * step}° ${compass((i + 0.5) * step)}: ${db > 0 ? "+" : ""}${db.toFixed(1)} dB</title></polygon>`)).join("");
    const above = `<svg viewBox="0 0 ${W} ${W}" role="img" aria-label="Antenna pattern from above: dB against the usual level in every direction, up to 8 degrees above the horizon" style="width:100%;height:auto;font-size:11px;fill:${T.muted}">${rings(false)}${slices}
      ${[0, 45, 90, 135, 180, 225, 270, 315].map((d) => `<text x="${C + Math.sin(d * RAD) * (R + 16)}" y="${C - Math.cos(d * RAD) * (R + 14) + 4}" text-anchor="middle" ${d % 90 ? "" : `style="font-weight:600" fill="${T.text}"`}>${d % 90 ? d + "°" : compass(d)}</text>`).join("")}</svg>`;
    const side = [];  // toward `way` on the right, away from it on the left
    for (const [turn, sign] of [[0, 1], [180, -1]]) for (let k = 0; k < edges.length - 1; k++) {
      const db = mean([-1, 0, 1].map((j) => rows[mod(Math.floor((way + turn) / step) + j, n)][k]));
      if (db == null) continue;
      const a = Math.max(0, edges[k]), b = edges[k + 1], p = (e) => `${(C + sign * Math.cos(e * RAD) * r(db)).toFixed(1)},${(R + 20 - Math.sin(e * RAD) * r(db)).toFixed(1)}`;
      side.push(`<polygon points="${C},${R + 20} ${[0, 0.25, 0.5, 0.75, 1].map((t) => p(a + (b - a) * t)).join(" ")}" fill="${T.path.direct}" opacity=".55"><title>${a} to ${b}° above the horizon toward ${compass(way + turn)}: ${db > 0 ? "+" : ""}${db.toFixed(1)} dB</title></polygon>`);
    }
    const beside = `<svg viewBox="0 0 ${W} ${R + 42}" role="img" aria-label="Antenna pattern from the side, toward ${Math.round(way)} degrees and the opposite way: dB against the usual level by elevation" style="width:100%;height:auto;font-size:11px;fill:${T.muted}">${rings(true)}<line x1="${C - R - 6}" x2="${C + R + 6}" y1="${R + 20}" y2="${R + 20}" stroke="${T.muted}"/>${side.join("")}
      ${[30, 60, 90, 120, 150].map((e) => `<line x1="${C}" y1="${R + 20}" x2="${C + Math.cos(e * RAD) * R}" y2="${R + 20 - Math.sin(e * RAD) * R}" stroke="${T.line}" stroke-dasharray="2 3"/><text x="${C + Math.cos(e * RAD) * (R + 12)}" y="${R + 24 - Math.sin(e * RAD) * (R + 10)}" text-anchor="middle">${e > 90 ? 180 - e : e}°</text>`).join("")}
      <text x="${W - 2}" y="${R + 14}" text-anchor="end" style="font-weight:600" fill="${T.text}">${compass(way)}</text><text x="2" y="${R + 14}" style="font-weight:600" fill="${T.text}">${compass(way + 180)}</text></svg>`;
    return {above, beside};
  }

  // Two reaches in one compass: `a` with a solid edge, `b` with a dashed one, km in
  // 36 directions. What only one of them covers is full or striped, so that it reads
  // at night too, when all colours are red. shift: b stands that far [east, north] of
  // a, km, and there are only the edges. o: {T, away, farKm, ink: [a, b], only: [a, b], title,
  // third: one more reach from where b stands, dotted}
  let hatched = 0;
  function duel(a, b, o) {
    const {T, away, farKm, ink, only, shift, third} = o, S = 400, C = S / 2, n = a.length, step = 360 / n, id = `r3-duel-${++hatched}`, [dx, dy] = shift || [0, 0];
    const most = Math.max(1, ...a, ...[...b, ...(third || [])].map((km, i) => Math.hypot(Math.sin((i % n + 0.5) * step * RAD) * km + dx, Math.cos((i % n + 0.5) * step * RAD) * km + dy))), k = (C - 24) / most;
    const pt = (deg, km, x = 0, y = 0) => `${(C + (Math.sin(deg * RAD) * km + x) * k).toFixed(1)},${(C - (Math.cos(deg * RAD) * km + y) * k).toFixed(1)}`;
    const arc = (i, km, back = false, x = 0, y = 0) => [0, 0.25, 0.5, 0.75, 1].map((t) => pt((i + (back ? 1 - t : t)) * step, km, x, y)).join(" ");
    const every = tidy(most / farKm, 5) * farKm;
    let rings = "", marks = "";
    for (let km = every; km < most * 1.02; km += every) {
      rings += `<circle cx="${C}" cy="${C}" r="${(km * k).toFixed(1)}" fill="none" stroke="${T.line}"/>`;
      marks += `<text x="${C}" y="${(C - km * k + 4).toFixed(1)}" text-anchor="middle" stroke="${T.card}" stroke-width="3" paint-order="stroke">${away(km)}</text>`;
    }
    const parts = shift ? "" : a.map((km, i) => {
      const lo = Math.min(km, b[i]), hi = Math.max(km, b[i]), one = km > b[i] ? 0 : 1;
      return `<polygon points="${C},${C} ${arc(i, lo)}" fill="${T.muted}" opacity=".18"/>` + (hi - lo < 0.5 ? "" : `<polygon points="${arc(i, lo)} ${arc(i, hi, true)}" fill="${one ? `url(#${id})` : ink[0]}" opacity="${one ? 1 : 0.6}"/>`);
    }).join("");
    const line = (row, x = 0, y = 0) => row.map((km, i) => arc(i, km, false, x, y)).join(" ");
    // The words stand where the most land is that only one of them covers, off the marks in the north.
    const words = shift ? "" : [[a, b, only[0]], [b, a, only[1]]].map(([p, q, text]) => {
      const land = p.map((km, i) => Math.max(0, km * km - q[i] * q[i])), near = land.map((v, i) => (v + land[mod(i - 1, n)] + land[mod(i + 1, n)]) * (mod(i + 2, n) < 4 ? 0.5 : 1)), i = near.indexOf(Math.max(...near));
      if (near[i] < 0.02 * p.reduce((s, km) => s + km * km, 1)) return "";
      const [x, y] = pt((i + 0.5) * step, Math.max(0.5 * (p[i] + q[i]), 0.3 * most)).split(",");
      return `<text x="${Math.max(30, Math.min(S - 30, x))}" y="${+y + 4}" text-anchor="middle" style="font-weight:600;font-size:12px" fill="${T.text}" stroke="${T.card}" stroke-width="4" paint-order="stroke">${text}</text>`;
    }).join("");
    return `<svg viewBox="0 0 ${S} ${S}" role="img" aria-label="${o.title}" style="width:100%;max-width:420px;height:auto;font-size:11px;fill:${T.text}">
      <defs><pattern id="${id}" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="7" height="7" fill="${ink[1]}" opacity=".12"/><path d="M0 1.5H7" stroke="${ink[1]}" stroke-width="2.4"/></pattern></defs>${rings}${parts}
      <polygon points="${line(a)}" fill="${shift ? T.muted : "none"}" fill-opacity=".18" stroke="${ink[0]}" stroke-width="2"/><polygon points="${line(b, dx, dy)}" fill="none" stroke="${ink[1]}" stroke-width="2.5" stroke-dasharray="7 4"/>${third ? `<polygon points="${line(third, dx, dy)}" fill="none" stroke="${T.text}" stroke-width="2" stroke-linecap="round" stroke-dasharray="0.1 5"/>` : ""}${marks}
      ${["N", "E", "S", "W"].map((t, i) => `<text x="${C + Math.sin(i * 90 * RAD) * (C - 9)}" y="${C - Math.cos(i * 90 * RAD) * (C - 9) + 4}" text-anchor="middle" style="font-weight:600;font-size:13px">${t}</text>`).join("")}${words}</svg>`;
  }
  // The edges of that chart for the words under it: solid, dashed or dotted.
  const DASH = {solid: "", dashed: ' stroke-dasharray="7 4"', dotted: ' stroke-dasharray="0.1 5" stroke-linecap="round"'};
  const edge = (ink, how = "solid") => `<svg width="26" height="8" aria-hidden="true" style="margin-right:5px;vertical-align:1px"><path d="M1 4H26" stroke="${ink}" stroke-width="2.5"${DASH[how]}/></svg>`;
  return {REASONS, SHAPES, smooth, body, tidy, shares, swatch, patterns, duel, edge};
})();
