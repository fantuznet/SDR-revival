// Automation panel (autopilot.py): recovery of failed stations, rules that
// react to decodes, and the alert targets, with switches for each.
(() => {
  const {esc} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Automation</h2>
    <div class="card" id="ap-card">
      <div class="row small">
        <label title="Start failed stations again (1 min, 5 min, 15 min, then hourly) and start-at-boot stations of radios plugged in later"><input type="checkbox" id="ap-recover"> Recover failed stations</label>
        <label title="Reset the USB of a radio that is plugged in and does not answer, a few times with growing pauses. Not tried on a real radio yet, so it is off until you switch it on"><input type="checkbox" id="ap-usb"> USB resets</label>
        <label title="React to decodes as the rules: section says"><input type="checkbox" id="ap-rules"> Rules</label>
        <button class="small" id="ap-test" hidden title="Send a test message to every alert target">Test alert</button>
      </div>
      <div class="small" id="ap-recovering"></div>
      <div id="ap-rule-list"></div>
      <details class="small"><summary>Recent automation events</summary><div id="ap-log" class="muted"></div></details>
      <div class="small" id="ap-msg"></div>
    </div>`;
  document.getElementById("panels-side").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const clock = (t) => t ? new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}) : "";
  const say = (text, bad) => { $("ap-msg").textContent = text || ""; $("ap-msg").style.color = bad ? "var(--warn)" : ""; };

  async function send(url, json) {
    try {
      const r = await sdrbox.api(url, {method: "POST", json});
      if (!r.ok) { say((await r.json().catch(() => ({}))).detail || r.statusText, true); return null; }
      say("");
      return await r.json();
    } catch (e) { return null; }
  }

  $("ap-recover").addEventListener("change", (e) => send("/api/autopilot", {recover: e.target.checked}));
  $("ap-usb").addEventListener("change", (e) => send("/api/autopilot", {usb_reset: e.target.checked}));
  $("ap-rules").addEventListener("change", (e) => send("/api/autopilot", {rules: e.target.checked}));
  $("ap-test").addEventListener("click", async () => {
    const res = await send("/api/alerts/test");
    if (res) say(Object.entries(res).map(([k, v]) => `${k}: ${v}`).join(", "), Object.values(res).some((v) => v !== "ok"));
  });
  $("ap-card").addEventListener("change", (e) => {
    const rule = e.target.dataset && e.target.dataset.rule;
    if (rule) send(`/api/autopilot/rules/${encodeURIComponent(rule)}`, {enabled: e.target.checked});
  });
  $("ap-card").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-retry]");
    if (b) send(`/api/autopilot/recover/${encodeURIComponent(b.dataset.retry)}`);
  });

  let lastLog = 0;
  async function loadLog() {
    lastLog = Date.now();
    try {
      const r = await sdrbox.api("/api/autopilot");
      if (!r.ok) return;
      const v = await r.json();
      sdrbox.patch($("ap-log"), v.log.slice().reverse().map((x) =>
        `<div>${esc(clock(x.time))} ${esc(x.event)}</div>`).join("") || "<div>Nothing yet.</div>");
    } catch (e) { /* login form shown */ }
  }

  // The service outside that speaks up when this box falls silent (alerts: heartbeat).
  const life = (h) => !h ? "" : `<div class="muted">${h.error
    ? `The last sign of life did not get through: ${esc(h.error)}.`
    : h.last ? `Last sign of life sent ${esc(clock(h.last))}.` : "The first sign of life follows the next health check."}</div>`;

  sdrbox.panels.push({
    render(status) {
      const a = status.autopilot;
      if (!a) return;
      const alerts = status.alerts;
      if (document.activeElement !== $("ap-recover")) $("ap-recover").checked = a.recover;
      if (document.activeElement !== $("ap-rules")) $("ap-rules").checked = a.rules_on;
      if (document.activeElement !== $("ap-usb")) $("ap-usb").checked = a.usb_reset > 0;
      $("ap-test").hidden = !alerts?.can_test;
      const rec = a.recovering.map((r) => `<div><span class="dot ${r.restarted_at ? "ok" : "warn"}" style="display:inline-block"></span>
        <b>${esc(r.station)}</b> ${r.restarted_at ? `running again since ${esc(clock(r.restarted_at))}` :
        `${r.gave_up ? "given up after " + esc(r.attempts) + " tries" : r.waits ? "waits for its radio" :
          (r.attempts ? esc(r.attempts) + " tries, " : "") + "next " + esc(clock(r.next_at))}
         <button class="small" data-retry="${esc(r.station)}">Try now</button>`}
        <div class="muted">${esc(r.last_error || r.reason)}</div></div>`).join("");
      const open = alerts && alerts.open && alerts.open.length ? `<div>Alerts open: ${alerts.open.map((o) =>
        `<span class="tag" title="${esc(o.status)} since ${esc(clock(o.since))}">${esc(o.device)} ${esc(o.check)}</span>`).join(" ")}</div>` : "";
      sdrbox.patch($("ap-recovering"), (rec || `<div class="muted">${a.recover ? "All stations that should run are running." : "Recovery is off."}</div>`) + open +
        `<div class="muted">A station is started again at most ${esc(a.tries)} times, then the box gives up and says so. ${a.usb_reset ?
          `A radio that does not answer gets ${esc(a.usb_reset)} USB resets at most.` : "USB resets of a radio that does not answer are off: nobody has tried them on a real one yet."}</div>` +
        (alerts && alerts.targets.length ? `<div class="muted">Alerts go to ${esc(alerts.targets.join(", "))}.${Object.entries(alerts.waiting || {}).map(([t, n]) => ` ${esc(n)} for ${esc(t)} wait until it can be reached.`).join("")}</div>` : `<div class="muted">No target in an alerts: section, so problems are not sent anywhere (docs/maintenance.md).</div>`) + life(alerts?.heartbeat));
      const runs = a.runs.map((r) => `<div class="small">Rule <b>${esc(r.rule)}</b> runs ${esc(r.station)} until ${esc(clock(r.until))}</div>`).join("");
      sdrbox.patch($("ap-rule-list"), a.rules.length ? runs + `<table class="small"><tr><th></th><th>Rule</th><th>Fired</th><th>Last</th></tr>` +
        a.rules.map((r) => `<tr><td><input type="checkbox" data-rule="${esc(r.name)}" ${r.enabled ? "checked" : ""} ${a.rules_on ? "" : "disabled"} title="Enable or disable this rule"></td>
          <td><b>${esc(r.name)}</b><br><span class="muted">${esc(r.actions.join(", "))}</span></td>
          <td>${esc(r.count || 0)}</td><td>${esc(clock(r.last))}<br><span class="muted">${esc(r.result || "")}</span></td></tr>`).join("") + "</table>" :
        `<div class="muted small">No rules: section in the stations file. Rules react to decodes (an alert when a callsign comes back, a recording when a pager says so); see docs/maintenance.md.</div>`);
      if (Date.now() - lastLog > 30000 || $("ap-log").parentElement.open && Date.now() - lastLog > 5000) loadLog();
    },
  });
})();
