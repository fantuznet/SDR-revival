// Scheduler panel: upcoming runs (next 24 h) with a run-now button per schedule.
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Schedule <span class="sub">runs in the next 24 h</span></h2>
    <div class="card"><div class="muted small" id="sch-info"></div>
    <div class="small" id="sch-msg" role="status"></div>
    <div style="max-height:420px;overflow:auto"><table id="sch-table"></table></div></div>`;
  document.getElementById("panels-side").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const t = (iso) => new Date(iso).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  const day = (iso) => new Date(iso).toLocaleDateString([], {weekday: "short"});
  let last = 0, loadErr = false, inFlight = 0;
  async function detail(r) { try { return (await r.json()).detail || r.statusText; } catch { return r.statusText; } }
  // A short line under the buttons: what Run now did, or why it could not.
  function say(text, cls = "") {
    $("sch-msg").textContent = text;
    $("sch-msg").className = "small " + cls;
  }

  async function load() {
    last = Date.now();
    if (inFlight) return;  // a redraw would undo the button's "Starting…"
    let s;
    try {
      const r = await api("/api/schedule");
      if (!r.ok) throw new Error(await detail(r));
      s = await r.json();
    } catch (e) {
      if (e.message !== "login required") { say(`Could not load the schedule: ${e.message || e}`, "err"); loadErr = true; }
      return;
    }
    if (loadErr) { loadErr = false; say(""); }
    const names = s.schedules.filter((x) => x.enabled).map((x) => x.name);
    sdrbox.patch($("sch-info"), (s.errors || []).map((e) => `<div style="color:var(--warn)">${esc(e)}</div>`).join("") +
      (names.length ? "Run now: " + names.map((n) =>
        `<button class="small" data-schedule="${esc(n)}">${esc(n)}</button>`).join(" ") : "") +
      (s.runs.length ? "" : "<div>Nothing scheduled in the next 24 h.</div>"));
    sdrbox.patch($("sch-table"), !s.runs.length ? "" : "<tr><th>When</th><th>Run</th><th>State</th></tr>" + s.runs.map((r) => `<tr>
      <td class="small">${day(r.start)} ${t(r.start)}–${t(r.end)}</td>
      <td><b>${esc(r.booking ? `booked${r.note ? `: ${r.note}` : ""}` : r.station)}</b> <span class="muted small">${esc(r.device)}</span>
        ${r.satellite ? `<br><span class="small">${esc(r.satellite)} · max ${esc(r.max_elevation)}°</span>` : ""}</td>
      <td class="small"><span class="dot ${r.status === "running" ? "ok" : r.status === "skipped" ? "warn" : ""}" style="display:inline-block"></span>
        ${esc(r.status)}${r.reason ? `<br><span class="muted">${esc(r.reason)}</span>` : ""}</td></tr>`).join(""));
  }
  $("sch-info").addEventListener("click", (e) => {
    const button = e.target.closest("button[data-schedule]");
    if (button) runNow(button);
  });
  async function runNow(button) {
    const name = button.dataset.schedule;
    const done = sdrbox.running(button, "Starting");
    inFlight++;
    try {
      const r = await api(`/api/schedule/${encodeURIComponent(name)}/run-now`, {method: "POST"});
      if (r.ok) say(`Started ${name}.`, "ok-text"); else say(`${name}: ${await detail(r)}`, "err");
    } catch (e) {
      if (e.message !== "login required") say(`${name}: ${e.message || e}`, "err");
    } finally { inFlight--; done(); }
    load();
  }
  // Reload when a run starts or ends, else every 30 s. A run in progress used
  // to reload the table on every live update (each second).
  let seen = "";
  sdrbox.panels.push({
    render(status) {
      const sig = JSON.stringify((status.schedule && status.schedule.active) || []);
      if (sig !== seen || Date.now() - last > 30000) {
        seen = sig;
        return load();
      }
    },
  });
})();
