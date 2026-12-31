// The top row of every sdrbox page: one tab per page (docs/dashboard.md, "Pages").
//
// The dashboard's own pages (Overview ... Lab) are one page, index.html,
// showing other panels: a panel's extension names its page (`page = "track"`,
// sdrbox/extensions.py PAGES, which must list the same pages in the same
// order). Map, Point and Transmit are pages of their own. A page puts
// <nav class="pages" id="pages"></nav> under its header and loads this file.
"use strict";
(() => {
  const PAGES = [
    ["home", "Overview", "Radios, stations, health and the newest decodes"],
    ["guide", "Guide", "Step by step to a goal: what to do, what it takes, and what you have done already"],
    ["decode", "Decoders", "Message log, pagers, sensors"],
    ["track", "Tracking", "Aircraft, GPS, direction finding and hunting"],
    ["spectrum", "Spectrum & RF", "Live spectrum, RF map, antennas, gain, calibration, clock reference"],
    ["ham", "Ham radio", "Space weather, WSPR and APRS, callsigns"],
    ["lab", "Lab", "Captures, recordings, benchmarks, inventions"],
    ["fleet", "Fleet", "Several boxes on one page: health, radios, stations, decodes"],
    ["system", "System", "Storage, backups, diagnostics, bias tee, alerts, host limits"],
    ["map", "Map", "Everything decoded with a position, on a map"],
    ["point", "Point", "Point a directional antenna by hand: meter, bearings, pattern, satellites"],
    ["tx", "Transmit", "Transmit (HackRF, bladeRF; licensed amateurs)"],
  ];
  // The demo website replays the dashboard from files: page.html.
  const files = !!window.SDRBOX_REPLAY;
  const last = location.pathname.replace(/\/+$/, "").split("/").pop().replace(/\.html$/, "");
  const known = PAGES.some(([k]) => k === last);
  const current = known ? last : "home";
  const href = (k) => files ? (k === "home" ? "index.html" : k + ".html") : (k === "home" ? "/" : "/" + k);

  const nav = document.getElementById("pages");
  // Move just the horizontal strip. scrollIntoView here would also move a
  // page that has already landed at its requested panel.
  function reveal(link) {
    if (!link) return;
    const strip = link.parentElement;
    const {left, right} = link.getBoundingClientRect();
    const bounds = strip.getBoundingClientRect();
    if (left < bounds.left || right > bounds.right) {
      strip.scrollLeft += (left + right - bounds.left - bounds.right) / 2;
    }
  }
  function shortcuts(strip) {
    strip.addEventListener("keydown", (event) => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const links = [...strip.querySelectorAll("a[href]:not([hidden])")];
      const i = links.indexOf(event.target);
      if (i < 0) return;
      const last = links.length - 1;
      let next;
      switch (event.key) {
        case "ArrowLeft": next = i ? i - 1 : last; break;
        case "ArrowRight": next = i === last ? 0 : i + 1; break;
        case "Home": next = 0; break;
        case "End": next = last; break;
        default: return;
      }
      event.preventDefault();
      links[next].focus({preventScroll: true});
      reveal(links[next]);
    });
    edges(strip);
  }
  // Navigation loads before dom.js. Transmit never loads dom.js. Keep
  // scroll and style writes out of ResizeObserver delivery on both.
  function onResize(strip, work) {
    let pending = false;
    new ResizeObserver(() => {
      if (pending) return;
      pending = true;
      requestAnimationFrame(() => { pending = false; work(); });
    }).observe(strip);
  }
  if (nav) {
    nav.setAttribute("aria-label", "Pages");
    nav.innerHTML = PAGES.map(([k, label, title]) =>
      `<a href="${href(k)}" data-page="${k}" title="${title}"${k === "map" ? ' id="map-link"' : ""}${k === "tx" ? ' id="tx-link"' : ""}${k === current ? ' aria-current="page"' : ""}${k === "tx" && current !== "tx" ? " hidden" : ""}>${label.replaceAll("&", "&amp;")}</a>`).join("");
  }

  if (nav) shortcuts(nav);
  // Fade the edge a strip can still scroll to (base.css, data-more).
  function edges(strip) {
    const more = () => {
      const left = strip.scrollLeft > 2, right = strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 2;
      const v = left && right ? "both" : left ? "left" : right ? "right" : "";
      if (v) strip.dataset.more = v; else delete strip.dataset.more;
    };
    // Another width brings the current link back only when it was in view before. A strip
    // that somebody moved to reach another link stays: going back between the aim and the
    // end of a press, it took the link away from under the finger, and the press was lost.
    const shown = () => {
      const link = strip.querySelector("a[aria-current]");
      if (!link) return true;
      const {left, right} = link.getBoundingClientRect(), box = strip.getBoundingClientRect();
      return left >= box.left - 1 && right <= box.right + 1;
    };
    let atCurrent = true;
    strip.addEventListener("scroll", () => { atCurrent = shown(); more(); }, {passive: true});
    onResize(strip, () => {
      if (atCurrent) reveal(strip.querySelector("a[aria-current]"));
      more();
    });
    new MutationObserver(more).observe(strip, {childList: true});  // links of panels that load later
    more();
  }

  window.sdrboxNav = {
    current,
    shortcuts,
    reveal,
    onResize,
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
      a.textContent = txc.on_air ? `ON AIR ${txc.freq}` : txc.beacon ? "Transmit · beacon on" : txc.enabled ? "Transmit" : "Transmit (off)";
    },
  };
  // On the way through a guided path (guide.js): its strip goes along to every page.
  if (current !== "guide" && new URLSearchParams(location.search).has("guide")) {
    const script = document.createElement("script");
    script.src = document.currentScript.src.replace("nav.js", "guidebar.js");
    addEventListener("DOMContentLoaded", () => document.body.append(script));
  }
  // The map and Point pages have no status stream: ask once whether to show Transmit.
  if (current === "map" || current === "point") {
    fetch("/api/tx").then((r) => r.ok ? r.json() : null).then((j) => j && window.sdrboxNav.transmit(j.console)).catch(() => {});
  }
})();
