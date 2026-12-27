// Measurements log a reading first. Only an explicit save changes the stations file.
(() => {
  const {esc, api, hz} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Calibration</h2>
    <div class="card">
      <div class="muted small">Choose a free local receiver to measure clock error or sweep noise across antenna bands.
        A measurement leaves the current correction unchanged.</div>
      <div id="cal-controls" hidden>
        <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:10px 0">
          <label class="small">Radio <select id="cal-radio"></select></label>
          <label class="small">Measurement <select id="cal-method">
            <option value="dab">DAB+ · Band III</option>
            <option value="carrier">Known carrier</option>
            <option value="noise">Noise sweep</option></select></label>
          <label class="small" id="cal-dab">Channel <select id="cal-channel"><option value="scan">Scan Band III</option></select></label>
          <label class="small" id="cal-frequency" hidden>Carrier frequency
            <input id="cal-carrier" list="cal-presets" placeholder="e.g. 145M" maxlength="24" size="13">
            <datalist id="cal-presets">
              <option value="2.5M">WWV / WWVH</option><option value="5M">WWV / WWVH</option>
              <option value="10M">WWV / WWVH</option><option value="15M">WWV / WWVH</option>
              <option value="20M">WWV</option><option value="3.33M">CHU</option>
              <option value="7.85M">CHU</option><option value="14.67M">CHU</option>
            </datalist>
          </label>
          <label class="small" id="cal-capture">Capture <select id="cal-duration"><option value="2">2 s</option><option value="5">5 s</option></select></label>
          <label class="small" hidden>Bands <input id="cal-bands" size="22" maxlength="512" placeholder="144M:146M,430M:440M"></label>
          <label class="small" hidden>Gains (dB) <input id="cal-gains" size="14" maxlength="128"></label>
          <label class="small" hidden>Sample rate <select id="cal-rate"></select></label>
          <label class="small" hidden>Antenna label <input id="cal-antenna" size="16" maxlength="100" placeholder="Blank for preview" autocomplete="off"></label>
          <label class="small" id="cal-power">Bias tee <select id="cal-bias" autocomplete="off">
            <option value="">Radio setting</option>
            <option value="off">Off</option>
            <option value="on">On · antenna DC</option>
          </select></label>
          <button id="cal-start" class="primary" type="button">Measure</button>
          <button id="cal-stop" type="button" hidden>Cancel</button>
        </div>
        <label id="cal-warning" hidden><input type="checkbox" id="cal-confirm" autocomplete="off">
          This antenna accepts <span id="cal-volts"></span> DC. Power can stay on after capture.</label>
        <div id="cal-hint" class="small muted"></div>
        <div id="cal-status" role="status" class="small" style="overflow-wrap:anywhere"></div>
        <div style="overflow-x:auto"><table id="cal-noise" class="small" aria-label="Noise sweep results" hidden></table></div>
        <button type="button" id="cal-save" hidden>Save correction</button>
      </div>
      <div style="overflow-x:auto"><table id="cal-clocks"></table></div>
      <a class="small" id="cal-download" href="/api/calibration/history.json" download hidden>Download recent clock history (JSON)</a>
      <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:10px">
        <b class="small">Antenna ranking</b>
        <button type="button" id="cal-rank" hidden>Refresh ranking</button>
        <a id="cal-report" class="small" href="/api/calibration/report.md" download hidden>Download report (Markdown)</a>
      </div>
      <div id="cal-antennas" class="small" style="margin-top:6px;overflow-wrap:anywhere"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0;
  let radios = [], controller = null, result = null, saving = false;
  const sign = (n) => (n >= 0 ? "+" : "") + n.toFixed(3);
  const device = () => radios.find(r => r.device === $("cal-radio").value);
  const powered = () => $("cal-bias").value ? $("cal-bias").value === "on" : !!device()?.bias;

  function resetRadio() {
    $("cal-bias").value = "";
    $("cal-confirm").checked = false;
    $("cal-antenna").value = "";
    $("cal-bands").value = device()?.bands || "144M:146M";
    $("cal-gains").value = device()?.gains || "";
    $("cal-rate").replaceChildren(new Option("Automatic", ""));
    for (const rate of device()?.rates || []) $("cal-rate").add(new Option(rate / 1e6 + " MS/s", rate));
  }

  function update() {
    const radio = device(), busy = !!controller || saving;
    const dab = $("cal-method").options[0];
    dab.disabled = !radio?.dab;
    if (dab.disabled && $("cal-method").value === "dab") $("cal-method").value = "carrier";
    const useDab = $("cal-method").value === "dab";
    const noise = $("cal-method").value === "noise";
    $("cal-dab").hidden = !useDab;
    $("cal-frequency").hidden = useDab || noise;
    $("cal-capture").hidden = noise;
    for (const id of ["cal-bands", "cal-gains", "cal-rate", "cal-antenna"]) $(id).parentElement.hidden = !noise;
    $("cal-start").textContent = noise ? "Start noise sweep" : "Measure";
    $("cal-rank").disabled = busy || loading;
    for (const el of box.querySelectorAll("select,input")) el.disabled = busy;
    if (!useDab) $("cal-duration").value = "2";
    $("cal-duration").disabled = busy || !useDab;
    $("cal-power").hidden = !radio?.bias_control;
    $("cal-bias").options[0].textContent = radio?.bias ? "Radio · on" : "Radio · off";
    $("cal-bias").options[2].disabled = !radio?.allow_power;
    $("cal-volts").textContent = radio?.volts || "antenna";
    $("cal-warning").hidden = !powered();
    $("cal-start").disabled = busy || !radio || radio.busy || (powered() && !$("cal-confirm").checked);
    $("cal-save").disabled = busy;
    $("cal-stop").hidden = !controller;
    const hint = noise
      ? "Enter up to 8 start:stop bands and 8 gains, separated by commas. Add a label to save real readings. Leave it blank to preview. Sweeps can take up to 90 seconds."
      : useDab
      ? "Use a VHF antenna. Scanning can take up to 90 seconds."
      : "Use a verified unmodulated carrier. WWV and CHU need HF reception. A cellular channel centre is not a reference tone.";
    const hints = [];
    if (radio) {
      if (!noise) hints.push(`Configured ${sign(radio.ppm)} ppm · ${radio.clock} clock. Positive ppm means the clock runs fast.`);
      if (radio.busy) hints.push("Radio busy. Free it in Overview, then return to Calibration.");
      if (radio.driver === "airspy" && (!noise || !$("cal-rate").value)) hints.push("Airspy sample rate detected at capture.");
      if (radio.spyverter && (useDab || noise)) hints.push("Turn off SpyVerter R2 power for VHF pass-through.");
      if (radio.bias_control && !radio.allow_power) hints.push("Switching power on requires --allow-edit.");
      if (powered()) hints.push("Never feed DC into a short or signal generator. Switch power off before rewiring.");
      hints.push(hint);
    } else {
      hints.push("No supported local radio with a serial number is connected. Try Rescan USB.");
    }
    $("cal-hint").textContent = hints.join(" ");
  }

  function message(text, status = "") {
    $("cal-status").className = text ? "note " + status : "";
    $("cal-status").textContent = text;
  }

  function clearResult() {
    result = null;
    $("cal-save").hidden = true;
    $("cal-noise").hidden = true;
    message("");
    update();
  }

  async function submit(action, json) {
    const response = await api("/api/calibration/" + action, {method: "POST", json, signal: controller?.signal});
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Check the calibration settings.");
    return data;
  }

  function showSweep(data) {
    const table = $("cal-noise");
    table.replaceChildren();
    const headings = table.createTHead().insertRow();
    for (const title of ["Band", "Gain", "Floor (dBFS/Hz)", "Peak (dBFS)", "Signals", "Clip (%)", "Suggested gain"]) {
      const th = document.createElement("th");
      th.textContent = title;
      headings.appendChild(th);
    }
    const body = table.createTBody();
    for (const m of data.rows) {
      const row = body.insertRow();
      for (const value of [m.band.map(hz).join(" – "), m.gain_stages ? `${m.gain} (${m.gain_stages.replaceAll(",", " ")})` : `${m.gain} dB`, m.floor_dbfs_hz, m.peak_dbfs, m.signals, m.clip_pct, m.suggested_gain == null ? "—" : m.suggested_gain + (m.gain_stages ? "" : " dB")]) {
        row.insertCell().textContent = value;
      }
    }
    const first = data.rows[0];
    const note = data.simulated ? "Simulation only. No readings logged."
      : data.saved ? `Saved readings for ${first.antenna}.` : "Preview only. No readings logged.";
    message(`${first.device} · ${first.rate / 1e6} MS/s · bias tee ${first.bias_tee ? "on" : "off"}. ${note}`, data.saved ? "ok" : "");
    table.hidden = false;
  }

  $("cal-radio").addEventListener("input", resetRadio);
  $("cal-method").addEventListener("input", () => { $("cal-confirm").checked = false; });
  $("cal-antenna").addEventListener("input", () => { $("cal-confirm").checked = false; });
  $("cal-bias").addEventListener("input", () => { $("cal-confirm").checked = false; });
  $("cal-controls").addEventListener("input", clearResult);
  $("cal-stop").onclick = () => controller?.abort();
  $("cal-start").onclick = async () => {
    if ($("cal-start").disabled) return;
    controller = new AbortController();
    clearResult();
    const channel = $("cal-channel").value, method = $("cal-method").value;
    try {
      const receiver = {device: device().device,
        receiver_id: device().receiver_id, confirm_dc: $("cal-confirm").checked,
        bias_tee: $("cal-bias").value ? powered() : null};
      if (method === "noise") {
        message("Sweeping noise across bands and gains…");
        const data = await submit("noise", {...receiver, bands: $("cal-bands").value,
          gains: $("cal-gains").value, rate: $("cal-rate").value, antenna: $("cal-antenna").value});
        showSweep(data);
        if (data.saved) refresh();
        return;
      }
      message(method === "dab" && channel === "scan" ? "Scanning DAB ensembles…" : "Measuring clock…");
      result = await submit("measure", {...receiver, method, channel,
        carrier: $("cal-carrier").value, seconds: Number($("cal-duration").value)});
      const d = result.detail;
      const rate = d.capture_rate ? " · " + d.capture_rate / 1e6 + " MS/s" : "";
      const quality = result.method === "dab"
        ? `DAB+ ${result.reference}${rate} · ${d.frames} frames · timing ${sign(d.ppm_timing)} ± ${d.ppm_timing_err.toFixed(3)} ppm · carrier ${sign(d.ppm_carrier)} ppm · prefix correlation ${d.quality.toFixed(2)}`
        : `${hz(result.reference)}${rate} · carrier SNR ${d.carrier_snr_db.toFixed(1)} dB`;
      const note = (result.note ? result.note + " " : "")
        + (result.reason || "Saved in history. Verify the reference before applying to the stations file.");
      const state = result.simulated ? "" : result.lock_warning ? "warn" : "ok";
      message(`${result.device} · ${sign(result.ppm)} ppm · ${quality}. ${note}`, state);
      $("cal-save").hidden = !result.receipt;
      if (result.receipt) $("cal-save").textContent = `Save ${sign(result.ppm)} ppm for ${result.device}`;
    } catch (error) {
      message(error.name === "AbortError" ? "Calibration cancelled." : error.message, "warn");
    } finally {
      controller = null;
      $("cal-confirm").checked = false;
      update();
      last = 0;
    }
  };

  $("cal-save").onclick = async () => {
    if (!result?.receipt || result.device !== device()?.device) return;
    saving = true;
    update();
    try {
      const saved = await submit("apply", {device: result.device, receipt: result.receipt});
      clearResult();
      message(`Saved ${sign(saved.ppm)} ppm for ${saved.device}. Stations file backed up and reloaded.${saved.note ? " " + saved.note : ""}`, "ok");
    } catch (error) {
      message(error.message, "warn");
    } finally {
      saving = false;
      update();
      last = 0;
    }
  };

  // A small line of the ppm history; the zero line is drawn when it is in range.
  function spark(history) {
    if (history.length < 2) return "";
    const w = 140, h = 28;
    const ts = history.map((p) => p[0]), ps = history.map((p) => p[1]);
    const t0 = Math.min(...ts), t1 = Math.max(...ts);
    let lo = Math.min(...ps), hi = Math.max(...ps);
    if (hi - lo < 0.2) { const m = (hi + lo) / 2; lo = m - 0.1; hi = m + 0.1; }
    const x = (t) => (t1 > t0 ? (t - t0) / (t1 - t0) : 0) * (w - 4) + 2;
    const y = (p) => h - 2 - (p - lo) / (hi - lo) * (h - 4);
    const pts = history.map((p) => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" ");
    const zero = lo <= 0 && hi >= 0 ? `<line x1="0" x2="${w}" y1="${y(0)}" y2="${y(0)}" style="stroke:var(--muted)" stroke-dasharray="2,2"/>` : "";
    return `<svg width="${w}" height="${h}" role="img" aria-label="ppm history">${zero}
      <polyline fill="none" stroke="currentColor" stroke-width="1.5" points="${pts}"/></svg>`;
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/calibration");
    if (!r.ok) throw new Error("Calibration overview unavailable.");
    const res = await r.json();
    if (!controller && !saving && !window.SDRBOX_REPLAY && res.radios) {
      const previous = $("cal-radio").value, previousId = device()?.receiver_id;
      radios = res.radios;
      sdrbox.patch($("cal-radio"), radios.map(r => `<option value="${esc(r.device)}">${esc(r.device)}${r.busy ? " · busy" : ""}</option>`).join(""));
      if (radios.some(r => r.device === previous)) $("cal-radio").value = previous;
      else if (radios.some(r => !r.busy)) $("cal-radio").value = radios.find(r => !r.busy).device;
      if (previousId !== device()?.receiver_id) {
        resetRadio();
        clearResult();
      }
      if ($("cal-channel").options.length === 1) {
        for (const ch of res.channels) $("cal-channel").add(new Option(ch, ch));
      }
      if (result && result.device !== device()?.device) clearResult();
      $("cal-controls").hidden = false;
      update();
    }
    const rows = Object.entries(res.clocks);
    $("cal-report").hidden = $("cal-rank").hidden = !!window.SDRBOX_REPLAY;
    $("cal-download").hidden = !rows.length || !!window.SDRBOX_REPLAY;
    $("cal-clocks").innerHTML = rows.length
      ? "<tr><th>Radio</th><th>Latest</th><th>Reference</th><th>Range</th><th>Drift/day</th><th>History</th></tr>" +
        rows.map(([dev, s]) => `<tr><td>${esc(dev)}</td><td>${sign(s.latest)}<br><span class="muted small">${esc(sdrbox.when(s.latest_time))}</span></td>
          <td>${esc(s.source || "—")}</td>
          <td class="small">${s.min.toFixed(2)} … ${s.max.toFixed(2)} (${s.count})</td>
          <td class="small">${s.per_day === null ? "-" : s.per_day.toFixed(3)}</td><td>${spark(s.history)}</td></tr>`).join("")
      : '<tr><td class="empty">No measurements yet.</td></tr>';
    $("cal-antennas").innerHTML = res.antennas.length
      ? res.antennas.map((g) => `<div><b>${esc(hz(g.band[0]))} – ${esc(hz(g.band[1]))}</b> on ${esc(g.device)} at gain ${esc(g.gain)}${g.rate ? " · " + g.rate / 1e6 + " MS/s" : ""}${g.bias_tee == null ? "" : " · bias tee " + (g.bias_tee ? "on" : "off")}${g.simulated ? " (simulated)" : ""}:
          ${g.antennas.map((a, i) => `${i + 1}. ${esc(a.antenna)} (${esc(a.signals)} signals, +${esc(a.margin_db)} dB${a.floor_dbfs_hz == null ? "" : ", " + esc(a.floor_dbfs_hz) + " dBFS/Hz"})`).join(" · ")}</div>`).join("")
      : '<span class="muted">Choose Noise sweep and measure two labelled antennas on the same radio. Match the bands, sample rate, bias tee and gains. Switch power off before reconnecting equipment.</span>';
  }

  let inventory = "", loading = false;
  async function refresh() {
    if (loading) return;
    loading = true;
    $("cal-rank").disabled = true;
    try { await load(); }
    catch { $("cal-antennas").textContent = "Could not refresh ranking. Try again."; }
    finally {
      loading = false;
      $("cal-rank").disabled = !!controller || saving;
    }
  }
  $("cal-rank").onclick = refresh;
  sdrbox.panels.push({ async render(status) {
    if (loading || controller || saving) return;
    // React to the existing dashboard event stream without opening USB devices.
    const revision = JSON.stringify(status.devices?.map(d => [d.name, d.key, d.in_use, d.active]));
    if (revision === inventory && Date.now() - last <= (device()?.busy ? 5000 : 60000)) return;
    inventory = revision;
    await refresh();
  } });
})();
