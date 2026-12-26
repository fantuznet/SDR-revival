// Station check-up (sdrbox/checkup.py): one radio, one frequency, about 20 seconds. The
// noise, the carriers that never stop, the directions the antenna misses, and what to do.
"use strict";
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.id = "p-checkup";
  box.innerHTML = `<h2>Station check-up <span class="sub">noise, carriers that never stop, and what to do</span></h2>
    <div class="card">
      <div class="muted small">Listens for about 20 seconds with one radio. Check again after you changed one
        thing, such as a cable, a power supply or the place of the antenna: the box sets both results side by side.
        It only receives, and never starts by itself.</div>
      <form id="cu-form" class="row" style="align-items:center;flex-wrap:wrap;gap:8px;margin:8px 0">
        <label class="small">Radio <select id="cu-radio"></select></label>
        <label class="small">Frequency <select id="cu-freq"></select></label>
        <label class="small" id="cu-own-label" hidden>MHz <input id="cu-own" type="number" min="1" max="6000" step="any" inputmode="decimal"></label>
        <label class="small" id="cu-pause-label" hidden><input type="checkbox" id="cu-pause"> <span id="cu-pause-text"></span></label>
        <label class="small" id="cu-dc-label" hidden><input type="checkbox" id="cu-dc"> What is connected takes the DC power of this radio</label>
        <button class="primary" id="cu-go" type="submit">Check</button>
        <button id="cu-cancel" type="button" hidden>Cancel</button>
      </form>
      <div class="small" id="cu-status" role="status"></div>
      <div id="cu-results"></div>
      <h3 style="margin:14px 0 4px;font-size:14px">Directions</h3>
      <div class="small" id="cu-coverage"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const DOT = {warn: "warn", ok: "ok"};
  const mhz = (f) => `${+(f / 1e6).toFixed(4)} MHz`;
  let view = null, busy = false, last = 0, timer = 0, mine = false;

  const radio = () => view?.radios.find((r) => r.device === $("cu-radio").value);

  // The form keeps what somebody chose while new answers come in.
  function form() {
    const radios = $("cu-radio"), names = view.radios.map((r) => r.device);
    if ([...radios.options].map((o) => o.value).join() !== names.join()) {
      const before = radios.value;
      radios.replaceChildren(...names.map((n) => new Option(n, n)));
      const free = view.radios.find((r) => r.ok) || view.radios.find((r) => r.take_over);
      radios.value = names.includes(before) ? before : free?.device || names[0] || "";
      frequencies();
    }
    options();
  }
  function frequencies() {
    const list = radio()?.frequencies || [], before = $("cu-freq").value;
    $("cu-freq").replaceChildren(...list.map((f) => new Option(f.label, f.freq)), new Option("Another one", "own"));
    if ([...$("cu-freq").options].some((o) => o.value === before)) $("cu-freq").value = before;
  }
  function options() {
    const r = radio(), run = view.running;
    $("cu-own-label").hidden = $("cu-freq").value !== "own";
    $("cu-pause-label").hidden = !r?.take_over;
    $("cu-pause-text").textContent = r?.take_over ? `Pause ${r.busy} for it` : "";
    $("cu-dc-label").hidden = !r?.bias;
    const why = !r ? "No radio." : r.ok ? "" : !r.take_over ? `${r.device}: ${r.why}`
      : $("cu-pause").checked ? "" : `${r.busy} uses ${r.device}. Allow the pause, or choose another radio.`;
    $("cu-go").disabled = !!run || !!why;
    $("cu-cancel").hidden = !run;
    if (run) {
      const s = Math.max(0, Math.round(view.now - run.from));
      $("cu-status").textContent = `Listening with ${run.device} around ${mhz(run.freq)}, ${s} s` +
        (run.paused.length ? `. ${run.paused.join(", ")} goes on afterwards.` : ".");
    } else $("cu-status").textContent = view.problem || why || (mine ? "Done." : "");
  }

  function result(r) {
    const rows = r.carriers.map((c) => `<tr><td data-label="Carrier">${esc(mhz(c.freq))}${c.multiple ? ` <span class="muted">${esc(c.multiple)} × ${esc(mhz(r.comb.reference))}</span>` : ""}</td>
      <td data-label="Over the noise">${c.channel_db > 0 ? "+" : ""}${esc(c.channel_db.toFixed(1))} dB</td>
      <td data-label="Share of the noise">${esc(c.noise_pct)} %</td>
      <td data-label="From">${c.from === "outside" ? "outside" : "the radio itself"}</td></tr>`).join("");
    const findings = r.findings.map((f) => `<div style="margin:3px 0"><span class="dot ${DOT[f.level] || ""}" style="display:inline-block" aria-hidden="true"></span>
      ${f.level === "warn" ? '<span class="visually-hidden">To do: </span>' : ""}${esc(f.text)}</div>`).join("");
    return `<div style="border-top:1px solid var(--line);padding:8px 0" data-result="${esc(r.device)}">
      <b>${esc(r.device)}</b> around ${esc(mhz(r.freq))} <span class="muted small">${esc(sdrbox.when(r.time))} · noise ${esc(r.floor_dbfs_hz.toFixed(1))} dBFS/Hz at gain ${esc(r.gain)}${r.simulated ? " · simulated" : ""}</span>
      <div class="small">${findings}</div>
      ${rows ? `<details class="small"><summary>${r.carriers.length} carriers from ${esc(mhz(r.span[0]))} to ${esc(mhz(r.span[1]))}</summary>
        <div style="overflow-x:auto"><table><tr><th>Carrier</th><th title="Over the noise of a 12.5 kHz channel">Over the noise</th><th title="Its power, of the noise in the whole band">Share of the noise</th><th>From</th></tr>${rows}</table></div></details>` : ""}</div>`;
  }

  function show(v) {
    view = v;
    form();
    const open = new Set([...document.querySelectorAll("#cu-results details[open]")].map((d) => d.parentElement.dataset.result));
    sdrbox.patch($("cu-results"), v.results.map(result).join("") || '<div class="empty">No check so far.</div>');
    for (const d of document.querySelectorAll("#cu-results details")) if (open.has(d.parentElement.dataset.result)) d.open = true;
    sdrbox.patch($("cu-coverage"), v.coverage.map((c) => `<div style="margin:3px 0"><span class="dot ${c.gaps ? "warn" : "ok"}" style="display:inline-block" aria-hidden="true"></span>
      ${c.device ? `<b>${esc(c.device)}</b>: ` : ""}${esc(c.text)} <span class="muted">${c.source === "online" ? "Comparison with online aircraft" : "Antenna survey"}${c.time ? ", " + esc(sdrbox.when(c.time)) : ""}</span>
      ${c.advice.map((a) => `<div class="muted">${esc(a)}</div>`).join("")}</div>`).join("") +
      `<div class="muted">A short check cannot tell where the antenna hears nothing. The <a href="/spectrum#p-antenna-survey">Antenna survey</a> listens for longer, and shows it here${v.coverage.length ? "" : " when it has run once"}.</div>`);
    clearTimeout(timer);
    if (v.running) timer = setTimeout(load, 1500);
  }

  async function ask(url, options) {
    try {
      const r = await api(url, options);
      const data = await r.json().catch(() => ({}));
      if (!r.ok) { $("cu-status").textContent = String(data.detail || r.statusText); return; }
      show(data);
    } catch (e) { $("cu-status").textContent = String(e.message || e); }
  }
  async function load() {
    if (busy) return;
    busy = true; last = Date.now();
    try { await ask("/api/checkup"); } finally { busy = false; }
  }
  $("cu-radio").addEventListener("change", () => {
    $("cu-pause").checked = $("cu-dc").checked = false;  // a yes was for the other radio
    frequencies(); options();
  });
  $("cu-freq").addEventListener("change", options);
  $("cu-pause").addEventListener("change", options);
  $("cu-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const own = $("cu-freq").value === "own";
    const freq = own ? Math.round(+$("cu-own").value * 1e6) : +$("cu-freq").value;
    if (!freq) { $("cu-status").textContent = "Give a frequency in MHz."; return; }
    mine = true;
    ask("/api/checkup/run", {method: "POST", json: {device: $("cu-radio").value, receiver_id: radio()?.receiver_id, freq,
      take_over: !$("cu-pause-label").hidden && $("cu-pause").checked,
      confirm_dc: !$("cu-dc-label").hidden && $("cu-dc").checked}});
  });
  $("cu-cancel").addEventListener("click", () => ask("/api/checkup/cancel", {method: "POST"}));
  sdrbox.panels.push({render: () => { if (Date.now() - last > 15000 && !view?.running) load(); }});
})();
