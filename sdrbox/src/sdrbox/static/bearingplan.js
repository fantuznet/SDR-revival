// Offline setup comparison. Only the Compare button asks for a calculation.
"use strict";
(() => {
  const box = document.createElement("div");
  box.innerHTML = `<h2>Direction finding <span class="sub">compare receive setups</span></h2>
    <div class="card">
      <div class="muted small">Plan a trial with a known beacon. This does not tune radios or measure a bearing.</div>
      <form id="df-form" style="margin:12px 0">
        <div style="display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(min(100%,215px),1fr))">
          <label>Frequencies in MHz (up to 16)
            <input name="frequencies" required maxlength="528" value="28, 145, 433.92"></label>
          <label>Longest baseline (metres)
            <input name="spacing" required type="number" min="0.001" max="1000" value="3" step="any"></label>
          <label>Equipment
            <select name="equipment">
              <option value="mixed">Separate SDRs</option>
              <option value="single">One switched receiver</option>
              <option value="kraken">KrakenSDR</option>
            </select></label>
          <label>Channels in the trial
            <select name="channels"><option value="">Auto · 2 channels</option>
              <option>1</option><option>2</option><option>3</option><option>4</option><option>5</option>
            </select></label>
          <label>Timing
            <select name="clock">
              <option value="independent">Independent clocks</option>
              <option value="reference">Shared 10 MHz only</option>
              <option value="verified">Alignment and phase verified</option>
            </select></label>
          <label>Method
            <select name="method">
              <option value="auto">Recommend a method</option>
              <option value="switched">Switched levels</option>
              <option value="pair">Phase pair</option>
              <option value="triangle">Phase triangle</option>
              <option value="array">Phase array</option>
            </select></label>
          <label>Signal
            <select name="mode">
              <option value="auto">Recommend a signal</option>
              <option value="carrier">Steady carrier</option><option value="am">AM</option>
              <option value="fm">FM</option><option value="ssb">SSB</option>
              <option value="digital">Digital</option><option value="burst">Bursts</option>
            </select></label>
          <label>Antenna
            <select name="antenna">
              <option value="auto">Recommend an antenna</option>
              <option value="omni">Omnidirectional</option><option value="dipole">Dipole</option>
              <option value="directional">Directional</option><option value="yagi">Yagi</option>
              <option value="loop">Loop</option>
            </select></label>
        </div>
        <p class="small muted">Shared 10 MHz alone cannot establish phase. Count only channels checked together
          at every frequency. Keep independent monitors outside that group.</p>
        <button class="primary" type="submit">Compare setups</button>
        <button type="reset">Reset</button>
        <span class="small" id="df-status" role="status"></span>
      </form>
      <div id="df-result"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const form = box.querySelector("form"), result = box.querySelector("#df-result"), status = box.querySelector("#df-status");
  for (const field of form.querySelectorAll("input, select")) field.style.cssText = "display:block;width:100%;margin-top:4px";
  const label = (name, value) => [...form.elements[name].options].find(o => o.value === value)?.text || value;
  function autoChannels() {
    const count = {mixed: 2, single: 1, kraken: 5}[form.elements.equipment.value];
    form.elements.channels.options[0].text = count === 1 ? "Auto · 1 channel" : `Auto · ${count} channels`;
  }
  form.elements.equipment.addEventListener("change", autoChannels);
  function line(parent, tag, text, style = "") {
    const el = document.createElement(tag);
    el.textContent = text;
    el.className = style;
    parent.appendChild(el);
    return el;
  }
  function render({plans, qualification}) {
    const fragment = document.createDocumentFragment();
    const cards = line(fragment, "div", "");
    cards.style.cssText = "display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr))";
    const metres = m => +m.toPrecision(4) + " m";
    for (const p of plans) {
      const card = line(cards, "div", "", "card");
      line(card, "strong", (p.frequency_hz / 1e6) + " MHz · " + p.suitability,
        p.ready ? (p.suitability === "preferred" ? "ok-text" : "warn-text") : "err");
      line(card, "p", ["method", "mode", "antenna"].map(k => label(k, p[k])).join(" · "));
      const phase = p.method !== "switched";
      const spacing = !phase ? "Phase spacing does not apply" : p.suggested_spacing_m == null ?
        "No recommended spacing in range" : "Try " + metres(p.suggested_spacing_m) + " spacing";
      line(card, "div", "Half wavelength " + metres(p.half_wave_m) + " · " + spacing, "small muted");
      const reasons = line(card, "ul", "", "small");
      for (const note of p.reasons) line(reasons, "li", note);
      if (p.alternative) {
        const advice = line(card, "p", "", "small");
        line(advice, "strong", "Alternative · ");
        advice.append(p.alternative);
      }
      if (p.ready) {
        const detail = line(card, "details", "", "small");
        line(detail, "summary", "How to test");
        const steps = line(detail, "ol", "");
        for (const step of p.steps) line(steps, "li", step);
      }
    }
    const checks = line(fragment, "ul", "", "small muted");
    for (const note of qualification) line(checks, "li", note);
    result.replaceChildren(fragment);
    status.textContent = plans.filter(p => p.ready).length + " of " + plans.length + " setups suitable for a trial.";
  }
  let active;
  function clear() {
    active?.abort();
    result.replaceChildren();
    status.textContent = "";
  }
  form.addEventListener("input", clear);
  form.addEventListener("reset", () => {
    clear();
    requestAnimationFrame(autoChannels);
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    clear();
    const data = Object.fromEntries(new FormData(form));
    data.spacing = Number(data.spacing);
    if (data.channels) data.channels = Number(data.channels); else delete data.channels;
    const stop = sdrbox.running(form.querySelector("[type=submit]"), "Comparing");
    active = new AbortController();
    const {signal} = active;
    try {
      const response = await sdrbox.api("/api/bearing/plan", {method: "POST", json: data, signal});
      const answer = await response.json();
      if (signal.aborted) return;
      if (!response.ok) status.textContent = answer.detail || "Check the settings and retry.";
      else render(answer);
    } catch {
      if (!signal.aborted) status.textContent = "Comparison failed. Check the server and retry.";
    } finally {
      stop();
    }
  });
  sdrbox.panels.push({render() {}});
})();
