// Station watch: a short list of DMR, TETRA and TETRAPOL stations to keep an eye on
// (sdrbox/stationwatch.py). For each one: on the air or not, level, error rate, load and
// when it was last heard. A station that goes quiet while a radio listens there raises a health
// problem, so the box's alerts (ntfy, webhook, e-mail) go out. It clears when the station is
// heard again, not when the radio goes elsewhere.
// It reads the same network view as "Networks across radios"; receive only, never who is talking.
(() => {
  const {api, when} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Station watch <span class="sub">a few chosen stations: on air, level, errors, load, and an alert when one goes quiet</span></h2>
    <div class="card" id="sw-card" style="overflow-wrap:anywhere">
      <div class="muted small">Pick the cells and repeaters you care about. Add one by its control-channel
        or repeater frequency, or from what was heard. A station counts as quiet when a radio listens there
        and has not heard it for a while. That is a health problem, sends the box's alerts, and stays until
        the station is heard again.</div>
      <div class="muted small" id="sw-alerts" hidden></div>
      <div class="muted small" id="sw-off" hidden></div>
      <div class="err small" id="sw-problem" role="alert" hidden></div>
      <div id="sw-add" hidden style="margin:8px 0">
        <div class="row" style="flex-wrap:wrap;align-items:flex-end">
          <label class="small">System <select id="sw-system" aria-label="System"><option value="dmr">DMR</option><option value="tetra">TETRA</option><option value="tetrapol">TETRAPOL (Polycom, INPT)</option></select></label>
          <label class="small">Frequency <input id="sw-freq" type="text" maxlength="40" style="width:120px" placeholder="439.1M" aria-label="Frequency"></label>
          <label class="small">Name <input id="sw-name" type="text" maxlength="60" style="width:150px" placeholder="optional" aria-label="Name"></label>
          <button class="primary" id="sw-add-btn">Watch it</button>
        </div>
        <div class="row small" id="sw-heard-row" style="flex-wrap:wrap;align-items:center;margin-top:6px" hidden>
          <span class="muted">Heard in the last 24 hours:</span>
          <select id="sw-heard" aria-label="Stations heard in the last 24 hours" style="max-width:100%"></select>
          <button id="sw-heard-add">Add this one</button>
        </div>
      </div>
      <div class="err small" id="sw-err" role="alert" hidden></div>
      <div class="empty" id="sw-empty"></div>
      <div style="overflow:auto;white-space:nowrap"><table id="sw-table" aria-label="Watched stations"></table></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("sw-" + id);
  const mhz = (f) => (f / 1e6).toFixed(4);
  let last = 0, canEdit = false;

  function el(tag, text, className, css) {
    const e = document.createElement(tag);
    if (text != null) e.textContent = text;
    if (className) e.className = className;
    if (css) e.style.cssText = css;
    return e;
  }

  const DOT = {"on air": "ok", "quiet": "fail"};

  async function request(path, body) {
    const r = await api("/api/stationwatch" + path, body !== undefined ? {method: "POST", json: body} : undefined);
    const result = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof result.detail === "string" ? result.detail : r.statusText);
    return result;
  }

  async function act(button, label, work) {
    $("err").hidden = true;
    const done = sdrbox.running(button, label);
    try { await work(); } catch (error) {
      if (error.message !== "login required") { $("err").textContent = error.message; $("err").hidden = false; }
    } finally { done(); }
    await load();
  }

  function removeButton(id) {
    const b = el("button", "Remove", "small");
    b.setAttribute("aria-label", "Stop watching this station");
    b.onclick = () => act(b, "Removing", () => request("/remove", {id}));
    return b;
  }

  function rowOf(s) {
    const dotClass = DOT[s.state] || "", word = s.says || s.state;
    const dot = el("span", "", "dot " + dotClass);
    dot.title = word;
    const name = el("span");
    name.append(dot, " ", s.name || s.label);
    const level = s.level_db == null ? "–" : `${s.level_db.toFixed(0)} dB`;
    const err = s.error_rate == null ? "–" : `${(s.error_rate * 100).toFixed(err_digits(s.error_rate))} %`;
    const load = s.load == null ? "–" : `${(s.load * 100).toFixed(0)} %`;
    const heard = s.state === "on air" || s.last ? when(s.last) : "–";
    const cells = [name, s.system.toUpperCase(), mhz(s.hz), word, level, err, load, heard];
    if (canEdit) cells.push(removeButton(s.id));
    return cells;
  }

  // Below one percent, one decimal says more than a flat "0 %".
  const err_digits = (r) => (r > 0 && r < 0.01 ? 1 : 0);

  function fillHeard(available) {
    const sel = $("heard");
    const here = available.map((a) => a.id).join();
    if (here !== sel.dataset.ids) {
      sel.dataset.ids = here;
      sel.replaceChildren(...available.map((a) => Object.assign(document.createElement("option"), {value: a.id, textContent: a.label})));
    }
    $("heard-row").hidden = !available.length;
  }

  async function addFromHeard(button) {
    const sel = $("heard");
    const picked = sel.value;
    const [system, hz] = picked.split(":");
    if (!system || !hz) return;
    await act(button, "Adding", () => request("/add", {system, freq: Number(hz)}));
  }

  function draw(res) {
    canEdit = !!res.can_edit;
    $("add").hidden = !canEdit;
    $("off").hidden = res.netwatch !== false;
    $("off").textContent = res.netwatch === false
      ? "The network watch is off, so nothing can be monitored. Start it in “Networks across radios” above."
      : "";
    $("alerts").hidden = !!res.alerts;
    $("alerts").textContent = res.alerts ? "" :
      "No alerts are set up. Add an alerts: section to the stations file to be told when a station goes quiet (docs/maintenance.md).";
    $("problem").hidden = !res.problem;
    $("problem").textContent = res.problem ? `The list of stations cannot be used: ${res.problem}` : "";
    const stations = res.stations || [];
    $("empty").textContent = stations.length ? "" :
      (canEdit ? "No station is being watched yet. Add one above."
        : "No station is being watched. Add one on the box with “sudo sdrbox stationwatch add dmr 439.1M”, or start the dashboard with --allow-edit to do it here.");
    $("empty").hidden = !$("empty").textContent || !!res.problem;
    const heads = ["Station", "System", "MHz", "State", "Level", "Errors", "Load", "Last heard"];
    if (canEdit) heads.push("");
    sdrbox.table($("table"), heads, stations.map(rowOf));
    if (canEdit) fillHeard(res.available || []);
  }

  async function load() {
    last = Date.now();
    try {
      draw(await request("?hours=24"));
    } catch (error) {
      if (error.message !== "login required") { $("err").textContent = error.message; $("err").hidden = false; }
    }
  }

  $("add-btn").onclick = (e) => act(e.target, "Adding", async () => {
    await request("/add", {system: $("system").value, freq: $("freq").value, name: $("name").value});
    $("freq").value = $("name").value = "";
  });
  $("heard-add").onclick = (e) => addFromHeard(e.target);

  sdrbox.panels.push({render: () => (Date.now() - last > 15000 ? load() : null)});
})();
