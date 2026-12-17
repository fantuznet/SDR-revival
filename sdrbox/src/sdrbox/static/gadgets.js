// Gadgets panel: the sensor bestiary (every rtl_433 device type heard, with
// achievements) and the signal hunter's latest catches.
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Gadgets</h2>
    <div class="card">
      <div class="muted small" id="gd-note"></div>
      <div id="gd-body" hidden>
      <h3>Sensor bestiary <span class="muted small" id="gd-count"></span></h3>
      <div id="gd-badges" class="small" style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:6px"></div>
      <div style="max-height:240px;overflow:auto"><table id="gd-species"></table></div>
      <h3>Signal hunter <span class="sub" id="gd-hunting"></span></h3>
      <div style="max-height:240px;overflow:auto"><table id="gd-catches"></table></div>
      </div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const icons = {weather: "☂", tyre: "◎", doorbell: "♪", meter: "▤", security: "⚑", other: "?"};
  const when = (t) => new Date(t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"});
  let last = 0;

  async function load() {
    last = Date.now();
    const r = await api("/api/gadgets");
    if (!r.ok) return;
    const res = await r.json();
    $("gd-body").hidden = !res.available;
    $("gd-note").className = res.available ? "muted small" : "empty";
    if (!res.available) { $("gd-note").textContent = res.why; return; }
    const b = res.bestiary;
    $("gd-note").textContent = res.note || "";
    $("gd-count").textContent = `${b.species} species, ${b.messages} catches, ${b.days} days`;
    $("gd-badges").innerHTML = b.achievements.map((a) =>
      `<span title="${esc(a.how)}" class="tag${a.done ? " ok" : ""}" style="padding:2px 8px;border-radius:10px;${a.done ? "" : "opacity:.6"}">${a.done ? "★" : "☆"} ${esc(a.name)}</span>`).join("");
    $("gd-species").innerHTML = b.table.length
      ? "<tr><th></th><th>Species</th><th>Class</th><th>Seen</th><th>Individuals</th><th>Rarity</th><th>Last</th></tr>" +
        b.table.map((s) => `<tr><td>${icons[s.class] || "?"}</td><td>${esc(s.model)}</td><td>${esc(s.class)}</td>
          <td>${s.count}</td><td>${s.individuals}</td><td>${esc(s.rarity)}</td><td class="small">${when(s.last)}</td></tr>`).join("")
      : `<tr><td class="empty">No rtl_433 decodes yet: add a decoder: rtl_433 station.</td></tr>`;
    $("gd-hunting").innerHTML = res.hunting && res.hunting.length
      ? `<span class="tag ok">running: ${esc(res.hunting.join(", "))}</span>`
      : `<span class="muted">not running: pick “Burst hunter 433/868 MHz” in a radio's menu</span>`;
    $("gd-catches").innerHTML = res.catches.length
      ? "<tr><th>When</th><th>MHz</th><th>ms</th><th>dB</th><th>What it looks like</th><th>Decoded as</th><th></th></tr>" +
        res.catches.map((c) => `<tr><td class="small">${when(c.time)}</td><td>${(c.freq / 1e6).toFixed(4)}</td>
          <td>${c.duration_ms}${c.cut ? "+" : ""}</td><td>+${c.snr_db}</td><td class="small">${esc(c.summary)}${c.file ? ` <code>${esc(c.file)}</code>` : ""}</td>
          <td class="small">${c.decoded ? `<a href="/track?focus=${encodeURIComponent(c.decoded.kind + ":" + c.decoded.ident)}#p-tracks">${esc(c.decoded.label || c.decoded.kind)} ${esc(c.decoded.ident)}</a>` : `<span class="muted">—</span>`}</td>
          <td><button class="small" data-fox="${c.freq}" title="Open the fox hunt meter on this frequency">Fox</button></td></tr>`).join("")
      : `<tr><td class="empty">No catches in <code>${esc(res.hunt_dir)}</code> yet (sdrdsp gadget hunt).</td></tr>`;
  }

  box.addEventListener("click", (e) => {
    const b = e.target.closest("[data-fox]");
    if (b) document.dispatchEvent(new CustomEvent("sdrbox-fox", {detail: {freq: Number(b.dataset.fox)}}));
  });

  sdrbox.panels.push({ render() { if (Date.now() - last > 30000) return load(); } });
})();
