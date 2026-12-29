// Traffic map (/map): everything the box decoded with a position, on one map.
//
// Layers: APRS (filled dot = heard direct, ring = through a digipeater,
// diamond = object), aircraft (coloured by altitude), ships, sensors with a
// GPS, other positioned decodes (radiosondes...), WSPR and FT8/FT4 spots (their
// locator square, coloured by the best SNR), satellites (footprint, ground track), the box and
// its edge/TDOA nodes, and, when those features exist, measured antenna
// coverage (/api/survey/layer), ADS-B range per receiver
// (/api/adsb/compare), the aircraft it misses (/api/adsb/online: asks an
// online service while somebody wants it, off at first) and every place heard in the last 30 days, coloured by
// how the signal came past the terrain (/api/reception/layer, off at first),
// the bearings of a fox hunt with the place where they cross
// (/api/fox/layer; /map?hunt=NAME opens on one), and the fixed DMR/TETRA stations
// the public registers place, coloured by how well each is heard now, with the
// heard channels no register names listed as place unknown (/api/map/digital).
// Overlays: range rings, Maidenhead grid, day/night.
// Time: a window back from now, trails, and a slider to replay the window.
// The base map comes from sdrbox (/api/basemap, cached on the box).
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const R = 6371.0088;
  const u = window.sdrboxUnits;
  const rad = (d) => d * Math.PI / 180, deg = (r) => r * 180 / Math.PI;

  const whole = (v) => Math.round(v).toLocaleString("en-US");

  const LAYERS = {
    aprs: {label: "APRS stations", colour: "#e8590c", stale: 3600},
    adsb: {label: "Aircraft (ADS-B)", colour: "#1c7ed6", stale: 300},
    ais: {label: "Ships (AIS)", colour: "#0b7285", stale: 1800},
    ism: {label: "Sensors with GPS (rtl_433)", colour: "#2f9e44", stale: 3600},
    other: {label: "Sondes and other", colour: "#9c36b5", stale: 3600},
    wspr: {label: "WSPR spots", colour: "#c2255c", stale: 3600},
    ft8: {label: "FT8 and FT4 spots", colour: "#f08c00", stale: 3600},
    sats: {label: "Satellites", colour: "#5f3dc4"},
    nodes: {label: "Receivers (box, nodes)", colour: "#343a40"},
    survey: {label: "Measured antenna coverage", colour: "#1a9850", optional: true},
    adsbrange: {label: "ADS-B range per receiver", colour: "#1864ab", optional: true},
    online: {label: "Missed aircraft (online data)", colour: "#c92a2a", optional: true, off: true},
    reception: {label: "Received points (30 days)", colour: "#2a78d6", optional: true, off: true},
    fox: {label: "Fox hunt bearings", colour: "#a61e4d", optional: true},
    digital: {label: "Digital stations (register)", colour: "#0c8599", optional: true},
  };
  const SQUARES = ["wspr", "ft8"]; // locator squares from a log, not tracks
  // The same names and colours as the 3D reception map (reception.js).
  // Colours for a light map: sdrboxTheme makes the dark ones among them lighter in the dark.
  for (const layer of Object.values(LAYERS)) {
    const light = layer.colour;
    Object.defineProperty(layer, "colour", {get: () => sdrboxTheme.line(light)});
  }
  const PATHS = {direct: ["direct line of sight", "#2a78d6"], unknown: ["height unknown", "#7d8594"], edge: ["over an edge (bent)", "#d98200"], beyond: ["beyond the terrain", "#c4287a"]};
  const OVERLAYS = {
    rings: "Range rings around the box",
    grid: "Maidenhead grid",
    night: "Day and night (grey line)",
    labels: "Names next to markers",
    boxes: "Heard by the other boxes (Fleet)",
  };
  const KEY = "sdrbox.map";
  const prefs = (() => { try { return JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch { return {}; } })();
  const on = Object.fromEntries(Object.keys(LAYERS).map((k) => [k, prefs.layers?.[k] ?? !LAYERS[k].off]));
  const over = Object.fromEntries(Object.keys(OVERLAYS).map((k) => [k, prefs.overlays?.[k] ?? (k !== "grid")]));
  function save() {
    try {
      localStorage.setItem(KEY, JSON.stringify({layers: on, overlays: over, window: savedWindow, trail: $("trail").value,
        basemap: $("basemap").value, opacity: +$("opacity").value}));
    } catch { /* private mode */ }
  }
  for (const k of ["window", "trail", "basemap"]) {
    if ([...$(k).options].some((o) => o.value === prefs[k])) $(k).value = prefs[k];
  }
  if (Number.isFinite(prefs.opacity)) $("opacity").value = prefs.opacity;

  // A sender link can reveal its layer and pass a Tracks window for this
  // visit. Only explicit control changes should alter saved preferences.
  const MAX_QUERY = 2048, MAX_POINTS_PER_TRACK = 400;
  const params = new URLSearchParams(location.search.length <= MAX_QUERY ? location.search : "focus=");
  const key = params.get("focus");
  let invalidFocus = key !== null && (!sdrboxMapLink.valid(key) || params.getAll("focus").length !== 1);
  let selected = invalidFocus ? null : key;
  let savedWindow = $("window").value, revealed = null;
  const layerOn = (layer) => on[layer] || layer === revealed;
  // A link can open one hunt: it shows even when its layer was switched off.
  let hunt = params.get("hunt")?.slice(0, 40) || "", toHunt = !!hunt;
  if (hunt) revealed = "fox";
  if (selected) {
    $("focus-note").after($("detail"));
    const w = params.get("window");
    if ([...$("window").options].some((opt) => opt.value === w)) $("window").value = w;
  }

  // ---- API ----
  function showLogin() { $("login").hidden = false; $("login-token").focus(); }
  async function api(url, opts = {}) {
    const method = opts.method || "GET";
    const headers = {};
    if (method !== "GET") headers["X-Sdrbox"] = "1";
    let body;
    if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(opts.json); }
    return dashboardFetch(url, {method, headers, body}, showLogin);
  }
  async function getJSON(url) { const r = await api(url); return r.ok ? r.json() : null; }
  // 204 No Content (nothing measured yet) or an error: no layer.
  async function optional(url) { try { const r = await api(url); return r.status === 200 ? await r.json() : null; } catch { return null; } }

  // ---- view: Web Mercator, fractional zoom ----
  const cv = $("map"), ctx = cv.getContext("2d");
  let W = 0, H = 0, dpr = 1;
  const view = {lat: 47.37, lon: 8.54, z: 9};
  const fromHash = () => {
    const m = location.hash.match(/^#(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?),(\d+(?:\.\d+)?)$/);
    if (!m || Math.abs(+m[1]) > 90 || Math.abs(+m[2]) > 180 || +m[3] < 1 || +m[3] > 19) return false;
    view.lat = +m[1]; view.lon = +m[2]; view.z = +m[3];
    return true;
  };
  const hashed = fromHash();
  const worldX = (lon, z) => (lon + 180) / 360 * 256 * 2 ** z;
  const worldY = (lat, z) => {
    const s = Math.sin(rad(Math.max(-85.05, Math.min(85.05, lat))));
    return (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * 256 * 2 ** z;
  };
  const lonOf = (wx, z) => wx / (256 * 2 ** z) * 360 - 180;
  const latOf = (wy, z) => deg(Math.atan(Math.sinh(Math.PI * (1 - 2 * wy / (256 * 2 ** z)))));
  const sx = (lon) => worldX(lon, view.z) - worldX(view.lon, view.z) + W / 2;
  const sy = (lat) => worldY(lat, view.z) - worldY(view.lat, view.z) + H / 2;
  const unproject = (x, y) => ({
    lon: lonOf(worldX(view.lon, view.z) + x - W / 2, view.z),
    lat: latOf(worldY(view.lat, view.z) + y - H / 2, view.z),
  });
  const kmPerPx = () => 40075.016686 * Math.cos(rad(view.lat)) / (256 * 2 ** view.z);

  // Budget a 4K backing store even on much larger or high-DPI displays.
  // Drawing and pointer coordinates remain in CSS pixels.
  const MAX_PIXELS = 3840 * 2160, MAX_EDGE = 8192;
  function resize() {
    const r = cv.getBoundingClientRect();
    W = Math.max(1, r.width); H = Math.max(1, r.height);
    dpr = Math.min(window.devicePixelRatio || 1, MAX_EDGE / Math.max(W, H), Math.sqrt(MAX_PIXELS / (W * H)));
    const w = Math.max(1, Math.floor(W * dpr)), h = Math.max(1, Math.floor(H * dpr));
    if (cv.width !== w) cv.width = w;
    if (cv.height !== h) cv.height = h;
    queue();
  }
  sdrboxResized(resize).observe(cv);
  window.addEventListener("resize", resize);
  const expand = $("map-expand");
  expand.onclick = () => {
    const wide = $("wrap").classList.toggle("expanded");
    $("side").hidden = wide;
    expand.setAttribute("aria-expanded", String(!wide));
    expand.textContent = wide ? "Show controls" : "Expand map";
  };
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && $("side").hidden && $("login").hidden) {
      expand.click();
      expand.focus();
    }
  });

  // ---- geometry ----
  function dest(lat, lon, km, brg) {
    const d = km / R, b = rad(brg), p1 = rad(lat), l1 = rad(lon);
    const p2 = Math.asin(Math.sin(p1) * Math.cos(d) + Math.cos(p1) * Math.sin(d) * Math.cos(b));
    const l2 = l1 + Math.atan2(Math.sin(b) * Math.sin(d) * Math.cos(p1), Math.cos(d) - Math.sin(p1) * Math.sin(p2));
    return [deg(p2), ((deg(l2) + 540) % 360) - 180];
  }
  const distKm = sdrboxPlace.distanceKm;
  function bearing(a, b) {
    const y = Math.sin(rad(b[1] - a[1])) * Math.cos(rad(b[0]));
    const x = Math.cos(rad(a[0])) * Math.sin(rad(b[0])) - Math.sin(rad(a[0])) * Math.cos(rad(b[0])) * Math.cos(rad(b[1] - a[1]));
    return (deg(Math.atan2(y, x)) + 360) % 360;
  }
  function locator(lat, lon) {
    lon += 180; lat += 90;
    let s = String.fromCharCode(65 + Math.floor(lon / 20), 65 + Math.floor(lat / 10));
    lon %= 20; lat %= 10;
    s += Math.floor(lon / 2) + "" + Math.floor(lat);
    lon %= 2; lat %= 1;
    return s + String.fromCharCode(97 + Math.floor(lon * 12), 97 + Math.floor(lat * 24));
  }
  // A polygon around the globe (rings, footprints): lines that jump the
  // date line are broken instead of drawn across the map.
  function pathLatLon(pts, close) {
    ctx.beginPath();
    let prev = null;
    for (const [la, lo] of pts) {
      const x = sx(lo), y = sy(la);
      if (prev == null || Math.abs(lo - prev) > 180) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      prev = lo;
    }
    if (close) ctx.closePath();
  }
  function circle(lat, lon, km, n = 96) {
    const out = [];
    for (let i = 0; i <= n; i++) out.push(dest(lat, lon, km, i * 360 / n));
    return out;
  }

  // ---- base map tiles ----
  let basemap = null;
  const tiles = new Map();
  const TILE_CACHE = 600, TILE_REQUESTS = 8, VISIBLE_TILES = 160;
  let loading = 0;
  function tile(z, x, y) {
    const key = `${z}/${x}/${y}`;
    let t = tiles.get(key);
    if (t && !(t.state === "none" && Date.now() - t.at > 60000)) return t;
    // A completion requests a redraw. Skip work for offscreen tiles when
    // panning faster than the tile server or image decoder can keep up.
    if (loading >= TILE_REQUESTS) return null;
    // In the dark a tile is kept twice (sdrboxTheme.tile), so half as many.
    const most = sdrboxTheme.dark ? TILE_CACHE / 2 : TILE_CACHE;
    for (const [oldKey, old] of tiles) {
      if (tiles.size < most) break;
      if (old.state === "loading") continue;
      old.img?.close();
      tiles.delete(oldKey);
    }
    loading++;
    t = {state: "loading"};
    tiles.set(key, t);
    api("/api/basemap/" + key).then(async (r) => {
      if (r.status !== 200) throw new Error("no tile");
      t.img = await createImageBitmap(await r.blob());
      t.state = "ok";
    }).catch(() => { t.state = "none"; t.at = Date.now(); }).finally(() => { loading--; queue(); });
    return t;
  }
  function drawTiles() {
    if ($("basemap").value === "off" || !basemap?.enabled) return "";
    // On wide displays use the next coarser level when the visible tiles
    // would otherwise thrash the cache. Panning and marker precision stay unchanged.
    const minZ = basemap.min_zoom ?? 0;
    let zi = Math.max(minZ, Math.min(basemap.max_zoom ?? 19, Math.round(view.z)));
    while (zi > minZ) {
      const size = 256 * 2 ** (view.z - zi);
      if ((Math.ceil(W / size) + 1) * (Math.ceil(H / size) + 1) <= VISIBLE_TILES) break;
      zi--;
    }
    const scale = 2 ** (view.z - zi);
    const cx = worldX(view.lon, zi), cy = worldY(view.lat, zi);
    const n = 2 ** zi, size = 256 * scale;
    const x0 = Math.floor((cx - W / 2 / scale) / 256), x1 = Math.floor((cx + W / 2 / scale) / 256);
    const y0 = Math.max(0, Math.floor((cy - H / 2 / scale) / 256)), y1 = Math.min(n - 1, Math.floor((cy + H / 2 / scale) / 256));
    if ((x1 - x0 + 1) * (y1 - y0 + 1) > VISIBLE_TILES) return "Zoom in to see the street map.";
    let want = 0, got = 0, waiting = 0;
    ctx.save();
    ctx.globalAlpha = +$("opacity").value / 100;
    for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) {
      want++;
      const t = tile(zi, ((x % n) + n) % n, y);
      if (!t || t.state === "loading") { waiting++; continue; }
      if (t.state !== "ok") continue;
      ctx.drawImage(sdrboxTheme.tile(t.img), W / 2 + (x * 256 - cx) * scale, H / 2 + (y * 256 - cy) * scale, size + 0.5, size + 0.5);
      got++;
    }
    ctx.restore();
    if (waiting) return "Loading the map…";
    if (!got && want) return "No map tiles here (offline and not cached): traffic is still drawn.";
    return "";
  }

  // ---- data ----
  let traffic = null, sats = null, nodes = [], home = null, survey = null, adsbcmp = null, heard = null, fox = null, online = null, meter = null, digital = null, asked = null;
  const avail = {survey: false, adsbrange: false, reception: false, fox: false, online: false, digital: false};
  let replay = null; // null = live, else unix time
  let playing = false, follow = false, fullPath = true;
  let focusPending = !!selected;
  const hits = []; // [x, y, item] of drawn markers, for hover and click

  // A busy window has more decodes than one answer may read. The box then reads those
  // in view (`area`), so a move asks again. The first answer is always without a view:
  // it says where there is something at all.
  const read = {view: "", area: null};
  let moveTimer = null;
  const busy = () => !!(traffic?.area || traffic?.truncated);
  function inView() {
    const a = unproject(0, 0), b = unproject(W, H);
    return {south: b.lat, west: a.lon, north: a.lat, east: b.lon};
  }
  const viewKey = () => Object.values(inView()).map((v) => v.toFixed(4)).join();
  function readView() {
    const v = inView(), a = read.area, key = viewKey();
    const has = traffic?.area && !traffic.truncated && a && v.south >= a.south && v.west >= a.west && v.north <= a.north && v.east <= a.east;
    if (!busy() || key === read.view || has) return;
    clearTimeout(moveTimer);
    moveTimer = setTimeout(() => { if (viewKey() === key) loadTraffic(); else readView(); }, 300);
  }

  async function loadTraffic() {
    const w = $("window").value;
    let area = null, seen = "";
    if (busy()) {
      const v = inView(), y = (v.north - v.south) / 4, x = (v.east - v.west) / 4;  // room for a small move
      area = {south: v.south - y, west: v.west - x, north: v.north + y, east: v.east + x};
      seen = read.view = viewKey();
    }
    try {
      const boxes = over.boxes, place = area ? "&area=" + Object.values(area).map((v) => v.toFixed(3)).join() : "";
      const res = await getJSON(`/api/map/traffic?window=${w}${boxes ? "&boxes=1" : ""}${place}`);
      if (w !== $("window").value || boxes !== over.boxes || (area && seen !== read.view)) return;
      read.area = area;
      if (!res) throw new Error("no answer");
      // Match trafficmap.MAX_POINTS_PER_TRACK. Never centre or draw a
      // path through a decoder's no-fix sentinel or an invalid coordinate.
      for (const [layer, list] of Object.entries(res.layers || {})) {
        if (SQUARES.includes(layer)) continue;
        for (const tr of list) {
          const points = Array.isArray(tr.points) ? tr.points : [];
          tr.points = points.slice(-MAX_POINTS_PER_TRACK).filter((p) => Array.isArray(p) &&
            Number.isFinite(p[0]) && p[0] >= res.since && p[0] <= res.until && sdrboxMapLink.position(p[1], p[2]));
        }
      }
      traffic = res;
      u.use(res.units);
      if (focusPending) {
        const it = items().find((x) => x.tr.id === selected);
        if (it) {
          focusPending = false;
          if (!on[it.layer]) revealed = it.layer;
          if (!hashed && !moved) { view.lat = it.p[1]; view.lon = it.p[2]; moved = true; }
        }
      }
      setLive("live · every 10 s", "on");
      if (res.home) home = [res.home.lat, res.home.lon];
      $("demo-tag").hidden = !res.demo;
      $("notes").innerHTML = (res.notes || []).map(esc).join("<br>");
    } catch (e) {
      if (String(e.message) !== "login required") {
        $("notes").innerHTML = `<span class="err">Could not load traffic: ${esc(e.message)}</span>`;
        setLive("sdrbox not reachable", "bad");
      }
    }
    renderSide();
    queue();
  }
  async function loadExtras() {
    loadDigital();
    const [loc, s, sv, ac, rc, fx, ol] = await Promise.all([
      getJSON("/api/location").catch(() => null),
      on.sats ? getJSON("/api/map/satellites").catch(() => null) : null,
      // Other features' layers: asked only when the box has them (traffic.extras).
      traffic?.extras?.survey ? optional("/api/survey/layer") : null,
      traffic?.extras?.adsbrange ? optional("/api/adsb/compare") : null,
      traffic?.extras?.reception && on.reception ? optional("/api/reception/layer?days=30") : null,
      traffic?.extras?.fox ? optional("/api/fox/layer" + (hunt ? "?hunt=" + encodeURIComponent(hunt) : "")) : null,
      traffic?.extras?.online && on.online ? optional("/api/adsb/online") : null,
    ]);
    if (loc) {
      nodes = (loc.stations || []).filter((n) => Number.isFinite(n.lat) && Number.isFinite(n.lon));
      if (loc.location) home = [loc.location.lat, loc.location.lon];
    }
    if (s) sats = s;
    survey = sv && sv.receivers ? sv : null;
    adsbcmp = ac && ac.receivers && ac.has_location ? ac : null;
    avail.survey = !!survey; avail.adsbrange = !!adsbcmp;
    if (traffic?.extras?.reception && on.reception) heard = heardPoints(rc);
    avail.reception = !!traffic?.extras?.reception;
    online = ol || online;
    avail.online = !!traffic?.extras?.online;
    fox = fx?.bearings?.length ? fx : null;
    avail.fox = !!fox;
    renderSide();
    queue();
  }
  async function loadDigital() {  // the slowest answer: no other layer waits for it
    avail.digital = !!traffic?.extras?.digital;
    if (!avail.digital || !on.digital) return;
    const w = $("window").value;
    if (asked === w) return;  // still on its way
    if (digital && digital.window !== w) { digital = null; renderSide(); queue(); }
    asked = w;
    const res = await optional(`/api/map/digital?hours=${w / 3600}`);
    if (asked !== w) return;  // another time was chosen since
    asked = null;
    if (res) digital = {...res, window: w};
    renderSide();
    queue();
  }

  function heardPoints(layer) {  // none yet with the antenna as it stands now
    if (!layer?.points) return {rows: [], polygon: [], limits: [], home: null};
    const f = Object.fromEntries(layer.points.fields.map((name, i) => [name, i])), order = Object.keys(PATHS);
    const rows = layer.points.rows.map((r) => ({lat: r[f.lat], lon: r[f.lon], alt: r[f.alt_m], n: r[f.n], ts: r[f.ts], lost: r[f.lost_db],
      kind: layer.points.kinds[r[f.kind]], device: layer.points.devices[r[f.device]], path: layer.points.paths[r[f.path]]}));
    // The rare ones last, so they are not covered.
    return {rows: rows.sort((a, b) => order.indexOf(a.path) - order.indexOf(b.path)), polygon: layer.polygon, limits: layer.limits || [], terrain: layer.terrain, home: layer.home};
  }

  // Every positioned thing at time t: its newest point at or before t.
  function now() { return replay ?? (traffic ? Math.max(traffic.until, Date.now() / 1000) : Date.now() / 1000); }
  function items() {
    if (!traffic) return [];
    const t = now(), out = [];
    const q = $("filter").value.trim().toLowerCase();
    for (const [layer, list] of Object.entries(traffic.layers || {})) {
      if (SQUARES.includes(layer)) continue;
      for (const tr of list) {
        let i = tr.points.length - 1;
        while (i >= 0 && tr.points[i][0] > t) i--;
        if (i < 0) continue;
        const p = tr.points[i];
        if (q && !`${tr.ident} ${tr.label || ""} ${tr.sender || ""}`.toLowerCase().includes(q)) continue;
        out.push({layer, tr, p, i, age: t - p[0]});
      }
    }
    return out;
  }
  const bandOf = (s) => s.band || "band unknown";
  function spots(layer) {
    if (!traffic?.layers?.[layer]) return [];
    const t = now(), q = $("filter").value.trim().toLowerCase();
    return traffic.layers[layer].filter((s) => s.time <= t && (!q || `${s.call} ${s.locator} ${bandOf(s)} ${s.mode || ""}`.toLowerCase().includes(q)));
  }
  // One entry per locator square: its spots newest first, and the best SNR.
  function squares(layer) {
    const out = new Map();
    for (const s of spots(layer)) {
      const sq = out.get(s.locator);
      if (!sq) out.set(s.locator, {layer, s, snr: s.snr, spots: [s]});
      else { sq.spots.push(s); sq.snr = Math.max(sq.snr, s.snr); if (s.time > sq.s.time) sq.s = s; }
    }
    return [...out.values()];
  }

  // ---- drawing ----
  let queued = false;
  window.addEventListener("sdrbox-theme", () => { renderSide(); queue(); });
  function queue() { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; draw(); }); } }

  const altColour = (m) => {
    if (m == null) return "#868e96";
    const t = Math.max(0, Math.min(1, m / 12000));
    return `hsl(${Math.round(30 + t * 250)} 75% ${sdrboxTheme.dark ? 65 : 45}%)`;
  };
  const snrColour = (snr) => `hsl(${Math.round(Math.max(0, Math.min(1, (snr + 30) / 30)) * 120)} 70% 45%)`;

  function marker(layer, x, y, tr, alpha) {
    const c = layer === "adsb" ? altColour(tr.alt_m ?? null) : LAYERS[layer].colour;
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.translate(x, y);
    ctx.fillStyle = c; ctx.strokeStyle = c; ctx.lineWidth = 2;
    const rot = Number.isFinite(tr.course) ? rad(tr.course) : null;
    if (layer === "adsb") {
      ctx.rotate(rot ?? 0);
      ctx.beginPath(); ctx.moveTo(0, -9); ctx.lineTo(6, 7); ctx.lineTo(0, 4); ctx.lineTo(-6, 7); ctx.closePath();
      ctx.fill(); ctx.strokeStyle = "#fff"; ctx.lineWidth = 1; ctx.stroke();
    } else if (layer === "ais") {
      ctx.rotate(rot ?? 0);
      ctx.beginPath(); ctx.moveTo(0, -9); ctx.lineTo(5, -2); ctx.lineTo(5, 7); ctx.lineTo(-5, 7); ctx.lineTo(-5, -2); ctx.closePath();
      ctx.fill(); ctx.strokeStyle = "#fff"; ctx.lineWidth = 1; ctx.stroke();
    } else if (layer === "aprs") {
      if (tr.ident && String(tr.id).startsWith("aprs:obj:")) {
        ctx.beginPath(); ctx.moveTo(0, -7); ctx.lineTo(7, 0); ctx.lineTo(0, 7); ctx.lineTo(-7, 0); ctx.closePath(); ctx.fill();
      } else {
        ctx.beginPath(); ctx.arc(0, 0, 6, 0, 2 * Math.PI);
        if (tr.digipeated) { ctx.fillStyle = "#fff"; ctx.fill(); ctx.stroke(); } else { ctx.fill(); ctx.strokeStyle = "#fff"; ctx.lineWidth = 1; ctx.stroke(); }
      }
      if (rot != null && (tr.speed_kmh ?? 0) > 2) {
        ctx.rotate(rot); ctx.strokeStyle = c; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(0, -7); ctx.lineTo(0, -16); ctx.stroke();
      }
    } else if (layer === "ism") {
      ctx.fillRect(-5, -5, 10, 10); ctx.strokeStyle = "#fff"; ctx.lineWidth = 1; ctx.strokeRect(-5, -5, 10, 10);
    } else {
      ctx.beginPath();
      for (let k = 0; k < 10; k++) { const r = k % 2 ? 3.5 : 8, a = k * Math.PI / 5 - Math.PI / 2; ctx.lineTo(r * Math.cos(a), r * Math.sin(a)); }
      ctx.closePath(); ctx.fill(); ctx.strokeStyle = "#fff"; ctx.lineWidth = 1; ctx.stroke();
    }
    ctx.restore();
  }

  function label(x, y, text, alpha = 1) {
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.font = "11px system-ui, sans-serif";
    ctx.lineWidth = 3; ctx.strokeStyle = sdrboxTheme.halo; ctx.fillStyle = sdrboxTheme.ink;
    ctx.strokeText(text, x + 9, y + 4); ctx.fillText(text, x + 9, y + 4);
    ctx.restore();
  }

  function drawNight() {
    // Subsolar point (low-precision solar position), then the terminator.
    const t = now() * 1000, d = t / 86400000 - 10957.5;
    const g = rad((357.529 + 0.98560028 * d) % 360), q = (280.459 + 0.98564736 * d) % 360;
    const L = rad(q + 1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g)), e = rad(23.439 - 0.00000036 * d);
    const dec = Math.asin(Math.sin(e) * Math.sin(L));
    const ra = Math.atan2(Math.cos(e) * Math.sin(L), Math.cos(L));
    const gmst = (18.697374558 + 24.06570982441908 * d) % 24;
    const sunLon = ((deg(ra) - gmst * 15) % 360 + 540) % 360 - 180;
    const pts = [];
    for (let lon = -180; lon <= 180; lon += 2) {
      const lat = deg(Math.atan(-Math.cos(rad(lon - sunLon)) / Math.tan(dec)));
      pts.push([lat, lon]);
    }
    const pole = dec > 0 ? -85 : 85; // the dark pole
    ctx.save();
    ctx.fillStyle = sdrboxTheme.dark ? "rgba(0,0,0,.45)" : "rgba(10,20,50,.28)";
    ctx.beginPath();
    for (const wrap of [-360, 0, 360]) {
      ctx.moveTo(sx(-180 + wrap), sy(pole));
      for (const [la, lo] of pts) ctx.lineTo(sx(lo + wrap), sy(la));
      ctx.lineTo(sx(180 + wrap), sy(pole));
      ctx.closePath();
    }
    ctx.fill();
    ctx.restore();
    const sunx = sx(sunLon), suny = sy(deg(dec));
    if (sunx > -20 && sunx < W + 20 && suny > -20 && suny < H + 20) {
      ctx.save(); ctx.fillStyle = "#fcc419"; ctx.beginPath(); ctx.arc(sunx, suny, 7, 0, 2 * Math.PI); ctx.fill(); ctx.restore();
    }
  }

  function drawGrid() {
    const z = view.z, step = z < 4.5 ? [20, 10, 1] : z < 9 ? [2, 1, 2] : [2 / 24, 1 / 24, 3];
    const tl = unproject(0, 0), br = unproject(W, H);
    ctx.save();
    ctx.strokeStyle = "rgba(200,40,40,.45)"; ctx.lineWidth = 1;
    ctx.fillStyle = sdrboxTheme.dark ? "rgba(255,150,150,.85)" : "rgba(160,20,20,.8)"; ctx.font = "11px ui-monospace, monospace";
    const lon0 = Math.floor((tl.lon + 180) / step[0]) * step[0] - 180, lat0 = Math.floor((br.lat + 90) / step[1]) * step[1] - 90;
    let n = 0;
    for (let lo = lon0; lo <= br.lon && n < 400; lo += step[0], n++) { ctx.beginPath(); ctx.moveTo(sx(lo), 0); ctx.lineTo(sx(lo), H); ctx.stroke(); }
    for (let la = lat0; la <= tl.lat && n < 800; la += step[1], n++) { ctx.beginPath(); ctx.moveTo(0, sy(la)); ctx.lineTo(W, sy(la)); ctx.stroke(); }
    const cells = ((br.lon - lon0) / step[0]) * ((tl.lat - lat0) / step[1]);
    if (cells < 400) {
      for (let lo = lon0; lo <= br.lon; lo += step[0]) for (let la = lat0; la <= tl.lat; la += step[1]) {
        const loc = locator(Math.min(89.99, la + step[1] / 2), Math.min(179.99, lo + step[0] / 2));
        ctx.fillText(loc.slice(0, step[2] === 1 ? 2 : step[2] === 2 ? 4 : 6), sx(lo) + 3, sy(la + step[1]) + 12);
      }
    }
    ctx.restore();
  }

  function drawRings() {
    if (!home) return;
    const {name, km: unit} = u.far;  // round numbers of what the reader uses
    const span = kmPerPx() * Math.min(W, H) / 2 / unit;
    const nice = [1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000];
    const step = nice.find((s) => span / s <= 5) || 5000;
    ctx.save();
    ctx.strokeStyle = sdrboxTheme.dark ? "rgba(230,233,239,.5)" : "rgba(52,58,64,.55)"; ctx.setLineDash([4, 4]); ctx.lineWidth = 1;
    ctx.fillStyle = sdrboxTheme.dark ? sdrboxTheme.ink : "rgba(52,58,64,.9)"; ctx.font = "11px system-ui, sans-serif";
    for (let k = 1; k <= 6; k++) {
      const km = k * step * unit;
      if (km > 15000) break;
      pathLatLon(circle(home[0], home[1], km), true); ctx.stroke();
      const [la, lo] = dest(home[0], home[1], km, 45);
      ctx.fillText(`${k * step} ${name}`, sx(lo) + 2, sy(la) - 2);
    }
    ctx.restore();
  }

  function drawSurvey() {
    if (!survey || !on.survey) return;
    ctx.save();
    const comp = survey.composite;
    if (comp?.sectors && home) {
      for (const s of comp.sectors) {
        const km = s.range_km || 0;
        if (!km) continue;
        ctx.fillStyle = (survey.status_colours || {})[s.status] || "#9e9e9e";
        ctx.globalAlpha = 0.18;
        const pts = [[home[0], home[1]]];
        for (let b = s.from_deg; b <= s.to_deg; b += 2) pts.push(dest(home[0], home[1], km, b));
        pathLatLon(pts, true); ctx.fill();
      }
    }
    ctx.globalAlpha = 0.9; ctx.lineWidth = 2;
    for (const r of survey.receivers || []) {
      if (!r.polygon?.length) continue;
      ctx.strokeStyle = r.colour || LAYERS.survey.colour;
      pathLatLon(r.polygon, true); ctx.stroke();
    }
    ctx.restore();
  }

  function drawAdsbRange() {
    if (!adsbcmp || !on.adsbrange || !home) return;
    const step = adsbcmp.sector_deg || 15;
    const palette = ["#1864ab", "#e67700", "#2b8a3e", "#c92a2a", "#5f3dc4", "#0b7285"];
    ctx.save(); ctx.lineWidth = 2; ctx.setLineDash([6, 3]);
    adsbcmp.receivers.forEach((r, i) => {
      if (!r.sectors_km?.some((v) => v > 0)) return;
      const pts = [];
      r.sectors_km.forEach((km, s) => { pts.push(dest(home[0], home[1], km || 0, s * step)); pts.push(dest(home[0], home[1], km || 0, (s + 1) * step)); });
      ctx.strokeStyle = sdrboxTheme.line(palette[i % palette.length]);
      pathLatLon(pts, true); ctx.stroke();
      const far = pts.reduce((a, p) => (distKm(home, p) > distKm(home, a) ? p : a), pts[0]);
      label(sx(far[1]), sy(far[0]), `${r.name} ${u.dist(r.max_km)}`);
    });
    ctx.restore();
  }

  // Share of the aircraft in sight that are heard, from none to all.
  const SHARES = [[0.1, "#a50026", "under 10 %"], [0.3, "#f46d43", "10 to 30 %"], [0.6, "#fdae61", "30 to 60 %"], [0.85, "#a6d96a", "60 to 85 %"], [1.01, "#1a9850", "more"]];
  const shareColour = (v) => SHARES.find(([top]) => v < top)[1];
  function drawOnline() {
    const centre = home;
    if (!on.online || !centre || !online?.report) return;
    ctx.save();
    for (const c of online.report.cells) {
      const [from, to] = c.bearing, [near, far] = c.km, pts = [];
      for (let b = from; b <= to; b += 2) pts.push(dest(centre[0], centre[1], far, b));
      if (near) for (let b = to; b >= from; b -= 2) pts.push(dest(centre[0], centre[1], near, b)); else pts.push(centre);
      ctx.fillStyle = c.share === null ? "#868e96" : shareColour(c.share);
      ctx.globalAlpha = c.share === null ? 0.07 : 0.22;
      pathLatLon(pts, true); ctx.fill();
    }
    ctx.globalAlpha = 0.9; ctx.lineWidth = 1.5; ctx.strokeStyle = LAYERS.online.colour;
    if (online.running) for (const p of online.report.now) {
      const x = sx(p.lon), y = sy(p.lat);
      if (p.heard || x < -20 || y < -20 || x > W + 20 || y > H + 20) continue;
      ctx.beginPath(); ctx.arc(x, y, 6, 0, 2 * Math.PI); ctx.moveTo(x - 3, y - 3); ctx.lineTo(x + 3, y + 3); ctx.moveTo(x + 3, y - 3); ctx.lineTo(x - 3, y + 3); ctx.stroke();
      hits.push([x, y, {kind: "missed", p}]);
    }
    ctx.restore();
  }

  const LIMIT_INK = "#7a5195";
  function drawHeard() {
    if (!heard || !on.reception) return;
    const size = Math.max(1.5, Math.min(4, view.z / 3));
    ctx.save();
    for (const p of heard.rows) {
      const x = sx(p.lon), y = sy(p.lat);
      if (x < -5 || y < -5 || x > W + 5 || y > H + 5) continue;
      ctx.globalAlpha = p.path === "direct" ? 0.5 : 0.85;
      ctx.fillStyle = PATHS[p.path][1];
      ctx.beginPath(); ctx.arc(x, y, size, 0, 2 * Math.PI); ctx.fill();
      hits.push([x, y, {kind: "heard", p}]);
    }
    if (heard.polygon?.length) {
      ctx.globalAlpha = 0.9; ctx.lineWidth = 1.5; ctx.strokeStyle = LAYERS.reception.colour; ctx.setLineDash([2, 3]);
      pathLatLon(heard.polygon, true); ctx.stroke();
    }
    // How far the terrain lets aircraft at a height be seen from the antenna.
    ctx.globalAlpha = 0.85; ctx.strokeStyle = sdrboxTheme.line(LIMIT_INK); ctx.setLineDash([]); ctx.lineWidth = 1.2;
    heard.limits.forEach(({alt_m, polygon}, i) => {
      pathLatLon(polygon, true); ctx.stroke();
      // Its height where the line is in view, each to its own side.
      const n = polygon.length, first = Math.round(n * (0.56 + 0.06 * i));
      for (let k = 0; k < n; k++) {
        const [lat, lon] = polygon[(first + k) % n], x = sx(lon), y = sy(lat);
        if (x > 20 && x < W - 110 && y > 20 && y < H - 20) { label(x, y, u.tall(alt_m, whole)); break; }
      }
    });
    ctx.restore();
  }

  function drawSats() {
    if (!sats || !on.sats) return;
    const t = now();
    for (const s of sats.satellites || []) {
      if (!s.track) continue;
      // Where it is at time t (the track is every 2 minutes).
      let p = null;
      for (let i = 1; i < s.track.length; i++) {
        const [t0, a0, o0] = s.track[i - 1], [t1, a1, o1] = s.track[i];
        if (t >= t0 && t <= t1 && Math.abs(o1 - o0) < 180) { const u = (t - t0) / (t1 - t0); p = [a0 + (a1 - a0) * u, o0 + (o1 - o0) * u]; break; }
      }
      if (!p) p = [s.lat, s.lon];
      ctx.save();
      ctx.strokeStyle = LAYERS.sats.colour; ctx.globalAlpha = 0.6; ctx.lineWidth = 1.5; ctx.setLineDash([2, 4]);
      pathLatLon(s.track.map(([, a, o]) => [a, o]), false); ctx.stroke();
      ctx.setLineDash([]); ctx.globalAlpha = 0.12; ctx.fillStyle = LAYERS.sats.colour;
      pathLatLon(circle(p[0], p[1], s.footprint_km, 72), true); ctx.fill();
      ctx.globalAlpha = 0.5; ctx.stroke();
      ctx.restore();
      const x = sx(p[1]), y = sy(p[0]);
      ctx.save(); ctx.fillStyle = LAYERS.sats.colour; ctx.fillRect(x - 6, y - 2, 12, 4); ctx.fillRect(x - 2, y - 5, 4, 10); ctx.restore();
      label(x, y, s.name);
      hits.push([x, y, {kind: "sat", s, p}]);
    }
  }

  function drawSquares(layer) {
    if (!on[layer]) return;
    for (const sq of squares(layer)) {
      const s = sq.s, colour = snrColour(sq.snr);
      const x0 = sx(s.lon - s.width_deg / 2), x1 = sx(s.lon + s.width_deg / 2);
      const y0 = sy(s.lat + s.height_deg / 2), y1 = sy(s.lat - s.height_deg / 2);
      ctx.save();
      ctx.fillStyle = colour; ctx.globalAlpha = 0.35;
      ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
      if (home && view.z < 7) { // paths only when the map is wide enough to matter
        ctx.globalAlpha = 0.25; ctx.strokeStyle = colour; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(sx(home[1]), sy(home[0])); ctx.lineTo(sx(s.lon), sy(s.lat)); ctx.stroke();
      }
      ctx.restore();
      hits.push([sx(s.lon), sy(s.lat), {kind: "square", sq}]);
    }
  }

  function drawTracks(list) {
    const t = now(), length = +$("trail").value;
    for (const it of list) {
      const trail = fullPath && it.tr.id === selected ? 0 : length;
      if (trail < 0) continue;
      const pts = it.tr.points.slice(0, it.i + 1).filter((p) => !trail || p[0] >= t - trail);
      if (pts.length < 2) continue;
      ctx.save();
      ctx.strokeStyle = it.layer === "adsb" ? altColour(it.tr.alt_m) : LAYERS[it.layer].colour;
      ctx.globalAlpha = it.tr.id === selected ? 0.95 : 0.5; ctx.lineWidth = it.tr.id === selected ? 3 : 1.5;
      pathLatLon(pts.map((p) => [p[1], p[2]]), false); ctx.stroke();
      ctx.restore();
    }
  }

  // Where a weather balloon will come down (landing.py): the way, a cross and how sure it is.
  // It starts from the newest point, so it has no place in a replay.
  const landingOf = (it) => replay == null && it.tr.landing;
  const clock = (t) => new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  function drawLandings(list) {
    for (const it of list) {
      const l = landingOf(it);
      if (!l) continue;
      const x = sx(l.lon), y = sy(l.lat);
      ctx.save();
      ctx.strokeStyle = ctx.fillStyle = LAYERS[it.layer].colour; ctx.lineWidth = 2;
      ctx.setLineDash([6, 4]); pathLatLon(l.path, false); ctx.stroke();
      ctx.setLineDash([]); pathLatLon(circle(l.lat, l.lon, l.radius_km, 60), true); ctx.lineWidth = 1; ctx.stroke();
      ctx.globalAlpha = 0.12; ctx.fill(); ctx.globalAlpha = 1; ctx.lineWidth = 2.5;
      ctx.beginPath(); ctx.moveTo(x - 6, y - 6); ctx.lineTo(x + 6, y + 6); ctx.moveTo(x + 6, y - 6); ctx.lineTo(x - 6, y + 6); ctx.stroke();
      ctx.restore();
      if (over.labels) label(x, y, `lands about ${clock(l.time)}`);
    }
  }

  // Bearings of a fox hunt: a line from each place, as wide as it is unsure, and
  // where they cross with the area the fox is in 95 % of the time.
  function drawFox() {
    if (!fox || !layerOn("fox")) return;
    const e = fox.estimate?.ok ? fox.estimate : null, odd = new Set(e?.doubtful || []);
    ctx.save();
    ctx.strokeStyle = ctx.fillStyle = LAYERS.fox.colour;
    for (const b of fox.bearings) {
      // Past the crossing, or 20 km into the unknown.
      const km = e ? Math.max(0.2, 1.3 * distKm([b.lat, b.lon], [e.lat, e.lon])) : 20, off = b.accuracy ?? fox.hand_deg;
      const tip = (d) => dest(b.lat, b.lon, km, b.bearing + d);
      if (!odd.has(b.index)) { ctx.globalAlpha = 0.1; pathLatLon([[b.lat, b.lon], tip(-off), tip(-off / 2), tip(0), tip(off / 2), tip(off)], true); ctx.fill(); }
      ctx.setLineDash(odd.has(b.index) ? [3, 6] : []);  // it does not fit the others
      ctx.globalAlpha = 0.9; ctx.lineWidth = 1.6; pathLatLon([[b.lat, b.lon], tip(0)], false); ctx.stroke();
      ctx.setLineDash([]);
      const x = sx(b.lon), y = sy(b.lat);
      ctx.beginPath(); ctx.arc(x, y, 4.5, 0, 2 * Math.PI); ctx.fill();
      hits.push([x, y, {kind: "fox", b}]);
    }
    if (e) {
      const x = sx(e.lon), y = sy(e.lat);
      if (e.ellipse) {
        const {a_m, b_m, bearing: along} = e.ellipse, edge = [];
        for (let i = 0; i <= 72; i++) {
          const t = rad(i * 5), n = a_m * Math.cos(t), w = b_m * Math.sin(t);
          edge.push(dest(e.lat, e.lon, Math.hypot(n, w) / 1000, along + deg(Math.atan2(w, n))));
        }
        ctx.globalAlpha = 0.16; pathLatLon(edge, true); ctx.fill();
        ctx.globalAlpha = 0.9; ctx.lineWidth = 1.5; ctx.stroke();
      }
      ctx.globalAlpha = 1; ctx.lineWidth = 3;
      ctx.beginPath(); ctx.moveTo(x - 7, y - 7); ctx.lineTo(x + 7, y + 7); ctx.moveTo(x + 7, y - 7); ctx.lineTo(x - 7, y + 7); ctx.stroke();
      if (over.labels) label(x + 4, y, `${fox.hunt}?`);
      hits.push([x, y, {kind: "fox", e}]);
      if (e.next) {
        const nx = sx(e.next.lon), ny = sy(e.next.lat);
        ctx.lineWidth = 2; ctx.setLineDash([4, 3]);
        ctx.beginPath(); ctx.arc(nx, ny, 8, 0, 2 * Math.PI); ctx.stroke(); ctx.setLineDash([]);
        if (over.labels) label(nx + 6, ny, "next bearing");
        hits.push([nx, ny, {kind: "fox", next: e.next}]);
      }
    }
    ctx.restore();
  }
  function fitFox() {
    const pts = fox.bearings.map((b) => [b.lat, b.lon]);
    if (fox.estimate?.ok) pts.push([fox.estimate.lat, fox.estimate.lon]);
    if (fox.estimate?.next) pts.push([fox.estimate.next.lat, fox.estimate.next.lon]);
    fitTo(pts);
  }

  // Fixed DMR/TETRA stations the registers place, coloured by how well the box hears
  // each: full when heard now, pale when only earlier. Unplaced heard channels are listed in the side key, never drawn here.
  function drawDigital() {
    if (!digital || !on.digital) return;
    ctx.save();
    for (const s of digital.placed || []) {
      const x = sx(s.lon), y = sy(s.lat);
      if (x < -8 || y < -8 || x > W + 8 || y > H + 8) continue;
      const st = s.reception.state;
      const col = st.startsWith("heard") ? LAYERS.digital.colour : "#868e96";
      ctx.globalAlpha = st === "heard" ? 0.95 : st === "not listened" ? 0.5 : 0.8;
      ctx.strokeStyle = col; ctx.fillStyle = col; ctx.lineWidth = 2; ctx.setLineDash([]);
      ctx.beginPath(); ctx.arc(x, y, 5, 0, 2 * Math.PI);
      if (st === "heard") { ctx.fill(); ctx.strokeStyle = "#fff"; ctx.lineWidth = 1; ctx.stroke(); }
      else if (st === "heard earlier") { ctx.stroke(); ctx.globalAlpha = 0.3; ctx.fill(); ctx.globalAlpha = 0.8; }
      else { if (st === "not listened") ctx.setLineDash([2, 2]); ctx.stroke(); ctx.setLineDash([]); }
      // A short mast so a fixed station reads apart from a vehicle or an aircraft.
      ctx.strokeStyle = col; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(x, y - 5); ctx.lineTo(x, y - 11); ctx.stroke();
      hits.push([x, y, {kind: "digital", s}]);
      if (over.labels && s.name) label(x + 7, y, s.name, ctx.globalAlpha);
    }
    ctx.restore();
  }

  function drawNodes() {
    if (!on.nodes) return;
    const list = nodes.length ? nodes : home ? [{name: "this box", kind: "box", lat: home[0], lon: home[1]}] : [];
    for (const n of list) {
      const x = sx(n.lon), y = sy(n.lat);
      ctx.save();
      ctx.fillStyle = n.kind === "box" ? "#212529" : "#495057"; ctx.strokeStyle = "#fff"; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(x, y - 10); ctx.lineTo(x + 8, y + 6); ctx.lineTo(x - 8, y + 6); ctx.closePath(); ctx.fill(); ctx.stroke();
      ctx.restore();
      label(x + 2, y, n.name);
      hits.push([x, y, {kind: "node", n}]);
    }
  }

  function draw() {
    const list = items().filter((it) => layerOn(it.layer));
    if (follow && selected) {
      // Tiles, coverage and markers must all use the same centre this frame.
      const f = list.find((it) => it.tr.id === selected);
      if (f) { view.lat = f.p[1]; view.lon = f.p[2]; }
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    hits.length = 0;
    const note = drawTiles();
    $("mapnote").hidden = !note; $("mapnote").textContent = note;
    if (over.night) drawNight();
    if (over.grid) drawGrid();
    if (over.rings) drawRings();
    drawSurvey();
    drawAdsbRange();
    drawOnline();
    drawHeard();
    drawDigital();
    drawSats();
    for (const layer of SQUARES) drawSquares(layer);
    drawTracks(list);
    drawLandings(list);
    drawFox();
    const span = +(traffic?.window || 3600);
    for (const it of list.sort((a, b) => b.age - a.age)) {
      const x = sx(it.p[2]), y = sy(it.p[1]);
      if (x < -30 || y < -30 || x > W + 30 || y > H + 30) continue;
      const alpha = Math.max(0.35, 1 - it.age / Math.max(span, LAYERS[it.layer].stale || 600));
      marker(it.layer, x, y, it.tr, alpha);
      if (over.labels) label(x, y, it.tr.layer === "adsb" ? (it.tr.label || it.tr.ident) : it.tr.ident, alpha);
      if (it.tr.id === selected) { ctx.save(); ctx.strokeStyle = "#fa5252"; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(x, y, 13, 0, 2 * Math.PI); ctx.stroke(); ctx.restore(); }
      hits.push([x, y, {kind: "track", it}]);
    }
    drawNodes();
    $("attrib").innerHTML = $("basemap").value !== "off" && basemap?.enabled ? (basemap.attribution || "") : "";
    readView();
    // Avoid writing history on every frame while dragging or replaying.
    if ((!hashed || moved) && !saveView && location.hash !== bookmark()) {
      saveView = setTimeout(() => {
        saveView = null;
        history.replaceState(null, "", bookmark());
      }, 400);
    }
  }
  let moved = false, saveView = null;
  const bookmark = () => `#${view.lat.toFixed(4)},${view.lon.toFixed(4)},${view.z.toFixed(2)}`;

  // ---- sidebar ----
  function counts() {
    const c = {};
    for (const it of items()) c[it.layer] = (c[it.layer] || 0) + 1;
    for (const layer of SQUARES) c[layer] = spots(layer).length;
    c.sats = (sats?.satellites || []).filter((s) => s.track).length;
    c.nodes = nodes.length || (home ? 1 : 0);
    if (heard && on.reception) c.reception = heard.rows.length;
    if (online?.running && on.online) c.online = (online.report?.now || []).filter((p) => !p.heard).length;
    if (fox) c.fox = fox.bearings.length;
    if (digital && on.digital) c.digital = digital.counts.placed;
    return c;
  }
  function digitalKey() {
    if (!digital) return '<div class="muted small" id="digital-key">loading…</div>';
    const teal = LAYERS.digital.colour;
    const states = [["heard", teal, "heard now"], ["heard earlier", teal + "66", "heard earlier"], ["not heard", "#868e96", "not heard"], ["not listened", "#adb5bd", "not listened"]];
    const seen = new Set((digital.placed || []).map((s) => s.reception.state));
    const sw = states.filter(([k]) => seen.has(k)).map(([, c, name]) =>
      `<span style="white-space:nowrap"><span class="dot" style="background:${c}"></span>${name}</span>`).join(" ");
    const since = Date.now() / 1000;
    const channel = (x) => `${x.system.toUpperCase()} ${(x.hz / 1e6).toFixed(4)}${x.reception.state === "heard" ? "" : ` (${ago(since - x.reception.last)})`}`;
    const span = $("window").selectedOptions[0].text;
    const idle = digital.running === false ? `<br>No network watch is running, so this is what was heard before. Start it on the <a href="/decode">Decoders page</a>.` : "";
    const un = digital.unplaced || [];
    const unplaced = un.length
      ? `<br><b>place unknown</b> (heard, but no register has it): ${un.slice(0, 8).map(channel).join(", ")}${un.length > 8 ? ` and ${un.length - 8} more` : ""}`
      : "";
    return `<div class="muted small" id="digital-key">${sw || "no register stations near the box"}${sw || un.length ? `, ${span}` : ""}${idle}${unplaced}<br>Places from public repeater registers; 380–400 MHz left out.</div>`;
  }
  function foxKey() {
    const e = fox.estimate, names = fox.hunts.length > 1
      ? `<select data-hunt aria-label="Fox hunt">${fox.hunts.map((n) => `<option ${n === fox.hunt ? "selected" : ""}>${esc(n)}</option>`).join("")}</select>` : `Hunt “${esc(fox.hunt)}”`;
    const found = !e ? "one bearing so far" : !e.ok ? esc(e.why) : e.ellipse ? `crossing within ${u.near(e.ellipse.a_m)} by ${u.near(e.ellipse.b_m)}` : "crossing";
    return `<div class="muted small" id="fox-key">${names} · ${found} · <a href="/point?hunt=${encodeURIComponent(fox.hunt)}">point at it</a></div>`;
  }
  function onlineKey() {
    if (!online) return '<div class="muted small" id="online-key">loading…</div>';
    const r = online.report, pct = (v) => (v == null ? "too few to say" : `${Math.round(100 * v)} %`);
    const noLocal = r?.skipped_local && r.skipped_local === r.answers;
    const clock = (t) => new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    const before = online.earlier.filter((e) => online.running || e.from !== Math.round(online.from)).at(-1);
    const source = `<a href="${esc(online.service.url)}" target="_blank" rel="noopener">${esc(online.service.name)}</a>`;
    const buttons = online.running ? `<button data-online="stop">Stop</button> until ${clock(online.until)}`
      : online.place ? `<button data-online="10">Compare 10 min</button> <button data-online="60">1 hour</button>`
        : `Set the antenna’s position on the <a href="/spectrum#p-rf-map">RF map</a> first.`;
    return `<div class="muted small" id="online-key">${buttons}
      ${online.problem ? `<br><span class="err">${esc(online.problem)}</span>` : ""}
      ${(r?.local_notes || []).map((note) => `<br>${esc(note)}`).join("")}
      ${noLocal ? `<br>${r.advice.map(esc).join("<br>")}` : r && !r.aircraft.all ? "<br>An aircraft counts once it was there for half a minute." : r ? `<br><b>${r.aircraft.heard} of ${r.aircraft.all}</b> aircraft in sight heard, ${pct(r.total.share)} of the time${r.furthest_km ? `, furthest ${u.dist(r.furthest_km)}` : ""}<br>${r.advice.map(esc).join("<br>")}
        <br>${SHARES.map(([, c, name]) => `<span style="white-space:nowrap"><span class="dot" style="background:${c}"></span>${name}</span>`).join(" ")}` : ""}
      ${before ? `<br>Before, ${new Date(before.from * 1000).toLocaleDateString()} ${clock(before.from)}: ${before.aircraft.heard} of ${before.aircraft.all}, ${pct(before.total.share)}` : ""}
      <br>${online.running || r ? "Online data" : "Asks an online service for the aircraft around this place, given to 0.1°. Online data"}: ${source}</div>${meterKey()}`;
  }
  // The meter reads senders that stand still, so it moves with the antenna only.
  function meterKey() {
    if (!meter) return '<div class="muted small" id="meter-key"><button data-meter="on">Antenna meter</button> for turning and moving it</div>';
    const s = meter.senders, heard = s.filter((x) => x.level != null), best = heard[0], dB = (v, n = 1) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(n)}`;
    const big = !s.length ? "–" : !best ? "silent" : meter.change != null ? `${dB(meter.change)} dB` : `${dB(best.level)} dBFS`;
    const said = !s.length ? `Waiting for a ground station, a vehicle or a parked aircraft. It takes ${meter.needs_s} s to recognise one, and not every place hears one.`
      : !best ? `Nothing for ${Math.min(...s.map((x) => x.silent_s))} s. It was heard before, so the antenna is worse here.`
        : `${heard.length > 1 ? `${heard.length} senders that stand still, the strongest` : "A sender that stands still"}: ${dB(best.level)} dBFS, ${best.a_minute} messages a minute. ${meter.change != null ? "Compared with zero" : "Set to zero, then move the antenna"}; wait 10 s at each place and leave the gain as it is.`;
    return `<div class="muted small" id="meter-key"><b style="font-size:1.8em;color:var(--text)" role="status">${big}</b><br>${said}
      <br><button data-meter="zero" ${best ? "" : "disabled"}>Set to zero</button> <button data-meter="off">Close</button></div>`;
  }
  async function setMeter(what) {
    if (what === "off") meter = null;
    else if (what === "zero") {
      const r = await api("/api/adsb/meter/zero", {method: "POST"});
      if (r.ok) meter = await r.json();
    } else meter = await optional("/api/adsb/meter");
    renderSide();
  }
  async function setOnline(what) {
    const r = await api(what === "stop" ? "/api/adsb/online/stop" : "/api/adsb/online", {method: "POST", json: what === "stop" ? undefined : {minutes: +what}});
    const got = await r.json().catch(() => null);
    if (r.ok) online = got; else if (online) online.problem = got?.detail || "That did not work.";
    renderSide(); queue();
  }
  function heardKey() {
    const used = new Set((heard?.rows || []).map((p) => p.path));
    return `<div class="muted small" id="heard-key">${Object.entries(PATHS).filter(([k]) => used.has(k)).map(([, [name, c]]) => `<span style="white-space:nowrap"><span class="dot" style="background:${c}"></span>${name}</span>`).join(" ") || (heard ? "nothing yet with the antenna as it is now" : "loading…")}
      ${heard?.limits.length ? `<br><span style="display:inline-block;width:14px;height:2px;vertical-align:middle;margin-right:4px;background:${sdrboxTheme.line(LIMIT_INK)}"></span>an aircraft at that height is behind the ${heard.terrain ? "terrain" : "horizon"} beyond this line<br>` : "· "}<a href="/spectrum#p-3d-reception-map">open in 3D</a></div>`;
  }
  function renderSide() {
    const c = counts();
    sdrboxPatch($("layers"), Object.entries(LAYERS).filter(([k, l]) => !l.optional || avail[k]).map(([k, l]) =>
      `<label class="lyr"><input type="checkbox" data-layer="${k}" ${layerOn(k) ? "checked" : ""}><span class="sw" style="background:${l.colour}"></span>${esc(l.label)}<span class="n">${c[k] ?? ""}</span></label>${k === "reception" && on[k] ? heardKey() : k === "fox" && layerOn(k) ? foxKey() : k === "online" && on[k] ? onlineKey() : k === "digital" && on[k] ? digitalKey() : ""}`).join(""));
    sdrboxPatch($("overlays"), Object.entries(OVERLAYS).filter(([k]) => k !== "boxes" || traffic?.extras?.fleet).map(([k, l]) =>
      `<label class="lyr"><input type="checkbox" data-overlay="${k}" ${over[k] ? "checked" : ""}>${esc(l)}</label>`).join(""));
    const total = Object.entries(c).filter(([k]) => !["nodes", "sats", "reception", "fox", "online", "digital"].includes(k)).reduce((a, [, v]) => a + v, 0);
    $("summary").textContent = traffic ? `${total} positioned in the ${$("window").selectedOptions[0].text}` : "loading…";
    renderList();
    renderDetail();
  }
  function ago(s) {
    s = Math.max(0, Math.round(s));
    return s < 90 ? `${s} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`;
  }
  function renderList() {
    const list = items().filter((it) => layerOn(it.layer)).sort((a, b) => a.age - b.age);
    $("list-n").textContent = list.length ? `(${list.length})` : "";
    const body = $("list-body");
    if (!list.length) {
      body.innerHTML = `<tr><td class="empty">${traffic ? "Nothing with a position in this window." : "Loading…"}</td></tr>`;
      return;
    }
    // Traffic and overlays refresh independently. Keep the row for each
    // sender, even when a newer report changes its position in the list.
    const rows = new Map([...body.rows].map((row) => [row.dataset.id, row]));
    const focused = document.activeElement;
    let next = body.firstElementChild;
    for (const it of list.slice(0, 300)) {
      const tr = it.tr, name = tr.layer === "adsb" && tr.label ? `${esc(tr.label)} <span class="muted">${esc(tr.ident)}</span>` : esc(tr.ident);
      const far = (Number.isFinite(tr.km) ? ` · ${u.dist(tr.km)}` : "") + (tr.boxes ? ` · ${esc(tr.boxes.join(", "))}` : "");
      const id = String(tr.id);
      const row = rows.get(id) || document.createElement("tr");
      rows.delete(id);
      row.dataset.id = id;
      row.tabIndex = 0;
      row.setAttribute("role", "button");
      row.classList.toggle("sel", tr.id === selected);
      sdrboxPatch(row, `<td><span class="dot" style="background:${LAYERS[it.layer].colour}"></span>${name}<div class="muted small">${ago(it.age)}${far}</div></td>`);
      if (row === next) next = row.nextElementSibling;
      else body.insertBefore(row, next);
    }
    while (next) {
      const stale = next;
      next = next.nextElementSibling;
      stale.remove();
    }
    // Moving a focused element with insertBefore can blur it.
    if (focused?.parentNode === body && document.activeElement !== focused) {
      focused.focus({preventScroll: true});
    }
  }
  const speed = (tr) => u.speed(tr.speed_kmh, tr.layer === "adsb" || tr.layer === "ais");
  function field(k, v) { return v == null || v === "" ? "" : `<dt>${esc(k)}</dt><dd>${v}</dd>`; }
  function renderDetail() {
    const box = $("detail");
    const it = selected && items().find((x) => x.tr.id === selected);
    const note = $("focus-note");
    let message = "";
    if (invalidFocus) message = "Invalid sender link. Select a sender under Heard.";
    else if (selected && !traffic && $("map-live").classList.contains("bad")) message = "Waiting for traffic data to locate the sender.";
    else if (selected && traffic && !it) {
      message = $("filter").value.trim() ? `Clear the filter to look for ${selected}.`
        : replay != null ? `No position for ${selected} at this replay time.`
        : traffic.area ? `${selected} is not in the part in view, and more is not read in a busy time window.`
        : `No position for ${selected} in the ${$("window").selectedOptions[0].text}. Try another time window.`;
    } else if (it && !layerOn(it.layer)) message = `Enable ${LAYERS[it.layer].label} to see ${it.tr.ident}.`;
    if (note.textContent !== message) note.textContent = message;
    note.hidden = !message;
    if (!it || message) { box.hidden = true; return; }
    const tr = it.tr, p = it.p;
    const report = it.i === tr.points.length - 1 && tr.adsc;
    const bound = report?.below_nm;
    const from = home ? `${u.dist(distKm(home, [p[1], p[2]]), 1)}, ${Math.round(bearing(home, [p[1], p[2]]))}°` : null;
    box.hidden = false;
    box.innerHTML = `<b>${esc(tr.ident)}</b> <span class="muted small">${esc(LAYERS[tr.layer].label)}</span>
      <dl>${field("Name / text", esc(tr.label))}${field("Reported by", esc(tr.sender))}
      ${field("Last position", ago(it.age) + (it.age > LAYERS[it.layer].stale ? ' <strong class="warn-text">stale</strong>' : ""))}${field("Position", `${p[1].toFixed(5)}, ${p[2].toFixed(5)} (${locator(p[1], p[2])})`)}
      ${field("From the box", from)}${field("Altitude", p[3] != null ? u.tall(p[3]) : tr.ground ? "on the ground" : null)}
      ${field("Source", report ? "ADS-C aircraft report · may be relayed" : null)}
      ${field("Reported accuracy", Number.isFinite(bound) && bound > 0 ? `&lt; ${bound} NM` : null)}
      ${landingOf(it) ? field("Expected landing", `${tr.landing.lat.toFixed(4)}, ${tr.landing.lon.toFixed(4)}, within ${u.dist(tr.landing.radius_km)}, about ${clock(tr.landing.time)}${Number.isFinite(tr.landing.km) ? `<br>${u.dist(tr.landing.km)}, ${tr.landing.bearing}° from the box` : ""}${tr.landing.burst_m ? `<br>if it bursts at ${u.miles ? u.tall(tr.landing.burst_m, (ft) => whole(ft / 1000) + ",000") : `${Math.round(tr.landing.burst_m / 1000)} km`}` : ""}`) : ""}
      ${field("Speed", tr.speed_kmh != null ? speed(tr) : null)}${field("Course", Number.isFinite(tr.course) ? `${tr.course}°` : null)}
      ${field("Heard", tr.layer === "aprs" ? (tr.digipeated ? "through a digipeater" : "direct") : null)}
      ${field("Squawk", esc(tr.squawk))}${field("Ship type", esc(tr.shiptype_text))}${field("Destination", esc(tr.destination))}
      ${field("APRS symbol", esc(tr.symbol))}${field("Decodes", esc(tr.count))}${field("Receivers", esc(tr.stations.join(", ")))}</dl>
      ${it.i ? `<label class="small"><input type="checkbox" id="d-path" ${fullPath ? "checked" : ""}> Show full path (${it.i + 1} positions)</label>` : '<span class="muted small">One position so far. No path yet.</span>'}
      <div class="row"><button id="d-center">Center</button><label class="small"><input type="checkbox" id="d-follow" ${follow ? "checked" : ""}> follow</label><button id="d-close">Close</button></div>
      <a class="small" href="/decode?near=${encodeURIComponent(`${p[1].toFixed(4)}, ${p[2].toFixed(4)}`)}&km=5#p-message-log">Messages from around here</a>`;
    $("d-center").onclick = () => { view.lat = p[1]; view.lon = p[2]; view.z = Math.max(view.z, 11); moved = true; queue(); };
    $("d-follow").onchange = (e) => { follow = e.target.checked; queue(); };
    if ($("d-path")) $("d-path").onchange = (e) => { fullPath = e.target.checked; queue(); };
    $("d-close").onclick = () => { select(null); renderSide(); queue(); };
  }

  function updateQuery() {
    history.replaceState(null, "", location.pathname + (params.size ? "?" + params : "") + location.hash);
  }

  function select(id) {
    selected = id;
    focusPending = invalidFocus = false;
    fullPath = true;
    if (!selected) follow = false;
    if (params.has("focus")) {
      params.delete("focus");
      params.delete("window");
      updateQuery();
    }
  }

  $("layers").addEventListener("change", (e) => {
    if ("hunt" in e.target.dataset) { hunt = e.target.value; e.target.blur(); loadExtras().then(() => { if (fox) fitFox(); }); return; }
    const k = e.target.dataset.layer;
    if (!k) return;
    if (k === revealed) revealed = null;
    on[k] = e.target.checked;
    save();
    if ((k === "sats" && on.sats && !sats) || (k === "reception" && on.reception && !heard) || (k === "online" && on.online)) loadExtras();
    if (k === "digital" && on.digital && digital?.window !== $("window").value) loadDigital();
    renderSide(); queue();
  });
  $("layers").addEventListener("click", (e) => { const b = e.target.closest("[data-online]"); if (b) { b.disabled = true; setOnline(b.dataset.online).catch(() => { b.disabled = false; }); } });
  $("layers").addEventListener("click", (e) => { const b = e.target.closest("[data-meter]"); if (b) setMeter(b.dataset.meter).catch(() => {}); });
  $("overlays").addEventListener("change", (e) => { const k = e.target.dataset.overlay; if (k) { over[k] = e.target.checked; save(); if (k === "boxes") loadTraffic(); queue(); } });
  $("list-body").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-id]");
    if (!tr) return;
    select(tr.dataset.id);
    const it = items().find((x) => x.tr.id === selected);
    if (it) { view.lat = it.p[1]; view.lon = it.p[2]; moved = true; }
    renderSide(); queue();
  });
  $("list-body").addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches("tr[data-id]")) {
      e.preventDefault(); e.target.click();
    }
  });
  $("filter").addEventListener("input", () => { renderSide(); queue(); });
  $("window").addEventListener("change", () => {
    savedWindow = $("window").value;
    if (selected && params.has("focus")) { params.set("window", savedWindow); updateQuery(); }
    save(); replay = null; syncTime(); loadTraffic();
    loadDigital();
  });
  $("trail").addEventListener("change", () => { save(); queue(); });
  $("basemap").addEventListener("change", () => { save(); queue(); });
  $("opacity").addEventListener("input", () => { save(); queue(); });

  // ---- time slider and replay ----
  function syncTime() {
    const live = replay == null;
    $("live").hidden = live;
    if (live) { $("time").value = 1000; $("time-label").textContent = "live"; return; }
    $("time-label").textContent = new Date(replay * 1000).toLocaleString();
    setLive("replaying the past", "");
  }
  $("time").addEventListener("input", () => {
    if (!traffic) return;
    const v = +$("time").value;
    replay = v >= 1000 ? null : traffic.since + (traffic.until - traffic.since) * v / 1000;
    syncTime(); renderSide(); queue();
  });
  $("live").onclick = () => { replay = null; playing = false; $("play").textContent = "▶"; syncTime(); loadTraffic(); };
  $("play").onclick = () => {
    if (!traffic) return;
    playing = !playing;
    $("play").textContent = playing ? "❚❚" : "▶";
    if (!playing) return;
    if (replay == null || replay >= traffic.until - 1) replay = traffic.since;
    let last = performance.now();
    const span = traffic.until - traffic.since;
    const step = (ts) => {
      if (!playing) return;
      replay += span * (ts - last) / 30000; // the whole window in 30 s
      last = ts;
      if (replay >= traffic.until) { replay = null; playing = false; $("play").textContent = "▶"; }
      $("time").value = replay == null ? 1000 : Math.round((replay - traffic.since) / span * 1000);
      syncTime(); renderSide(); draw();
      if (playing) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  };

  // ---- pan, zoom, hover, click ----
  let drag = null;
  function pan(lat, lon) {
    view.lon = Math.min(180, Math.max(-180, lon));
    view.lat = Math.min(85.05, Math.max(-85.05, lat));
    follow = false;
    if ($("d-follow")) $("d-follow").checked = false;
    moved = true; queue(); $("tip").hidden = true;
  }
  function zoomAt(x, y, dz) {
    const before = unproject(x, y);
    view.z = Math.max(1, Math.min(basemap?.max_zoom ?? 19, view.z + dz));
    const after = unproject(x, y);
    view.lon = Math.min(180, Math.max(-180, view.lon - (after.lon - before.lon)));
    view.lat = Math.min(85.05, Math.max(-85.05, view.lat - (after.lat - before.lat)));
    moved = true; queue();
  }
  cv.addEventListener("wheel", (e) => { e.preventDefault(); const r = cv.getBoundingClientRect(); zoomAt(e.clientX - r.left, e.clientY - r.top, -Math.sign(e.deltaY) * 0.5); }, {passive: false});
  cv.addEventListener("dblclick", (e) => { const r = cv.getBoundingClientRect(); zoomAt(e.clientX - r.left, e.clientY - r.top, 1); });
  cv.addEventListener("pointerdown", (e) => { drag = {x: e.clientX, y: e.clientY, lat: view.lat, lon: view.lon, moved: false}; cv.setPointerCapture(e.pointerId); });
  cv.addEventListener("pointermove", (e) => {
    const r = cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    if (drag && e.buttons) {
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) { drag.moved = true; cv.classList.add("drag"); }
      if (drag.moved) {
        pan(latOf(worldY(drag.lat, view.z) - dy, view.z), lonOf(worldX(drag.lon, view.z) - dx, view.z));
      }
      return;
    }
    hover(x, y);
  });
  cv.addEventListener("pointerup", (e) => {
    cv.classList.remove("drag");
    const r = cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    if (drag && !drag.moved) click(x, y);
    drag = null;
  });
  cv.addEventListener("pointerleave", () => { $("tip").hidden = true; });
  cv.addEventListener("lostpointercapture", () => { drag = null; cv.classList.remove("drag"); });
  cv.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const step = event.shiftKey ? 160 : 48;
    const offset = {ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step]}[event.key];
    if (offset) {
      const point = unproject(W / 2 + offset[0], H / 2 + offset[1]);
      pan(point.lat, point.lon);
    } else if (event.key === "+" || event.key === "=") $("zin").click();
    else if (event.key === "-") $("zout").click();
    else if (event.key === "Home") $("home").click();
    else return;
    event.preventDefault();
  });
  $("zin").onclick = () => zoomAt(W / 2, H / 2, 1);
  $("zout").onclick = () => zoomAt(W / 2, H / 2, -1);
  $("home").onclick = () => { if (home) { view.z = Math.max(view.z, 9); pan(home[0], home[1]); } };
  $("fit").onclick = () => fit(true);

  function nearest(x, y) {
    let best = null, bd = 14 * 14;
    for (const h of hits) { const d = (h[0] - x) ** 2 + (h[1] - y) ** 2; if (d < bd) { bd = d; best = h[2]; } }
    if (best) return best;
    const ll = unproject(x, y); // else the locator square under the pointer, the top one
    const inside = ({sq: {s}}) => Math.abs(ll.lat - s.lat) <= s.height_deg / 2 && Math.abs(ll.lon - s.lon) <= s.width_deg / 2;
    return hits.map((h) => h[2]).findLast((h) => h.kind === "square" && inside(h)) || null;
  }
  function describe(h) {
    if (h.kind === "track") {
      const tr = h.it.tr, p = h.it.p;
      const bits = [p[3] != null ? u.tall(p[3]) : "", tr.speed_kmh != null ? speed(tr) : "", tr.course != null ? `${tr.course}°` : ""].filter(Boolean).join(" · ");
      return `<b>${esc(tr.layer === "adsb" && tr.label ? tr.label : tr.ident)}</b> <span class="muted">${esc(LAYERS[tr.layer].label)}</span><br>${esc(tr.layer === "adsb" ? tr.ident : tr.label || "")}${bits ? `<br>${bits}` : ""}<br><span class="muted">${ago(now() - p[0])}${Number.isFinite(tr.km) ? ` · ${u.dist(tr.km)} ${tr.bearing}°` : ""}</span>`;
    }
    if (h.kind === "square") {
      const {layer, s, spots: all} = h.sq;
      const others = [...new Set(all.map((o) => o.call))].filter((call) => call !== s.call);
      const more = others.length ? `<br>also here: ${others.slice(0, 6).map(esc).join(", ")}${others.length > 6 ? ` and ${others.length - 6} more` : ""}` : "";
      return `<b>${esc(s.call)}</b> <span class="muted">${esc(layer === "wspr" ? "WSPR" : s.mode)} ${esc(bandOf(s))}</span><br>${esc(s.locator)} · ${s.snr} dB SNR${s.dbm != null ? ` · ${s.dbm} dBm` : ""}${more}<br><span class="muted">${ago(now() - s.time)}${s.km != null ? ` · ${u.dist(s.km)} ${s.bearing}°` : ""}</span>`;
    }
    if (h.kind === "sat") {
      const s = h.s;
      return `<b>${esc(s.name)}</b> <span class="muted">satellite</span><br>${u.dist(s.alt_km, 0)} up · footprint ${u.dist(s.footprint_km)}${s.visible != null ? `<br>${s.visible ? "above the box's horizon now" : "below the horizon"}` : ""}`;
    }
    if (h.kind === "missed") return `<b>${esc(h.p.flight || h.p.hex)}</b> <span class="muted">in the air, not heard here</span><br>${u.dist(h.p.km)} away, ${h.p.bearing}°, ${u.tall(h.p.alt_m, whole)} high<br>${h.p.up.toFixed(1)}° over the horizon of flat ground`;
    if (h.kind === "heard") {
      const p = h.p;
      return `<b>${esc(p.kind)}</b> <span class="muted">on ${esc(p.device)}, received earlier</span><br>${PATHS[p.path][0]}${p.lost != null ? `, ${Math.max(0, Math.round(p.lost))} dB lost on the way` : ""}<br>${u.tall(p.alt, whole)} above the sea<br><span class="muted">${p.n.toLocaleString()} reception${p.n === 1 ? "" : "s"}, last ${ago(Date.now() / 1000 - p.ts)}</span>`;
    }
    if (h.kind === "fox" && h.e) return `<b>Where the bearings cross</b> <span class="muted">hunt ${esc(fox.hunt)}, ${h.e.lines} bearings</span><br>${h.e.lat.toFixed(5)}, ${h.e.lon.toFixed(5)}${h.e.ellipse ? `<br>95 % sure within ${u.near(h.e.ellipse.a_m)} by ${u.near(h.e.ellipse.b_m)} of it` : ""}${h.e.why ? `<br>${esc(h.e.why)}` : ""}`;
    if (h.kind === "fox" && h.next) return `<b>The next bearing helps most from here</b><br>The area would shrink to ${u.near(h.next.a_m)} by ${u.near(h.next.b_m)}.`;
    if (h.kind === "fox") return `<b>Bearing ${Math.round(h.b.bearing)}°</b> <span class="muted">± ${Math.round(h.b.accuracy ?? fox.hand_deg)}°, #${h.b.index + 1} of hunt ${esc(fox.hunt)}</span><br>${(h.b.freq / 1e6).toFixed(4)} MHz${h.b.level !== undefined ? `, ${h.b.level} dB` : ""}${h.b.note ? `<br>${esc(h.b.note)}` : ""}${fox.estimate?.doubtful?.includes(h.b.index) ? "<br>It does not fit the others and is left out." : ""}<br><span class="muted">${ago(Date.now() / 1000 - h.b.time)}</span>`;
    if (h.kind === "node") return `<b>${esc(h.n.name)}</b><br><span class="muted">${esc(h.n.kind)}</span>`;
    if (h.kind === "digital") {
      const s = h.s, r = s.reception, mhz = (s.hz / 1e6).toFixed(4);
      const at = Date.now() / 1000 - r.last, span = $("window").selectedOptions[0].text;
      const how = r.state.startsWith("heard")
        ? `${r.state === "heard" ? "heard now" : `heard ${ago(at)}`}${r.one_of > 1 ? ` (this one or another of ${r.one_of} on the frequency)` : ""}${r.level_db != null ? `, ${r.level_db} dB` : ""}${r.read_share != null ? `, ${Math.round(r.read_share * 100)} % read` : ""}${r.load != null ? `, ${Math.round(r.load * 100)} % busy` : ""}`
        : `${r.state === "not heard" ? "a radio listened, heard nothing" : "no radio listened there"} (${span})`;
      const then = r.state === "heard" ? `last heard ${ago(at)}` : r.state !== "heard earlier" ? ""
        : r.same_receiver_at ? `A receiver that heard this channel checked it again ${ago(Date.now() / 1000 - r.same_receiver_at)}. No newer reception recorded.`
        : r.rechecked_at ? "Channel checked again. No repeat check by a known previous receiver."
        : r.missed ? "A radio has listened there since and heard nothing." : "No later check recorded more than 10 minutes after reception.";
      return `<b>${esc(s.name || "DMR/TETRA station")}</b> <span class="muted">${esc(s.system.toUpperCase())} ${mhz} MHz${s.code != null ? ` · CC ${esc(String(s.code))}` : ""}</span><br>${how}${then ? `<br><span class="muted">${then}</span>` : ""}${s.credit ? `<br><span class="muted">${esc(s.credit)}</span>` : ""}`;
    }
    return "";
  }
  function hover(x, y) {
    const ll = unproject(x, y);
    const from = home ? ` · ${u.dist(distKm(home, [ll.lat, ll.lon]), 1)} ${Math.round(bearing(home, [ll.lat, ll.lon]))}° from the box` : "";
    $("where").textContent = `${ll.lat.toFixed(4)}, ${ll.lon.toFixed(4)} · ${locator(ll.lat, ll.lon)}${from}`;
    const h = nearest(x, y), tip = $("tip");
    if (!h) { tip.hidden = true; return; }
    tip.innerHTML = describe(h);
    tip.hidden = false;
    tip.style.left = Math.min(x + 14, W - 290) + "px";
    tip.style.top = Math.min(y + 14, H - 110) + "px";
  }
  function click(x, y) {
    const h = nearest(x, y);
    select(h?.kind === "track" ? h.it.tr.id : null);
    renderSide(); queue();
  }

  function fit(force) {
    const pts = items().filter((it) => layerOn(it.layer)).map((it) => [it.p[1], it.p[2]]);
    if (home) pts.push(home);
    for (const n of nodes) pts.push([n.lat, n.lon]);
    if (!pts.length) return;
    if (!force && hashed) return;
    fitTo(pts);
    if (!force) moved = false;
  }
  function fitTo(pts) {
    const la = pts.map((p) => p[0]), lo = pts.map((p) => p[1]);
    const n = Math.max(...la), s = Math.min(...la), e = Math.max(...lo), w = Math.min(...lo);
    let z = 14;
    while (z > 2 && (worldX(e, z) - worldX(w, z) > W * 0.85 || worldY(s, z) - worldY(n, z) > H * 0.85)) z -= 0.5;
    view.z = z;
    pan((n + s) / 2, (e + w) / 2);
  }

  // Header: whether the map is getting updates, and Log out as on the other pages.
  function setLive(text, cls) {
    const el = $("map-live");
    el.textContent = text;
    el.classList.toggle("on", cls === "on");
    el.classList.toggle("bad", cls === "bad");
  }
  fetch("/api/auth").then((r) => r.json()).then((a) => { $("logout").hidden = !a.required; }).catch(() => {});
  $("logout").onclick = async () => {
    try { await api("/api/logout", {method: "POST"}); } catch { /* shown below */ }
    timers.forEach(clearInterval); timers = [];
    setLive("logged out", "");
    showLogin();
  };

  bindDashboardLogin(start);
  window.sdrmap = {
    state: () => ({view: {...view}, traffic, sats, home, survey: !!survey, adsbrange: !!adsbcmp, reception: heard ? heard.rows.length : 0, fox, counts: counts(), replay}),
  };

  let timers = [];
  async function start() {
    resize();
    try { basemap = await getJSON("/api/basemap"); } catch { basemap = null; }
    basemap = basemap || {enabled: false};
    await loadTraffic();
    await loadExtras();
    if (!moved && !hashed) {
      if (home) { view.lat = home[0]; view.lon = home[1]; }
      fit(false);
    }
    if (toHunt && fox && !hashed) { fitFox(); moved = false; }
    toHunt = false;
    timers.forEach(clearInterval);
    timers = [
      setInterval(() => { if (replay == null && !document.hidden) loadTraffic(); }, 10000),
      setInterval(() => { if (!document.hidden) loadExtras(); }, 60000),
      setInterval(async () => {
        if (document.hidden || !on.online || !online?.running) return;
        online = await optional("/api/adsb/online") || online;
        renderSide(); queue();
      }, 15000),
      setInterval(async () => {
        if (document.hidden || !on.online || !meter) return;
        const got = await optional("/api/adsb/meter");
        if (meter && got) { meter = got; renderSide(); }
      }, 2000),
      setInterval(() => { if (replay == null && on.sats && sats) queue(); }, 5000),
    ];
  }
  start();
})();
