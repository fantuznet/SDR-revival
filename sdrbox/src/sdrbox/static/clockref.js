// Clock reference panel: which clock each radio runs from (GPSDO 10 MHz or its
// own crystal) and what gpsd, kernel PPS and USB say about the GPSDO.
// Every value from the API is set as text: no HTML is built from data.
(() => {
  const {api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Clock reference</h2>
    <div class="card">
      <div class="muted small">Probe an idle radio to compare its clock input with the stations file.
        Saving an expectation changes the comparison and calibration policy only.
        It cannot switch a physical clock, change bias power or establish GPS lock.
        <span id="clk-edit-note"></span></div>
      <div class="row" style="align-items:center;gap:8px;margin:8px 0">
        <button id="clk-probe" type="button">Probe idle radios</button>
        <span id="clk-status" class="small" role="status"></span>
      </div>
      <div style="overflow-x:auto"><table id="clk-radios"></table></div>
      <h3 style="margin:12px 0 4px;font-size:14px">GPSDO and GNSS</h3>
      <div id="clk-gnss" class="small"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, loading = false, sim = false, pending = false, revision = 0;

  function el(tag, text, cls) {
    const e = document.createElement(tag);
    if (text !== undefined && text !== null) e.textContent = String(text);
    if (cls) e.className = cls;
    return e;
  }
  const STATE_CLASS = {external: "ok", present: "warn", lost: "fail", crystal: "", unknown: ""};
  const VERDICT = new Map([[true, ["matches", "ok"]], [false, ["does not match", "fail"]], [null, ["cannot tell", ""]]]);

  function radios(res) {
    const table = $("clk-radios");
    table.replaceChildren();
    const head = el("tr");
    for (const h of ["Radio", "Expected clock", "Observation", "Read", "Comparison", "Detail"]) head.appendChild(el("th", h));
    table.appendChild(head);
    if (!res.devices.length) {
      const tr = el("tr");
      const td = el("td", "No HackRF, Airspy or bladeRF in the stations file.", "empty");
      td.colSpan = 6;
      tr.appendChild(td);
      table.appendChild(tr);
      return;
    }
    for (const d of res.devices) {
      const r = d.reading || {};
      const tr = el("tr");
      const device = el("td", d.name);
      const button = el("button", "Probe", "small");
      button.type = "button";
      button.setAttribute("aria-label", "Probe " + d.name);
      button.disabled = sim || !!res.probing;
      button.onclick = () => run(d.name);
      device.appendChild(el("div")).appendChild(button);
      tr.appendChild(device);
      const expected = el("td", `clock: ${d.clock}`, "small");
      if (d.editable) {
        const select = el("select");
        select.setAttribute("aria-label", "Expected clock for " + d.name);
        select.add(new Option("Internal", "internal"));
        select.add(new Option("External 10 MHz", "external"));
        select.value = d.clock;
        const save = el("button", "Save expectation", "small");
        save.type = "button";
        save.disabled = true;
        select.onchange = () => { save.disabled = d.clock === select.value; };
        save.onclick = () => run(d.name, {
          serial: r.serial, device: d.name, previous: d.clock, clock: select.value,
        });
        expected.appendChild(el("div")).append(select, save);
      }
      tr.appendChild(expected);
      const state = el("td");
      state.appendChild(el("span", r.state_text || "unknown", `tag ${r.live && STATE_CLASS[r.state] || ""}`.trim()));
      tr.appendChild(state);
      const read = el("td", "", "small");
      if (r.checked) read.textContent = r.live ? r.checked_text : `last known ${r.checked_text}`;
      else read.textContent = "never";
      if (r.why_old) read.appendChild(el("div", r.why_old, "muted"));
      tr.appendChild(read);
      const [word, cls] = VERDICT.get(d.agrees === undefined ? null : d.agrees) || VERDICT.get(null);
      const verdict = el("td");
      verdict.appendChild(el("span", word, `tag ${cls}`.trim()));
      tr.appendChild(verdict);
      const detail = el("td", r.detail || "", "small");
      if (d.connected === false) {
        if (d.driver === "hackrf") detail.appendChild(el("div", "For a PortaPack, enter HackRF mode (USB 1d50:6089) before probing.", "muted"));
        if (d.driver === "airspy") detail.appendChild(el("div", "On Linux, check lsusb -d 1d50:60a1. USB error -71 during startup precedes any clock probe.", "muted"));
      }
      if (res.limits[d.driver]) detail.appendChild(el("div", res.limits[d.driver], "muted"));
      if (d.note) detail.appendChild(el("div", d.note, d.agrees === false ? "warn-text" : "muted"));
      tr.appendChild(detail);
      table.appendChild(tr);
    }
  }

  function gnss(res) {
    const out = $("clk-gnss");
    out.replaceChildren();
    const line = (text, cls) => out.appendChild(el("div", text, cls));
    const g = res.gpsd || {};
    const where = `${g.host}:${g.port}`;
    if (!g.enabled) line("gpsd: off", "muted");
    else if (!g.reachable || (g.error && !g.version)) line(`gpsd ${where}: ${g.error || "not reachable"}`, "muted");
    else {
      let text = `gpsd ${g.version || "?"} at ${where}: ${g.fix || "no position report yet"}`;
      if (g.status) text += ` (${g.status})`;
      if (g.satellites_seen !== null && g.satellites_seen !== undefined) text += `, ${g.satellites_used || 0} of ${g.satellites_seen} satellites used`;
      text += g.pps ? "; PPS seen" : "; no PPS in this window";
      if (g.pps && typeof g.pps_offset_ns === "number") text += ` (system clock ${(g.pps_offset_ns / 1e6).toFixed(3)} ms from it)`;
      line(text, g.mode === 3 && g.pps ? "ok-text" : "");
      for (const d of g.devices || []) line(`receiver ${d.path}${d.driver ? ": " + d.driver : ""}${d.subtype ? " " + d.subtype : ""}`, "muted");
      if (g.error) line(g.error, "warn-text");
    }
    for (const p of res.pps || []) {
      if (p.test_source) continue;
      line(p.last_pulse_age_s === null
        ? `kernel PPS ${p.device} (${p.name || "?"}): no pulse recorded`
        : `kernel PPS ${p.device} (${p.name || "?"}): ${p.alive ? "pulsing" : "stale"}, last pulse ${p.last_pulse_age_s.toFixed(1)} s ago`,
        p.alive ? "ok-text" : "muted");
    }
    for (const u of res.usb || []) {
      line(`USB ${u.vendor_id}:${u.product_id} ${u.maker} ${u.product || "(no product name)"}: plugged in, lock state not read`);
    }
    if (!(res.pps || []).length && !(res.usb || []).length) line("No kernel PPS source and no Leo Bodnar or u-blox USB device.", "muted");
    line(res.limits.gpsd, "muted");
  }

  function show(res) {
    sim = !!res.simulated;
    radios(res);
    gnss(res);
    const probe = $("clk-probe");
    probe.disabled = !!res.simulated || !!res.probing;
    probe.title = res.simulated ? "Simulated radios: nothing to read" : "";
    $("clk-edit-note").textContent = sim ? "" : res.editing
      ? "After a successful probe, you have two minutes to save an expectation."
      : "Saving requires a writable stations file and --allow-edit.";
    if (res.simulated) $("clk-status").textContent = "Simulated radios: no clock is read.";
  }

  async function load() {
    last = Date.now();
    const start = revision;
    const r = await api("/api/clock");
    if (r.ok) {
      const res = await r.json();
      if (start === revision && !pending && !box.contains(document.activeElement)) show(res);
    }
  }

  async function run(name, change) {
    if (pending || sim) return;
    pending = true;
    revision++;
    const status = $("clk-status");
    const enabled = box.querySelectorAll("button:enabled, select:enabled");
    for (const item of enabled) item.disabled = true;
    status.textContent = change ? "Saving expectation…" : name ? "Reading " + name + "…" : "Reading idle radios…";
    try {
      const url = change ? "/api/clock/expectation" :
        "/api/clock/probe" + (name ? "?device=" + encodeURIComponent(name) : "");
      const r = await api(url, change ? {method: "POST", json: change} : {method: "POST"});
      const res = await r.json();
      if (!r.ok) {
        status.textContent = String(res.detail || r.statusText);
        return;
      }
      show(res);
      status.textContent = change ? "Saved the expectation. Hardware settings are unchanged." :
        res.observed ? `Read ${res.observed} of ${name ? 1 : res.devices.length} just now.` :
          "No new reading. Check the reason beside the radio.";
      last = Date.now();
    } catch (e) {
      status.textContent = String(e.message || e);
    } finally {
      pending = false;
      for (const item of enabled) if (item.isConnected) item.disabled = false;
    }
  }
  $("clk-probe").onclick = () => run();

  sdrbox.panels.push({ async render() {
    if (pending || loading || box.contains(document.activeElement) || Date.now() - last < 15000) return;
    loading = true;
    try { await load(); } finally { loading = false; }
  } });
})();
