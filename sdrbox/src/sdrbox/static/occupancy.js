// Band occupancy: which channels of a band are in use, at which hours (sdrbox/occupancy.py).
// A heat map with the frequency across and time down, two ways: the hours of the day, all
// days together, and every hour in turn, the newest on top as in the waterfall. Brightness
// says how much, never a hue. Hatched is where nobody listened: that is not silence.
// Hover, tap or the arrow keys read one channel at one time; below it the busiest channels.
(() => {
  const {api, esc} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Band occupancy <span class="sub">which channels are in use, at which hours, over days, receive only</span></h2>
    <div class="card" id="oc-card" style="overflow-wrap:anywhere">
      <div class="err small" id="oc-err" role="alert" hidden></div>
      <div class="small" id="oc-made-up" hidden><b>Made up:</b> <span class="muted">this is the simulation. No radio heard any of it.</span></div>
      <div class="empty" id="oc-empty" hidden></div>
      <div id="oc-seen" hidden>
        <div class="row small" style="margin-top:0;align-items:center;gap:8px;flex-wrap:wrap">
          <select id="oc-band" aria-label="Radio and band" style="flex:0 1 auto;min-width:0;max-width:100%"></select>
          <select id="oc-days" aria-label="How many days" style="flex:none"><option value="1">last 24 hours</option><option value="2">last 2 days</option><option value="7" selected>last 7 days</option><option value="30">last 30 days</option><option value="90">last 90 days</option><option value="365">last year</option></select>
          <select id="oc-view" aria-label="View" style="flex:none"><option value="by_hour">hour of the day</option><option value="over_days">every hour in turn</option></select>
        </div>
        <div class="muted small" id="oc-says"></div>
        <div id="oc-wrap" style="position:relative;margin-top:8px">
          <canvas id="oc-map" tabindex="0" role="img" style="display:block;width:100%;touch-action:pan-y;cursor:crosshair"></canvas>
          <div id="oc-mark" hidden style="position:absolute;pointer-events:none;border:2px solid var(--text);outline:1px solid var(--card);border-radius:2px"></div>
        </div>
        <div class="small" id="oc-read" role="status" style="min-height:2.9em;margin-top:4px"></div>
        <div class="muted small" id="oc-legend" style="display:flex;flex-wrap:wrap;gap:4px 14px;align-items:center"></div>
        <h3>Busiest channels <span class="sub" id="oc-busy-sub"></span></h3>
        <table id="oc-busy" style="overflow-wrap:normal" aria-label="Busiest channels"></table>
      </div>
      <h3>Measure</h3>
      <div id="oc-running" class="small"></div>
      <div class="row small" style="align-items:center;gap:8px;flex-wrap:wrap">
        <select id="oc-radio" aria-label="Radio" style="flex:0 1 auto;min-width:9em"></select>
        <select id="oc-choice" aria-label="Band to measure" style="flex:0 1 auto;width:170px"></select>
        <label>MHz <input id="oc-low" type="number" step="any" min="0" aria-label="From, MHz" style="width:90px"></label>
        <label>to <input id="oc-high" type="number" step="any" min="0" aria-label="To, MHz" style="width:90px"></label>
        <button class="primary" id="oc-start" disabled>Start</button>
      </div>
      <div class="muted small" id="oc-hint"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("oc-" + id);
  const NOBODY = 255, FULL = 200, LEFT = 52, FOOT = 20, STEPS = 24;
  const mhz = (f, digits = 4) => (f / 1e6).toFixed(digits);
  const short = (f) => String(Number((f / 1e6).toFixed(4)));
  let data = null, last = 0, busy = false, chosen = false, place = null, cells = [], groups = [], at = null;

  const percent = (x) => (x > 0 && x < 0.01 ? "under 1\u00a0%" : `${Math.round(x * 100)}\u00a0%`);
  const bandOf = (id) => data.bands.find((b) => b.id === id);
  const name = (b) => `${b.radio}: ${short(b.first_hz)}-${short(b.first_hz + (b.channels - 1) * b.step_hz)} MHz`;
  const clock = (h) => `${String(h % 24).padStart(2, "0")}:00`;

  // -- the map -------------------------------------------------------------------------------

  const DAY = 86400;
  const date = (t, more) => new Date(t * 1000).toLocaleDateString(undefined, {day: "numeric", month: "short", ...more});
  // A day is named by its middle: the box may live in another time zone.
  function when(k) {
    if ($("view").value === "by_hour") return `${clock(k)} to ${clock(k + 1)}`;
    const start = data.starts[k], end = data.starts[k + 1] ?? data.until, hour = (t) => new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    if (data.step_h >= 168) return `${date(start + DAY / 2)} to ${date(end - DAY / 2)}`;
    const day = date(Math.min(start + (data.step_h >= 24 ? DAY / 2 : 0), end - 1), {weekday: "short"});
    return data.step_h >= 24 ? day : `${day}, ${hour(start)} to ${hour(end)}`;
  }

  // From nothing to always in use. The square root keeps a channel used 2 % of the time in sight.
  function shades() {
    const css = getComputedStyle(document.documentElement), read = (v) => css.getPropertyValue(v).trim();
    const g = document.createElement("canvas").getContext("2d", {willReadFrequently: true});
    const rgb = (colour) => { g.fillStyle = colour; g.fillRect(0, 0, 1, 1); return [...g.getImageData(0, 0, 1, 1).data].slice(0, 3); };
    const none = rgb(read("--bg")), full = {light: [12, 34, 92], dark: [226, 236, 255], night: [255, 255, 255]}[sdrboxTheme.now];
    const mid = {light: [86, 134, 226], dark: [70, 112, 200], night: [120, 120, 120]}[sdrboxTheme.now];
    const mix = (a, b, x) => a.map((v, i) => Math.round(v + (b[i] - v) * x));
    const table = Array.from({length: FULL + 1}, (_, s) => {
      const x = Math.sqrt(s / FULL);
      if (!s) return none;
      const y = 0.12 + 0.88 * x;
      return y < 0.5 ? mix(none, mid, y * 2) : mix(mid, full, y * 2 - 1);
    });
    return {table, text: read("--muted"), line: read("--line"), card: read("--card")};
  }

  const colour = (c) => `rgb(${c.join(" ")})`;

  function hatch(g, theme) {
    const p = document.createElement("canvas");
    p.width = p.height = 6;
    const c = p.getContext("2d");
    c.strokeStyle = theme.text;
    c.globalAlpha = 0.45;
    c.beginPath();
    for (const d of [-6, 0, 6]) { c.moveTo(d, 6); c.lineTo(d + 6, 0); }
    c.stroke();
    return g.createPattern(p, "repeat");
  }

  // A column is at least three pixels wide, and shows the busiest of its channels.
  function draw() {
    const map = $("map"), W = Math.floor($("wrap").clientWidth);
    if (!data?.band || !W || W <= LEFT + 40) return;
    const band = bandOf(data.band), view = data[$("view").value], over = $("view").value === "over_days";
    cells = view.rows.map((r) => Uint8Array.from(atob(r), (c) => c.charCodeAt(0)));
    const n = cells.length, row = Math.max(2, Math.min(16, Math.floor(460 / n))), H = n * row, n0 = band.channels;
    const dpr = Math.min(2, window.devicePixelRatio || 1), wide = W - LEFT - 1, theme = shades();
    place = {W, H, row, wide, n, step: wide / n0, over};
    map.width = Math.round(W * dpr);
    map.height = Math.round((H + FOOT) * dpr);
    map.style.height = `${H + FOOT}px`;
    const g = map.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    const lines = hatch(g, theme), columns = Math.min(n0, Math.floor(wide / 3));
    const edge = Array.from({length: columns + 1}, (_, c) => Math.round(c * wide / columns));
    const from = Array.from({length: columns + 1}, (_, c) => Math.round(c * n0 / columns));
    groups = from;
    for (let k = 0; k < n; k++) {
      const y = (over ? n - 1 - k : k) * row, line = cells[k];
      for (let c = 0; c < columns; c++) {
        let best = NOBODY;
        for (let i = from[c]; i < from[c + 1]; i++) if (line[i] !== NOBODY && (best === NOBODY || line[i] > best)) best = line[i];
        g.fillStyle = best === NOBODY ? lines : colour(theme.table[best]);
        g.fillRect(LEFT + edge[c], y, edge[c + 1] - edge[c], row);
      }
    }
    g.strokeStyle = theme.line;
    g.strokeRect(LEFT - 0.5, 0.5, wide + 1, H - 1);
    axes(g, theme, band);
    map.setAttribute("aria-label", `${name(band)}, ${$("view").selectedOptions[0].text}: how much each channel was in use. Arrow keys read it channel by channel, the busiest are in the table below.`);
    legend(theme);
    mark();
  }

  function axes(g, theme, band) {
    const {H, row, n, over, wide, step} = place;
    g.fillStyle = theme.text;
    g.font = "11px system-ui, sans-serif";
    g.textAlign = "right";
    g.textBaseline = "middle";
    let free = -1;
    const label = (text, y) => { if (y >= free && y > 4 && y < H - 3) { g.fillText(text, LEFT - 6, y); free = y + 24; } };
    if (!over) {
      for (let h = 0; h < 24; h += 3) label(clock(h), (h + 0.5) * row);
    } else {
      // The first row of each day, week or month.
      const unit = (t) => { const d = new Date((t + (data.step_h >= 24 ? DAY / 2 : 0)) * 1000); return data.step_h >= 168 ? d.getMonth() : d.getDate(); };
      if (n <= 30) for (let k = n - 1; k >= 0; k -= 3) label(new Date(data.starts[k] * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", hour12: false}), (n - 1 - k + 0.5) * row);
      else for (let k = n - 1; k > 0; k--) if (unit(data.starts[k]) !== unit(data.starts[k - 1])) label(date(data.starts[k] + (data.step_h >= 24 ? DAY / 2 : 0)), (n - k) * row - 6);
    }
    g.textAlign = "center";
    g.textBaseline = "alphabetic";
    const low = band.first_hz - band.step_hz / 2, high = low + band.channels * band.step_hz;
    for (const f of sdrbox.spectrumMath.ticks(low, high, Math.max(5, Math.floor(wide / 90)))) {
      const x = LEFT + (f - low) / band.step_hz * step;
      g.fillRect(Math.round(x), H, 1, 4);
      g.fillText(short(f), x, H + 16);
    }
    g.textAlign = "right";
    g.fillText("MHz", LEFT - 6, H + 16);
  }

  function legend(theme) {
    const key = (css, text) => `<span style="display:inline-flex;align-items:center;gap:5px"><span style="width:18px;height:12px;border:1px solid var(--line);${css}"></span>${text}</span>`;
    const ramp = Array.from({length: STEPS + 1}, (_, k) => colour(theme.table[Math.max(1, Math.round(FULL * (k / STEPS) ** 2))])).join(",");
    $("legend").innerHTML = key(`background:${colour(theme.table[0])}`, "silent") +
      `<span style="display:inline-flex;align-items:center;gap:5px;white-space:nowrap">1 %<span id="oc-ramp" style="width:120px;height:12px;border:1px solid var(--line);background:linear-gradient(90deg,${ramp})"></span>100 % (middle: 25 %)</span>` +
      key("background:repeating-linear-gradient(135deg,var(--muted) 0 1px,transparent 1px 4px)", "nobody listened");
  }

  // -- reading one channel at one time --------------------------------------------------------

  function mark() {
    $("mark").hidden = !at || !place;
    const band = bandOf(data.band);
    if (!at) {
      $("read").textContent = "Point at the map or tap it to read a channel. With the keyboard: the arrow keys, Page up and Page down for bigger steps.";
      $("read").classList.add("muted");
      return;
    }
    at.k = Math.min(at.k, place.n - 1);
    at.i = Math.min(at.i, band.channels - 1);
    const {k, i} = at, view = data[$("view").value], cell = cells[k][i], y = (place.over ? place.n - 1 - k : k) * place.row, w = Math.max(6, place.step + 2), h = Math.max(6, place.row + 2);
    Object.assign($("mark").style, {left: `${LEFT + (i + 0.5) * place.step - w / 2}px`, top: `${y + place.row / 2 - h / 2}px`, width: `${w}px`, height: `${h}px`});
    const hours = view.listened_s[k] / 3600;
    const says = cell === NOBODY ? "nobody listened" : !cell ? "silent" : `in use ${percent(cell === 1 ? 0.005 : cell / FULL)} of the time`;
    $("read").classList.remove("muted");
    $("read").innerHTML = `<b>${mhz(band.first_hz + i * band.step_hz)} MHz</b>, ${esc(when(k))}: ${says}` +
      (cell === NOBODY ? "" : ` <span class="muted">(the radio measured for ${hours < 1.95 ? `${Math.max(1, Math.round(hours * 60))} min` : `${Math.round(hours)} h`})</span>`);
  }

  // Several channels in one column of pixels: the pointer reads the busiest of them, as drawn.
  function under(e) {
    if (!place) return;
    const r = $("map").getBoundingClientRect(), x = e.clientX - r.left - LEFT, y = e.clientY - r.top;
    if (x < 0 || y < 0 || y >= place.H || x >= place.wide) return;
    const k = Math.floor(y / place.row), row = place.over ? place.n - 1 - k : k, c = Math.min(groups.length - 2, Math.floor(x / place.wide * (groups.length - 1)));
    let i = groups[c];
    for (let j = i; j < groups[c + 1]; j++) if (cells[row][j] !== NOBODY && (cells[row][i] === NOBODY || cells[row][j] > cells[row][i])) i = j;
    at = {k: row, i};
    mark();
  }

  $("map").addEventListener("pointermove", under);
  $("map").addEventListener("pointerdown", under);
  $("map").addEventListener("keydown", (e) => {
    if (!place) return;
    const down = place.over ? -1 : 1, last1 = bandOf(data.band).channels - 1;
    const step = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -down], ArrowDown: [0, down], PageUp: [-10, 0], PageDown: [10, 0], Home: [-last1, 0], End: [last1, 0]}[e.key];
    if (!step || e.ctrlKey || e.metaKey || e.altKey) return;
    e.preventDefault();
    if (!at) at = {k: place.over ? place.n - 1 : 0, i: 0};
    else at = {k: Math.max(0, Math.min(place.n - 1, at.k + step[1])), i: Math.max(0, Math.min(last1, at.i + step[0]))};
    mark();
  });

  // -- words, table and form ---------------------------------------------------------------------

  function words() {
    const band = bandOf(data.band), rows = data.over_days.listened_s, heard = rows.reduce((a, b) => a + b, 0) / 3600, days = Number($("days").value);
    const text = [`${band.channels} channels of ${short(band.step_hz * 1000)} kHz.`,
      heard ? `The radio measured for ${heard < 1.95 ? `${Math.round(heard * 60)} min` : `${Math.round(heard)} h`} of ${Math.round(days * 24)} h.` : "Nobody listened in this time."];
    if ($("view").value === "by_hour") text.push("All days together, by the clock of the box.");
    else if (data.step_h > 1) text.push(`One row is ${data.step_h === 24 ? "a day" : data.step_h > 24 ? "a week" : `${data.step_h} hours`}, the newest on top.`);
    else text.push("One row is an hour, the newest on top.");
    $("says").textContent = text.join(" ");
    const changed = [data.gains.length > 1 ? "gain" : "", data.thresholds.length > 1 ? "threshold" : ""].filter(Boolean).join(" and the ");
    if (changed) $("says").append(Object.assign(document.createElement("div"), {className: "warn-text", textContent: `The ${changed} changed in this time: the days do not compare well.`}));
  }

  function table() {
    const rows = data.busiest;
    $("busy-sub").textContent = rows.length ? $("days").selectedOptions[0].text : "";
    sdrbox.table($("busy"), ["MHz", "In use", "Over the noise", "Busiest hour", "Last in use"],
      rows.map((r) => [mhz(r.hz), percent(r.share), `${r.level_db} dB`, `${clock(r.hour)} (${percent(r.hour_share)})`, date(r.last, {hour: "2-digit", minute: "2-digit"})]));
    if (!rows.length) $("busy").innerHTML = '<tr><td class="empty">No channel was in use.</td></tr>';
  }

  function controls() {
    const radio = data.radios.find((r) => r.name === $("radio").value), low = Number($("low").value) * 1e6, high = Number($("high").value) * 1e6;
    for (const o of $("choice").querySelectorAll("option[value]:not([value=''])")) {
      const b = data.choices.find((x) => x.id === o.value);
      o.disabled = !radio || !b || !radio.ranges.some(([a, z]) => a <= b.start && b.stop <= z);
    }
    $("start").disabled = busy || !radio || !!radio.why || !(high > low && low > 0);
    const own = data.running.some((r) => r.radio === radio?.name);
    $("start").textContent = own ? "Start again" : "Start";
    $("hint").textContent = (radio?.now && !own ? `Starting takes ${radio.name} from ${radio.now}. ` : "") +
      "It listens until you stop it. For every night, or beside other stations: a schedule in the stations file (docs/band-occupancy.md).";
  }

  function form() {
    sdrbox.patch($("radio"), data.radios.map((r) => `<option value="${esc(r.name)}" ${r.why ? "disabled" : ""} title="${esc(r.why || "")}">${esc(r.name)}${r.why ? ` (${esc(r.why)})` : ""}</option>`).join(""));
    if (!chosen || $("radio").selectedOptions[0]?.disabled) $("radio").value = (data.radios.find((r) => !r.why && !r.now) || data.radios.find((r) => !r.why))?.name ?? "";
    chosen = !!$("radio").value;
    if (!$("choice").options.length) {
      const kinds = [...new Set(data.choices.map((b) => b.group))];
      $("choice").innerHTML = '<option value="">Band…</option>' + kinds.map((k) => `<optgroup label="${esc(k)}">` +
        data.choices.filter((b) => b.group === k).map((b) => `<option value="${esc(b.id)}">${esc(b.label)}</option>`).join("") + "</optgroup>").join("");
    }
    $("running").replaceChildren(...data.running.map((r) => {
      const line = document.createElement("div"), dot = document.createElement("span"), stop = document.createElement("button");
      line.className = "row";
      line.style.cssText = "align-items:center;gap:8px;margin:0 0 6px";
      dot.className = "dot " + (r.state === "running" ? "ok" : "warn");
      const [a, z] = r.span.split(":").map(Number);
      const text = document.createElement("span");
      text.append(dot, `${r.radio} measures ${a && z ? `${short(a)}-${short(z)} MHz` : r.span}${r.state === "running" ? "" : ` (${r.state})`}. The map takes in what it hears every minute.`);
      stop.textContent = "Stop";
      stop.setAttribute("aria-label", `Stop ${r.station}`);
      stop.onclick = () => act(stop, "Stopping", `/api/stations/${encodeURIComponent(r.station)}/stop`);
      line.append(text, stop);
      return line;
    }));
    controls();
  }

  function show() {
    const seen = !!data.band;
    $("made-up").hidden = !data.made_up;
    $("seen").hidden = !seen;
    $("empty").hidden = seen;
    $("empty").textContent = !data.store ? "The message store is off (--no-store): occupancy is not kept."
      : data.running.length ? "Measuring. The first numbers come after a minute."
      : "Nothing measured yet. Pick a radio and a band below and press Start: after a day you see which channels are busy, and when.";
    if (data.note) { $("err").textContent = `Not taken: ${data.note}`; $("err").hidden = false; }
    form();
    if (!seen) return;
    sdrbox.patch($("band"), data.bands.map((b) => `<option value="${esc(b.id)}">${esc(name(b))}</option>`).join(""));
    $("band").value = data.band;
    words();
    table();
    draw();
  }

  const asked = () => "days=" + $("days").value + ($("band").value ? `&band=${encodeURIComponent($("band").value)}` : "");

  async function load() {
    last = Date.now();
    const ask = asked(), r = await api("/api/occupancy?" + ask);
    if (ask !== asked()) return;  // another choice meanwhile: its answer is on the way
    if (r.status === 404 && $("band").value) { $("band").replaceChildren(); return load(); }
    if (!r.ok) return;
    const res = await r.json();
    if (ask !== asked()) return;
    if (at && data?.starts && res.starts && $("view").value === "over_days") {  // the same time, in a row that may have moved
      const t = data.starts[at.k], k = res.starts.findLastIndex((s) => s <= t);
      at = k < 0 ? null : {...at, k};
    }
    data = res;
    show();
  }

  async function act(button, label, path, json) {
    busy = true;
    $("err").hidden = true;
    const done = sdrbox.running(button, label);
    try {
      const r = await api(path, {method: "POST", json});
      const res = await r.json();
      if (!r.ok) throw new Error(res.detail || r.statusText);
    } catch (error) {
      if (error.message !== "login required") { $("err").textContent = error.message; $("err").hidden = false; }
    } finally {
      busy = false;
      done();
    }
    await load();
  }

  $("start").onclick = () => act($("start"), "Starting", "/api/occupancy/start",
    {radio: $("radio").value, low: Math.round(Number($("low").value) * 1e6), high: Math.round(Number($("high").value) * 1e6)});
  $("choice").onchange = () => {
    const b = data.choices.find((x) => x.id === $("choice").value);
    if (b) { $("low").value = short(b.start); $("high").value = short(b.stop); }
    controls();
  };
  $("low").oninput = $("high").oninput = () => { $("choice").value = ""; controls(); };
  $("radio").onchange = () => { chosen = true; controls(); };
  $("band").onchange = () => { at = null; return load(); };
  $("days").onchange = () => { at = null; return load(); };
  $("view").onchange = () => { at = null; words(); draw(); };
  window.addEventListener("sdrbox-theme", draw);
  sdrboxResized(() => { if (place?.W !== Math.floor($("wrap").clientWidth)) draw(); }).observe($("wrap"));
  sdrbox.panels.push({render() { return Date.now() - last > 60000 ? load() : undefined; }});
})();
