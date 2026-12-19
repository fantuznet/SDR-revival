// OpenWebRX+ bridge panel: which devices sdrbox gave to OpenWebRX+, and
// when it last wrote settings.json and restarted the container.
(() => {
  const {esc} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = '<h2>OpenWebRX+ bridge</h2><div class="card" id="owrx-bridge"></div>';
  document.getElementById("panels-side").appendChild(box);
  const ago = (t) => {
    if (!t) return "never";
    const s = Math.max(0, Math.round(Date.now() / 1000 - t));
    return s < 90 ? s + " s ago" : s < 5400 ? Math.round(s / 60) + " min ago" : sdrbox.when(t);
  };
  sdrbox.panels.push({
    render(status) {
      const b = status.openwebrx;
      const el = document.getElementById("owrx-bridge");
      if (!b) { box.hidden = true; return; }
      box.hidden = false;
      const r = b.last_restart;
      const restart = !r ? "never"
        : `<span class="dot ${r.ok === false ? "fail" : r.ok ? "ok" : ""}" style="display:inline-block"></span> ${esc(ago(r.time))}` +
          (r.ok === false ? ` <span class="small">${esc(r.detail)}</span>` : "");
      const devs = b.devices.length
        ? b.devices.map((d) => `<div><b>${esc(d.device)}</b> <span class="muted small">${esc(d.station)}: ${esc(d.profiles.join(", "))}</span></div>`).join("")
        : '<span class="muted">No device assigned to OpenWebRX+.</span>';
      const problems = [...b.errors.map((e) => `<div style="color:var(--fail)">${esc(e)}</div>`),
                        ...b.warnings.map((w) => `<div style="color:var(--warn)">${esc(w)}</div>`)].join("");
      // Rendered on every live update: patch in place so the "Sync now"
      // button a user is pressing survives (static/dom.js).
      sdrbox.patch(el, `${devs}
        <table class="small" style="margin-top:8px">
          <tr><td class="muted">Settings</td><td><code>${esc(b.settings)}</code></td></tr>
          <tr><td class="muted">Last check</td><td>${esc(ago(b.last_sync))}${b.pending ? ' <span class="tag">pending</span>' : b.verifying ? ' <span class="tag">checking device list</span>' : ""}</td></tr>
          <tr><td class="muted">Last write</td><td>${b.last_write ? esc(ago(b.last_write)) : b.last_sync ? "not needed, file up to date" : "never"}</td></tr>
          <tr><td class="muted">Last restart</td><td>${restart}</td></tr>
          <tr><td class="muted">Restart with</td><td><code>${esc(b.restart || "(none)")}</code></td></tr>
        </table>
        ${problems ? `<div class="small" style="margin-top:6px">${problems}</div>` : ""}
        <div class="row"><button onclick="sdrbox.post('/api/openwebrx/sync')">Sync now</button></div>`);
    },
  });
})();
