// FM stations panel: who is on the FM band here, by the name each station sends
// (RDS), with its country and distance. Distant stations come first: they show
// that the troposphere or the ionosphere carries far today. A radio watches one
// slice of the band live (the `fm-stations` experiment, one scan per 3 s block).
(() => {
  const {api, when, units} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>FM stations <span class="sub">names, countries, distances and distant reception</span></h2>
    <div class="card" id="fm-card" style="overflow-wrap:anywhere">
      <div class="muted small">Names every FM station in a slice of the band and points out those from far away.
        Distances need the station's location (Overview, Location), and are exact where the transmitter is in a register of the RF map or in your own list there.</div>
      <div class="row" style="flex-wrap:wrap;margin-top:8px">
        <select id="fm-radio" style="flex:1 1 140px;max-width:260px" aria-label="Radio for the FM station finder"></select>
        <input id="fm-centre" type="text" maxlength="32" style="width:100px" aria-label="Centre of the FM band slice"
          title="Centre of the slice, e.g. 98M">
        <button class="primary" id="fm-start" disabled>Find stations</button><button id="fm-stop" disabled>Stop</button>
      </div>
      <div class="muted small" style="margin-top:6px"><b>Find stations</b> takes the radio over from the job it runs now.</div>
      <div class="small" id="fm-live"></div>
      <div id="fm-error" role="alert" class="err small" hidden></div>
      <h3>Stations heard <span class="muted small" id="fm-count"></span></h3>
      <div class="row small" style="margin:0 0 6px">
        <select id="fm-hours" aria-label="How far back" style="flex:none"><option value="1">last hour</option><option value="24" selected>last day</option><option value="168">last 7 days</option></select>
      </div>
      <div class="muted small" id="fm-empty"></div>
      <div style="max-height:360px;overflow:auto;white-space:nowrap"><table id="fm-list" aria-label="FM stations heard"></table></div>
      <div class="muted small" id="fm-credits"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("fm-" + id);
  const COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
  let last = 0, state = null;

  function distance(s) {
    if (s.km == null) return "";
    if (s.at_least) return `at least ${units.dist(s.km)}`;
    return units.dist(s.km) + (s.bearing_deg == null ? "" : " " + COMPASS[Math.round(s.bearing_deg / 45) % 8]);
  }

  function name(s) {
    const out = [s.name || "no name yet"];
    if (s.distant) {
      const tag = document.createElement("span");
      tag.className = "tag";
      tag.title = "Farther than FM normally reaches here";
      tag.textContent = "distant";
      out.push(" ", tag);
    }
    return out;
  }

  function render(res) {
    state = res;
    if (!$("centre").value && document.activeElement !== $("centre")) $("centre").value = res.default_hz / 1e6 + "M";
    $("centre").title = `Centre of the slice, e.g. ${res.default_hz / 1e6}M. ${res.band}`;
    sdrbox.monitor.show({radio: $("radio"), start: $("start"), stop: $("stop"), live: $("live")}, res, "FM station finder");
    const list = res.stations, far = list.filter((s) => s.distant).length;
    $("count").textContent = !list.length ? "" : `${list.length}${far ? `, ${far} distant` : ""}${res.capped ? ", not all shown" : ""}`;
    $("empty").textContent = !res.store ? "The message store is off (--no-store): live results are not kept."
      : list.length ? "" : res.scans ? "No FM station heard in this period. Check the antenna and the gain."
        : "Nothing scanned in this period. Pick a radio and start the finder.";
    sdrbox.table($("list"), ["MHz", "Station", "Country", "Distance", "Transmitter", "Type", "Code", "Level", "Last heard"],
      list.map((s) => [(s.frequency_hz / 1e6).toFixed(2), name(s), s.countries.join(" or "), distance(s), s.transmitter,
        s.type, s.pi, s.level_db == null ? "" : s.level_db + " dB", when(s.last)]));
    $("credits").textContent = [...new Set(list.map((s) => s.credit).filter(Boolean))].join(" · ");
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/fm?" + new URLSearchParams({hours: $("hours").value}));
    if (r.ok) render(await r.json());
  }

  async function control(button, label, work) {
    $("error").hidden = true;
    const done = sdrbox.running(button, label);
    try { await work(); } catch (error) {
      if (error.message !== "login required") { $("error").textContent = error.message; $("error").hidden = false; }
    } finally { done(); }
    await load();
  }

  $("start").onclick = () => control($("start"), "Starting", async () => {
    const r = await api("/api/fm/listen", {method: "POST", json: {device: $("radio").value, freq: $("centre").value.trim()}});
    if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
  });
  $("stop").onclick = () => control($("stop"), "Stopping", () => sdrbox.monitor.stop(state));
  $("hours").onchange = load;
  sdrbox.panels.push({render() { if (Date.now() - last > 15000) return load(); }});
})();
