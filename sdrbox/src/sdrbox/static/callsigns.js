// Callsign log: every callsign heard (APRS packets, WSPR spots) with country,
// first/last heard, count, distance and your own note and star. Click a
// callsign for everything it sent.
(() => {
  const {esc, api, units} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Callsign log <span class="sub">every call heard on APRS and WSPR</span></h2>
    <div class="card">
      <div class="row" style="margin-top:0;align-items:center;flex-wrap:wrap">
        <input id="cs-q" type="search" placeholder="Callsign, e.g. HB9" aria-label="Search callsigns" style="flex:1;min-width:120px">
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
  const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
  const when = (t) => new Date(t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"});

  function params() {
    const p = new URLSearchParams({window: $("cs-window").value});
    if ($("cs-q").value.trim()) p.set("q", $("cs-q").value.trim());
    if ($("cs-all").checked) p.set("all", "1");
    return p;
  }
  // Source tags, then the stations that heard it, leaving out a station
  // named like its source (the "aprs" station on APRS says it twice).
  function heardBy(sources, stations) {
    const tags = new Set(sources.map((s) => String(s).toLowerCase()));
    const others = stations.filter((n) => !tags.has(String(n).toLowerCase()));
    return sources.map((s) => `<span class="tag">${esc(s)}</span>`).join(" ") + (others.length ? " " + esc(others.join(", ")) : "");
  }
  async function load() {
    last = Date.now();
    const p = params();
    $("cs-csv").href = "/api/callsigns/export.csv?" + p;
    const r = await api("/api/callsigns?" + p);
    if (!r.ok) return;
    const res = await r.json();
    const src = [res.store ? "APRS and OpenWebRX+ (message log)" : "", res.wspr_log ? "WSPR" : ""].filter(Boolean).join(" and ");
    $("cs-info").textContent = `${plural(res.calls.length, "callsign")} from ${plural(res.countries, "country", "countries")}` +
      (res.others ? `, ${plural(res.others, "other APRS name")}` : "") + (src ? ` · from ${src}` : "");
    sdrbox.patch($("cs-table"), res.calls.length
      ? "<tr><th></th><th>Call</th><th>Country</th><th>Last heard</th><th>Count</th><th>Heard by</th><th>" + units.far.name + "</th><th>Last message</th><th>Note</th></tr>" +
        res.calls.map((e) => `<tr data-call="${esc(e.call)}" style="cursor:pointer${open === e.call ? ";background:var(--bg)" : ""}">
          <td>${e.star ? "★" : ""}</td><td><button type="button" class="link cs-call" style="white-space:nowrap" aria-expanded="${open === e.call}" title="Everything ${esc(e.call)} sent">${esc(e.call)}</button></td><td class="small">${esc(countryOf(e))}${cbTag(e)}</td>
          <td class="small" title="first ${when(e.first)}">${when(e.last)}</td><td>${e.count}</td>
          <td class="small">${heardBy(e.sources, e.stations)}</td>
          <td>${e.km !== undefined ? units.num(e.km, 0) : ""}</td>
          <td class="small">${esc(e.last_text || (e.locator ? `${e.locator}${e.best_snr !== undefined ? `, best ${e.best_snr} dB` : ""}${e.bands ? " " + e.bands.join(" ") : ""}` : ""))}${e.via && e.via.length ? ` <span class="muted">via ${esc(e.via.join(","))}</span>` : ""}</td>
          <td class="small">${esc(e.note)}</td></tr>`).join("")
      : `<tr><td class="empty">No callsigns heard yet. APRS (decoder: direwolf), WSPR and what OpenWebRX+ decodes fill this log.</td></tr>`);
  }

  // F/HB9XYZ: "France (licence CH)". A station at sea or in the air has no iso.
  function countryOf(e) {
    const visitor = e.iso && e.licensed_in && e.iso !== e.licensed_in;
    return (e.country || "") + (visitor ? ` (licence ${e.licensed_in})` : "");
  }

  // A Swiss call sign for data on CB is no amateur one.
  const cbTag = (e) => e.service === "cb-data"
    ? ` <span class="tag" title="Swiss call sign for data on CB radio, not an amateur call">CB data</span>` : "";

  // F/HB9XYZ goes out with its slash: some proxies refuse %2F. Calls come off
  // the air, so one with "", "." or ".." between slashes, which a browser or a
  // proxy would tidy into another address, is sent as one piece.
  function addressOf(call) {
    const parts = call.split("/");
    const plain = parts.every((p) => !["", ".", ".."].includes(p));
    return "/api/callsigns/" + (plain ? parts.map(encodeURIComponent).join("/") : encodeURIComponent(call));
  }

  async function detail(call) {
    open = call;
    const r = await api(`${addressOf(call)}?window=30d`);
    if (!r.ok) return;
    const d = await r.json();
    // A base call's history can also include other SSIDs and WSPR spots.
    const aprs = d.items.find((i) => i.source === "aprs" && i.call.toUpperCase() === d.call);
    const key = aprs && "aprs:" + aprs.call;
    const track = key ? ` <a class="small" href="/track?focus=${encodeURIComponent(key)}#p-tracks">Track on the Tracking page</a>` : "";
    const href = key && sdrboxMapLink.url(key, $("cs-window").value === "24h" ? 86400 : 604800);
    const map = href ? ` · <a class="small" href="${esc(href)}">Show on map</a>` : "";
    $("cs-detail").innerHTML = `<h3>${esc(d.call)} <span class="muted small">${esc(countryOf(d))}</span>${cbTag(d)}${track}${map}</h3>
      <div class="row" style="align-items:center">
        <label class="small"><input type="checkbox" id="cs-star" ${d.star ? "checked" : ""}> Star</label>
        <input id="cs-note" value="${esc(d.note)}" placeholder="Note (shared by all SSIDs of ${esc(d.base)})" style="flex:1;min-width:0">
        <button class="primary" id="cs-save">Save note</button><button id="cs-close">Close</button>
      </div>
      <div class="small" id="cs-msg" role="status"></div>
      <div style="max-height:260px;overflow:auto;margin-top:8px"><table>${d.items.length
        ? "<tr><th>Time</th><th>Source</th><th>Call</th><th>Heard by</th><th>Message</th></tr>" + d.items.map((i) =>
          `<tr><td class="small">${when(i.time)}</td><td><span class="tag">${esc(i.source)}</span></td><td>${esc(i.call)}</td><td class="small">${String(i.station).toLowerCase() === String(i.source).toLowerCase() ? "" : esc(i.station)}</td>
           <td class="small">${esc(i.text)}${i.path ? ` <span class="muted">${esc(i.path)}</span>` : ""}${i.snr !== undefined && i.snr !== null ? ` <span class="muted">${i.snr} dB</span>` : ""}</td></tr>`).join("")
        : `<tr><td class="empty">Nothing in the last 30 days.</td></tr>`}</table></div>`;
    $("cs-save").addEventListener("click", async () => {
      const btn = $("cs-save"), msg = $("cs-msg");
      const done = sdrbox.running(btn, "Saving");
      try {
        const r = await api("/api/callsigns/note", {method: "POST", json: {call: d.base, note: $("cs-note").value, star: $("cs-star").checked}});
        if (r.ok) { msg.className = "small ok-text"; msg.textContent = `Saved for ${d.base}.`; }
        else { msg.className = "small err"; msg.textContent = "Could not save: " + ((await r.json().catch(() => ({}))).detail || r.statusText); }
      } catch (e) {
        if (e.message !== "login required") { msg.className = "small err"; msg.textContent = "Could not save: " + (e.message || e); }
      } finally { done(); }
      load();
    });
    $("cs-note").addEventListener("keydown", (e) => { if (e.key === "Enter") $("cs-save").click(); });
    $("cs-star").addEventListener("change", () => $("cs-save").click());
    $("cs-close").addEventListener("click", () => { open = null; $("cs-detail").innerHTML = ""; load(); });
    load();
  }

  $("cs-table").addEventListener("click", (e) => {
    // The call is a button (keyboard); a click anywhere on the row works too.
    if (e.target.closest("a, input")) return;
    const tr = e.target.closest("tr[data-call]");
    if (tr) detail(tr.dataset.call);
  });
  const soon = () => { clearTimeout(timer); timer = setTimeout(load, 300); };
  $("cs-q").addEventListener("input", soon);
  $("cs-window").addEventListener("change", load);
  $("cs-all").addEventListener("change", load);
  sdrbox.panels.push({ render() { if (Date.now() - last > 20000) return load(); } });
})();
