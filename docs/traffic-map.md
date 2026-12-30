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
| Sondes and other | [weather balloons](inventions.md#radiosonde) (`sdrdsp invent live radiosonde`, or a radio's menu), [ADS-C reports in ACARS messages](ais-acars.md#aircraft-positions-in-ads-c-reports), any other decode with `lat`/`lon` | star |
| WSPR spots | the WSPR log (`--wspr-log`, the same file as the WSPR and APRS panel) | the sender's locator square, green (strong) to red (weak); the path from the box when zoomed out |
| FT8 and FT4 spots | the log of WSJT-X or JTDX ([`--ft8-log`](#ft8-and-ft4-spots)), and all digital modes but WSPR that [OpenWebRX+ reports](home-assistant.md#decodes-from-openwebrx-into-the-message-log) | the same: one square per locator, coloured by its strongest station |
| Satellites | the satellites in `schedules:` plus `map: satellites:` (default ISS) | where it is, its footprint (where it is above the horizon) and its ground track 30 min back, 90 min ahead |
| Receivers | the box, edge nodes and TDOA nodes (`/api/location`, set on the RF map) | triangle |
| Measured antenna coverage | the antenna survey, when the box has it (`/api/survey/layer`) | coloured wedges per direction, one outline per receiver |
| ADS-B range per receiver | the ADS-B comparison, when several receivers feed ADS-B (`/api/adsb/compare`) | dashed outline of the furthest aircraft per 15° per receiver |
| Missed aircraft (online data) | [adsb.fi](https://adsb.fi/), only after **Compare** is pressed (`/api/adsb/online`); off at first | circles with a cross: in the air, but not heard; wedges from red to green: share heard by direction and distance ([what counts](adsb.md#what-the-antenna-misses)) |
| Received points (30 days) | the [3D reception map](reception-3d.md) (`/api/reception/layer`), for the antenna as it is now; off at first | small dots: blue direct, orange bent over a ridge, pink from beyond the terrain; dotted outline of the reach; thin purple outlines: beyond them an aircraft at 1500, 3000 or 10,000 m is behind the terrain |
| Fox hunt bearings | the readings of a [fox hunt](tracks.md#fox-hunt) that have a bearing and a place (`/api/fox/layer`); the newest hunt, or another from the list | a line from each place, as wide as it is unsure, a cross where they meet and the area the fox is in 95 % of the time |
| Digital stations (register) | the fixed DMR and TETRA stations a public repeater register places near the box, joined to the [network watch](network-watch.md) (`/api/map/digital`) | a circle with a short mast, coloured by how it came in during the chosen **Time**: filled teal heard in the last 10 minutes (with level, read share and load), pale teal heard earlier (with how long ago), grey outline listened for but silent, faint dotted not listened to |

The **Missed aircraft** comparison needs a current local receiver feed.
A missing or malformed list, or a timestamp more than 30 seconds from the
box clock, cannot establish a miss. If no local feed qualifies, the map
skips that comparison and starts a new 30-second observation window on
recovery. A fresh empty list counts. Legacy lists without timestamps use
read time with a warning that the age cannot be verified.

The digital-stations layer draws only stations a register gives a place to. A
channel that was heard and that no register names is **not** guessed onto the map;
it is listed under the layer as "place unknown", with its system and frequency, and
with how long ago if it is not heard now. For a station heard earlier the box beside
it reports a later channel check when more than ten minutes separate the
last reception and a scan. It distinguishes a check by a receiver that
previously heard that channel from other scans. A scan cannot confirm
transmitter activity or identify a particular co-channel station. When no network watch is running,
the layer says so: all of it is then from before. It shows the end of the chosen
time, also while you replay. A DMR
repeater whose register entry has another colour code than the one heard does not
count as heard. Where several stations share a frequency and nothing tells them
apart, all are drawn as heard and each says "this one or another of 2". The
380–400 MHz band (the authorities' networks) is never placed or listed. This
layer only classifies and places public, receive-only information; it decodes no
voice, message or radio number.

With a [fleet](fleet.md#other-boxes-on-the-map), the traffic layers also show
what the paired boxes heard in the last hour.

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
- The **km / miles** switch in the header changes the distances, heights and
  speeds ([dashboard.md](dashboard.md#kilometres-or-miles)).
- Layer and overlay choices are kept in the browser.
- `/map?hunt=NAME` opens on the bearings of one fox hunt. **point at it** leads to
  the [Point page](pointing.md).

The base map comes from sdrbox's tile proxy (`/api/basemap`, see
[dashboard.md](dashboard.md#real-map-above-or-below-the-heatmap)): a box without internet shows the
tiles it cached before, or the traffic on a plain background. `sdrbox serve
--map-tiles off` turns tiles off.

The map fits the available screen and caps its drawing buffer at the pixel
count of a 4K display (3840 × 2160). Each browser tab requests up to eight
tiles at once from the box. Very wide views use a coarser street layer to
keep the visible tile count at or below 160. This leaves the receiver and
traffic coordinates unchanged.

### Open a sender

Open `/map?focus=aprs:HB9XYZ-9` to select one sender, centre the map on
its latest position and open the details. The key matches the full
`kind:ident` used by [Tracks](tracks.md#tracks), including the APRS SSID.
A bookmarked centre and zoom in the URL fragment take precedence. Use
**Center** to return to the marker or **follow** to keep it centred.

Links from Tracks carry the table or timeline window in seconds. The
APRS callsign log passes up to seven days. A link can temporarily reveal
a hidden layer and change the time window without replacing saved choices.
**Show full path** highlights up to 400 positions in the window, ending at
the replay time when replaying. Clear it to use the ordinary trail length.
Repeated positions at the same spot share a marker.

The details mark a position **stale** after 5 minutes for aircraft,
30 minutes for ships and 1 hour for other tracks. If there is no position,
check the time window, replay slider and filter. [Busy windows](#a-busy-window) can leave
out decodes. **Messages from around here** opens the
[Message log](dashboard.md#search-by-place) with everything sent from within 5 km, at any time. The map skips invalid coordinates and the decoder's
zero latitude, zero longitude placeholder.

### Weather balloons

A [balloon](inventions.md#radiosonde) that climbs or falls also shows where it
is expected to land: a dashed line, a cross and a circle that holds the likely
landings, with the place, the time and the distance from the box in the
details. The forecast uses the winds the balloon met itself, needs 1 km of
climb or fall to begin, and is not shown in a replay.
[How it is worked out](inventions.md#radiosonde), and what it does not know.

### FT8 and FT4 spots

[WSJT-X](https://wsjt.sourceforge.io/wsjtx.html) and
[JTDX](https://github.com/jtdx-project/jtdx) write every message they
decode to `ALL.TXT`. sdrbox reads that file and puts the stations that sent
their locator on the map: those calling CQ, the first answer to one, and
contest exchanges with a locator. Reports and goodbyes carry no locator and are
left out. So is a station whose call the program shows as `<...>`: it was sent as
a short code, and the program has not heard the call in full.

The service runs as its own user and cannot read your home folder, so keep the
log where both can reach it, once, with WSJT-X closed:

```bash
sudo install -d -o "$USER" -g plugdev -m 2750 /var/lib/sdrbox/wsjtx
mv ~/.local/share/WSJT-X/ALL.TXT /var/lib/sdrbox/wsjtx/ 2>/dev/null
ln -s /var/lib/sdrbox/wsjtx/ALL.TXT ~/.local/share/WSJT-X/ALL.TXT
```

That is where sdrbox looks. Your user needs to be in the `plugdev` group, which
the installer does. **File > Erase ALL.TXT** in WSJT-X removes the link and not
the log: repeat the last line after it. Purging the sdrbox package deletes the
folder and the log in it.

WSJT-X can also begin a new file every month (**Save > Split ALL.TXT monthly**).
Then it needs a link for each month to come:

```bash
for month in $(seq -w 12); do
  ln -s "/var/lib/sdrbox/wsjtx/2027-$month-ALL.TXT" ~/.local/share/WSJT-X/
done
```

JTDX always begins a new file every month, such as `202701_ALL.TXT`. Make the folder
as above. Then, with JTDX closed, move the files it has once, and give it the links for
a year:

```bash
mv ~/.local/share/JTDX/*_ALL.TXT /var/lib/sdrbox/wsjtx/ 2>/dev/null
for month in $(seq -w 12); do
  ln -s "/var/lib/sdrbox/wsjtx/2027${month}_ALL.TXT" ~/.local/share/JTDX/
done
```

In the settings of JTDX, **Recording to ALL.TXT** has to be on **decoded messages**, as it
is at first. WSJT-X and JTDX may share the folder.

sdrbox reads each program's newest `...ALL.TXT` in the folder, and the one before it as
long as its last hours are in the time on the map. `sdrbox serve --ft8-log PATH` reads
another file or folder.

On a busy band the map shows the newest 20,000 messages, about three hours, and
says so. The size of the log does not matter: only its last 2 MB are read.

WSJT-X 2.1 to 3.0 write the format this reads, also while listening for a
SuperFox. The map says so if the log has another one, such as that of WSJT-X 1.

JTDX writes the frequency on a line of its own: when it starts, when the frequency
changes and after midnight. sdrbox looks for the last such line in the 20 MB before
the part it reads, more than a day of a busy band, and in a new month's file also at
the end of the file before it. If there is none, the stations are on the map
with **band unknown**, and the map says how many.

Tested with WSJT-X 2.7 and 3.0 themselves, on recordings of made-up stations from
WSJT-X's own simulators
([wsjtx-reference.sh](../scripts/ci/wsjtx-reference.sh)): the map shows the
stations and locators that WSJT-X decodes. JTDX itself was not run: its format is taken
from the source of version 2.2.159, and tested on made-up lines. A real band has not been
tried ([#337](https://github.com/fantuznet/SDR-revival/issues/337)).

## Data

The positions come from the message store (kept 30 days by default,
[message store](../sdrbox/README.md#message-store)), so the map needs `sdrbox serve` with the store
on; without it only live aircraft are shown.

### A busy window

The map reads only the decodes that say where they came from, and at most 25,000 at once.
What has no place, such as the looks of the [network watch](network-watch.md), takes neither
time nor room. When the time window holds more (many aircraft over 24 hours or more), it
reads those in the part you see and a little around it, and reads again when you move or
zoom. The line below the controls says so, with the numbers.

- Lists, counts and trails are then those of that part. A trail ends where the part ends, and a
  selected sender that is outside it is not found until you go there.
- When even the part in view holds more, the newest 25,000 of it are shown. Zoom in, or pick a
  shorter time.
- For some minutes after an update, until the
  [index by place](../sdrbox/README.md#search-by-place) is made, the map reads the newest
  25,000 decodes of the window from everywhere, with a place or without.

Satellites, optional, in the stations file:

```yaml
map:
  satellites: [ISS, SO-50, METEOR-M2-4]
```

Their orbital elements are fetched in the background, like the scheduler's
(`satellites:` section, CelesTrak by default); an offline box uses the last
ones it has.

With `--simulate demo` the map shows made-up traffic that moves (a car on
APRS, a balloon, aircraft, ships, a sensor, a radiosonde, WSPR and FT8 spots
and the ISS).

## API

```text
GET /map                          the page
    ?focus=adsb:4b1805            select a sender
    &window=21600                 optional time selector value in seconds
GET /api/map/traffic              tracks per layer
    ?window=3600                  seconds back from `until` (60 s .. 7 days)
    &until=<unix time>            end of the window (default now)
    &layers=aprs,adsb,ais,ism,other,wspr,ft8
    &boxes=1                      also what paired boxes heard (only without `until`)
    &area=46,6,47,8               south,west,north,east: read only this part, if the
                                  window is busy; `area` in the answer says whether it did
GET /api/map/satellites           position, footprint and ground track of each satellite
GET /api/map/digital              fixed DMR/TETRA stations the registers place, with reception
    ?hours=24                     how far back the network view reaches (0.1 to 168)
```

`/api/map/digital` answers `{placed: [{system, hz, name, site, code, credit, lat,
lon, reception}], unplaced: [{system, hz, site, reception, reason}], counts,
within_km, home, hours, netwatch, running}`. `netwatch` says that the box can run a
network watch and `running` that one runs now. `reception` is `{state, missed,
level_db, read_share, load, last, radios, one_of}` with `state` one of `heard` (in the
last 10 minutes), `heard earlier`, `not heard` (a radio listened) or `not listened`,
all within `hours`. `missed` is true when a radio listened and did not hear it: for
`heard earlier`, since then. The level, the share and the load are those of the whole
time. `one_of` is the number of stations that the channel heard may be.
`placed` are the register stations; `unplaced` are channels heard
that no register names, with `reason`. Nothing in 380–400 MHz appears in either.

Live requests include stored decodes up to and including the current clock
tick. An explicit `until` is exclusive so adjacent history windows can
share a boundary without duplicating a decode.

A track is `{id, kind, layer, ident, label, stations, first, last, count,
points: [[time, lat, lon, alt_m], ...], km, bearing, ...}` with the newest
position's course, speed, symbol and so on. `positions.position_of(kind,
data)` in sdrbox turns any decoded message into a position; other features
use it too. Track IDs use the decoder kind, so ACARS tracks on the
`other` layer have the prefix `acars:`. APRS objects use `aprs:obj:`
followed by the object name.

A weather balloon can also have `landing`: `{lat, lon, radius_km, time, phase,
path: [[lat, lon], ...], burst_m, km, bearing}`, where `burst_m` is the height
assumed for the burst while it climbs, and `km` and `bearing` start at the box.

## Ideas not built yet

- Meshtastic and LoRa APRS nodes.
- APRS-IS or other internet sources as a second, clearly marked layer.
