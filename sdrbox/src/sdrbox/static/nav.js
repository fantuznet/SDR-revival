// The top row of every sdrbox page: one tab per page (docs/dashboard.md, "Pages").
//
// The dashboard's own pages (Overview ... Lab) are one page, index.html,
// showing other panels: a panel's extension names its page (`page = "track"`,
// sdrbox/extensions.py PAGES, which must list the same pages in the same
// order). Map and Transmit are pages of their own. A page puts
// <nav class="pages" id="pages"></nav> under its header and loads this file.
"use strict";
(() => {
  const PAGES = [
    ["home", "Overview", "Radios, stations, health and the newest decodes"],
    ["decode", "Decoders", "Message log, pagers, sensors"],
    ["track", "Tracking", "Aircraft, GPS, direction finding and hunting"],
    ["spectrum", "Spectrum & RF", "Live spectrum, RF map, antennas, gain, calibration"],
    ["ham", "Ham radio", "Space weather, WSPR and APRS, callsigns"],
    ["lab", "Lab", "Captures, recordings, benchmarks, inventions"],
    ["map", "Map", "Everything decoded with a position, on a map"],
    ["tx", "Transmit", "Transmit (HackRF, bladeRF; licensed amateurs)"],
  ];
  // The demo website replays the dashboard from files: page.html, no Map or Transmit.
  const files = !!window.SDRBOX_REPLAY;
  const last = location.pathname.replace(/\/+$/, "").split("/").pop().replace(/\.html$/, "");
  const known = PAGES.some(([k]) => k === last);
  const current = known ? last : "home";
  const href = (k) => files ? (k === "home" ? "index.html" : k + ".html") : (k === "home" ? "/" : "/" + k);

  const nav = document.getElementById("pages");
  if (nav) {
    nav.setAttribute("aria-label", "Pages");
    nav.innerHTML = PAGES.filter(([k]) => !(files && (k === "map" || k === "tx"))).map(([k, label, title]) =>
      `<a href="${href(k)}" data-page="${k}" title="${title}"${k === "map" ? ' id="map-link"' : ""}${k === "tx" ? ' id="tx-link"' : ""}${k === current ? ' aria-current="page"' : ""}${k === "tx" && current !== "tx" ? " hidden" : ""}>${label.replace("&", "&amp;")}</a>`).join("");
  }

  window.sdrboxNav = {
    current,
    pages: PAGES.map(([k, label]) => ({key: k, label, href: href(k)})),
    label: (k) => (PAGES.find((p) => p[0] === k) || [k, k])[1],
    href,
    // The Transmit tab shows only when the box has the transmit console
    // (status.tx_guard.console), and says when it is on the air.
    transmit(txc) {
      const a = document.getElementById("tx-link");
      if (!a) return;
      a.hidden = !txc && current !== "tx";
      if (!txc) return;
      a.classList.toggle("on-air", !!txc.on_air);
      a.textContent = txc.on_air ? `ON AIR ${txc.freq}` : txc.enabled ? "Transmit" : "Transmit (off)";
    },
  };
  // The map page has no status stream: ask once whether to show Transmit.
  if (current === "map" && !files) {
    fetch("/api/tx").then((r) => r.ok ? r.json() : null).then((j) => j && window.sdrboxNav.transmit(j.console)).catch(() => {});
  }
})();
