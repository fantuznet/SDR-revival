// Update a part of the page in place instead of replacing it with innerHTML.
//
// The dashboard and the kiosk redraw on every live status event (about once
// a second). Replacing the markup threw away every element each time: an open
// <select> menu closed and its value snapped back, and a click or tap whose
// press and release straddled an update landed on a node that no longer
// existed, so nothing happened. patch(el, html) builds the new markup off
// screen and changes only what differs, so the nodes the user holds survive.
// A <select> the user is working with (focused, or pressed in the last few
// seconds on browsers that do not focus it on click) is left alone until
// they are done with it.
(function () {
  let pressed = null, pressedAt = 0;
  const HOLD_MS = 8000;
  const remember = (e) => {
    const s = e.target && e.target.closest && e.target.closest("select");
    if (s) { pressed = s; pressedAt = Date.now(); }
  };
  const forget = (e) => { if (e.target === pressed) pressed = null; };
  document.addEventListener("pointerdown", remember, true);
  document.addEventListener("mousedown", remember, true);
  document.addEventListener("touchstart", remember, {capture: true, passive: true});
  document.addEventListener("change", forget, true);
  document.addEventListener("blur", forget, true);

  function inUse(sel) {
    return sel === document.activeElement || (sel === pressed && Date.now() - pressedAt < HOLD_MS);
  }

  // The option the markup marks selected; null keeps whatever the user picked.
  function chosenValue(sel) {
    const o = [...sel.options].find((x) => x.hasAttribute("selected"));
    return o ? o.value : null;
  }

  function patchAttrs(cur, next) {
    for (const a of [...cur.attributes]) if (!next.hasAttribute(a.name)) cur.removeAttribute(a.name);
    for (const a of next.attributes) if (cur.getAttribute(a.name) !== a.value) cur.setAttribute(a.name, a.value);
  }

  function patchNode(cur, next) {
    if (cur.nodeType !== next.nodeType || cur.nodeName !== next.nodeName) { cur.replaceWith(next); return; }
    if (cur.nodeType !== Node.ELEMENT_NODE) {
      if (cur.nodeValue !== next.nodeValue) cur.nodeValue = next.nodeValue;
      return;
    }
    if (cur.tagName === "SELECT") {
      if (inUse(cur)) return;
      const value = chosenValue(next);
      patchAttrs(cur, next);
      patchChildren(cur, next);
      if (value !== null && cur.value !== value) cur.value = value;
      return;
    }
    patchAttrs(cur, next);
    patchChildren(cur, next);
  }

  function patchChildren(cur, next) {
    const want = [...next.childNodes];
    let i = 0;
    for (; i < want.length; i++) {
      const have = cur.childNodes[i];
      if (have) patchNode(have, want[i]); else cur.appendChild(want[i]);
    }
    while (cur.childNodes.length > want.length) cur.lastChild.remove();
  }

  // Replaces el's content with html, keeping every node that did not change.
  // The same markup as last time is a no-op: parsing and comparing it was most
  // of the page's work on each live update.
  const lastHtml = new WeakMap();
  function patch(el, html) {
    if (el.tagName === "SELECT" && inUse(el)) return;
    if (lastHtml.get(el) === html && el.childNodes.length) return;
    lastHtml.set(el, html);
    // A detached element of the same kind parses <tr>, <option> etc. in context.
    const tmp = document.createElement(el.tagName);
    tmp.innerHTML = html;
    if (el.tagName === "SELECT") {
      const value = chosenValue(tmp);
      patchChildren(el, tmp);
      if (value !== null && el.value !== value) el.value = value;
    } else patchChildren(el, tmp);
  }

  window.sdrboxPatch = patch;
  window.sdrboxSelectInUse = inUse;
})();

// The map uses the same kind:ident keys as Tracks. Match the entire key,
// including any further colons in object or sensor names.
window.sdrboxMapLink = {
  valid(key) {
    return typeof key === "string" && key.length <= 160 &&
      /^(adsb|ais|aprs|ism|acars|other):\S/.test(key) && !/[\x00-\x1f\x7f]/.test(key);
  },
  position(lat, lon) {
    return Number.isFinite(lat) && Math.abs(lat) <= 90 && Number.isFinite(lon) &&
      Math.abs(lon) <= 180 && (lat !== 0 || lon !== 0);
  },
  url(key, seconds) {
    if (!this.valid(key) || window.SDRBOX_REPLAY) return "";
    const query = new URLSearchParams({focus: key});
    if (seconds) query.set("window", seconds);
    return "/map?" + query;
  },
};

// A place as people write it: coordinates in the usual notations, a Maidenhead
// locator, or a link copied from a map site. Everything is worked out in the
// page: nothing typed here is looked up anywhere.
window.sdrboxPlace = {
  // Great-circle distance between two [lat, lon] pairs, including across
  // the date line where subtracting longitudes as metres gives a false jump.
  distanceKm(a, b) {
    const rad = (degrees) => degrees * Math.PI / 180;
    const h = Math.sin(rad(b[0] - a[0]) / 2) ** 2 + Math.cos(rad(a[0])) * Math.cos(rad(b[0])) * Math.sin(rad(b[1] - a[1]) / 2) ** 2;
    return 2 * 6371.0088 * Math.asin(Math.min(1, Math.sqrt(h)));
  },
  // The middle of a locator square (2 to 8 characters), or null.
  centre(text) {
    const s = String(text || "").trim().toUpperCase();
    if (!/^[A-R]{2}([0-9]{2}([A-X]{2}([0-9]{2})?)?)?$/.test(s)) return null;
    let lon = (s.charCodeAt(0) - 65) * 20 - 180, lat = (s.charCodeAt(1) - 65) * 10 - 90, w = 20, h = 10;
    if (s.length >= 4) { lon += +s[2] * 2; lat += +s[3]; w = 2; h = 1; }
    if (s.length >= 6) { lon += (s.charCodeAt(4) - 65) * 5 / 60; lat += (s.charCodeAt(5) - 65) * 2.5 / 60; w = 5 / 60; h = 2.5 / 60; }
    if (s.length >= 8) { lon += +s[6] * 0.5 / 60; lat += +s[7] * 0.25 / 60; w = 0.5 / 60; h = 0.25 / 60; }
    return [+(lat + h / 2).toFixed(5), +(lon + w / 2).toFixed(5)];
  },
  locator(lat, lon, chars = 6) {
    let x = Math.min(359.999, lon + 180), y = Math.min(179.999, lat + 90);
    const letter = (n, from = 65) => String.fromCharCode(from + Math.floor(n));
    let out = letter(x / 20) + letter(y / 10); x %= 20; y %= 10;
    out += Math.floor(x / 2) + "" + Math.floor(y); x %= 2; y %= 1;
    x *= 12; y *= 24;
    out += letter(x, 97) + letter(y, 97);
    return chars > 6 ? out + Math.floor(x % 1 * 10) + Math.floor(y % 1 * 10) : out;
  },
  // [lat, lon] in degrees, or null when it is not a place.
  parse(text) {
    const s = String(text ?? "").trim().slice(0, 500);
    const place = (lat, lon) => Number.isFinite(lat) && Number.isFinite(lon) &&
      Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? [+lat.toFixed(6), +lon.toFixed(6)] : null;
    for (const link of [/[?&]mlat=(-?[\d.]+)&mlon=(-?[\d.]+)/, /#map=[\d.]+\/(-?[\d.]+)\/(-?[\d.]+)/,
      /\/@(-?[\d.]+),(-?[\d.]+)/, /^geo:(-?[\d.]+),(-?[\d.]+)/i]) {
      const m = link.exec(s);
      if (m) return place(+m[1], +m[2]);
    }
    if (s.length >= 4 && this.centre(s)) return this.centre(s);
    // 46,51 7,02: decimal commas.
    const plain = /^-?\d+,\d+\s*[;\s]\s*-?\d+,\d+$/.test(s) ? s.replace(/(\d),(\d)/g, "$1.$2") : s;
    const angle = "(-?\\d+(?:\\.\\d+)?)\\s*°?\\s*(?:(\\d+(?:\\.\\d+)?)\\s*['′’](?!')\\s*)?(?:(\\d+(?:\\.\\d+)?)\\s*(?:[\"″”]|'')\\s*)?";
    const first = /^[NSEW]/i.test(plain), parts = [];
    const rest = plain.replace(new RegExp(first ? "([NSEW])\\s*" + angle : angle + "([NSEW])?", "gi"), (...m) => {
      const [side, d, min, sec] = first ? m.slice(1, 5) : [m[4], ...m.slice(1, 4)];
      const v = Math.abs(+d) + (+(min || 0)) / 60 + (+(sec || 0)) / 3600;
      const half = (side || "").toUpperCase();
      const ok = !(min >= 60 || sec >= 60 || (half && d.startsWith("-")));
      parts.push({half, v: ok ? (d.startsWith("-") || half === "S" || half === "W" ? -v : v) : NaN});
      return "";
    });
    if (parts.length !== 2 || /[^\s,;]/.test(rest)) return null;
    const [a, b] = parts, axis = (p) => ("NS".includes(p.half) ? "lat" : "lon");
    if (!a.half && !b.half) return place(a.v, b.v);
    if (!a.half || !b.half || axis(a) === axis(b)) return null;
    return axis(a) === "lat" ? place(a.v, b.v) : place(b.v, a.v);
  },
  // From one [lat, lon] to another: [km, degrees from north].
  between([lat1, lon1], [lat2, lon2]) {
    const rad = Math.PI / 180, la1 = lat1 * rad, la2 = lat2 * rad, dl = (lon2 - lon1) * rad;
    const h = Math.sin((la2 - la1) / 2) ** 2 + Math.cos(la1) * Math.cos(la2) * Math.sin(dl / 2) ** 2;
    const y = Math.sin(dl) * Math.cos(la2), x = Math.cos(la1) * Math.sin(la2) - Math.sin(la1) * Math.cos(la2) * Math.cos(dl);
    return [12742 * Math.asin(Math.min(1, Math.sqrt(h))), (Math.atan2(y, x) / rad + 360) % 360];
  },
};

// One decode in the live Decoded feed, with what the box knows about it
// (tracks.py fills m.meta): what it is and who sent it, the signal level,
// the radio and frequency of the station, the n-th time this sender is
// heard (or back after a long gap), which other stations heard it in the
// last minutes, its position and the decoder's key facts. The raw message
// stays underneath. Senders link to their track on the Tracking page.
(function () {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const KIND = {adsb: "ADS-B", ais: "AIS", aprs: "APRS", pager: "Pager", ism: "ISM", acars: "ACARS", other: ""};
  const mhz = (f) => (f / 1e6).toFixed(f % 1e3 ? 4 : 3).replace(/0+$/, "").replace(/\.$/, "") + " MHz";
  const ago = (s) => s < 3600 ? `${Math.round(s / 60)} min` : s < 172800 ? `${Math.round(s / 3600)} h` : `${Math.round(s / 86400)} days`;
  const nth = (n) => n + (n % 100 >= 11 && n % 100 <= 13 ? "th" : ({1: "st", 2: "nd", 3: "rd"}[n % 10] || "th"));
  const time = (t) => new Date(t * 1000).toLocaleTimeString();

  function level(l) {
    if (!l) return l === null ? '<span class="tag muted">Level unavailable</span>' : "";
    const parts = [];
    if (l.value !== undefined) parts.push(`${l.value} ${l.unit}`);
    if (l.snr !== undefined) parts.push(`SNR ${l.snr} dB`);
    const hint = l.unit === "audio" ? "Dire Wolf audio scale for this frame" :
      l.unit === "dBFS (channel)" ? "Recent channel power sampled once per second by sdrdsp" : "Signal level the decoder reported";
    return parts.length ? `<span class="tag" title="${hint}">${esc(parts.join(" · "))}</span>` : "";
  }

  function row(m) {
    const x = m.meta || {};
    const head = [`<span class="tag">${esc(m.station)}</span>`];
    if (["aprs", "signal", "morse"].includes(m.data?.event) && typeof m.data.channel === "string") {
      head.push(`<span class="tag" title="Shared receiver channel">${esc(m.data.channel.slice(0, 32))}</span>`);
    }
    if (KIND[x.kind] && x.kind !== String(m.station).toLowerCase()) head.push(`<span class="tag">${KIND[x.kind]}</span>`);
    if (x.ident) {
      const href = `/track?focus=${encodeURIComponent(x.kind + ":" + x.ident)}#p-tracks`;
      head.push(`<a href="${href}" class="fv-id" title="This sender's track: every time heard, levels, links">${esc(x.ident)}</a>`);
    }
    if (x.label) head.push(`<span>${esc(x.label)}</span>`);
    head.push(`<span class="muted small">${time(m.received)}</span>`);
    const chips = [];
    chips.push(level(x.level));
    const f = x.freq || x.tuned;
    if (f || x.device) {
      chips.push(`<span class="tag" title="${x.freq ? "Frequency the decoder reported" : "Frequency the station is tuned to"}">${esc([f ? mhz(f) : "", x.device || ""].filter(Boolean).join(" · "))}</span>`);
    }
    if (x.seen === 1) chips.push(`<span class="tag ok" title="First time heard since sdrbox started (or in the last hour)">new</span>`);
    else if (x.seen) chips.push(`<span class="tag" title="First heard ${esc(time(x.first))}">${nth(x.seen)} time</span>`);
    if (x.back_after_s) chips.push(`<span class="tag warn" title="Not heard for a while before this">back after ${ago(x.back_after_s)}</span>`);
    if (x.also) {
      const also = Object.entries(x.also).map(([n, s]) =>
        [n, s.level, s.unit].filter((v) => v != null).join(" ")).join(", ");
      chips.push(`<span class="tag" title="Other stations that heard the same sender in the last 5 minutes">also: ${esc(also)}</span>`);
    }
    if (x.pos && sdrboxMapLink.position(x.pos.lat, x.pos.lon)) {
      const ident = x.pos.ident || x.ident;
      const href = ident && sdrboxMapLink.url(x.kind + ":" + ident);
      const coords = `${x.pos.lat.toFixed(4)}, ${x.pos.lon.toFixed(4)}`;
      chips.push(href ? `<a class="tag" href="${esc(href)}" title="Show the latest position and path on the map">${coords}</a>`
        : `<span class="tag" title="Position in this message">${coords}</span>`);
    }
    const facts = (x.facts || []).filter(([, v]) => v !== x.label && v !== x.ident).map(([k, v]) => `<span class="muted">${esc(k)}</span> ${esc(sdrboxUnits.fact(k, v))}`).join(" · ");
    const raw = Object.entries(m.data).map(([k, v]) => k + "=" + (typeof v === "object" ? JSON.stringify(v) : v)).join("  ");
    return `<div class="msg">${head.join(" ")}` +
      (chips.join("") ? `<div class="fv-chips">${chips.join("")}</div>` : "") +
      (facts ? `<div class="small">${facts}</div>` : "") +
      `<code class="small muted">${esc(raw)}</code></div>`;
  }
  window.sdrboxFeedRow = row;
})();

// The RF map and Fox hunt ask only after a click. Check capability without
// prompting and keep permission failures distinct from a slow location fix.
window.sdrboxLocation = (() => {
  function problem(error) {
    if (!window.isSecureContext) return "Device location needs trusted HTTPS or localhost. Open the box's HTTPS address (normally port 8080). Compare the browser's certificate fingerprint with the one on the box. Bypassing a warning may still block location.";
    if (!navigator.geolocation) return "This browser does not provide device location.";
    const policy = document.permissionsPolicy || document.featurePolicy;
    if (policy?.allowsFeature?.("geolocation") === false) return "Page policy blocks location. Open the dashboard directly and check the proxy's Permissions-Policy.";
    if (!error) return "";
    if (error.code === 1 || error.name === "SecurityError") return "Location permission denied. Allow location for this site and browser in your device settings, then retry.";
    if (error.code === 2) return "Position unavailable. Check device location services and signal reception, then retry.";
    if (error.code === 3) return "Position timed out. Wait for a location fix and retry.";
    return "Could not get this device's position. Check your browser's location settings.";
  }

  async function current() {
    const blocked = problem();
    if (blocked) throw new Error(blocked);
    try {
      return await new Promise((resolve, reject) => {
        navigator.geolocation.getCurrentPosition(resolve, reject,
          {enableHighAccuracy: true, timeout: 15000, maximumAge: 5000});
      });
    } catch (e) { throw new Error(problem(e)); }
  }
  return {problem, current};
})();

// A table built from text nodes and elements, for words that came off the air
// or out of a file: they are never markup. A cell is a string, a node, or a
// list of them. No rows, no headings. index.html exposes it as sdrbox.table.
window.sdrboxTable = (el, heads, rows) => {
  const line = (tag, cells) => {
    const tr = document.createElement("tr");
    for (const cell of cells) {
      const td = document.createElement(tag);
      td.append(...[cell ?? ""].flat());
      tr.append(td);
    }
    return tr;
  };
  el.replaceChildren(...(rows.length ? [line("th", heads), ...rows.map((r) => line("td", r))] : []));
};

// A ResizeObserver whose work waits for the next frame, once for all elements that
// changed. A callback that changes the layout at once can change the size of something
// else that is watched, and the browser then reports a "ResizeObserver loop" (issue 457).
window.sdrboxResized = (work) => {
  const changed = new Set();
  const schedule = (element) => {
    if (!changed.size) requestAnimationFrame(() => { const now = [...changed]; changed.clear(); work(now); });
    changed.add(element);
  };
  const observer = new ResizeObserver((entries) => entries.forEach((e) => schedule(e.target)));
  // A mutation caused by another size callback can arrive in the same
  // rendering cycle. Share one deferred queue for both kinds of update.
  observer.schedule = schedule;
  return observer;
};

// Tables on a phone. One that is wider than its place, or fits only with its
// words broken into tall narrow columns, turns each row into a small block
// (base.css, table.stack), so that nothing is cut off at the right edge. Every
// table of a page gets this by itself, whichever way its panel draws it. Left as
// they are: tables that fit, the ones with class="wide" (a chart in the form of a
// table), those without a row of headings on top, and those that a page lays out
// for a phone itself (the stations).
(() => {
  const phone = matchMedia("(max-width: 600px)"), MOST = 12;  // columns base.css has a name for
  const sizes = sdrboxResized((tables) => tables.forEach(check));

  function check(table) {
    if (!table.isConnected) { sizes.unobserve(table); found.delete(table); return; }
    if (!phone.matches) { table.classList.remove("stack"); return; }
    const head = table.rows[0], cells = head ? [...head.cells] : [];
    if (!table.classList.contains("stack")) {
      const tall = [...table.rows].slice(1, 6).some((r) => r.offsetHeight > 96);
      const fits = !table.offsetWidth || (table.offsetWidth <= table.parentElement.clientWidth + 1 && !tall);
      if (fits || cells.length < 3 || cells.length > MOST || table.classList.contains("wide")) return;
      if (table.rows.length < 2 || getComputedStyle(table.rows[1]).display !== "table-row") return;
      if (!cells.every((c) => c.tagName === "TH" && c.colSpan === 1) || table.querySelector("tr:not(:first-child) > th:not([colspan])")) return;
      table.classList.add("stack");
    }
    if (cells.length && cells.every((c) => c.tagName === "TH")) {
      cells.forEach((c, i) => {
        const name = c.textContent.trim().replace(/\s+/g, " "), text = name ? JSON.stringify(name + " ") : '""';
        if (i && table.style.getPropertyValue(`--h${i + 1}`) !== text) table.style.setProperty(`--h${i + 1}`, text);
      });
    }
  }
  const found = new WeakSet();
  function look(root) {
    for (const t of root.matches?.("table") ? [root] : root.querySelectorAll?.("table") || []) {
      if (!found.has(t)) { found.add(t); sizes.observe(t); } else if (phone.matches) sizes.schedule(t);
    }
  }
  function start() {
    const main = document.querySelector("main");
    if (!main) return;
    new MutationObserver((changes) => {
      for (const c of changes) {
        // Words that change in their place matter in a heading only ("km" that becomes "NM").
        const words = c.type === "characterData", at = words ? c.target.parentElement?.closest("th") : c.target;
        const table = at?.closest?.("table");
        if (table) {
          if (phone.matches) sizes.schedule(table);
        } else if (!words) c.addedNodes.forEach(look);
      }
    }).observe(main, {childList: true, characterData: true, subtree: true});
    phone.addEventListener("change", () => main.querySelectorAll("table").forEach((t) => { t.classList.remove("stack"); check(t); }));
    look(main);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();

// What an update of an experiment does not show, as one line of plain text: blocks
// left out by a slow analysis, samples the radio lost. "" when nothing is missing.
window.sdrboxMissing = (d) => {
  const n = (key) => Number.isFinite(d[key]) && d[key] > 0 ? d[key] : 0;
  const blocks = n("blocks_left_out"), times = n("overflows"), seconds = n("lost_s"), out = [];
  if (blocks) out.push(`${blocks} block${blocks === 1 ? "" : "s"} left out: the analysis is slower than the radio.`);
  if (times || seconds) {
    out.push("The radio lost samples" + (times ? ` ${times} time${times === 1 ? "" : "s"}` : "") +
      (seconds >= 0.05 ? `${times ? "," : ":"} about ${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} s of signal is missing.` : "."));
  }
  return out.join(" ");
};

// A radio that watches a band slice live: what the TETRA, DMR and FM stations
// panels share. index.html exposes it as sdrbox.monitor.
//   show({radio, start, stop, live}, res, what)  fills the panel's controls
//                                                from its API answer
//   stop(res)                                    stops every monitor in it, but not
//                                                a watch over several radios
//                                                (netwatch.js), which has its own Stop
window.sdrboxMonitor = (() => {
  const LIVE = ["running", "starting", "restarting"];
  const mhz = (f) => (f / 1e6).toFixed(2);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  const active = (res) => res.running.filter((r) => LIVE.includes(r.state) && !r.watch).map((r) => r.station);

  // What it really receives (a radio may cover less than asked), or why it does not.
  function line(r, latest) {
    const el = document.createElement("div"), dot = document.createElement("span");
    dot.className = "dot " + (r.state === "running" ? "ok" : r.state === "failed" ? "fail" : "warn");
    const word = LIVE.includes(r.state) && (latest || {})[r.station];
    const at = word && sdrbox.when(word.time, {seconds: true});
    el.append(dot, `${r.station} · ${r.watch ? "networks across radios" : sdrbox.hz(r.freq)} · ${r.state}` + (!word ? ""
      : word.note ? ` · no scan at ${at}: ${word.note}`
        : ` · hears ${mhz(word.low_hz)}-${mhz(word.high_hz)} MHz, last scan ${at}`));
    const gaps = word && sdrboxMissing(word);
    if (gaps) {
      const more = document.createElement("div");
      more.style.color = "var(--warn)";
      more.textContent = `${gaps} Something can be missing here.`;
      el.append(more);
    }
    return el;
  }

  function show({radio, start, stop, live}, res, what) {
    const radios = res.receivers.filter((r) => r.device);
    sdrboxPatch(radio, radios.length
      ? radios.map((r) => `<option value="${esc(r.device)}" ${r.ok ? "" : "disabled"} title="${esc(r.why)}">${esc(r.device)}${r.ok ? "" : " · " + esc(r.why)}</option>`).join("")
      : `<option value="" disabled selected>${esc((res.receivers[0] || {}).why || "no radios configured")}</option>`);
    start.disabled = !radios.some((r) => r.ok);
    stop.disabled = !active(res).length;
    live.replaceChildren(...(res.running.length ? res.running.map((r) => line(r, res.latest)) : [`No ${what} running.`]));
  }

  async function stop(res) {
    for (const station of res ? active(res) : []) {
      const r = await sdrbox.api(`/api/stations/${encodeURIComponent(station)}/stop`, {method: "POST"});
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
    }
  }
  return {show, stop};
})();

// What a station's state is called on the Overview, the Fleet page and the kiosk.
// "held": the job keeps the radio for a page or a program, but has not opened it.
window.sdrboxState = (state) => (state === "held" ? "ready" : state);
window.sdrboxStateHint = (state) => (state === "held" ? "The radio is kept for it. It opens when somebody uses it." : "");

// One date format for the panels: "Dec 19, 15:41" (the year only when it is not
// this one, seconds on request). t is Unix seconds or an ISO string; none gives
// "-". index.html exposes it as sdrbox.when.
window.sdrboxWhen = (t, opts = {}) => {
  if (t === null || t === undefined || t === "" || t === 0) return opts.none ?? "-";
  const d = new Date(typeof t === "number" ? t * 1000 : t);
  if (isNaN(d)) return String(t);
  const o = {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"};
  if (opts.seconds) o.second = "2-digit";
  if (d.getFullYear() !== new Date().getFullYear()) o.year = "numeric";
  return d.toLocaleString([], o);
};

// Distances and heights in what the reader knows: km and m, or miles and feet.
// Data, answers and stored values are always km and m: only what a person
// reads is converted, here and nowhere else. The box says which (`units` in
// /api/status and /api/map/traffic, from regions.units), and the switch in the
// header (#units) wins in this browser. index.html exposes it as sdrbox.units.
window.sdrboxUnits = (() => {
  const KEY = "sdrbox.units", MILE = 1.609344, FOOT = 0.3048;
  let box = null, mine = null;
  try { mine = localStorage.getItem(KEY); } catch { /* private mode */ }
  if (!["km", "miles"].includes(mine)) mine = null;
  // show: the digits after the point, or a function that writes the number.
  const write = (v, show) => (typeof show === "function" ? show(v) : v.toFixed(show));

  const units = {
    // What the box says; the header's switch shows what counts. When the stations
    // file changed under an open page, the words already on it are the old ones.
    use(said) {
      const before = box && units.miles;
      box = said === "miles" ? "miles" : "km";
      const el = document.getElementById("units"), now = mine || box;
      if (el && el.value !== now) el.value = now;
      if (before !== null && before !== units.miles) location.reload();
    },
    get miles() { return (mine || box) === "miles"; },
    // The two units, for table heads and for scales with round numbers.
    get far() { return units.miles ? {name: "mi", km: MILE} : {name: "km", km: 1}; },
    get short() { return units.miles ? {name: "ft", m: FOOT} : {name: "m", m: 1}; },
    // A distance without its unit. Without `show`, km come as they are.
    num(km, show) {
      const v = km / units.far.km;
      if (!units.miles) return show === undefined ? String(km) : write(v, show);
      return typeof show === "function" ? show(v) : write(v, Math.max(show || 0, Math.abs(v) < 10 ? 1 : 0));
    },
    dist: (km, show) => `${units.num(km, show)} ${units.far.name}`,
    // A height, or a distance too short for km.
    tall: (m, show = 0) => `${write(m / units.short.m, show)} ${units.short.name}`,
    // A distance in m that may be short or long.
    near(m) {
      if (!units.miles) return m < 1000 ? units.tall(m) : units.dist(m / 1000, 1);
      return m < 1000 * FOOT ? units.tall(m) : units.dist(m / 1000, m < 1000 * MILE ? 2 : 1);
    },
    area: (km2, show = 0) => `${write(km2 / units.far.km ** 2, show)} ${units.far.name}²`,
    // Aircraft and ships count in knots wherever people drive in miles.
    speed(kmh, knots = false) {
      const [size, name] = !units.miles ? [1, "km/h"] : knots ? [1.852, "kt"] : [MILE, "mph"];
      return `${Math.round(kmh / size)} ${name}`;
    },
    // One of the facts of tracks.py: a balloon's "height" is in m; ft, kt and m/s stay.
    fact: (key, text) => (units.miles && key === "height" ? units.tall(parseFloat(text)) : text),
    // The longest round length up to `most` metres, for a map's scale bar.
    bar(most) {
      const far = units.far.km * 1000, unit = most >= far ? far : units.short.m;
      const ten = 10 ** Math.floor(Math.log10(most / unit));
      const n = [5, 2, 1].find((k) => k * ten * unit <= most) * ten;
      return {m: n * unit, text: `${n} ${most >= far ? units.far.name : units.short.name}`};
    },
    // A sentence the box wrote with km in it: "500/1000-2000 km", "12 km²", "30 km/h".
    words(text) {
      if (!units.miles) return text;
      const number = /\d(?:[\d,.]*\d)?/g;
      return String(text).replace(/((?:\d[\d,.]*\s?(?:-|–|\/|to|or|and)\s?)*\d(?:[\d,.]*\d)?) ?km(²|\/h)?(?![\w/])/g, (_all, list, more = "") =>
        list.replace(number, (n) => {
          const v = +n.replaceAll(",", "") / (more === "²" ? MILE ** 2 : MILE);
          return v < 10 ? String(+v.toFixed(1)) : Math.round(v).toLocaleString("en-US", {useGrouping: n.includes(",")});
        }) + (more === "/h" ? " mph" : " mi" + more));
    },
  };
  document.addEventListener("change", (e) => {
    if (e.target.id !== "units") return;
    try {
      if (e.target.value === box) localStorage.removeItem(KEY); else localStorage.setItem(KEY, e.target.value);
    } catch { /* private mode */ }
    location.reload(); // every panel has words of its own on the page
  });
  return units;
})();
