// DMR panel: which DMR channels a recording holds, who runs them, how busy
// the two time slots are and whether calls are flagged as encrypted.
// Recorded signals and made-up ones only. The helper returns counts and
// network fields, never voice, messages or radio and talkgroup numbers.
(() => {
  const box = document.createElement("div");
  box.innerHTML = `<h2>DMR networks <span class="sub">channels, slot use and encryption flags, from recordings</span></h2>
    <div class="card" id="dmr-card" style="overflow-wrap:anywhere">
      <div class="muted small">Reads what a DMR channel says about itself: colour code, network and site, use of both time slots,
        encryption flags. No audio, messages or subscriber IDs are decoded.</div>
      <div class="row" style="flex-wrap:wrap;align-items:center">
        <select id="dmr-file" style="flex:2 1 220px;max-width:100%" aria-label="DMR recording" disabled></select>
        <button id="dmr-refresh">Refresh files</button>
        <button class="primary" id="dmr-networks" disabled>Find channels</button>
        <button id="dmr-demo">Run self-test</button>
        <button id="dmr-cancel" hidden>Cancel</button>
      </div>
      <div class="row" style="flex-wrap:wrap;align-items:center">
        <input id="dmr-freq" type="text" maxlength="32" placeholder="Recording centre" aria-label="DMR channel frequency"
          aria-describedby="dmr-hint" style="width:155px">
        <button id="dmr-scan" disabled>Check one channel</button>
      </div>
      <div class="muted small" style="margin-top:6px" id="dmr-hint"><b>Find channels</b> searches up to 4 seconds of the whole recording.
        <b>Check one channel</b> looks at one frequency such as 438.5M, or the centre if left blank.</div>
      <div class="muted small" id="dmr-files"></div>
      <div class="muted small" id="dmr-notes"></div>
      <div id="dmr-error" role="alert" class="err small" hidden></div>
      <div role="status" aria-live="polite">
        <div class="job" id="dmr-result" hidden>
          <b id="dmr-summary"></b>
          <div id="dmr-detail" class="small"></div>
          <div id="dmr-note" class="muted small"></div>
        </div>
      </div>
      <div style="max-height:320px;overflow:auto;white-space:nowrap"><table id="dmr-channels" aria-label="DMR channels"></table></div>
      <div style="overflow:auto;white-space:nowrap"><table id="dmr-nets" aria-label="Tier III networks"></table></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("dmr-" + id);
  const TYPES = {tier3: "Tier III", manufacturer: "repeater, vendor signalling", conventional: "repeater", simplex: "no repeater"};
  let loaded = false, listing = false, active = null;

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

  function channels(list) {
    table("channels", ["MHz", "Kind", "Colour", "Network", "Maker", "Slot 1", "Slot 2", "Encryption", "Level"],
      list.map((c) => [mhz(c.frequency_hz), (TYPES[c.type] || c.type) + (c.control_channel ? ", control channel" : "") + (c.iq_swapped ? ", I/Q swapped" : ""),
        c.colour_code ?? "?", network(c.system), c.makers.join(", "), slot(c, ["1", "A"]), slot(c, ["2", "B"]),
        encryption(c.encryption), c.level_db == null ? "" : c.level_db + " dB"]));
  }

  function showNetworks(result, label) {
    const n = result.channels.length;
    $("summary").textContent = `${label} · ${n} DMR channel${n === 1 ? "" : "s"}` +
      ("ok" in result ? (result.ok ? " · self-test passed" : " · self-test failed") : "");
    $("detail").textContent = [sdrbox.hz(result.centre_hz), result.seconds + " s",
      `${result.examined} of ${result.signals} narrow signals examined` + (result.capped ? ", strongest first" : "")].join("   /   ");
    $("note").textContent = result.note;
    channels(result.channels);
    table("nets", ["Tier III network", "Sites", "Channels", "Control channel"], result.networks.map((x) =>
      [`${x.net} (${x.model})`, x.sites.join(", "), x.channels.length, x.control_channels.map(mhz).join(", ")]));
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

  $("refresh").onclick = files;
  $("networks").onclick = () => run("networks", "networks", {path: $("file").value}, showNetworks, $("file").value);
  $("scan").onclick = () => run("scan", "scan", {path: $("file").value, freq: $("freq").value.trim()}, showChannel, $("file").value);
  $("demo").onclick = () => run("demo", "networks/demo", undefined, showNetworks, "Synthetic self-test");
  // Disconnect only this tab's request. A late cancel cannot kill another scan.
  $("cancel").onclick = () => active?.abort();
  window.addEventListener("pagehide", () => active?.abort());
  sdrbox.panels.push({render() { if (!loaded) return files(); }});
})();
