// System page: the operator tools that were on the command line only
// (sdrbox/system.py). Storage, backups, a diagnostics report, the bias tee
// of each radio, alerts and this computer's limits. Read-only except "Back
// up now", "Verify" and "Send test alert" (sdrbox serve --allow-edit);
// restore, tune apply and bias-tee set stay on the command line, shown under
// each panel.
"use strict";
(() => {
  const {esc, api} = sdrbox;
  const main = document.getElementById("panels-main");
  const $ = (id) => document.getElementById(id);
  const size = (n) => n == null ? "–" : n >= 1e12 ? (n / 1e12).toFixed(2) + " TB" : n >= 1e9 ? (n / 1e9).toFixed(1) + " GB"
    : n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : n >= 1e3 ? (n / 1e3).toFixed(0) + " kB" : n + " B";
  const when = (t) => sdrbox.when(t, {none: "–"});
  const ago = (t) => {
    const s = Math.max(0, Date.now() / 1000 - t);
    return s < 90 ? `${Math.round(s)} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 129600 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`;
  };
  const cli = (...cmds) => `<div class="muted small" style="margin-top:8px">On the command line: ${cmds.map((c) => `<code>${esc(c)}</code>`).join(" · ")}</div>`;
  const loading = '<div class="empty">Loading…</div>';
  const pre = 'style="background:var(--bg);border-radius:8px;padding:10px;max-height:360px;overflow:auto;white-space:pre-wrap;word-break:break-word;margin:8px 0 0"';
  async function detail(r) { try { return (await r.json()).detail || r.statusText; } catch { return r.statusText; } }

  // One box per panel; each registers right after it is added (index.html
  // gives it the Hide button and the jump link).
  function panel(id, title, sub, inner, render) {
    const box = document.createElement("div");
    box.id = id;
    box.innerHTML = `<h2>${title} <span class="sub">${sub}</span></h2><div class="card">${inner}</div>`;
    main.appendChild(box);
    sdrbox.panels.push({render});
  }
  // Ask at most every `ms`, never twice at once.
  function every(ms, fn) {
    let last = 0, busy = false;
    const run = async (status) => {
      if (busy) return;
      busy = true; last = Date.now();
      try { await fn(status); } finally { busy = false; }
    };
    run.due = (status) => Date.now() - last > ms ? run(status) : undefined;
    run.soon = () => { last = 0; };
    return run;
  }
  // GET json, or show why not in the panel's error line. null on failure.
  async function load(url, errId) {
    try {
      const r = await api(url);
      if (!r.ok) { $(errId).textContent = await detail(r); return null; }
      $(errId).textContent = "";
      return await r.json();
    } catch (e) { $(errId).textContent = String(e.message || e); return null; }
  }

  // -- Storage -------------------------------------------------------------------
  panel("p-sys-storage", "Storage", "data disk, free space, cleaner, flash wear",
    `<div id="sy-st">${loading}</div><div class="err" id="sy-st-err"></div>${cli("sdrbox storage status", "sdrbox clean --last")}`,
    (s) => storage.due(s));
  const storage = every(30000, async () => {
    const d = await load("/api/system/storage", "sy-st-err");
    if (!d) return;
    const rows = [];
    rows.push(["Data folder", `<code>${esc(d.data_dir)}</code>`]);
    let disk;
    if (d.is_data_disk) disk = `<span class="tag ok">mounted</span> from <code>${esc(d.mounted_from)}</code>, label ${esc(d.label)}`;
    else if (d.mounted_from) disk = `<span class="tag warn">other disk</span> <code>${esc(d.mounted_from)}</code> is mounted there, but it is not an SDR box data disk`;
    else if (d.device) disk = `<span class="tag warn">not mounted</span> <code>${esc(d.device)}</code> (label ${esc(d.label)}) is plugged in: <code>sudo sdrbox storage mount</code>`;
    else if (d.windows) disk = `<span class="tag">not on Windows</span> <span class="muted">The data disk, the cleaner and flash wear are Linux tools.</span>`;
    else if (d.simulate) disk = `<span class="tag">not checked</span> <span class="muted">Simulated radios: the disks are not probed.</span>`;
    else disk = `<span class="tag">none</span> <span class="muted">No disk labelled ${esc(d.label)}: recordings go to the system disk.</span>`;
    rows.push(["Data disk", disk]);
    if (d.usage) {
      const u = d.usage, pct = u.total ? Math.round(u.used / u.total * 100) : 0;
      const low = d.free_goal && u.free < d.free_goal;
      rows.push(["Space", `<div role="meter" aria-label="Disk used" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"
          style="height:10px;border-radius:5px;background:var(--line);overflow:hidden;max-width:420px">
          <div style="height:100%;width:${pct}%;background:var(${low ? "--warn" : "--accent"})"></div></div>
        <div class="small">${size(u.free)} free of ${size(u.total)} (${pct} % used)${d.free_goal ? ` · the cleaner keeps ${size(d.free_goal)} free` : ""}
        ${u.path !== d.data_dir ? `<span class="muted">· measured on <code>${esc(u.path)}</code></span>` : ""}</div>
        ${low ? '<div class="small warn-text">Below the free-space goal.</div>' : ""}`]);
    } else rows.push(["Space", `<span class="err">${esc(d.usage_error || "unknown")}</span>`]);
    // This box's own messages and their limit (sdrbox/logroom.py).
    const m = d.messages, note = m && m.advice ? `<div class="note warn">Message log: ${esc(m.advice)}</div>` : "";
    if (m) {
      const pct = Math.round(m.bytes / m.limit * 100);
      rows.push(["Message log", `<div role="meter" aria-label="Message log" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.min(100, pct)}"
          style="height:10px;border-radius:5px;background:var(--line);overflow:hidden;max-width:420px">
          <div style="height:100%;width:${Math.min(100, pct)}%;background:var(${m.advice ? "--warn" : "--accent"})"></div></div>
        <div class="small">${size(m.bytes)} of ${size(m.limit)} (${pct} %) for ${esc(m.count)} messages of this box${m.first ? `, the oldest from ${esc(when(m.first))}` : ""}
        <span class="muted">· ${m.default ? "default limit" : "limit from the stations file"}</span></div>`]);
    }
    const c = d.clean, w = d.wear;
    if (d.windows) {
      sdrbox.patch($("sy-st"), `<table>${rows.map(([k, v]) => `<tr><th style="width:150px">${k}</th><td>${v}</td></tr>`).join("")}</table>${note}`);
      return;
    }
    rows.push(["Last cleaner run", c ? `${esc(when(c.time))} <span class="muted small">(${esc(ago(c.time))})</span>${c.dry_run ? ' <span class="tag">dry run</span>' : ""}
        <div class="small">${size(c.freed_bytes || 0)} freed, ${esc(c.deleted_count || 0)} files deleted. ${esc((c.notes || []).join("; ") || "Nothing to do.")}</div>
        ${(c.still_low || []).length ? `<div class="small warn-text">Still low after cleaning: ${esc(c.still_low.join(", "))}</div>` : ""}`
      : '<span class="muted">No run yet. sdrbox-clean.timer runs it every hour.</span>']);
    rows.push(["System runs from", `${esc(w.media_name)}${w.flash ? ' <span class="tag warn">flash</span>' : ""} · offload to the data disk ${w.offload ? "on" : "off"}`]);
    sdrbox.patch($("sy-st"), `<table>${rows.map(([k, v]) => `<tr><th style="width:150px">${k}</th><td>${v}</td></tr>`).join("")}</table>${note}
      ${w.hints.map((h) => `<div class="note warn">${esc(h.check)}: ${esc(h.advice)}</div>`).join("")}
      <details style="margin-top:6px"><summary class="small">Flash wear report</summary><pre ${pre}>${esc(w.report)}</pre></details>`);
  });

  // -- Backups -------------------------------------------------------------------
  let bk = null, planFor = "";
  panel("p-sys-backups", "Backups", "stations, settings and the message database",
    `<div class="row" style="margin-top:0;align-items:center;flex-wrap:wrap">
       <button class="primary" id="sy-bk-now">Back up now</button>
       <span class="muted small" id="sy-bk-info" style="flex:1 1 220px"></span></div>
     <div class="small" id="sy-bk-job" style="margin-top:6px"></div>
     <div style="overflow:auto;margin-top:6px"><table id="sy-bk-list"><tr><td class="empty">Loading…</td></tr></table></div>
     <div id="sy-bk-plan"></div>
     <div class="err" id="sy-bk-err"></div><div id="sy-bk-cli"></div>`,
    (s) => backups.due(s));
  const backups = every(15000, async () => {
    const d = await load("/api/system/backups", "sy-bk-err");
    if (!d) return;
    bk = d;
    const j = d.job || {};
    $("sy-bk-now").disabled = !d.editable || !!j.running || !!d.unsupported;
    $("sy-bk-now").hidden = $("sy-bk-info").hidden = !d.commands.backup;  // on Windows
    $("sy-bk-now").title = d.editable ? "Write an archive into " + d.dir : "Needs sdrbox serve --allow-edit";
    $("sy-bk-info").innerHTML = `Folder <code>${esc(d.dir)}</code>${d.editable ? "" : " · buttons need <code>sdrbox serve --allow-edit</code>"}${d.simulate ? " · simulation: only its stations file and message database" : ""}`;
    if (d.private) $("sy-bk-info").append(" · Private service · Back up now replaces the last dashboard snapshot. Restore previews show only file counts.");
    if (d.setup) $("sy-bk-info").append(" · To enable private backups on the host, run " + d.setup);
    if (d.truncated) $("sy-bk-info").append(" · Partial list. The folder scan reached its limit.");
    let job = "";
    if (j.running) job = `<span class="muted">${j.kind === "verify" ? "Checking " + esc(j.name) : "Writing a backup"}… ${esc(Math.round(Date.now() / 1000 - j.started))} s</span>`;
    else if (j.kind && j.ok === false) job = `<span class="err">${j.kind === "verify" ? "Check" : "Backup"} failed: ${esc(j.error)}</span>`;
    else if (j.kind === "backup") {
      const r = j.result;
      if (r.included != null) job = `<span class="ok-text">Wrote ${esc(r.name)}</span> · ${esc(r.included)} groups included · ${esc(r.omitted)} missing or skipped`;
      else job = `<span class="ok-text">Wrote ${esc(r.name)}</span>: ${esc(r.items.join(", ") || "nothing")}` +
        (r.missing.length ? `<span class="muted"> · not present: ${esc(r.missing.join(", "))}</span>` : "");
    } else if (j.kind === "verify") {
      const r = j.result;
      job = r.whole ? `<span class="ok-text">${esc(r.name)} is whole</span> (checksums and database match)`
        : !r.problems ? '<span class="err">Archive verification failed. Run the verification command on the host for details.</span>'
        : `<span class="err">${esc(r.name)}: ${esc(r.problems.length)} problems</span><pre ${pre}>${esc(r.problems.join("\n"))}</pre>`;
    }
    sdrbox.patch($("sy-bk-job"), job);
    sdrbox.patch($("sy-bk-list"), d.archives.length
      ? `<tr><th>Archive</th><th>Written</th><th>Size</th><th></th></tr>` + d.archives.map((a) => `<tr>
          <td style="word-break:break-all"><code>${esc(a.name)}</code></td><td class="small">${esc(when(a.mtime))}<br><span class="muted">${esc(ago(a.mtime))}</span></td>
          <td>${size(a.size)}</td>
          <td><span style="display:flex;flex-wrap:wrap;gap:4px"><button class="small" data-verify="${esc(a.name)}" ${d.editable && !d.unsupported && !j.running ? "" : "disabled"}>Verify</button>
            <button class="small" data-plan="${esc(a.name)}" ${d.unsupported ? "disabled" : ""} title="${d.private ? "Count the files a restore would write" : "Preview restored files"}">What restore would write</button></span></td></tr>`).join("")
        + (d.more ? `<tr><td colspan="4" class="muted small">${esc(d.more)} older archives not listed.</td></tr>` : "")
      : `<tr><td class="empty">${esc(d.problem || "No backups in this folder yet.")}${d.commands.backup ? " The optional weekly timer runs on Sundays." : ""}</td></tr>`);
    const name = planFor || "ARCHIVE";
    const c = d.commands;
    sdrbox.patch($("sy-bk-cli"), !c.backup ? "" : cli(c.backup, c.verify.replace("ARCHIVE", name), c.dry_run.replace("ARCHIVE", name), c.restore.replace("ARCHIVE", name)) +
      '<div class="muted small">Restoring stays on the command line: it overwrites settings (the old files are kept as <code>.before-restore</code>).</div>');
    if (j.running) setTimeout(() => backups(), 1500);
  });
  $("sy-bk-now").onclick = async () => {
    $("sy-bk-err").textContent = "";
    $("sy-bk-plan").textContent = "";
    planFor = "";
    try {
      const r = await api("/api/system/backups", {method: "POST"});
      if (!r.ok) $("sy-bk-err").textContent = await detail(r);
    } catch (e) { return; }
    backups();
  };
  $("sy-bk-list").addEventListener("click", async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    $("sy-bk-err").textContent = "";
    if (b.dataset.verify) {
      try {
        const r = await api("/api/system/backups/verify", {method: "POST", json: {name: b.dataset.verify}});
        if (!r.ok) $("sy-bk-err").textContent = await detail(r);
      } catch (err) { return; }
      return backups();
    }
    if (b.dataset.plan) {
      planFor = b.dataset.plan;
      const done = sdrbox.running(b, "Reading");
      $("sy-bk-plan").innerHTML = '<div class="empty">Reading the archive…</div>';
      try {
        const r = await api(`/api/system/backups/plan?name=${encodeURIComponent(planFor)}`);
        if (!r.ok) { $("sy-bk-plan").innerHTML = ""; $("sy-bk-err").textContent = await detail(r); return; }
        const p = await r.json();
        $("sy-bk-plan").innerHTML = `<h3>A restore of ${esc(p.name)} would write ${esc(p.count)} files <span class="sub">nothing was written</span></h3>
          ${p.files ? `<pre ${pre}>${esc(p.files.join("\n") || "(no files)")}${p.count > p.files.length ? `\n… and ${p.count - p.files.length} more` : ""}</pre>` : "See the dry run on the host for file names."}`;
      } catch (err) { $("sy-bk-plan").innerHTML = ""; } finally { done(); }
      if (bk) { backups.soon(); backups(); }
    }
  });

  // -- Diagnostics report --------------------------------------------------------
  let report = "";
  panel("p-sys-report", "Diagnostics report", "everything needed to debug the box, secrets redacted",
    `<div class="row" style="margin-top:0;align-items:center;flex-wrap:wrap">
       <button class="primary" id="sy-dr-go">Generate report</button>
       <button id="sy-dr-copy" hidden>Copy</button><button id="sy-dr-save" hidden>Download</button>
       <span class="muted small" id="sy-dr-info" style="flex:1 1 220px"></span></div>
     <div class="row" style="flex-wrap:wrap">
       <a id="sy-hw-save" href="/api/system/qualification.json" download="sdrbox-hardware.json">Download hardware JSON</a>
       <span class="muted small">Uses existing readings. No new probes. Review before sharing.</span>
     </div>
     <div id="sy-dr-out"><div class="empty">Read-only: versions, USB, what each radio's tool sees, recent logs and the stations file check. It can take a minute.</div></div>
     <div class="err" id="sy-dr-err"></div><div id="sy-dr-cli"></div>`,
    (s) => reports.due(s));
  const reports = every(3600000, async () => {
    const d = await load("/api/system/report", "sy-dr-err");
    if (!d) return;
    $("sy-dr-go").disabled = !!d.running;
    sdrbox.patch($("sy-dr-cli"), cli(d.command));
    if (d.running) {
      $("sy-dr-info").textContent = `Writing the report… ${Math.round(Date.now() / 1000 - d.started)} s`;
      setTimeout(() => reports(), 1500);
      return;
    }
    $("sy-dr-info").textContent = d.finished ? `Written ${when(d.finished)}${d.simulate ? " (simulated radios: radio, USB and log probes left out)" : ""}.` : "";
    if (d.ok === false) $("sy-dr-err").textContent = "The report failed: " + d.error;
    if (d.ok && d.result !== report) {
      report = d.result;
      $("sy-dr-out").innerHTML = `<pre id="sy-dr-text" ${pre}>${esc(report)}</pre>`;
    }
    $("sy-dr-copy").hidden = $("sy-dr-save").hidden = !report;
  });
  $("sy-dr-go").onclick = async () => {
    $("sy-dr-err").textContent = "";
    try {
      const r = await api("/api/system/report", {method: "POST"});
      if (!r.ok) { $("sy-dr-err").textContent = await detail(r); return; }
    } catch (e) { return; }
    reports();
  };
  $("sy-dr-copy").onclick = async () => {
    try { await navigator.clipboard.writeText(report); $("sy-dr-info").textContent = "Copied."; }
    catch (e) {
      // No clipboard (plain HTTP on the LAN): select the text for Ctrl+C.
      const range = document.createRange(); range.selectNodeContents($("sy-dr-text"));
      const sel = getSelection(); sel.removeAllRanges(); sel.addRange(range);
      $("sy-dr-info").textContent = "Selected: press Ctrl+C to copy.";
    }
  };
  $("sy-dr-save").onclick = () => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([report], {type: "text/markdown"}));
    a.download = `sdrbox-doctor-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "")}.md`;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };

  // -- Bias tee ------------------------------------------------------------------
  panel("p-sys-bias", "Bias tee", "DC power on each radio's antenna port",
    `<div style="overflow:auto"><table id="sy-bt">${`<tr><td class="empty">Loading…</td></tr>`}</table></div>
     <div class="muted small" style="margin-top:6px">These are settings from the stations file. The driver can echo a request without measuring voltage. Power may persist after a job ends. Check the antenna port before rewiring. Never enable DC on a shorted antenna.</div>
     <div class="err" id="sy-bt-err"></div><div id="sy-bt-cli"></div>`,
    (s) => bias.due(s));
  const CAN = {yes: ["ok", "yes"], some: ["warn", "some models"], no: ["", "none"], unknown: ["", "unknown"]};
  const bias = every(30000, async () => {
    const d = await load("/api/system/biastee", "sy-bt-err");
    if (!d) return;
    sdrbox.patch($("sy-bt-cli"), cli(...d.commands));
    sdrbox.patch($("sy-bt"), d.radios.length
      ? "<tr><th>Radio</th><th>Has one</th><th>Radio default</th><th>Stations requesting DC</th></tr>" + d.radios.map((r) => {
        const [cls, can] = CAN[r.support.can] || CAN.unknown;
        const on = r.stations.filter((s) => s.on);
        const notes = [...r.warnings.map((w) => `<div class="warn-text">${esc(w)}</div>`),
          ...(r.support.note ? [`<div class="muted">${esc(r.support.note)}</div>`] : []),
          ...r.notes.map((n) => `<div class="muted">${esc(n)}</div>`)].join("");
        // The notes go on a row of their own, under the radio: readable on a phone.
        const join = notes ? ' style="border-bottom:0"' : "";
        return `<tr><td${join}><b>${esc(r.radio)}</b> <span class="tag">${esc(r.driver)}</span>${r.present ? "" : ' <span class="tag warn">not plugged in</span>'}</td>
          <td${join}><span class="tag ${cls}">${esc(can)}</span>${r.support.volts ? `<div class="small muted">${esc(r.support.volts)}, ${esc(r.support.current)}</div>` : ""}</td>
          <td${join}>${r.setting ? '<span class="tag warn">ON</span>' : '<span class="tag">off</span>'}<div class="small muted">${esc(r.why)}</div></td>
          <td class="small"${join}>${on.length ? on.map((s) => `${esc(s.name)} <span class="muted">(${esc(s.why)})</span>`).join("<br>") : '<span class="muted">none</span>'}</td></tr>`
          + (notes ? `<tr><td colspan="4" class="small" style="padding-top:0">${notes}</td></tr>` : "");
      }).join("")
      : '<tr><td class="empty">No radios in the stations file.</td></tr>');
  });

  // -- Alerts ----------------------------------------------------------------------
  let alertConf = null;
  panel("p-sys-alerts", "Alerts", "who is told when a station dies or the disk fills",
    `<div id="sy-al">${loading}</div>
     <div class="row" style="align-items:center;flex-wrap:wrap"><button id="sy-al-test" hidden>Send test alert</button><span class="small" id="sy-al-res"></span></div>
     <div class="err" id="sy-al-err"></div>${cli("sdrbox alerts test")}`,
    async (s) => { await alertsConf.due(s); drawAlerts(s); });
  const alertsConf = every(60000, async () => { alertConf = await load("/api/system/alerts", "sy-al-err"); });
  function drawAlerts(status) {
    const c = alertConf;
    if (!c) return;
    const live = status && status.alerts;
    let html;
    if (c.error) html = `<div class="err">The alerts: section is wrong: ${esc(c.error)}</div>`;
    else if (!c.configured) html = `<div class="empty">No alerts: section in the stations file. Add ntfy, a webhook or e-mail to be told about health problems (docs/maintenance.md).</div>`;
    else {
      html = `<table><tr><th style="width:150px">Targets</th><td>${c.targets.map((t) => `<span class="tag">${esc(t)}</span>`).join(" ") || "none"}</td></tr>
        <tr><th>Sent from</th><td>${esc(c.level)} <span class="muted small">(health results at this level or worse) · reminder every ${esc(c.repeat_hours)} h${c.ignore.length ? ` · never for ${esc(c.ignore.join(", "))}` : ""}</span></td></tr>
        <tr><th>Sign of life</th><td>${c.heartbeat ? "after every health check, to the address of <code>heartbeat:</code>" : '<span class="muted">none: nobody hears when this box goes silent (docs/maintenance.md)</span>'}</td></tr></table>`;
      if (!live) html += `<div class="muted small" style="margin-top:6px">${c.simulate ? "Alerts are off with simulated radios." : "Alerts are not running on this server."}</div>`;
      else {
        html += `<h3>Open problems <span class="sub">${esc(live.open.length)}</span></h3>` + (live.open.length
          ? `<table>${live.open.map((o) => `<tr><td>${esc(o.device)}</td><td>${esc(o.check)}</td><td><span class="tag ${o.status === "FAIL" ? "fail" : "warn"}">${esc(o.status)}</span></td><td class="small">since ${esc(when(o.since))}</td></tr>`).join("")}</table>`
          : '<div class="empty">None.</div>');
        const l = live.last || {};
        html += `<h3>Last sent</h3>` + (l.time
          ? `<div class="small">${esc(when(l.time))}: ${esc(l.title)}</div><div class="small">${Object.entries(l.results || {}).map(([t, v]) => `${esc(t)} ${v === "ok" ? '<span class="ok-text">ok</span>' : `<span class="err">${esc(v)}</span>`}`).join(" · ")}</div>`
          : '<div class="empty">Nothing sent since sdrbox started.</div>');
      }
    }
    sdrbox.patch($("sy-al"), html);
    const t = $("sy-al-test");
    t.hidden = !c.configured;
    t.disabled = !c.can_test;
    t.title = c.can_test ? "Send a test message to every target" : c.simulate ? "The demo sends no alerts" : "Needs sdrbox serve --allow-edit";
  }
  $("sy-al-test").onclick = async () => {
    const done = sdrbox.running($("sy-al-test"), "Sending");
    $("sy-al-err").textContent = ""; $("sy-al-res").textContent = "";
    try {
      const r = await api("/api/system/alerts/test", {method: "POST"});
      if (!r.ok) { $("sy-al-err").textContent = await detail(r); return; }
      const res = await r.json();
      $("sy-al-res").innerHTML = Object.entries(res.results).map(([k, v]) => `${esc(k)}: ${v === "ok" ? '<span class="ok-text">ok</span>' : `<span class="err">${esc(v)}</span>`}`).join(" · ");
    } catch (e) { /* login form shown */ } finally { done(); }
  };

  // -- Host ------------------------------------------------------------------------
  panel("p-sys-host", "Host", "system limits, board, power and GPU",
    `<div id="sy-ho">${loading}</div><div class="err" id="sy-ho-err"></div><div id="sy-ho-cli"></div>
     <p class="small">A spare screen? The <a href="/kiosk?mode=wall">wall view</a> shows the map, the radios and the newest decodes on it, with nothing to press.</p>`,
    (s) => host.due(s));
  const STATE = {ok: ["ok", "OK"], off: ["warn", "off"], "n/a": ["", "n/a"]};
  const KIND = [["default", "On by default (checked)"], ["proposed", "Proposed: safe, but a choice"], ["manual", "Manual: needs a kernel option or a reboot"]];
  const host = every(60000, async () => {
    const d = await load("/api/system/host", "sy-ho-err");
    if (!d) return;
    const b = d.board, c = d.commands;
    const rates = Object.entries(b.max_rate).map(([k, v]) => `${esc(k)} ${esc(v)}`).join(", ");
    let html = `<div><b>Board:</b> ${esc(b.model)} <span class="tag">${esc(b.key)}</span> ${b.edge ? "edge-node profile" : "full profile"}${rates ? ` <span class="muted small">· reliable rates: ${rates}</span>` : ""}</div>`;
    if (b.advice) html += `<div class="muted small">${esc(b.advice)}</div>`;
    for (const f of b.findings) html += `<div class="small"><span class="tag ${f.status === "PASS" ? "ok" : f.status === "WARN" ? "warn" : "fail"}">${esc(f.status)}</span> ${esc(f.station)}: ${esc(f.detail)}</div>`;
    for (const u of d.updates) html += `<div class="note warn">${esc(u.program)} ${esc(u.installed)} is older than the ${esc(u.pinned)} this release is made for. Build it with <code>${esc(u.command)}</code>; stations use it from their next start.</div>`;
    if (d.throttled) html += `<div class="note warn">Power: ${esc(d.throttled)}. Use the official supply and a powered USB hub.</div>`;
    else if (d.throttled === "") html += '<div class="small ok-text">Power: no under-voltage or throttling since boot.</div>';
    if (d.gpus.length) {
      html += `<h3>NVIDIA GPU</h3><table><tr><th>GPU</th><th>Temperature</th><th>Busy</th><th>Memory</th><th>Power</th></tr>${d.gpus.map((g) => `<tr>
        <td>${esc(g.name)} <span class="muted small">driver ${esc(g.driver_version)}</span></td><td>${g["temperature.gpu"] ?? "–"} °C</td>
        <td>${g["utilization.gpu"] ?? "–"} %</td><td>${g["memory.used"] ?? "–"} / ${g["memory.total"] ?? "–"} MiB</td>
        <td>${g["power.draw"] ?? "–"} W${g["power.limit"] != null ? ` of ${g["power.limit"]} W` : ""}</td></tr>`).join("")}</table>`;
    } else if (d.simulate) html += '<div class="muted small">GPU and Raspberry Pi power: not probed with simulated radios.</div>';
    for (const [kind, head] of KIND) {
      const rows = d.tune.filter((r) => r.kind === kind);
      if (!rows.length) continue;
      html += `<h3>${esc(head)} <span class="sub">${rows.filter((r) => r.state === "ok").length} of ${rows.length} OK</span></h3><div style="overflow:auto"><table>` + rows.map((r) => {
        const [cls, label] = STATE[r.state] || ["", r.state];
        const fix = r.state !== "off" ? "" : kind === "proposed" ? `<div class="small">Turn on: <code>${esc(c.apply.replace("ID", r.id))}</code></div>`
          : r.how ? `<div class="small">How: <code>${esc(r.how)}</code></div>` : "";
        return `<tr><td style="width:60px"><span class="tag ${cls}">${esc(label)}</span></td>
          <td><b>${esc(r.title)}</b> <span class="muted small">${esc(r.id)}</span><div class="small">${esc(r.current)}</div>
            ${r.state === "off" ? `<div class="small muted">Want ${esc(r.want)}: ${esc(r.why)}</div>${fix}` : ""}</td></tr>`;
      }).join("") + "</table></div>";
    }
    sdrbox.patch($("sy-ho"), html);
    sdrbox.patch($("sy-ho-cli"), cli(...Object.values(c)));
  });
})();
