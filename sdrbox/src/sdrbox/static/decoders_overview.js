// Digital decoders overview: the summary at the top of the Decoders page (sdrbox/decoders_overview.py).
// For each network system it shows networks known, channels heard, radios and when last heard, and how
// many watched stations are on the air or quiet. It reads the same views as the panels below; receive only.
(() => {
  const {api, when} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Digital decoders <span class="sub">networks, channels heard and watched stations, at a glance</span></h2>
    <div class="card" id="dov-card" style="overflow-wrap:anywhere">
      <div class="muted small" id="dov-off" hidden></div>
      <div style="overflow:auto"><table id="dov-net" aria-label="Network systems heard"></table></div>
      <div class="small" id="dov-watch" style="margin-top:6px"></div>
      <div class="muted small" id="dov-empty" hidden></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("dov-" + id);
  let last = 0;

  const SYSTEMS = ["tetra", "dmr", "tetrapol"];
  const LABEL = {tetra: "TETRA", dmr: "DMR", tetrapol: "TETRAPOL"};

  async function get(path) {
    const r = await api(path);
    if (!r.ok) throw new Error(r.statusText);
    return r.json();
  }

  // Fold the per-network view (/api/netwatch) into one row per system.
  function perSystem(nets) {
    const by = {};
    for (const s of SYSTEMS) by[s] = {networks: 0, heard: 0, radios: new Set(), last: null};
    for (const n of nets || []) {
      const s = by[n.system];
      if (!s) continue;
      s.networks += 1;
      s.heard += n.heard || 0;
      for (const r of n.radios || []) s.radios.add(r);
      if (n.last != null) s.last = s.last == null ? n.last : Math.max(s.last, n.last);
    }
    return by;
  }

  function draw(net, watch) {
    const nets = (net && net.networks) || [];
    const store = net && net.store !== false;
    $("off").hidden = store;
    $("off").textContent = store ? "" : "The message store is off, so nothing is recorded to summarise.";
    const by = perSystem(nets);
    const rows = SYSTEMS.map((s) => {
      const d = by[s];
      return [
        LABEL[s],
        String(d.networks),
        String(d.heard),
        d.radios.size ? [...d.radios].join(", ") : "–",
        d.last != null ? when(d.last) : "–",
      ];
    });
    sdrbox.table($("net"), ["System", "Networks", "Channels heard", "Radios", "Last heard"], rows);

    const total = SYSTEMS.reduce((a, s) => a + by[s].networks, 0);
    $("empty").hidden = total > 0;
    $("empty").textContent = total > 0 ? "" :
      "No DMR, TETRA or TETRAPOL network heard yet. Start “Networks across radios” below.";

    // Station watch, if it is set up.
    const stations = (watch && watch.stations) || [];
    const count = (state) => stations.filter((x) => x.state === state).length;
    const line = $("watch");
    if (!stations.length) {
      line.textContent = "No station is being watched. Add one in the station watch below.";
    } else {
      const onair = count("on air"), quiet = count("quiet");
      const bits = [`${stations.length} station${stations.length === 1 ? "" : "s"} watched`, `${onair} on air`];
      if (quiet) bits.push(`${quiet} quiet (alerting)`);
      line.textContent = bits.join(" · ");
      line.className = quiet ? "small err" : "small";
    }
  }

  async function load() {
    last = Date.now();
    try {
      const [net, watch] = await Promise.all([
        get("/api/netwatch?hours=24"),
        get("/api/stationwatch?hours=24").catch(() => ({stations: []})),
      ]);
      draw(net, watch);
    } catch (error) {
      if (error.message !== "login required") {
        $("off").hidden = false;
        $("off").textContent = "Could not read the decoders: " + error.message;
      }
    }
  }

  sdrbox.panels.push({render: () => (Date.now() - last > 15000 ? load() : null)});
})();
