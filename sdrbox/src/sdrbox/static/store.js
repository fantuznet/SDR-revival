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
          ${["adsb", "ais", "aprs", "pager", "ism", "acars", "ham", "other"].map((k) => `<option>${k}</option>`).join("")}</select>
        <select id="msg-box" aria-label="Box" style="flex:none;min-width:7em" hidden></select>
        <select id="msg-since" aria-label="Time window" style="flex:none;min-width:7em"><option value="">Any time</option>
          <option value="1h">Last hour</option><option value="24h">Last 24 hours</option><option value="7d">Last 7 days</option></select>
        <a id="msg-csv" class="small" href="/api/messages/export.csv" style="align-self:center;color:var(--accent)">CSV</a>
      </div>
      <div class="row" style="flex-wrap:wrap;align-items:center">
        <input id="msg-near" type="search" placeholder="From around: 46.5, 7.0, a locator, or box" aria-label="Only messages sent from around a place"
          title="Latitude and longitude, a locator like JN36mm, or the word box for where this box stands" style="flex:2 1 180px;min-width:0;">
        <select id="msg-km" aria-label="How far from there" style="flex:none;min-width:7em" hidden></select>
      </div>
      <div class="muted small" id="msg-info" style="margin:6px 0"><span id="msg-total"></span>
        <button id="msg-clear" class="small" hidden title="Show every sender again">clear filter ×</button></div>
      <div style="max-height:420px;overflow:auto"><table id="msg-table"></table></div>
      <div class="row"><button id="msg-more" class="small" hidden>Show more</button></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  let last = 0, timer = null, limit = 100, shown = null, stored = null;
  // Messages of paired boxes that are kept here too (the Fleet page): name -> how many.
  let boxes = {}, own = null;
  const ALL = "*";  // this box and the others; no value: only what this box received
  function boxChoice() {
    const pick = $("msg-box"), names = Object.keys(boxes), before = pick.value;
    pick.hidden = !names.length;
    const now = pick.options.length && (before === "" || before === ALL || names.includes(before)) ? before : ALL;
    sdrbox.patch(pick, names.length ? [[ALL, "All boxes"], ["", "This box"], ...names.map((n) => [n, n])]
      .map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("") : "");
    if (names.length) pick.value = now;
    stored = own === null ? null : !names.length || now === "" ? own
      : now === ALL ? names.reduce((n, name) => n + boxes[name], own) : boxes[now];
    return (names.length ? now : "") !== before;
  }
  // A link can ask for one place: the map has one for each sender.
  const link = new URLSearchParams(location.search), near = $("msg-near"), far = $("msg-km");
  far.innerHTML = [1, 5, 10, 25, 50, 100, 250, 500].map((km) => `<option value="${km}">${esc(sdrbox.units.dist(km))}</option>`).join("");
  far.value = "10";
  if (link.get("near")) {
    near.value = link.get("near").slice(0, 60);
    if ([...far.options].some((o) => o.value === link.get("km"))) far.value = link.get("km");
  }
  const filtered = () => !!($("msg-q").value.trim() || $("msg-kind").value || $("msg-since").value || near.value.trim());
  // One count for heading and info line: the search answers every 10 s, the
  // live status counts every message as it is stored. Without a filter the
  // newer of the two is the total.
  function counts() {
    const all = shown && !shown.filtered ? Math.max(shown.total, stored ?? 0) : stored;
    if (all !== null && all !== undefined) $("msg-count").textContent = `${all} stored`;
    if (!shown) return;
    const total = shown.filtered ? shown.total : all;
    $("msg-total").textContent = `Showing ${shown.items} of ${total} ${shown.filtered ? "matching " : ""}message${total === 1 ? "" : "s"}` +
      (shown.items ? " · pick a sender to see only its messages" : "") +
      (shown.since ? ` · places of messages before ${sdrbox.when(shown.since)} are still being read` : "");
  }

  async function search() {
    last = Date.now();
    const p = new URLSearchParams({limit: String(limit)});
    if ($("msg-q").value.trim()) p.set("q", $("msg-q").value.trim());
    if ($("msg-kind").value) p.set("kind", $("msg-kind").value);
    if ($("msg-since").value) p.set("since", $("msg-since").value);
    if ($("msg-box").value) p.set("box", $("msg-box").value);
    far.hidden = !near.value.trim();
    if (!far.hidden) { p.set("near", near.value.trim()); p.set("km", far.value); }
    $("msg-csv").href = "/api/messages/export.csv?" + p.toString().replace(/limit=\d+&?/, "");
    const r = await fetch("/api/messages?" + p);
    if (!r.ok) { $("msg-total").textContent = (await r.json().catch(() => ({}))).detail || r.statusText; return; }
    const res = await r.json();
    shown = {items: res.items.length, total: res.total, filtered: filtered(), since: res.complete_since};
    counts();
    $("msg-clear").hidden = !$("msg-q").value.trim();
    $("msg-more").hidden = res.items.length >= res.total || limit >= 1000;
    // The kind shows next to the station only when it says something more
    // (the demo's "adsb" station decodes adsb).
    sdrbox.patch($("msg-table"), "<tr><th>Time</th><th>Station</th><th>Ident</th><th>Label</th></tr>" +
      res.items.map((m) => `<tr title="${esc(JSON.stringify(m.data))}">
        <td class="small">${sdrbox.when(m.time, {seconds: true})}</td>
        <td>${m.box ? `<span class="tag" title="Received by the box ${esc(m.box)}">${esc(m.box)}</span> ` : ""}${esc(m.station)}${String(m.kind).toLowerCase() !== String(m.station).toLowerCase() ? ` <span class="tag">${esc(m.kind)}</span>` : ""}</td>
        <td>${m.ident ? `<button type="button" class="link msg-ident" style="white-space:nowrap" title="Only this sender's messages">${esc(m.ident)}</button>` : ""}</td><td style="word-break:break-word">${esc(m.label)}</td></tr>`).join(""));
  }
  const fresh = () => { limit = 100; return search(); };
  const soon = () => { clearTimeout(timer); timer = setTimeout(fresh, 300); };
  $("msg-q").addEventListener("input", soon);
  $("msg-kind").addEventListener("change", fresh);
  $("msg-since").addEventListener("change", fresh);
  near.addEventListener("change", fresh);  // not at every key: half a place is none
  near.addEventListener("search", fresh);  // its x in some browsers
  far.addEventListener("change", fresh);
  $("msg-box").addEventListener("change", () => { boxChoice(); shown = null; return fresh(); });
  $("msg-more").addEventListener("click", () => { limit = Math.min(limit * 2, 1000); search(); });
  $("msg-table").addEventListener("click", (e) => {
    const b = e.target.closest(".msg-ident");
    if (b && b.textContent) { $("msg-q").value = b.textContent; fresh(); }
  });
  $("msg-clear").addEventListener("click", () => { $("msg-q").value = ""; fresh(); $("msg-q").focus(); });
  sdrbox.panels.push({
    render(status) {
      let other = false;
      if (status.store) {
        own = status.store.count;
        boxes = status.store.boxes || {};
        other = boxChoice();
        counts();
      }
      if (other || Date.now() - last > 10000) return search();
    },
  });
})();
