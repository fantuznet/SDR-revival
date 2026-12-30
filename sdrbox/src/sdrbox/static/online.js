// What goes online: every question the box asks by itself, and the switch that stops them.
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.id = "p-online";
  box.innerHTML = `<h2>What goes online</h2>
    <div class="card">
      <label class="row" style="align-items:center;gap:8px"><input type="checkbox" id="on-offline" disabled> <span>Nothing goes online by itself</span></label>
      <div class="small muted" id="on-offline-note"></div>
      <label class="row" style="align-items:center;gap:8px;margin-top:8px"><input type="checkbox" id="on-releases" disabled> <span>Ask GitHub once a day for a new version</span></label>
      <div class="small" id="on-release"></div>
      <details class="small" style="margin-top:8px"><summary>Who is asked, and what they learn</summary>
        <div style="overflow-x:auto"><table id="on-list"></table></div>
        <div class="muted">Every service sees the internet address of your connection, as every web page does.</div></details>
      <div class="small err" id="on-error" role="alert"></div>
      <div class="small muted" id="on-command" hidden>To change it here, the dashboard needs <code>--allow-edit</code>. On the box: <code>sudo sdrbox online off</code></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, busy = false;

  function draw(d) {
    $("on-offline").checked = d.offline;
    $("on-releases").checked = d.releases;
    $("on-offline").disabled = !d.editable;
    $("on-releases").disabled = !d.editable || d.offline;
    $("on-command").hidden = d.editable;
    $("on-offline-note").textContent = d.offline
      ? "The pages show what is stored. What you press a button for still asks."
      : "Weather, space weather, maps and orbits come from public services.";
    const r = d.release, when = r && new Date(r.asked * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
    $("on-release").innerHTML = d.newest ? `<b>sdrbox ${esc(d.newest)} is out</b>, this is ${esc(d.version)}. <a href="${esc(d.page)}" target="_blank" rel="noopener">What is new</a>`
      : `<span class="muted">This is sdrbox ${esc(d.version)}.${r ? ` Nothing newer, asked ${esc(when)}.` : ""}${d.error && d.releases && !d.offline ? ` The last question failed: ${esc(d.error)}` : ""}</span>`;
    const text = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>");
    const rows = (list) => list.map((s) => `<tr><td>${esc(s.what)}</td><td>${esc(s.who)}</td><td>${text(s.sent)}</td><td>${text(s.when)}</td></tr>`).join("");
    sdrbox.patch($("on-list"), `<tr><th>What</th><th>Who is asked</th><th>What they learn</th><th>When</th></tr>${rows(d.services)}<tr><th colspan="4">Only if you switch it on</th></tr>${rows(d.chosen)}`);
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/online");
    if (r.ok && !busy) draw(await r.json());
  }

  for (const [id, key] of [["on-offline", "offline"], ["on-releases", "releases"]]) $(id).addEventListener("change", async () => {
    busy = true;
    $("on-error").textContent = "";
    const r = await api("/api/online", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({[key]: $(id).checked})});
    busy = false;
    if (r.ok) { draw(await r.json()); if (key === "releases") setTimeout(load, 4000); return; }
    $("on-error").textContent = (await r.json().catch(() => ({}))).detail || r.statusText;
    load();
  });
  sdrbox.panels.push({ render() { if (Date.now() - last > 60000) return load(); } });
})();
