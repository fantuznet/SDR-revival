// The named, local companion to the portable System hardware report.
"use strict";
(() => {
  const box = document.createElement("div");
  box.innerHTML = `<h2>Receiver diagnostics <span class="sub">inventory, clock and stream</span></h2>
    <div class="card" style="overflow-wrap:anywhere">
      <button id="rh-refresh" type="button">Read snapshot</button>
      <span class="muted small" role="status" id="rh-time">Uses existing observations. No new probes.</span>
      <p class="small">For help with clocks and converters, open <strong>Guided setup</strong> on a receiver in the snapshot.</p>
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
  function setup(guide, r, answers) {
    add(guide, "p", "Optional. Answers stay on this page. They never probe radios, switch power or edit settings.", "small muted");
    function ask(question, options, value) {
      const label = add(guide, "label", question);
      label.style.cssText = "display:block;margin-top:8px";
      const choice = add(label, "select", "");
      choice.style.cssText = "display:block;width:100%;margin-top:4px";
      for (const [key, text] of Object.entries(options)) add(choice, "option", text).value = key;
      choice.value = value || "";
      return choice;
    }
    const clock = ask("Is an external clock connected?", {
      "": "Not sure", internal: "No · internal clock", external: "Yes · external reference", shared: "Yes · shared between radios"
    }, answers.clock);
    const path = ask("Which converter is in the antenna path?", {
      "": "Not sure", direct: "No converter", up: "HF upconverter", down: "Downconverter or LNB"
    }, answers.path);
    const advice = add(guide, "div", "", "small");
    advice.setAttribute("role", "status");
    const reset = add(guide, "button", "Clear answers", "small");
    reset.type = "button";
    function update() {
      answers.clock = clock.value;
      answers.path = path.value;
      reset.disabled = !clock.value && !path.value;
      advice.replaceChildren();
      if (!clock.value) {
        add(advice, "p", "Trace the clock cable separately from the antenna cable. Check the model for a reference input.");
      } else {
        const internal = clock.value === "internal";
        if (r.expected_clock && r.expected_clock !== (internal ? "internal" : "external")) {
          add(advice, "p", "Your answer differs from the clock setting above. Check the wiring and expected source.", "warn-text");
        }
        if (internal) {
          const tip = add(advice, "p", "Measure frequency error against a stable signal in ");
          add(tip, "a", "Calibration").href = sdrboxNav.href("spectrum") + "#p-calibration";
          tip.append(".");
        } else {
          const tip = add(advice, "p", "Check the input frequency and voltage limits. ");
          add(tip, "a", "Clock reference").href = sdrboxNav.href("spectrum") + "#p-clock-reference";
          tip.append(" can probe supported idle radios. A cable alone cannot confirm lock.");
          if (clock.value === "shared") tip.append(" A shared reference alone cannot align sample starts or phase.");
        }
      }
      if (!path.value) {
        add(advice, "p", "Look for a converter between the antenna and receiver. Check its local oscillator (LO) label.");
        return;
      }
      if (path.value === "down") {
        if (r.active_job?.bias_tee_requested) {
          add(advice, "p", "The active station requests bias power. Verify the actual voltage before connecting an LNB.", "warn-text");
        } else if (r.bias_tee_default) {
          add(advice, "p", "The receiver defaults to bias power on. Verify the actual voltage before connecting an LNB.", "warn-text");
        }
        add(advice, "p", "Keep the receiver bias tee off for an LNB. Isolate its supply with a DC block toward the receiver.", "warn-text");
        add(advice, "p", "Check the active local oscillator (LO) and spectrum inversion. A 9,750 MHz LO shifts 10,489.75 MHz to 739.75 MHz. Try this offline example.");
        add(advice, "code", "sdrdsp converter --rf 10489.75M --preset ku-9750");
        return;
      }
      const tip = add(advice, "p", path.value === "up"
        ? "Check the active local oscillator (LO) and apply the offset once. A 120 MHz SpyVerter shifts 7.1 MHz to 127.1 MHz. "
        : "Leave the converter offset at zero. For HF, check that the selected input covers the signal frequency. ");
      add(tip, "a", "Plan the dial frequency in HF listening").href = sdrboxNav.href("ham") + "#p-hf-listening";
    }
    guide.addEventListener("change", update);
    reset.addEventListener("click", () => {
      clock.value = path.value = "";
      update();
      clock.focus();
    });
    update();
  }
  function receiver(grid, r, answers) {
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
    const guide = add(card, "details", "");
    add(guide, "summary", "Guided setup").setAttribute("aria-label", "Guided setup for " + r.name);
    guide.addEventListener("toggle", () => {
      answers.open = guide.open;
      if (guide.open && !guide.querySelector("select")) setup(guide, r, answers);
    });
    guide.open = Boolean(answers.open);
  }
  // Keep only the last snapshot's choices (up to 32). Names can be truncated
  // at 64 characters. Never associate answers across ambiguous identities.
  let choices = new Map();
  function show(data) {
    const view = document.createDocumentFragment();
    add(view, "p", "USB error lines across the host · " + (data.usb_error_lines ?? "monitor unavailable"));
    for (const clock of data.gpsdo || []) {
      add(view, "p", `${clock.model || "GPSDO"} · GPS ${lock(clock.gps_lock)} · PLL ${lock(clock.pll_lock)} · ${age(data.gpsdo_age_s)}`);
    }
    if (!data.radios.length) add(view, "p", "No receivers configured.");
    const grid = add(view, "div", "");
    grid.style.cssText = "display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(min(100%,265px),1fr))";
    const next = new Map();
    for (const r of data.radios) {
      const key = JSON.stringify([data.simulated, r.name, r.driver, r.remote]);
      const answers = choices.get(key) || {};
      if (r.name.length < 64) next.set(key, answers);
      receiver(grid, r, answers);
    }
    choices = next;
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
