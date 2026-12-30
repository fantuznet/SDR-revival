// Weather satellites (weathersats.py): what each of them sends today, the antenna and the
// radio it takes, the next passes or broadcasts, and buttons to have one recorded.
(() => {
  const {api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Weather satellites <span class="sub">what they send, what it takes, and when</span></h2>
    <div class="card" id="ws-card" style="overflow-wrap:anywhere">
      <div class="muted small" id="ws-info"></div>
      <div id="ws-error" role="alert" class="err small" hidden></div>
      <div id="ws-list"></div>
      <details class="small" id="ws-others" style="margin-top:12px" hidden><summary>Switched off, or not for this box</summary><ul class="list" id="ws-off"></ul></details>
      <div class="muted small" style="margin-top:8px">Antennas to build, and the schedules to copy:
        <a href="https://github.com/fantuznet/sdr-revival/blob/main/docs/weather-satellites.md" target="_blank" rel="noopener">docs/weather-satellites.md</a></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("ws-" + id);
  const EVERY = 60000;
  let last = 0, told = "", seen = "", state = null;
  const opened = new Set();  // satellites whose passes are all shown

  const hour = (t) => new Date(t).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  const mhz = (f) => `${+(f / 1e6).toFixed(4)} MHz`;
  function el(tag, text, cls) {
    const e = document.createElement(tag);
    if (text != null) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  }
  function fail(e) {
    if (e && e.message === "login required") return;
    $("error").hidden = !e;
    $("error").textContent = e ? e.message || String(e) : "";
  }

  const SAYS = {planned: "will be recorded", running: "recording now", retrying: "cannot start yet", skipped: "not recorded"};
  const says = (p) => (SAYS[p.status] || p.status || "") + (p.why ? `${p.status ? ": " : ""}${p.why}` : "");

  async function choose(sat, p, record, b) {
    b.disabled = true;
    try {
      const r = await api("/api/weathersats/choose", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({satellite: sat.name, start: p.start, record})});
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
      await load();
    } catch (e) { fail(e); b.disabled = false; }
  }

  function signal(d) {
    const li = el("li"), radios = d.radios.filter((r) => r.ok).map((r) => r.name);
    const text = el("span");
    text.append(el("b", `${d.name}, ${mhz(d.freq)}`), ` ${d.about}. `,
      el("span", `${d.dish ? `Dish of ${d.dish[0]} cm, better ${d.dish[1]} cm.` : "An antenna that need not turn: V-dipole or QFH."} `, "muted"),
      el("span", radios.length ? `Radio: ${radios.join(", ")}.` : `No radio here fits: ${d.radios.map((r) => `${r.name} ${r.why}`).join("; ") || "none is set up"}.`, "muted"));
    if (d.times) text.append(el("span", ` Sent at ${d.times[0]} UTC and every ${24 / d.times.length} hours.`, "muted"));
    if (d.note) text.append(` ${d.note}`);
    li.append(text);
    return li;
  }

  function pass(sat, p) {
    const row = el("li"), text = el("span");
    text.append(el("b", `${hour(p.start)} to ${hour(p.end)}`), ` ${p.service ? p.service.toUpperCase() : `up to ${Math.round(p.max_elevation)}°`} `, el("span", says(p), "muted"));
    row.append(text);
    if (sat.schedule && p.status !== "running") {
      const b = el("button", p.record ? "Leave out" : "Record", "small");
      b.style.whiteSpace = "nowrap";
      b.setAttribute("aria-label", `${p.record ? "Leave out" : "Record"} ${sat.name} at ${hour(p.start)}`);
      b.addEventListener("click", () => choose(sat, p, !p.record, b));
      row.append(b);
    }
    return row;
  }

  function satellite(sat) {
    const out = el("section");
    out.style.marginTop = "14px";
    const head = el("div", null, "row");
    head.style.cssText = "flex-wrap:wrap;align-items:baseline";
    const h = el("h3", sat.name); h.style.margin = "0";
    head.append(h, el("span", sat.about, "muted small"));
    if (state.pointing) {
      const a = el("a", "Point at it", "small"), d = sat.downlinks.find((x) => x.dish) || sat.downlinks[0];
      a.href = `/point?sat=${encodeURIComponent(sat.name)}&freq=${d.freq}&width=${d.width}`;
      a.setAttribute("aria-label", `Point at ${sat.name}`);
      head.append(a);
    }
    out.append(head);
    const list = el("ul", null, "list small");
    list.append(...sat.downlinks.map(signal));
    out.append(list);
    if (sat.still) out.append(el("div", sat.still.elevation > 0 ? `It stands still: aim at ${Math.round(sat.still.azimuth)}° from true north, ${Math.round(sat.still.elevation)}° high.${sat.beacon ? ` A carrier at ${mhz(sat.beacon)} is always there, to aim with.` : ""}` : "It is below the horizon here.", "small"));
    if (sat.note) out.append(el("div", sat.note, "muted small"));
    if (sat.passes.length) {
      const all = opened.has(sat.name), next = el("ul", null, "list small");
      next.setAttribute("aria-label", `Next ${sat.still ? "broadcasts" : "passes"} of ${sat.name}`);
      next.append(...sat.passes.slice(0, all ? 12 : 3).map((p) => pass(sat, p)));
      out.append(next);
      if (sat.passes.length > 3) {
        const more = el("button", all ? "Fewer" : `All ${sat.passes.length} of the next 24 hours`, "link small");
        more.style.fontSize = "13px";
        more.addEventListener("click", () => { if (all) opened.delete(sat.name); else opened.add(sat.name); draw(); });
        out.append(more);
      }
    }
    if (!sat.schedule) out.append(el("div", "No schedule records it yet: the guide below has one to copy.", "muted small"));
    return out;
  }

  function draw() {
    const on = state.satellites.filter((s) => s.state === "on"), off = state.satellites.filter((s) => s.state !== "on");
    $("info").textContent = `${on.length} send something this box can take. List of ${new Date(state.checked).toLocaleDateString()}.`;
    fail(state.error || state.errors[0] ? {message: state.error || state.errors[0]} : null);
    $("list").replaceChildren(...on.map(satellite));
    $("others").hidden = !off.length;
    $("off").replaceChildren(...off.map((s) => {
      const li = el("li"), text = el("span");
      text.append(el("b", s.name), s.since ? ` switched off on ${new Date(s.since).toLocaleDateString()}. ` : ` ${s.about}. `, el("span", s.note, "muted"));
      if (s.source) { const a = el("a", "Source"); a.href = s.source; a.target = "_blank"; a.rel = "noopener"; text.append(" ", a); }
      li.append(text);
      return li;
    }));
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/weathersats");
    if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
    const text = await r.text(), got = JSON.parse(text), key = text.replace(/"now": ?"[^"]*"/, "");
    if (key === seen) return;  // a button must not move away under a finger
    seen = key; state = got;
    draw();
  }

  sdrbox.panels.push({
    render(status) {
      const s = status.schedule || {}, sig = JSON.stringify([s.active, s.next && s.next.id]);
      if (sig === told && Date.now() - last < (state && state.loading ? 4000 : EVERY)) return;
      told = sig;
      return load().catch(fail);
    },
  });
})();
