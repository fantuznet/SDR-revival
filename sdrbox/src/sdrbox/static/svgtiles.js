// The street map under a small SVG drawing (TDOA panel, kiosk). The tiles come
// from sdrbox (/api/basemap, cached on the box), so the page itself asks
// nobody else, and the drawing works without them. The Map page, the RF map
// and the antenna survey draw on a canvas and have their own.
//
//   const map = sdrboxSvgTiles(api);   // api: the page's fetch
//   const res = await map.draw(group, place);
//     group  an <svg> or <g> that holds nothing else
//     place  {width, at({lat, lon}) -> [x, y], bounds: {west, east, north, south}},
//            or null to take the map away
//     res    {enabled, wanted, got, attribution}, or null when a later call took over
"use strict";
function sdrboxSvgTiles(api, maxTiles = 24) {
  let basemap = null;      // /api/basemap, asked once
  let asking = null;       // that question while it is out: every draw until the answer waits for the same one
  const runs = new WeakMap(); // group -> number of its newest draw
  const tiles = new Map(); // "z/x/y" -> {at, missing, url: Promise of a blob URL or ""}

  const tileLon = (x, z) => x / 2 ** z * 360 - 180;
  const tileLat = (y, z) => Math.atan(Math.sinh(Math.PI * (1 - 2 * y / 2 ** z))) * 180 / Math.PI;
  const tileX = (lon, z) => (lon + 180) / 360 * 2 ** z;
  const tileY = (lat, z) => (1 - Math.asinh(Math.tan(lat * Math.PI / 180)) / Math.PI) / 2 * 2 ** z;

  // The tiles that cover the drawing, at about one tile pixel per unit of it.
  function covering({width, bounds: {west, east, north, south}}) {
    let z = Math.round(Math.log2(360 * width / ((east - west) * 256)));
    z = Math.max(basemap.min_zoom ?? 0, Math.min(z, basemap.max_zoom ?? 19));
    for (;; z--) {
      const lim = (v) => Math.max(0, Math.min(2 ** z - 1, Math.floor(v)));
      const x0 = lim(tileX(west, z)), x1 = lim(tileX(east, z)), y0 = lim(tileY(north, z)), y1 = lim(tileY(south, z));
      if (z > 0 && (x1 - x0 + 1) * (y1 - y0 + 1) > maxTiles) continue;
      const out = [];
      for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) out.push(`${z}/${x}/${y}`);
      return out;
    }
  }

  function tile(key) {
    const kept = tiles.get(key);
    // A missing tile is asked again a minute later: the box may be back online.
    if (kept && !(kept.missing && Date.now() - kept.at > 60000)) return kept.url;
    const t = {at: Date.now(), missing: false};
    t.url = api("/api/basemap/" + key).then(async (r) => (r.status === 200 ? URL.createObjectURL(await r.blob()) : ""))
      .catch(() => "").then((url) => { t.missing = !url; return url; });
    tiles.set(key, t);
    if (tiles.size > 4 * maxTiles) {
      const [oldest, gone] = tiles.entries().next().value;
      gone.url.then((url) => url && URL.revokeObjectURL(url));
      tiles.delete(oldest);
    }
    return t.url;
  }

  async function draw(group, place) {
    const run = (runs.get(group) || 0) + 1;
    runs.set(group, run);
    if (place && !basemap) {
      asking ??= api("/api/basemap").then((r) => (r.ok ? r.json() : null)).catch(() => null)
        .then((answer) => { basemap = answer; asking = null; });
      await asking;
      if (run !== runs.get(group)) return null;
    }
    const keys = place && basemap?.enabled ? covering(place) : [];
    for (const el of [...group.children]) if (!keys.includes(el.dataset.tile)) el.remove();
    const have = new Map([...group.children].map((el) => [el.dataset.tile, el]));
    const urls = keys.map((key) => {
      let el = have.get(key);
      if (!el) {
        el = document.createElementNS("http://www.w3.org/2000/svg", "image");
        el.dataset.tile = key;
        el.setAttribute("preserveAspectRatio", "none");
        group.append(el);
      }
      const [z, x, y] = key.split("/").map(Number);
      const [x0, y0] = place.at({lat: tileLat(y, z), lon: tileLon(x, z)}), [x1, y1] = place.at({lat: tileLat(y + 1, z), lon: tileLon(x + 1, z)});
      // Half a unit over its neighbours: no hairline between tiles.
      for (const [name, v] of Object.entries({x: x0, y: y0, width: x1 - x0 + 0.5, height: y1 - y0 + 0.5})) el.setAttribute(name, v.toFixed(2));
      return tile(key).then((url) => { if (url && el.getAttribute("href") !== url) el.setAttribute("href", url); return url; });
    });
    const got = (await Promise.all(urls)).filter(Boolean).length;
    if (run !== runs.get(group)) return null;
    return {enabled: !!basemap?.enabled, wanted: keys.length, got, attribution: (got && basemap.attribution) || ""};
  }
  return {draw};
}
