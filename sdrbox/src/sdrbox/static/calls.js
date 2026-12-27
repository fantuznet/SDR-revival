// Clear calls panel: record the DMR and TETRA calls and texts that are not encrypted.
// The box decides what may be opened (sdrdsp calls, docs/clear-traffic.md). This
// page starts recordings, switches test mode on for some hours, and says at the
// top when channels outside the amateur bands are open. The permanent switch is
// only shown: its file belongs to the administrator of the box.
(() => {
  const {when} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Clear calls <span class="sub">record DMR and TETRA calls and text messages that are not encrypted</span></h2>
    <div class="card" id="calls-card" style="overflow-wrap:anywhere">
      <div id="calls-open"></div>
      <div class="muted small">Encrypted calls and texts are never kept, and radio and talkgroup numbers are not read.
        Calls on the amateur bands can be recorded at any time, other channels only when the box was opened for them.</div>
      <div style="display:grid;gap:8px;grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr));margin:8px 0 10px">
        <div class="job" style="margin:0">
          <b class="small">Record</b> <span class="muted small">up to 16 channels in one slice of the band, a TETRA carrier counts as two</span>
          <div class="row" style="flex-wrap:wrap">
            <select id="calls-radio" style="flex:1 1 120px;max-width:100%" aria-label="Radio that records"></select>
            <select id="calls-system" style="flex:none" aria-label="System of the channels"><option value="dmr">DMR</option><option value="tetra">TETRA</option></select>
            <input id="calls-channels" type="text" maxlength="600" style="flex:2 1 160px;min-width:0" aria-label="Channels to record"
              placeholder="438.5125M, 438.7M" title="Frequencies with commas between them. To record both systems at once, write dmr: or tetra: before a frequency">
          </div>
          <div class="row small" style="flex-wrap:wrap">
            <label>Run <select id="calls-duration">
              <option value="">Until stopped</option><option value="60">1 min</option>
              <option value="300">5 min</option><option value="900">15 min</option>
              <option value="custom">Custom</option></select></label>
            <label id="calls-custom" hidden><input id="calls-seconds" style="width:85px" type="number" step="any" min="0" value="60" aria-label="Recording duration in seconds"> s</label>
            <label><input type="checkbox" id="calls-defer"> Make audio later</label>
          </div>
          <details id="calls-options" class="small">
            <summary>Sample rate and gain</summary>
            <div class="row" style="flex-wrap:wrap">
              <label>Rate <input id="calls-rate" style="width:95px" maxlength="24" placeholder="Auto" title="Samples per second, e.g. 1.024M or 3M"></label>
              <label>Gain <input id="calls-gain" style="width:85px" type="number" step="any" placeholder="Default"></label>
            </div>
            <div class="muted">Use the lowest supported rate that fits the channels. Airspy gain is a step from 0 to 21.</div>
          </details>
          <div class="row" style="flex-wrap:wrap">
            <button id="calls-check" disabled>Check</button>
            <button class="primary" id="calls-start" disabled>Record</button><button id="calls-stop" disabled>Stop all</button>
          </div>
          <div class="small" id="calls-preview" role="status"></div>
          <div class="muted small">Check leaves the radio alone. A timed run never extends test permission. Make audio later keeps the speech code for playback on demand.</div>
          <div class="muted small" style="margin-top:6px"><b>Record</b> takes the radio over from the job it runs now.</div>
          <div class="muted small" id="calls-silent" hidden>There is no voice decoder for Windows yet. Calls are recorded here and their quality is
            measured, but they cannot be heard. Text messages can be read.</div>
          <div class="small" id="calls-live"></div>
        </div>
        <div class="job" style="margin:0">
          <b class="small">Outside the amateur bands</b>
          <div class="small" id="calls-law"></div>
          <details id="calls-more"><summary class="small">Test mode</summary>
            <div class="muted small" style="margin:6px 0">Opens other channels for some hours, to check that a new station decodes
              correctly. It ends by itself, and its recordings are deleted after 3 days. Your name and reason are written into each of them.</div>
            <div class="row" style="flex-wrap:wrap">
              <input id="calls-who" type="text" maxlength="200" style="flex:1 1 120px;min-width:0" placeholder="Name or call sign" aria-label="Who answers for it">
              <select id="calls-hours" aria-label="How long" style="flex:none"><option value="1">1 hour</option><option value="2" selected>2 hours</option><option value="6">6 hours</option><option value="24">24 hours</option></select>
            </div>
            <div class="row"><input id="calls-reason" type="text" maxlength="200" style="flex:1;min-width:0" placeholder="Why listening is allowed" aria-label="Why listening is allowed"></div>
            <div class="row"><input id="calls-only" type="text" maxlength="600" style="flex:1;min-width:0" placeholder="Only these channels (empty: all)" aria-label="Channels that test mode opens"></div>
            <div class="row"><button id="calls-test">Start test mode</button></div>
            <div class="muted small" id="calls-by-hand" hidden></div>
          </details>
          <div class="muted small" id="calls-switch" style="margin-top:6px"></div>
        </div>
      </div>
      <div id="calls-error" role="alert" class="err small" hidden></div>
      <h3>Recorded calls <span class="sub" id="calls-count"></span></h3>
      <div class="muted small" id="calls-sound"></div>
      <audio id="calls-player" controls preload="none" hidden style="width:100%;margin:6px 0"></audio>
      <div class="small" id="calls-playing" role="status"></div>
      <div class="empty" id="calls-empty"></div>
      <div style="max-height:320px;overflow:auto;white-space:nowrap"><table id="calls-list" aria-label="Recorded calls"></table></div>
      <div id="calls-written" hidden>
        <h3>Text messages</h3>
        <ul id="calls-texts" aria-label="Text messages" style="max-height:320px;overflow:auto;margin:0;padding:0;list-style:none"></ul>
      </div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("calls-" + id);
  const LIVE = ["running", "starting", "restarting"];
  let state = null, last = 0, shown = "";

  async function request(path, options) {
    const r = await sdrbox.api("/api/calls" + path, options);
    const result = await r.json();
    if (!r.ok) throw new Error(typeof result.detail === "string" ? result.detail : r.statusText);
    return result;
  }

  async function act(button, label, work) {
    $("error").hidden = true;
    const done = sdrbox.running(button, label);
    try { await work(); } catch (error) {
      if (error.message !== "login required") { $("error").textContent = error.message; $("error").hidden = false; }
    } finally { done(); }
    await load();
  }

  const mhz = (f) => (f / 1e6).toFixed(5);
  const el = (tag, text, name) => Object.assign(document.createElement(tag), {textContent: text, className: name || ""});
  function button(text, label, work) {
    const b = el("button", text, "small");
    b.setAttribute("aria-label", label);
    b.onclick = () => work(b);
    return b;
  }
  const name = (system) => (system || "dmr").toUpperCase();
  const length = (s) => (s < 60 ? s.toFixed(1) + " s" : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`);

  // The share of wrong bits, against the 5 % at which makers state a radio's sensitivity.
  function quality(c) {
    const wrong = c.error_rate * 100;
    const dot = el("span", "", "dot " + (wrong < 1 ? "ok" : wrong < 5 ? "warn" : "fail"));
    const text = `${wrong < 0.05 ? "0" : wrong.toFixed(1)} % wrong bits`;
    return [dot, text + (c.missed_s ? `, ${c.missed_s} s missing` : "")];
  }

  const which = (g) => (g.channels.length ? g.channels.map((f) => mhz(f)).join(", ") + " MHz" : "all channels");

  function opened(open) {
    const notes = [];
    if (open?.test) {
      const n = el("div", `Test mode is on until ${when(open.test.until)} for ${which(open.test)}. ${open.test.who}: ${open.test.reason} `, "note warn");
      n.id = "calls-test-on";
      n.append(button("End test mode", "End test mode", (b) => act(b, "Ending", () => request("/test/stop", {method: "POST"}))));
      notes.push(n);
    }
    if (open?.permanent) {
      notes.push(el("div", `The permanent switch is on for ${which(open.permanent)}. ${open.permanent.who}: ${open.permanent.reason}`, "note warn"));
    }
    if (open?.trouble) notes.push(el("div", open.trouble, "note fail"));
    $("open").replaceChildren(...notes);
    const t = state.terminal;
    $("switch").replaceChildren(...(open?.permanent ? [`To turn the permanent switch off, ${t.open} and type: `, el("code", t.switch_off)]
      : [`To open channels permanently, ${t.open} and type this (without its options it asks for them): `, el("code", t.switch_on)]));
  }

  function job(r) {
    const row = document.createElement("div"), said = state.latest[r.station];
    row.append(el("span", "", "dot " + (r.state === "running" ? "ok" : r.state === "failed" ? "fail" : "warn")),
      `${r.station} · ${r.channels.length} channel${r.channels.length === 1 ? "" : "s"} · ${r.state}`);
    for (const c of said ? said.channels || [] : []) {
      row.append(el("div", `${name(c.system)} ${mhz(c.frequency_hz)} MHz: ${length(c.speech_s)} of speech` +
        (c.encrypted ? `, ${c.encrypted} encrypted call${c.encrypted === 1 ? "" : "s"} left out` : "") +
        (c.unconfirmed ? `, ${c.unconfirmed} not confirmed as clear` : "") +
        (c.closed_data ? `, ${c.closed_data} data message${c.closed_data === 1 ? "" : "s"} not opened` : ""), "muted"));
    }
    if (r.seconds || r.no_sound) row.append(el("div", [r.seconds && ("Limit " + length(r.seconds)),
      r.no_sound && "Audio deferred"].filter(Boolean).join(" · "), "muted"));
    if (said && said.input_s != null) {
      const pace = said.processing_s > 0 ? (said.input_s / said.processing_s).toFixed(2) + "× real time" : "";
      const details = [said.final ? "Final" : "Last report", said.rate && (said.rate / 1e6 + " MS/s"),
        length(said.input_s) + " processed", pace, length(said.cpu_s) + " CPU",
        "queue " + said.queue + "/" + said.queue_limit + " (peak " + said.peak_queue + ")",
        said.kept + " saved", said.at_risk + " possibly incomplete"];
      row.append(el("div", details.filter(Boolean).join(" · "), "muted"));
      if (said.overflows || said.gaps || said.left_out) {
        row.append(el("div", length(said.dropped_s) + " dropped by the computer · " + said.overflows +
          " radio overflows · " + said.gaps + " gaps", "warn-text"));
      }
      if (said.left_out || said.processing_s > said.input_s) {
        row.append(el("div", "Try fewer channels, a lower sample rate or deferred audio.", "warn-text"));
      }
    } else if (said && said.left_out) row.append(el("div", "The recorder dropped some samples.", "warn-text"));
    if (said && said.why) row.append(el("div", said.why, "warn-text"));
    return row;
  }

  async function play(c, b) {
    const path = "/sound/" + c.id;
    await act(b, "Making sound", async () => {
      if (!c.sound) await request(path, {method: "POST"});
      const player = $("player");
      player.hidden = false;
      player.src = "/api/calls" + path;
      $("playing").textContent = `${name(c.system)} ${mhz(c.frequency_hz)} MHz, ${when(c.start, {seconds: true})}, ${length(c.seconds)}`;
      await player.play().catch(() => {});  // a browser may want a second click
    });
  }

  function remove(c, b) {
    if (!b.dataset.sure) {
      b.dataset.sure = "1";
      b.textContent = "Click again";
      setTimeout(() => { delete b.dataset.sure; b.textContent = "Delete"; }, 4000);
      return;
    }
    act(b, "Deleting", () => request("/delete", {method: "POST", json: {ids: [c.id]}}));
  }

  function allowedBy(c) {
    const by = el("span", {amateur: "amateur band", test: "test mode", permanent: "permanent switch"}[c.allowed.kind] || c.allowed.kind);
    if (c.allowed.who) by.title = `${c.allowed.who}: ${c.allowed.reason}`;
    return by;
  }

  function written(c) {
    const row = el("li", "", "job"), about = el("div", `${when(c.start, {seconds: true})} · ${name(c.system)} ${mhz(c.frequency_hz)} MHz` +
      (c.slot ? `, slot ${c.slot}` : "") + " · ", "muted small");
    const text = el("div", c.text ?? "Needs a dashboard with a login to be read.", c.text ? "" : "muted");
    text.style.whiteSpace = "pre-wrap";
    about.append(allowedBy(c), " ", button("Delete", `Delete the text message on ${mhz(c.frequency_hz)} MHz, ${when(c.start)}`, (b) => remove(c, b)));
    row.append(text, about);
    return row;
  }

  function list(all, decoders) {
    const key = JSON.stringify([all, decoders, state.private]);
    if (key === shown) return;  // leaves the buttons alone while somebody is using them
    shown = key;
    const calls = all.filter((c) => c.kind !== "text"), texts = all.filter((c) => c.kind === "text");
    $("written").hidden = !texts.length;
    $("texts").replaceChildren(...texts.map(written));
    sdrbox.table($("list"), ["When", "System", "MHz", "Slot", "Colour", "Length", "Quality", "Allowed by", ""], calls.map((c) => {
      const what = `${mhz(c.frequency_hz)} MHz, ${when(c.start)}`;
      const p = button("Play", `Play the call on ${what}`, (b) => play(c, b));
      p.disabled = !c.sound && !decoders[c.system];
      p.title = p.disabled ? `No voice decoder for ${name(c.system)} is installed` : "";
      if (c.allowed.kind !== "amateur" && !state.private) { p.disabled = true; p.title = "Needs a dashboard with a login"; }
      const stamp = c.capture_start == null ? when(c.start, {seconds: true}) :
        "Captured " + when(c.capture_start, {seconds: true}) + " · replayed " + when(c.start, {seconds: true});
      return [stamp, name(c.system), mhz(c.frequency_hz), c.slot || "", c.colour_code ?? "?", length(c.seconds), quality(c), allowedBy(c),
        [p, " ", button("Delete", `Delete the call on ${what}`, (b) => remove(c, b))]];
    }));
  }

  function show(res) {
    state = res;
    const open = res.allowed, decoders = open?.voice_decoders || {};
    const missing = ["dmr", "tetra"].filter((s) => !decoders[s]);
    opened(open);
    const radios = res.receivers;
    if (document.activeElement !== $("radio")) {
      const before = $("radio").value;
      $("radio").replaceChildren(...(radios.length ? radios.map((r) => {
        const o = new Option(r.device + (r.ok ? "" : " · " + r.why), r.device);
        o.disabled = !r.ok;
        return o;
      }) : [new Option("no radios configured", "")]));
      const pick = radios.find((r) => r.ok && r.device === before) || radios.find((r) => r.ok);
      $("radio").value = pick ? pick.device : "";
    }
    $("check").disabled = $("start").disabled = !radios.some((r) => r.ok);
    $("stop").disabled = !res.running.some((r) => LIVE.includes(r.state));
    $("live").replaceChildren(...(res.running.length ? res.running.map(job) : ["Nothing is being recorded."]));
    const law = el("span", "Listening to other services is an offence in many countries, also when they are not encrypted. ");
    $("law").replaceChildren(law, ...res.notes.map((n) => el("p", n, "muted")));
    $("test").disabled = $("who").disabled = $("reason").disabled = $("only").disabled = $("hours").disabled = !res.private;
    $("test").title = res.private ? "" : "Needs a dashboard with a login";
    $("by-hand").hidden = res.private;
    $("by-hand").replaceChildren(`This dashboard has no login. To start test mode without one, ${res.terminal.open} and type this (without its options it asks for them): `,
      el("code", res.terminal.test));
    $("silent").hidden = !res.voice_none || !missing.length;
    $("count").textContent = res.total ? `${res.total} calls and texts${res.total > res.calls.length ? `, the newest ${res.calls.length} shown` : ""} · ${(res.bytes / 1e6).toFixed(1)} MB` : "";
    const speech = res.calls.some((c) => c.kind !== "text");
    $("sound").textContent = res.trouble ? res.trouble : !missing.length || res.voice_none ? "" :
      `No voice decoder for ${missing.map(name).join(" and ")} is installed, so these calls are recorded and measured but not heard.` +
      (res.voice_script ? ` On the box: ${missing.map((s) => `sudo ${res.voice_script} ${s}`).join(" and ")}` : "");
    $("empty").textContent = speech ? "" : "No calls yet. Name the output of a repeater near you, or a TETRA carrier, and press Record.";
    list(res.calls, decoders);
  }

  // A job that was just started has something to say after a second or two. On a box where
  // nothing else happens no change is pushed then, so this asks by itself, for a minute.
  const silent = () => state && state.running.some((r) => LIVE.includes(r.state) && !state.latest[r.station]);
  let soon = 0, asked = 0;
  async function load() {
    last = Date.now();
    clearTimeout(soon);
    try { show(await request("")); } catch (error) { if (error.message !== "login required") console.error(error); }
    asked = silent() ? asked + 1 : 0;
    clearTimeout(soon);
    if (asked && asked <= 24) soon = setTimeout(load, 2500);
  }

  // A frequency without a system before it is of the one that is chosen.
  const channels = () => $("channels").value.split(/[,;]/).map((c) => c.trim()).filter(Boolean)
    .map((c) => (c.includes(":") ? c : `${$("system").value}:${c}`));
  const clearPlan = () => { $("preview").textContent = ""; };
  for (const id of ["radio", "system", "channels", "duration", "seconds", "rate", "gain", "defer"]) {
    $(id).addEventListener("input", clearPlan);
  }
  $("duration").onchange = () => { $("custom").hidden = $("duration").value !== "custom"; };
  $("channels").addEventListener("paste", (event) => {
    const text = event.clipboardData?.getData("text/plain");
    if (!text || !/[\r\n]/.test(text)) return;
    event.preventDefault();
    const field = $("channels"), value = text.trim().replace(/[\r\n]+/g, ", ");
    if (value.length + field.value.length - field.selectionEnd + field.selectionStart > field.maxLength) {
      $("preview").textContent = "Too many characters. Paste a shorter list.";
      return;
    }
    field.setRangeText(value, field.selectionStart, field.selectionEnd, "end");
    clearPlan();
  });
  // Links from the two monitors only populate the form. No change of permission or radio.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-call-channel]");
    if (!link || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    const picked = link.dataset.callChannel;
    if (!/^(dmr|tetra):[0-9]{7,10}$/.test(picked)) return;
    const list = channels();
    if (!list.includes(picked)) list.push(picked);
    const text = list.join(", ");
    if (text.length <= $("channels").maxLength) {
      $("channels").value = text;
      $("preview").textContent = "Review the channels and press Check before recording.";
    } else $("preview").textContent = "No room to add this channel.";
  });

  function plan() {
    const data = {device: $("radio").value, channels: channels()};
    const duration = $("duration").value;
    if (duration) data.seconds = Number(duration === "custom" ? $("seconds").value : duration);
    if ($("defer").checked) data.no_sound = true;
    if ($("rate").value.trim()) data.rate = $("rate").value.trim();
    if ($("gain").validity.badInput) throw new Error("Enter a numeric gain.");
    if ($("gain").value !== "") data.gain = Number($("gain").value);
    return data;
  }
  $("check").onclick = () => act($("check"), "Checking", async () => {
    clearPlan();
    const json = plan(), info = await request("/check", {method: "POST", json});
    if (JSON.stringify(json) !== JSON.stringify(plan())) return;
    const tuned = info.channels.map((item) => {
      const [system, hz] = item.split(":");
      return name(system) + " " + mhz(Number(hz)) + " MHz";
    });
    const desc = [info.demo ? "Simulation" : "Checked", ...tuned,
      info.centre_hz && "centre " + mhz(info.centre_hz) + " MHz",
      info.rate && info.rate / 1e6 + " MS/s", info.rate_provisional && "provisional until the Airspy opens",
      json.gain != null && "gain " + json.gain, info.seconds ? info.seconds + " s" : "until stopped", info.no_sound && "audio deferred"];
    $("preview").textContent = desc.filter(Boolean).join(" · ");
  });
  $("start").onclick = () => act($("start"), "Starting", () =>
    request("/start", {method: "POST", json: plan()}));
  $("stop").onclick = () => act($("stop"), "Stopping", async () => {
    for (const r of state.running.filter((x) => LIVE.includes(x.state))) {
      const done = await sdrbox.api(`/api/stations/${encodeURIComponent(r.station)}/stop`, {method: "POST"});
      if (!done.ok) throw new Error((await done.json()).detail || done.statusText);
    }
  });
  $("test").onclick = () => act($("test"), "Starting", async () => {
    await request("/test", {method: "POST", json: {who: $("who").value.trim(), reason: $("reason").value.trim(),
      hours: Number($("hours").value), channels: $("only").value.trim()}});
    $("more").open = false;
  });
  sdrbox.panels.push({render: () => (Date.now() - last > (silent() ? 2500 : 15000) ? load() : null)});
})();
