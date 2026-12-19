// Pagers panel: POCSAG, FLEX and 5-tone pages. Listen live on a radio
// (multimon-ng: POCSAG 512/1200/2400 by default, FLEX, FLEX_NEXT, ZVEI, CCIR,
// EEA and EIA as far as the installed multimon-ng has them; DAPNET 439.9875
// MHz by default), see
// the latest pages and who is paged most, decode a SigMF recording with
// sdrdsp's own POCSAG, FLEX or 5-tone decoder, or run the self-test (made-up pages through
// noise, read back). Receive only.
//
// The controls are built once; refreshes only rewrite the tables (radio and
// file lists go through sdrbox.patch, which leaves a select alone in use).
(() => {
  const {esc, api, hz} = sdrbox;
  const patch = (el, html) => (sdrbox.patch ? sdrbox.patch(el, html) : (el.innerHTML = html));
  const box = document.createElement("div");
  box.innerHTML = `<h2>Pagers <span class="sub">POCSAG, FLEX and 5-tone, receive only</span></h2>
    <div class="card" id="pg-card">
      <div class="small" id="pg-notes"></div>
      <div style="display:grid;gap:8px;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));margin:6px 0 10px">
        <div class="job" style="margin:0">
          <b class="small">Listen live</b> <span class="muted small">multimon-ng on a radio</span>
          <div class="row"><select id="pg-radio" aria-label="Radio for the pager decoder"></select></div>
          <div class="row" style="align-items:flex-start;flex-wrap:wrap"><input id="pg-freq" aria-label="Pager channel" title="Pager channel, e.g. 439.9875M (DAPNET)" style="width:130px">
            <fieldset class="small" style="border:0;margin:0;padding:0;min-width:0;flex:1 1 140px"><legend class="muted" style="padding:0">Modes</legend><span id="pg-modes"></span></fieldset></div>
          <div class="row"><button class="primary" id="pg-start">Listen</button><button id="pg-stop">Stop</button></div>
          <div class="small" id="pg-live"></div>
        </div>
        <div class="job" style="margin:0">
          <b class="small">Decode a recording</b> <span class="muted small">SigMF, sdrdsp's own decoders</span>
          <div class="row"><select id="pg-file" aria-label="Recording to decode"></select></div>
          <div class="row"><input id="pg-dfreq" placeholder="channel (blank: centre)" aria-label="Channel in the recording" style="width:150px">
            <select id="pg-baud" aria-label="POCSAG speed" style="flex:none"><option value="auto">any speed</option><option>512</option><option>1200</option><option>2400</option></select></div>
          <div class="row"><select id="pg-dec" aria-label="Decoders" style="flex:none"><option value="pocsag">POCSAG</option><option value="flex">FLEX 1600</option><option value="selcall">5-tone</option><option value="pocsag,flex,selcall">all three</option></select></div>
          <div class="row" style="align-items:center"><button id="pg-decode">Decode</button><button id="pg-cancel" class="small" hidden>Cancel</button>
            <span class="muted small" id="pg-dhint"></span></div>
        </div>
        <div class="job" style="margin:0">
          <b class="small">Self-test</b> <span class="muted small">made-up pages through noise, read back</span>
          <div class="row"><button id="pg-demo">Run self-test</button></div>
          <div class="small" id="pg-demores"></div>
        </div>
      </div>
      <div class="err small" id="pg-err" role="alert" style="white-space:pre-wrap"></div>
      <div id="pg-decoded"></div>
      <h3>Latest pages <span class="muted small" id="pg-count"></span></h3>
      <div class="row small" style="margin:0 0 6px">
        <input id="pg-ric" placeholder="RIC (pager address)" aria-label="Show one RIC" style="width:160px">
        <select id="pg-days" aria-label="How far back" style="flex:none"><option value="1">last day</option><option value="7" selected>last 7 days</option><option value="30">last 30 days</option></select>
      </div>
      <div style="max-height:280px;overflow:auto"><table id="pg-pages"></table></div>
      <h3>Most paged <span class="muted small" id="pg-ricsum"></span></h3>
      <div style="max-height:200px;overflow:auto"><table id="pg-rics"></table></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const when = (t) => new Date(t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit"});
  const FUNC = {0: "numeric", 1: "tone", 2: "tone 2", 3: "alpha"};
  let last = 0, state = null, filesAt = 0, modesBuilt = false;

  async function detail(r) { try { return (await r.json()).detail || r.statusText; } catch { return r.statusText; } }

  function pageTable(items, withStation) {
    if (!items.length) return "";
    const level = (p) => {
      if (Number.isFinite(p.level?.value)) return `${p.level.value} ${esc(p.level.unit)}`;
      if (Number.isFinite(p.level_db)) return `${p.level_db} dBFS (burst)`;
      return '<span class="muted">unavailable</span>';
    };
    return `<tr><th>When</th><th>Speed</th><th>RIC</th><th>Type</th><th>Message</th><th>Level</th>${withStation ? "<th>Station</th>" : ""}</tr>` +
      items.map((p) => `<tr><td class="small">${p.when}</td><td class="small">${esc(p.protocol || "")}</td>
        <td><a href="#" data-ric="${esc(p.ric)}">${esc(p.ric)}</a></td><td class="small">${esc(FUNC[p.function] ?? p.function ?? p.kind ?? "")}</td>
        <td style="word-break:break-word">${esc(p.message)}</td><td class="small">${level(p)}</td>${withStation ? `<td class="small">${esc(p.station || "")}</td>` : ""}</tr>`).join("");
  }

  function renderModes(res) {
    if (modesBuilt) return;
    modesBuilt = true;
    $("pg-freq").value = (res.dapnet_hz / 1e6).toFixed(4) + "M";
    $("pg-modes").innerHTML = res.modes.map((m) =>
      `<label style="white-space:nowrap;margin-right:8px"><input type="checkbox" value="${esc(m)}" ${res.default_modes.includes(m) ? "checked" : ""}> ${esc(m.replace("POCSAG", ""))}</label>`).join(" ");
  }

  function render(res) {
    state = res;
    renderModes(res);
    $("pg-notes").innerHTML = [
      "DAPNET (439.9875 MHz) is amateur paging: fine to receive and read. Other paging is often not meant for the public.",
      ...res.notes,
    ].map((n) => `<div class="muted">${esc(n)}</div>`).join("");
    const radios = res.receivers.filter((r) => r.device);
    patch($("pg-radio"), radios.length
      ? radios.map((r) => `<option value="${esc(r.device)}" ${r.ok ? "" : "disabled"} title="${esc(r.why || "")}">${esc(r.device)}${r.ok ? "" : " · " + esc(r.why || "")}</option>`).join("")
      : `<option disabled>${esc((res.receivers[0] || {}).why || "no radios configured")}</option>`);
    const live = res.running.filter((r) => ["running", "starting", "restarting"].includes(r.state));
    $("pg-live").innerHTML = res.running.length
      ? res.running.map((r) => `<div><span class="dot ${r.state === "running" ? "ok" : r.state === "failed" ? "fail" : "warn"}"></span>
          ${esc(r.station)} · ${esc(hz(r.freq))} · ${esc(r.modes.join(" "))} · ${esc(r.state)}</div>`).join("")
      : `<span class="muted">No pager decoder running.</span>`;
    $("pg-stop").disabled = !live.length;
    $("pg-cancel").hidden = !res.decoding;
    if (!res.store) {
      $("pg-count").textContent = "";
      $("pg-pages").innerHTML = `<tr><td class="empty">The message store is off (--no-store): live pages are not kept.</td></tr>`;
      $("pg-rics").innerHTML = "";
      return;
    }
    $("pg-count").textContent = `${res.total}${res.capped ? "+" : ""} in ${res.days < 1.5 ? "the last day" : `${res.days} days`}`;
    const rows = res.items.map((p) => ({...p, when: when(p.time)}));
    $("pg-pages").innerHTML = pageTable(rows, true) ||
      `<tr><td class="empty">No pages yet. Pick a radio and press Listen (DAPNET 439.9875 MHz), or decode a recording above.</td></tr>`;
    const protos = Object.entries(res.protocols).map(([k, v]) => `${k} ${v}`).join(", ");
    $("pg-ricsum").textContent = res.ric_count ? `${res.ric_count} RICs${protos ? " · " + protos : ""}` : "";
    $("pg-rics").innerHTML = res.rics.length
      ? "<tr><th>RIC</th><th>Pages</th><th>Last</th><th>Last message</th></tr>" +
        res.rics.map((r) => `<tr><td><a href="#" data-ric="${esc(r.ric)}">${esc(r.ric)}</a></td><td>${r.count}</td>
          <td class="small">${when(r.last)}</td><td class="small" style="word-break:break-word">${esc(r.message)}</td></tr>`).join("")
      : `<tr><td class="empty">No pager addresses heard yet.</td></tr>`;
  }

  async function load() {
    last = Date.now();
    const q = new URLSearchParams({days: $("pg-days").value});
    if ($("pg-ric").value.trim()) q.set("ric", $("pg-ric").value.trim());
    const r = await api("/api/pagers?" + q);
    if (r.ok) render(await r.json());
    if (Date.now() - filesAt > 60000) loadFiles();
  }

  async function loadFiles() {
    filesAt = Date.now();
    const r = await api("/api/pagers/files");
    if (!r.ok) return;
    const res = await r.json();
    $("pg-decode").disabled = !res.files.length;
    $("pg-dhint").textContent = res.files.length ? "" : "No recordings yet: make a SigMF capture on the Lab page.";
    patch($("pg-file"), res.files.length
      ? res.files.map((f) => `<option value="${esc(f.path)}">${esc(f.path)}</option>`).join("")
      : `<option value="" disabled selected>No SigMF recordings in ${esc(res.data_dir)}</option>`);
  }

  async function run(btn, label, url, json) {
    $("pg-err").textContent = "";
    const done = sdrbox.running ? sdrbox.running(btn, label) : () => {};
    try {
      const r = await api(url, {method: "POST", json});
      if (!r.ok) { $("pg-err").textContent = await detail(r); return null; }
      return await r.json();
    } catch (e) { $("pg-err").textContent = String(e.message || e); return null; }
    finally { done(); }
  }

  function showDecoded(res, title) {
    const rows = res.pages.map((p) => ({...p, message: p.text, when: `${p.time.toFixed(1)} s`}));
    $("pg-decoded").innerHTML = `<h3>${esc(title)} <span class="muted small">${res.pages.length} pages</span></h3>` +
      (rows.length ? `<div style="max-height:220px;overflow:auto"><table>${pageTable(rows, false)}</table></div>` : `<div class="muted small">No pages found.</div>`);
  }

  $("pg-start").addEventListener("click", async () => {
    const modes = [...$("pg-modes").querySelectorAll("input:checked")].map((c) => c.value);
    if (!modes.length) { $("pg-err").textContent = "Pick at least one mode."; return; }
    await run($("pg-start"), "Starting", "/api/pagers/start", {device: $("pg-radio").value, freq: $("pg-freq").value.trim(), modes});
    load();
  });
  $("pg-stop").addEventListener("click", async () => {
    $("pg-err").textContent = "";
    const done = sdrbox.running($("pg-stop"), "Stopping");
    try {
      for (const r of (state ? state.running : []).filter((x) => ["running", "starting", "restarting"].includes(x.state))) {
        const res = await api(`/api/stations/${encodeURIComponent(r.station)}/stop`, {method: "POST"});
        if (!res.ok) $("pg-err").textContent = await detail(res);
      }
    } catch (e) {
      if (e.message !== "login required") $("pg-err").textContent = String(e.message || e);
    } finally { done(); }
    await load();
  });
  $("pg-decode").addEventListener("click", async () => {
    if (!$("pg-file").value) { $("pg-err").textContent = "No recording picked."; return; }
    $("pg-cancel").hidden = false;
    const res = await run($("pg-decode"), "Decoding", "/api/pagers/decode",
      {path: $("pg-file").value, freq: $("pg-dfreq").value.trim(), baud: $("pg-baud").value, decoders: $("pg-dec").value});
    $("pg-cancel").hidden = true;
    if (res) showDecoded(res, `${res.input} · ${res.frequency ? (res.frequency / 1e6).toFixed(4) + " MHz · " : ""}${res.seconds} s${res.truncated ? " (first part only)" : ""}`);
  });
  $("pg-cancel").addEventListener("click", () => api("/api/pagers/cancel", {method: "POST"}).catch(() => {}));
  $("pg-demo").addEventListener("click", async () => {
    const res = await run($("pg-demo"), "Testing", "/api/pagers/demo");
    if (!res) return;
    $("pg-demores").innerHTML = res.ok
      ? `<span class="dot ok"></span> Decoder works: ${res.sent.length} pages at 512, 1200 and 2400 baud read back (${res.took_s} s).`
      : `<span class="dot fail"></span> Some pages were not read back.`;
    showDecoded(res, "Self-test pages");
  });
  box.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-ric]");
    if (!a) return;
    e.preventDefault();
    $("pg-ric").value = $("pg-ric").value === a.dataset.ric ? "" : a.dataset.ric;
    load();
  });
  $("pg-ric").addEventListener("change", load);
  $("pg-days").addEventListener("change", load);

  sdrbox.panels.push({ render() { if (Date.now() - last > 15000) return load(); } });
})();
