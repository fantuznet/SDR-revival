// Gain & sensitivity panel: each radio's real gain stages (ranges and steps
// from the drivers), what every station runs with and why, the best setting
// stored per radio and band, a Tune button (quick or full sweep, with a
// chart of noise floor and SNR per step), stage sliders to pin a setting by
// hand, decode counts per setting, the TX stages and their caps, and the
// auto-tune policy. See docs/gain.md.
//
// The controls of a radio are built once; refreshes rewrite only the tables
// (through sdrbox.patch, which leaves a control in use alone).
(() => {
  const {esc, api, hz} = sdrbox;
  const patch = (el, html) => (sdrbox.patch ? sdrbox.patch(el, html) : (el.innerHTML = html));
  const box = document.createElement("div");
  box.innerHTML = `<h2>Gain &amp; sensitivity <span class="sub">per radio and band, auto-tuned</span></h2>
    <div class="card" id="gn-card">
      <div class="small muted">Each radio's real gain stages. Stations without a gain of their own are tuned
        right before they start when the radio has no fresh setting for the band, then learn from what they decode.
        <a href="https://github.com/fantuznet/sdr-revival/blob/main/docs/gain.md" target="_blank" rel="noopener">How it works</a></div>
      <details id="gn-policy-box" style="margin:8px 0"><summary class="small"><b>Auto-tune policy</b> <span class="muted" id="gn-policy-sum"></span></summary>
        <div class="row small" style="flex-wrap:wrap;gap:8px;margin-top:6px">
          <label>Before a station starts <select id="gn-prelaunch">
            <option value="quick">quick tune when needed</option><option value="stored">use stored only</option><option value="off">off (programs' default)</option></select></label>
          <label>Learn from decodes <select id="gn-refine">
            <option value="off">off</option><option value="observe">observe</option><option value="explore">explore (try neighbours)</option></select></label>
          <label>Re-tune after <input id="gn-age" type="number" min="1" step="1" style="width:60px"> days</label>
          <label>Headroom <input id="gn-headroom" type="number" min="0" step="0.5" style="width:56px"> dB</label>
          <label>Knee <input id="gn-knee" type="number" min="1" step="0.5" style="width:56px"> dB</label>
          <label>Trial <input id="gn-trial" type="number" min="1" step="1" style="width:52px"> h</label>
          <label>Airspy <select id="gn-airspy"><option>linearity</option><option>sensitivity</option></select></label>
          <label title="The HackRF RF amp gives the best noise figure and overloads first"><input type="checkbox" id="gn-amp"> HackRF RX amp in tuning</label>
          <button id="gn-policy-save">Save</button>
        </div>
      </details>
      <div class="err small" id="gn-err" role="alert" style="white-space:pre-wrap"></div>
      <div id="gn-radios"></div>
      <div id="gn-last"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, state = null;
  const built = new Map();  // radio name -> element
  const age = (t) => {
    if (!t) return "-";
    const s = Date.now() / 1000 - t;
    return s < 3600 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`;
  };
  const dB = (v) => (v === null || v === undefined ? "-" : `${v} dB`);

  async function detail(r) { try { return (await r.json()).detail || r.statusText; } catch { return r.statusText; } }
  async function run(btn, label, url, json) {
    $("gn-err").textContent = "";
    const done = sdrbox.running ? sdrbox.running(btn, label) : () => {};
    try {
      const r = await api(url, {method: "POST", json});
      if (!r.ok) { $("gn-err").textContent = await detail(r); return null; }
      return await r.json();
    } catch (e) { $("gn-err").textContent = String(e.message || e); return null; }
    finally { done(); }
  }

  function stageText(s) {
    if (s.name === "AMP") return "0 off / 14 on (about 11 dB)";
    return s.values ? `${s.values[0]}…${s.values[s.values.length - 1]} dB (${s.values.length} steps)` : `${s.min}…${s.max} dB, step ${s.step}`;
  }

  // Sliders for the radio's stages (or the Airspy preset + step).
  function controls(radio) {
    const sliders = radio.stages.map((s) => {
      const def = radio.defaults[s.name] ?? (s.values ? s.values[Math.floor(s.values.length * 0.6)] : s.min);
      const max = s.values ? s.values.length - 1 : s.max, min = s.values ? 0 : s.min, step = s.values ? 1 : s.step;
      const val = s.values ? Math.max(0, s.values.indexOf(def)) : def;
      return `<label class="small" style="display:flex;gap:6px;align-items:center" title="${esc(s.label)}">
        <span style="width:58px">${esc(s.name)}</span>
        <input type="range" data-stage="${esc(s.name)}" min="${min}" max="${max}" step="${step}" value="${val}" style="flex:1">
        <span data-out="${esc(s.name)}" style="width:52px;text-align:right"></span></label>`;
    }).join("");
    const preset = radio.presets.length
      ? `<label class="small" style="display:flex;gap:6px;align-items:center"><select data-preset>
          <option value="">stages by hand</option>${radio.presets.map((p) => `<option>${p}</option>`).join("")}</select>
          <input type="range" data-step min="0" max="21" step="1" value="14" style="flex:1"><span data-stepout style="width:28px"></span></label>`
      : "";
    return preset + sliders;
  }

  function readSetting(el, radio) {
    const p = el.querySelector("[data-preset]");
    if (p && p.value) return {preset: p.value, step: Number(el.querySelector("[data-step]").value)};
    const stages = {};
    for (const s of radio.stages) {
      const v = Number(el.querySelector(`[data-stage="${s.name}"]`).value);
      stages[s.name] = s.values ? s.values[v] : v;
    }
    return {stages};
  }

  function showOutputs(el, radio) {
    for (const s of radio.stages) {
      const v = Number(el.querySelector(`[data-stage="${s.name}"]`).value);
      el.querySelector(`[data-out="${s.name}"]`).textContent = s.name === "AMP"
        ? (v ? "On" : "Off") : `${s.values ? s.values[v] : v} dB`;
    }
    const p = el.querySelector("[data-preset]");
    if (p) {
      el.querySelector("[data-stepout]").textContent = el.querySelector("[data-step]").value;
      el.querySelectorAll("[data-stage]").forEach((x) => (x.disabled = !!p.value));
      el.querySelector("[data-step]").disabled = !p.value;
    }
  }

  function setSliders(el, radio, setting) {
    if (!setting) return;
    const p = el.querySelector("[data-preset]");
    if (setting.preset && p) { p.value = setting.preset; el.querySelector("[data-step]").value = setting.step; }
    else if (setting.stages) {
      if (p) p.value = "";
      for (const s of radio.stages) {
        const v = setting.stages[s.name];
        if (v === undefined) continue;
        el.querySelector(`[data-stage="${s.name}"]`).value = s.values ? Math.max(0, s.values.indexOf(v)) : v;
      }
    }
    showOutputs(el, radio);
  }

  function build(radio) {
    // One fold per radio: the page was ~1700 px with every radio open. Open at
    // first only where a station runs; the user's own open/close then sticks.
    const el = document.createElement("details");
    el.className = "job";
    el.style.margin = "8px 0";
    el.open = radio.stations.some((s) => s.state === "running");
    const firstFreq = (radio.stations.find((s) => s.freq) || {}).freq;
    el.innerHTML = `<summary style="cursor:pointer"><b>${esc(radio.name)}</b> <span class="muted small" data-head></span>
        <span class="small" data-sum></span></summary>
      <div class="small muted" data-stages></div>
      <div class="small" data-amp></div>
      <div style="display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));margin-top:6px">
        <div><b class="small">Running with</b><div data-running class="small"></div>
          <div class="row small" style="margin-top:6px;flex-wrap:wrap">
            <input data-freq style="flex:none;width:130px" value="${firstFreq ? (firstFreq / 1e6).toFixed(3) + "M" : ""}" placeholder="frequency, e.g. 144.8M" aria-label="Frequency to tune at">
            <select data-mode aria-label="Tune mode" style="flex:none;width:auto"><option value="quick">quick</option><option value="full">full sweep</option></select>
            <label title="Stop the station using this radio while tuning, then start it again"><input type="checkbox" data-pause> pause the station</label>
            <button data-tune class="primary">Tune now</button>${radio.calibrates ? `<button data-calibrate title="Measure and remove the bladeRF's constant offset at this frequency. Receives only. Also done at every station start.">Calibrate now</button>` : ""}${radio.driver === "hackrf" ? `<button data-ampcheck title="Listens to FM radio with the receive amplifier off and on for a few seconds. A broken one makes signals weaker instead of stronger.">Check the amplifier</button>` : ""}<button data-cancel hidden>Cancel</button></div></div>
        <div><b class="small">Set by hand</b> <span class="muted small">pinned per band, wins over tuning</span>
          <div data-controls>${controls(radio)}</div>
          <div class="row small" style="flex-wrap:wrap"><input data-band list="gn-bands" placeholder="band, e.g. 2m" aria-label="Band to pin" style="width:130px">
            <button data-pin>Pin for band</button><button data-unpin>Unpin</button></div></div>
      </div>
      <div data-bands style="margin-top:6px;overflow:auto"></div>
      <div data-tx class="small" style="margin-top:4px"></div>`;
    const ctl = el.querySelector("[data-controls]");
    ctl.addEventListener("input", () => showOutputs(el, radio));
    showOutputs(el, radio);
    el.querySelector("[data-tune]").addEventListener("click", async (e) => {
      el.querySelector("[data-cancel]").hidden = false;
      const res = await run(e.target, "Tuning", "/api/gain/tune", {
        device: radio.name, freq: el.querySelector("[data-freq]").value.trim(),
        mode: el.querySelector("[data-mode]").value, pause: el.querySelector("[data-pause]").checked});
      el.querySelector("[data-cancel]").hidden = true;
      if (res) showLast(res);
      load();
    });
    const cal = el.querySelector("[data-calibrate]");
    if (cal) cal.addEventListener("click", async () => {
      if (await run(cal, "Calibrating", "/api/gain/calibrate", {device: radio.name,
        freq: el.querySelector("[data-freq]").value.trim(), pause: el.querySelector("[data-pause]").checked})) load();
    });
    const amp = el.querySelector("[data-ampcheck]");
    if (amp) amp.addEventListener("click", async () => {
      const res = await run(amp, "Listening", "/api/gain/amp", {device: radio.name, pause: el.querySelector("[data-pause]").checked});
      if (res) showAmp(el, res);
      load();
    });
    el.querySelector("[data-cancel]").addEventListener("click", () => api("/api/gain/cancel", {method: "POST"}).catch(() => {}));
    el.querySelector("[data-pin]").addEventListener("click", async (e) => {
      const band = el.querySelector("[data-band]").value.trim();
      if (await run(e.target, "Pinning", "/api/gain/pin", {device: radio.name, band, setting: readSetting(el, radio)})) load();
    });
    el.querySelector("[data-unpin]").addEventListener("click", async (e) => {
      const band = el.querySelector("[data-band]").value.trim();
      if (await run(e.target, "Unpinning", "/api/gain/unpin", {device: radio.name, band})) load();
    });
    el.addEventListener("click", async (e) => {
      const f = e.target.closest("[data-forget]");
      const u = e.target.closest("[data-use]");
      if (f) { if (await run(f, "…", "/api/gain/forget", {device: radio.name, band: f.dataset.forget})) load(); }
      if (u) {
        const b = (state.radios.find((r) => r.name === radio.name) || {bands: []}).bands.find((x) => x.band_key === u.dataset.use);
        if (b) { setSliders(el, radio, b.pin || b.best); el.querySelector("[data-band]").value = b.band_key; }
      }
    });
    return el;
  }

  // What the last check of a HackRF's receive amplifier said.
  function showAmp(el, amp) {
    patch(el.querySelector("[data-amp]"), amp ? `<span class="${amp.verdict === "broken" ? "err" : amp.verdict === "works" ? "" : "muted"}">${esc(amp.text)}</span> <span class="muted">Checked ${age(amp.at)}.</span>` : "");
  }

  function chart(steps, chosen) {
    if (!steps || steps.length < 2) return "";
    const w = 360, h = 124, pad = 26;
    const density = steps.every((s) => Number.isFinite(s.floor_dbfs_hz));
    const units = density ? "dBFS/Hz" : "dBFS/bin";
    const floors = steps.map((s) => density ? s.floor_dbfs_hz : s.floor_db);
    const snrs = steps.map((s) => s.snr_db).filter((v) => v !== null);
    const lo = Math.min(...floors), hi = Math.max(...floors, lo + 6);
    const slo = snrs.length ? Math.min(...snrs) : 0, shi = snrs.length ? Math.max(...snrs, slo + 3) : 1;
    const x = (i) => pad + (i / (steps.length - 1)) * (w - 2 * pad);
    const y = (v) => h - 16 - (v - lo) / (hi - lo) * (h - 50);
    const ys = (v) => h - 16 - (v - slo) / (shi - slo) * (h - 50);
    const fl = floors.map((floor, i) => `${x(i).toFixed(1)},${y(floor).toFixed(1)}`).join(" ");
    const sn = steps.map((s, i) => (s.snr_db === null ? null : `${x(i).toFixed(1)},${ys(s.snr_db).toFixed(1)}`)).filter(Boolean).join(" ");
    const dots = steps.map((s, i) => `<circle cx="${x(i).toFixed(1)}" cy="${y(floors[i]).toFixed(1)}" r="${s.label === chosen ? 5 : s.usable ? 2.5 : 3.5}"
      ${s.usable ? `fill="${s.label === chosen ? "var(--ok)" : "currentColor"}"` : 'fill="var(--card)" stroke="var(--fail)" stroke-width="1.5"'}><title>${esc(s.label)} · floor ${esc(floors[i])} ${units}, SNR ${esc(s.snr_db ?? "-")} dB${s.why ? " · " + esc(s.why) : ""}</title></circle>`).join("");
    return `<svg width="${w}" height="${h}" role="img" aria-label="Noise floor and SNR per gain step" style="max-width:100%">
      <polyline fill="none" stroke="currentColor" stroke-width="1.5" points="${fl}"/>
      ${sn ? `<polyline fill="none" stroke="#38c" stroke-dasharray="4,2" stroke-width="1.5" points="${sn}"/>` : ""}${dots}
      <text x="${pad}" y="${h - 2}" font-size="10" fill="currentColor">${esc(steps[0].label)}</text>
      <text x="${w - pad}" y="${h - 2}" font-size="10" text-anchor="end" fill="currentColor">${esc(steps[steps.length - 1].label)}</text>
      <text x="2" y="10" font-size="10" fill="currentColor">solid: noise floor, ${lo.toFixed(1)} to ${hi.toFixed(1)} ${units} · rings: unusable</text>
      ${snrs.length ? `<text x="2" y="23" font-size="10" fill="currentColor">dashed: SNR, ${slo.toFixed(1)} to ${shi.toFixed(1)} dB</text>` : ""}</svg>`;
  }

  function showLast(t) {
    $("gn-last").innerHTML = `<div class="job"><b class="small">Last tune:</b> ${esc(t.device)} · ${esc(t.band_key)} · <b>${esc(t.label)}</b>
      <span class="muted small">${esc(t.reason || "")} (${t.seconds} s)${t.restarted && t.restarted.length ? " · restarted " + esc(t.restarted.join(", ")) : ""}</span>
      ${(t.warnings || []).map((w) => `<div class="err small">${esc(w)}</div>`).join("")}
      <div>${chart(t.steps, t.label)}</div></div>`;
  }

  // The one line on a folded radio: what runs with which gain, and the pinned bands.
  function summary(radio) {
    const parts = [];
    for (const s of radio.stations.filter((x) => x.state === "running")) {
      const a = s.applied;
      const g = s.gain !== null ? `gain ${s.gain}` : s.stages ? "own stages" : s.gain_mode === "agc" ? "AGC" : a && a.label ? a.label : "program default";
      parts.push(`${s.station}: ${g}`);
    }
    if (!parts.length) parts.push(radio.stations.length ? "idle" : "no stations");
    const pinned = radio.bands.filter((b) => b.pin).map((b) => b.band_key);
    parts.push(pinned.length ? `pinned: ${pinned.join(", ")}` : "nothing pinned");
    return "· " + parts.join(" · ");
  }

  function render(res) {
    state = res;
    const p = res.policy;
    $("gn-policy-sum").textContent = `· before start: ${p.prelaunch} · learn: ${p.refine} · re-tune after ${p.max_age_days} days`;
    if (!$("gn-policy-box").open) {
      $("gn-prelaunch").value = p.prelaunch; $("gn-refine").value = p.refine; $("gn-age").value = p.max_age_days;
      $("gn-headroom").value = p.headroom_db; $("gn-knee").value = p.knee_db; $("gn-trial").value = p.trial_hours;
      $("gn-airspy").value = p.airspy_preset; $("gn-amp").checked = p.hackrf_rx_amp;
    }
    if (!document.getElementById("gn-bands")) {
      const dl = document.createElement("datalist"); dl.id = "gn-bands";
      dl.innerHTML = res.band_names.map((b) => `<option value="${esc(b)}">`).join("");
      box.appendChild(dl);
    }
    if (!res.radios.length) { patch($("gn-radios"), `<div class="muted small">No RTL-SDR, Airspy, HackRF or bladeRF in the stations file.</div>`); return; }
    for (const radio of res.radios) {
      if (!built.has(radio.name)) { const el = build(radio); built.set(radio.name, el); $("gn-radios").appendChild(el); }
      const el = built.get(radio.name);
      el.querySelector("[data-head]").textContent = `${radio.driver}${radio.key ? " · " + radio.key : ""}${radio.present ? "" : " · not plugged in"}`;
      el.querySelector("[data-sum]").textContent = summary(radio);
      patch(el.querySelector("[data-stages]"), "Stages: " + radio.stages.map((s) => `<span title="${esc(s.label)}">${esc(s.name)} ${esc(stageText(s))}</span>`).join(" · ") +
        ` · no setting: ${esc(radio.agc)}`);
      showAmp(el, radio.amp);
      patch(el.querySelector("[data-running]"), radio.stations.length ? radio.stations.map((s) => {
        const a = s.applied;
        const what = s.gain !== null ? `own gain ${s.gain}` : s.stages ? "own gain_stages" : s.gain_mode === "agc" ? "AGC (gain: agc)"
          : s.why_not ? esc(s.why_not) : a && a.label ? `<b>${esc(a.label)}</b> (${esc(a.source)})` : "program default";
        return `<div><span class="dot ${s.state === "running" ? "ok" : "muted"}"></span>${esc(s.station)} · ${esc(s.band)}${s.freq ? " · " + esc(hz(s.freq)) : ""} · ${what}</div>`;
      }).join("") : `<span class="muted">No stations on this radio.</span>`);
      patch(el.querySelector("[data-bands]"), radio.bands.length ? `<table class="small"><tr><th>Band</th><th>Setting</th><th>From</th><th>Floor (dBFS/Hz)</th><th>Floor rise</th><th>SNR</th><th>Headroom</th><th>When</th>${radio.calibrates ? "<th>Offset removed</th>" : ""}<th>Decodes per setting</th><th></th></tr>` +
        radio.bands.map((b) => {
          const m = b.measure || {};
          const traffic = Object.entries(b.traffic).map(([lab, t]) => `${esc(lab)}: ${t.per_hour}/h (${t.msgs} in ${t.hours} h${t.snr !== null ? `, SNR ${t.snr}` : ""})`).join("<br>");
          const setting = b.pin ? `<b>${esc(b.pin_label)}</b> 📌` : `<b>${esc(b.label || "-")}</b>${b.trial ? ` · trying ${esc(b.trial.label)}` : ""}`;
          return `<tr><td>${esc(b.band_key)}</td><td>${setting}</td><td>${esc(b.pin ? "pinned" : b.method || "-")}${b.outdated && !b.pin ? ` <span class="warn-text" title="An older tuner often chose far too little gain on an Airspy. The next start of a station tunes again; Tune now does it at once.">older tuner: tune again</span>` : ""}${b.failed ? ` <span class="err" title="${esc(b.failed)}">⚠</span>` : ""}</td>
            <td>${esc(m.floor_dbfs_hz ?? "-")}</td><td>${dB(m.rise_db)}</td><td>${dB(m.snr_db)}</td><td>${dB(m.headroom_db)}</td><td>${age(b.tuned_at)}</td>${radio.calibrates ? `<td>${b.dc ? `<span title="I ${esc(b.dc.i)}, Q ${esc(b.dc.q)} at ${esc(b.dc.label)}">${age(b.dc.at)}</span>` : "-"}${b.dc_failed ? ` <span class="err" title="${esc(b.dc_failed)}">⚠</span>` : ""}</td>` : ""}<td>${traffic || "-"}</td>
            <td><button class="small" data-use="${esc(b.band_key)}" title="Load into the sliders">Edit</button> <button class="small" data-forget="${esc(b.band_key)}">Forget</button></td></tr>`;
        }).join("") + "</table>" : `<div class="empty">Nothing stored yet: press Tune now, or start a station.</div>`);
      patch(el.querySelector("[data-tx]"), radio.tx ? `<b>TX stages</b>: ${radio.tx.stages.map((s) => `${esc(s.name)} ${esc(stageText(s))}`).join(" · ")}
        · overall ${radio.tx.overall[0]}…${radio.tx.overall[1]} dB, capped at <b>${radio.tx.max_gain} dB</b> by tx_console max_gain${radio.tx.allow_amp ? " · amp allowed" : " · amp off"} (set on the TX page)` : "");
    }
    for (const [name, el] of built) if (!res.radios.find((r) => r.name === name)) { el.remove(); built.delete(name); }
    if (res.last_tune && !$("gn-last").innerHTML) showLast(res.last_tune);
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/gain");
    if (r.ok) render(await r.json());
  }

  $("gn-policy-save").addEventListener("click", async (e) => {
    const res = await run(e.target, "Saving", "/api/gain/policy", {
      prelaunch: $("gn-prelaunch").value, refine: $("gn-refine").value, max_age_days: Number($("gn-age").value),
      headroom_db: Number($("gn-headroom").value), knee_db: Number($("gn-knee").value), trial_hours: Number($("gn-trial").value),
      airspy_preset: $("gn-airspy").value, hackrf_rx_amp: $("gn-amp").checked});
    if (res) { $("gn-policy-box").open = false; load(); }
  });

  sdrbox.panels.push({ render() { if (Date.now() - last > 30000) return load(); } });
})();
