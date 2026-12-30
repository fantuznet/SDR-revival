// The page of real measurements: small charts from assets/measured.json (each
// figure is quoted from the docs, a test checks that) and, once exported with
// tools/site_capture.py, the gain sweeps and the aircraft coverage of real radios.
"use strict";

const DOCS = `${REPO}/blob/main/`;
const num = (v) => (Number.isInteger(v) ? v.toLocaleString("en") : String(v));
const svg = (w, h, body, label) => `<svg viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" role="img" aria-label="${esc(label)}">${body}</svg>`;
const table = (heads, rows) => `<details class="small"><summary>As a table</summary><table><tr>${heads.map((h) => `<th>${esc(h)}</th>`).join("")}</tr>${
  rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</table></details>`;

// One tooltip for every mark that has data-tip.
function tips() {
  const tip = document.createElement("div");
  tip.className = "tip small";
  tip.hidden = true;
  document.body.append(tip);
  const show = (e) => {
    const mark = e.target.closest?.("[data-tip]");
    tip.hidden = !mark;
    if (!mark) return;
    tip.textContent = mark.dataset.tip;
    const at = mark.getBoundingClientRect(), box = tip.getBoundingClientRect();
    tip.style.left = `${Math.max(6, Math.min(innerWidth - box.width - 6, at.x + at.width / 2 - box.width / 2))}px`;
    tip.style.top = `${at.y - box.height - 8 < 4 ? at.bottom + 8 : at.y - box.height - 8}px`;
  };
  addEventListener("pointerover", show);
  addEventListener("focusin", show);
  addEventListener("scroll", () => { tip.hidden = true; }, {passive: true});
}

// Horizontal bars. series: [{key, name, colour}]; rows: [{name, [key]: value, note}].
function bars(w, {rows, series, max, unit, ticks, label}) {
  const left = 84, right = 64, thick = 16, step = series.length * (thick + 2) + 16, top = 4;
  const h = top + rows.length * step + 24, x = (v) => left + (v / max) * (w - left - right);
  let out = ticks.map((t) => `<line class="grid-line" x1="${x(t)}" x2="${x(t)}" y1="${top}" y2="${h - 22}"/>
    <text class="tick" x="${x(t)}" y="${h - 6}" text-anchor="middle">${num(t)}</text>`).join("");
  rows.forEach((r, i) => {
    const y = top + i * step + 8;
    out += `<text x="${left - 10}" y="${y + (series.length * (thick + 2)) / 2 + 3}" text-anchor="end">${esc(r.name)}</text>`;
    series.forEach((s, k) => {
      const v = r[s.key], bw = Math.max(0, x(v) - left), by = y + k * (thick + 2), r4 = Math.min(4, bw);
      const words = r.note ?? `${num(v)}${unit ? ` ${unit}` : ""}`;
      out += `<path tabindex="0" data-tip="${esc(`${r.name}${s.name ? `, ${s.name}` : ""}: ${words}`)}" fill="var(--series-${s.colour})"
        d="M${left} ${by}h${bw - r4}q${r4} 0 ${r4} ${r4}v${thick - 2 * r4}q0 ${r4} ${-r4} ${r4}h${-(bw - r4)}z"/>
        <text x="${left + bw + 6}" y="${by + 12}">${esc(r.note ?? num(v))}</text>`;
    });
  });
  const key = series.length > 1 ? `<div class="legend">${series.map((s) =>
    `<span><i style="background:var(--series-${s.colour})"></i>${esc(s.name)}</span>`).join("")}</div>` : "";
  return key + svg(w, h, out, label);
}

function clocks(w, rows) {
  const left = 128, right = 18, lo = -0.3, hi = 0.1, h = rows.length * 46 + 44, top = 6;
  const x = (v) => left + ((v - lo) / (hi - lo)) * (w - left - right);
  const ticks = w < 420 ? [-0.3, -0.1, 0.1] : [-0.3, -0.2, -0.1, 0, 0.1];
  let out = ticks.map((t) => `<line class="grid-line" x1="${x(t)}" x2="${x(t)}" y1="${top}" y2="${h - 38}"/>
    <text class="tick" x="${x(t)}" y="${h - 22}" text-anchor="middle">${t}</text>`).join("");
  out += `<line class="axis-line" x1="${x(0)}" x2="${x(0)}" y1="${top}" y2="${h - 38}"/>
    <text class="tick" x="${(left + w - right) / 2}" y="${h - 4}" text-anchor="middle">clock error in ppm; 0 is GPS time</text>`;
  rows.forEach((r, i) => {
    const y = top + i * 46 + 22;
    out += `<text x="0" y="${y}">${esc(r.radio)}</text><text class="tick" x="0" y="${y + 15}">${esc(r.clock)}</text>`;
    r.ppm.forEach((v, k) => {
      out += `<circle tabindex="0" data-tip="${esc(`${r.radio}, ${r.clock}, reading ${k + 1}: ${signed(v)} ppm`)}" cx="${x(v)}" cy="${y + 2}" r="6"
        fill="var(--series-${r.clock === "GPS clock" ? 1 : 2})" stroke="var(--card)" stroke-width="2"/>`;
    });
    const last = r.ppm.at(-1);
    out += `<text x="${x(last) + (last > -0.05 ? -14 : 14)}" y="${y + 6}" text-anchor="${last > -0.05 ? "end" : "start"}">${r.ppm.map(signed).join(" and ")}</text>`;
  });
  return svg(w, h, out, "Clock error of three radios against DAB+");
}
const signed = (v) => (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(3);

// Noise floor over the gain steps, one small chart per radio: same scale.
function sweeps(w, tunes) {
  const cols = w > 760 ? Math.max(2, Math.min(4, tunes.length)) : w > 420 ? 2 : 1, gap = 18, cw = Math.floor((w - gap * (cols - 1)) / cols), ch = 170;
  const all = tunes.flatMap((t) => t.steps.map((s) => s[1]));
  const lo = Math.floor(Math.min(...all) / 10) * 10, hi = Math.ceil(Math.max(...all) / 10) * 10;
  return `<div class="multiples" style="grid-template-columns:repeat(${cols},1fr)">${tunes.map((t) => {
    const left = 34, y = (v) => 12 + ((hi - v) / (hi - lo)) * (ch - 40), x = (i) => left + 6 + (i / (t.steps.length - 1)) * (cw - left - 16);
    let out = "";
    for (let v = lo; v <= hi; v += (hi - lo) > 50 ? 20 : 10)
      out += `<line class="grid-line" x1="${left}" x2="${cw}" y1="${y(v)}" y2="${y(v)}"/><text class="tick" x="${left - 5}" y="${y(v) + 4}" text-anchor="end">${v}</text>`;
    out += `<path d="M${t.steps.map((s, i) => `${x(i).toFixed(1)} ${y(s[1]).toFixed(1)}`).join("L")}" fill="none" stroke="var(--series-1)" stroke-width="2" stroke-linejoin="round"/>`;
    t.steps.forEach((s, i) => {
      const picked = s[0] === t.picked;
      out += `<circle tabindex="0" data-tip="${esc(`${s[0]}: ${s[1]} dBFS/Hz${s[2] ? "" : ", not usable"}${picked ? ", picked" : ""}`)}" cx="${x(i)}" cy="${y(s[1])}"
        r="${picked ? 7 : 4}" fill="${s[2] ? "var(--series-1)" : "var(--card)"}" stroke="${s[2] ? "var(--card)" : "var(--series-1)"}" stroke-width="2"/>`;
    });
    out += `<text class="tick" x="${left}" y="${ch - 6}">least gain</text><text class="tick" x="${cw}" y="${ch - 6}" text-anchor="end">most gain</text>`;
    return `<div><b>${esc(t.radio)}</b> <span class="small muted">${t.through ? `through its ${esc(t.through.toUpperCase().replace("XB", "XB-"))}` : ""}</span>
      <div class="small muted">picked: ${esc(t.picked)}</div>${svg(cw, ch, out, `Noise floor of the ${t.radio} by gain step`)}</div>`;
  }).join("")}</div>`;
}

const BAND_WORDS = {"2m": "2 m (145 MHz)", "70cm": "70 cm (435 MHz)", fm: "FM radio", adsb: "Aircraft (1090 MHz)", wxsat: "Weather satellites (137 MHz)",
  airband: "Airband (125 MHz)", ism433: "Sensors (433 MHz)", dab: "DAB+", marine: "Marine (160 MHz)"};

function gains(data) {
  const box = $("sweeps"), pick = $("sweep-band"), count = {};
  for (const t of data.tunes) (count[t.band] ||= []).push(t);
  const bands = Object.keys(count).sort((a, b) => count[b].length - count[a].length);
  pick.innerHTML = bands.map((b) => `<option value="${esc(b)}">${esc(BAND_WORDS[b] || b)}</option>`).join("");
  const draw = () => {
    const tunes = count[pick.value];
    box.innerHTML = sweeps(box.clientWidth || 600, tunes)
      + table(["Radio", "Gain", "Noise floor (dBFS/Hz)", "Usable"], tunes.flatMap((t) => t.steps.map((s) => [t.radio, s[0], s[1], s[2] ? "yes" : "no"])));
  };
  pick.onchange = draw;
  $("sweep").hidden = false;
  return draw;
}

function coverage(data) {
  $("coverage").hidden = false;
  $("coverage-place").textContent = data.place;
  const map = makeMap($("coverage-map"), data.spot, 8).fitBounds(L.latLng(data.spot).toBounds(205e3)), squares = L.layerGroup().addTo(map);
  for (const km of [50, 100])
    L.circle(data.spot, {radius: km * 1000, fill: false, color: "#667085", weight: 1, interactive: false}).addTo(map);
  L.circleMarker(data.spot, {radius: 7, color: "#fff", weight: 2, fillColor: "#c4321b", fillOpacity: 1})
    .bindTooltip("The antenna is drawn here. It really stands somewhere else.").addTo(map);
  // One hue, light to dark: more receptions.
  const ramp = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"];
  const [dlat, dlon, dm] = data.grid, radio = $("coverage-radio"), layer = $("coverage-layer");
  radio.innerHTML = data.captures.map((c, i) => `<option value="${i}">${esc(c.radio)}</option>`).join("");
  const bands = [[0, 99, "all heights"], [3, 5, "3 to 6 km"], [6, 8, "6 to 9 km"], [9, 14, "9 km and higher"]];
  layer.innerHTML = bands.map(([, , name], i) => `<option value="${i}">${name}</option>`).join("");
  const draw = () => {
    const c = data.captures[radio.value], [low, high] = bands[layer.value], sum = new Map();
    for (const [la, lo, k, n] of c.squares)
      if (k >= low && k <= high) sum.set(`${la},${lo}`, (sum.get(`${la},${lo}`) || 0) + 10 ** (n / 2));
    squares.clearLayers();
    for (const [key, n] of sum) {
      const [la, lo] = key.split(",").map(Number), colour = ramp[Math.min(ramp.length - 1, Math.floor(2 * Math.log10(n)))];
      L.rectangle([[la * dlat, lo * dlon], [(la + 1) * dlat, (lo + 1) * dlon]], {stroke: false, fillColor: colour, fillOpacity: 0.75})
        .bindTooltip(`about ${num(Number(n.toPrecision(1)))} receptions`).addTo(squares);
    }
    const top = Math.max(...c.squares.map((s) => s[2])) + 1;
    $("coverage-facts").textContent = `${c.radio}, ${c.days} ${c.days === 1 ? "day" : "days"} in ${month(c.month)}: `
      + `about ${num(c.receptions)} aircraft positions up to ${top * (dm / 1000)} km high.`;
    $("coverage-3d").href = `dashboard/spectrum.html?capture=coverage-${radio.value}`;
  };
  $("coverage-key").innerHTML = `<span>receptions per square: few</span>${ramp.map((c) => `<i style="background:${c};border-radius:2px;margin:3px -12px 0 0"></i>`).join("")}<span style="margin-left:12px">many</span><span>circles: 50 and 100 km</span>`;
  radio.onchange = layer.onchange = draw;
  draw();
}

// Pictures of real signals: site_capture.py leaves out where and exactly when.
const KINDS = {dab: "DAB+ ensemble", fm: "FM broadcast station", beacon: "Amateur beacon"};
function waterfalls(doc) {
  const lut = Array.from({length: 256}, (_, i) => colour(i));
  for (const w of doc.waterfalls) {
    const raw = Uint8Array.from(atob(w.data), (c) => c.charCodeAt(0));
    const card = document.createElement("div"), name = KINDS[w.kind] || w.kind;
    card.className = "card";
    card.innerHTML = `<h3>${esc(name)}</h3><canvas width="${w.cols}" height="${w.rows}" role="img"
        aria-label="${esc(`Waterfall of a ${name} with the ${w.radio}`)}" style="width:100%;height:220px;image-rendering:pixelated"></canvas>
      <div class="legend" style="justify-content:space-between"><span>${-w.khz / 2} kHz</span><span>middle</span><span>+${w.khz / 2} kHz</span></div>
      <p class="small">${esc(w.radio)}, gain ${esc(w.gain)}, ${month(w.month)}, ${w.seconds} s.</p>
      <p class="small muted">Dark is ${num(w.low_db)} dBFS, white ${num(w.high_db)} dBFS.</p>`;
    const g = card.querySelector("canvas").getContext("2d"), img = g.createImageData(w.cols, w.rows);
    for (let y = 0; y < w.rows; y++)
      for (let x = 0; x < w.cols; x++)
        img.data.set([...lut[raw[(w.rows - 1 - y) * w.cols + x]], 255], 4 * (y * w.cols + x));
    g.putImageData(img, 0, 0);
    $("waterfall-cards").append(card);
  }
  $("waterfalls").hidden = false;
}

const month = (text) => new Date(`${text}-01T12:00Z`).toLocaleString("en", {month: "long", year: "numeric", timeZone: "UTC"});

document.addEventListener("DOMContentLoaded", async () => {
  tips();
  const m = await loadJSON("assets/measured.json");
  for (const [part, name] of [["clocks", "clocks"], ["offset", "offset"], ["decoder", "decoder"], ["dab", "gain"], ["drive", "drive"]])
    $(name).querySelector(".source").innerHTML = `Record: <a href="${DOCS}${m[part].doc}">${m[part].doc.split("#")[0]}</a>`;
  for (const el of document.querySelectorAll("[data-doc]"))
    el.querySelector(".source").innerHTML = `Record: <a href="${DOCS}${m[el.dataset.doc].doc}">${m[el.dataset.doc].doc.split("#")[0]}</a>`;
  $("table-clocks").innerHTML = table(["Radio", "Clock", "Readings (ppm)"], m.clocks.rows.map((r) => [r.radio, r.clock, r.ppm.map(signed).join(", ")]));
  $("table-offset").innerHTML = table(["rxvga1 / rxvga2", "Offset removed", "Offset left in"], m.offset.rows.map((r) => [r.name, r.after, r.before]));
  $("table-decoder").innerHTML = table(["Recording", "sdrdsp", "dump1090x", "dump1090x, carrier taken out for it"], m.decoder.rows.map((r) => [r.name, num(r.own), num(r.other), num(r.helped)]));
  let sweep = null;
  const draw = () => {
    const width = (id) => $(id).clientWidth;
    $("chart-clocks").innerHTML = clocks(width("chart-clocks"), m.clocks.rows);
    $("chart-offset").innerHTML = bars(width("chart-offset"), {rows: m.offset.rows, max: 800, ticks: [0, 400, 800], unit: "messages", label: "ADS-B messages in 9 seconds",
      series: [{key: "after", name: "offset removed", colour: 1}, {key: "before", name: "offset left in", colour: 2}]});
    $("chart-decoder").innerHTML = bars(width("chart-decoder"), {rows: m.decoder.rows, max: 13000, ticks: [0, 6000, 12000], unit: "messages", label: "Aircraft messages read from three recordings of a minute, by two decoders",
      series: [{key: "own", name: "SDR box's own decoder", colour: 1}, {key: "other", name: "dump1090x", colour: 2}]});
    $("chart-dab").innerHTML = bars(width("chart-dab"), {rows: m.dab.rows, max: 1, ticks: [0, 0.5, 1], label: "DAB+ quality by gain", series: [{key: "value", name: "", colour: 1}]});
    $("chart-drive").innerHTML = bars(width("chart-drive"), {rows: m.drive.rows, max: 2.5, ticks: [0, 1, 2], unit: "V", label: "Peak-to-peak voltage by drive setting", series: [{key: "value", name: "", colour: 1}]});
    sweep?.();
  };
  const have = (await loadJSON("data/build.json").catch(() => ({}))).captures || [];
  if (have.includes("gain")) sweep = gains(await loadJSON("captures/gain.json"));
  draw();
  let wait = 0;
  addEventListener("resize", () => { clearTimeout(wait); wait = setTimeout(draw, 150); });
  if (have.includes("waterfall")) waterfalls(await loadJSON("captures/waterfall.json"));
  if (have.includes("coverage")) coverage(await loadJSON("captures/coverage.json"));
  if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
});
