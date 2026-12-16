# The dashboard

`sdrbox serve` runs the stations and serves one page at `http://<box>:8080`:
the receivers, the stations, health, decodes, the message log, schedules and
the OpenWebRX+ bridge. A separate page, `/tx`, transmits from the HackRF or
the bladeRF for licensed amateurs, when turned on: [transmit.md](transmit.md).

![dashboard](img/sdrbox-dashboard.png)

Try it in a browser without installing anything: the
[dashboard replay](https://fantuznet.github.io/SDR-revival/dashboard/) on
the demo website is this page fed a recording of
`sdrbox serve --simulate demo` ([how it is built](demo-site.md)).

## Live updates

The page keeps one connection open to `/api/events` (server-sent events) and
redraws when something changes: a station starts or stops, a job restarts, a
decode arrives. The header shows **live**. When a proxy or browser cannot keep
the stream open, the page falls back to asking every 2 seconds and the
header shows **polling**.

The first event carries the whole status; after that only the parts that
changed and the new decodes are sent (`?delta=1`), so a busy box sends
well under a kilobyte per update instead of the whole status every second.
The server builds one snapshot per second for every open page, and a job's
last output lines stay in the log viewer (only a failed job's last lines
come with the status). Pages, scripts and JSON are sent gzip-compressed.

Panels draw, and fetch their own data, only while they are on screen or
near it, and not at all in a background tab: scroll to one and it catches
up at once. The bar under the header jumps to each panel; **Hide** on a
panel's heading folds it away (remembered in this browser), and a folded
panel does no work. What the page may cost is held to a budget in CI:
[`perf/dashboard-budget.json`](../perf/dashboard-budget.json) (first load,
event sizes, requests, drawing time, DOM size, memory growth), with the
numbers in the job summary of "Dashboard in a browser".

## Every radio's menu

Each receiver card has one dropdown and a **Start** button. The dropdown
lists the radio's own stations first, then **everything that radio can do**,
from one capability table (`sdrbox/src/sdrbox/capabilities.py`), so new
features are found by opening the menu:

| Group | Entries |
| --- | --- |
| Use it yourself | **Free for SDR++ / GNU Radio (explore)**: stops the radio's job and leaves it idle; **Live spectrum and waterfall** |
| Decode | aircraft (readsb), ISM sensors 433 and 868 MHz (rtl_433), APRS (Dire Wolf), ships (AIS-catcher), ACARS (acarsdec), pagers on DAPNET (multimon-ng) |
| Listen | 2 m and 70 cm calling frequencies and the 121.5 MHz airband guard, with signal events; the 433 and 868 MHz burst hunter |
| Record | a Meteor-M LRPT pass |
| Experiments | every `sdrdsp invent` experiment: the ones this radio can run live (IQ, or a decoder pipe or sweep sdrdsp runs), the rest greyed out with the reason ([live input](inventions.md#live-input-sdrdsp-invent-live)) |
| Transmit | shown, never started: receive-only radios say so, the HackRF and bladeRF point to `sdrdsp tx-test` |
| About this radio | range (with converter boards), bit depth, sample rates, transmit, bias tee, 10 MHz input |

What the hardware cannot do stays in the list, greyed out, with the reason
next to it: the bladeRF without its XB-200 does not reach 2 m, VLF
experiments need a radio that tunes below 60 kHz, an edge-node radio cannot
run tools that open the USB device. Converter boards count only when the
device entry declares them, nothing is assumed: `upconverter: spyverter` gives
the Airspy HF (and VLF), the XB-200 (`xb200: auto` option) gives the bladeRF
60 kHz to 300 MHz, `direct_samp: 2` gives an RTL-SDR Blog V3 HF.

```yaml
devices:
  airspy: {match: {driver: airspy}, upconverter: spyverter}   # only if one is fitted
```

A station with `offset:` on a device that declares no upconverter shows a
health warning ("upconverter"), so an old stations file that assumed a
SpyVerter is easy to spot.

A menu entry runs as a **menu station** named `<feature>@<radio>`: the same
supervisor, lease and TX guard as a station from the stations file, tagged
*menu* in the stations table, one per radio, gone after **Free**. To keep
one, add it as a station (**Edit** / **Add station**).

"Explore" used to be a station the setup wizard made for the HackRF only
(`explore: {device: hackrf, run: free}`): it is not a hardware feature,
just a radio left idle for SDR++, GNU Radio (`gnuradio/rx_explorer_hackrf.grc`)
or the PortaPack. Every radio now offers it.

## Live spectrum

The **Live spectrum** panel shows a radio's band as it is now: the power
spectrum on top (with peak hold and the radio's stations marked) and a
waterfall scrolling under it, 10 rows a second. Pick a radio, type the
centre frequency in MHz, pick the width (sample rate) and the FFT size, and
press **Start**. Move the pointer over it to read frequency and level;
double-click to centre there. A recording from the capture workbench plays
the same way, at its own speed, in a loop.

![Live spectrum of a simulated 2 m band: carriers, an FM voice channel, packet bursts and a sweeping weak carrier](img/live-spectrum.png)

Only one program can open a radio, so:

- a radio a station is using is greyed out (use OpenWebRX+ for that one);
- while the view runs it holds the radio (lease owner `spectrum view`), so
  nothing else opens it meanwhile;
- a station always wins: starting a station on that radio, or **Free**,
  stops the view at once and the panel says why;
- the view lets go of the radio a few seconds after the last page that
  shows it closes, or when the browser tab is hidden.

Every page watching the same radio shares one `sdrdsp spectrum` process; a
retune moves all of them. At most four run at once (a Pi 3 keeps up with
that). With `--simulate demo` every radio shows a made-up busy band at the
tuned frequency (also radios whose stand-in station runs), so the panel and
the [kiosk](kiosk.md) can be tried without hardware. `--no-spectrum` turns
the panel off.

The rows come from `sdrdsp spectrum` (numpy, plus SoapySDR's Python module
for a radio), which also works on its own:

```sh
python3 -m sdrdsp spectrum --simulate --freq 144.8M --rate 2.4M --frames 20
python3 -m sdrdsp spectrum --source rtlsdr:serial=00000001 --freq 433.92M --gain 30
python3 -m sdrdsp spectrum --source file:/srv/sdr/recordings/aprs.sigmf-meta --loop
```

It prints JSON lines: a `start` line (frequency, sample rate, bins, rows per
second), then one `row` per 1/fps seconds with `min_db`, `max_db` and
`data`, the bins as base64 bytes 0–255 between the two (lowest frequency
first, averaged over `--average` FFTs), then `end` or `error`. The range
follows the band over a few seconds, so colours stay steady and a row's dB
are still exact: `min_db + byte / 255 * (max_db - min_db)`.

## WSPR and APRS panel

The **WSPR and APRS** panel reads the decoders' logs: WSPR spots per band
(farthest path, best km per watt, day/night/greyline paths) and the latest
spots from wsprd or WSJT-X, and the APRS stations Dire Wolf heard, with
distance, direct or digipeated, weather, and a polar plot around the
antenna. Point it at the logs and your position at start-up (kept in the
service's settings, never in the repository):

```sh
sdrbox serve --wspr-log /var/lib/sdrbox/wspr/ALL_WSPR.TXT --wspr-locator AA00aa \
  --aprs-log /var/lib/sdrbox/aprs/packets.log --radio-home 46.5:7.0
```

The same data is at `GET /api/radiolog`. Decoding uses the sdrdsp package;
details in [inventions.md](inventions.md#wspr).

## Gadgets panel

The **Gadgets** panel is the playful side of the box
([gadgets.md](gadgets.md)): the **sensor bestiary**, every rtl_433 device
type heard in the last 30 days with its class, count, number of
individuals (salted hashes, never IDs) and rarity, plus achievements; and
the **signal hunter**'s latest catches (time, frequency, length, strength
and what the pulse analyzer thinks it is) from `<data dir>/hunt/hunt.jsonl`
(`sdrbox serve --hunt-dir` for another folder). The same data is at
`GET /api/gadgets`.

## Pagers panel

The **Pagers** panel is the POCSAG decoder in one place. Receive only.

- **Listen live**: pick a radio, a channel (DAPNET, the amateur paging
  network, on 439.9875 MHz by default) and the speeds (POCSAG 512, 1200,
  2400, and FLEX if you want it), then press Listen. The radio runs
  multimon-ng as the quick station `pager@<radio>` (any radio: the RTL-SDR
  through rtl_fm, the others through `sdrdsp rx`), checked against the
  radio's range like the feature menu. Stop ends it.
- **Latest pages** from the message store (time, speed, RIC, type and
  text) and **Most paged**: the RICs heard most, their last message and the
  speeds heard. Click a RIC to see only its pages.
- **Decode a recording**: a SigMF file from the data folder, read by
  sdrdsp's own decoder (every speed at once, one wrong bit per codeword
  fixed, either FSK polarity), with the channel if it is not the
  recording's centre. No multimon-ng and no radio needed.
- **Self-test**: made-up pages at 512, 1200 and 2400 baud sent through
  noise and read back, to prove the decoder works on this box.

Most paging outside amateur radio is not meant for the public. When the
stations file names a region whose notes say so (Switzerland: telecom
secrecy), the panel shows that note: decode DAPNET and your own pagers.
API: `GET /api/pagers?days=7&ric=`, `GET /api/pagers/files`,
`POST /api/pagers/start` (`{"device": "nesdr", "freq": "439.9875M",
"modes": ["POCSAG1200"]}`), `POST /api/pagers/decode` (`{"path":
"recordings/...", "freq": "", "baud": "auto"}`), `POST /api/pagers/cancel`
and `POST /api/pagers/demo`.

## ADS-B receivers panel

Every running ADS-B station (from the stations file or a radio's menu)
feeds the merged readsb behind the map on `:8078`, so several radios add
to one map. The **ADS-B receivers** panel compares them over the last 15
minutes: messages per second, aircraft now and with a position, aircraft
seen, aircraft only that receiver heard, furthest range, and the median
signal on the same aircraft against the others. A polar plot draws each
receiver's furthest position per 15° direction over the merged coverage.
**Reset comparison** starts counting again after an antenna or gain
change. Details and test tips: [adsb.md](adsb.md#comparing-the-receivers).

![The ADS-B receivers panel with three simulated receivers (made-up aircraft)](img/adsb-receivers.png)

API: `GET /api/adsb/compare` (the report, the merged readsb's state, each
station's Beast port) and `POST /api/adsb/compare/reset`.

## Invent panel

The **Invent** panel puts the receive-only experiments of
`sdrdsp invent` ([inventions.md](inventions.md)) in the browser. The
catalogue lists every invention with its inventiveness, usefulness and
difficulty ratings (filter by word, sort by best pick, rating or name, or
show only the ones that run live on a radio). Pick one to see what it needs
and how it works, then:

- **Run demo**: the invention's simulated scene, which checks its own answer
  (pass or fail, with the seed you choose);
- **Run** on a recording or log from the data folder (`<data dir>`,
  newest first: SigMF recordings, decoder JSON lines, CSV tables), with
  options as `key=value; key=value` (the `--set` of `sdrdsp invent run`);
- **Radios** under the guide: per radio, whether it can run the invention
  live, or why not (range, a converter, a BLE/WiFi sniffer...);
- **Start live** on a radio: the same quick station as the radio's feature
  menu (`invent-<name>@<radio>`, `sdrdsp invent live`), so the lease and the
  TX guard apply as for any station. A radio the TX guard holds is greyed
  out; a radio that runs another station asks for a second click before that
  station is stopped. Results arrive with the live updates, as a table and a
  plot of each number per block. **Stop** ends the run.

Results are plotted: every list of numbers or records in a result can be
picked as a chart, and the whole result is there as JSON. The analysis runs
in sdrdsp with the distro's python3 (`python3 -m sdrdsp.panel`), one at a
time: the button shows how long it has been running, and **Cancel** (or
the 120 s limit) stops it on the box too; a run started from another tab
shows up with its own Cancel. If the catalogue cannot be read (sdrdsp
missing or broken) the panel says why and offers **Try again**.
`GET /api/invent`, `POST /api/invent/cancel`, `GET /api/invent/files`,
`POST /api/invent/{name}/demo` (`{"seed": 1}`) and
`POST /api/invent/{name}/run` (`{"path": "recordings/...", "set": {}}`).

## Ham info panel

The **Ham info** panel ([ham-info.md](ham-info.md)) shows space weather from
NOAA SWPC (solar flux, sunspots, Kp/A, X-ray class and flares, protons, the
R/S/G scales, alerts and the 3-day forecast), a 24-hour band outlook with
MUF and foF2, sunrise, sunset and grey line, aurora odds, the next satellite
passes, what the box decoded per band and hour, and a list of references
(band plans, Swiss rules, propagation services). A background thread
refreshes it; the page never waits on an outside service and shows the
cached copy, with its age, when the network is down. `GET /api/hamwx` is the
snapshot, `POST /api/hamwx/refresh` fetches every source now (once a minute
at most).

## RF map panel

The **RF map** panel shows `sdrdsp rfmap` ([rf-map.md](rf-map.md)): the
estimated noise around the box for one frequency, on a grid around the
stations file's `location:`. Pick a band (80 m to 2.4 GHz) or type a
frequency, a radius (2 to 40 km) and the detail, then a layer: the
quietness score, total noise, man-made noise from land use, power lines and
railways, the strongest transmitter in the band, front-end overload from all
strong signals, WiFi density, or the ITU-R P.372 environment. Hover a cell
for every layer at that spot. On top: the box (cross), the suggested quiet
sites (numbered, also listed with a map link), transmitters (triangles,
filled when they are in the band) and lines. A strip shows the box's spot
across all the bands.

The data is what `sdrdsp rfmap fetch` and `sdrdsp rfmap import` stored
(`sdrbox serve --rfmap-dir` for another folder than
`<context store>/rfmap`). Without data or without a location the panel
shows sdrdsp's made-up demo town and says so; **demo scene** shows it on
purpose, **terrain** shadows transmitters with the terrain tiles. These are
estimates from open data: a measurement at the spot settles it.
Terrain shading is slow (about 10 s per map on a fast PC, minutes at the
finest detail on an old one): the panel shows how long it has been working,
**Cancel** stops it, and choosing another band or option replaces the map
being computed instead of queueing behind it (here and on the box).
`GET /api/rfmap?freq=145M&radius=15k&cells=61&count=5&demo=0&terrain=0`,
`POST /api/rfmap/cancel`.

### Real map under (or over) the RF layer

The RF map can draw a real street map with it, so a quiet cell becomes "that
field behind the railway". **Map** picks where it goes: **over the RF layer**
(translucent, the default: roads and names on top, the noise colours stay
readable) or **under the RF layer** (the RF colours translucent on the map),
or off. The slider sets how much of the map shows (0 to 100 %). The choice
is kept in the browser. The demo town is made up, so it never gets a real
map under it.

The browser does not talk to a tile server: sdrbox fetches each tile once,
keeps it in `<data dir>/tiles` and serves it from there, so every browser on
the LAN shares one cache and a box that goes offline keeps showing the tiles
it has seen. Without internet and without cached tiles the panel says so and
shows the RF layer alone, which works exactly as before.

The default source is OpenStreetMap's tile server, used the way its
[tile usage policy](https://operations.osmfoundation.org/policies/tiles/)
asks: credited under the map, a real User-Agent, at most two downloads at a
time, tiles kept at least 7 days, no bulk prefetch, and a pause of a minute
after a refusal or a network error. For another source:

```sh
sdrbox serve --map-tiles 'https://tiles.example.org/{z}/{x}/{y}.png' \
  --map-attribution '© Example maps' --map-max-zoom 18
sdrbox serve --map-tiles /srv/tiles   # a folder of {z}/{x}/{y}.png, for a box never online
sdrbox serve --map-tiles off          # no map at all
```

`SDRBOX_MAP_TILES` sets the same as `--map-tiles`; `--map-cache` moves the
cache and `--map-cache-mb` caps it (300 MB, oldest tiles go first).
`GET /api/basemap` describes the source; `GET /api/basemap/<z>/<x>/<y>` is
one tile (204 No Content when there is none).

### Setting the box's position, and the other stations

**Set the box's position…** turns the canvas into a plain map: drag to move
it, use the wheel or **+**/**−** to zoom, click to put the box there (or type
lat and lon, or **Use this device's position**, which browsers allow only
over https or on localhost). **Save position** writes the stations file's
`location:` (a backup goes to the backup folder, as for station edits; it
needs `sdrbox serve --allow-edit`). The RF map, and every job started from
then on, use the new place at once; running stations keep the old one until
they restart.

Edge nodes (`remotes:`) can get a place the same way: pick one in **place**
and it is saved as `remotes: <name>: location: {lat, lon}`. With
**transmitters, lines, sites** on, the RF map shows every station with a
place: this box (the cross), edge nodes (purple dots) and TDOA nodes from the
`tdoa:` nodes file (orange diamonds). Stations may share a spot (a Pi next
to the PC, two antennas on one roof): markers that would cover each other
are spread on a small ring around the spot, each with a line back to it, and
hovering the spot lists all of them. `GET /api/location` gives the box's
place and the station list; `PUT /api/location` with
`{"lat": .., "lon": .., "station": "pi4"}` sets one (no `station`: the box).

## Job logs

Every station that runs a program has a **Log** button. It shows the last
lines the program printed (its command line and state on top), updated with
the page. The same lines come from
`GET /api/stations/<name>/log?lines=200`.

## Editing stations

With editing on, the Stations panel gets **Add station** and an **Edit**
button per row: device, job, frequency, sample rate, gain, decoder,
OpenWebRX+ profiles, start at boot, and any other keys as `key: value` lines.

- Each change is checked like `sdrbox check`, and against the schedules (a
  station a schedule uses cannot be deleted). A refused change writes nothing
  and the dialog shows why.
- The old file is copied to the backup folder first
  (`/var/lib/sdrbox/backups/stations.yaml.<time>.bak`). Comments in the file
  are not kept by a dashboard edit; the backup has them.
- Only the changed station restarts; the others keep running.
- `args:` (extra command-line arguments) cannot be set from the page; edit
  the file for those. Existing `args` are kept.

Editing is off by default. To turn it on for the packaged service:

```bash
sudo sdrbox token                                   # a login first (below)
echo 'SDRBOX_ARGS=--allow-edit' | sudo tee /etc/default/sdrbox
sudo chgrp plugdev /etc/sdrbox/stations.yaml && sudo chmod g+w /etc/sdrbox/stations.yaml
sudo systemctl restart sdrbox
```

The service runs as user `sdr` in group plugdev, so the file must be
writable by that group. sdrbox warns at start when editing is on without a
token.

## Login token

Without a token the dashboard is open to anyone who can reach port 8080 (keep
it on your LAN). With a token, the page asks for it once per browser and
keeps a login cookie for 30 days.

```bash
sudo sdrbox token               # writes /etc/sdrbox/token (root:plugdev, 0640), prints it
sudo systemctl restart sdrbox
```

sdrbox reads `/etc/sdrbox/token` at start (`--token-file` to use another);
an absent or empty file means no login. Scripts send the token as a header:

```bash
curl -H "Authorization: Bearer $(sudo cat /etc/sdrbox/token)" http://box:8080/api/status
```

**Log out** in the header ends the browser's login. A new token (run
`sudo sdrbox token` again and restart) logs every browser out. Every request
that changes something also needs the header `X-Sdrbox: 1`, so other web
pages open in a LAN browser cannot drive the dashboard.

## API

| Request | What it does |
| --- | --- |
| `GET /api/status` | devices, stations, health, extension data, `editable` |
| `GET /api/events` | server-sent events: `status` with `{status, feed}` when either changes; with `?delta=1`, `status` once and then `delta` with `{status: changed keys, gone, feed_new or feed}` |
| `GET /api/feed?station=&limit=` | newest decodes first |
| `GET /api/stations/{name}/log?lines=` | the job's last output lines |
| `POST /api/stations/{name}/start` / `stop` | start or stop a station |
| `POST /api/devices/{name}/free` | stop everything on a device (for SDR++ or GNU Radio) |
| `GET /api/features` | every radio's menu: hardware facts and each feature with `ok` or `why` ([menus](#every-radios-menu)) |
| `POST /api/devices/{name}/features/{id}/start` | start a menu entry as the station `<id>@<name>`; 409 with the reason when the radio cannot |
| `POST /api/refresh` | rescan USB |
| `GET` / `POST /api/health` | health results / run the checks now |
| `GET /api/config` | the stations as written in the file, devices, whether editing is possible and why not |
| `PUT /api/stations/{name}` | add or change a station: `{"station": {...}, "rename_from": "old"}` |
| `DELETE /api/stations/{name}` | delete a station |
| `GET /api/auth`, `POST /api/login`, `POST /api/logout` | login state, log in with `{"token": ...}`, log out |
| `GET /api/spectrum/sources` | radios (free or why not, default tuning, their stations) and recordings for the live spectrum |
| `GET /api/spectrum/stream?source=device:{name}&freq=&rate=&bins=&fps=&gain=` | server-sent events `start`, `row`, `end`, `error` ([live spectrum](#live-spectrum)); `source=capture:{id}` plays a recording |
| `GET /api/spectrum` | the views running now, their pages and rows |
| `GET /api/calibration` | clock history and drift per radio, antenna ranking ([calibration](calibration.md)) |
| `GET /api/tdoa?last=` | TDOA nodes, references, hunt state and the latest fixes ([TDOA](tdoa.md#hunt-mode-and-the-live-map)) |
| `POST /api/tdoa/hunt?on=true` / `false`, `POST /api/tdoa/run` | start or stop hunt mode, one fix now |
| `GET /api/tdoa/nodes` | each TDOA node: how it records, reachable, round trip, clock offset, radio state |
| `GET /api/tdoa-node`, `POST /api/tdoa-node/record`, `GET`/`DELETE /api/tdoa-node/record/{id}` | on a remote TDOA node: record at an agreed time, fetch the file ([WireGuard](wireguard.md)) |
| `GET /api/invent`, `GET /api/invent/files` | the inventions catalogue; recordings and logs to run them on ([Invent panel](#invent-panel)) |
| `POST /api/invent/{name}/demo` / `run` | an invention's demo `{"seed": 1}`, or a run on a data-folder file `{"path": ..., "set": {...}}` |
| `GET /api/pagers`, `GET /api/pagers/files` | latest POCSAG pages, most-paged RICs, radios that can listen; recordings to decode ([Pagers panel](#pagers-panel)) |
| `POST /api/pagers/start` / `decode` / `demo` | listen on a radio `{"device", "freq", "modes"}`, decode a data-folder recording `{"path", "freq", "baud"}`, the self-test |
| `GET /api/adsb/compare`, `POST /api/adsb/compare/reset` | ADS-B receivers compared, merged readsb state and ports; start the comparison again ([ADS-B receivers panel](#ads-b-receivers-panel)) |
| `GET /api/hamwx` | space weather, band outlook, sun, passes and box statistics ([Ham info panel](#ham-info-panel)) |
| `POST /api/hamwx/refresh` | fetch every space-weather source now (at most once a minute) |
| `GET /api/rfmap?freq=&radius=&cells=&count=&demo=&terrain=` | the RF map layers, quiet sites and band strip ([RF map panel](#rf-map-panel)) |

Messages, schedules and the OpenWebRX+ bridge add their own routes; see
[sdrbox/README.md](../sdrbox/README.md#api). Interactive docs at `/docs`.

## Diagnostics: `sdrbox doctor`

```bash
sudo sdrbox doctor              # sdrbox-doctor-<host>-<time>.md in the current folder
sdrbox doctor --stdout | less
```

One Markdown report, read-only (it starts, stops, flashes and transmits
nothing): OS and kernel, memory and disks, `lsusb` and `lsusb -t`, the usbfs
limit, `SoapySDRUtil --info` and `--find`, `rtl_test -t`, `airspy_info`,
`hackrf_info`, `bladeRF-cli`, kernel modules that grab SDRs, USB lines of the
kernel log, sdrbox and package versions, service state and log, containers,
time sync, the health log and the stations file (checked). Missing tools are
listed in the summary at the top. Tokens and passwords are redacted. Run it
with sudo for the kernel log.
