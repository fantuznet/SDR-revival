// Invent panel: the receive-only experiments of `sdrdsp invent`. Browse the
// catalogue, run a simulated demo or a recording from the data folder, or
// start one live on a radio (a menu station "invent-<name>@<radio>", same
// lease and TX guard as any station). Live results are decoded messages, so
// they arrive with the page's live event stream.
//
// The markup is built once; live updates only touch the live area and the
// radio list (through sdrbox.patch, which leaves a select alone while it is
// in use), so menus and buttons keep working while the page updates.
(() => {
  const {esc, api, hz} = sdrbox;
  const patch = (el, html) => (sdrbox.patch ? sdrbox.patch(el, html) : (el.innerHTML = html));
  const box = document.createElement("div");
  box.innerHTML = `<h2>Invent <span class="sub">receive-only experiments</span></h2>
    <div class="card" id="iv-card">
      <div class="muted small" id="iv-note"></div>
      <div class="small" id="iv-busy" hidden><span class="busy-note" id="iv-busytext"></span> <button id="iv-cancel" class="small">Cancel</button></div>
      <div class="row" style="margin:0 0 8px">
        <input id="iv-filter" placeholder="Filter: meteors, aircraft, WiFi…" aria-label="Filter inventions"
          style="flex:1;min-width:0;">
        <select id="iv-sort" aria-label="Sort inventions" style="flex:none">
          <option value="score">Best picks first</option>
          <option value="inventiveness">Most inventive</option>
          <option value="usefulness">Most useful</option>
          <option value="difficulty">Easiest first</option>
          <option value="name">A to Z</option>
        </select>
        <label class="small" style="display:flex;align-items:center;gap:4px;white-space:nowrap"><input type="checkbox" id="iv-liveonly"> live only</label>
      </div>
      <div style="max-height:300px;overflow:auto"><table id="iv-list"></table></div>
      <div id="iv-detail" hidden style="margin-top:12px;border-top:1px solid var(--line);padding-top:10px">
        <h3 style="margin:0 0 2px;font-size:15px" id="iv-title"></h3>
        <div class="small" id="iv-meta"></div>
        <div class="small" id="iv-guide" style="margin-top:6px"></div>
        <details style="margin:6px 0"><summary class="small">How it works</summary><pre id="iv-doc" style="white-space:pre-wrap;font-size:12px;background:var(--bg);padding:8px;border-radius:8px;margin:6px 0 0"></pre></details>
        <div class="small muted" id="iv-refs"></div>
        <div style="display:grid;gap:8px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));margin-top:10px">
          <div class="job" style="margin:0">
            <b class="small">Demo</b> <span class="muted small">simulated scene, checks its own answer</span>
            <div class="row"><input id="iv-seed" type="number" value="1" min="0" aria-label="Demo seed" title="Random seed"
              style="width:70px;">
              <button class="primary" id="iv-demo">Run demo</button></div>
          </div>
          <div class="job" style="margin:0">
            <b class="small">Recording or log</b> <span class="muted small" id="iv-input"></span>
            <div class="row"><select id="iv-file" aria-label="Recording or log"></select></div>
            <div class="row"><input id="iv-opts" placeholder="options: key=value; key=value" aria-label="Options"
              style="flex:1;min-width:0;">
              <button id="iv-run">Run</button></div>
          </div>
          <div class="job" style="margin:0" id="iv-livebox">
            <b class="small">Live on a radio</b> <span class="muted small" id="iv-livehint"></span>
            <div class="row"><select id="iv-radio" aria-label="Radio for the live run"></select></div>
            <div class="row"><button class="primary" id="iv-start">Start live</button><button id="iv-stop">Stop</button></div>
            <div class="small" id="iv-livewhy"></div>
          </div>
        </div>
        <div class="err small" id="iv-err" role="alert" style="white-space:pre-wrap"></div>
        <div id="iv-result" style="margin-top:8px"></div>
        <div id="iv-live" style="margin-top:8px"></div>
      </div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);

  let items = [], current = null, files = [], status = null;
  let armed = null;        // radio whose running job the next Start click replaces
  let liveFetched = 0, liveKey = "";
  // Ratings come from sdrdsp's catalogue: clamp to a whole 0..5 so a bad value can neither throw nor inject markup.
  const rating = (n) => Math.min(5, Math.max(0, Math.round(Number(n)) || 0));
  const stars = (n) => "★".repeat(rating(n)) + `<span class="muted">${"★".repeat(5 - rating(n))}</span>`;
  const quickName = (name, dev) => `invent-${name}@${dev}`;

  let catalogueState = "loading";  // loading | ok | failed
  async function loadCatalogue() {
    catalogueState = "loading"; renderList();
    try {
      const r = await api("/api/invent", {signal: AbortSignal.timeout(90000)});
      const res = r.ok ? await r.json() : {available: false, why: `Catalogue not available (${r.status} ${r.statusText}).`};
      items = res.inventions || [];
      catalogueState = res.available ? "ok" : "failed";
      $("iv-note").textContent = res.available ? "" : res.why;
    } catch (e) {
      catalogueState = "failed";
      $("iv-note").textContent = e.name === "TimeoutError" ? "The catalogue took too long to load (is sdrdsp installed and working?)." : "Catalogue not available: " + e.message;
    }
    renderList();
  }

  async function loadFiles() {
    const r = await api("/api/invent/files");
    if (!r.ok) return;
    const res = await r.json();
    files = res.files || [];
    const pick = $("iv-file").value;
    patch($("iv-file"), files.length
      ? files.map((f) => `<option value="${esc(f.path)}" ${f.path === pick ? "selected" : ""}>${esc(f.path)} (${Math.max(1, Math.round(f.bytes / 1024))} kB)</option>`).join("")
      : `<option value="">No recordings or logs in ${esc(res.data_dir)}</option>`);
    $("iv-run").disabled = !files.length;
  }

  function liveKind(it) { return it.live && it.live.kind ? it.live.kind : null; }
  // Runs on a radio: IQ ones, and text ones sdrdsp feeds itself (decoder pipe or sweep).
  function onRadio(it) { return liveKind(it) === "iq" || (liveKind(it) === "lines" && !!it.live.feed); }

  function renderList() {
    const q = $("iv-filter").value.trim().toLowerCase(), by = $("iv-sort").value, liveOnly = $("iv-liveonly").checked;
    const rows = items.filter((it) => (!q || (it.name + " " + it.title + " " + it.summary).toLowerCase().includes(q)) && (!liveOnly || onRadio(it)));
    rows.sort((a, b) => by === "name" ? a.name.localeCompare(b.name) : by === "difficulty" ? a.difficulty - b.difficulty : b[by] - a[by]);
    $("iv-list").innerHTML = rows.length
      ? `<tr><th>Invention</th><th title="How inventive">Inventive</th><th title="How useful">Useful</th><th title="How hard">Difficulty</th><th>Live</th></tr>` +
        rows.map((it) => `<tr data-name="${esc(it.name)}" style="cursor:pointer${current && current.name === it.name ? ";background:var(--bg)" : ""}">
          <td><b>${esc(it.name)}</b><br><span class="small">${esc(it.title)}</span><br><span class="small muted">${esc(it.summary)}</span></td>
          <td class="small" style="white-space:nowrap">${stars(it.inventiveness)}</td>
          <td class="small" style="white-space:nowrap">${stars(it.usefulness)}</td>
          <td class="small" style="white-space:nowrap">${stars(it.difficulty)}</td>
          <td class="small">${onRadio(it) ? '<span class="tag">radio</span>' : liveKind(it) ? '<span class="tag">feed</span>' : ""}</td></tr>`).join("")
      : `<tr><td class="empty">${items.length ? "Nothing matches." : catalogueState === "loading" ? "Loading the catalogue…" : 'No experiments to show. <button id="iv-retry" class="small">Try again</button>'}</td></tr>`;
    const retry = $("iv-retry");
    if (retry) retry.addEventListener("click", loadCatalogue);
  }

  function choose(name) {
    current = items.find((it) => it.name === name) || null;
    $("iv-detail").hidden = !current;
    if (!current) return;
    renderList();
    $("iv-title").textContent = current.title;
    $("iv-meta").innerHTML = `<b>${esc(current.name)}</b> · inventive ${rating(current.inventiveness)}/5 · useful ${rating(current.usefulness)}/5 · difficulty ${rating(current.difficulty)}/5<br>
      <span class="muted">Hardware:</span> ${esc(current.hardware)}`;
    const g = current.guide || {};
    const freqs = (g.freqs || []).map((f) => `<li><b>${esc(hz(f.freq))}</b>: ${esc(f.what)}</li>`).join("");
    const lv = g.live || {};
    const live = g.absent ? "no" : lv.kind === "iq" ? `radio IQ at ${lv.freq ? esc(hz(lv.freq)) : "a frequency you choose"}, ${lv.seconds} s blocks`
      : lv.kind === "lines" && lv.feed ? `from a radio (${lv.span ? "power sweep " + esc(hz(lv.span[0])) + "-" + esc(hz(lv.span[1])) : esc(lv.feed) + " at " + esc(hz(lv.freq))}), or text lines: ${esc(lv.hint)}`
      : lv.kind === "lines" ? `text lines: ${esc(lv.hint)}` : `no: ${esc(lv.why || "")}`;
    // Radio types that share an answer are listed together: the same reason four times reads as noise.
    const byWhy = new Map();
    for (const [d, why] of Object.entries(g.absent ? {} : g.radios || {})) byWhy.set(why || "", [...(byWhy.get(why || "") || []), d]);
    const radios = [...byWhy].map(([why, ds]) => `<li><b>${ds.map(esc).join(", ")}</b>: ${why ? "no, " + esc(why) : "yes"}</li>`).join("");
    $("iv-guide").innerHTML = (g.absent ? `<div><b>Not where you are:</b> ${esc(g.absent)}</div>` : "") +
      (freqs ? `<div><span class="muted">Where to listen:</span><ul style="margin:2px 0 4px;padding-left:18px">${freqs}</ul></div>` : "") +
      (radios ? `<div><span class="muted">Radios:</span><ul style="margin:2px 0 4px;padding-left:18px">${radios}</ul></div>` : "") +
      `<div><span class="muted">Input:</span> ${esc(current.input)} <span class="muted">(${esc(g.input_kind || "")})</span></div>` +
      (g.get_input ? `<div><span class="muted">Get it with:</span> <code>${esc(g.get_input)}</code></div>` : "") +
      `<div><span class="muted">Live:</span> ${live}</div>` +
      (g.tip ? `<div><span class="muted">Tip:</span> ${esc(g.tip)}</div>` : "") +
      ((g.options || []).length ? `<div><span class="muted">Options:</span> ${g.options.map((o) => `<code>${esc(o.key)}=${esc(o.default)}</code>`).join(" ")}</div>` : "") +
      ((g.examples || []).length ? `<details><summary class="muted">On the command line</summary><pre style="white-space:pre-wrap;font-size:12px;background:var(--bg);padding:6px 8px;border-radius:8px;margin:4px 0">${g.examples.map(esc).join("\n")}</pre></details>` : "");
    $("iv-opts").placeholder = (g.options || []).length ? "e.g. " + g.options.slice(0, 2).map((o) => o.key + "=" + o.default).join("; ") : "options: key=value; key=value";
    $("iv-doc").textContent = current.doc;
    $("iv-refs").innerHTML = current.references.map(([t, u]) => `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(t)}</a>`).join(" · ");
    $("iv-input").textContent = current.input ? "(" + current.input + ")" : "";
    $("iv-result").innerHTML = ""; $("iv-err").textContent = "";
    armed = null;
    liveKey = "";
    renderLive(true);
    if (!files.length) loadFiles();
  }

  // ---- results and charts ----------------------------------------------
  const X_KEYS = ["t_s", "t", "time", "hour", "block", "freq", "freq_hz", "range_m", "lat", "x"];
  // Every plottable thing in a result: lists of numbers, and lists of
  // records with numeric fields (one series per field, against a time-like
  // field when there is one, else the index).
  function chartables(obj, path = "", out = [], depth = 0) {
    if (depth > 3 || obj == null || typeof obj !== "object") return out;
    if (Array.isArray(obj)) {
      if (obj.length >= 2 && obj.every((v) => typeof v === "number")) {
        out.push({label: path, xs: obj.map((_, i) => i), ys: obj, xname: "index", yname: path});
      } else if (obj.length >= 2 && obj.every((v) => v && typeof v === "object" && !Array.isArray(v))) {
        const keys = Object.keys(obj[0]).filter((k) => obj.every((v) => typeof v[k] === "number"));
        const xk = X_KEYS.find((k) => keys.includes(k));
        for (const k of keys) if (k !== xk) out.push({label: `${path}: ${k}`, xs: obj.map((v, i) => xk ? v[xk] : i), ys: obj.map((v) => v[k]), xname: xk || "index", yname: k});
      }
      return out;
    }
    for (const [k, v] of Object.entries(obj)) chartables(v, path ? path + "." + k : k, out, depth + 1);
    return out;
  }

  // t_s, freq_hz, range_m: what comes after the last bar is the unit.
  const UNITS = {s: "s", ms: "ms", us: "µs", ns: "ns", hz: "Hz", khz: "kHz", mhz: "MHz", db: "dB", dbfs: "dBFS", dbm: "dBm", m: "m", km: "km", deg: "°", ppm: "ppm", ppb: "ppb", k: "K", pct: "%"};
  const named = (key) => { const [, name, unit] = /^(.+)_([a-z]+)$/.exec(key) || []; return UNITS[unit] ? `${name.replaceAll("_", " ")} (${UNITS[unit]})` : key.replaceAll("_", " "); };
  const fmt = (v) => Math.abs(v) >= 1e6 ? (v / 1e6).toFixed(3) + "M" : Math.abs(v) >= 1e4 ? (v / 1e3).toFixed(1) + "k" : Math.abs(v) >= 100 ? v.toFixed(0) : +v.toFixed(3) + "";
  function chartSvg(c) {
    const W = 560, H = 170, L = 52, B = 22, T = 8, R = 10;
    const pts = c.xs.map((x, i) => [x, c.ys[i]]).filter(([x, y]) => Number.isFinite(x) && Number.isFinite(y));
    if (pts.length < 2) return "";
    let [x0, x1] = [Math.min(...pts.map((p) => p[0])), Math.max(...pts.map((p) => p[0]))];
    let [y0, y1] = [Math.min(...pts.map((p) => p[1])), Math.max(...pts.map((p) => p[1]))];
    if (x1 === x0) x1 = x0 + 1;
    if (y1 === y0) { y0 -= 1; y1 += 1; }
    const sx = (x) => L + (x - x0) / (x1 - x0) * (W - L - R), sy = (y) => T + (1 - (y - y0) / (y1 - y0)) * (H - T - B);
    const sorted = [...pts].sort((a, b) => a[0] - b[0]);
    const line = sorted.map(([x, y], i) => `${i ? "L" : "M"}${sx(x).toFixed(1)},${sy(y).toFixed(1)}`).join("");
    const dots = pts.length <= 120 ? pts.map(([x, y]) => `<circle cx="${sx(x).toFixed(1)}" cy="${sy(y).toFixed(1)}" r="2.5"/>`).join("") : "";
    return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(c.label)}" style="width:100%;max-width:${W}px;height:auto;display:block">
      <g stroke="var(--line)"><line x1="${L}" y1="${T}" x2="${L}" y2="${H - B}"/><line x1="${L}" y1="${H - B}" x2="${W - R}" y2="${H - B}"/></g>
      <g fill="var(--muted)" font-size="10" font-family="sans-serif">
        <text x="${L - 4}" y="${T + 8}" text-anchor="end">${esc(fmt(y1))}</text><text x="${L - 4}" y="${H - B}" text-anchor="end">${esc(fmt(y0))}</text>
        <text x="${L}" y="${H - 6}">${esc(fmt(x0))}</text><text x="${W - R}" y="${H - 6}" text-anchor="end">${esc(fmt(x1))}</text>
        <text x="${(L + W) / 2}" y="${H - 6}" text-anchor="middle">${esc(named(c.xname))}</text><text x="${L + 4}" y="${T + 8}">${esc(named(c.yname))}</text></g>
      <path d="${line}" fill="none" stroke="var(--accent)" stroke-width="1.5"/><g fill="var(--accent)">${dots}</g></svg>`;
  }

  // A chart with a picker of what to plot; the picker is local to this
  // result block, built once, so live updates do not reset it.
  function chartBlock(host, charts) {
    if (!charts.length) { host.innerHTML = ""; return; }
    let sel = host.querySelector("select");
    const labels = charts.map((c) => c.label).join("\n");
    if (!sel || sel.dataset.labels !== labels) {
      const prev = sel && sel.selectedIndex >= 0 ? sel.options[sel.selectedIndex].text : null;
      host.innerHTML = `<div class="row" style="margin:4px 0"><span class="small muted" style="align-self:center">Plot</span><select aria-label="What to plot"></select></div><div class="iv-plot"></div>`;
      sel = host.querySelector("select");
      sel.dataset.labels = labels;
      sel.innerHTML = charts.map((c, i) => `<option value="${i}">${esc(c.label)}</option>`).join("");
      const i = charts.findIndex((c) => c.label === prev);
      if (i >= 0) sel.value = String(i);
      sel.addEventListener("change", () => { host.querySelector(".iv-plot").innerHTML = chartSvg(charts[+sel.value] || charts[0]); });
    }
    host.querySelector(".iv-plot").innerHTML = chartSvg(charts[+sel.value] || charts[0]);
  }

  function showResult(res) {
    const head = `<div><span class="dot ${res.ok ? "ok" : "fail"}" style="display:inline-block"></span>
      <b>${esc(res.name)}</b> ${res.how === "demo" ? "demo" : "on " + esc(res.input || "")}: ${res.ok ? "ok" : "check failed"}
      <span class="muted small">${esc(String(Number(res.seconds)))} s</span></div>`;
    const warns = (res.warnings || []).map((w) => `<div class="small" style="color:var(--warn)">⚠ ${esc(w)}</div>`).join("");
    $("iv-result").innerHTML = head + warns + `<div id="iv-chart"></div>
      <details><summary class="small">Full result (JSON)</summary><pre style="white-space:pre-wrap;font-size:12px;background:var(--bg);padding:8px;border-radius:8px;max-height:320px;overflow:auto">${esc(JSON.stringify(res.result, null, 2))}</pre></details>`;
    chartBlock($("iv-chart"), chartables(res.result));
  }

  // One run at a time; the page can cancel it (the server stops sdrdsp), and
  // it gives up after the server's own limit.
  let inflight = null;
  async function analyse(url, json, btn) {
    $("iv-err").textContent = "";
    const ctl = new AbortController();
    inflight = ctl;
    const done = sdrbox.running(btn, "Running");
    const timer = setTimeout(() => ctl.abort(new DOMException("timeout", "TimeoutError")), 130000);
    showBusy();
    try {
      const r = await api(url, {method: "POST", json, signal: ctl.signal});
      if (r.status === 499) { $("iv-err").textContent = "Cancelled."; return; }
      if (!r.ok) { $("iv-err").textContent = (await r.json().catch(() => ({}))).detail || r.statusText; return; }
      showResult(await r.json());
    } catch (e) {
      $("iv-err").textContent = ctl.signal.aborted
        ? (ctl.signal.reason && ctl.signal.reason.name === "TimeoutError" ? "No answer after 130 s: stopped." : "Cancelled.")
        : "sdrbox did not answer: " + e.message;
    } finally {
      clearTimeout(timer); done();
      if (inflight === ctl) inflight = null;
      showBusy();
    }
  }

  async function cancelRun() {
    if (inflight) inflight.abort();
    await api("/api/invent/cancel", {method: "POST"}).catch(() => {});
  }

  // A run in progress, from this page or another one (or before a reload).
  function showBusy() {
    const run = status && status.invent && status.invent.running;
    const on = !!(inflight || run);
    $("iv-busy").hidden = !on;
    if (on) $("iv-busytext").textContent = run ? `Running ${run.what} (${Math.round(run.seconds)} s)…` : "Running…";
    $("iv-demo").disabled = on;
    $("iv-run").disabled = on || !files.length;
  }

  function options() {
    const out = {};
    for (const part of $("iv-opts").value.split(/[;\n]/)) {
      const p = part.trim();
      if (!p) continue;
      const i = p.indexOf("=");
      if (i < 1) throw new Error(`"${p}": expected key=value`);
      out[p.slice(0, i).trim()] = p.slice(i + 1).trim();
    }
    return out;
  }

  // ---- live runs ---------------------------------------------------------
  function liveState() {
    // What the live box can do for the chosen invention on each radio.
    const s = status || {}, feats = s.features || null, tx = (s.tx_guard || {}).active;
    if (!current) return {radios: [], why: ""};
    const kind = liveKind(current);
    if (!onRadio(current)) {
      const why = current.live === null ? "Live runs need `sdrdsp invent live` (a newer sdrdsp)."
        : kind ? `Not on a radio: ${current.live.radio_why || current.live.hint}. Feed it with sdrdsp invent live ${current.name} station:NAME (or a log).`
        : `Not live: ${current.live.radio_why || current.live.why}`;
      return {radios: [], why};
    }
    if (!feats) return {radios: [], why: "Live runs start from the radio feature menus, which this sdrbox does not have yet."};
    const radios = (s.devices || []).map((d) => {
      const f = ((feats[d.name] || {}).features || []).find((x) => x.id === "invent-" + current.name);
      let why = !f ? "not offered on this radio" : f.ok ? "" : f.why;
      if (!why && tx && tx.device === d.name) why = "TX guard: this radio is transmitting";
      return {name: d.name, driver: d.driver, ok: !why, why, active: d.active};
    });
    return {radios, why: ""};
  }

  function renderLive(force) {
    const ls = liveState();
    const sel = $("iv-radio");
    const pick = sel.value;
    const running = current ? (status && status.stations || []).filter((x) => x.name.startsWith(`invent-${current.name}@`) && ["running", "starting", "restarting", "held"].includes(x.state)) : [];
    patch(sel, ls.radios.length
      ? ls.radios.map((r) => `<option value="${esc(r.name)}" ${r.ok ? "" : "disabled"} ${r.name === pick ? "selected" : ""}>${esc(r.name)} (${esc(r.driver)})${r.ok ? "" : " · " + esc(r.why)}</option>`).join("")
      : `<option value="">—</option>`);
    if (!ls.radios.some((r) => r.name === sel.value && r.ok)) {
      const first = ls.radios.find((r) => r.ok);
      if (first && !(sdrbox.patch && window.sdrboxSelectInUse && sdrboxSelectInUse(sel))) sel.value = first.name;
    }
    const r = ls.radios.find((x) => x.name === sel.value);
    const lv = current && current.live;
    $("iv-livehint").textContent = lv && lv.absent ? "" : lv && lv.kind === "iq" ? `${lv.freq ? hz(lv.freq) + ", " : ""}${lv.seconds} s blocks`
      : lv && lv.feed ? (lv.span ? `sweep ${hz(lv.span[0])}-${hz(lv.span[1])}` : `${hz(lv.freq)} through ${lv.feed}`) : "";
    $("iv-start").disabled = !(r && r.ok);
    $("iv-stop").disabled = !running.length;
    let why = ls.why;
    if (r && r.ok && r.active && r.active !== quickName(current.name, r.name)) {
      why = armed === r.name ? `Click again to stop ${r.active} on ${r.name} and start.` : `${r.name} is running ${r.active}; starting replaces it.`;
    } else if (r && !r.ok) why = r.why;
    $("iv-livewhy").textContent = why;
    $("iv-start").textContent = armed && r && armed === r.name ? "Replace and start" : "Start live";
    if (running.length) liveResults(running[0].name, force);
    else if (force) $("iv-live").innerHTML = "";
  }

  async function liveResults(station, force) {
    if (!force && station === liveKey && Date.now() - liveFetched < 1500) return;
    liveFetched = Date.now();
    const fresh = station !== liveKey;
    liveKey = station;
    const r = await api(`/api/feed?station=${encodeURIComponent(station)}&limit=100`);
    if (!r.ok) return;
    const msgs = (await r.json()).slice().reverse();  // oldest first
    if (fresh || !$("iv-live").querySelector("#iv-livechart")) {
      $("iv-live").innerHTML = `<div class="small"><span class="dot ok" style="display:inline-block"></span> <b>${esc(station)}</b> live
        <span class="muted" id="iv-livecount"></span><div id="iv-livegaps" style="color:var(--warn)"></div></div><div id="iv-livechart"></div>
        <div style="max-height:200px;overflow:auto"><table id="iv-livetable"></table></div>`;
    }
    $("iv-livecount").textContent = msgs.length ? `${msgs.length} results, last ${new Date(msgs[msgs.length - 1].received * 1000).toLocaleTimeString()}` : "waiting for the first block…";
    const newest = msgs.findLast((m) => m.data.event === "invent");
    $("iv-livegaps").textContent = newest ? sdrboxMissing(newest.data) : "";
    // One series per numeric field of the results, against time.
    // (lists in a result count as "<name> found"; paused and failed blocks are left out).
    const recs = msgs.filter((m) => m.data.result && typeof m.data.result === "object").map((m) => {
      const out = {t: m.received};
      for (const [k, v] of Object.entries(m.data.result)) {
        if (typeof v === "number") out[k] = v;
        else if (typeof v === "boolean") out[k] = v ? 1 : 0;
        else if (Array.isArray(v)) out[k + " found"] = v.length;
      }
      return out;
    });
    const keys = recs.length ? [...new Set(recs.flatMap((x) => Object.keys(x)))].filter((k) => k !== "t" && recs.every((x) => typeof x[k] === "number")) : [];
    const t0 = recs.length ? recs[0].t : 0;
    chartBlock($("iv-livechart"), recs.length >= 2 ? keys.map((k) => ({label: k, xs: recs.map((x) => x.t - t0), ys: recs.map((x) => x[k]), xname: "seconds", yname: k})) : []);
    patch($("iv-livetable"), msgs.slice(-25).reverse().map((m) => `<tr><td class="small" style="white-space:nowrap">${new Date(m.received * 1000).toLocaleTimeString()}</td>
      <td><code class="small">${esc(m.data.result ? JSON.stringify(m.data.result) : m.data.why ? "paused: " + m.data.why : m.data.error ? "error: " + m.data.error : JSON.stringify(m.data))}</code></td></tr>`).join(""));
  }

  async function startLive() {
    const ls = liveState(), r = ls.radios.find((x) => x.name === $("iv-radio").value);
    if (!r || !r.ok) return;
    if (r.active && r.active !== quickName(current.name, r.name) && armed !== r.name) { armed = r.name; renderLive(); return; }
    armed = null;
    $("iv-err").textContent = "";
    const res = await api(`/api/devices/${encodeURIComponent(r.name)}/features/${encodeURIComponent("invent-" + current.name)}/start`, {method: "POST"});
    if (!res.ok) $("iv-err").textContent = (await res.json().catch(() => ({}))).detail || res.statusText;
    liveKey = "";
  }

  async function stopLive() {
    const running = (status.stations || []).filter((x) => x.name.startsWith(`invent-${current.name}@`));
    for (const st of running) {
      const res = await api(`/api/stations/${encodeURIComponent(st.name)}/stop`, {method: "POST"});
      if (!res.ok) $("iv-err").textContent = (await res.json().catch(() => ({}))).detail || res.statusText;
    }
  }

  $("iv-filter").addEventListener("input", renderList);
  $("iv-sort").addEventListener("change", renderList);
  $("iv-liveonly").addEventListener("change", renderList);
  $("iv-list").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-name]"); if (tr) choose(tr.dataset.name); });
  $("iv-demo").addEventListener("click", (e) => analyse(`/api/invent/${encodeURIComponent(current.name)}/demo`, {seed: Number($("iv-seed").value || 1)}, e.currentTarget));
  $("iv-run").addEventListener("click", (e) => {
    let set;
    try { set = options(); } catch (err) { $("iv-err").textContent = err.message; return; }
    analyse(`/api/invent/${encodeURIComponent(current.name)}/run`, {path: $("iv-file").value, set}, e.currentTarget);
  });
  $("iv-radio").addEventListener("change", () => { armed = null; renderLive(); });
  $("iv-start").addEventListener("click", startLive);
  $("iv-cancel").addEventListener("click", cancelRun);
  $("iv-stop").addEventListener("click", stopLive);

  let loaded = false, filesAt = 0;
  sdrbox.panels.push({
    render(s) {
      status = s;
      if (!loaded) { loaded = true; loadCatalogue(); }
      showBusy();
      if (current) {
        renderLive(false);
        if (Date.now() - filesAt > 60000) { filesAt = Date.now(); loadFiles(); }
      }
    },
  });
})();
