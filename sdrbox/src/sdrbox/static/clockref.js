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
      <div id="clk-gpsdo-status" class="small" role="status"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const GPSDO_TIMEOUT_MS = 30000;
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
      const read = String(u.lock || "").startsWith("read");
      line(`USB ${u.vendor_id}:${u.product_id} ${u.maker} ${u.product || "(no product name)"}: plugged in, ${read ? "lock read over USB HID below" : "lock state not read"}`);
    }
    if (!(res.pps || []).length && !(res.usb || []).length && !(res.bodnar || []).length) line("No kernel PPS source and no Leo Bodnar or u-blox USB device.", "muted");
    line(res.limits.gpsd, "muted");
    bodnar(res);
    if ((res.bodnar || []).length) line(res.limits.bodnar, "muted");
  }

  // Leo Bodnar GPS clock (LBE-1418 / Mini): lock, outputs and, with editing, a settings form.
  function bodnar(res) {
    const out = $("clk-gnss");
    const clocks = res.bodnar || [];
    const supported = clocks.filter(g => g.supported);
    const configured = (res.gpsdo_serial || "").toLowerCase();
    const serial = g => (g.serial || "").toLowerCase();
    const feeds = res.gpsdo_feeds || {};
    const hasFeeds = Object.keys(feeds).length > 0;
    const ambiguous = hasFeeds && !configured && supported.length > 1;
    if ((configured && !supported.some(g => serial(g) === configured)) || (hasFeeds && !supported.length))
      out.appendChild(el("div", "Configured GPS clock unavailable. Check its USB connection and serial number.", "warn-text"));
    if (ambiguous)
      out.appendChild(el("div", "Several GPS clocks found. Set gpsdo.serial to identify the clock feeding your receivers.", "warn-text"));
    if (res.editing && res.gpsdo_editing === false && supported.length)
      out.appendChild(el("div", "Clock settings require a valid stations file. Check the configuration and restart sdrbox.", "warn-text"));
    for (const g of clocks) {
      const block = out.appendChild(el("div"));
      block.style.margin = "8px 0";
      const st = g.status || {};
      let head = `Leo Bodnar ${g.model}`;
      if (g.serial) head += ` s/n ${g.serial}`;
      if (g.firmware) head += `, firmware ${g.firmware}`;
      const title = block.appendChild(el("div", head));
      if (g.supported) {
        for (const [name, lock] of [["GPS", st.sat_lock], ["PLL", st.pll_lock]]) {
          const [state, cls] = lock === true ? ["locked", "ok"] : lock === false ? ["not locked", "fail"] : ["lock unknown", "warn"];
          title.append(" ", el("span", name + " " + state, "tag " + cls));
        }
        if (Number.isInteger(st.loss_count)) block.appendChild(el("div", `Signal lost ${st.loss_count} times since power-up.`, "muted"));
      }
      if (g.error) block.appendChild(el("div", g.error, g.supported ? "warn-text" : "muted"));
      const s = g.settings;
      if (!s) continue;
      const unique = supported.length === 1 || (serial(g) && supported.filter(c => serial(c) === serial(g)).length === 1);
      const selected = g.supported && unique && !ambiguous && (!configured || serial(g) === configured);
      const cables = selected ? feeds : {};
      for (const o of s.outputs) {
        const fed = (cables[o.n] || []).join(", ");
        block.appendChild(el("div", `Output ${o.n}: ${o.text} ${o.enabled ? "on" : "OFF"}${fed ? " → " + fed : ""}`,
          fed && (!o.enabled || o.hz !== 10e6) ? "warn-text" : ""));
      }
      let drive = `Drive ${s.drive_ma} mA`;
      if (g.outputs === 2 && Number.isFinite(s.drive_dbm) && s.outputs.some(o => o.enabled && o.hz === 10e6))
        drive += `, about ${s.drive_dbm.toFixed(1)} dBm into 50 Ω at 10 MHz`;
      block.appendChild(el("div", drive, "muted"));
      if (!unique && g.supported) block.appendChild(el("div", "Cannot identify this clock by serial number.", "warn-text"));
      if (selected && !sim && (res.gpsdo_editing ?? res.editing)) block.appendChild(bodnarForm(g, cables));
    }
  }

  function bodnarForm(g, feeds) {
    const s = g.settings;
    const form = el("div", "", "row");
    form.style.cssText = "align-items:center;gap:6px;flex-wrap:wrap;margin-top:4px";
    const field = (label, value) => {
      const input = el("input");
      input.value = value;
      input.size = 10;
      input.setAttribute("aria-label", label);
      form.append(el("span", label, "small"), input);
      return input;
    };
    const f1 = field("Output 1", s.outputs[0].text);
    const f2 = g.outputs > 1 ? field("Output 2", s.outputs[1].text) : null;
    const drive = el("select");
    drive.setAttribute("aria-label", "Drive strength");
    for (const ma of [8, 16, 24, 32]) drive.add(new Option(`${ma} mA`, String(ma)));
    drive.value = String(s.drive_ma);
    form.append(el("span", "Drive", "small"), drive);
    const affected = Object.entries(feeds).map(([n, names]) => `output ${n} → ${names.join(", ")}`);
    const warning = el("label", "", "warn-text");
    const acknowledge = el("input");
    acknowledge.type = "checkbox";
    warning.append(acknowledge, `I checked the new drive level for ${affected.join(" and ")}.`);
    const check = el("button", "Check plan", "small");
    const write = el("button", "Write to GPS clock", "small");
    const status = $("clk-gpsdo-status");
    const changingDrive = () => Number(drive.value) !== s.drive_ma;
    const needsConfirmation = () => changingDrive() && affected.length > 0;
    function update() {
      warning.hidden = !needsConfirmation();
      const changed = changingDrive() || f1.value !== s.outputs[0].text || (f2 && f2.value !== s.outputs[1].text);
      check.disabled = write.disabled = !changed || (needsConfirmation() && !acknowledge.checked);
    }
    form.oninput = e => {
      if (e.target !== acknowledge) acknowledge.checked = false;
      if (status.dataset.preview) status.textContent = "";
      update();
    };
    const send = async (dry) => {
      if (pending || sim || (needsConfirmation() && !acknowledge.checked)) return;
      const body = {serial: g.serial, dry_run: dry};
      if (changingDrive()) body.drive_ma = Number(drive.value);
      if (needsConfirmation()) body.confirm_drive = true;
      if (f1.value !== s.outputs[0].text) body.f1 = f1.value;
      if (f2 && f2.value !== s.outputs[1].text) body.f2 = f2.value;
      pending = true;
      revision++;
      const enabled = box.querySelectorAll("button:enabled, select:enabled, input:enabled");
      for (const item of enabled) item.disabled = true;
      status.className = "small";
      status.dataset.preview = dry ? "true" : "";
      status.textContent = dry ? "Planning…" : "Writing…";
      try {
        const r = await api("/api/gpsdo/settings", {
          method: "POST", json: body, signal: AbortSignal.timeout(GPSDO_TIMEOUT_MS),
        });
        const res = await r.json();
        if (!r.ok) throw new Error(res.detail || r.statusText);
        const outs = res.result.new.outputs.map(o => `${o.n}: ${o.text}`).join(", ");
        const planned = `${outs}, ${res.result.new.drive_ma} mA.`;
        if (dry) { status.textContent = "Would set " + planned; return; }
        show(res);
        status.textContent = res.result.sent.length ? "Written and read back: " + planned : "Nothing changed.";
      } catch (e) {
        status.className = "small warn-text";
        status.textContent = String(e.message || e);
        if (!dry) {
          // A failed response can follow successful commands. Never replay them.
          $("clk-gnss").replaceChildren();
          try {
            const r = await api("/api/clock", {signal: AbortSignal.timeout(GPSDO_TIMEOUT_MS)});
            if (!r.ok) throw new Error(r.statusText);
            show(await r.json());
          } catch {
            status.append(" Clock state unknown. Check the device before making another change.");
          }
        }
      } finally {
        last = Date.now();
        pending = false;
        for (const item of enabled) if (item.isConnected) item.disabled = false;
      }
    };
    check.type = "button";
    check.onclick = () => send(true);
    write.type = "button";
    write.onclick = () => send(false);
    form.append(warning, check, write);
    update();
    return form;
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
