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
        <select id="msg-since" aria-label="Time window"><option value="">Any time</option>
          <option value="1h">Last hour</option><option value="24h">Last 24 hours</option><option value="7d">Last 7 days</option></select>
        <a id="msg-csv" class="small" href="/api/messages/export.csv" style="align-self:center;color:var(--accent)">CSV</a>
      </div>
      <div class="muted small" id="msg-info" style="margin:6px 0"></div>
      <div style="max-height:420px;overflow:auto"><table id="msg-table"></table></div>
      <div class="row"><button id="msg-more" class="small" hidden>Show more</button></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, timer = null, limit = 100;

  async function search() {
    last = Date.now();
    const p = new URLSearchParams({limit: String(limit)});
    if ($("msg-q").value.trim()) p.set("q", $("msg-q").value.trim());
    if ($("msg-kind").value) p.set("kind", $("msg-kind").value);
    if ($("msg-since").value) p.set("since", $("msg-since").value);
    $("msg-csv").href = "/api/messages/export.csv?" + p.toString().replace(/limit=\d+&?/, "");
    const r = await fetch("/api/messages?" + p);
    if (!r.ok) { $("msg-info").textContent = (await r.json()).detail || r.statusText; return; }
    const res = await r.json();
    $("msg-info").textContent = `${res.items.length} of ${res.total} messages · click a sender to see only its messages`;
    $("msg-more").hidden = res.items.length >= res.total || limit >= 1000;
    sdrbox.patch($("msg-table"), "<tr><th>Time</th><th>Station</th><th>Kind</th><th>Ident</th><th>Label</th></tr>" +
      res.items.map((m) => `<tr title="${esc(JSON.stringify(m.data))}">
        <td class="small">${new Date(m.time * 1000).toLocaleString()}</td><td>${esc(m.station)}</td>
        <td><span class="tag">${esc(m.kind)}</span></td><td><b class="msg-ident" style="cursor:pointer">${esc(m.ident)}</b></td><td>${esc(m.label)}</td></tr>`).join(""));
  }
  const fresh = () => { limit = 100; return search(); };
  const soon = () => { clearTimeout(timer); timer = setTimeout(fresh, 300); };
  $("msg-q").addEventListener("input", soon);
  $("msg-kind").addEventListener("change", fresh);
  $("msg-since").addEventListener("change", fresh);
  $("msg-more").addEventListener("click", () => { limit = Math.min(limit * 2, 1000); search(); });
  $("msg-table").addEventListener("click", (e) => {
    const b = e.target.closest(".msg-ident");
    if (b && b.textContent) { $("msg-q").value = b.textContent; fresh(); }
  });
  sdrbox.panels.push({
    render(status) {
      if (status.store) box.querySelector("h2").textContent = `Message log (${status.store.count} stored)`;
      if (Date.now() - last > 10000) return search();
    },
  });
})();
