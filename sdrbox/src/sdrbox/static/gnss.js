// One-shot receiver on Overview. Tracking owns the sky, history and explicit saves.
// Both pages use the same GPS scheduler, radio lease and authenticated actions.
(() => {
  const {api} = sdrbox;
  const $ = (id) => document.getElementById("gnss-" + id);
  const box = document.createElement("div");
  box.id = "p-gnss-sdr";
  box.innerHTML = `<h2>GNSS-SDR <span class="sub">GPS L1 · 1575.42 MHz</span></h2>
    <div class="card" style="overflow-wrap:anywhere">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <b id="gnss-state">Checking receiver…</b>
        <span id="gnss-time" class="muted small"></span>
        <a id="gnss-tracking" class="small" style="margin-left:auto">Sky plot and calibration →</a>
      </div>
      <div class="row" style="align-items:end;gap:8px;flex-wrap:wrap;margin:12px 0">
        <label class="small" style="max-width:100%">Radio<br>
          <select id="gnss-radio" style="max-width:100%" disabled></select></label>
        <label class="small">Measurement<br>
          <select id="gnss-mode" disabled>
            <option value="fix">Position fix</option>
            <option value="snap">Satellites and clock</option>
          </select></label>
        <label class="small" id="gnss-length">Recording<br>
          <select id="gnss-duration" disabled></select></label>
        <button id="gnss-start" class="primary" type="button" disabled>Run</button>
        <button id="gnss-stop" type="button" hidden>Stop</button>
        <button id="gnss-refresh" type="button" disabled>Refresh</button>
      </div>
      <div id="gnss-hint" class="muted small"></div>
      <div id="gnss-error" class="err small" role="alert"></div>
      <div id="gnss-result" role="status" style="margin-top:8px"></div>
      <details class="small" style="margin-top:8px">
        <summary>Command details</summary>
        <div class="muted">Command outline. The box supplies device identifiers, paths and station settings.</div>
        <code id="gnss-command" style="white-space:pre-wrap"></code>
      </details>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  $("tracking").href = sdrboxNav.href("track") + "#p-gps";

  let view, loading = false, pending = false, lastLoad = 0;
  let expected;
  const radio = () => view?.radios.find((r) => r.name === $("radio").value);
  const fix = () => $("mode").value === "fix";
  const seconds = () => Number($("duration").value) || view.settings.fix_seconds;

  function showResult(r) {
    const last = r?.last;
    if (view.running || !r) return "";
    if (expected?.device === r.name && last?.run_id !== expected.id) {
      return "No matching result for this run. Check Tracking for the latest measurement.";
    }
    if (!last) return "No measurement on this radio yet.";
    const parts = [last.simulated || last.fix?.simulated || view.simulated ? "Simulated" : "Last measurement"];
    parts.push(sdrbox.when(last.time));
    const p = last.fix?.position;
    if (last.fix?.ok && p) {
      parts.push(p.lat.toFixed(6) + ", " + p.lon.toFixed(6) + " · " + Math.round(p.alt) + " m",
        p.sats + " satellites in fix");
    } else if (last.fix) {
      parts.push("No fix · " + (last.fix.why || "Check the antenna and sky view."));
    }
    if (last.error && last.error !== last.fix?.why) parts.push(last.error);
    if (Number.isFinite(last.heard)) parts.push(last.heard + " satellites heard");
    if (Number.isFinite(last.clock?.ppm)) {
      const precise = last.clock.method === "ephemeris";
      parts.push((precise ? "Clock " : "Rough clock ") + last.clock.ppm.toFixed(precise ? 3 : 1) + " ppm");
    }
    return parts.join(" · ");
  }

  function paint() {
    const r = radio();
    const run = view?.running;
    const busy = !!run || pending || loading || !view;
    const queued = !!view?.queue?.length;
    const ready = r?.present && r.idle;
    $("radio").disabled = busy || !view.radios.length;
    $("mode").disabled = busy;
    $("duration").disabled = busy || !fix();
    $("length").hidden = !fix();
    $("start").disabled = busy || queued || !ready;
    $("stop").hidden = !run?.id;
    $("stop").disabled = pending || loading;
    $("stop").dataset.run = run?.id || "";
    $("refresh").disabled = loading || pending;
    if (!view) return;
    const state = run ? "Running · " + run.device : queued ? "GPS queue busy" : ready ? "Ready" : "Radio unavailable";
    $("state").textContent = (view.simulated ? "Simulated · " : "") + state;
    $("time").textContent = run ? Math.round(run.seconds) + " s elapsed" : "";
    const hints = [];
    if (!view.gnss_sdr) hints.push("For position fixes install GNSS-SDR on the box with sudo sdrbox extras install more-decoders.");
    else if (!view.settings.fix_seconds) hints.push("Check gps.fix_seconds in the stations file to enable position fixes.");
    if (!r) hints.push("No GPS L1 radio configured.");
    else {
      if (!run && !ready) hints.push(r.why || "Connect an idle GPS L1 radio.");
      if (queued) hints.push("Run when the queue clears.");
      if (view.simulated) hints.push("Simulation skips the hardware and GNSS-SDR.");
      else {
        if (r.bias_warning) hints.push(r.bias_warning);
        else if (r.driver === "bladerf") hints.push("Use an external supply for the active antenna on a bladeRF x115.");
        else hints.push(r.bias_tee ? "GPS requests antenna power. Check bias tee compatibility." :
          "GPS does not request antenna power. Check the active antenna supply.");
        if (view.settings.keep_iq) hints.push("IQ recordings are kept on disk.");
        hints.push(fix() ? "Record L1, then decode locally. Saving the position is separate." :
          "Check satellite signals and clock error with a short snapshot.");
      }
    }
    $("hint").textContent = hints.join(" ");
    $("result").textContent = showResult(r);
    const args = r ? ["sdrdsp gps snap", r.driver, "--out … --nav …"] : [];
    if (r) {
      if (r.ppm) args.push("--ppm", r.ppm);
      if (fix()) args.push("--fix-seconds", seconds());
      if (!r.bias_tee) args.push("--no-bias-tee");
      if (r.bias_setting) {
        if (r.driver === "rtlsdr") args[1] = "rtlsdr:serial=…";
        args.push("--setting", r.bias_setting);
      }
      if (view.settings.keep_iq) args.push("--keep-iq");
      if (view.simulated) args.push("--simulate");
      else if (fix()) args.push("\ngnss-sdr --config_file=… --log_dir=…");
    }
    $("command").textContent = args.join(" ");
  }

  function update(data) {
    view = data;
    const run = view.running;
    const name = run?.device || $("radio").value;
    const selected = view.radios.find((r) => r.name === name) || view.radios.find((r) => r.idle) || view.radios[0];
    $("radio").replaceChildren(...view.radios.map((r) => new Option(r.name, r.name)));
    if (selected) $("radio").value = selected.name;
    const limit = view.settings.fix_seconds;
    const available = view.gnss_sdr && limit > 0;
    $("mode").options[0].disabled = !available;
    if (run) {
      expected = run;
      $("mode").value = run.fix ? "fix" : "snap";
    } else {
      if (expected && selected?.last?.run_id === expected.id) expected = null;
      if (!available) $("mode").value = "snap";
    }
    const duration = run?.fix ? String(run.fix_seconds) : $("duration").value;
    const options = [45, 60, 90].filter((s) => s <= limit && s !== limit);
    $("duration").replaceChildren(new Option("Default · " + limit + " s", "default"),
      ...options.map((s) => new Option(s + " s", String(s))));
    if (options.includes(Number(duration))) $("duration").value = duration;
  }

  async function request(path, json) {
    const response = await api("/api/gps" + path, json && {method: "POST", json});
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || response.statusText);
    return response.json();
  }

  async function load() {
    if (loading || pending) return;
    loading = true;
    paint();
    try {
      const data = await request("");
      update(data);
    } catch (e) {
      $("error").textContent = e.message;
      $("state").textContent = "Status unavailable";
      $("time").textContent = $("result").textContent = $("command").textContent = "";
      $("hint").textContent = "Refresh to check the receiver again.";
      view = null;
    } finally {
      lastLoad = Date.now();
      loading = false;
      paint();
    }
  }

  async function action(path, json) {
    if (pending || loading) return;
    pending = true;
    $("error").textContent = "";
    paint();
    try {
      const data = await request(path, json);
      if (data.running) update({...view, running: data.running});
    } catch (e) {
      $("error").textContent = e.message;
    } finally {
      pending = false;
      await load();
    }
  }

  $("start").onclick = () => {
    const json = {device: $("radio").value, fix: fix(), immediate: true};
    if (fix() && $("duration").value !== "default") json.fix_seconds = seconds();
    action("/capture", json);
  };
  $("stop").onclick = () => action("/cancel", {id: $("stop").dataset.run});
  $("refresh").onclick = () => { $("error").textContent = ""; load(); };
  for (const id of ["radio", "mode", "duration"]) $(id).onchange = paint;
  sdrbox.panels.push({
    render(status) {
      if (window.SDRBOX_REPLAY) {
        $("state").textContent = "Read-only demo";
        $("hint").textContent = "Connect to a running box to use its GPS receiver.";
        return;
      }
      const run = status.gps?.running;
      if (run && run.id === view?.running?.id) $("time").textContent = Math.round(run.seconds) + " s elapsed";
      // The dashboard already streams progress. Only read the full GPS view
      // on transitions or occasionally to refresh idle receiver availability.
      const age = Date.now() - lastLoad;
      if (age > 60000 || (age > 1000 && run?.id !== view?.running?.id) || (age > 10000 && view?.queue?.length)) load();
    },
  });
})();
