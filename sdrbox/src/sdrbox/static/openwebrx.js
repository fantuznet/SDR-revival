// OpenWebRX+ bridge panel: which devices sdrbox gave to OpenWebRX+, when it
// last wrote settings.json and restarted the container, and whether a change
// is held while listeners are connected.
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
      // Issue 116: a held change waits for listeners; removals may go live.
      const h = b.held;
      const held = h ? `<div class="small" style="color:var(--warn);margin-top:6px">Change held until listeners leave or ${esc(sdrbox.when(h.until))}. ` +
        (h.stale ? `Metrics unavailable. The last count was ${esc(String(h.listeners))}. `
          : `${esc(String(h.listeners))} listener(s) connected. `) +
        "Sync now applies the change immediately.</div>" : "";
      // Issue 330: gains per band. A new one waits as long as somebody listens.
      const gains = (b.gains_waiting ? '<div class="small" style="margin-top:6px">New gains wait until nobody is listening. Sync now applies them and restarts OpenWebRX+.</div>' : "") +
        (b.gains_by_hand?.length ? `<div class="small muted" style="margin-top:6px">Gain set in OpenWebRX+, left alone: ${esc(b.gains_by_hand.join(", "))}</div>` : "");
      const l = b.last_live;
      const live = !b.live_removal ? '<span class="muted">off (restart instead; see docs)</span>'
        : !l ? "on, not used yet"
        : `<span class="dot ${l.ok ? "ok" : "fail"}" style="display:inline-block"></span> ${esc(ago(l.time))} <span class="small">${esc(l.detail)}</span>`;
      const problems = [...b.errors.map((e) => `<div style="color:var(--fail)">${esc(e)}</div>`),
                        ...b.warnings.map((w) => `<div style="color:var(--warn)">${esc(w)}</div>`)].join("");
      // Rendered on every live update: patch in place so the "Sync now"
      // button a user is pressing survives (static/dom.js).
      sdrbox.patch(el, `${devs}
        <table class="small" style="margin-top:8px">
          <tr><td class="muted">Settings</td><td><code>${esc(b.settings)}</code></td></tr>
          <tr><td class="muted">Last check</td><td>${esc(ago(b.last_sync))}${b.pending ? ' <span class="tag">pending</span>' : b.verifying ? ' <span class="tag">checking device list</span>' : ""}</td></tr>
          <tr><td class="muted">Last write</td><td>${b.last_write ? esc(ago(b.last_write)) : h ? "waiting for listeners" : b.last_sync ? "not needed, file up to date" : "never"}</td></tr>
          <tr><td class="muted">${b.restart === "request" ? "Last restart request" : "Last restart"}</td><td>${restart}</td></tr>
          <tr><td class="muted">Restart with</td><td><code>${esc(b.restart || "(none)")}</code></td></tr>
          <tr><td class="muted">Live removal</td><td>${live}</td></tr>
          <tr><td class="muted">Hold for listeners</td><td>${b.hold ? esc((b.hold % 60 ? b.hold + " s" : b.hold / 60 + " min") + " at most") : "off"}</td></tr>
        </table>
        ${held}${gains}
        ${problems ? `<div class="small" style="margin-top:6px">${problems}</div>` : ""}
        <div class="row"><button onclick="sdrbox.post('/api/openwebrx/sync')">Sync now</button>
          <a href="/api/openwebrx/continuity.json" download="sdrbox-openwebrx.json">Download listener report</a>
        </div>`);
    },
  });
})();
