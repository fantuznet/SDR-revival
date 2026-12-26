// Light, Dark or Night on every page (docs/dashboard.md, "Light, dark and night").
//
// Every page loads this file first, in its <head>, so that it is painted in
// the right colours from the start. It writes data-theme on <html>: "light",
// "dark" or "night", and base.css holds the colours of each. "Auto" follows
// the device, as the dashboard always did. The choice stays in this browser.
//
// Night is for the eyes of somebody outside in the dark (the Point page with a
// Yagi, a satellite pass): the page gives off red light only, whatever a panel
// draws. A drawing that asks for `dark` gets true for it as well.
//
//   sdrboxTheme.now    "light", "dark" or "night"
//   sdrboxTheme.dark   true for dark and night: what a canvas or a map draws with
//   sdrboxTheme.ink    lines and words on a map or picture; .halo: the rim around them
//   sdrboxTheme.line("#rrggbb")  that colour for a line or a mark, light enough for the dark
//   sdrboxTheme.tile(image)  a tile of the street map in the colours of the theme
//   window "sdrbox-theme" event: the colours have changed, draw again
"use strict";
window.sdrboxTheme = (() => {
  const KEY = "sdrbox.theme";
  const CHOICES = [["auto", "Auto"], ["light", "Light"], ["dark", "Dark"], ["night", "Night"]];
  const root = document.documentElement, device = matchMedia("(prefers-color-scheme: dark)");
  const valid = (v) => (CHOICES.some(([k]) => k === v) ? v : "auto");
  const tiles = new WeakMap(), lines = new Map();  // image or colour -> the same in the dark
  let choice = "auto";
  try { choice = valid(localStorage.getItem(KEY)); } catch { /* private mode */ }

  const theme = {
    now: "light",
    get dark() { return theme.now !== "light"; },
    get choice() { return choice; },
    get ink() { return theme.dark ? "#e6e9ef" : "#1d2330"; },
    get halo() { return theme.dark ? "rgba(11,14,19,.85)" : "rgba(255,255,255,.9)"; },
    line(colour) {
      if (!theme.dark) return colour;
      if (!lines.has(colour)) {
        const rgb = [1, 3, 5].map((i) => parseInt(colour.slice(i, i + 2), 16));
        const bright = .21 * rgb[0] + .72 * rgb[1] + .07 * rgb[2], white = Math.max(0, (130 - bright) / (255 - bright));
        lines.set(colour, "#" + rgb.map((v) => Math.round(v + (255 - v) * white).toString(16).padStart(2, "0")).join(""));
      }
      return lines.get(colour);
    },
    // Street maps are made for paper. In the dark: light becomes dark, water stays
    // blue and woods stay green. Made once for each image, then kept with it.
    tile(image) {
      if (!theme.dark) return image;
      const made = tiles.get(image);
      if (made) return made;
      const [turned, out] = [0, 1].map(() => Object.assign(document.createElement("canvas"), {width: image.width, height: image.height}));
      const lay = (canvas, how, what) => {
        const g = canvas.getContext("2d");
        g.globalCompositeOperation = how;
        if (typeof what === "string") { g.fillStyle = what; g.fillRect(0, 0, canvas.width, canvas.height); } else g.drawImage(what, 0, 0);
      };
      lay(turned, "source-over", image); lay(turned, "difference", "#fff");
      lay(out, "source-over", image); lay(out, "luminosity", turned);
      tiles.set(image, out);
      return out;
    },
    choose(value) {
      choice = valid(value);
      try { if (choice === "auto") localStorage.removeItem(KEY); else localStorage.setItem(KEY, choice); } catch { /* private mode */ }
      apply();
    },
  };

  // The bar of the phone's browser takes the colour of the page's header.
  const bar = document.createElement("meta");
  bar.name = "theme-color";
  document.head.append(bar);

  function apply() {
    const next = choice === "auto" ? (device.matches ? "dark" : "light") : choice;
    const changed = root.dataset.theme !== next;
    theme.now = root.dataset.theme = next;
    bar.content = {light: "#ffffff", dark: "#1b2029", night: "#000000"}[next];
    const pick = document.getElementById("theme");
    if (pick) pick.value = choice;
    if (changed) window.dispatchEvent(new Event("sdrbox-theme"));
  }
  apply();
  device.addEventListener("change", apply);
  // Chosen in another tab: this one follows.
  window.addEventListener("storage", (e) => {
    if (e.key !== KEY && e.key !== null) return;
    choice = valid(e.newValue);
    apply();
  });

  document.addEventListener("DOMContentLoaded", () => {
    // Two filters that base.css uses. For a dialog at night: the brightness of each
    // point, as red. For a street map in an SVG drawing: light and dark turned around.
    document.body.insertAdjacentHTML("beforeend", `<svg width="0" height="0" style="position:absolute" aria-hidden="true">
      <filter id="night-red" color-interpolation-filters="sRGB">
        <feColorMatrix values=".21 .72 .07 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0"/></filter>
      <filter id="map-dark" color-interpolation-filters="sRGB">
        <feColorMatrix values=".46 -1.14 -.12 0 .8  -.34 -.34 -.12 0 .8  -.34 -1.14 .68 0 .8  0 0 0 1 0"/></filter></svg>`);
    // The choice in the header, before the units or whatever stands last there.
    const header = document.querySelector("body > header");
    if (!header) return;
    const pick = document.createElement("select");
    pick.id = "theme";
    pick.title = "Colours in this browser. Auto: as the device says. Night: red on black, for eyes that are used to the dark";
    pick.setAttribute("aria-label", "Colours");
    pick.append(...CHOICES.map(([value, label]) => new Option(label, value)));
    pick.value = choice;
    pick.addEventListener("change", () => theme.choose(pick.value));
    header.insertBefore(pick, document.getElementById("units") || document.getElementById("logout"));
  });
  return theme;
})();
