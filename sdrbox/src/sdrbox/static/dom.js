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
    const facts = (x.facts || []).filter(([, v]) => v !== x.label && v !== x.ident).map(([k, v]) => `<span class="muted">${esc(k)}</span> ${esc(v)}`).join(" · ");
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
    if (!window.isSecureContext) return "Device location needs trusted HTTPS or localhost. Open the box's HTTPS address (normally port 8080) and verify its certificate.";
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
