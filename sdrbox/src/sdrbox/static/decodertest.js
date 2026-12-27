// Decoder test: run the system identifier and the DMR, TETRA and TETRAPOL readers on one
// recording you already have (sdrbox/decodertest.py), see what each found, and keep the result
// as the expected one. A later run says whether a reader now finds less than it did, so a change
// that made a reader worse is caught. Receive only; the saved result keeps counts and shares,
// never names, frequencies or who was on the air.
(() => {
  const {api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Decoder test <span class="sub">run every reader on a recording and compare with the expected result</span></h2>
    <div class="card" id="dt-card" style="overflow-wrap:anywhere">
      <div class="muted small">Pick a SigMF recording from the data folder. The system identifier and the
        DMR, TETRA and TETRAPOL readers run on it one after the other. Save a result as the expected one,
        and later runs flag any reader that finds less than it did. Nothing here needs the radio; it reads a
        recording you already made.</div>
      <div class="row" style="flex-wrap:wrap;align-items:center;margin:8px 0">
        <label class="small">Recording
          <select id="dt-file" aria-label="Recording" style="max-width:100%"></select>
        </label>
        <button class="primary" id="dt-run">Run</button>
        <button id="dt-save">Run &amp; save as expected</button>
        <button id="dt-demo" title="Run the readers on their made-up scenes, no recording needed">Run the demo</button>
      </div>
      <div class="err small" id="dt-err" role="alert" hidden></div>
      <div class="empty" id="dt-empty"></div>
      <div id="dt-result" hidden>
        <div class="muted small" id="dt-what"></div>
        <div style="overflow:auto"><table id="dt-table" aria-label="What each reader found"></table></div>
        <div class="small" id="dt-compare" style="margin-top:6px"></div>
      </div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("dt-" + id);
  let saved = new Set();

  function el(tag, text, className) {
    const e = document.createElement(tag);
    if (text != null) e.textContent = text;
    if (className) e.className = className;
    return e;
  }

  async function request(path, body) {
    const r = await api("/api/decodertest" + path, body !== undefined ? {method: "POST", json: body} : undefined);
    const result = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof result.detail === "string" ? result.detail : r.statusText);
    return result;
  }

  function share(v) {
    return typeof v === "number" ? `${(v * 100).toFixed(0)} %` : "–";
  }

  // One reader's result as a short phrase.
  function finding(reader, s) {
    if (s.error) return "could not run: " + s.error;
    if (reader === "trunk_id") {
      const conf = s.confidence && s.confidence !== "demo" ? ` (${s.confidence})` : "";
      return (s.system || "unclear") + conf;
    }
    const nets = s.networks === 1 ? "1 network" : `${s.networks || 0} networks`;
    return `${s.decoded || 0} decoded, ${nets}`;
  }

  const LABELS = {trunk_id: "System identifier", dmr: "DMR", tetra: "TETRA", tetrapol: "TETRAPOL"};
  const ORDER = ["trunk_id", "dmr", "tetra", "tetrapol"];

  function rows(readers) {
    return ORDER.filter((r) => readers[r]).map((reader) => {
      const s = readers[reader];
      const name = el("span", LABELS[reader] || reader);
      return [name, finding(reader, s), reader === "trunk_id" ? "–" : share(s.read_share)];
    });
  }

  function drawResult(res, title) {
    $("what").textContent = title;
    sdrbox.table($("table"), ["Reader", "Found", "Read share"], rows(res.readers || {}));
    const comp = res.comparison;
    const line = $("compare");
    line.className = "small";
    if (!comp) {
      line.textContent = "No expected result saved for this recording yet. Save this one to compare against it later.";
    } else if (comp.regressed) {
      line.className = "small err";
      const worse = [];
      for (const [reader, row] of Object.entries(comp.readers || {})) {
        for (const w of row.worse || []) worse.push(`${LABELS[reader] || reader}: ${w}`);
      }
      line.textContent = "Worse than the expected result — " + worse.join("; ");
    } else {
      line.className = "small ok";
      line.textContent = "No reader got worse than the expected result.";
    }
    $("result").hidden = false;
  }

  function fileValue() {
    return $("file").value;
  }

  async function run(button, label, save) {
    $("err").hidden = true;
    const path = fileValue();
    if (!path && !save) return;
    const done = sdrbox.running(button, label);
    try {
      const res = await request(save ? "/save" : "/run", {path});
      drawResult(res, "Recording: " + path);
      if (save) await loadList();
    } catch (error) {
      if (error.message !== "login required") { $("err").textContent = error.message; $("err").hidden = false; }
    } finally { done(); }
  }

  async function demo(button) {
    $("err").hidden = true;
    const done = sdrbox.running(button, "Running");
    try {
      drawResult(await request("/demo", {}), "The made-up demo scenes");  // a body-less POST
    } catch (error) {
      if (error.message !== "login required") { $("err").textContent = error.message; $("err").hidden = false; }
    } finally { done(); }
  }

  function fillFiles(res) {
    saved = new Set(res.saved || []);
    const sel = $("file");
    const files = res.files || [];
    const want = files.map((f) => (saved.has(f) ? "* " + f : f)).join("\n");
    if (sel.dataset.files === want) return;
    sel.dataset.files = want;
    const keep = sel.value;
    sel.replaceChildren(...files.map((f) => Object.assign(document.createElement("option"), {
      value: f, textContent: saved.has(f) ? f + "  (expected saved)" : f,
    })));
    if (files.includes(keep)) sel.value = keep;
    const none = !files.length;
    $("run").disabled = $("save").disabled = none;
    $("empty").textContent = none ? "No SigMF recordings in the data folder. Make one with the recorder, the workbench, or a scheduled run." : "";
    $("empty").hidden = !none;
  }

  async function loadList() {
    try {
      fillFiles(await request(""));
    } catch (error) {
      if (error.message !== "login required") { $("err").textContent = error.message; $("err").hidden = false; }
    }
  }

  $("run").onclick = (e) => run(e.target, "Running", false);
  $("save").onclick = (e) => run(e.target, "Running", true);
  $("demo").onclick = (e) => demo(e.target);

  let loaded = false;
  sdrbox.panels.push({render: () => { if (!loaded) { loaded = true; return loadList(); } }});
})();
