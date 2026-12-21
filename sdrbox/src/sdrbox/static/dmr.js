// Recorded signals and a synthetic fixture only. The helper returns counts.
(() => {
  const box = document.createElement("div");
  box.innerHTML = `<h2>DMR signal check <span class="sub">one recorded channel · preview</span></h2>
    <div class="card" id="dmr-card" style="overflow-wrap:anywhere">
      Check a SigMF recording for repeated DMR base-station sync. No audio, messages or subscriber IDs are decoded.
      <div class="row" style="flex-wrap:wrap;align-items:center">
        <select id="dmr-file" style="flex:2 1 220px;max-width:100%" aria-label="DMR recording" disabled></select>
        <button id="dmr-refresh">Refresh files</button>
        <input id="dmr-freq" type="text" maxlength="32" placeholder="Recording centre" aria-label="DMR channel frequency"
          aria-describedby="dmr-hint" style="width:155px">
        <button class="primary" id="dmr-scan" disabled>Check channel</button>
        <button id="dmr-demo">Run self-test</button>
        <button id="dmr-cancel" hidden>Cancel</button>
      </div>
      <div class="muted small" style="margin-top:6px" id="dmr-hint">Leave the frequency blank for the centre or enter a channel such as 438.5M.
        Checks up to 2 seconds or 16 million samples, whichever comes first.</div>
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
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("dmr-" + id);
  let loaded = false, listing = false, active = null;

  function controls() {
    $("file").disabled = !!active || listing || !$("file").value;
    $("freq").disabled = $("scan").disabled = $("file").disabled;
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

  function show(result, label) {
    const verdict = result.dmr ? "DMR sync verified · " + result.sync_count + " markers" : "Signal unconfirmed";
    $("summary").textContent = label + " · " + verdict;
    const fields = [sdrbox.hz(result.frequency_hz), result.seconds + " s"];
    if (result.dmr) {
      const [a, b] = result.slot_syncs;
      fields.push("Relative slot A · " + a, "B · " + b,
        "Colour code · " + (result.colour_code ?? "unknown"));
    }
    $("detail").textContent = fields.join("   /   ");
    $("note").textContent = result.note + (result.dmr ? "" : " Waveform alone can be ambiguous with P25.");
    $("result").hidden = false;
  }

  async function check(demo) {
    const path = $("file").value;
    const json = demo ? undefined : {path, freq: $("freq").value.trim()};
    active = new AbortController();
    $("error").hidden = $("result").hidden = true;
    controls();
    const done = sdrbox.running($(demo ? "demo" : "scan"), "Checking");
    try {
      const result = await request(demo ? "demo" : "scan", {method: "POST", json, signal: active.signal});
      show(result, demo ? "Synthetic self-test" : path);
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
  $("scan").onclick = () => check(false);
  $("demo").onclick = () => check(true);
  // Disconnect only this tab's request. A late cancel cannot kill another scan.
  $("cancel").onclick = () => active?.abort();
  window.addEventListener("pagehide", () => active?.abort());
  sdrbox.panels.push({render() { if (!loaded) return files(); }});
})();
