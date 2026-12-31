// MQTT: is the box connected to the broker, what it tells, and what OpenWebRX+ reports.
(() => {
  const {esc} = sdrbox;
  const box = document.createElement("div");
  box.id = "p-mqtt";
  box.innerHTML = `<h2>MQTT and Home Assistant <span class="sub">what other programs in your home learn from this box</span></h2>
    <div class="card"><div id="mq-state"></div>
      <div style="overflow-x:auto"><table id="mq-table"></table></div>
      <div class="muted small" style="margin-top:8px">The box only tells: nothing that comes by MQTT starts or changes anything here. To test the broker: <code>sdrbox mqtt test</code></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const n = (x) => Number(x).toLocaleString();

  sdrbox.panels.push({ render(status) {
    const m = status && status.mqtt;
    box.hidden = !m;
    if (!m) return;
    const since = sdrbox.when(m.since);
    sdrbox.patch($("mq-state"), m.connected
      ? `<b class="ok-text">Connected</b> to <code>${esc(m.broker)}</code>${m.tls ? " (encrypted)" : ""} since ${esc(since)}.${m.error ? ` <span class="err">${esc(m.error)}</span>` : ""}`
      : `<b class="err">Not connected</b> to <code>${esc(m.broker)}</code> since ${esc(since)}. ${esc(m.error || "")}`);
    const rows = [["Topics", `<code>${esc(m.topic)}/…</code>, ${n(m.sent)} messages sent${m.dropped ? `, ${n(m.dropped)} left out while there was no connection` : ""}`]];
    rows.push(["Home Assistant", m.home_assistant ? `finds this box and ${n(m.sensors)} sensor${m.sensors === 1 ? "" : "s"} by itself` : "not told about devices (home_assistant: false)"]);
    if (m.decodes.length) rows.push(["Live decodes", esc(m.decodes.join(", "))]);
    const o = m.openwebrx;
    if (o) {
      const modes = Object.entries(o.modes).map(([k, v]) => `${esc(k)} ${n(v.count)}`).join(", ");
      rows.push(["From OpenWebRX+", `${modes || `nothing yet on <code>${esc(o.topic)}</code>`}${o.too_many ? `, ${n(o.too_many)} left out because they came too fast` : ""}`]);
    }
    sdrbox.patch($("mq-table"), rows.map(([k, v]) => `<tr><th style="text-align:left;white-space:nowrap">${k}</th><td>${v}</td></tr>`).join(""));
  } });
})();
