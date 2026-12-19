# Traffic map

The dashboard's **Map** page (`/map`, the **Map** tab in the row of tabs) puts
everything the box decoded with a position on one map, one layer per kind of
traffic:

| Layer | From | Drawn as |
| --- | --- | --- |
| APRS stations | Dire Wolf (plain, compressed, Mic-E positions, objects, items) | dot: filled = heard direct, ring = through a digipeater; diamond = object; a tick shows the heading of a moving station |
| Aircraft | readsb / dump1090: the live `aircraft.json` plus the store's history for trails | arrow along the track, coloured by altitude |
| Ships | AIS-catcher | boat shape along the heading |
| Sensors with GPS | rtl_433 decodes that carry `lat`/`lon` (most sensors have none and stay off the map) | square |
| Sondes and other | any other decode with `lat`/`lon` (radiosondes, ACARS position reports, future decoders) | star |
| WSPR spots | the WSPR log (`--wspr-log`, the same file as the WSPR and APRS panel) | the sender's locator square, green (strong) to red (weak); the path from the box when zoomed out |
| Satellites | the satellites in `schedules:` plus `map: satellites:` (default ISS) | where it is, its footprint (where it is above the horizon) and its ground track 30 min back, 90 min ahead |
| Receivers | the box, edge nodes and TDOA nodes (`/api/location`, set on the RF map) | triangle |
| Measured antenna coverage | the antenna survey, when the box has it (`/api/survey/layer`) | coloured wedges per direction, one outline per receiver |
| ADS-B range per receiver | the ADS-B comparison, when several receivers feed ADS-B (`/api/adsb/compare`) | dashed outline of the furthest aircraft per 15° per receiver |

Overlays: range rings around the box, the Maidenhead grid (fields, squares or
subsquares by zoom), and day and night with the sun's position (the grey
line, for HF).

## Using it

- **Expand map** hides the controls to give the map the whole area below the
  tabs. **Show controls** or **Escape** brings them back. The centre, zoom,
  layer choices and replay position stay in place when you switch layouts.
  On phones the controls sit below the map.
- Drag to move, wheel, double-click or **+ / −** to zoom; **⌂** goes back to
  the box, **⤢** fits everything on the map. The address keeps the view, so
  a bookmark opens the same place.
- With the map focused, use the arrow keys to pan, **Shift** with an arrow
  for a larger step, **+ / −** to zoom and **Home** to return to the box.
  Manual panning releases **follow**.
- **Time**: how far back (15 min to 7 days), how long the trails are, and a
  slider to go back in the window; **▶** replays the whole window in 30 s.
  Markers fade with age.
- **Heard**: everything on the map, newest first, with how long ago and how
  far. The filter matches callsigns, flights, hex codes, MMSI and text.
  Click a row or a marker for its details (position and locator, distance
  and bearing from the box, altitude, speed, course, direct or digipeated,
  which receivers heard it); **follow** keeps it in the middle.
- Hovering the map shows the place under the pointer, its locator, and its
  distance and bearing from the box.
- Layer and overlay choices are kept in the browser.

The base map comes from sdrbox's tile proxy (`/api/basemap`, see
[dashboard.md](dashboard.md#real-map-above-or-below-the-heatmap)): a box without internet shows the
tiles it cached before, or the traffic on a plain background. `sdrbox serve
--map-tiles off` turns tiles off.

The map fits the available screen and caps its drawing buffer at the pixel
count of a 4K display (3840 × 2160). Each browser tab requests up to eight
tiles at once from the box. Very wide views use a coarser street layer to
keep the visible tile count at or below 160. This leaves the receiver and
traffic coordinates unchanged.

## Data

The positions come from the message store (kept 30 days by default,
[message store](../sdrbox/README.md#message-store)), so the map needs `sdrbox serve` with the store
on; without it only live aircraft are shown. A busy window (many aircraft
over 24 hours or more) shows the newest 25,000 decodes and says so.

Satellites, optional, in the stations file:

```yaml
map:
  satellites: [ISS, SO-50, METEOR-M2-4]
```

Their orbital elements are fetched in the background, like the scheduler's
(`satellites:` section, CelesTrak by default); an offline box uses the last
ones it has.

With `--simulate demo` the map shows made-up traffic that moves (a car on
APRS, a balloon, aircraft, ships, a sensor, a radiosonde, WSPR spots and the
ISS).

## API

```text
GET /map                          the page
GET /api/map/traffic              tracks per layer
    ?window=3600                  seconds back from `until` (60 s .. 7 days)
    &until=<unix time>            end of the window (default now)
    &layers=aprs,adsb,ais,ism,other,wspr
GET /api/map/satellites           position, footprint and ground track of each satellite
```

A track is `{id, kind, layer, ident, label, stations, first, last, count,
points: [[time, lat, lon, alt_m], ...], km, bearing, ...}` with the newest
position's course, speed, symbol and so on. `positions.position_of(kind,
data)` in sdrbox turns any decoded message into a position; other features
use it too.

## Ideas not built yet

- A radiosonde decoder station (radiosonde_auto_rx) with a landing
  prediction on the map.
- FT8 / FT4 spots from WSJT-X's `ALL.TXT`, drawn like WSPR.
- Meshtastic and LoRa APRS nodes.
- A heatmap of where each receiver heard things over days, to compare
  antennas over time (the antenna survey measures it once).
- APRS-IS or other internet sources as a second, clearly marked layer.
- The map in the kiosk view.
