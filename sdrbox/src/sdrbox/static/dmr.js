// DMR panel: which DMR channels are on the air, who runs them, how busy the two
// time slots are and whether calls are flagged as encrypted. Monitor a band
// slice live on a radio (the `dmr` experiment, one scan per 2.5 s block), search
// a recording, or run the self-test on made-up signals. The box returns counts
// and network fields, never voice, messages or radio and talkgroup numbers.
(() => {
  const {esc, api, hz} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>DMR networks <span class="sub">channels, slot use and encryption flags, receive only</span></h2>
    <div class="card" id="dmr-card" style="overflow-wrap:anywhere">
      <div class="muted small">Reads what a DMR channel says about itself: colour code, network and site, use of both time slots,
        encryption flags. No audio, messages or subscriber IDs are decoded.</div>
      <div class="muted small" id="dmr-notes"></div>
      <div style="display:grid;gap:8px;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));margin:6px 0 10px">
        <div class="job" style="margin:0">
          <b class="small">Monitor live</b> <span class="muted small">scans a band slice every 2.5 s</span>
          <div class="row" style="flex-wrap:wrap">
            <select id="dmr-radio" style="flex:1 1 140px;max-width:100%" aria-label="Radio for the DMR monitor"></select>
            <input id="dmr-centre" type="text" maxlength="32" style="width:110px" aria-label="Centre of the DMR band slice"
              title="Centre of the slice, e.g. 438.8M (amateur repeater outputs 438.2-439.425 MHz)">
          </div>
          <div class="row"><button class="primary" id="dmr-start" disabled>Monitor</button><button id="dmr-stop" disabled>Stop</button></div>
          <div class="muted small" style="margin-top:6px"><b>Monitor</b> takes the radio over from the job it runs now.</div>
          <div class="small" id="dmr-live"></div>
        </div>
        <div class="job" style="margin:0">
          <b class="small">Check a recording</b> <span class="muted small">up to 4 seconds of a SigMF file</span>
          <div class="row" style="flex-wrap:wrap;align-items:center">
            <select id="dmr-file" style="flex:2 1 180px;max-width:100%" aria-label="DMR recording" disabled></select>
            <button id="dmr-refresh">Refresh files</button>
            <button id="dmr-networks" disabled>Find channels</button>
          </div>
          <div class="row" style="flex-wrap:wrap;align-items:center">
            <input id="dmr-freq" type="text" maxlength="32" placeholder="Recording centre" aria-label="DMR channel frequency"
              aria-describedby="dmr-hint" style="width:155px">
            <button id="dmr-scan" disabled>Check one channel</button>
          </div>
          <div class="muted small" style="margin-top:6px" id="dmr-hint"><b>Find channels</b> searches the full width of the recording.
            <b>Check one channel</b> looks at one frequency such as 438.5M, or the centre if left blank.</div>
          <div class="muted small" id="dmr-files"></div>
        </div>
        <div class="job" style="margin:0">
          <b class="small">Self-test</b> <span class="muted small">six made-up channels, no radio</span>
          <div class="row"><button id="dmr-demo">Run self-test</button></div>
        </div>
      </div>
      <button id="dmr-cancel" hidden>Cancel the check</button>
      <div id="dmr-error" role="alert" class="err small" hidden></div>
      <div role="status" aria-live="polite">
        <div class="job" id="dmr-result" hidden>
          <b id="dmr-summary"></b>
          <div id="dmr-detail" class="small"></div>
          <div id="dmr-note" class="muted small"></div>
        </div>
      </div>
      <div style="max-height:320px;overflow:auto;white-space:nowrap"><table id="dmr-channels" aria-label="DMR channels in the recording"></table></div>
      <div style="overflow:auto;white-space:nowrap"><table id="dmr-nets" aria-label="Tier III networks in the recording"></table></div>
      <h3>Channels heard live <span class="muted small" id="dmr-count"></span></h3>
      <div class="row small" style="margin:0 0 6px">
        <select id="dmr-hours" aria-label="How far back" style="flex:none"><option value="1">last hour</option><option value="24" selected>last day</option><option value="168">last 7 days</option></select>
      </div>
      <div class="muted small" id="dmr-empty"></div>
      <div style="max-height:320px;overflow:auto;white-space:nowrap"><table id="dmr-heard" aria-label="DMR channels heard live"></table></div>
      <div style="overflow:auto;white-space:nowrap"><table id="dmr-heard-nets" aria-label="Tier III networks heard live"></table></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("dmr-" + id);
  const TYPES = {tier3: "Tier III", manufacturer: "repeater, vendor signalling", conventional: "repeater", simplex: "no repeater"};
  const LIVE = ["running", "starting", "restarting"];
  let loaded = false, listing = false, active = null, last = 0, monitors = [];

  function controls() {
    $("file").disabled = !!active || listing || !$("file").value;
    $("freq").disabled = $("scan").disabled = $("networks").disabled = $("file").disabled;
    $("refresh").disabled = !!active || listing;
    $("demo").disabled = !!active;
    $("cancel").hidden = !active;
  }

  async function request(path, options) {
    const response = await sdrbox.api("/api/dmr/" + path, options);
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || response.statusText);
    return result;
  }

  async function files() {
    loaded = listing = true;
    controls();
    const last = $("file").value;
    try {
      const data = await request("files");
      $("file").replaceChildren(...data.files.map((name) => new Option(name, name)));
      if (data.files.includes(last)) $("file").value = last;
      if (!data.files.length) $("file").add(new Option("No SigMF recordings", ""));
      $("files").textContent = [data.files.length ? "" : "Make a SigMF capture on the Lab page or run the synthetic test.",
        data.partial ? "The recording list is incomplete." : ""].join(" ").trim();
      $("notes").textContent = data.notes.join(" ");
    } catch (error) {
      $("files").textContent = "Could not refresh recordings. " + error.message;
    } finally {
      listing = false;
      controls();
    }
  }

  // Tables are built from text nodes: a recording's metadata is never markup.
  function table(id, heads, rows) {
    const line = (tag, cells) => {
      const tr = document.createElement("tr");
      for (const cell of cells) {
        const el = document.createElement(tag);
        el.append(...[cell ?? ""].flat());
        tr.append(el);
      }
      return tr;
    };
    $(id).replaceChildren(...(rows.length ? [line("th", heads), ...rows.map((r) => line("td", r))] : []));
  }

  function encryption(text) {
    if (!text) return "";
    const dot = document.createElement("span");
    dot.className = "dot " + ({clear: "ok", encrypted: "fail"}[text] || "warn");
    return [dot, text === "unknown" ? "not seen" : text];
  }

  const network = (s) => (s ? `${s.net} (${s.model}), site ${s.site}` : "");
  const mhz = (f) => (f / 1e6).toFixed(5);

  function slot(channel, names) {
    const s = channel.slots.find((x) => names.includes(x.slot));
    if (!s) return "";
    const use = s.bursts, busy = Math.round((s.traffic_share || 0) * 100);
    if (busy) return `${(use.data || 0) > (use.voice || 0) ? "data" : "voice"} ${busy} %` + (s.encryption === "encrypted" ? ", encrypted" : "");
    return use.control ? "control" : use.idle ? "idle" : "";
  }

  const kind = (c) => (c.trunking || TYPES[c.type] || c.type) + (c.control_channel ? ", control channel" : "") + (c.iq_swapped ? ", I/Q swapped" : "");
  const level = (c) => (c.level_db == null ? "" : c.level_db + " dB");

  function channels(list) {
    table("channels", ["MHz", "Kind", "Colour", "Network", "Maker", "Slot 1", "Slot 2", "Encryption", "Level"],
      list.map((c) => [mhz(c.frequency_hz), kind(c), c.colour_code ?? "?", network(c.system), c.makers.join(", "),
        slot(c, ["1", "A"]), slot(c, ["2", "B"]), encryption(c.encryption), level(c)]));
  }

  // A neighbour site as its network announces it: a frequency if the channel plan was heard too.
  function neighbour(n, own) {
    const other = n.net === own.net && n.model === own.model ? "" : `${n.net} (${n.model}) `;
    const where = n.frequency_hz ? ` on ${mhz(n.frequency_hz)}` : n.channel ? ` on channel ${n.channel}` : "";
    return `${other}site ${n.site}${where}${n.online === false ? ", offline" : ""}${n.heard ? ", heard" : ""}`;
  }

  function nets(id, list) {
    table(id, ["Tier III network", "Sites", "Channels", "Control channel", "Neighbour sites it announces"], list.map((x) => {
      const near = document.createElement("div");
      near.style.cssText = "white-space:normal;min-width:220px";
      near.textContent = (x.neighbours || []).map((n) => neighbour(n, x)).join("; ") || "none heard";
      return [`${x.net} (${x.model})`, x.sites.join(", "), x.channels.length, x.control_channels.map(mhz).join(", "), near];
    }));
  }

  function showNetworks(result, label) {
    const n = result.channels.length;
    $("summary").textContent = `${label} · ${n} DMR channel${n === 1 ? "" : "s"}` +
      ("ok" in result ? (result.ok ? " · self-test passed" : " · self-test failed") : "");
    $("detail").textContent = [sdrbox.hz(result.centre_hz), result.seconds + " s",
      `${result.examined} of ${result.signals} narrow signals examined` + (result.capped ? ", strongest first" : "")].join("   /   ");
    $("note").textContent = result.note;
    channels(result.channels);
    nets("nets", result.networks);
  }

  function showChannel(result, label) {
    const verdict = result.dmr ? "DMR sync verified" : "Signal unconfirmed";
    $("summary").textContent = label + " · " + verdict;
    const fields = [sdrbox.hz(result.frequency_hz), result.seconds + " s"];
    if (result.sync_count) {
      const [a, b] = result.slot_syncs;
      fields.push(result.sync_count + " base station markers", "Relative slot A · " + a, "B · " + b);
    }
    $("detail").textContent = fields.join("   /   ");
    $("note").textContent = result.note + (result.dmr ? "" : " Waveform alone can be ambiguous with P25.");
    channels(result.channel ? [{frequency_hz: result.frequency_hz, ...result.channel}] : []);
  }

  async function run(button, path, json, show, label) {
    active = new AbortController();
    $("error").hidden = $("result").hidden = true;
    table("channels", [], []);
    table("nets", [], []);
    controls();
    const done = sdrbox.running($(button), "Checking");
    try {
      const result = await request(path, {method: "POST", json, signal: active.signal});
      show(result, label);
      $("result").hidden = false;
    } catch (error) {
      $("error").textContent = active.signal.aborted ? "Check cancelled." : error.message;
      $("error").hidden = false;
    } finally {
      active = null;
      done();
      controls();
    }
  }

  function time(s) {
    if (s < 60) return Math.max(1, Math.round(s)) + " s";
    const min = Math.round(s / 60);
    return min < 60 ? min + " min" : `${Math.floor(min / 60)} h ${min % 60} min`;
  }

  // {"1": {voice: 72, data: 3}, "?": {voice: 5}}: seconds on the air per time slot.
  const calls = (c) => Object.entries(c.calls).map(([slot, use]) => (slot === "?" ? "" : `slot ${slot} `) +
    Object.entries(use).map(([what, s]) => `${what} ${time(s)}`).join(", ")).join(" · ");

  function monitor(r, latest) {
    const line = document.createElement("div"), dot = document.createElement("span");
    dot.className = "dot " + (r.state === "running" ? "ok" : r.state === "failed" ? "fail" : "warn");
    const word = LIVE.includes(r.state) && (latest || {})[r.station];
    line.append(dot, `${r.station} · ${hz(r.freq)} · ${r.state}` + (!word ? "" : word.note
      ? ` · no scan at ${sdrbox.when(word.time, {seconds: true})}: ${word.note}`
      : ` · hears ${(word.low_hz / 1e6).toFixed(2)}-${(word.high_hz / 1e6).toFixed(2)} MHz, last scan ${sdrbox.when(word.time, {seconds: true})}`));
    return line;
  }

  function heard(res) {
    if (!$("centre").value && document.activeElement !== $("centre")) $("centre").value = res.default_hz / 1e6 + "M";
    const radios = res.receivers.filter((r) => r.device);
    sdrbox.patch($("radio"), radios.length
      ? radios.map((r) => `<option value="${esc(r.device)}" ${r.ok ? "" : "disabled"} title="${esc(r.why || "")}">${esc(r.device)}${r.ok ? "" : " · " + esc(r.why || "")}</option>`).join("")
      : `<option value="" disabled selected>${esc((res.receivers[0] || {}).why || "no radios configured")}</option>`);
    $("start").disabled = !radios.some((r) => r.ok);
    monitors = res.running.filter((r) => LIVE.includes(r.state)).map((r) => r.station);
    $("stop").disabled = !monitors.length;
    $("live").replaceChildren(...(res.running.length ? res.running.map((r) => monitor(r, res.latest)) : ["No DMR monitor running."]));
    const list = res.channels || [];
    $("count").textContent = res.scans ? `${res.scans} scan${res.scans === 1 ? "" : "s"}${res.capped ? ", not all channels shown" : ""}` : "";
    $("empty").textContent = !res.store ? "The message store is off (--no-store): live results are not kept."
      : list.length ? "" : res.scans ? "No DMR heard in this period. Many repeaters transmit only while somebody talks."
        : "Nothing monitored in this period. Pick a radio and start a monitor.";
    table("heard", ["MHz", "Kind", "Colour", "Network", "Maker", "Calls", "Encryption", "Level", "Last heard"],
      list.map((c) => [mhz(c.frequency_hz), kind(c), c.colour_code ?? "?", network(c.system), c.makers.join(", "), calls(c),
        encryption(c.encryption), level(c), sdrbox.when(c.last)]));
    nets("heard-nets", res.networks || []);
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/dmr?" + new URLSearchParams({hours: $("hours").value}));
    if (r.ok) heard(await r.json());
  }

  async function control(button, label, work) {
    $("error").hidden = true;
    const done = sdrbox.running($(button), label);
    try { await work(); } catch (error) {
      if (error.message !== "login required") { $("error").textContent = error.message; $("error").hidden = false; }
    } finally { done(); }
    await load();
  }

  $("start").onclick = () => control("start", "Starting", () =>
    request("listen", {method: "POST", json: {device: $("radio").value, freq: $("centre").value.trim()}}));
  $("stop").onclick = () => control("stop", "Stopping", async () => {
    for (const station of monitors) {
      const r = await api(`/api/stations/${encodeURIComponent(station)}/stop`, {method: "POST"});
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
    }
  });
  $("hours").onchange = load;
  $("refresh").onclick = files;
  $("networks").onclick = () => run("networks", "networks", {path: $("file").value}, showNetworks, $("file").value);
  $("scan").onclick = () => run("scan", "scan", {path: $("file").value, freq: $("freq").value.trim()}, showChannel, $("file").value);
  $("demo").onclick = () => run("demo", "networks/demo", undefined, showNetworks, "Synthetic self-test");
  // Disconnect only this tab's request. A late cancel cannot kill another scan.
  $("cancel").onclick = () => active?.abort();
  window.addEventListener("pagehide", () => active?.abort());
  sdrbox.panels.push({render() {
    return Promise.all([loaded ? null : files(), Date.now() - last > 15000 ? load() : null]);
  }});
})();
