// Fleet page: this box and every box paired with it (sdrbox/fleet.py).
// Each other box answers with a small report; this page shows it as text and
// never loads anything from that box. Start and Stop go through this box, and
// only to boxes that allow it (`sudo sdrbox fleet share --control` there).
"use strict";
(() => {
  const {esc, api} = sdrbox;
  const $ = (id) => document.getElementById(id);
  const BUSY = ["running", "held", "starting", "restarting", "stopping"];
  const DOT = {running: "ok", held: "ok", finished: "ok", restarting: "warn", starting: "warn", stopping: "warn", failed: "fail"};
  const KIND = {adsb: "ADS-B", ais: "AIS", aprs: "APRS", pager: "Pager", ism: "ISM", acars: "ACARS"};
  // What a box's state is called here, and its dot.
  const STATES = {
    up: ["ok", "up"], new: ["", "asking…"], late: ["warn", "late"], down: ["fail", "down"],
    refused: ["fail", "key refused"], certificate: ["fail", "another machine"], old: ["warn", "needs an update"],
    error: ["fail", "unexpected answer"], setup: ["fail", "pairing incomplete"], unpaired: ["", "not paired"], limit: ["warn", "not watched"],
    records: ["ok", "TDOA recordings only"],
  };
  let data = null, last = 0, asking = false, acting = "";

  const size = (n) => n >= 1e12 ? (n / 1e12).toFixed(1) + " TB" : n >= 1e9 ? Math.round(n / 1e9) + " GB" : Math.round(n / 1e6) + " MB";
  const span = (s) => s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : s < 172800 ? `${Math.round(s / 3600)} h` : `${Math.round(s / 86400)} days`;
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many || one + "s"}`;
  const sudo = (box) => box.report?.windows ? "" : "sudo ";
  const busyOf = (box) => (box.report?.stations || []).filter((s) => ["running", "held"].includes(s.state)).length;

  // One box per panel, registered right after it is added (index.html).
  function panel(side, id, title, sub, inner, draw) {
    const box = document.createElement("div");
    box.id = id;
    box.innerHTML = `<h2>${title} <span class="sub">${sub}</span></h2>${inner}`;
    $(side ? "panels-side" : "panels-main").appendChild(box);
    sdrbox.panels.push({render: async (status) => { await refresh(status); draw(); }});
  }

  // Every panel here draws the same answer: ask when a box has news, at most
  // every 3 s, and every 6 s for this box's own row.
  let revision = -1;
  async function refresh(status, force) {
    const news = status && status.fleet && status.fleet.revision !== revision;
    if (asking || (!force && Date.now() - last < (news ? 3000 : 6000))) return;
    asking = true; last = Date.now();
    if (status && status.fleet) revision = status.fleet.revision;
    try {
      const r = await api("/api/fleet");
      if (r.ok) data = await r.json();
      $("fl-err").textContent = r.ok ? "" : `Cannot read the fleet: HTTP ${r.status}`;
    } catch (e) { $("fl-err").textContent = String(e.message || e); } finally { asking = false; }
  }

  // -- Boxes ---------------------------------------------------------------------
  function facts(r) {
    const s = r.system, out = [];
    const add = (text, bad, title) => out.push(`<span${bad ? ' class="warn-text"' : ""} title="${title}">${text}</span>`);
    if (s.temp_c != null) add(`${Math.round(s.temp_c)} °C`, s.temp_c >= 80, "Processor temperature: a Pi slows down from 80 °C");
    if (s.load != null) add(`load ${s.load.toFixed(1)}${s.cpus ? " of " + s.cpus : ""}`, s.cpus && s.load > s.cpus * 1.5, "Work waiting for the processor, and its cores");
    if (s.memory.total) {
      const used = 1 - (s.memory.available ?? 0) / s.memory.total;
      add(`memory ${Math.round(used * 100)} %`, used > 0.92, "Memory in use");
    }
    if (s.disk.total) add(`${size(s.disk.free ?? 0)} free`, (s.disk.free ?? 0) < s.disk.total * 0.05, "Free space on the data disk");
    if (s.uptime_s != null) add(`on for ${span(s.uptime_s)}`, false, "Since this machine started");
    return out.join(" · ");
  }

  function radioTag(r) {
    const cls = !r.present ? "fail" : r.trouble ? "warn" : r.active || r.in_use ? "ok" : "";
    const title = !r.present ? r.problem || "not plugged in" : r.trouble ? r.trouble : r.active ? "used by " + r.active : r.in_use ? "in use" : "idle";
    return `<span class="tag ${cls}" title="${esc(title)}">${esc(r.name)}${r.silent ? " does not answer" : r.present ? "" : " missing"}</span>`;
  }

  // Its message log, copied into this box's own (sdrbox/fleetlog.py).
  function logLine(b) {
    const m = b.messages, parts = [];
    if (!m || (!m.keep && !m.count)) return "";
    if (m.count) parts.push(`${plural(m.count, "message")} kept here${m.keep ? "" : ", no new ones"}`);
    if (m.keep && b.state === "up") {
      if (m.state === "behind") parts.push(`catching up, ${m.behind} to come`);
      else if (m.state === "on") parts.push("up to date");
      else if (!m.message) parts.push("asking for its messages…");
    }
    if (m.left_out) parts.push(`${m.left_out} left out (wrong time or not readable)`);
    const bad = m.keep && m.message && b.state === "up";
    if (!parts.length && !bad) return "";
    return `<div class="small fl-log">${esc(parts.join(" · "))}${bad ? `${parts.length ? "<br>" : ""}<span class="warn-text">Messages: ${esc(m.message)}</span>` : ""}</div>`;
  }

  function logButton(b) {
    const m = b.messages, may = b.report?.messages;
    if (!m || (!b.report && !m.keep)) return "";
    if (!m.keep && may !== true) {
      return may === false ? `<span class="tag" title="Allow it there: ${sudo(b)}sdrbox fleet share --messages">message log not shared</span>`
        : '<span class="tag" title="Its sdrbox is too old for this: update it there">cannot hand out its message log</span>';
    }
    const key = JSON.stringify([b.name, m.keep ? "stop" : "keep"]);
    const why = data.fixed ? `${data.fixed}. In the stations file: messages: true in its line of remotes:` : m.keep ? "What is kept here stays until it is too old" : "Copy its message log into this box's own, from now on and up to a week back";
    return `<button class="small" data-keep="${esc(key)}" title="${esc(why)}" ${data.fixed || acting ? "disabled" : ""}>${m.keep ? "Stop keeping its messages" : "Keep its messages"}${acting === key ? "…" : ""}</button>`;
  }

  function card(b) {
    const [dot, word] = STATES[b.state] || ["", b.state];
    const r = b.report, old = r && !b.here && b.state !== "up";
    const lines = [], mine = data.boxes[0].report?.version || "";
    if (b.message) lines.push(`<div class="small"><span class="${dot === "fail" ? "err" : "muted"}">${esc(b.message)}</span></div>`);
    if (b.state === "unpaired") lines.push('<div class="small muted">This box may use its radios. Pair it to see it here: "Add a box" below.</div>');
    if (old) lines.push(`<div class="small muted">Last answer ${esc(span(Math.max(0, data.now - b.seen)))} ago. What it said then:</div>`);
    else if (!r && !["unpaired", "new", "records"].includes(b.state)) lines.push('<div class="small muted">Never answered since this box started.</div>');
    if (r) {
      lines.push(`<div class="small muted">${esc([r.board.model, "sdrbox " + r.version].filter(Boolean).join(" · "))}</div>`);
      if (b.newest) lines.push(`<div class="small warn-text">sdrbox ${esc(b.newest)} is out: update it${b.here ? "" : " there"}.</div>`);
      else if (b.version) lines.push(`<div class="small ${b.version === "older" ? "warn-text" : "muted"}">${b.version === "older" ? `Older than this box (${esc(mine)}): update it there.` : `Newer than this box (${esc(mine)}).`}</div>`);
      lines.push(`<div class="job">${busyOf(b)} of ${plural(r.stations.length, "station")} running<br><span class="small muted">${plural(r.hour, "decode")} in the last hour</span></div>`);
      if (r.radios.length) lines.push(`<div class="fv-chips">${r.radios.map(radioTag).join("")}</div>`);
      else lines.push('<div class="small muted">No radios set up.</div>');
      lines.push(`<div class="small fl-facts">${facts(r)}</div>`);
      const bad = r.health.problems, more = r.health.WARN + r.health.FAIL - 3;
      for (const p of bad.slice(0, 3)) {
        lines.push(`<div class="small fl-bad"><span class="dot ${p.status === "FAIL" ? "fail" : "warn"}"></span>${esc(p.device)} ${esc(p.check)}: ${esc(p.detail)}</div>`);
      }
      if (more > 0) lines.push(`<div class="small muted">and ${plural(more, "more finding")} in its health check</div>`);
      if (!bad.length) lines.push(`<div class="small"><span class="dot ok"></span>${plural(r.health.PASS, "health check")} passed</div>`);
    }
    if (b.offset_s != null && Math.abs(b.offset_s) > data.clock_limit) {
      lines.push(`<div class="small warn-text">Its clock is ${Math.abs(b.offset_s).toFixed(1)} s ${b.offset_s > 0 ? "ahead of" : "behind"} this box's.</div>`);
    }
    if (b.calls) lines.push('<div class="small muted">It calls this box, so it can be looked at only.</div>');
    if (b.moved) lines.push(`<div class="small muted">Found at ${esc(b.moved)}. The stations file has another address.</div>`);
    if (!b.here) lines.push(logLine(b));
    if (b.encrypted === false) lines.push('<div class="small warn-text">Not encrypted: only inside a VPN tunnel.</div>');
    const foot = [];
    if (b.here) foot.push('<a href="/">Overview</a>');
    else if (b.calls) foot.push(`<span class="muted" title="Where its last call came from">from ${esc(b.url)}</span>`);
    else {
      foot.push(`<a href="${esc(b.url)}" target="_blank" rel="noopener noreferrer" title="Its own dashboard, with its own login">Open ↗</a>`);
      if (r) foot.push(r.control ? '<span class="tag" title="This box may start and stop its stations">may start and stop</span>'
        : `<span class="tag" title="Allow more there: ${sudo(b)}sdrbox fleet share --control">look only</span>`);
      if (r && r.record) foot.push('<span class="tag" title="This box may have it record for a direction-finding run">records for TDOA</span>');
      if (b.lends) foot.push('<span class="tag" title="This box may use its radios over the network (SoapyRemote)">lends its radios</span>');
      foot.push(logButton(b));
      if (b.state === "up" && b.rtt_ms != null) foot.push(`<span class="muted" title="Time for one question and its answer">${esc(b.rtt_ms)} ms</span>`);
    }
    return `<div class="card fl-box" data-box="${esc(b.name)}"${old ? " data-old" : ""}>
      <div class="dev-head"><span class="dot ${dot}"></span><b>${esc(b.name)}</b>${b.here ? '<span class="tag">this box</span>' : ""}
        <span class="small fl-state">${esc(word)}</span></div>
      ${lines.join("")}<div class="small fl-foot">${foot.join(" ")}</div></div>`;
  }

  panel(false, "p-fleet-boxes", "Boxes", "this one and every box paired with it",
    '<div class="small muted" id="fl-sum" role="status">Loading…</div><div class="devices" id="fl-boxes"></div><div class="err" id="fl-err" role="alert"></div><div class="err" id="fl-keep-err" role="alert"></div>',
    drawBoxes);

  function drawBoxes() {
    if (!data) return;
    const boxes = data.boxes, others = boxes.length - 1;
    const live = boxes.filter((b) => b.state === "up");
    const sum = (fn) => live.reduce((n, b) => n + fn(b), 0);
    $("fl-sum").textContent = others === 0
      ? 'Only this box so far. "Add a box" below shows how to pair another one.'
      : `${live.length} of ${boxes.length} boxes up · ${sum(busyOf)} stations running · ${plural(sum((b) => b.report.hour), "decode")} in the last hour`;
    sdrbox.patch($("fl-boxes"), boxes.map(card).join(""));
  }

  $("fl-boxes").addEventListener("click", async (e) => {
    const button = e.target.closest("button[data-keep]");
    if (!button || acting) return;
    acting = button.dataset.keep;
    const [box, choice] = JSON.parse(acting);
    $("fl-keep-err").textContent = "";
    drawBoxes();
    try {
      const r = await api(`/api/fleet/boxes/${encodeURIComponent(box)}/messages/${choice}`, {method: "POST"});
      if (!r.ok) {
        const why = await r.json().then((j) => j.detail, () => "");
        $("fl-keep-err").textContent = `${box}: ${why || "HTTP " + r.status}`;
      }
      await refresh(null, true);
    } catch (err) { $("fl-keep-err").textContent = String(err.message || err); } finally { acting = ""; drawBoxes(); }
  });

  // -- Stations --------------------------------------------------------------------
  panel(false, "p-fleet-stations", "Stations on all boxes", "what runs where",
    `<div class="card"><div class="row fl-filter"><select id="fl-pick" aria-label="Box"></select>
       <label class="small"><input type="checkbox" id="fl-all"> Also the stopped ones</label></div>
     <table id="fl-stations" class="stations"></table><div class="small muted" id="fl-hidden"></div><div class="small" id="fl-act-note" role="status"></div><div class="err" id="fl-act-err" role="alert"></div></div>`,
    drawStations);

  function drawStations() {
    if (!data) return;
    const pick = $("fl-pick").value || "";
    sdrbox.patch($("fl-pick"), `<option value="" ${pick ? "" : "selected"}>All boxes</option>` + data.boxes.filter((b) => b.report)
      .map((b) => {
        const v = (b.here ? "here:" : "box:") + b.name;
        return `<option value="${esc(v)}" ${v === pick ? "selected" : ""}>${esc(b.name)}</option>`;
      }).join(""));
    const rows = [];
    let hidden = 0;
    for (const b of data.boxes) {
      if (pick && pick !== (b.here ? "here:" : "box:") + b.name) continue;
      for (const s of b.report?.stations || []) {
        if (!$("fl-all").checked && s.state === "stopped") { hidden++; continue; }
        rows.push(row(b, s));
      }
    }
    sdrbox.patch($("fl-stations"), rows.length
      ? '<tr><th>Box</th><th>Station</th><th>Job</th><th>State</th><th>Last hour</th><th><span class="visually-hidden">Actions</span></th></tr>' + rows.join("")
      : `<tr><td class="empty">No station ${$("fl-all").checked ? "set up" : "running"}.</td></tr>`);
    $("fl-hidden").textContent = hidden ? `${plural(hidden, "stopped station")} not shown.` : "";
  }

  function row(b, s) {
    const up = b.state === "up", verb = BUSY.includes(s.state) ? "stop" : "start";
    const may = b.report.control;
    const key = JSON.stringify([b.here, b.name, s.name, verb]);
    const why = !up ? "The box does not answer" : b.calls ? "It calls this box, so nothing can be sent there" : !may ? `This box may only look. Allow it there: ${sudo(b)}sdrbox fleet share --control` : "";
    const wait = acting === key ? "…" : "";
    return `<tr class="${up ? "" : "muted"}"><td class="fl-on">${esc(b.name)}</td>
      <td class="st-name"><b>${esc(s.name)}</b><br><span class="small muted">${esc(s.device)}</span></td>
      <td class="st-job">${esc(s.what)}${s.error ? `<br><span class="small err">${esc(s.error)}</span>` : ""}</td>
      <td class="st-state" title="${up ? sdrboxStateHint(s.state) : ""}"><span class="dot ${up ? DOT[s.state] || "" : ""}"></span>${esc((up ? "" : "was ") + sdrboxState(s.state))}${s.restarts ? `<br><span class="small muted">${plural(s.restarts, "restart")}</span>` : ""}</td>
      <td class="fl-hour">${s.hour ? plural(s.hour, "decode") : "–"}</td>
      <td class="st-act"><button class="small" data-act="${esc(key)}" title="${esc(why)}" ${why || acting ? "disabled" : ""}>${verb === "stop" ? "Stop" : "Start"}${wait}</button></td></tr>`;
  }

  $("fl-stations").addEventListener("click", async (e) => {
    const button = e.target.closest("button[data-act]");
    if (!button || acting) return;
    acting = button.dataset.act;
    const [here, box, station, verb] = JSON.parse(acting);
    const path = `stations/${encodeURIComponent(station)}/${verb}`;
    $("fl-act-err").textContent = $("fl-act-note").textContent = "";
    drawStations();
    // One radio, one job: a start ends what else runs there, and nothing starts that again.
    const all = () => data.boxes.find((b) => b.here === here && b.name === box)?.report?.stations || [];
    const radio = all().find((s) => s.name === station)?.device;
    const others = verb === "start" ? all().filter((s) => s.device === radio && s.name !== station && BUSY.includes(s.state)).map((s) => s.name) : [];
    try {
      const r = await api(here ? "/api/" + path : `/api/fleet/boxes/${encodeURIComponent(box)}/${path}`, {method: "POST"});
      if (!r.ok) {
        const why = await r.json().then((j) => j.detail, () => "");
        $("fl-act-err").textContent = `${box}, ${station}: ${why || "HTTP " + r.status}`;
      }
      await refresh(null, true);
      const ended = others.filter((name) => all().some((s) => s.name === name && !BUSY.includes(s.state)) || !all().some((s) => s.name === name));
      if (r.ok && ended.length) $("fl-act-note").textContent = `${box}: ${ended.join(", ")} ended, because ${station} needs ${radio}. Start ${ended.length > 1 ? "them" : "it"} again when ${station} is done.`;
    } catch (err) { $("fl-act-err").textContent = String(err.message || err); } finally { acting = ""; drawStations(); }
  });
  for (const id of ["fl-pick", "fl-all"]) $(id).addEventListener("change", drawStations);

  // -- Planned on all boxes --------------------------------------------------------
  // The runs of the next day on every radio of the fleet, on one scale. Who wins on a radio
  // is that box's own business (its Overview, "Who gets which radio").
  const AHEAD = 24 * 3600;
  panel(false, "p-fleet-plan", "Planned on all boxes", "the next 24 hours",
    `<div class="card"><div id="fl-plan"></div>
       <details class="small" id="fl-plan-more"><summary>As a list</summary><div style="max-height:320px;overflow:auto"><table id="fl-plan-table"></table></div></details>
       <div class="small muted" id="fl-plan-note"></div></div>`,
    drawPlan);

  function drawPlan() {
    if (!data) return;
    const rows = [], silent = [];
    for (const [n, b] of data.boxes.entries()) {
      if (!b.report) continue;
      if (!b.report.plan) { silent.push(b.name); continue; }
      // Its clock may be off: times count from what it calls now.
      const off = b.here ? 0 : b.offset_s || 0;
      for (const r of b.report.plan) if (r.end - off > data.now) rows.push({...r, start: r.start - off, end: r.end - off, box: b.name, n, up: b.state === "up"});
    }
    rows.sort((a, b) => a.start - b.start);
    const clock = (t) => new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    const left = (r) => r.status === "skipped", at = (t) => Math.min(100, Math.max(0, (t - data.now) / AHEAD * 100));
    const say = (r) => `${r.title}${r.station ? ` (${r.station})` : ""}, ${clock(r.start)} to ${clock(r.end)}${left(r) ? ", left out" : r.status === "running" ? ", runs now" : r.status === "retrying" ? ", tries again" : ""}`;
    const lanes = new Map();
    for (const r of rows) { const k = JSON.stringify([r.n, r.radio]); lanes.set(k, [...(lanes.get(k) || []), r]); }
    const first = new Date(data.now * 1000); first.setMinutes(0, 0, 0); first.setHours(Math.ceil((first.getHours() + 1) / 6) * 6);
    const ticks = [];
    for (let t = first.getTime() / 1000; t < data.now + AHEAD; t += 6 * 3600) ticks.push(t);
    const lines = ticks.map((t) => `<i style="left:${at(t).toFixed(2)}%"></i>`).join("");
    const scale = `<div class="fl-ticks small muted" aria-hidden="true"><span style="left:0;translate:0">now</span>${ticks.filter((t) => at(t) > 14 && at(t) < 92).map((t) => `<span style="left:${at(t).toFixed(2)}%">${clock(t)}</span>`).join("")}</div>`;
    sdrbox.patch($("fl-plan"), lanes.size ? [...lanes].sort((a, b) => a[1][0].n - b[1][0].n || (a[0] < b[0] ? -1 : 1)).map(([, runs]) => {
      const {box, radio} = runs[0], next = runs.find((r) => !left(r)), clashes = next ? runs.filter(left).length : 0;
      const segs = runs.map((r) => `<div class="fl-seg fl-${esc(r.status)}${r.booked ? " fl-booked" : ""}" title="${esc(say(r))}" style="left:${at(r.start).toFixed(2)}%;width:${Math.max(0.6, at(r.end) - at(r.start)).toFixed(2)}%"></div>`).join("");
      return `<div class="fl-lane-head small"><b>${esc(box)}</b> ${esc(radio)} <span class="muted">next: ${esc(say(next || runs[0]))}${clashes ? `, ${clashes} left out` : ""}</span></div><div class="fl-lane" role="img" aria-label="${esc(`${box}, ${radio}: ${runs.map(say).join("; ")}`)}">${lines}${segs}</div>`;
    }).join("") + scale : '<div class="muted">Nothing is planned on any box.</div>');
    $("fl-plan-more").hidden = !rows.length;
    sdrbox.patch($("fl-plan-table"), `<tr><th>Box</th><th>Radio</th><th>What</th></tr>${rows.map((r) => `<tr class="${r.up && !left(r) ? "" : "muted"}"><td>${esc(r.box)}</td><td>${esc(r.radio)}</td><td>${esc(say(r))}</td></tr>`).join("")}`);
    $("fl-plan-note").textContent = silent.length ? `Not known of ${silent.join(", ")}: ${silent.length > 1 ? "their" : "its"} sdrbox is too old to say it.` : "";
  }

  // -- Add a box -------------------------------------------------------------------
  panel(false, "p-fleet-add", "Add a box", "two commands, one on each side",
    `<div class="card"><ol class="fl-steps">
       <li>On the other box (over SSH): <code>sudo sdrbox fleet share</code><br><span class="small muted">It prints a pairing code.
         Add <code>--control</code> to let this box start and stop its stations, <code>--record</code> to use it for direction finding (TDOA),
         <code>--messages</code> to keep a copy of its message log here.</span></li>
       <li>On this box: <code><span class="fl-sudo">sudo </span>sdrbox fleet join</code> and paste the code.<br><span class="small muted">It shows up here in a few seconds.</span></li>
     </ol>
     <div class="row" style="align-items:center;gap:8px"><button id="fl-near">Look on this network</button><span class="small muted" id="fl-near-say"></span></div>
     <div style="overflow-x:auto"><table id="fl-near-list"></table></div>
     <div class="small muted">The code carries the other box's address, its fingerprint and a key that opens its report and the places it heard
       (and Start and Stop or its message log, if allowed), never its settings, files or transmitter. This box sends the key only to the machine with that fingerprint.
       To end it: <code><span class="fl-sudo">sudo </span>sdrbox fleet leave NAME</code> here, <code>sudo sdrbox fleet share --off</code> there. On Windows leave <code>sudo</code> out.
       Boxes at other sites need a VPN between them: docs/fleet.md.</div></div>`,
    () => {
      const here = data?.boxes.find((b) => b.here);
      for (const word of document.querySelectorAll(".fl-sudo")) word.hidden = !!here && !sudo(here);
    });

  $("fl-near").addEventListener("click", async () => {
    $("fl-near").disabled = true;
    $("fl-near-say").textContent = "asking …";
    const r = await api("/api/fleet/nearby").catch(() => null), got = await r?.json().catch(() => null);
    $("fl-near").disabled = false;
    if (!r?.ok || !got) { $("fl-near-say").textContent = got?.detail || "no answer"; return; }
    $("fl-near-say").innerHTML = (got.boxes.length ? "" : "No box answers. On the other one: <code>sudo sdrbox fleet announce on</code>. ") +
      `This box ${got.announced ? "answers too" : "itself stays silent"} when another one looks.`;
    $("fl-near-list").innerHTML = got.boxes.length ? `<tr><th>Box</th><th>Address</th><th>sdrbox</th><th></th></tr>${got.boxes.map((b) => `<tr><td>${esc(b.name)}</td><td>${esc(b.host)}:${esc(b.port)}</td><td>${esc(b.version)}</td><td>${b.paired ? `paired as ${esc(b.paired)}` : "not paired"}</td></tr>`).join("")}` : "";
  });

  // -- Heard lately ------------------------------------------------------------------
  panel(true, "p-fleet-heard", "Heard on all boxes", "newest first",
    '<div class="card feed" id="fl-heard"><span class="muted">Nothing decoded yet.</span></div>',
    () => {
      if (!data || !data.heard.length) return;
      sdrbox.patch($("fl-heard"), data.heard.map((d) => `<div class="msg"><span class="tag">${esc(d.box)}</span> <span class="tag">${esc(d.station)}</span>
        ${KIND[d.kind] && d.kind !== d.station.toLowerCase() ? `<span class="tag">${KIND[d.kind]}</span>` : ""}
        ${d.ident ? `<span class="fv-id">${esc(d.ident)}</span>` : ""} ${esc(d.label)}
        <span class="muted small" style="white-space:nowrap">${esc(new Date(d.received * 1000).toLocaleTimeString())}</span>
        <div class="small">${esc(d.text)}</div></div>`).join(""));
    });
})();
