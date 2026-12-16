// Callsign log: every callsign heard (APRS packets, WSPR spots) with country,
// first/last heard, count, distance and your own note and star. Click a
// callsign for everything it sent.
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  const field = "font:inherit;padding:5px 8px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--text)";
  box.innerHTML = `<h2 style="margin-top:22px">Callsign log</h2>
    <div class="card">
      <div class="row" style="margin-top:0;align-items:center;flex-wrap:wrap">
        <input id="cs-q" type="search" placeholder="Callsign, e.g. HB9" style="flex:1;min-width:120px;${field}">
        <select id="cs-window" aria-label="Time window">
          <option value="24h">Last 24 hours</option><option value="7d" selected>Last 7 days</option>
          <option value="30d">Last 30 days</option></select>
        <label class="small"><input type="checkbox" id="cs-all"> APRS objects and tactical names</label>
        <a id="cs-csv" class="small" href="/api/callsigns/export.csv" style="color:var(--accent)">CSV</a>
      </div>
      <div class="muted small" id="cs-info" style="margin:6px 0"></div>
      <div style="max-height:380px;overflow:auto"><table id="cs-table"></table></div>
      <div id="cs-detail" style="margin-top:10px"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, timer = null, open = null;
  const when = (t) => new Date(t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"});

  function params() {
    const p = new URLSearchParams({window: $("cs-window").value});
    if ($("cs-q").value.trim()) p.set("q", $("cs-q").value.trim());
    if ($("cs-all").checked) p.set("all", "1");
    return p;
  }
  async function load() {
    last = Date.now();
    const p = params();
    $("cs-csv").href = "/api/callsigns/export.csv?" + p;
    const r = await api("/api/callsigns?" + p);
    if (!r.ok) return;
    const res = await r.json();
    const src = [res.store ? "APRS (message log)" : "", res.wspr_log ? "WSPR" : ""].filter(Boolean).join(" and ");
    $("cs-info").textContent = `${res.calls.length} callsigns from ${res.countries} countries` +
      (res.others ? `, ${res.others} other APRS names` : "") + (src ? ` · from ${src}` : "");
    sdrbox.patch($("cs-table"), res.calls.length
      ? "<tr><th></th><th>Call</th><th>Country</th><th>Last heard</th><th>Count</th><th>Heard by</th><th>km</th><th>Last message</th><th>Note</th></tr>" +
        res.calls.map((e) => `<tr data-call="${esc(e.call)}" style="cursor:pointer${open === e.call ? ";background:var(--bg)" : ""}">
          <td>${e.star ? "★" : ""}</td><td><b>${esc(e.call)}</b></td><td class="small">${esc(e.country || "")}</td>
          <td class="small" title="first ${when(e.first)}">${when(e.last)}</td><td>${e.count}</td>
          <td class="small">${e.sources.map((s) => `<span class="tag">${esc(s)}</span>`).join(" ")} ${esc(e.stations.join(", "))}</td>
          <td>${e.km !== undefined ? e.km.toFixed(0) : ""}</td>
          <td class="small">${esc(e.last_text || (e.locator ? `${e.locator}${e.best_snr !== undefined ? `, best ${e.best_snr} dB` : ""}${e.bands ? " " + e.bands.join(" ") : ""}` : ""))}${e.via && e.via.length ? ` <span class="muted">via ${esc(e.via.join(","))}</span>` : ""}</td>
          <td class="small">${esc(e.note)}</td></tr>`).join("")
      : `<tr><td class="muted">No callsigns heard yet. APRS (decoder: direwolf) and WSPR stations fill this log.</td></tr>`);
  }

  async function detail(call) {
    open = call;
    const r = await api(`/api/callsigns/${encodeURIComponent(call)}?window=30d`);
    if (!r.ok) return;
    const d = await r.json();
    $("cs-detail").innerHTML = `<h3 style="margin:4px 0">${esc(d.call)} <span class="muted small">${esc(d.country || "")}</span></h3>
      <div class="row" style="align-items:center">
        <label class="small"><input type="checkbox" id="cs-star" ${d.star ? "checked" : ""}> Star</label>
        <input id="cs-note" value="${esc(d.note)}" placeholder="Note (shared by all SSIDs of ${esc(d.base)})" style="flex:1;min-width:0;${field}">
        <button class="primary" id="cs-save">Save note</button><button id="cs-close">Close</button>
      </div>
      <div style="max-height:260px;overflow:auto;margin-top:8px"><table>${d.items.length
        ? "<tr><th>Time</th><th>Source</th><th>Call</th><th>Heard by</th><th>Message</th></tr>" + d.items.map((i) =>
          `<tr><td class="small">${when(i.time)}</td><td><span class="tag">${esc(i.source)}</span></td><td>${esc(i.call)}</td><td class="small">${esc(i.station)}</td>
           <td class="small">${esc(i.text)}${i.path ? ` <span class="muted">${esc(i.path)}</span>` : ""}${i.snr !== undefined && i.snr !== null ? ` <span class="muted">${i.snr} dB</span>` : ""}</td></tr>`).join("")
        : `<tr><td class="muted">Nothing in the last 30 days.</td></tr>`}</table></div>`;
    $("cs-save").addEventListener("click", async () => {
      await api("/api/callsigns/note", {method: "POST", json: {call: d.base, note: $("cs-note").value, star: $("cs-star").checked}});
      load();
    });
    $("cs-star").addEventListener("change", () => $("cs-save").click());
    $("cs-close").addEventListener("click", () => { open = null; $("cs-detail").innerHTML = ""; load(); });
    load();
  }

  $("cs-table").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-call]");
    if (tr) detail(tr.dataset.call);
  });
  const soon = () => { clearTimeout(timer); timer = setTimeout(load, 300); };
  $("cs-q").addEventListener("input", soon);
  $("cs-window").addEventListener("change", load);
  $("cs-all").addEventListener("change", load);
  sdrbox.panels.push({ render() { if (Date.now() - last > 20000) return load(); } });
})();
