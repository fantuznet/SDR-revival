// The named, local companion to the portable System hardware report.
"use strict";
(() => {
  const box = document.createElement("div");
  box.innerHTML = `<h2>Receiver diagnostics <span class="sub">inventory, clock and stream</span></h2>
    <div class="card" style="overflow-wrap:anywhere">
      <button id="rh-refresh" type="button">Read snapshot</button>
      <span class="muted small" role="status" id="rh-time">Uses existing observations. No new probes.</span>
      <div id="rh-results"></div>
      <div class="small" style="display:flex;flex-wrap:wrap;gap:12px;margin-top:10px">
        <a href="/spectrum#p-clock-reference">Clock reference</a>
        <a href="/spectrum#p-calibration">Calibration</a>
        <a href="/decode#p-satellite-pictures">Scheduled passes</a>
        <a href="/spectrum#p-direction-finding">Direction finding</a>
      </div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const button = box.querySelector("button"), results = box.querySelector("#rh-results"), time = box.querySelector("#rh-time");
  function add(parent, tag, text, style = "") {
    const el = document.createElement(tag);
    el.textContent = text;
    el.className = style;
    parent.appendChild(el);
    return el;
  }
  const source = {external: "external selected", lost: "reference lost", present: "signal only, source unconfirmed", crystal: "local crystal"};
  const age = t => t == null ? "age unknown" : t < 60 ? t + " s ago" : t < 3600 ? Math.floor(t / 60) + " min ago" : Math.floor(t / 3600) + " h ago";
  const lock = yes => yes == null ? "unknown" : yes ? "locked" : "unlocked";
  function receiver(grid, r) {
    const card = add(grid, "div", "", "card");
    add(card, "strong", [r.name, r.driver, r.remote && "remote", r.availability].filter(Boolean).join(" · "));
    const job = r.active_job;
    if (job) {
      add(card, "p", [job.station, job.decoder, job.configured_rate_sps && job.configured_rate_sps / 1e6 + " MS/s",
        job.bias_tee_requested == null ? "" : "Bias request " + (job.bias_tee_requested ? "on" : "off")].filter(Boolean).join(" · "));
      add(card, "div", `Restarts ${job.restarts} · ${job.progress_watch ? "Stalls " + job.stalls : "Progress watch off"}`);
      add(card, "div", `Overflow reports ${job.station_overflow_lines ?? "unknown"} · Messages ${job.messages ?? "unknown"}`);
    }
    const p = r.last_idle_probe, cal = r.last_calibration;
    add(card, "p", "Clock setting " + (r.expected_clock || "unspecified") + " · Last idle check " +
      (p ? (source[p.source] || "unknown") + " (" + age(p.age_s) + ")" : "unavailable"), "small");
    if (p?.usb_mbps) add(card, "div", "At probe · USB " + p.usb_mbps + " Mb/s" + (p.usb_hubs == null ? "" : " · Hubs " + p.usb_hubs), "small");
    if (cal?.ppm != null) add(card, "div", `Last calibration ${cal.ppm} ppm (${age(cal.age_s)})`, "small");
    if (r.failure) add(card, "p", `${r.failed_station} · ${r.failure}. Review its station log before restarting.`, "warn-text");
    if (r.availability === "unavailable" || r.availability === "unresponsive") {
      add(card, "p", "Check connections and inventory before retrying.", "warn-text");
    } else if (p?.source === "lost" || (r.expected_clock === "external" && p?.source === "crystal")) {
      add(card, "p", "Check the reference path and repeat the clock check when idle.", "warn-text");
    } else if (job?.stalls || job?.station_overflow_lines) {
      add(card, "p", "Compare two snapshots. If losses increase, try a lower rate and check USB load.", "warn-text");
    }
  }
  function show(data) {
    const view = document.createDocumentFragment();
    add(view, "p", "USB error lines across the host · " + (data.usb_error_lines ?? "monitor unavailable"));
    for (const clock of data.gpsdo || []) {
      add(view, "p", `${clock.model || "GPSDO"} · GPS ${lock(clock.gps_lock)} · PLL ${lock(clock.pll_lock)} · ${age(data.gpsdo_age_s)}`);
    }
    if (!data.radios.length) add(view, "p", "No receivers configured.");
    const grid = add(view, "div", "");
    grid.style.cssText = "display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(min(100%,265px),1fr))";
    for (const r of data.radios) receiver(grid, r);
    if (data.truncated) add(view, "p", "Only part of this inventory could be shown.", "warn-text");
    add(view, "p", "Messages and overflow reports are station totals since service start. A quiet decoder can be healthy. Cached clock readings cannot verify current phase alignment.", "muted small");
    results.replaceChildren(view);
    time.textContent = (data.simulated ? "Simulation · " : "") + data.generated_utc;
  }
  button.addEventListener("click", async () => {
    const done = sdrbox.running(button, "Reading");
    results.replaceChildren();
    time.textContent = "";
    try {
      const response = await sdrbox.api("/api/system/receivers");
      if (!response.ok) throw new Error();
      show(await response.json());
    } catch {
      time.textContent = "Snapshot unavailable. Check the connection and retry.";
    } finally {
      done();
    }
  });
  sdrbox.panels.push({render() {}});
})();
