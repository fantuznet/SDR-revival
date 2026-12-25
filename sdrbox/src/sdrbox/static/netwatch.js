// Networks across radios: several radios watch DMR and TETRA networks together
// (sdrbox/netwatch.py). Pick radios and bands, see which radio stays on a control
// channel and which one follows or searches, and read one view per network: its
// cells or sites, the channels, who hears each of them, and what nobody hears.
// Receive only, never voice, messages or who is talking.
(() => {
  const {api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Networks across radios <span class="sub">DMR and TETRA, several radios share the work, receive only</span></h2>
    <div class="card" id="nw-card" style="overflow-wrap:anywhere">
      <div class="muted small">Some radios stay on the control channels. The others follow the channels those hand out,
        visit neighbour cells and sites, and search the rest of the bands. The plan changes as the networks show more.</div>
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
      </div>
      <div class="empty" id="nw-empty"></div>
      <div id="nw-nets"></div>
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
    boxes("bands", res.bands.map((b) => ({value: b.id, text: b.label, on: b.on})));
    if (!$("dwell").value) $("dwell").value = res.watch ? res.watch.dwell : res.defaults.dwell;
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
    ].map((t) => el("div", t, "warn-text")));
  }

  // -- the networks ---------------------------------------------------------------------

  function who(c) {
    if (c.state === "heard") return c.radios.map((r) => r.device + (r.level_db == null ? "" : ` ${Math.round(r.level_db)} dB`)).join(", ");
    if (c.state === "covered") return `not heard, ${c.looked.device} listened at ${sdrbox.when(c.looked.time)}`;
    return c.state === "no frequency" ? "its frequency was not announced yet" : "no radio covers it yet";
  }

  function encryption(text) {
    if (!text || text === "unknown") return "";
    const dot = el("span", null, "dot " + (text.startsWith("clear") ? "ok" : /^(signalling|encrypted)/.test(text) ? "fail" : "warn"));
    return [dot, text.replace(/:.*/, "")];
  }

  function use(c) {
    if (c.traffic_share != null) return `${Math.round(c.traffic_share * 100)} % traffic`;
    const total = {};
    for (const slot of Object.values(c.calls || {})) for (const [kind, s] of Object.entries(slot)) total[kind] = (total[kind] || 0) + s;
    return Object.entries(total).map(([kind, s]) => `${kind} ${span(Math.max(1, s))}`).join(", ");
  }

  function siteName(net, id) {
    if (id == null) return "";
    const site = net.sites.find((s) => s.id === id) || {};
    if (net.system === "dmr") return `site ${id}` + (site.online === false ? ", offline" : "");
    return `cell ${mhz(id)}` + (site.location_area == null ? "" : `, area ${site.location_area}`);
  }

  function role(c) {
    const text = (c.role === "control" ? "control" : "traffic") + (c.neighbour ? ", neighbour" : "");
    return text + (c.handed_out ? `, handed out ${c.handed_out} times` : "");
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
    const heard = net.sites.filter((s) => s.heard).length, unit = net.system === "dmr" ? "site" : "cell";
    head.append(el("b", `${net.system.toUpperCase()} ${net.id}`), " ", el("span", [net.country,
      `${heard} of ${net.sites.length} known ${unit}${net.sites.length === 1 ? "" : "s"} heard`,
      `${net.heard} channel${net.heard === 1 ? "" : "s"}`,
      net.radios.length ? `by ${net.radios.join(", ")}` : "", ...(net.security || [])].filter(Boolean).join(" · "), "muted small"));
    part.append(head);
    if (net.gaps) part.append(el("div", `${net.gaps} announced channel${net.gaps === 1 ? "" : "s"} that no radio covers yet.`, "warn-text small"));
    part.append(channelTable(["MHz", "Role", net.system === "dmr" ? "Site" : "Cell", "Heard by", "Use", "Encryption", "Last"],
      net.channels.map((c) => [place(c), role(c), siteName(net, c.site), who(c), use(c), encryption(c.encryption), c.state === "heard" ? sdrbox.when(c.last) : ""]),
      `Channels of ${net.system.toUpperCase()} ${net.id}`));
    return part;
  }

  function drawNetworks(res) {
    const all = res.networks.length + res.others.length;
    $("count").textContent = res.networks.length ? `${res.networks.length} heard or announced${res.capped ? ", not everything is shown" : ""}` : "";
    $("empty").textContent = !res.store ? "The message store is off (--no-store): results are not kept."
      : all ? "" : res.watch ? "Nothing found yet. The radios are searching." : "Nothing heard in this period. Pick radios and bands and start watching.";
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

  // -- load and act -------------------------------------------------------------------------

  async function load() {
    last = Date.now();
    const r = await api("/api/netwatch?" + new URLSearchParams({hours: $("hours").value}));
    if (!r.ok) return;
    state = await r.json();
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

  const ask = () => ({radios: picked("radios"), bands: picked("bands"), dwell: Number($("dwell").value) || undefined});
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
  $("hours").onchange = load;
  sdrbox.panels.push({render() { if (Date.now() - last > 15000) return load(); }});
})();
