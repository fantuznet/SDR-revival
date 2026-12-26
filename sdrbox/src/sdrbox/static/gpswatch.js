// GPS interference panel: aircraft send how well their own GPS works. Where it
// is jammed, every aircraft that flies through reports it, so an ADS-B antenna
// sees interference far beyond its own street. The box counts aircraft per area
// and hour (the `gps-watch` experiment on the stored decodes) and names none.
(() => {
  const {api, when, units} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>GPS interference <span class="sub">jamming seen through the aircraft overhead</span></h2>
    <div class="card" id="gw-card" style="overflow-wrap:anywhere">
      <div class="row" style="flex-wrap:wrap;align-items:center">
        <span id="gw-dot" class="dot"></span><b id="gw-verdict" role="status" style="flex:1 1 220px">Not checked yet.</b>
        <select id="gw-hours" aria-label="Period to check" style="flex:none"><option value="1">last hour</option><option value="6" selected>last 6 hours</option><option value="24">last day</option><option value="48">last 2 days</option></select>
      </div>
      <div class="muted small" id="gw-detail" style="margin-top:4px"></div>
      <div id="gw-error" role="alert" class="err small" hidden></div>
      <div style="max-height:300px;overflow:auto;white-space:nowrap"><table id="gw-areas" aria-label="Areas with poor GPS"></table></div>
      <details id="gw-more" hidden style="margin-top:6px"><summary class="small">Hour by hour</summary>
        <div style="max-height:300px;overflow:auto;white-space:nowrap"><table id="gw-times" aria-label="GPS accuracy hour by hour"></table></div></details>
      <div class="muted small" style="margin-top:6px">Each aircraft reports how accurate its own position is. A poor report means less than
        the ADS-B rules ask for (0.05 nautical miles). The shares are counted as on gpsjam.org, with one aircraft forgiven per area.</div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("gw-" + id);
  const DOT = {fine: "ok", watch: "warn", interference: "fail"};
  const feet = (v) => (v == null ? "" : Math.round(v / 100) * 100 + " ft");
  let last = 0, wanted = 0;

  function where(a) {
    return a.km == null ? `${a.lat.toFixed(1)}, ${a.lon.toFixed(1)}` : `${units.dist(a.km)} ${a.direction}`;
  }

  function render(res) {
    $("dot").className = "dot " + (DOT[res.state] || "");
    $("verdict").textContent = units.words(res.verdict);
    $("detail").textContent = [res.aircraft ? `${res.aircraft} aircraft, ${res.low} with a poor report` : "",
      res.jumped ? `${res.jumped} with a position that jumped, as a false GPS signal can cause` : "",
      res.capped ? "only the newest reports were used" : "",
      res.checked ? "checked " + when(res.checked) : ""].filter(Boolean).join(" · ");
    const poor = res.areas.filter((a) => a.low);
    sdrbox.table($("areas"), ["Area", "Aircraft", "Poor", "Share", "Had it before", "Lowest", "Meaning"],
      poor.map((a) => [where(a), a.aircraft, a.low, a.level === "too few aircraft" ? "" : Math.round(a.percent) + " %", a.changed,
        feet(a.lowest_ft), a.likely ? "interference likely" : a.level === "too few aircraft" ? a.level : a.level === "none" ? "single aircraft" : "old equipment possible"]));
    $("more").hidden = !res.hours.length;
    sdrbox.table($("times"), ["Hour", "Aircraft", "Poor", "Share"],
      res.hours.slice().reverse().map((h) => [when(h.from), h.aircraft, h.low, Math.round(h.percent) + " %"]));
  }

  async function load() {
    last = Date.now();
    const turn = ++wanted;
    const r = await api("/api/gpswatch?" + new URLSearchParams({hours: $("hours").value}));
    if (turn !== wanted) return;  // another period was picked meanwhile
    $("error").hidden = r.ok || r.status === 429;
    if (r.ok) return render(await r.json());
    if (r.status === 429) last = Date.now() - 170000;  // ask again in 10 s
    else $("error").textContent = "The check failed: " + ((await r.json()).detail || r.statusText);
  }

  $("hours").onchange = load;
  sdrbox.panels.push({render() { if (Date.now() - last > 180000) return load(); }});
})();
