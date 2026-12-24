// 3D reception map: where this antenna really hears, around it and above it.
// Every stored decode with a position (aircraft, ships, APRS, sondes) is a
// point in space; /api/reception keeps them as counts per direction, height,
// distance and path. Two views, drawn with plain WebGL (no library, so it
// works on a box that is never online):
//   In space         terrain, the received points, and the volume the antenna
//                    really covers, against what an even antenna would reach
//   Antenna pattern  the level over the sky, against an even antenna (a sphere)
// Next to it: reach per direction, what limits it, and what to do about it.
// A click on a point shows its elevation profile: direct, bent over a ridge,
// or stronger than bending allows (reflected).
//
// Heights are drawn with the Earth's curve (4/3 radius for radio) taken off,
// so a radio path is a straight line in the picture. Draws only on demand.
(() => {
  const {esc, api} = sdrbox;
  const patch = (el, html) => (sdrbox.patch ? sdrbox.patch(el, html) : (el.innerHTML = html));
  const KR = 8494.67;  // km, 4/3 earth
  const RAD = Math.PI / 180;
  const KIND = {adsb: ["Aircraft", "#1c7ed6"], ais: ["Ships", "#0b7285"], aprs: ["APRS", "#e8590c"], ism: ["Sensors", "#2f9e44"], acars: ["ACARS", "#9c36b5"], other: ["Sondes, other", "#9c36b5"]};
  const PATH_LABEL = {direct: "direct line of sight", edge: "over an edge (bent)", beyond: "beyond the terrain", unknown: "height unknown"};
  const LIMIT = {even: "as far as an even antenna", blocked: "blocked near the antenna", terrain: "limited by the terrain", quiet: "too little traffic"};
  const DAYS = [[1, "24 hours"], [7, "7 days"], [30, "30 days"], [90, "90 days"], [0, "everything kept"]];
  const box = document.createElement("div");
  box.innerHTML = `<h2>3D reception map <span class="sub">where this antenna really hears, and what is in the way · receive only</span></h2>
    <div class="card" id="r3-card" style="overflow-wrap:anywhere">
      <div id="r3-notes" class="small"></div>
      <div class="err small" id="r3-err" role="alert" hidden></div>
      <div class="row small" id="r3-controls" style="flex-wrap:wrap;align-items:center;gap:10px;margin-bottom:8px">
        <span role="group" aria-label="View"><button class="small" id="r3-space" aria-pressed="true">In space</button> <button class="small" id="r3-dome" aria-pressed="false">Antenna pattern</button></span>
        <label>Period <select id="r3-days">${DAYS.map(([d, l]) => `<option value="${d}"${d === 30 ? " selected" : ""}>${l}</option>`).join("")}</select></label>
        <label>Traffic <select id="r3-kind"></select></label>
        <label>Radio <select id="r3-device"></select></label>
        <label>Antenna setup <select id="r3-setup" style="max-width:260px"></select></label>
        <span id="r3-state" class="muted" role="status"></span>
      </div>
      <div id="r3-body" style="display:flex;flex-wrap:wrap;gap:14px;align-items:flex-start">
        <div style="flex:2 1 560px;min-width:min(100%,300px)">
          <div id="r3-stage" style="position:relative;width:100%;aspect-ratio:16/10;max-height:80vh;border-radius:8px;overflow:hidden;background:var(--bg)">
            <canvas id="r3-gl" tabindex="0" role="img" style="position:absolute;inset:0;width:100%;height:100%;touch-action:none;cursor:grab"
              aria-label="3D view of the receptions around the antenna. Arrow keys turn it, plus and minus zoom. The table Every direction below holds the same data."></canvas>
            <canvas id="r3-over" aria-hidden="true" style="position:absolute;inset:0;width:100%;height:100%;pointer-events:none"></canvas>
            <div id="r3-tip" class="small" hidden style="position:absolute;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:6px 8px;max-width:260px;box-shadow:0 2px 6px rgb(0 0 0 / .15)"></div>
            <div id="r3-nogl" class="empty" hidden style="position:absolute;inset:0;display:grid;place-items:center;padding:20px;text-align:center"></div>
            <div style="position:absolute;right:8px;top:8px;display:grid;gap:4px"><button class="small" id="r3-in" aria-label="Zoom in" title="Zoom in (or click the view and use the wheel)">+</button><button class="small" id="r3-out" aria-label="Zoom out">−</button></div>
          </div>
          <div class="row small" style="flex-wrap:wrap;align-items:center;gap:10px;margin-top:6px">
            <span role="group" aria-label="Look">Look <button class="small" data-look="tilt">angled</button> <button class="small" data-look="top">from above</button> <button class="small" data-look="side">from the side</button> <button class="small" data-look="near" id="r3-near">at the terrain</button></span>
            <label id="r3-stretch-box" title="Heights are drawn larger than distances, or 11 km would vanish next to 400 km">Heights ×<output id="r3-stretch-n"></output> <input type="range" id="r3-stretch" min="1" max="30" step="1" style="width:90px" aria-label="Height stretch"></label>
            <label id="r3-colour-box">Colour <select id="r3-colour"><option value="path">by path</option><option value="kind">by traffic</option></select></label>
            <label id="r3-cone-box"><input type="checkbox" id="r3-cone" checked> covered space</label>
            <label id="r3-map-box"><input type="checkbox" id="r3-map" checked> street map</label>
          </div>
          <div id="r3-legend" class="small" style="margin-top:6px;display:flex;flex-wrap:wrap;gap:4px 14px"></div>
          <div id="r3-attrib" class="muted small" style="text-align:right"></div>
          <div id="r3-point"></div>
          <h3>How signals arrive <span class="sub">against the terrain skyline</span></h3>
          <div id="r3-paths" class="small" style="max-width:560px"></div>
        </div>
        <div style="flex:1 1 320px;min-width:min(100%,300px)">
          <h3 style="margin-top:0">Reach by direction <span class="sub" id="r3-judged"></span></h3>
          <div id="r3-compass" style="position:relative;max-width:420px"></div>
          <div id="r3-compass-key" class="small muted" style="display:flex;flex-wrap:wrap;gap:2px 12px"></div>
          <h3>Antenna positioning</h3>
          <div id="r3-helper"></div>
        </div>
      </div>
      <details style="margin-top:10px" id="r3-every"><summary class="small">Every direction <span class="muted">reach, terrain and level in a table</span></summary>
        <div style="overflow:auto;max-height:340px"><table class="small" id="r3-table"></table></div></details>
      <details style="margin-top:6px" id="r3-manage"><summary class="small">I moved or changed the antenna</summary>
        <div class="small" style="margin-top:6px">From now on receptions count for a new setup, and the panel compares it with the one before.
          <div class="row" style="flex-wrap:wrap;align-items:center;gap:8px;margin:6px 0"><label>What changed <input id="r3-label" maxlength="80" placeholder="e.g. 2 m higher, clear of the chimney" style="width:280px"></label>
          <button class="primary small" id="r3-new">Start a new setup now</button></div>
          <div class="row" style="flex-wrap:wrap;align-items:center;gap:8px"><button class="small" id="r3-restart">Read the stored decodes again</button><span class="muted">forgets every setup and older receptions than the message store keeps</span></div></div></details>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const num = (v, d = 0) => (v == null ? "—" : v.toLocaleString("en-US", {maximumFractionDigits: d, minimumFractionDigits: d}));
  const COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];
  const compass = (deg) => COMPASS[Math.floor((((deg % 360) + 360) % 360) / 22.5 + 0.5) % 16];
  async function detail(r) { try { return (await r.json()).detail || r.statusText; } catch { return r.statusText; } }

  const error = (text) => { $("r3-err").textContent = text; $("r3-err").hidden = !text; };

  let data = null, site = null, pts = [], survey = null, view = "space", chosen = null, report = null, last = 0, asked = "";
  const hidden = new Set();  // paths switched off in the legend

  // ---- colours: from the page, so the view follows light and dark ----
  const dark = matchMedia("(prefers-color-scheme: dark)");
  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  let T = {};
  function theme() {
    const d = dark.matches;
    T = {
      dark: d, bg: css("--bg"), text: css("--text"), muted: css("--muted"), line: css("--line"), card: css("--card"),
      path: d ? {direct: "#5b9cf0", edge: "#cc870f", beyond: "#e05a9c", unknown: "#8b93a1"} : {direct: "#2a78d6", edge: "#d98200", beyond: "#c4287a", unknown: "#7d8594"},
      limit: d ? {even: "#5b9cf0", blocked: "#f2665a", terrain: "#98a2b3", quiet: "#4a5160"} : {even: "#2a78d6", blocked: "#c4321b", terrain: "#7b8494", quiet: "#c3c8d1"},
      low: d ? "#2f3640" : "#e9ebe4", high: d ? "#8c8f8e" : "#a69f8f", sea: d ? "#20262f" : "#eef1f4",
      ideal: d ? "#e6e9ef" : "#1d2330", weak: d ? "#f2665a" : "#c4321b", strong: d ? "#5b9cf0" : "#2a78d6", mid: d ? "#5a6170" : "#d5d8de",
    };
  }
  theme();
  const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);

  // ---- geometry: x east, y north, z up, in km from the antenna ----
  const drop = (km) => (km * km) / (2 * KR);
  const at = (deg, km, z) => [Math.sin(deg * RAD) * km, Math.cos(deg * RAD) * km, z];
  function dest(home, brg, d) {
    const a = d / 6371, p1 = home.lat * RAD, b = brg * RAD;
    const p2 = Math.asin(Math.sin(p1) * Math.cos(a) + Math.cos(p1) * Math.sin(a) * Math.cos(b));
    const l2 = home.lon * RAD + Math.atan2(Math.sin(b) * Math.sin(a) * Math.cos(p1), Math.cos(a) - Math.sin(p1) * Math.sin(p2));
    return [p2 / RAD, l2 / RAD];
  }
  const eye = () => (data ? data.ground_m + data.antenna_m : 0);  // antenna above the sea, m
  const relief = () => (site && site.relief && data && site.home.lat === data.home.lat && site.home.lon === data.home.lon ? site.relief : null);
  let floor = 0;  // the plain drawn where no terrain is known, m above the sea
  function lowest() {
    const r = relief(), known = r ? r.heights.filter((h) => h !== null).sort((a, b) => a - b) : [];
    if (!known.length) return data ? data.ground_m : 0;
    return pts.reduce((m, p) => (p.km > r.radius_km * 0.85 ? Math.min(m, p.alt) : m), known[Math.floor(known.length / 10)]);
  }
  // How much of the relief shows: all of it, then fading to the plain at its rim.
  const known = (km) => { const r = relief(); return r ? Math.max(0, Math.min(1, (r.radius_km - km) / (0.15 * r.radius_km))) : 0; };
  function ground(deg, km) {  // metres above the sea
    const r = relief(), w = known(km);
    if (!w) return floor;
    const n = r.cells, [x, y] = at(deg, km, 0);
    const u = (x / r.radius_km + 1) / 2 * (n - 1), v = (1 - y / r.radius_km) / 2 * (n - 1);
    const i = Math.min(n - 2, Math.floor(u)), j = Math.min(n - 2, Math.floor(v)), fu = u - i, fv = v - j;
    const h = (a, b) => r.heights[b * n + a] ?? floor;
    return floor * (1 - w) + w * ((h(i, j) * (1 - fu) + h(i + 1, j) * fu) * (1 - fv) + (h(i, j + 1) * (1 - fu) + h(i + 1, j + 1) * fu) * fv);
  }
  const scale = () => {  // the furthest thing to show, km, a round number
    let far = 60;
    for (const s of data ? data.sectors : []) far = Math.max(far, s.reach_km || 0, s.ideal_km || 0);
    for (const p of pts) far = Math.max(far, p.km);
    const step = far > 250 ? 50 : far > 100 ? 25 : 10;
    return Math.ceil(far / step) * step;
  };
  const ceiling = () => {  // height of the high traffic, m
    const alts = pts.filter((p) => p.kind === (data.judged || {}).kind).map((p) => p.alt).sort((a, b) => a - b);
    return Math.max(eye() + 100, alts.length ? alts[Math.floor(0.9 * (alts.length - 1))] : 3000);
  };

  // ---- WebGL ----
  const cv = $("r3-gl"), over = $("r3-over");
  let gl = null, prog = null, lost = false, meshes = {}, R = 400, stretch = null, need = true;
  const cam = {space: {yaw: 335, pitch: 24, zoom: 1}, dome: {yaw: 335, pitch: 18, zoom: 1}};
  const VERT = `attribute vec3 p; attribute vec4 c; attribute vec2 t; attribute float s;
    uniform mat4 m; uniform float zs; varying vec4 vc; varying vec2 vt;
    void main() { gl_Position = m * vec4(p.xy, p.z * zs, 1.0); gl_PointSize = s; vc = c; vt = t; }`;
  const FRAG = `precision mediump float; uniform sampler2D tex; uniform float mode; varying vec4 vc; varying vec2 vt;
    void main() {
      if (mode > 1.5) { vec2 d = gl_PointCoord - 0.5; float r = length(d); if (r > 0.5) discard; gl_FragColor = vec4(vc.rgb * (r > 0.38 ? 0.72 : 1.0), vc.a); return; }
      vec4 k = vc;
      if (mode > 0.5) { vec4 x = texture2D(tex, vt); k.rgb = mix(k.rgb, x.rgb * (0.45 + 0.55 * k.r / max(0.01, max(k.r, max(k.g, k.b)))) * (0.35 + 0.75 * dot(vc.rgb, vec3(0.34))), 0.72 * x.a); }
      gl_FragColor = k; }`;
  function setup() {
    gl = cv.getContext("webgl", {antialias: true, alpha: false});
    if (!gl) return false;
    prog = gl.createProgram();
    for (const [type, text] of [[gl.VERTEX_SHADER, VERT], [gl.FRAGMENT_SHADER, FRAG]]) {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, text); gl.compileShader(sh); gl.attachShader(prog, sh);
    }
    ["p", "c", "t", "s"].forEach((n, i) => gl.bindAttribLocation(prog, i, n));
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) { gl = null; return false; }
    prog.u = Object.fromEntries(["m", "zs", "mode", "tex"].map((n) => [n, gl.getUniformLocation(prog, n)]));
    return true;
  }
  // A mesh: rows of x y z, r g b a, u v, size.
  const STRIDE = 10;
  function upload(name, kind, rows, extra = {}) {
    const old = meshes[name];
    if (old) gl.deleteBuffer(old.buf);
    delete meshes[name];
    if (!rows.length) return;
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(rows), gl.STATIC_DRAW);
    meshes[name] = {kind, buf, n: rows.length / STRIDE, ...extra};
  }
  const vert = (out, p, c, a = 1, uv = [0, 0], size = 1) => out.push(p[0], p[1], p[2], c[0], c[1], c[2], a, uv[0], uv[1], size);
  function quad(out, a, b, c, d, ca, cb, cc, cd, al = 1, ua, ub, uc, ud) {
    vert(out, a, ca, al, ua); vert(out, b, cb, al, ub); vert(out, c, cc, al, uc);
    vert(out, a, ca, al, ua); vert(out, c, cc, al, uc); vert(out, d, cd, al, ud);
  }

  // 4x4 matrices, column-major.
  function mul(a, b) {
    const o = new Array(16).fill(0);
    for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) for (let k = 0; k < 4; k++) o[c * 4 + r] += a[k * 4 + r] * b[c * 4 + k];
    return o;
  }
  function matrix() {
    const w = cv.width || 1, h = cv.height || 1, c = cam[view], pitch0 = c.pitch * RAD, unit = view === "dome" ? 1.25 : R;
    // From above the whole circle has to fit the height of the view.
    const dist = (view === "dome" ? 2.75 : 2.3 + 0.95 * Math.sin(pitch0) ** 4) * unit * Math.max(1, 1.45 * h / w) / c.zoom, f = 1 / Math.tan(20 * RAD);
    const near = dist * 0.02, far = dist + unit * 8, yaw = c.yaw * RAD, pitch = pitch0;
    const proj = [f * h / w, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) / (near - far), -1, 0, 0, 2 * far * near / (near - far), 0];
    // Looking toward `yaw` (a compass heading), `pitch` degrees down.
    const right = [Math.cos(yaw), -Math.sin(yaw), 0];
    const fwd = [Math.sin(yaw) * Math.cos(pitch), Math.cos(yaw) * Math.cos(pitch), -Math.sin(pitch)];
    const up = [Math.sin(yaw) * Math.sin(pitch), Math.cos(yaw) * Math.sin(pitch), Math.cos(pitch)];
    const aim = view === "dome" ? [0, 0, 0.32] : [0, 0, 0.02 * unit / c.zoom];
    const dot = (a) => -(a[0] * aim[0] + a[1] * aim[1] + a[2] * aim[2]);
    const look = [right[0], up[0], -fwd[0], 0, right[1], up[1], -fwd[1], 0, right[2], up[2], -fwd[2], 0, dot(right), dot(up), -dot(fwd) - dist, 1];
    return mul(proj, look);
  }
  let M = null;
  function project(p, zs = view === "dome" ? 1 : stretch) {
    const x = p[0], y = p[1], z = p[2] * zs, w = M[3] * x + M[7] * y + M[11] * z + M[15];
    if (w <= 0) return null;
    return [((M[0] * x + M[4] * y + M[8] * z + M[12]) / w + 1) / 2 * cv.clientWidth, (1 - (M[1] * x + M[5] * y + M[9] * z + M[13]) / w) / 2 * cv.clientHeight, w];
  }

  // ---- the street map under it: tiles from the box, put together once ----
  let basemap = null, ask = 0;
  const maps = {};  // near / far -> {canvas, z, x0, y0, nx, ny, tex, dirty}
  const mercX = (lon, z) => (lon + 180) / 360 * 2 ** z;
  const mercY = (lat, z) => (1 - Math.log(Math.tan(lat * RAD) + 1 / Math.cos(lat * RAD)) / Math.PI) / 2 * 2 ** z;
  function street(name, radius) {
    if (!basemap || !basemap.enabled || !$("r3-map").checked || !data) return null;
    const key = `${data.home.lat},${data.home.lon},${radius}`;
    if (maps[name] && maps[name].key === key) return maps[name];
    const [north] = dest(data.home, 0, radius), [south] = dest(data.home, 180, radius);
    const east = dest(data.home, 90, radius)[1], west = 2 * data.home.lon - east;
    let z = Math.min(12, basemap.max_zoom ?? 19), x0, x1, y0, y1;
    for (; z >= 1; z--) {
      [x0, x1] = [mercX(west, z), mercX(east, z)].map(Math.floor);
      [y0, y1] = [mercY(Math.min(85, north), z), mercY(Math.max(-85, south), z)].map(Math.floor);
      if ((x1 - x0 + 1) * (y1 - y0 + 1) <= 25) break;
    }
    const m = maps[name] = {key, z, x0, y0, nx: x1 - x0 + 1, ny: y1 - y0 + 1, got: 0, canvas: document.createElement("canvas")};
    m.canvas.width = m.nx * 256; m.canvas.height = m.ny * 256;
    const g = m.canvas.getContext("2d"), ticket = ++ask, todo = [];
    for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) if (y >= 0 && y < 2 ** z) todo.push([x, y]);
    const next = async () => {
      for (let t; (t = todo.shift()) && maps[name] === m;) {
        try {
          const n = 2 ** z, r = await api(`/api/basemap/${z}/${((t[0] % n) + n) % n}/${t[1]}`);
          if (r.status !== 200) continue;
          const img = await createImageBitmap(await r.blob());
          if (T.dark) g.filter = "invert(1) hue-rotate(180deg) brightness(.9)";
          g.drawImage(img, (t[0] - x0) * 256, (t[1] - y0) * 256, 256, 256);
          img.close(); m.got++; m.dirty = true;
        } catch { /* offline: the terrain alone */ }
        if (ticket && m.got % 4 === 0) draw();
      }
      draw();
    };
    for (let i = 0; i < 3; i++) next();
    return m;
  }
  const uvOf = (m, lat, lon) => (m ? [(mercX(lon, m.z) - m.x0) / m.nx, (mercY(lat, m.z) - m.y0) / m.ny] : [0, 0]);
  function texture(m) {
    if (!m || !m.got) return false;
    if (!m.tex || m.dirty) {
      m.tex = m.tex || gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, m.tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, m.canvas);
      for (const w of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, w, gl.CLAMP_TO_EDGE);
      for (const f of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(gl.TEXTURE_2D, f, gl.LINEAR);
      m.dirty = false;
    }
    gl.bindTexture(gl.TEXTURE_2D, m.tex);
    return true;
  }

  // ---- what stands in the scene ----
  function groundMesh(name, radii, map) {
    const n = 180, asl = eye(), low = rgb(T.low), high = rgb(T.high), sea = rgb(T.sea), out = [], rows = [];
    let top = 1;
    if (relief()) for (const h of site.relief.heights) top = Math.max(top, h || 0);
    for (const km of radii) {
      const row = [];
      for (let i = 0; i <= n; i++) {
        const deg = i * 360 / n, h = ground(deg, km);
        // Light from the north-west, as on a paper map.
        const slope = (ground(deg, km) - (km < 1 ? h : ground(deg + 57 * Math.cos((315 - deg) * RAD + Math.PI / 2) / km, km + Math.cos((315 - deg) * RAD)))) / 1000;
        const c = h < 1 && relief() ? sea : mix(sea, mix(low, high, Math.min(1, h / top)), known(km));
        const shade = 1 + Math.max(-0.35, Math.min(0.3, 1.6 * slope));
        const [la, lo] = map ? dest(data.home, deg, km) : [0, 0];
        row.push([at(deg, km, (h - asl) / 1000 - drop(km)), c.map((v) => Math.min(1, v * shade)), uvOf(map, la, lo)]);
      }
      rows.push(row);
    }
    for (let k = 1; k < rows.length; k++) for (let i = 0; i < n; i++) {
      const [a, b, c, d] = [rows[k - 1][i], rows[k][i], rows[k][i + 1], rows[k - 1][i + 1]];
      quad(out, a[0], b[0], c[0], d[0], a[1], b[1], c[1], d[1], 1, a[2], b[2], c[2], d[2]);
    }
    upload(name, "tri", out, {map});
  }
  const sectorAt = (deg) => data.sectors[Math.floor((((deg % 360) + 360) % 360) / data.az_step) % data.sectors.length];
  // The height of the ceiling over a place, in the picture's straight-ray km.
  const lid = (km, top) => (top - eye()) / 1000 - drop(km);

  const fitting = () => Math.max(1, Math.min(30, Math.round(0.33 * R / (ceiling() / 1000))));
  function heights(v) { stretch = v; $("r3-stretch").value = v; $("r3-stretch-n").textContent = v; }
  function build() {
    if (!gl || !data) return;
    R = scale(); floor = lowest();
    const top = ceiling();
    if (stretch === null) heights(fitting());
    const rim = relief() ? relief().radius_km : 50, near = [], far = [];
    for (let k = 0; k <= 44; k++) near.push(rim * (k / 44) ** 1.25);
    for (let k = 0; k <= 26; k++) far.push(rim * 1.0001 + (R * 1.02 - rim) * (k / 26));
    groundMesh("near", near, street("near", rim * 1.02));
    groundMesh("far", far, street("far", R * 1.04));

    // The covered space: a bowl along the skyline, out to where this antenna
    // really reached, closed by a wall up to the height of the traffic.
    const skin = [], lines = [], dash = [], step = 2.5, rise = (top - eye()) / 1000;
    const sky = (deg) => Math.tan(data.skyline[Math.round(deg) % 360][0] * RAD);
    // How far the sky line of sight stays under the traffic's height.
    const open = (t) => { const q = t * t + 2 * rise / KR; return q > 0 ? Math.max(0, KR * (Math.sqrt(q) - t)) : 0; };
    if (data.sectors.length) {
      for (let deg = 0; deg < 360; deg += step) {
        const s = sectorAt(deg + step / 2), c0 = rgb(T.limit[s.limit] || T.limit.quiet), next = deg + step;
        // A little light from one side, so the bowl reads as a solid.
        const c = c0.map((v) => Math.min(1, v * (1 + 0.16 * Math.cos((deg - 300) * RAD))));
        const t0 = sky(deg), t1 = sky(next), e0 = Math.min(s.reach_km || 0, open(t0)), e1 = Math.min(s.reach_km || 0, open(t1));
        if (e0 > 1 && e1 > 1) {
          const cuts = [0, 0.02, 0.06, 0.15, 0.35, 0.6, 1];
          for (let k = 1; k < cuts.length; k++) {
            const [a, b] = [cuts[k - 1], cuts[k]];
            quad(skin, at(deg, a * e0, t0 * a * e0), at(deg, b * e0, t0 * b * e0), at(next, b * e1, t1 * b * e1), at(next, a * e1, t1 * a * e1), c, c, c, c, 0.24);
          }
          quad(skin, at(deg, e0, t0 * e0), at(deg, e0, lid(e0, top)), at(next, e1, lid(e1, top)), at(next, e1, t1 * e1), c, c, c, c, 0.36);
          vert(lines, at(deg, e0, lid(e0, top)), c0); vert(lines, at(next, e1, lid(e1, top)), c0);
          // Where the next direction reaches less far, the side of this one.
          for (const [d, t, mine, other] of [[deg, t0, e0, sectorAt(deg - step / 2)], [next, t1, e1, sectorAt(next + step / 2)]]) {
            const far = Math.min(other.reach_km || 0, open(t));
            if (mine - far < 0.05 * R) continue;
            quad(skin, at(d, far, t * far), at(d, far, lid(far, top)), at(d, mine, lid(mine, top)), at(d, mine, t * mine), c, c, c, c, 0.3);
            vert(lines, at(d, far, lid(far, top)), c0); vert(lines, at(d, mine, lid(mine, top)), c0);
          }
        }
        if (s.ideal_km) {
          const c2 = rgb(T.ideal), z = lid(s.ideal_km, top);
          vert(dash, at(deg + 0.4, s.ideal_km, z), c2, 0.8); vert(dash, at(deg + step * 0.62, s.ideal_km, z), c2, 0.8);
        }
      }
    }
    upload("skin", "blend", skin); upload("reach", "line", lines); upload("ideal", "line", dash);

    const grid = [], gc = rgb(T.muted);
    for (const km of ringKm()) for (let d = 0; d < 360; d += 2) {
      const z = (deg) => (ground(deg, km) - eye()) / 1000 - drop(km) + 0.004 * R / stretch;
      vert(grid, at(d, km, z(d)), gc, 0.55); vert(grid, at(d + 2, km, z(d + 2)), gc, 0.55);
    }
    vert(grid, [0, 0, 0], rgb(T.text)); vert(grid, [0, 0, 0.09 * R / stretch], rgb(T.text));
    upload("grid", "line", grid);
    points();
    dome();
  }
  const ringKm = () => {
    const step = R > 250 ? 100 : R > 100 ? 50 : 20, out = [];
    for (let k = step; k <= R; k += step) out.push(k);
    return out;
  };
  const px = () => Math.min(2, window.devicePixelRatio || 1);
  const shownPoint = (p) => !hidden.has(p.path);
  function points() {
    if (!gl) return;
    const out = [], by = $("r3-colour").value, dpr = px();
    // Rare paths last, so they are never under the many direct ones.
    for (const p of pts) {
      if (!shownPoint(p)) continue;
      const c = rgb(by === "path" ? T.path[p.path] : KIND[p.kind][1]);
      const direct = p.path === "direct";
      vert(out, p.pos, c, direct && p !== chosen ? 0.6 : 1, undefined, dpr * (p === chosen ? 13 : (direct ? 2 : 3.6) + Math.min(3.5, 0.9 * Math.log2(p.n))));
    }
    upload("points", "point", out);
    const ray = [];
    if (chosen) {
      const c = rgb(by === "path" ? T.path[chosen.path] : KIND[chosen.kind][1]), t = rgb(T.text);
      vert(ray, [0, 0, 0], c); vert(ray, chosen.pos, c);
      vert(ray, chosen.pos, t, 0.6); vert(ray, at(chosen.az, chosen.km, (ground(chosen.az, chosen.km) - eye()) / 1000 - drop(chosen.km)), t, 0.6);
      for (const f of report && report.faces ? report.faces.slice(0, 3) : []) {
        const p = at(f.azimuth, f.km, (f.height_m - eye()) / 1000 - drop(f.km)), b = rgb(T.path.beyond);
        vert(ray, [0, 0, 0], b); vert(ray, p, b); vert(ray, p, b); vert(ray, chosen.pos, b);
      }
    }
    upload("ray", "line", ray);
  }

  // The dome: elevation spread out near the horizon, where it matters most.
  const lift = (deg) => (deg <= 0 ? deg / 60 : Math.sqrt(deg / 90)) * Math.PI / 2;
  const ball = (az, el, r) => { const a = lift(el); return [Math.sin(az * RAD) * Math.cos(a) * r, Math.cos(az * RAD) * Math.cos(a) * r, Math.sin(a) * r]; };
  const radius = (db) => Math.max(0.18, Math.min(1.35, 1 + db / 24));
  const tint = (db) => {
    const t = Math.max(-1, Math.min(1, db / 12));
    return mix(rgb(T.mid), rgb(t < 0 ? T.weak : T.strong), Math.abs(t) ** 0.8);
  };
  function dome() {
    const edges = data.dome_edges, bands = edges.length - 1, n = data.dome.length, step = 360 / Math.max(1, n);
    const tri = [], wire = [], dots = [], land = [];
    const cell = (i, k) => (k < 0 || k >= bands ? null : data.dome[(i + n) % n][k]);
    const corner = (i, k) => {  // the mean of the cells that meet there
      const v = [cell(i - 1, k - 1), cell(i, k - 1), cell(i - 1, k), cell(i, k)].filter((x) => x != null);
      return v.length ? v.reduce((a, b) => a + b, 0) / v.length : 0;
    };
    const el = (k) => Math.max(-0.5, Math.min(90, edges[k]));
    for (let i = 0; i < n; i++) for (let k = 0; k < bands; k++) {
      if (cell(i, k) == null) continue;
      const q = [[i, k], [i, k + 1], [i + 1, k + 1], [i + 1, k]].map(([a, b]) => { const db = corner(a, b); return [ball(a * step, el(b), radius(db)), tint(db)]; });
      quad(tri, q[0][0], q[1][0], q[2][0], q[3][0], q[0][1], q[1][1], q[2][1], q[3][1], 0.94);
    }
    const w = rgb(T.muted);
    for (const e of [0, 5, 15, 45]) for (let d = 0; d < 360; d += 4) { vert(wire, ball(d, e, 1), w, 0.7); vert(wire, ball(d + 4, e, 1), w, 0.7); }
    for (let d = 0; d < 360; d += 30) for (let e = 0; e < 90; e += 3) { vert(wire, ball(d, e, 1), w, 0.4); vert(wire, ball(d, e + 3, 1), w, 0.4); }
    const lc = rgb(T.high);
    if (data.terrain) for (let d = 0; d < 360; d += 2) {
      const h = (x) => Math.max(0, data.skyline[x % 360][0]);
      quad(land, ball(d, -3, 1.02), ball(d, h(d), 1.02), ball(d + 2, h(d + 2), 1.02), ball(d + 2, -3, 1.02), lc, lc, lc, lc, 0.45);
    }
    for (const [az, e, heard, all] of data.sky ? data.sky.dots : []) vert(dots, ball(az, e, 1.32), rgb(heard / all >= 0.5 ? T.strong : T.weak), 1, undefined, px() * (4 + Math.min(5, all)));
    upload("d-tri", "solid", tri); upload("d-wire", "line", wire); upload("d-land", "blend", land); upload("d-dots", "point", dots);
  }

  const SCENES = {space: ["near", "far", "grid", "points", "ray", "reach", "ideal", "skin"], dome: ["d-tri", "d-wire", "d-dots", "d-land"]};
  function render3d() {
    const w = Math.round(cv.clientWidth * px()), h = Math.round(cv.clientHeight * px());
    if (!w || !h) return;
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
    M = matrix();
    gl.viewport(0, 0, w, h);
    gl.clearColor(...rgb(T.bg), 1);
    gl.depthMask(true);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST); gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    gl.useProgram(prog);
    gl.uniformMatrix4fv(prog.u.m, false, M);
    gl.uniform1f(prog.u.zs, view === "dome" ? 1 : stretch);
    const cone = $("r3-cone").checked;
    for (const name of SCENES[view]) {
      const m = meshes[name];
      if (!m || (!cone && ["skin", "reach", "ideal"].includes(name))) continue;
      gl.bindBuffer(gl.ARRAY_BUFFER, m.buf);
      [[3, 0], [4, 3], [2, 7], [1, 9]].forEach(([size, off], i) => { gl.enableVertexAttribArray(i); gl.vertexAttribPointer(i, size, gl.FLOAT, false, STRIDE * 4, off * 4); });
      gl.depthMask(m.kind !== "blend");
      gl.uniform1f(prog.u.mode, m.kind === "point" ? 2 : m.map && $("r3-map").checked && texture(m.map) ? 1 : 0);
      gl.drawArrays(m.kind === "point" ? gl.POINTS : m.kind === "line" ? gl.LINES : gl.TRIANGLES, 0, m.n);
    }
    labels();
  }
  function labels() {
    const dpr = px(), w = cv.clientWidth, h = cv.clientHeight, g = over.getContext("2d");
    over.width = Math.round(w * dpr); over.height = Math.round(h * dpr);
    g.scale(dpr, dpr); g.textAlign = "center"; g.textBaseline = "middle"; g.lineJoin = "round";
    const put = (text, p, font = "12px system-ui, sans-serif", colour = T.muted) => {
      const s = p && project(p);
      if (!s) return;
      g.font = font; g.lineWidth = 3; g.strokeStyle = T.bg; g.strokeText(text, s[0], s[1]); g.fillStyle = colour; g.fillText(text, s[0], s[1]);
    };
    const bold = "600 14px system-ui, sans-serif";
    if (view === "dome") {
      // The far side in a lighter ink, or it reads as standing in front.
      for (const [t, d] of [["N", 0], ["E", 90], ["S", 180], ["W", 270]]) put(t, ball(d, -2, 1.2), bold, Math.cos((d - cam.dome.yaw) * RAD) > 0.5 && cam.dome.pitch < 60 ? T.muted : T.text);
      for (const e of [5, 15, 45]) put(`${e}°`, ball(cam.dome.yaw + 180 + 12, e, 1.03));
      return;
    }
    const flat = (deg, km) => at(deg, km, (ground(deg, km) - eye()) / 1000 - drop(km));
    const close = cam.space.zoom >= 4;
    for (const [t, d] of [["N", 0], ["E", 90], ["S", 180], ["W", 270]]) put(t, flat(d, close ? 0.9 * R / cam.space.zoom : R * 1.07), bold, T.text);
    if (!close) for (const km of ringKm()) put(`${km} km`, flat(cam.space.yaw + 180 - 35, km));
  }
  let frame = 0;
  const visible = () => box.isConnected && cv.clientWidth > 0;
  function draw(rebuild = false) {
    need = need || rebuild;
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      if (!data || lost || !visible()) return;
      if (!gl && !setup()) { noGl(); return; }
      if (need) { need = false; build(); }
      render3d();
    });
  }
  function noGl() {
    const el = $("r3-nogl");
    if (!el.hidden) return;
    el.hidden = false;
    el.textContent = "This browser has no WebGL, so the 3D view cannot be drawn. The compass chart, the advice and the table show the same receptions.";
    cv.style.visibility = "hidden";
  }
  cv.addEventListener("webglcontextlost", (e) => { e.preventDefault(); lost = true; });
  cv.addEventListener("webglcontextrestored", () => {
    lost = false; meshes = {};
    for (const m of Object.values(maps)) m.tex = null;
    if (setup()) draw(true);
  });
  dark.addEventListener("change", () => { theme(); for (const k of Object.keys(maps)) delete maps[k]; if (data) { show(); draw(true); } });
  if (window.ResizeObserver) new ResizeObserver(() => draw()).observe($("r3-stage"));

  // ---- turning it ----
  const fingers = new Map();
  let moved = 0, spread = 0;
  function turn(dx, dy) {
    const c = cam[view];
    c.yaw = (c.yaw - dx * 0.35 + 720) % 360;
    c.pitch = Math.max(view === "dome" ? -10 : 1, Math.min(90, c.pitch + dy * 0.3));
    draw();
  }
  function zoom(f) { const c = cam[view]; c.zoom = Math.max(0.5, Math.min(view === "dome" ? 4 : 60, c.zoom * f)); draw(); }
  cv.addEventListener("pointerdown", (e) => { fingers.set(e.pointerId, [e.clientX, e.clientY]); moved = 0; spread = 0; cv.setPointerCapture?.(e.pointerId); cv.style.cursor = "grabbing"; $("r3-tip").hidden = true; });
  cv.addEventListener("pointermove", (e) => {
    const from = fingers.get(e.pointerId);
    if (!from) { hover(e); return; }
    const dx = e.clientX - from[0], dy = e.clientY - from[1];
    fingers.set(e.pointerId, [e.clientX, e.clientY]);
    moved += Math.abs(dx) + Math.abs(dy);
    if (fingers.size === 2) {
      const [a, b] = [...fingers.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]);
      if (spread) zoom(d / spread);
      spread = d;
    } else if (moved > 3) turn(dx, dy);
  });
  const up = (e) => { fingers.delete(e.pointerId); spread = 0; if (!fingers.size) cv.style.cursor = "grab"; };
  cv.addEventListener("pointerup", (e) => { const click = fingers.size === 1 && moved <= 3; up(e); if (click) pick(e); });
  cv.addEventListener("pointercancel", up);
  cv.addEventListener("pointerleave", () => { $("r3-tip").hidden = true; });
  // The wheel scrolls the page until the view is clicked, so nobody gets stuck.
  cv.addEventListener("wheel", (e) => {
    if (document.activeElement !== cv && !e.ctrlKey) return;
    e.preventDefault(); zoom(Math.exp(-e.deltaY * 0.0015));
  }, {passive: false});
  cv.addEventListener("keydown", (e) => {
    const k = {ArrowLeft: [-20, 0], ArrowRight: [20, 0], ArrowUp: [0, 15], ArrowDown: [0, -15]}[e.key];
    if (k) turn(...k);
    else if (e.key === "+" || e.key === "=") zoom(1.25);
    else if (e.key === "-") zoom(0.8);
    else return;
    e.preventDefault();
  });
  $("r3-in").addEventListener("click", () => zoom(1.5));
  $("r3-out").addEventListener("click", () => zoom(1 / 1.5));
  box.addEventListener("click", (e) => {
    const b = e.target.closest("[data-look]");
    if (!b) return;
    const c = cam[view];
    if (view === "space") heights(b.dataset.look === "near" ? Math.min(4, fitting()) : fitting());
    if (b.dataset.look === "near") Object.assign(c, {pitch: 22, zoom: Math.max(1, R / 62)});
    else Object.assign(c, {pitch: {tilt: view === "dome" ? 18 : 24, top: 90, side: view === "dome" ? 0 : 3}[b.dataset.look], zoom: 1, yaw: b.dataset.look === "top" ? 0 : c.yaw});
    draw(true);
  });

  // ---- one point ----
  function nearest(e) {
    if (!M || view !== "space") return null;
    const r = cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    let best = null, d = 144;  // within 12 px
    for (const p of pts) {
      if (!shownPoint(p)) continue;
      const s = project(p.pos);
      if (!s) continue;
      const q = (s[0] - x) ** 2 + (s[1] - y) ** 2 - (p.path === "direct" ? 0 : 6);
      if (q < d) { d = q; best = p; }
    }
    return best;
  }
  const seen = (n) => `${num(n)} ${n === 1 ? "reception" : "receptions"}`;
  const where = (p) => `${num(p.km, p.km < 20 ? 1 : 0)} km, ${Math.round(p.az)}° ${compass(p.az)}, ${num(p.alt)} m, elevation ${p.el.toFixed(1)}°`;
  let hovering = 0;
  function hover(e) {
    if (hovering) return;
    hovering = requestAnimationFrame(() => {
      hovering = 0;
      const p = nearest(e), tip = $("r3-tip"), r = cv.getBoundingClientRect();
      if (view === "dome") return domeTip(e, r);
      tip.hidden = !p;
      if (!p) return;
      tip.innerHTML = `<b>${esc(KIND[p.kind][0])}</b> on ${esc(p.device)}<br>${where(p)}<br><span class="dot" style="background:${T.path[p.path]}"></span>${PATH_LABEL[p.path]}<br><span class="muted">${seen(p.n)} in this cell · click for the profile</span>`;
      place(tip, e.clientX - r.left, e.clientY - r.top);
    });
  }
  function place(tip, x, y) {
    tip.style.left = Math.max(0, Math.min(x + 14, cv.clientWidth - tip.offsetWidth - 4)) + "px";
    tip.style.top = Math.max(0, Math.min(y + 14, cv.clientHeight - tip.offsetHeight - 4)) + "px";
  }
  function domeTip(e, r) {
    const x = e.clientX - r.left, y = e.clientY - r.top, tip = $("r3-tip"), n = data.dome.length, edges = data.dome_edges;
    let best = null, d = 400;
    for (let i = 0; i < n; i++) for (let k = 0; k < edges.length - 1; k++) {
      const db = data.dome[i][k];
      if (db == null) continue;
      const el = (Math.max(0, edges[k]) + edges[k + 1]) / 2, s = project(ball((i + 0.5) * 360 / n, el, radius(db)));
      if (!s) continue;
      const q = (s[0] - x) ** 2 + (s[1] - y) ** 2 + 40 * s[2] * s[2];  // the near side first
      if (q < d) { d = q; best = [i, k, db]; }
    }
    tip.hidden = !best;
    if (!best) return;
    const [i, k, db] = best, step = 360 / n;
    tip.innerHTML = `<b>${i * step}-${(i + 1) * step}° ${compass((i + 0.5) * step)}</b>, elevation ${edges[k] < 0 ? "below" : `${edges[k]}° to`} ${edges[k + 1]}°<br>${db > 0 ? "+" : ""}${db.toFixed(1)} dB against the usual level`;
    place(tip, x, y);
  }
  let ticket = 0;
  function pick(e) { cv.focus({preventScroll: true}); choose(nearest(e)); }
  async function choose(p) {
    chosen = p; report = null;
    const mine = ++ticket;
    points(); draw(); pointCard();
    if (!p) return;
    const q = new URLSearchParams({lat: p.lat, lon: p.lon, kind: p.kind, device: p.device});
    if (p.path !== "unknown") q.set("alt", p.alt);
    try {
      const r = await api(`/api/reception/path?${q}`);
      report = r.ok ? await r.json() : {error: await detail(r)};
    } catch { report = {error: "The box did not answer."}; }
    if (mine !== ticket) return;
    if (gl) { points(); draw(); }
    pointCard();
  }
  function verdict(p, r) {
    const bent = r.ways.find((x) => x.way === "bent over the terrain"), refl = r.ways.find((x) => x.way.startsWith("reflected")), best = r.ways[0];
    if (r.line_of_sight) return `In direct sight: the closest terrain, ${num(r.worst_km, 1)} km away, stays ${num(Math.abs(r.clearance_m))} m below the line${r.fresnel < 0.6 ? ", close enough to cost a little signal" : ""}.`;
    const text = `Not in direct sight: the terrain ${num(r.worst_km, 1)} km away stands ${num(Math.abs(r.clearance_m))} m above the line. `;
    const m = p.lost == null ? null : Math.max(0, p.lost);
    if (m == null) return text + (best.way === "bent over the terrain" ? `Bending over it costs about ${num(best.extra_db)} dB more than free space, the cheapest way here.` : `The cheapest way here in the terrain model: ${best.way}, about ${num(best.extra_db)} dB more than free space.`);
    const took = text + `The signal lost about ${num(m)} dB on top of free space. `;
    if (bent && bent.extra_db <= m + 10) return took + `Bending over the ridge explains that (${num(bent.extra_db)} dB in the model).`;
    if (refl && refl.extra_db <= m + 10) return took + `Bending would have cost ${num(bent.extra_db)} dB; a reflection off the slopes below fits (${num(refl.extra_db)} dB in the model).`;
    return took + `Bending would have cost ${num(bent.extra_db)} dB, so it came another way${refl ? `, and better than the ${num(refl.extra_db)} dB the model expects from rough slopes` : ""}: a smooth rock face, a building or another aircraft can reflect that well, and a layer of warm air can carry signals over a ridge.`;
  }
  function pointCard() {
    const el = $("r3-point"), p = chosen;
    if (!p) { el.innerHTML = `<div class="empty">Click a point for the terrain on its way here: direct, bent over a ridge, or reflected.</div>`; return; }
    const head = `<h3>${esc(KIND[p.kind][0])} on ${esc(p.device)} <span class="sub">${where(p)} · ${seen(p.n)}, last ${sdrbox.when(p.ts)}</span></h3>`;
    if (!report) { el.innerHTML = head + `<div class="empty">Reading the terrain on the way…</div>`; return; }
    if (report.error || !report.profile) { el.innerHTML = head + `<div class="empty">${esc(report.error || "This recorded demo has no profile for it.")}</div>`; return; }
    const r = report;
    const faces = r.faces.length ? `<details><summary>Slopes both ends can see <span class="muted">(${r.faces.length} strongest)</span></summary><table><tr><th>Distance</th><th>Direction</th><th>Height</th><th>Detour</th><th>Loss against direct</th></tr>${r.faces.map((f) =>
      `<tr><td>${num(f.km, 1)} km</td><td>${Math.round(f.azimuth)}° ${compass(f.azimuth)}</td><td>${num(f.height_m)} m</td><td>${num(f.longer_km, 1)} km</td><td>${num(f.extra_db)} dB</td></tr>`).join("")}</table></details>` : "";
    el.innerHTML = head + `<p class="small" style="margin:4px 0" id="r3-verdict">${esc(verdict(p, r))}</p>${profile(p, r)}
      <div class="small"><table style="width:auto"><tr><th>Way here (terrain model)</th><th>Loss over free space</th></tr>${r.ways.map((w) => `<tr><td>${esc(w.way)}</td><td>${w.extra_db <= 0.05 ? "none" : num(w.extra_db) + " dB"}</td></tr>`).join("")}${p.lost == null ? "" : `<tr><td><b>measured</b></td><td><b>${num(Math.max(0, p.lost))} dB</b></td></tr>`}</table>${faces}</div>`;
  }
  // Heights along the way, the Earth's curve put under them, so the line of
  // sight is straight.
  function profile(p, r) {
    const W = Math.max(300, Math.min(900, $("r3-point").clientWidth || 640)), H = 220, L = 46, B = 26, top = 8, D = r.km, X = (km) => L + (W - L - 8) * km / D;
    const bulge = (km) => km * (D - km) / (2 * KR) * 1000;
    const g = r.profile.km.map((km, i) => [km, r.profile.ground_m[i] + bulge(km)]);
    const line = (km) => r.antenna_m + (r.target_m - r.antenna_m) * km / D;
    const lo = Math.min(...g.map((q) => q[1])), hi = Math.max(r.target_m, r.antenna_m, ...g.map((q) => q[1]));
    const pad = Math.max(20, (hi - lo) * 0.08), Y = (m) => top + (H - B - top) * (1 - (m - lo + pad * 0.3) / (hi - lo + pad * 1.3));
    const f1 = (km) => 0.6 * Math.sqrt(299.792458 / (r.freq / 1e6) * km * 1000 * (D - km) / D);
    const steps = [...Array(41).keys()].map((k) => D * k / 40);
    const zone = steps.map((k) => `${X(k).toFixed(1)},${Y(line(k) + f1(k)).toFixed(1)}`).concat(steps.reverse().map((k) => `${X(k).toFixed(1)},${Y(line(k) - f1(k)).toFixed(1)}`)).join(" ");
    const nice = (span) => { const e = 10 ** Math.floor(Math.log10(span)); return [1, 2, 5, 10].map((m) => m * e).find((s) => span / s <= 4) || 10 * e; };
    const edges = [];  // ridges close together: one mark, their losses added
    for (const e of r.edges.slice().sort((a, b) => a.km - b.km)) {
      const near = edges.at(-1);
      if (near && e.km - near.km < D * 0.12) near.db += e.db; else edges.push({...e});
    }
    const ys = nice(hi - lo + pad), xs = nice(D), c = T.path[p.path];
    let ticks = "";
    for (let m = Math.ceil(lo / ys) * ys; m <= hi + pad; m += ys) ticks += `<line x1="${L}" x2="${W - 8}" y1="${Y(m)}" y2="${Y(m)}" stroke="${T.line}"/><text x="${L - 5}" y="${Y(m) + 4}" text-anchor="end">${num(m)}</text>`;
    for (let k = 0; k <= D; k += xs) ticks += `<text x="${X(k)}" y="${H - 8}" text-anchor="middle">${num(k, xs < 1 ? 1 : 0)}${k + xs > D ? " km" : ""}</text>`;
    return `<svg viewBox="0 0 ${W} ${H}" id="r3-profile" role="img" aria-label="Elevation profile to the point: terrain, line of sight and the first Fresnel zone" style="width:100%;height:auto;font-size:11px;fill:${T.muted}">${ticks}
      <polygon points="${zone}" fill="${c}" opacity=".16"/>
      <polygon points="${X(0)},${H - B} ${g.map(([k, m]) => `${X(k).toFixed(1)},${Y(m).toFixed(1)}`).join(" ")} ${X(D)},${H - B}" fill="${T.high}" opacity=".85"/>
      <line x1="${X(0)}" y1="${Y(r.antenna_m)}" x2="${X(D)}" y2="${Y(r.target_m)}" stroke="${c}" stroke-width="2"/>
      ${edges.map((e) => `<line x1="${X(e.km)}" x2="${X(e.km)}" y1="${top + 12}" y2="${H - B}" stroke="${T.text}" stroke-dasharray="3 3"/><text x="${Math.max(L + 40, Math.min(W - 50, X(e.km)))}" y="${top + 8}" text-anchor="middle" fill="${T.text}">edge ${num(e.db)} dB</text>`).join("")}
      <circle cx="${X(0)}" cy="${Y(r.antenna_m)}" r="4" fill="${T.text}"/><circle cx="${X(D)}" cy="${Y(r.target_m)}" r="5" fill="${c}" stroke="${T.card}" stroke-width="2"/></svg>
      <div class="muted small">Metres above the sea, with the Earth's curve for radio (4/3) put under the terrain. Shaded: the space a signal needs free (60 % of the first Fresnel zone).</div>`;
  }

  // ---- the compass chart and the words ----
  function compassChart() {
    const el = $("r3-compass");
    if (!data.sectors.length) { el.innerHTML = `<div class="empty">Nothing received here yet.</div>`; return; }
    const S = 400, C = S / 2, far = Math.max(1, ...data.sectors.map((s) => Math.max(s.reach_km || 0, s.ideal_km || 0))), k = (C - 24) / far;
    const pt = (deg, km) => `${(C + Math.sin(deg * RAD) * km * k).toFixed(1)},${(C - Math.cos(deg * RAD) * km * k).toFixed(1)}`;
    const arc = (a, b, km) => [0, 1, 2, 3, 4].map((i) => pt(a + (b - a) * i / 4, km)).join(" ");
    const step = far > 250 ? 100 : far > 100 ? 50 : far > 40 ? 20 : 10;
    let rings = "", marks = "";
    for (let km = step; km < far * 1.02; km += step) {
      rings += `<circle cx="${C}" cy="${C}" r="${km * k}" fill="none" stroke="${T.line}"/>`;
      marks += `<text x="${C}" y="${C - km * k + 4}" text-anchor="middle" fill="${T.text}" stroke="${T.card}" stroke-width="3" paint-order="stroke">${km}</text>`;
    }
    const before = data.change ? `<polygon points="${data.change.reach_before.map((km, i) => arc(i * 10, i * 10 + 10, km || 0)).join(" ")}" fill="none" stroke="${T.muted}" stroke-width="1.5" stroke-dasharray="2 3"/>` : "";
    el.innerHTML = `<svg viewBox="0 0 ${S} ${S}" role="img" aria-label="Reach in every direction; the table Every direction holds the numbers" style="width:100%;height:auto;font-size:11px;fill:${T.muted}">${rings}
      ${data.sectors.map((s, i) => `<polygon data-i="${i}" points="${C},${C} ${arc(s.from_deg + 0.4, s.to_deg - 0.4, s.reach_km || 0)}" fill="${T.limit[s.limit]}" opacity=".75"/>`).join("")}
      <polygon points="${data.sectors.map((s) => arc(s.from_deg, s.to_deg, s.ideal_km || 0)).join(" ")}" fill="none" stroke="${T.ideal}" stroke-width="1.5" stroke-dasharray="6 4"/>${before}${marks}
      ${[["N", 0], ["E", 90], ["S", 180], ["W", 270]].map(([t, d]) => `<text x="${C + Math.sin(d * RAD) * (C - 9)}" y="${C - Math.cos(d * RAD) * (C - 9) + 4}" text-anchor="middle" style="font-weight:600;font-size:13px" fill="${T.text}">${t}</text>`).join("")}
      ${data.sectors.map((s, i) => `<polygon data-i="${i}" points="${C},${C} ${arc(s.from_deg, s.to_deg, far)}" fill="transparent" style="cursor:pointer"/>`).join("")}</svg>
      <div class="small" id="r3-ctip" hidden style="position:absolute;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:6px 8px;max-width:240px;box-shadow:0 2px 6px rgb(0 0 0 / .15);left:8px;top:8px"></div>`;
    const used = new Set(data.sectors.map((s) => s.limit));
    patch($("r3-compass-key"), Object.keys(LIMIT).filter((l) => used.has(l)).map((l) => `<span><span class="dot" style="background:${T.limit[l]}"></span>${LIMIT[l]}</span>`).join("") +
      `<span>dashed: an even antenna here</span>${data.change ? `<span>dotted: ${esc(data.change.label)}</span>` : ""}<span>km</span>`);
  }
  const compassSector = (e) => { const p = e.target.closest?.("polygon[data-i]"); return p ? data.sectors[p.dataset.i] : null; };
  $("r3-compass").addEventListener("pointermove", (e) => {
    const s = data && compassSector(e), tip = $("r3-ctip");
    if (!tip) return;
    tip.hidden = !s;
    if (s) tip.innerHTML = `<b>${s.from_deg}-${s.to_deg}° ${compass(s.from_deg + 5)}</b>: ${LIMIT[s.limit]}<br>reaches ${num(s.reach_km)} km${s.ideal_km ? `, an even antenna ${num(s.ideal_km)} km` : ""}<br>terrain rises to ${s.skyline_deg.toFixed(1)}°${s.level_db != null ? `<br>${s.level_db > 0 ? "+" : ""}${s.level_db} dB against the usual level` : ""}`;
  });
  $("r3-compass").addEventListener("pointerleave", () => { const t = $("r3-ctip"); if (t) t.hidden = true; });
  // A click turns the 3D view that way.
  $("r3-compass").addEventListener("click", (e) => { const s = data && compassSector(e); if (s) { cam[view].yaw = (s.from_deg + 5) % 360; if (cam[view].pitch > 60) cam[view].pitch = 24; draw(); } });

  function helperBox() {
    const h = data.helper, c = data.change;
    if (!h) return `<div class="empty">Start a station that hears positions (ADS-B shows an antenna best: aircraft are in every direction).</div>`;
    const big = h.even_pct == null ? "" : `<div style="display:flex;align-items:baseline;gap:8px"><b style="font-size:26px;line-height:1.1;white-space:nowrap" id="r3-even">${h.even_pct} %</b><span class="small muted">of what an antenna that hears evenly all round would cover here</span></div>`;
    const diff = c && c.even_before != null && c.even_now != null ? `<div class="note small ${c.even_now > c.even_before ? "ok" : c.even_now < c.even_before ? "warn" : ""}" id="r3-change">Since <b>${esc(c.label)}</b>: ${c.even_before} % before, ${c.even_now} % now. ${c.better} directions reach further, ${c.worse} less far.</div>` : "";
    const tips = h.even_pct == null ? h.tips : h.tips.slice(data.judged.antenna.pattern === "omni" ? 1 : 0);  // the first one says the same as the number
    return `${big}${diff}<ul class="small" style="margin:8px 0;padding-left:18px">${tips.map((t) => `<li style="margin:3px 0">${esc(t)}</li>`).join("")}</ul>`;
  }
  function pathsBox() {
    const sums = {direct: 0, edge: 0, beyond: 0, unknown: 0};
    for (const s of data.sources) for (const k in sums) sums[k] += s.paths[k];
    const all = Object.values(sums).reduce((a, b) => a + b, 0);
    if (!all) return `<div class="empty">No receptions in this period.</div>`;
    const share = (v) => (v && v / all < 0.001 ? "< 0.1" : (100 * v / all).toFixed(1));
    const row = (k) => (sums[k] ? `<tr><td><span class="dot" style="background:${T.path[k]}"></span>${PATH_LABEL[k]}</td><td style="text-align:right">${num(sums[k])}</td><td style="text-align:right">${share(sums[k])} %</td></tr>` : "");
    return `<table>${["direct", "edge", "beyond", "unknown"].map(row).join("")}</table>
      ${data.points.strong ? `<p style="margin:6px 0">${num(data.points.strong)} of those beyond the terrain were at least 10 dB stronger than bending over one ridge allows: reflected off a slope or a building, or carried by a layer of warm air. One receiver cannot tell which. <button class="link" id="r3-best">Show the clearest one</button></p>` : ""}
      ${data.terrain ? "" : `<p class="muted" style="margin:6px 0">Without terrain tiles only the smooth Earth counts as an obstacle.</p>`}`;
  }
  function table() {
    if (!data.sectors.length) return `<tr><td class="empty">Nothing received here yet.</td></tr>`;
    const col = data.change;
    return `<tr><th>Direction</th><th>Receptions</th><th>Senders</th><th>Reach</th><th>Direct reach</th><th>Even antenna</th><th>Terrain allows</th><th>Terrain rises to</th><th>Level</th>${col ? "<th>Against the setup before</th>" : ""}<th>What limits it</th></tr>` + data.sectors.map((s, i) =>
      `<tr><td>${s.from_deg}-${s.to_deg}° ${compass(s.from_deg + 5)}</td><td>${num(s.n)}</td><td>${s.targets >= 250 ? "250+" : s.targets}</td><td>${num(s.reach_km)} km</td><td>${num(s.direct_km)} km</td><td>${num(s.ideal_km)} km</td><td>${num(s.possible_km)} km</td><td>${s.skyline_deg.toFixed(1)}°</td><td>${s.level_db == null ? "—" : (s.level_db > 0 ? "+" : "") + s.level_db + " dB"}</td>${col ? `<td>${col.by_sector_km[i] == null ? "—" : (col.by_sector_km[i] > 0 ? "+" : "") + num(col.by_sector_km[i]) + " km"}</td>` : ""}<td><span class="dot" style="background:${T.limit[s.limit]}"></span>${LIMIT[s.limit]}</td></tr>`).join("");
  }
  function legend() {
    if (view === "dome") {
      const bar = [-12, -6, 0, 6, 12].map((d) => `<span style="display:inline-block;width:18px;height:10px;background:rgb(${tint(d).map((v) => Math.round(v * 255)).join(",")})"></span>`).join("");
      return `<span>weaker than usual ${bar} stronger (±12 dB)</span><span>wire sphere: an even antenna · holes: too little heard to say</span>${data.terrain ? `<span><span class="dot" style="background:${T.high}"></span>terrain</span>` : ""}` +
        (data.sky ? `<span><span class="dot" style="background:${T.strong}"></span>GPS satellite heard</span><span><span class="dot" style="background:${T.weak}"></span>GPS satellite missed</span>` : `<span class="muted">GPS satellites appear here after a sky check in the GPS panel</span>`);
    }
    const n = {};
    for (const p of pts) n[p.path] = (n[p.path] || 0) + 1;
    const byKind = $("r3-colour").value === "kind";
    return Object.keys(PATH_LABEL).filter((k) => n[k]).map((k) => `<label><input type="checkbox" data-path="${k}" ${hidden.has(k) ? "" : "checked"}>${byKind ? "" : `<span class="dot" style="background:${T.path[k]}"></span>`}${PATH_LABEL[k]}</label>`).join("") +
      (byKind ? data.points.kinds.map((k) => `<span><span class="dot" style="background:${KIND[k][1]}"></span>${KIND[k][0]}</span>`).join("") : "") +
      ($("r3-cone").checked && data.sectors.length ? `<span class="muted">shaded: space really covered, by what limits it · dashed: an even antenna</span>` : "");
  }

  // ---- all of it ----
  function show() {
    const d = data, notes = [];
    if (d.demo) notes.push("Demo mode: made-up receptions in a made-up landscape. The antenna stood behind a chimney, was moved 6 days ago, and a metal roof is still in the way.");
    if (d.survey) notes.push(`Survey <b>${esc(d.survey.name)}</b>: only what it heard. <button class="link" id="r3-leave">Back to the long history</button>`);
    if (d.collecting.note) notes.push(esc(d.collecting.note));
    if (d.terrain_note) notes.push(`${esc(d.terrain_note)}${$("rm-terrain-tools") ? ' <a href="#rm-terrain-tools">Terrain tiles</a>' : ""}`);
    patch($("r3-notes"), notes.map((n) => `<div class="muted">${n}</div>`).join(""));
    const opts = (el, list, now) => patch($(el), list.map(([v, l]) => `<option value="${esc(String(v))}"${String(v) === String(now) ? " selected" : ""}>${esc(l)}</option>`).join(""));
    if (!asked.includes("kind=") && !asked.includes("device=")) {
      const kinds = [...new Set(d.sources.map((s) => s.kind))], devices = [...new Set(d.sources.map((s) => s.device))];
      opts("r3-kind", [["", "all"], ...kinds.map((k) => [k, KIND[k][0]])], $("r3-kind").value);
      opts("r3-device", [["", "all"], ...devices.map((x) => [x, x])], $("r3-device").value);
    }
    const day = (t) => (t ? new Date(t * 1000).toLocaleDateString() : "");
    opts("r3-setup", [...(survey ? [["survey", `Survey: ${survey.name}`]] : []), ...d.setups.slice().reverse().map((s, i) => [s.id, `${s.label}${i === 0 ? " (now)" : ""}${s.started ? ` · since ${day(s.started)}` : ""}`])], survey ? "survey" : d.setup ?? "");
    patch($("r3-state"), d.collecting.caught_up ? `${num(d.sources.reduce((a, s) => a + s.receptions, 0))} receptions` : "Reading the stored decodes…");
    patch($("r3-judged"), d.judged ? `${esc(KIND[d.judged.kind][0].toLowerCase())} on ${esc(d.judged.device)}, antenna ${num(d.antenna_m)} m up` : "");
    compassChart();
    patch($("r3-helper"), helperBox());
    patch($("r3-paths"), pathsBox());
    patch($("r3-table"), table());
    patch($("r3-legend"), legend());
    $("r3-near").hidden = view === "dome" || !d.terrain;
    for (const id of ["r3-stretch-box", "r3-colour-box", "r3-cone-box", "r3-map-box"]) $(id).hidden = view === "dome";
    if (!(basemap && basemap.enabled)) $("r3-map-box").hidden = true;
    patch($("r3-attrib"), view === "space" && basemap && basemap.enabled && $("r3-map").checked && basemap.attribution ? "Map " + basemap.attribution : "");
    $("r3-space").setAttribute("aria-pressed", view === "space"); $("r3-dome").setAttribute("aria-pressed", view === "dome");
    for (const id of ["r3-space", "r3-dome"]) $(id).classList.toggle("primary", $(id).getAttribute("aria-pressed") === "true");
    $("r3-new").disabled = $("r3-restart").disabled = !!window.SDRBOX_REPLAY;
  }
  function unpack() {
    const f = Object.fromEntries(data.points.fields.map((n, i) => [n, i])), order = {direct: 0, unknown: 1, edge: 2, beyond: 3}, paths = data.points.paths;
    pts = data.points.rows.map((r) => ({lat: r[f.lat], lon: r[f.lon], alt: r[f.alt_m], km: r[f.km], az: r[f.azimuth], el: r[f.elevation], n: r[f.n], kind: data.points.kinds[r[f.kind]], device: data.points.devices[r[f.device]], path: paths[r[f.path]], lost: r[f.lost_db], better: r[f.stronger_db], ts: r[f.ts],
      pos: at(r[f.azimuth], r[f.km], (r[f.alt_m] - eye()) / 1000 - drop(r[f.km]))})).sort((a, b) => order[a.path] - order[b.path]);
  }
  let loads = 0;
  async function load() {
    last = Date.now();
    const mine = ++loads, q = new URLSearchParams({days: $("r3-days").value});
    if ($("r3-kind").value) q.set("kind", $("r3-kind").value);
    if ($("r3-device").value) q.set("device", $("r3-device").value);
    if (survey) q.set("survey", survey.id);
    else if (data && $("r3-setup").value && Number($("r3-setup").value) !== data.setups.at(-1)?.id) q.set("setup", $("r3-setup").value);
    const r = await api(`/api/reception?${q}`);
    if (mine !== loads) return;
    if (!r.ok) {
      error(await detail(r));
      if (!data) parts(false);
      return;
    }
    const next = await r.json();
    if (mine !== loads || !next) return;
    if (!next.points) {
      data = null; parts(false); error("");
      patch($("r3-notes"), `<div class="muted">${esc(next.note)} <a href="#p-rf-map">RF map</a></div>`);
      return;
    }
    error(""); parts(true);
    const moved3 = !data || data.home.lat !== next.home.lat || data.home.lon !== next.home.lon;
    asked = q.toString(); data = next;
    unpack();
    if (chosen) chosen = pts.find((p) => p.lat === chosen.lat && p.lon === chosen.lon && p.kind === chosen.kind && p.device === chosen.device) || null;
    if (!chosen) { report = null; pointCard(); }
    show(); draw(true);
    if (moved3 || !site || (!site.terrain && data.terrain)) {
      const s = await api("/api/reception/site");
      if (s.ok) { site = await s.json(); unpack(); draw(true); }
    }
    if (basemap === null) {
      try { basemap = await (await api("/api/basemap")).json(); } catch { basemap = {enabled: false}; }
      show(); draw(true);
    }
  }
  function parts(on) { for (const id of ["r3-controls", "r3-body", "r3-every", "r3-manage"]) $(id).hidden = !on; }
  const fail = (e) => { if (e.message !== "login required") error("The box did not answer: " + e.message); };
  const reload = () => load().catch(fail);
  for (const id of ["r3-days", "r3-kind", "r3-device"]) $(id).addEventListener("change", reload);
  $("r3-setup").addEventListener("change", () => { if ($("r3-setup").value !== "survey") survey = null; reload(); });
  function look(v) { view = v; $("r3-tip").hidden = true; if (data) show(); draw(); }
  $("r3-space").addEventListener("click", () => look("space"));
  $("r3-dome").addEventListener("click", () => look("dome"));
  $("r3-stretch").addEventListener("input", () => { heights(Number($("r3-stretch").value)); draw(true); });
  $("r3-colour").addEventListener("change", () => { show(); if (gl) points(); draw(); });
  $("r3-cone").addEventListener("change", () => { show(); draw(); });
  $("r3-map").addEventListener("change", () => { show(); draw(true); });
  $("r3-legend").addEventListener("change", (e) => {
    const k = e.target.dataset.path;
    if (!k) return;
    if (e.target.checked) hidden.delete(k); else hidden.add(k);
    if (gl) points();
    draw();
  });
  box.addEventListener("click", (e) => {
    if (e.target.id === "r3-leave") { survey = null; $("r3-setup").value = ""; reload(); }
    if (e.target.id === "r3-best") {
      const p = pts.filter((q) => q.path === "beyond" && q.better != null).reduce((a, b) => (a && a.better >= b.better ? a : b), null);
      if (!p) return;
      Object.assign(cam.space, {yaw: (p.az + 40) % 360, pitch: 20, zoom: Math.max(1, Math.min(20, R / (1.5 * p.km)))});  // the ray from its side
      look("space"); choose(p); $("r3-stage").scrollIntoView({block: "nearest"});
    }
  });
  async function send(btn, url, json) {
    const done = sdrbox.running(btn, "Working");
    try {
      const r = await api(url, {method: "POST", json});
      if (!r.ok) { error(await detail(r)); return; }
      error(""); survey = null; $("r3-setup").value = "";
      await load();
    } catch (e) { fail(e); } finally { done(); }
  }
  $("r3-new").addEventListener("click", async () => { await send($("r3-new"), "/api/reception/setup", {label: $("r3-label").value}); $("r3-label").value = ""; });
  let sure = 0;
  $("r3-restart").addEventListener("click", () => {
    if (Date.now() - sure > 5000) { sure = Date.now(); $("r3-restart").textContent = "Click again to forget and read again"; setTimeout(() => { $("r3-restart").textContent = "Read the stored decodes again"; }, 5000); return; }
    sure = 0; $("r3-restart").textContent = "Read the stored decodes again";
    send($("r3-restart"), "/api/reception/restart", {});
  });
  // "Show in 3D" on a finished survey (survey.js).
  addEventListener("sdrbox-reception", (e) => {
    survey = e.detail; box.classList.remove("folded");
    box.scrollIntoView({block: "start"});
    reload();
  });

  // Once, then every 2 min; every 5 s while the first decodes are being read.
  sdrbox.panels.push({ render() {
    const wait = !data ? 15000 : data.collecting.caught_up || data.collecting.note ? 120000 : 5000;
    if (Date.now() - last > wait) return load().catch(fail);
  } });
})();
