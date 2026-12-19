// Decoded-message store panel: search box, kind filter, results table.
(() => {
  const {esc} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Message log <span class="sub" id="msg-count"></span></h2>
    <div class="card">
      <div class="row" style="margin-top:0;flex-wrap:wrap;align-items:center">
        <input id="msg-q" type="search" placeholder="Search callsign, hex, MMSI, text…" aria-label="Search messages"
          style="flex:2 1 180px;min-width:0;">
        <select id="msg-kind" aria-label="Kind" style="flex:none;min-width:7em"><option value="">All kinds</option>
          ${["adsb", "ais", "aprs", "pager", "ism", "acars", "other"].map((k) => `<option>${k}</option>`).join("")}</select>
        <select id="msg-since" aria-label="Time window" style="flex:none;min-width:7em"><option value="">Any time</option>
          <option value="1h">Last hour</option><option value="24h">Last 24 hours</option><option value="7d">Last 7 days</option></select>
        <a id="msg-csv" class="small" href="/api/messages/export.csv" style="align-self:center;color:var(--accent)">CSV</a>
      </div>
      <div class="muted small" id="msg-info" style="margin:6px 0"><span id="msg-total"></span>
        <button id="msg-clear" class="small" hidden title="Show every sender again">clear filter ×</button></div>
      <div style="max-height:420px;overflow:auto"><table id="msg-table"></table></div>
      <div class="row"><button id="msg-more" class="small" hidden>Show more</button></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, timer = null, limit = 100, shown = null, stored = null;
  const filtered = () => !!($("msg-q").value.trim() || $("msg-kind").value || $("msg-since").value);
  // One count for heading and info line: the search answers every 10 s, the
  // live status counts every message as it is stored. Without a filter the
  // newer of the two is the total.
  function counts() {
    const all = shown && !shown.filtered ? Math.max(shown.total, stored ?? 0) : stored;
    if (all !== null && all !== undefined) $("msg-count").textContent = `${all} stored`;
    if (!shown) return;
    const total = shown.filtered ? shown.total : all;
    $("msg-total").textContent = `Showing ${shown.items} of ${total} ${shown.filtered ? "matching " : ""}message${total === 1 ? "" : "s"}` +
      (shown.items ? " · pick a sender to see only its messages" : "");
  }

  async function search() {
    last = Date.now();
    const p = new URLSearchParams({limit: String(limit)});
    if ($("msg-q").value.trim()) p.set("q", $("msg-q").value.trim());
    if ($("msg-kind").value) p.set("kind", $("msg-kind").value);
    if ($("msg-since").value) p.set("since", $("msg-since").value);
    $("msg-csv").href = "/api/messages/export.csv?" + p.toString().replace(/limit=\d+&?/, "");
    const r = await fetch("/api/messages?" + p);
    if (!r.ok) { $("msg-total").textContent = (await r.json().catch(() => ({}))).detail || r.statusText; return; }
    const res = await r.json();
    shown = {items: res.items.length, total: res.total, filtered: filtered()};
    counts();
    $("msg-clear").hidden = !$("msg-q").value.trim();
    $("msg-more").hidden = res.items.length >= res.total || limit >= 1000;
    // The kind shows next to the station only when it says something more
    // (the demo's "adsb" station decodes adsb).
    sdrbox.patch($("msg-table"), "<tr><th>Time</th><th>Station</th><th>Ident</th><th>Label</th></tr>" +
      res.items.map((m) => `<tr title="${esc(JSON.stringify(m.data))}">
        <td class="small">${new Date(m.time * 1000).toLocaleString()}</td>
        <td>${esc(m.station)}${String(m.kind).toLowerCase() !== String(m.station).toLowerCase() ? ` <span class="tag">${esc(m.kind)}</span>` : ""}</td>
        <td>${m.ident ? `<button type="button" class="link msg-ident" style="white-space:nowrap" title="Only this sender's messages">${esc(m.ident)}</button>` : ""}</td><td style="word-break:break-word">${esc(m.label)}</td></tr>`).join(""));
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
  $("msg-clear").addEventListener("click", () => { $("msg-q").value = ""; fresh(); $("msg-q").focus(); });
  sdrbox.panels.push({
    render(status) {
      if (status.store) { stored = status.store.count; counts(); }
      if (Date.now() - last > 10000) return search();
    },
  });
})();
