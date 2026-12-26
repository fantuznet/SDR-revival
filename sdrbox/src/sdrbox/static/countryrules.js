// Rules where you stand: the country the station is in, the call it uses on the
// air there, what its licence may do on each amateur band, and what changes
// across the next border (or in any country with a rule file). Shows only; the
// transmit check in sdrdsp reads the same tables and has the last word.
(() => {
  const {api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Rules where you stand <span class="sub">bands and power by country, and across the border</span></h2>
    <div class="card" id="cr-card" style="overflow-wrap:anywhere">
      <div id="cr-here"></div>
      <div id="cr-warn" class="small" role="status"></div>
      <div id="cr-error" role="alert" class="err small" hidden></div>
      <div class="row small" style="flex-wrap:wrap;align-items:center;margin-top:10px">
        <label for="cr-to">Compare with</label>
        <select id="cr-to" style="flex:0 1 220px"></select>
        <label style="display:inline-flex;gap:6px;align-items:center"><input type="checkbox" id="cr-diff" checked>only what differs</label>
      </div>
      <p class="small" id="cr-there" style="margin:8px 0"></p>
      <div style="max-height:420px;overflow:auto;overflow-wrap:break-word"><table id="cr-table" aria-label="Amateur bands here and there"></table></div>
      <div class="muted small" id="cr-empty"></div>
      <ul class="small" id="cr-coming" aria-label="Limits that change on a date" style="margin:8px 0 0"></ul>
      <details class="small" style="margin-top:8px"><summary>Unattended stations, sources</summary>
        <p id="cr-unattended"></p><ul id="cr-sources"></ul>
        <p class="muted">A summary to find the rules, not legal advice: the law and the regulator's pages are what count.</p></details>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("cr-" + id);
  const COMPASS = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"];
  const MODES = {cw: "Morse", data: "digital", voice: "voice"};
  let last = 0, state = null, asked = 0;

  const strong = (text) => { const b = document.createElement("b"); b.textContent = text; return b; };
  // `abroad_as` of the stations file counts where it fits: W6 in the USA, MM near Scotland.
  function call(prefix, district, prefixes = []) {
    const own = state.callsign || "<your call>", as = state.abroad_as || "";
    if (prefixes.includes(as) || (district && as.slice(0, -1) === prefix)) prefix = as;
    else if (district) prefix += "?";
    return prefix ? `${prefix}/${own}` : own;
  }
  function range(low, high) {
    const [unit, name] = low >= 1e10 ? [1e9, "GHz"] : low >= 6e6 ? [1e6, "MHz"] : [1e3, "kHz"];
    return `${+(low / unit).toPrecision(10)}–${+(high / unit).toPrecision(10)} ${name}`;
  }
  // "120 W PEP, Morse only, up to 2.7 kHz wide"; a dash where nothing is allowed.
  function side(s) {
    if (!s) return "not allowed";
    const only = s.modes.length < 3 ? `, ${s.modes.map((m) => MODES[m] || m).join(" and ")} only` : "";
    return s.power.replace(" unstated", "") + only + (s.width ? `, up to ${s.width / 1e3} kHz wide` : "");
  }
  const KIND = {"only here": "fail", "only there": "ok", "less there": "warn", "more there": "", power: "", signals: "warn", same: ""};

  function pick(rules) {
    const near = rules.across, sel = $("to"), was = sel.value;
    const options = near.map((x) => [x.country, `${x.name}, ${x.km < 10 ? x.km.toFixed(1) : Math.round(x.km)} km`]);
    const seen = new Set([...near.map((x) => x.country), rules.rules?.country]);
    for (const [code, name] of Object.entries(rules.countries)) if (!seen.has(code)) options.push([code, name]);
    const words = JSON.stringify(options);
    if (sel.dataset.list !== words) {
      sel.dataset.list = words;
      sel.replaceChildren(...options.map(([code, name]) => new Option(name, code)));
      if (options.some(([code]) => code === was)) sel.value = was;
    }
    return near.find((x) => x.country === sel.value) || (rules.to?.country === sel.value ? rules.to : null);
  }

  function compare(rules) {
    const there = pick(rules), text = $("there");
    text.replaceChildren();
    $("table").replaceChildren();
    $("empty").textContent = "";
    if (!there) return;
    if (there.km != null) text.append(`${there.name} starts ${there.km < 10 ? there.km.toFixed(1) : Math.round(there.km)} km to the ${COMPASS[Math.round(there.bearing / 45) % 8]}. `);
    if (!there.allowed) { text.append(strong(`No transmitting there with this licence: ${there.why}`)); return; }
    text.append(there.prefix ? "There you are " : "There you are at home, as ", strong(call(there.prefix, there.needs_district)), `. ${there.note}`);
    const rows = there.bands.filter((b) => !$("diff").checked || b.kind !== "same");
    $("empty").textContent = rows.length ? "" : "The same bands and power on both sides.";
    if (!rows.length) return;
    sdrbox.table($("table"), ["Band", "Range", "Here", there.name], rows.map((b) => {
      const cell = document.createElement("span");
      cell.textContent = side(b.there);
      if (KIND[b.kind]) cell.style.color = `var(--${KIND[b.kind]})`;
      return [b.name, range(b.low, b.high), side(b.here), cell];
    }));
  }

  function render(res) {
    state = res;
    const r = res.rules, here = $("here"), warn = $("warn");
    here.replaceChildren(); warn.replaceChildren();
    if (!r) return;
    const place = r.where?.country ? (r.where.area_name && r.visiting ? `${r.where.area_name}, ` : "") + r.where.name : r.where ? "At sea" : `${r.home_name} (home)`;
    here.append(strong(place), ` · licence ${r.licence} (${r.licence_name})`);
    if (r.allowed) here.append(" · on the air as ", strong(call(r.prefix, r.needs_district, r.prefixes)));
    if (r.visitor_note) warn.append(`${r.visitor_note} Only what your licence at home and ${place} both allow can be sent.`);
    const notes = [];
    if (!r.allowed) notes.push(`No transmitting here: ${r.why}.`);
    if (!res.has_location) notes.push("No position is set, so the box takes itself to be at home. Set it under Ham info or on the Overview, Location.");
    if (r.allowed && r.prefixes?.length > 1) notes.push(`A border inside ${r.where.name} is less than 5 km away: ${r.prefixes.map((p) => `${p}/`).join(" and ")} are both right here. abroad_as in the stations file picks one.`);
    if (r.where?.also?.length) notes.push(`The border is too near to tell the sides apart: only what ${[place, ...r.where.also].join(" and ")} allow can be sent.`);
    const gps = r.gps, day = (t) => new Date(t * 1000).toLocaleString();
    if (gps?.refused) notes.push(`No transmitting now: ${gps.refused}.`);
    else if (gps?.dismissed) notes.push(`The GPS puts the box in ${gps.name}. That position was dismissed on ${day(gps.dismissed.time)} (${gps.dismissed.who || "nobody named"}), so the rules are those of ${place}.`);
    else if (gps?.elsewhere) notes.push(`On ${day(gps.time)} the GPS put the box in ${gps.name}, but the rules here are those of ${place}. That is too long ago to stop transmitting: check the position before you do.`);
    if (res.licence_country && res.licence_country !== r.home) notes.push(`The stations file says licence country ${res.licence_country}, the transmit band file ${r.licence}.`);
    if (r.clock) notes.push(r.clock);
    for (const n of notes) {
      const p = document.createElement("p");
      p.style.cssText = "margin:6px 0;color:var(--warn)";
      p.textContent = n;
      warn.append(p);
    }
    $("coming").replaceChildren(...(r.coming || []).map((c) => {
      const li = document.createElement("li");
      li.textContent = `From ${c.from}: ${range(c.low, c.high)} (${c.name}), ${side({modes: [0, 1, 2], ...c})}`;
      return li;
    }));
    compare(r);
    $("unattended").textContent = r.rules?.unattended?.rule || "Nothing known for this country.";
    $("sources").replaceChildren(...(r.rules?.sources || []).map((s) => {
      const li = document.createElement("li"), a = document.createElement("a");
      a.textContent = s.title || s.url; a.target = "_blank"; a.rel = "noopener";
      if (/^https?:\/\//.test(s.url)) a.href = s.url;
      li.append(a);
      return li;
    }));
  }

  async function load(to) {
    last = Date.now();
    const mine = ++asked;
    try {
      const r = await api("/api/rules" + (to ? `?to=${encodeURIComponent(to)}` : ""));
      if (mine !== asked || !r.ok) return;
      const res = await r.json();
      $("error").hidden = !res.error;
      $("error").textContent = res.error || "";
      render(res);
    } catch (err) {
      if (mine !== asked || err.message === "login required") return;
      $("error").hidden = false;
      $("error").textContent = err.message;
    }
  }
  $("to").addEventListener("change", () => {
    const near = state?.rules?.across.some((x) => x.country === $("to").value);
    if (near) compare(state.rules); else load($("to").value);
  });
  $("diff").addEventListener("change", () => state?.rules && compare(state.rules));
  const again = () => load(state?.rules?.across.some((x) => x.country === $("to").value) ? "" : $("to").value);
  sdrbox.panels.push({render() { if (Date.now() - last > 60000) return again(); }});
  load();
})();
