// Networks across radios: several radios watch DMR, TETRA and TETRAPOL networks together
// (sdrbox/netwatch.py). Pick radios and bands, see which radio stays on a control
// channel and which one follows or searches, and read one view per network: its
// cells or sites, the channels, who hears each of them, and what nobody hears.
// Below that the days before: how full each site was, which are new and which went silent.
// Receive only, never voice, messages or who is talking.
(() => {
  const {api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Networks across radios <span class="sub">DMR, TETRA and TETRAPOL (Polycom, INPT), several radios share the work, receive only</span></h2>
    <div class="card" id="nw-card" style="overflow-wrap:anywhere">
      <div class="muted small">Some radios stay on the control channels. The others follow the channels those hand out,
        visit neighbour cells and sites, and search the rest of the bands. The plan changes as the networks show more.
        Channel numbers of DMR and TETRAPOL get their frequencies by themselves where the box can work them out.</div>
      <div class="muted small" id="nw-notes"></div>
      <div style="display:grid;gap:8px;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));margin:8px 0">
        <fieldset class="job" style="margin:0;border:1px solid var(--line)"><legend class="small"><b>Radios</b></legend><div id="nw-radios" class="small"></div></fieldset>
        <fieldset class="job" style="margin:0;border:1px solid var(--line)"><legend class="small"><b>Bands to search</b></legend><div id="nw-bands" class="small"></div></fieldset>
      </div>
      <div class="row" style="flex-wrap:wrap;align-items:center">
        <button class="primary" id="nw-start" disabled>Start watching</button>
        <button id="nw-plan" disabled>Show the plan</button>
        <button id="nw-stop" disabled>Stop</button>
        <label class="small">Seconds per slice <input id="nw-dwell" type="number" min="2.5" max="3600" step="any" style="width:80px"></label>
        <label class="small" title="Neighbour cells and sites are visited wherever they are, not only in the bands picked above"><input id="nw-follow" type="checkbox" checked>Follow a network out of these bands</label>
      </div>
      <div class="muted small" id="nw-hint" style="margin-top:6px"></div>
      <div class="err small" id="nw-err" role="alert" hidden></div>
      <div id="nw-watch" hidden>
        <h3>Who listens where <span class="sub" id="nw-state"></span></h3>
        <div id="nw-strips"></div>
        <div style="overflow:auto;white-space:nowrap"><table id="nw-jobs" aria-label="What each radio does"></table></div>
        <div class="small" id="nw-left"></div>
      </div>
      <h3>Networks <span class="sub" id="nw-count"></span></h3>
      <div class="row small" style="margin:0 0 6px">
        <select id="nw-hours" aria-label="How far back" style="flex:none"><option value="1">last hour</option><option value="24" selected>last day</option><option value="168">last 7 days</option></select>
        <select id="nw-box" aria-label="Heard by which box" style="flex:none;min-width:7em" hidden></select>
      </div>
      <div class="muted small" id="nw-from" style="margin:0 0 6px" hidden></div>
      <div class="empty" id="nw-empty"></div>
      <div id="nw-nets"></div>
      <h3>Over days <span class="sub">how full each cell or site was, by the hour, for up to a year</span></h3>
      <div class="row small" style="margin:0 0 6px">
        <select id="nw-days" aria-label="How many days" style="flex:none"><option value="2">last 2 days</option><option value="7" selected>last 7 days</option><option value="30">last 30 days</option><option value="90">last 90 days</option><option value="365">last year</option></select>
      </div>
      <div class="empty" id="nw-past-empty"></div>
      <div id="nw-past" style="position:relative"><div id="nw-past-rows"></div>
        <div id="nw-tip" class="small" hidden style="position:absolute;z-index:2;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:6px 8px;max-width:260px;box-shadow:0 2px 6px rgb(0 0 0 / .15)"></div>
      </div>
      <details class="small" id="nw-past-table" hidden><summary>The same as a table</summary>
        <div style="max-height:320px;overflow:auto;white-space:nowrap"><table id="nw-past-sites" aria-label="Cells and sites over days"></table></div></details>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("nw-" + id);
  const mhz = (f, digits = 4) => (f / 1e6).toFixed(digits);
  const DOES = {stay: "stays on", follow: "visits", search: "searches"};
  let state = null, preview = null, last = 0, touched = false, busy = false;

  function el(tag, text, className, css) {
    const e = document.createElement(tag);
    if (text != null) e.textContent = text;
    if (className) e.className = className;
    if (css) e.style.cssText = css;
    return e;
  }

  // -- the choices ------------------------------------------------------------------

  const picked = (id) => [...$(id).querySelectorAll("input:checked")].map((i) => i.value);

  function boxes(id, items) {
    const had = new Map([...$(id).querySelectorAll("input")].map((i) => [i.value, i.checked]));
    if (items.map((i) => i.value).join() !== [...had.keys()].join()) {
      $(id).replaceChildren(...items.map((i) => {
        const label = el("label", null, null, "display:block;padding:2px 0"), input = el("input");
        input.type = "checkbox";
        input.value = i.value;
        input.addEventListener("change", () => { touched = true; controls(); });
        label.append(input, i.text, " ", el("span", null, "muted"));
        return label;
      }));
    }
    for (const [k, input] of [...$(id).querySelectorAll("input")].entries()) {
      input.disabled = !!items[k].why;
      input.checked = !items[k].why && (touched && had.has(input.value) ? had.get(input.value) : items[k].on);
      input.parentElement.lastChild.textContent = items[k].why || items[k].note || "";
    }
  }

  function controls() {
    const ready = picked("radios").length && picked("bands").length && !busy;
    $("start").disabled = $("plan").disabled = !ready;
    $("stop").disabled = busy || !state?.watch;
    $("start").textContent = state?.watch ? "Apply" : "Start watching";
    const taken = (state?.radios || []).filter((r) => picked("radios").includes(r.device) && r.now && !r.now.startsWith("netwatch@"));
    const one = picked("radios").length === 1 ? "One radio does everything in turn. A second one lets the first stay on a control channel. " : "";
    $("hint").textContent = one + (taken.length ? `Starting takes ${taken.map((r) => `${r.device} from ${r.now}`).join(", ")}.` : "");
  }

  function choices(res) {
    const asked = res.watch ? res.watch.asked.filter((r) => !res.watch.left.some((x) => x.device === r)) : res.defaults.radios;
    boxes("radios", res.radios.map((r) => ({value: r.device, text: r.device, why: r.why, on: asked.includes(r.device),
      note: r.now?.startsWith("netwatch@") ? "watching" : r.now ? `runs ${r.now}` : "idle"})));
    const heard = [...res.networks.flatMap((n) => n.channels.map((c) => ({...c, system: n.system}))), ...res.others].filter((c) => c.state === "heard");
    boxes("bands", res.bands.map((b) => {
      const n = heard.filter((c) => b.systems.includes(c.system) && c.frequency_hz >= b.low_hz && c.frequency_hz <= b.high_hz).length;
      return {value: b.id, text: b.label, on: b.on, note: n ? `${n} heard` : ""};
    }));
    if (!$("dwell").value) $("dwell").value = res.watch ? res.watch.dwell : res.defaults.dwell;
    if (!touched) $("follow").checked = (res.watch || res.defaults).follow !== false;
  }

  // -- who listens where ----------------------------------------------------------------

  // Chosen bands and slices, joined where they are close: one strip for each.
  function strips(plan, bands) {
    const spans = [...bands.map((b) => [b.low_hz, b.high_hz]),
      ...plan.radios.flatMap((r) => r.looks.map((x) => [x.low_hz, x.high_hz]))].sort((a, b) => a[0] - b[0]);
    const out = [];
    for (const [low, high] of spans) {
      const end = out[out.length - 1];
      if (end && low <= end[1] + 2e6) end[1] = Math.max(end[1], high);
      else out.push([low, high]);
    }
    return out;
  }

  function bar(x, at, css, title) {
    const b = el("div", null, null, `position:absolute;box-sizing:border-box;left:${at(x.low_hz)}%;width:${at(x.high_hz) - at(x.low_hz)}%;${css}`);
    b.title = title;
    return b;
  }

  const LOOK = {
    stay: "top:3px;height:12px;border-radius:4px;background:var(--accent)",
    follow: "top:3px;height:12px;border-radius:4px;background:color-mix(in srgb, var(--accent) 45%, var(--card));border:1px solid var(--accent)",
    search: "top:6px;height:6px;border-radius:3px;border:1px dashed var(--muted)",
  };

  function strip([low, high], plan, channels) {
    const at = (f) => Math.min(100, Math.max(0, (f - low) / (high - low) * 100));
    const grid = el("div", null, "nw-strip", "display:grid;grid-template-columns:minmax(64px,auto) 1fr;gap:0 8px;margin:6px 0 12px;align-items:center");
    const line = () => el("div", null, null, "position:relative;height:18px;border-bottom:1px solid var(--line)");
    const inside = channels.filter((c) => c.frequency_hz >= low && c.frequency_hz <= high);
    if (inside.length) {
      const marks = line();
      for (const c of inside) {
        const heard = c.state === "heard", tall = c.role === "control";
        const m = el("div", null, null, `position:absolute;bottom:0;left:calc(${at(c.frequency_hz)}% - 4px);width:8px;height:${tall ? 16 : 9}px;` +
          `background:linear-gradient(var(--text),var(--text)) center/${heard ? 2 : 1}px 100% no-repeat;opacity:${heard ? 1 : .45}`);
        m.title = `${mhz(c.frequency_hz, 5)} MHz, ${c.name}, ${c.role} channel, ${who(c)}`;
        marks.append(m);
      }
      grid.append(el("span", "channels", "muted small"), marks);
    }
    for (const r of plan.radios) {
      const looks = r.looks.filter((x) => x.high_hz > low && x.low_hz < high);
      if (!looks.length) continue;
      const row = line(), order = ["search", "follow", "stay"];
      for (const x of [...looks].sort((a, b) => order.indexOf(a.role) - order.indexOf(b.role))) {
        row.append(bar(x, at, LOOK[x.role], `${r.device} ${DOES[x.role]} ${mhz(x.low_hz, 2)}-${mhz(x.high_hz, 2)} MHz, ${x.systems.join(" and ").toUpperCase()}` +
          (x.labels.length ? `: ${x.labels.join(", ")}` : "")));
      }
      const now = r.latest;
      if (now && !now.note && now.high_hz > low && now.low_hz < high && Date.now() / 1000 - now.time < 60) {
        row.append(bar(now, at, "bottom:0;height:2px;background:var(--ok)", `${r.device} listens here now`));
      }
      grid.append(el("span", r.device, "small"), row);
    }
    const ends = el("div", null, "muted small", "display:flex;justify-content:space-between");
    ends.append(el("span", mhz(low, 2)), el("span", `${mhz(high, 2)} MHz`));
    grid.append(el("span"), ends);
    return grid;
  }

  function legend() {
    const row = el("div", null, "muted small", "display:flex;flex-wrap:wrap;gap:4px 14px");
    for (const [role, text] of [["stay", "stays on control channels"], ["follow", "visits every round"], ["search", "searches in turn"]]) {
      const item = el("span", null, null, "display:inline-flex;align-items:center;gap:5px"), key = el("span", null, null, "position:relative;width:22px;height:18px");
      key.append(el("span", null, null, `position:absolute;left:0;width:22px;box-sizing:border-box;${LOOK[role]}`));
      item.append(key, text);
      row.append(item);
    }
    row.append("Marks above: channels, the tall ones control channels, the faint ones announced only." +
      (preview ? "" : " Green line: where the radio listens now."));
    return row;
  }

  function names(looks) {
    const all = [...new Set(looks.flatMap((x) => x.labels))];
    return all.slice(0, 6).join("; ") + (all.length > 6 ? `; ${all.length - 6} more` : "");
  }

  function does(r) {
    const cell = el("div", null, null, "white-space:normal;min-width:220px");
    for (const role of ["stay", "follow", "search"]) {
      const looks = r.looks.filter((x) => x.role === role);
      if (!looks.length) continue;
      const slices = looks.length === 1 ? `${mhz(looks[0].low_hz, 2)}-${mhz(looks[0].high_hz, 2)} MHz` : `${looks.length} slices`;
      cell.append(el("div", `${DOES[role]} ${slices}` + (names(looks) ? `: ${names(looks)}` : "")));
    }
    return cell;
  }

  const span = (s) => (s < 90 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`);

  function round(r) {
    if (r.looks.length === 1 && r.looks[0].role === "stay") return "all the time";
    return [r.round_s ? `a round ${span(r.round_s)}` : "", r.search_s ? `all searched in ${span(r.search_s)}` : ""].filter(Boolean).join(", ");
  }

  function hears(r) {
    if (!("state" in r)) return "";
    const now = r.latest, cell = el("div"), dot = el("span", null, "dot " + (r.state === "running" ? "ok" : r.state === "failed" ? "fail" : "warn"));
    cell.append(dot, r.state + (!now ? "" : now.note ? `, ${now.note}` : `, ${mhz(now.low_hz, 2)}-${mhz(now.high_hz, 2)} MHz at ${sdrbox.when(now.time, {seconds: true})}`));
    return cell;
  }

  function drawWatch() {
    const plan = preview || state.watch;
    $("watch").hidden = !plan;
    if (!plan) return;
    const bands = state.bands.filter((b) => (preview ? picked("bands").includes(b.id) : b.on));
    const channels = [...state.networks.flatMap((n) => n.channels.map((c) => ({...c, name: `${n.system.toUpperCase()} ${n.id}`}))),
      ...state.others.map((c) => ({...c, name: c.system.toUpperCase()}))].filter((c) => c.frequency_hz);
    $("state").textContent = preview ? "a proposal, nothing is started" : `since ${sdrbox.when(plan.started)}, planned ${sdrbox.when(plan.planned)}`;
    $("strips").replaceChildren(...strips(plan, bands).map((s) => strip(s, plan, channels)), legend());
    sdrbox.table($("jobs"), ["Radio", "Does", preview ? "" : "Now", "How often"],
      plan.radios.map((r) => [r.device, does(r), hears(r), round(r)]));
    $("left").replaceChildren(...[
      ...(plan.left || []).map((x) => `${x.device} is not part of it: ${x.why}.`),
      ...plan.missed.map((m) => `No radio reaches ${m.label}.`),
      ...(plan.unreached || []).map((p) => `Not searched: ${stretch(p)}. No free radio reaches it.`),
      ...(plan.later || []).map((p) => `Not searched: ${stretch(p)}. It is more than one radio can take: add a radio or choose fewer bands. The next start begins there.`),
    ].map((t) => el("div", t, "warn-text")));
  }

  const stretch = (p) => `${mhz(p.low_hz, 3)} to ${mhz(p.high_hz, 3)} MHz`;

  // -- the networks ---------------------------------------------------------------------

  function who(c) {
    if (c.state === "heard") return c.radios.map((r) => r.device + (r.level_db == null ? "" : ` ${Math.round(r.level_db)} dB`)).join(", ");
    if (c.given_up) return `not heard in ${c.looks} looks, no longer visited`;
    if (c.state === "covered") return `not heard, ${c.looked.device} listened at ${sdrbox.when(c.looked.time)}`;
    return c.state === "no frequency" ? "its frequency is not known yet" : "no radio covers it yet";
  }

  function encryption(text) {
    if (!text || text === "unknown") return "";
    const dot = el("span", null, "dot " + (text.startsWith("clear") ? "ok" : /^(signalling|encrypted)/.test(text) ? "fail" : "warn"));
    return [dot, text.replace(/:.*/, "")];
  }

  // What a site of each system is called. A TETRAPOL cell that only a neighbour named has no
  // number of its own yet, just that of its channel.
  const unit = (net) => (net.system === "dmr" ? "site" : "cell");
  const numbered = (net) => net.system !== "tetra";
  const siteId = (net, id) => (net.system === "tetra" ? mhz(id) : String(id));
  const siteWord = (net, id) => `${unit(net)} ${/^channel/.test(id) ? "on " : ""}${siteId(net, id)}`;

  const percent = (x) => (x == null ? "" : x > 0 && x < 0.01 ? "under 1 %" : `${Math.round(x * 100)} %`);

  function use(c) {
    // The control channel of a DMR site sends all the time: only calls on it count.
    const total = {}, share = c.system === "dmr" && c.role === "control" && !c.load ? null : c.load ?? c.traffic_share;
    for (const slot of Object.values(c.calls || {})) for (const [kind, s] of Object.entries(slot)) total[kind] = (total[kind] || 0) + s;
    return [share == null ? "" : `${percent(share)} in use`,
      ...Object.entries(total).map(([kind, s]) => `${kind} ${span(Math.max(1, s))}`)].filter(Boolean).join(", ");
  }

  // How the frequency of a channel number is known (sdrbox/dmr_numbers.py, sdrbox/tetrapol.py).
  const KNOWN = {
    plan: ["sent by the site", "the site sends its frequency"], given: ["from your list", "your list in the stations file has it"],
    neighbour: ["from a neighbour", "a neighbour site names it as the control channel here"], own: ["sent by the site", "the site names it as its own control channel"],
    timing: ["from call timing", "calls begin here right after it is handed out"], rule: ["guessed from the grid", "the other numbers of this network lie on one grid"]};

  function number(c) {
    if (!c.number || !c.number_by) return "";
    const cell = el("span", `${c.number}, ${KNOWN[c.number_by[0]][0]}`);
    cell.title = c.number_by.map((by) => KNOWN[by][1]).join("; ") + (c.number_calls ? ` (${c.number_calls[0]} of ${c.number_calls[1]} calls)` : "");
    return cell;
  }

  function numbersLine(n) {
    const rule = n.rule ? `, ${n.rule.fits} of them on one grid of ${n.rule.step_hz / 1e3} kHz` : "";
    return `${n.named} channel number${n.named === 1 ? "" : "s"} seen, ${n.placed} with a frequency${rule}.`;
  }

  // Each site, its control channel, and which sites announce each other.
  function siteTable(net) {
    const id = (x) => siteId(net, x), own = numbered(net), Unit = unit(net) === "site" ? "Site" : "Cell";
    const list = (ids) => (ids.length > 8 ? `${ids.slice(0, 8).map(id).join(", ")} and ${ids.length - 8} more` : ids.map(id).join(", "));
    const heard = (s) => {
      if (s.heard) return [el("span", null, "dot ok"), s.last ? `heard, ${sdrbox.when(s.last)}` : "its traffic is heard"];
      const c = net.channels.find((x) => x.site === s.id && x.role === "control");
      return [el("span", null, "dot"), c ? who(c) : "announced only"];
    };
    return channelTable([Unit, ...(own ? ["Control channel"] : []), "Heard", "Announced by", "Announces"],
      net.sites.map((s) => [siteName(net, s.id),
        ...(own ? [s.frequency_hz ? `${mhz(s.frequency_hz, 5)}${s.number ? ` (${s.number})` : ""}` : s.number ? `channel ${s.number}` : ""] : []),
        heard(s), list(s.named_by), list(s.names)]),
      `${Unit}s of ${net.system.toUpperCase()} ${net.id}`);
  }

  function siteName(net, id) {
    if (id == null) return "";
    const site = net.sites.find((s) => s.id === id) || {};
    return siteWord(net, id) + (site.online === false ? ", offline" : "") + (site.location_area == null ? "" : `, area ${site.location_area}`);
  }

  function role(c) {
    const text = (c.use || (c.role === "control" ? "control" : "traffic")) + (c.neighbour ? ", neighbour" : "");
    return text + (c.handed_out ? `, handed out ${c.handed_out === 1 ? "once" : `${c.handed_out} times`}` : "");
  }

  function channelTable(heads, rows, label) {
    const wrap = el("div", null, null, "max-height:320px;overflow:auto;white-space:nowrap"), t = el("table");
    t.setAttribute("aria-label", label);
    sdrbox.table(t, heads, rows);
    wrap.append(t);
    return wrap;
  }

  const place = (c) => (c.frequency_hz ? mhz(c.frequency_hz, 5) : `channel ${c.number}`);

  function network(net) {
    const part = el("div", null, "job", "margin:0 0 8px"), head = el("div");
    const heard = net.sites.filter((s) => s.heard).length;
    head.append(el("b", `${net.system.toUpperCase()} ${net.id}`), " ", el("span", [net.country,
      `${heard} of ${net.sites.length} known ${unit(net)}${net.sites.length === 1 ? "" : "s"} heard`,
      `${net.heard} channel${net.heard === 1 ? "" : "s"}`,
      net.radios.length ? `by ${net.radios.join(", ")}` : "", ...(net.security || [])].filter(Boolean).join(" · "), "muted small"));
    part.append(head);
    if (net.gaps) part.append(el("div", `${net.gaps} announced channel${net.gaps === 1 ? "" : "s"} that no radio covers yet.`, "warn-text small"));
    for (const d of net.numbers?.disputed || []) {
      part.append(el("div", `Channel ${d.channel} is said to be on ${d.hz.map((f) => mhz(f, 5)).join(" and on ")} MHz. The surest one is used.`, "warn-text small"));
    }
    if (net.numbers?.named) part.append(el("div", numbersLine(net.numbers), "muted small"));
    if (net.sites.length > 1) part.append(siteTable(net));
    const own = numbered(net);
    part.append(channelTable(["MHz", ...(own ? ["Number"] : []), "Role", unit(net) === "site" ? "Site" : "Cell", "Heard by", "Use", "Encryption", "Last"],
      net.channels.map((c) => [place(c), ...(own ? [number(c)] : []), role(c), siteName(net, c.site), who(c), use(c), encryption(c.encryption), c.state === "heard" ? sdrbox.when(c.last) : ""]),
      `Channels of ${net.system.toUpperCase()} ${net.id}`));
    return part;
  }

  // Paired boxes whose messages are kept here (the Fleet page): their radios beside ours.
  function boxChoice(res) {
    const pick = $("box"), names = res.boxes, had = [...pick.options].slice(2).map((o) => o.value);
    if (names.join() !== had.join()) {
      const before = pick.value;
      pick.replaceChildren(...[["", "This box"], ["*", "All boxes"], ...names.map((n) => [n, n])].map(([value, text]) => new Option(text, value)));
      pick.value = before === "*" || names.includes(before) ? before : "";
    }
    pick.hidden = !names.length;
    const lost = res.without_details, text = [];
    if (res.box) text.push(res.box === "*" ? "The name of the box stands before its radio." : `What ${res.box} heard.`, "The radios above are planned from what this box heard.");
    if (lost) text.push(`${lost} result${lost === 1 ? "" : "s"} came without details, too long to hand over, so something may be missing here. From version 0.25.0 on a box hands over four times as much.`);
    $("from").textContent = text.join(" ");
    $("from").hidden = !text.length;
  }

  function drawNetworks(res) {
    boxChoice(res);
    const all = res.networks.length + res.others.length;
    $("count").textContent = res.networks.length ? `${res.networks.length} heard or announced${res.capped ? ", not everything is shown" : ""}` : "";
    $("empty").textContent = !res.store ? "The message store is off (--no-store): results are not kept."
      : all ? "" : res.box ? "Nothing heard in this period." : res.watch ? "Nothing found yet. The radios are searching." : "Nothing heard in this period. Pick radios and bands and start watching.";
    $("empty").hidden = !$("empty").textContent;
    const parts = res.networks.map(network);
    if (res.others.length) {
      const part = el("div", null, "job", "margin:0 0 8px");
      part.append(el("b", "Channels that name no network"), channelTable(["MHz", "System", "Heard by", "Use", "Encryption", "Last"],
        res.others.map((c) => [place(c), c.system.toUpperCase(), who(c), use(c), encryption(c.encryption), sdrbox.when(c.last)]), "Channels without a network"));
      parts.push(part);
    }
    $("nets").replaceChildren(...parts);
  }

  // -- over days ---------------------------------------------------------------------------

  const SITES = 40, ROW = 34, DAY = 86400;
  let past = null, pastAt = 0, pastWidth = 0;
  const svg = (tag, attrs) => {
    const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    return e;
  };
  const date = (t, options) => new Date(t * 1000).toLocaleDateString(undefined, options || {day: "numeric", month: "short"});
  const mean = (list) => { const x = list.filter((v) => v != null); return x.length ? x.reduce((a, b) => a + b, 0) / x.length : null; };
  const pastName = (net, s) => (s.id == null ? `${mhz(s.frequency_hz)} MHz` : siteWord(net, s.id));
  const netName = (net) => `${net.system.toUpperCase()} ${net.id || "channels that name no network"}`;

  // A time box in words. A day is named by its middle: the box may live in another time zone.
  function boxName(k) {
    const start = past.starts[k], end = past.starts[k + 1] ?? past.until;
    const day = date(Math.min(start + DAY / 2, end - 1), {weekday: "short", day: "numeric", month: "short"});
    if (past.step_h >= 168) return `${date(start)} to ${date(end - 1)}`;
    const clock = (t) => new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    return past.step_h >= 24 ? day : `${date(start, {weekday: "short", day: "numeric", month: "short"})}, ${clock(start)} to ${clock(end)}`;
  }

  function boxText(s, k) {
    if (s.load[k] == null) return "no radio listened";
    if (!s.heard[k]) return "not heard, though a radio listened";
    return `${percent(s.load[k])} of its time slots in use` + (s.heard[k] < 1 ? `, heard in ${percent(s.heard[k])} of the hours listened` : "");
  }

  // One site: a column per time box, a dotted line where it was silent, nothing where nobody listened.
  function pastRow(net, s, full, width) {
    const n = past.starts.length, step = width / n, bar = Math.min(24, step - (step > 6 ? 2 : 1)), base = ROW - 2;
    const pic = svg("svg", {width, height: ROW, viewBox: `0 0 ${width} ${ROW}`, tabindex: 0, role: "img", style: "display:block;touch-action:pan-y"});
    pic.setAttribute("aria-label", `${netName(net)}, ${pastName(net, s)}: ${s.mean_load == null ? "nobody listened" : `on average ${percent(s.mean_load)} in use`}. Arrow keys read each time.`);
    const mark = svg("rect", {y: 0, width: step, height: ROW, style: "fill:var(--line)", visibility: "hidden"});
    let bars = "", line = "", silent = "";
    s.load.forEach((load, k) => {
      if (load == null) return;
      const x = k * step;
      if (!s.heard[k]) { silent += `M${x.toFixed(1)} ${base}h${step.toFixed(1)}`; return; }
      line += `M${x.toFixed(1)} ${base}h${step.toFixed(1)}`;
      const h = Math.min(1, load / full) * (base - 2), r = Math.min(3, bar / 2, h), left = x + (step - bar) / 2;
      if (h >= 0.5) bars += `M${left.toFixed(1)} ${base}v${(r - h).toFixed(1)}q0 ${-r.toFixed(1)} ${r.toFixed(1)} ${-r.toFixed(1)}h${(bar - 2 * r).toFixed(1)}q${r.toFixed(1)} 0 ${r.toFixed(1)} ${r.toFixed(1)}v${(h - r).toFixed(1)}z`;
    });
    pic.append(mark, svg("path", {d: bars, style: "fill:var(--accent)"}), svg("path", {d: line, style: "stroke:var(--muted);stroke-width:1"}),
      svg("path", {d: silent, style: "stroke:var(--warn);stroke-width:2;stroke-dasharray:2 3"}));
    let at = -1;
    const read = (k) => {
      at = k;
      mark.setAttribute("x", k * step);
      mark.setAttribute("visibility", "visible");
      const tip = $("tip"), frame = $("past").getBoundingClientRect(), own = pic.getBoundingClientRect();
      tip.replaceChildren(el("b", pastName(net, s)), el("div", boxName(k), "muted"), el("div", boxText(s, k)));
      tip.hidden = false;
      const x = own.left - frame.left + (k + 0.5) * step;
      tip.style.left = `${Math.max(0, Math.min(x + 12, frame.width - tip.offsetWidth - 2))}px`;
      tip.style.top = `${own.bottom - frame.top + 4}px`;
    };
    const leave = () => { mark.setAttribute("visibility", "hidden"); $("tip").hidden = true; };
    const under = (e) => read(Math.max(0, Math.min(n - 1, Math.floor((e.clientX - pic.getBoundingClientRect().left) / step))));
    pic.addEventListener("pointermove", under);
    pic.addEventListener("pointerdown", under);
    pic.addEventListener("pointerleave", leave);
    pic.addEventListener("focus", () => { if (pic.matches(":focus-visible")) read(at < 0 ? n - 1 : at); });
    pic.addEventListener("blur", leave);
    pic.addEventListener("keydown", (e) => {
      const to = {ArrowLeft: at - 1, ArrowRight: at + 1, Home: 0, End: n - 1}[e.key];
      if (to == null) return;
      e.preventDefault();
      read(Math.max(0, Math.min(n - 1, to)));
    });
    return pic;
  }

  // The days (or weeks, or months) under the columns, as many as fit.
  function pastAxis(width) {
    const n = past.starts.length, step = width / n;
    const unit = past.step_h >= 168 ? (d) => d.getMonth() : past.step_h >= 24 ? (d) => (d.getDay() === 1 ? d.getTime() : -1) : (d) => d.getDate();
    const marks = past.starts.map((t, k) => [k, unit(new Date((t + (past.step_h >= 24 ? DAY / 2 : 0)) * 1000))])
      .filter(([k, u], i, all) => u !== -1 && k && u !== all[i - 1][1]);
    const every = Math.ceil(marks.length / Math.max(1, Math.floor(width / 64)));
    const row = el("div", null, "muted small", "position:relative;height:18px");
    for (const [k] of marks.filter((_, i) => i % every === 0)) {
      const x = k * step;
      if (x > width - 44) continue;
      // A translated date can exceed the spacing estimate. Let the gap
      // shrink to fit the actual label even before the next resize redraw.
      const tick = el("span", null, null, "position:absolute;inset:0;display:flex");
      const label = date(past.starts[k] + (past.step_h >= 24 ? DAY / 2 : 0));
      tick.append(el("span", null, null, `flex:0 1 ${100 * k / n}%`),
        el("span", label, null, "flex:none;border-left:1px solid var(--line);padding-left:3px;white-space:nowrap"));
      row.append(tick);
    }
    return row;
  }

  function pastNetwork(net, full, width) {
    const part = el("div", null, "job", "margin:0 0 8px"), busiest = Math.max(...net.by_hour.map((x) => x || 0)), at = net.by_hour.indexOf(busiest);
    const hour = (h) => `${String(h % 24).padStart(2, "0")}:00`;
    part.append(el("b", netName(net)), " ", el("span", busiest ? `busiest from ${hour(at)} to ${hour(at + 1)}, on average` : "", "muted small"));
    const grid = el("div", null, "nw-days", "display:grid;grid-template-columns:130px minmax(0,1fr);gap:6px 10px;align-items:end;margin-top:6px");
    for (const s of net.sites.slice(0, SITES)) {
      const label = el("div", null, "small", "line-height:1.3"), name = el("div", pastName(net, s) + " ");
      if (s.state !== "heard") {
        const tag = el("span", s.state, `tag ${s.state === "new" ? "ok" : "warn"}`);
        tag.title = s.state === "new" ? `first heard ${sdrbox.when(s.first)}` : `not heard since ${sdrbox.when(s.last)}, though radios listened`;
        name.append(tag);
      }
      label.append(name, el("div", s.mean_load == null ? "" : `${percent(s.mean_load)} in use`, "muted"));
      grid.append(label, pastRow(net, s, full, width));
    }
    grid.append(el("span"), pastAxis(width));
    part.append(grid);
    if (net.sites.length > SITES) part.append(el("div", `${net.sites.length - SITES} more are in the table.`, "muted small"));
    return part;
  }

  function pastLegend(full) {
    const row = el("div", null, "muted small", "display:flex;flex-wrap:wrap;gap:4px 14px;margin:0 0 8px");
    const key = (css, text) => { const item = el("span", null, null, "display:inline-flex;align-items:center;gap:5px"); item.append(el("span", null, null, css), text); return item; };
    row.append(key("width:8px;height:12px;border-radius:3px 3px 0 0;background:var(--accent)", `time slots in use, full height is ${percent(full)}`),
      key("width:18px;height:0;border-top:2px dotted var(--warn)", "not heard, though a radio listened"), "Blank: no radio listened.");
    return row;
  }

  function drawPast() {
    if (!past) return;
    const nets = past.networks, width = Math.max(120, ($("past").clientWidth || 640) - 142 - 22);
    pastWidth = $("past").clientWidth;
    $("past-empty").textContent = past.note || (!past.store ? "The message store is off (--no-store): no history is kept."
      : nets.length ? (past.since > past.starts[0] + 3600 * past.step_h ? `Kept since ${sdrbox.when(past.since)}. ` : "") + (past.capped ? "Only the channels heard most often are shown." : "")
        : "Nothing kept yet. Each hour is added some minutes after it ended.");
    $("past-empty").hidden = !$("past-empty").textContent;
    $("past-table").hidden = !nets.length;
    $("tip").hidden = true;
    const top = Math.max(0, ...nets.flatMap((n) => n.sites.flatMap((s) => s.load.map((x) => x || 0))));
    const full = [0.05, 0.1, 0.25, 0.5].find((x) => x >= top) || 1;
    $("past-rows").replaceChildren(...(nets.length ? [pastLegend(full)] : []), ...nets.map((n) => pastNetwork(n, full, width)));
    sdrbox.table($("past-sites"), ["Network", "Cell or site", "MHz", "Channels", "In use", "Busiest", "Heard", "First heard", "Last heard"],
      nets.flatMap((n) => n.sites.map((s) => {
        const most = Math.max(...s.load.map((x) => x ?? -1)), k = s.load.indexOf(most);
        return [netName(n), pastName(n, s), s.frequency_hz ? mhz(s.frequency_hz, 5) : "", s.channels, percent(s.mean_load),
          most > 0 ? `${percent(most)}, ${boxName(k)}` : "", percent(mean(s.heard)), sdrbox.when(s.first), sdrbox.when(s.last)];
      })));
  }

  async function loadPast() {
    pastAt = Date.now();
    const r = await api("/api/netwatch/history?" + new URLSearchParams({days: $("days").value}));
    if (!r.ok) return;
    past = await r.json();
    drawPast();
  }

  // -- load and act -------------------------------------------------------------------------

  const asked = () => new URLSearchParams({hours: $("hours").value, ...($("box").value ? {box: $("box").value} : {})}).toString();

  // The box has left the fleet, or what it sent cannot be read: say so, and show our own.
  async function refused(r) {
    const why = (await r.json().catch(() => ({}))).detail || `error ${r.status}`;
    $("box").value = "";
    $("err").textContent = `${why[0].toUpperCase()}${why.slice(1)}. Shown is what this box heard.`;
    $("err").hidden = false;
    await load();
  }

  async function load() {
    last = Date.now();
    const ask = asked(), r = await api("/api/netwatch?" + ask);
    if (ask !== asked()) return;  // another choice meanwhile: its answer is on the way
    if (!r.ok) {
      if ($("box").value) await refused(r);
      return;
    }
    const res = await r.json();
    if (ask !== asked()) return;
    state = res;
    $("nets").removeAttribute("aria-busy");
    $("notes").textContent = state.notes.join(" ");
    choices(state);
    controls();
    drawWatch();
    drawNetworks(state);
  }

  async function act(button, label, path, json) {
    busy = true;
    $("err").hidden = true;
    const done = sdrbox.running($(button), label);
    controls();
    try {
      const r = await api("/api/netwatch/" + path, {method: "POST", json});
      const res = await r.json();
      if (!r.ok) throw new Error(res.detail || r.statusText);
      return res;
    } catch (error) {
      if (error.message !== "login required") { $("err").textContent = error.message; $("err").hidden = false; }
      return null;
    } finally {
      busy = false;
      done();
      controls();
    }
  }

  const ask = () => ({radios: picked("radios"), bands: picked("bands"), dwell: Number($("dwell").value) || undefined, follow: $("follow").checked});
  $("start").onclick = async () => {
    const res = await act("start", "Starting", "start", ask());
    if (res) { preview = null; touched = false; }
    await load();
  };
  $("plan").onclick = async () => {
    preview = await act("plan", "Planning", "plan", ask());
    if (state) drawWatch();
  };
  $("stop").onclick = async () => {
    const chosen = ask();
    if (await act("stop", "Stopping", "stop")) { preview = null; touched = chosen.radios.length > 0; }
    await load();
  };
  // The first look at another box reads its whole day, which takes a small computer some seconds.
  $("hours").onchange = $("box").onchange = () => {
    $("nets").setAttribute("aria-busy", "true");
    $("count").textContent = "reading…";
    $("err").hidden = true;
    return load();
  };
  $("days").onchange = loadPast;
  $("follow").onchange = () => { touched = true; };
  sdrboxResized(() => { if ($("past").clientWidth !== pastWidth) drawPast(); }).observe($("past"));
  sdrbox.panels.push({render() {
    const asks = [];
    if (Date.now() - last > 15000) asks.push(load());
    if (Date.now() - pastAt > 300000) asks.push(loadPast());  // an hour is added at a time
    return asks.length ? Promise.all(asks) : undefined;
  }});
})();
