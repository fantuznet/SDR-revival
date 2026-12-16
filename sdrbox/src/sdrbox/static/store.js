// Decoded-message store panel: search box, kind filter, results table.
(() => {
  const {esc} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2 style="margin-top:22px">Message log</h2>
    <div class="card">
      <div class="row" style="margin-top:0">
        <input id="msg-q" type="search" placeholder="Search callsign, hex, MMSI, text…"
          style="flex:2;min-width:0;font:inherit;padding:5px 8px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--text)">
        <select id="msg-kind"><option value="">All kinds</option>
          ${["adsb", "ais", "aprs", "pager", "ism", "acars", "other"].map((k) => `<option>${k}</option>`).join("")}</select>
        <a id="msg-csv" class="small" href="/api/messages/export.csv" style="align-self:center;color:var(--accent)">CSV</a>
      </div>
      <div class="muted small" id="msg-info" style="margin:6px 0"></div>
      <div style="max-height:420px;overflow:auto"><table id="msg-table"></table></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, timer = null;

  async function search() {
    last = Date.now();
    const p = new URLSearchParams({limit: "100"});
    if ($("msg-q").value.trim()) p.set("q", $("msg-q").value.trim());
    if ($("msg-kind").value) p.set("kind", $("msg-kind").value);
    $("msg-csv").href = "/api/messages/export.csv?" + p.toString().replace(/limit=\d+&?/, "");
    const r = await fetch("/api/messages?" + p);
    if (!r.ok) { $("msg-info").textContent = (await r.json()).detail || r.statusText; return; }
    const res = await r.json();
    $("msg-info").textContent = `${res.items.length} of ${res.total} messages`;
    sdrbox.patch($("msg-table"), "<tr><th>Time</th><th>Station</th><th>Kind</th><th>Ident</th><th>Label</th></tr>" +
      res.items.map((m) => `<tr title="${esc(JSON.stringify(m.data))}">
        <td class="small">${new Date(m.time * 1000).toLocaleString()}</td><td>${esc(m.station)}</td>
        <td><span class="tag">${esc(m.kind)}</span></td><td><b>${esc(m.ident)}</b></td><td>${esc(m.label)}</td></tr>`).join(""));
  }
  const soon = () => { clearTimeout(timer); timer = setTimeout(search, 300); };
  $("msg-q").addEventListener("input", soon);
  $("msg-kind").addEventListener("change", search);
  sdrbox.panels.push({
    render(status) {
      if (status.store) box.querySelector("h2").textContent = `Message log (${status.store.count} stored)`;
      if (Date.now() - last > 10000) return search();
    },
  });
})();
