// Who gets which radio (radioplan.py): a line per radio with who has it now, what is
// planned and what is left out, warnings ahead of time, and a form to book a radio.
// The rules are docs/radio-plan.md's; this panel only shows them.
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<style>
    .rp-radio { padding: 10px 0; border-bottom: 1px solid var(--line); }
    .rp-head { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 8px; }
    .rp-head > :first-child { flex: 1 1 180px; min-width: 0; overflow-wrap: anywhere; }
    .rp-head > button { flex: none; }
    #rp-lanes { container-type: inline-size; }
    .rp-lane, .rp-ticks { position: relative; overflow: hidden; }
    .rp-lane { height: 26px; margin-top: 6px; border-radius: 5px; background: var(--bg); }
    .rp-ticks { height: 16px; }
    .rp-ticks span { position: absolute; translate: -50%; white-space: nowrap; font-variant-numeric: tabular-nums; }
    .rp-ticks span:first-child { translate: 0; }
    @container (max-width: 480px) { .rp-ticks span:nth-child(odd):not(:first-child), .rp-ticks .rp-edge { display: none; } }
    .rp-lane i { position: absolute; top: 0; bottom: 0; width: 1px; background: var(--line); }
    .rp-seg { position: absolute; top: 3px; bottom: 3px; min-width: 4px; border-radius: 4px; padding: 0 5px; font-size: 12px; line-height: 20px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; box-shadow: 0 0 0 1px var(--card); }
    .rp-seg.slim { padding: 0; }
    .rp-base { background: color-mix(in srgb, var(--idle) 28%, var(--card)); }
    .rp-seg.rp-name { background: none; box-shadow: none; color: var(--muted); }
    .rp-planned { background: color-mix(in srgb, var(--accent) 45%, var(--card)); }
    .rp-running { background: color-mix(in srgb, var(--ok) 45%, var(--card)); }
    .rp-retrying { background: color-mix(in srgb, var(--warn) 45%, var(--card)); }
    .rp-booked { background-image: repeating-linear-gradient(135deg, transparent 0 5px, color-mix(in srgb, var(--card) 55%, transparent) 5px 10px); }
    /* In red light green, blue and amber look the same: planned is an outline, waiting has bars. */
    :root[data-theme="night"] .rp-planned:not(.rp-booked) { background-color: var(--card); box-shadow: inset 0 0 0 1.5px var(--accent); }
    :root[data-theme="night"] .rp-retrying { background-image: repeating-linear-gradient(90deg, var(--card) 0 3px, transparent 3px 7px); }
    .rp-skipped { top: auto; height: 6px; bottom: 0; border-radius: 2px; background: var(--card); box-shadow: inset 0 0 0 1.5px var(--warn); }
    .rp-key { display: flex; flex-wrap: wrap; gap: 4px 14px; margin: 8px 0; }
    .rp-key .rp-seg { position: static; display: inline-block; width: 14px; min-width: 14px; height: 10px; padding: 0; margin-right: 5px; vertical-align: -1px; }
    .rp-key .rp-skipped { height: 6px; vertical-align: 1px; }
    #rp-form .form { max-width: 560px; }
    :is(#rp-more, #rp-log) td:first-child:not(.empty) { white-space: nowrap; }
  </style>
  <h2>Who gets which radio <span class="sub">now and next</span></h2>
  <div class="card" id="rp-card">
    <div class="row small" style="margin-top:0;align-items:center"><span id="rp-load" class="muted" style="flex:1"></span>
      <label>Show <select id="rp-hours" aria-label="How far ahead"><option value="6">6 hours</option><option value="24" selected>24 hours</option><option value="72">3 days</option></select></label></div>
    <div id="rp-warn"></div>
    <div id="rp-lanes"></div>
    <div class="rp-key small muted" id="rp-key"><span><b class="rp-seg rp-running"></b>runs now</span><span><b class="rp-seg rp-planned"></b>planned</span><span><b class="rp-seg rp-planned rp-booked"></b>booked by a person</span><span><b class="rp-seg rp-retrying"></b>waits, tries again</span><span><b class="rp-seg rp-skipped"></b>left out</span><span><b class="rp-seg rp-base"></b>runs in between</span></div>
    <div class="small" id="rp-read" aria-live="polite"></div>
    <form id="rp-form" hidden>
      <h3 id="rp-title"></h3>
      <div class="form">
        <label for="rp-station">For</label><select id="rp-station"></select>
        <label for="rp-at">From</label><span><input type="time" id="rp-at" style="width:auto"> <span class="muted small">empty: now</span></span>
        <label for="rp-long">For how long</label><select id="rp-long"><option value="10">10 minutes</option><option value="20">20 minutes</option><option value="30" selected>30 minutes</option><option value="60">1 hour</option><option value="120">2 hours</option><option value="240">4 hours</option><option value="480">8 hours</option><option value="1440">24 hours</option></select>
        <label for="rp-note">What for</label><input id="rp-note" maxlength="80" placeholder="others will see it" autocomplete="off">
      </div>
      <div class="small" id="rp-check" role="status"></div>
      <div class="row"><button class="primary" type="submit">Book it</button><button type="button" id="rp-cancel">Cancel</button></div>
    </form>
    <div class="err" id="rp-err" role="alert" style="min-height:0"></div>
    <details class="small" id="rp-more"><summary>Everything planned</summary><div style="max-height:320px;overflow:auto"><table id="rp-table"></table></div></details>
    <details class="small"><summary>Last changes of hands</summary><div style="max-height:320px;overflow:auto"><table id="rp-log"></table></div></details>
    <details class="small"><summary>Who goes first</summary><ol id="rp-rules" style="margin:6px 0;padding-left:20px"></ol></details>
  </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const clock = (t) => new Date(t).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  const day = (t) => new Date(t).toLocaleDateString([], {weekday: "short"});
  // "14:05" today, "Sun 14:05" on another day.
  const when = (t) => new Date(t).toDateString() === new Date().toDateString() ? clock(t) : `${day(t)} ${clock(t)}`;
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  let view = null, last = 0, loading = false, stale = false, seen = "", radio = "";

  const back = (to) => to ? `, then back to ${esc(to)}` : "";
  // Who has a radio now, as one sentence.
  function now(n) {
    const until = n.until ? ` until ${when(n.until)}` : "";
    const since = n.since ? ` since ${when(n.since * 1000)}` : "";
    const by = n.by ? `, started by ${esc(n.by)}` : "";
    const more = n.detail ? `<div class="muted small">${esc(n.detail)}</div>` : "";
    switch (n.kind) {
      case "run": return `runs ${esc(n.station)} for ${esc(n.text)}${until}${back(n.back_to)}${more}`;
      case "booking": return `booked: ${esc(n.text)}${until}${back(n.back_to)}`;
      case "rule": return `runs ${esc(n.station)} for ${esc(n.text)}${until}${back(n.back_to)}`;
      case "tx": case "waiting": return `${esc(n.text)}${until}${back(n.back_to)}${more}`;
      case "watch": return `network watch${since}${by}`;
      case "boot": return `runs ${esc(n.station)}${since} <span class="muted">(starts with the box)</span>`;
      case "start": return `runs ${esc(n.station)}${since}${by}`;
      case "view": return `in use by ${esc(n.text)}`;
      case "idle": return `<span class="muted">nobody has it</span>${more}`;
      default: return `${esc(n.text)}${more}`;
    }
  }
  const DOT = {missing: "fail", silent: "fail", outside: "warn", waiting: "warn", tx: "warn", idle: "", freed: ""};

  function what(r) {
    const until = `${when(r.start)} to ${clock(r.end)}`;
    if (r.status === "skipped") return `${cap(r.title)}, ${until}, is left out: ${r.why}.`;
    const from = r.borrows_from ? ` It borrows the radio from ${r.borrows_from}, which gets it back.` : r.back_to ? ` Then back to ${r.back_to}.` : "";
    return `${cap(r.title)}${r.station ? ` (${r.station})` : ""}, ${until}.${r.why ? ` ${cap(r.why)}.` : ""}${from}`;
  }

  function lanes() {
    const t0 = Date.parse(view.now), span = view.hours * 3600e3;
    const at = (t) => Math.min(100, Math.max(0, (Date.parse(t) - t0) / span * 100));
    const step = view.hours <= 6 ? 1 : view.hours <= 24 ? 4 : 12;
    const first = new Date(t0); first.setMinutes(0, 0, 0); first.setHours(Math.ceil((first.getHours() + 1) / step) * step);
    const ticks = [];
    for (let t = first; t.getTime() < t0 + span; t = new Date(t.getTime() + step * 3600e3)) ticks.push([(t - t0) / span * 100, view.hours > 24 && t.getHours() === 0 ? day(t) : clock(t)]);
    const lines = ticks.map(([x]) => `<i style="left:${x.toFixed(2)}%"></i>`).join("");
    // The first label may not run into "now" and the last one not over the edge: on a
    // phone they need a larger part of the width (.rp-edge).
    const scale = `<div class="rp-ticks small muted" aria-hidden="true"><span style="left:0">now</span>${ticks.filter(([x]) => x > 12 && x < 94).map(([x, text]) => `<span${x < 19 || x > 90 ? ' class="rp-edge"' : ""} style="left:${x.toFixed(2)}%">${esc(text)}</span>`).join("")}</div>`;
    return view.radios.map((r) => {
      const n = r.now, own = !["run", "booking"].includes(n.kind);
      const base = own ? n.station || (n.kind === "freed" ? "freed by hand" : n.kind === "outside" ? "another program" : "") : n.back_to || "";
      const segs = base ? ['<div class="rp-seg rp-base" style="left:0;width:100%"></div>'] : [];
      // Its name goes where nothing covers it.
      let gap = 0;
      for (const run of r.runs) {
        if (run.status === "skipped") continue;
        if (at(run.start) - gap >= 9) break;
        gap = Math.max(gap, at(run.end));
      }
      if (base && gap < 90) segs.push(`<div class="rp-seg rp-name" style="left:${gap.toFixed(2)}%">${esc(base)}</div>`);
      for (const run of r.runs) {
        const x = at(run.start), w = at(run.end) - x;
        if (w <= 0) continue;
        const cls = run.status === "skipped" ? "skipped" : run.status === "running" ? "running" : run.status === "retrying" ? "retrying" : "planned";
        const text = w > 9 && cls !== "skipped" ? esc(run.booking ? run.title : run.satellite || run.station) : "";
        segs.push(`<div class="rp-seg rp-${cls}${run.booking && cls !== "skipped" ? " rp-booked" : ""}${text ? "" : " slim"}" data-run="${esc(run.id)}" style="left:${x.toFixed(2)}%;width:${w.toFixed(2)}%" title="${esc(what(run))}">${text}</div>`);
      }
      const mine = view.bookings.find((b) => b.device === r.name && b.status === "running");
      const next = r.runs.find((x) => x.status === "planned");
      return `<div class="rp-radio" data-radio="${esc(r.name)}"><div class="rp-head">
        <div><span class="dot ${DOT[n.kind] ?? "ok"}"></span><b>${esc(r.name)}</b> <span class="rp-now">${now(n)}</span></div>
        ${mine ? `<button class="small" data-more="${esc(mine.id)}" data-end="${esc(mine.end)}">30 min more</button><button class="small" data-over="${esc(mine.id)}">End booking</button>` : `<button class="small" data-book="${esc(r.name)}">Book</button>`}</div>
        <div class="rp-lane" role="img" aria-label="${esc(`${r.name}: ${r.runs.length} planned, see the list below`)}">${lines}${segs.join("")}</div>
        ${next ? `<div class="small muted">Next: ${esc(when(next.start))}, ${esc(next.title)}</div>` : ""}</div>`;
    }).join("") + scale;
  }

  const STATE = {planned: "planned", running: "runs now", retrying: "waits", skipped: "left out"};
  function rows() {
    const all = view.radios.flatMap((r) => r.runs.map((x) => ({...x, radio: r.name}))).sort((a, b) => Date.parse(a.start) - Date.parse(b.start));
    const more = view.radios.reduce((n, r) => n + r.more, 0);
    if (!all.length) return `<tr><td class="empty">Nothing in the next ${esc(view.hours)} hours. Schedules come from the stations file (docs/unattended-stations.md); Book keeps a radio for you.</td></tr>`;
    return "<tr><th>When</th><th>Radio</th><th>What</th><th>State</th><th></th></tr>" + all.map((r) => `<tr>
      <td>${esc(when(r.start))} to ${esc(clock(r.end))}</td><td>${esc(r.radio)}</td>
      <td>${esc(cap(r.title))}${r.station ? `<div class="muted">${esc(r.station)}${r.borrows_from ? `, borrows it from ${esc(r.borrows_from)}` : ""}</div>` : ""}</td>
      <td>${esc(STATE[r.status] || r.status)}${r.why ? `<div class="muted">${esc(r.why)}</div>` : ""}</td>
      <td>${r.booking ? `<button class="small" data-over="${esc(r.booking)}">${r.status === "running" ? "End" : "Call off"}</button>` : ""}</td></tr>`).join("") +
      (more ? `<tr><td colspan="5" class="muted">and ${esc(more)} more</td></tr>` : "");
  }

  function draw() {
    sdrbox.patch($("rp-warn"), view.warnings.slice(0, 6).map((w) => `<div class="note warn">⚠ ${esc(cap(w.text))}</div>`).join("") +
      (view.warnings.length > 6 ? `<div class="small muted">and ${view.warnings.length - 6} more: see the list below</div>` : ""));
    $("rp-load").textContent = view.loading ? "The satellite passes are still being worked out." : "";
    sdrbox.patch($("rp-lanes"), lanes());
    sdrbox.patch($("rp-table"), rows());
    sdrbox.patch($("rp-log"), !view.log.length ? '<tr><td class="empty">No radio has changed hands yet.</td></tr>' :
      "<tr><th>When</th><th>Radio</th><th>From</th><th>To</th><th>By</th></tr>" + view.log.slice().reverse().map((e) => `<tr>
      <td>${esc(sdrbox.when(e.time))}</td><td>${esc(e.radio)}</td><td>${esc(e.from || "nobody")}</td><td>${esc(e.to || "nobody")}</td><td>${esc(e.by)}</td></tr>`).join(""));
    sdrbox.patch($("rp-rules"), view.rules.map((r) => `<li>${esc(r)}</li>`).join(""));
  }

  async function load() {
    if (loading) { stale = true; return; }  // something changed since it was asked
    loading = true; stale = false; last = Date.now();
    try {
      const r = await api(`/api/radioplan?hours=${encodeURIComponent($("rp-hours").value)}`);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      view = await r.json();
      draw();
      if ($("rp-err").dataset.load) say("");
    } catch (e) {
      if (e.message !== "login required") { say(`Could not load the plan: ${e.message || e}`); $("rp-err").dataset.load = "1"; }
    } finally { loading = false; }
    if (stale) load();
  }
  function say(text) { $("rp-err").textContent = text; delete $("rp-err").dataset.load; }

  async function send(method, url, json, more) {
    try {
      const r = await api(url, {method, json, ...more});
      const d = await r.json().catch(() => ({}));
      if (r.ok) return d;
      return {error: typeof d.detail === "string" ? d.detail : r.statusText};
    } catch (e) { return {error: e.message || String(e)}; }
  }

  // -- booking ---------------------------------------------------------------
  function asked() {
    const body = {radio, minutes: +$("rp-long").value, note: $("rp-note").value};
    if ($("rp-station").value) body.station = $("rp-station").value;
    if ($("rp-at").value) {
      const [h, m] = $("rp-at").value.split(":"), t = new Date();
      t.setHours(+h, +m, 0, 0);
      if (t < new Date()) t.setDate(t.getDate() + 1);
      body.start = t.toISOString();
    }
    return body;
  }
  let checks = 0;
  async function check() {
    const mine = ++checks, body = asked(), n = view.radios.find((r) => r.name === radio)?.now;
    const d = await send("POST", "/api/radioplan/book", {...body, check: true}, {ask: false});
    if (mine !== checks || $("rp-form").hidden) return;
    const out = $("rp-check");
    out.className = "small " + (d.error || d.leaves_out?.length ? "warn-text" : "muted");
    if (d.error) { out.textContent = cap(d.error) + "."; return; }
    const holder = !body.start && n && n.station && !["run", "booking"].includes(n.kind) && n.station !== body.station ? `${n.station} stops now and gets the radio back. ` : "";
    const lost = d.leaves_out.slice(0, 5).map((r) => `${r.title} at ${when(r.start)}`).join(", ");
    out.textContent = `${when(d.start)} to ${when(d.end)}. ${holder}` + (lost ? `Left out for it: ${lost}${d.leaves_out.length > 5 ? ` and ${d.leaves_out.length - 5} more` : ""}.` : "Nothing planned is in the way.");
  }
  function openForm(name) {
    radio = name;
    $("rp-title").textContent = `Book ${name}`;
    $("rp-station").innerHTML = `<option value="">a program of my own (SDR++, a script)</option>` + (view.stations[name] || []).map((s) => `<option>${esc(s)}</option>`).join("");
    $("rp-at").value = "";
    $("rp-form").hidden = false;
    $("rp-form").scrollIntoView({block: "nearest"});
    $("rp-station").focus({preventScroll: true});
    say(""); check();
  }
  $("rp-form").addEventListener("change", check);
  $("rp-cancel").addEventListener("click", () => { $("rp-form").hidden = true; });
  $("rp-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const done = sdrbox.running(e.submitter || $("rp-form").querySelector("button.primary"), "Booking");
    const d = await send("POST", "/api/radioplan/book", asked());
    done();
    if (d.error) { $("rp-check").className = "small err"; $("rp-check").textContent = cap(d.error) + "."; return; }
    $("rp-form").hidden = true; $("rp-note").value = "";
    say(d.status === "retrying" ? `${d.device} is booked, but not there yet: ${d.reason}` : "");
    load();
  });

  $("rp-hours").addEventListener("change", load);
  $("rp-card").addEventListener("click", async (e) => {
    const b = e.target.closest("button");
    if (!b) return read(e);
    if (b.dataset.book) return openForm(b.dataset.book);
    const id = b.dataset.over || b.dataset.more;
    if (!id) return;
    const url = `/api/radioplan/book/${encodeURIComponent(id)}`, done = sdrbox.running(b, "Working");
    const d = b.dataset.over ? await send("DELETE", url)
      : await send("POST", url, {end: new Date(Date.parse(b.dataset.end) + 1800e3).toISOString()});
    done(); say(d.error || ""); load();
  });
  // What a block means, in words, for a mouse and for a finger.
  function read(e) {
    const seg = e.target.closest?.(".rp-seg[data-run]");
    if (!seg || !view) return;
    const run = view.radios.flatMap((r) => r.runs).find((r) => r.id === seg.dataset.run);
    if (run) $("rp-read").textContent = what(run);
  }
  $("rp-lanes").addEventListener("pointerover", read);

  sdrbox.panels.push({
    render(status) {
      // Again when a radio changes hands, else every 20 s.
      const sig = JSON.stringify([(status.devices || []).map((d) => [d.name, d.active, d.present]), status.schedule]);
      if (sig !== seen || Date.now() - last > 20000) { seen = sig; return load(); }
    },
  });
})();
