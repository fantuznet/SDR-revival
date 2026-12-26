// Shared bits of the demo pages: header and footer, JSON loading, a replay
// player (play, pause, speed, scrub) and a Leaflet map with a tile fallback.
"use strict";

const REPO = "https://github.com/fantuznet/SDR-revival";
const PAGES = [
  ["index.html", "Overview"],
  ["dashboard/", "Dashboard"],
  ["measured.html", "Real measurements"],
  ["decoders.html", "Decoders"],
  ["tdoa.html", "Locate"],
  ["adsb.html", "Aircraft"],
  ["signals.html", "Waterfall"],
  ["inventions.html", "Experiments"],
];

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const $ = (id) => document.getElementById(id);

function chrome() {
  const here = location.pathname.split("/").pop() || "index.html";
  const top = document.createElement("div");
  top.className = "top";
  top.innerHTML = `<b>SDR box</b><nav aria-label="Pages">${PAGES.map(([href, name]) =>
    `<a href="${href}" ${href === here ? 'class="here" aria-current="page"' : ""}>${name}</a>`).join("")}</nav>
    <span class="sp"></span><a href="${REPO}">GitHub</a>`;
  document.body.prepend(top);
  const nav = top.querySelector("nav"), now = nav.querySelector(".here");  // on a phone the row scrolls
  if (now) nav.scrollLeft = now.offsetLeft - nav.offsetLeft - 40;
  const foot = document.createElement("footer");
  foot.innerHTML = ({
    "index.html": "Marked “real”: measured on real radios. Everything else is simulated by this repository's code, in made-up places.",
    "measured.html": "Measured on real radios; each figure names its record in the repository.",
    "decoders.html": "Each decoder links to its record in the repository.",
  }[here] || "Everything on this page is simulated by this repository's code. All places are made up.")
    + ' <span id="build"></span>';
  document.body.append(foot);
  loadJSON("data/build.json").then((b) => {
    // Pictures of the demo itself, taken when the site was built (make_site.py --pictures).
    for (const img of document.querySelectorAll("img[data-card]"))
      if ((b.pictures || []).includes(img.dataset.card)) img.src = `img/cards/${img.dataset.card}.jpg`;
    $("build").innerHTML = b.commit === "local" ? "Built locally." :
      `Built ${esc(b.built)} from <a href="${REPO}/commit/${esc(b.commit)}">${esc(b.commit.slice(0, 7))}</a>.`;
  }).catch(() => {});
}

async function loadJSON(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}

// A replay clock over [0, duration] seconds of recorded time. onFrame(t) is
// called on every animation frame while playing and on every scrub.
class Player {
  constructor(el, duration, onFrame, opts = {}) {
    this.duration = duration;
    this.onFrame = onFrame;
    this.speed = opts.speed || 1;
    this.t = 0;
    this.playing = false;
    this.loop = opts.loop !== false;
    el.classList.add("player");
    el.innerHTML = `<button class="primary" data-act="play">Play</button>
      <input type="range" min="0" max="1000" value="0" aria-label="Replay position">
      <span class="small muted" data-act="clock"></span>
      <select aria-label="Replay speed">${(opts.speeds || [1, 2, 5, 10]).map((s) =>
        `<option value="${s}" ${s === this.speed ? "selected" : ""}>${s}×</option>`).join("")}</select>`;
    this.btn = el.querySelector("button");
    this.range = el.querySelector("input");
    this.clock = el.querySelector("[data-act=clock]");
    this.fmt = opts.format || ((t) => `${t.toFixed(1)} s / ${duration.toFixed(1)} s`);
    this.btn.onclick = () => (this.playing ? this.pause() : this.play());
    this.range.oninput = () => this.seek((this.range.value / 1000) * this.duration);
    el.querySelector("select").onchange = (e) => { this.speed = Number(e.target.value); };
    this.seek(0);
  }
  play() {
    if (this.t >= this.duration) this.t = 0;
    this.playing = true;
    this.btn.textContent = "Pause";
    let last = performance.now();
    const step = (now) => {
      if (!this.playing) return;
      this.t += (Math.max(0, now - last) / 1000) * this.speed;
      last = now;
      if (this.t >= this.duration) {
        if (this.loop) this.t = 0; else { this.t = this.duration; this.pause(); }
      }
      this.show();
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  pause() { this.playing = false; this.btn.textContent = "Play"; }
  seek(t) { this.t = Math.max(0, Math.min(this.duration, t)); this.show(); }
  show() {
    this.range.value = String(Math.round((this.t / this.duration) * 1000));
    this.clock.textContent = this.fmt(this.t);
    this.onFrame(this.t);
  }
}

// Waterfall colours, 0 to 255. Dark noise floor, signals from blue through yellow to white.
const STOPS = [[0, [0, 0, 16]], [0.35, [11, 42, 107]], [0.6, [31, 155, 209]], [0.8, [245, 215, 66]], [1, [255, 255, 255]]];
function colour(v) {
  const t = v / 255;
  let k = 1;
  while (k < STOPS.length - 1 && STOPS[k][0] < t) k++;
  const [t0, c0] = STOPS[k - 1], [t1, c1] = STOPS[k], f = (t - t0) / (t1 - t0);
  return c0.map((c, i) => c + f * (c1[i] - c));
}

// OpenStreetMap tiles, with a plain background as the fallback (offline, or
// tiles refused): the overlays carry the information, the tiles only context.
function makeMap(el, centre, zoom) {
  const map = L.map(el, {scrollWheelZoom: false}).setView(centre, zoom);
  const osm = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 18,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  });
  // Plain: a faint grid of tile edges, so distances still read without tiles.
  const Grid = L.GridLayer.extend({
    createTile() {
      const c = document.createElement("canvas");
      c.width = c.height = 256;
      const g = c.getContext("2d");
      g.strokeStyle = "rgba(128,128,128,.25)";
      g.strokeRect(0.5, 0.5, 255, 255);
      return c;
    },
  });
  const plain = new Grid({attribution: "No map tiles"});
  osm.addTo(map);
  L.control.layers({"OpenStreetMap": osm, "Plain (no tiles)": plain}, null, {position: "topright"}).addTo(map);
  L.control.scale({imperial: false}).addTo(map);
  let errors = 0;
  osm.on("tileerror", () => { if (++errors === 4) { map.removeLayer(osm); plain.addTo(map); } });
  return map;
}

function stars(n) { return "★".repeat(n) + "☆".repeat(Math.max(0, 5 - n)); }

document.addEventListener("DOMContentLoaded", chrome);
