# The dashboard

The packaged `sdrbox.service` runs the stations and serves the dashboard at
`https://<box>:8080`. A source-tree `sdrbox serve` stays loopback-only and
plain HTTP unless TLS options are supplied. Its panels are grouped on a few pages by what they are
for, with a row of tabs under the header (see [Pages](#pages)): the
**Overview** has the receivers, the stations, health, the newest decodes,
schedules and the OpenWebRX+ bridge. **Map** (`/map`) shows everything
decoded with a position, and **Transmit** (`/tx`) sends from the HackRF or
the bladeRF for licensed amateurs, when turned on: [transmit.md](transmit.md).

![dashboard](img/sdrbox-dashboard.png)

Try it in a browser without installing anything: the
[dashboard replay](https://fantuznet.github.io/SDR-revival/dashboard/) on
the demo website is this page fed a recording of
`sdrbox serve --simulate demo`, with every tab, the map and the touch screen
([how it is built](demo-site.md)).

## Pages

| Tab | Address | Panels |
| --- | --- | --- |
| **Overview** | `/` | Receivers (each radio's card and menu), Stations, Health, [Receiver diagnostics](monitoring.md#receiver-diagnostics), Decoded (newest decodes), [GNSS-SDR](gps.md#one-run-from-overview), Schedule, [Who gets which radio](radio-plan.md), Automation ([recovery, rules, alerts](maintenance.md#recovery-stations-come-back-by-themselves)), [Station report](station-report.md), OpenWebRX+ bridge |
| **Guide** | `/guide` | [Goals and the steps to each](guide.md): Goals, Steps; [Field tests](field-tests.md): what was tried on real radios and what was not |
| **Decoders** | `/decode` | Digital decoders overview (networks, channels heard and watched stations at a glance), Message log, Pagers, [TETRA networks](tetra.md#dashboard), [DMR networks](dmr.md#dashboard), [Networks across radios](network-watch.md), [Station watch](station-watch.md), [Decoder test](decoder-test.md), [Clear calls](#clear-calls-panel), [Satellites worth recording](#satellites-worth-recording-panel), [Weather satellites](#weather-satellites-panel), [Satellite pictures](#satellite-pictures-panel), Sensors |
| **Tracking** | `/track` | ADS-B receivers, GPS, TDOA (direction finding and hunting), Gadgets (signal hunter, bestiary), Tracks (senders over time and their links), Fox hunt ([tracks.md](tracks.md)), [GPS interference](#gps-interference-panel) |
| **Spectrum & RF** | `/spectrum` | Live spectrum, [Side by side](side-by-side.md), [Band occupancy](band-occupancy.md), [Direction finding](bearing.md#compare-setups-before-recording), RF map, Antenna survey, [3D reception map](reception-3d.md), [FM stations](#fm-stations-panel), Gain & sensitivity, Calibration, [Clock reference](clock-reference.md) |
| **Ham radio** | `/ham` | Ham info (space weather, bands), [Rules where you stand](#rules-where-you-stand), HF listening (the frequency to tune for FT8, WSPR, time signals or broadcasts, also behind a converter), WSPR and APRS, Callsign log |
| **Lab** | `/lab` | Captures and Runs, Clean up recordings, Benchmarks, Invent |
| **Fleet** | `/fleet` | [Several boxes on one page](fleet.md): Boxes, Stations on all boxes, Heard on all boxes, Add a box |
| **System** | `/system` | Storage, Backups, Diagnostics report, Bias tee, Alerts, Host ([below](#system-page)), [What goes online](privacy.md), [Station check-up](checkup.md), [Radio history](monitoring.md#radio-history), MQTT and Home Assistant ([when it is set up](home-assistant.md)) |
| **Map** | `/map` | The [traffic map](traffic-map.md) |
| **Point** | `/point` | [Point a directional antenna by hand](pointing.md): meter with a tone, compass rose, bearings, antenna pattern, satellite passes; made for a phone |
| **Transmit** | `/tx` | The [TX page](transmit.md); the tab shows only when it is turned on, and reads **ON AIR** while sending, **beacon on** while a [beacon](transmit.md#repeat-it-a-beacon) waits for its next turn |

The pages share one header, one live connection per open tab and the same
look. Each page loads and draws only its own panels, so a page stays short
and a slow PC does not run every panel at once. A panel that a box does not
have (its feature is not installed or not configured) is simply missing
from its page. Links to a panel work from anywhere:
`https://<box>:8080/track#p-tdoa` opens the Tracking page at the TDOA panel,
unfolded. It stays at the top while the panels above it fill in.

Use Left and Right to move focus along the tab bar, Home or End to reach
the edges and Enter to follow a link. Section links open folded panels.
Browser Back returns to the previous section, including after checking
terrain from an antenna survey.

Why these groups: similar tools split by job rather than by component.
OpenWebRX+ keeps the receiver, the map and the settings apart; tar1090 is a
page for aircraft only; Home Assistant and Grafana dashboards put each area
or topic on its own view, as tabs. Usability guidance for top navigation is
a handful of task-named sections (about five to nine), each one screen or a
few long. The Overview answers "is everything running?", and **Guide** "what
can I do here?": its paths lead through the other pages. The next pages
follow what you do with the radios: read decodes, follow things that move,
look at the RF itself, ham operating, and experiments. **Fleet** answers
"is everything running?" for the other boxes. **System** looks
after the box itself, as Cockpit and the Pi-Star/WPSD dashboards do.

A panel names its page in its extension (`page = "track"`, one of
`PAGES` in `sdrbox/extensions.py`); the tabs are in `static/nav.js`, and a
test checks the two agree.

### On a phone

Every page is made to fit a phone held in one hand:

- The tab row and the jump bar scroll sideways. A fade at the edge shows that more follows.
- What you press is at least 40 pixels high (34 for minor buttons), and fields have
  letters of 16 pixels, because an iPhone zooms into the page at anything smaller.
- A table that is wider than the screen turns each row into a small block, with the
  name of the column before each value. Turn the phone on its side, and it is a table
  again when there is room.
- The [Point page](pointing.md) keeps the meter, the compass rose and the large button
  on one screen, also on a small phone and with the phone on its side.

These rules also hold for a tablet and any other touch screen, except that tables turn
into blocks only on screens up to 600 pixels wide.

### Light, dark and night

The choice at the right of every page's header sets its colours:

| Choice | Colours |
| --- | --- |
| **Auto** | Light or dark, as your device says. This is the default |
| **Light**, **Dark** | Always that one, whatever the device says |
| **Night** | Red on black, for eyes that are used to the dark: a hunt with the [Point page](pointing.md), a satellite pass, field day |

The choice belongs to the browser: it holds for every page and after a restart, other
open tabs follow at once, and other people see their own.

At **Night** the page gives off red light only, as in the astronomy program Stellarium.
After a bright light, eyes need up to 40 minutes to get used to the dark again, and dim
red light [hardly disturbs them](https://stellarium.com/blog/nightmode). Maps, pictures
and waterfalls are red too, so there:

- the RF map goes from dark (quiet) to bright (noisy) instead of from green to red
- the dots of the stations tell their state by shape as well: full is good, a ring is a
  warning, a diamond is a fault

Turn the brightness of the phone down as well: a bright red screen dazzles too. The page
cannot colour what the phone itself draws, such as the keyboard, the list that opens
from a choice, and the browser's own bars. An iPhone can turn all of that red by itself:
**Settings**, **Accessibility**, **Display & Text Size**, **Colour Filters**, **Colour
Tint**, with both sliders to the right
([British Astronomical Association](https://britastro.org/?p=372959)). No phone outdoors
has tried the page yet
([#450](https://github.com/fantuznet/SDR-revival/issues/450)).

Street maps are made for daylight. In dark and at night the box turns their light and
dark around and keeps the colours, so water stays blue.

### Kilometres or miles

Distances are in km and heights in m, or in miles and feet. The country of
your licence decides: miles for the USA and Great Britain with their
territories, km for all others and without a licence. A line in the stations
file wins over that:

```yaml
units: miles        # or km
```

It takes effect when sdrbox restarts. The **km / miles** switch in the header
wins over both, in this browser only. The touch screen follows it when it runs
in the same browser.

Only what you read is converted. The API, the exported files and the stored
values stay in km and m. These are not converted:

- Aircraft altitude and speed in the decodes and tracks are in ft and kt. On
  the map they are in m and km/h, or in ft and kt with miles.
- The height of an antenna, where you type it and in the advice about it, is
  in m. So is the height of the station.
- Solar wind is in km/s, the bending of radio waves in N/km, and WiFi networks
  are counted per km².
- Sensor readings and temperatures stay as the sensor or the source gives them.

## System page

![The System page: storage, backups and the diagnostics report](img/dashboard-system.png)

**System** shows the box itself, for the jobs that used to need a shell:

- **Storage**: the data folder, whether the `SDRBOX-DATA` disk is mounted,
  space used and free against the cleaner's goal, how much of [its
  limit](../sdrbox/README.md#how-large-it-may-get) the message log takes, the last
  `sdrbox clean` run and flash wear ([storage](storage-and-profiles.md)).
- **Backups**: the archives in `--archive-dir` (default
  `/var/backups/sdrbox`, where the weekly timer writes them), with **Back up
  now**, **Verify** and **What restore would write** (a dry run that writes
  nothing). Restoring stays on the command line (`sudo sdrbox restore
  FILE`), because it overwrites settings.
- **Diagnostics report**: the [`sdrbox doctor`](#diagnostics-sdrbox-doctor)
  report, without secrets, positions and names, to copy or download. All probes share one time
  limit, so a stuck tool cannot hang the dashboard. **Download hardware JSON**
  saves a smaller [hardware snapshot](support-levels.md#hardware-snapshot)
  from existing readings without running any probes. Review both files
  before sharing them.
- **Bias tee**: each radio's support, its setting and the stations that turn
  it on ([bias-tee.md](bias-tee.md)). Switching stays on the command line.
- **Alerts**: targets (kinds only: ntfy topics and webhook addresses are not
  shown), open problems and the last send, with **Send test alert**
  ([maintenance.md](maintenance.md)).
- **Host**: the `sdrbox tune` checks, the board and Raspberry Pi power, and
  NVIDIA GPUs ([system-tuning.md](system-tuning.md)); apply and revert stay
  on the command line.
- **What goes online**: every public service that the box asks by itself, one switch that stops
  it all, and the optional question for a new version ([privacy.md](privacy.md)).
- **MQTT and Home Assistant**, with an `mqtt:` section in the stations file only: whether the
  box is connected to the broker, what it told, and how much of each mode came from
  OpenWebRX+ ([home-assistant.md](home-assistant.md)).
- **Station check-up**: noise and carriers that never stop at one radio, and what to do about
  them ([checkup.md](checkup.md)).

Each panel shows its command-line equivalent. **Back up now**, **Verify**,
**Send test alert** and the switches under **What goes online** need `--allow-edit`. The dashboard allows one test
alert per minute across all sessions and both the Automation and System
panels. Demo mode disables test sends.

For packaged installations, enable the [private backup service](security.md#dashboard-backups)
on the host. It requires token login and editing. A restore preview
returns the number of files. Run the displayed dry run on the host to
see their names. The dashboard shows up to 200 archives from the first
4,096 directory entries and flags an incomplete scan.

An explicit `--archive-dir` keeps operations under the dashboard account.
Use a private directory and make sure that account can read all required
sources. With `--simulate`, archives go to `--backup-dir` and hold only
the demo’s stations file and message database.

## No radios found yet

A box set up without radios shows its dashboard all the same. The Overview
starts with **No radios found yet** and a **Find radios** button:

1. Plug the radios in and wait a few seconds.
2. Press **Find radios**. If one answers, the box runs the same setup as on
   its first boot: it writes a stations file for the radios it finds and
   restarts sdrbox. The page loads itself again after some seconds.
3. If none answers, the page says what to check.

The setup also runs by itself at each boot until it has found radios, and by
hand with `sudo sdrbox setup`. The button exists only until then: it never
changes a stations file somebody wrote or a box that is set up. Later radios
go into the [stations file](#editing-stations), or run `sudo sdrbox setup`
again: it adds them and [keeps what you wrote](../sdrbox/README.md#running-setup-again).

The dashboard runs without root rights. The button writes
`/var/lib/sdrbox/find-radios`, which makes `sdrbox-find-radios.path` start
`sdrbox-firstboot.service`; its log is `journalctl -u sdrbox-firstboot`.

On Windows the dashboard belongs to the person who started it. There the button
runs the setup in the same program, which then starts over; what it says is in
the dashboard's window ([windows.md](windows.md#first-stations)).

## Open it from the command line

`sdrbox serve --open` shows the dashboard in the browser as soon as it answers.
When one runs already on that port, it shows that one and starts nothing. The
Windows Start menu entry uses it.

## Typing frequencies

Every box that takes a frequency reads it the same way: `144.8M`,
`144.8 MHz`, `144.8m`, `433920k` and `1.09G` are taken as written, and a
plain number is MHz below 100 000 (`144.8`, `1296`) and Hz above
(`144800000`).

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

The dashboard serves its pages and files under `/static/` with
`Cache-Control: no-cache`. On the next visit the browser checks for updates
before reusing a file. Unchanged scripts and styles can get a short
`304 Not Modified` reply. The file tag includes the file identity and
change time, so replacing a packaged script can invalidate the old copy
even at the same size and modification date. After upgrading from a version without this
header, a hard refresh may be needed once to discard older cached files.

Panels draw, and fetch their own data, only while they are on screen or
near it, and not at all in a background tab: scroll to one and it catches
up at once. The bar under the tabs jumps to each panel of the page; **Hide** on a
panel's heading folds it away (remembered in this browser), and a folded
panel does no work. What the page may cost is held to a budget in CI:
[`perf/dashboard-budget.json`](../perf/dashboard-budget.json) (first load,
event sizes, requests, drawing time, DOM size, memory growth), with the
numbers in the job summary of "Dashboard in a browser".

## One look on every page

The dashboard's pages, the map (`/map`) and the transmit page (`/tx`) share
the row of tabs (`static/nav.js`), the [choice of colours](#light-dark-and-night)
(`static/theme.js`) and one stylesheet, `static/base.css`: colours, type, cards,
tables, buttons and fields. Every panel uses the same parts, so a new panel needs
no styles of its own:

| Part | How a panel writes it |
| --- | --- |
| Panel heading | `<h2>Name <span class="sub">what it is for</span></h2>`, then one or more `.card`; the page adds **Hide** and a jump-bar link |
| A count next to the heading | a `<span>` inside the heading (never replace the heading's text: that drops **Hide**) |
| A part inside a card | `<h3>` |
| Nothing to show yet | `<tr><td class="empty">…</td></tr>` or `<div class="empty">…</div>` |
| Error, note, notice | `class="err"`, `class="muted small"`, `<div class="note warn">` |
| Buttons and fields | plain `<button>`, `<select>`, `<input>`, without a height or font size of their own (13 px letters, larger on a touch screen); `class="primary"` for the main action, `class="small"` for minor ones |
| A table | a plain `<table>` with the names of the columns in its first row, as `<th>`. On a phone it turns into blocks by itself (`static/dom.js`); `class="wide"` keeps a chart in the form of a table as it is |
| Colours | only the variables in `base.css` (`--accent`, `--ok`, `--warn`, `--fail`, `--muted`, `--line`…), also in drawings (`style="stroke:var(--line)"`). Letters on a filled button: `--on-fill` on `--fill`. Then dark and night work too |
| A drawing on a canvas or a map | `sdrboxTheme.ink` and `.halo` for lines and words, `sdrboxTheme.tile(image)` for a street map's tile, and draw again at the window's `sdrbox-theme` event |
| A key to a drawing | tell the marks apart by shape as well (thick and thin, filled, outlined, striped), because all colours are red at night |
| A drawing that follows the size of its place | `sdrboxResized(work).observe(element)` (`dom.js`): the work waits for the next frame, so the browser reports no "ResizeObserver loop" |

State is never told by colour alone, because at night all colours are red.

The "Dashboard in a browser" CI job checks this in light, dark and night
(`test_panels_share_one_look`), and that no page gives off green or blue light at
night and nothing is cut off on a phone (`test_theme_phone.py`). The touch kiosk (`/kiosk`) keeps its own
larger, dark style on purpose.

## Which receivers are shown

**Overview → Receivers** opens with the configured radios that the latest
scan could identify. A radio must match every field in its `match:` entry.
A driver alone works when there is just one match. For several sticks of
the same kind, use each one's full serial number, including leading zeros,
for example `match: {driver: rtlsdr, serial: "00000002"}`. The card shows
the inventory key, including the node name for a remote receiver. A busy
radio stays visible when the controller can still identify it on USB.

Use **Show unavailable** next to **Receivers** to see missing, ambiguous
or unresponsive radios and the reason for each. Unavailable cards disable
**Start** and keep **Free** available for an active job. After reconnecting
a radio, press **Rescan USB** or wait for the next health check.

An explicit `serial` requires a reported serial number. If only a label
or device ID matches that value, the radio stays unavailable in diagnostics
and its stations cannot start. The status API reports `present: false`
and `serial_unverified: true`. Setup keeps the original entry and stations
so you can review them.

Check `sdrbox devices` for the exact values. A dash in the **SERIAL** column
means the driver reported no serial. If an older stations file used a device
ID or label as the serial, verify the radio and replace just that field in
`match`, for example `match: {driver: lime, device_id: "001"}` or
`match: {driver: lime, label: "Workshop"}`. Keep any `node` field for a remote
radio. The combination must identify one receiver. Labels and IDs can change
when a radio reconnects. Operations that require a hardware serial still
need one.

This filter only changes the cards on the current page. The stations file,
station controls and health checks stay intact. **Health** also lists
newly detected radios that still need a stations file entry.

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
| Try it with another program | frees the radio, tuned for another program: FT8 on 20 m (WSJT-X), DAB+ (welle.io), Meteor-M weather images (SatDump), amateur cubesats (gr-satellites), GPS L1 (gnss-sdr); greyed out until the `more-decoders` component is installed |
| Transmit | shown, never started: receive-only radios say so, the HackRF and bladeRF point to the [Transmit page](transmit.md) (`/tx`) or `sdrdsp tx-test` |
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
waterfall scrolling under it, up to 10 rows a second. Pick a radio, type the
centre frequency in MHz, pick the width (sample rate) and the FFT size, and
press **Start**. Or choose a **Band**: it starts at once in the middle of the
band, as narrow as still shows all of it, or as wide as the radio goes. Bands
that the radio cannot tune are greyed out. Move the pointer over the picture
to read frequency and level. Double-click retunes the radio to centre there. A
recording from the capture workbench plays the same way, at its own speed, in
a loop.

### Zoom

The strip above the trace always shows the whole span. Drag across a part of
it to look closer, drag that part to move it, drag its edges to change the
width or click elsewhere to jump there. On the trace and the waterfall,
Ctrl + wheel (⌘ on a Mac) or two fingers zoom around the pointer and a drag
moves. With the trace in focus, `+` and `−` zoom, the arrow keys move and
`Home` or `0` shows everything. **to marker 1** looks closely at the marker.

Zooming does not touch the radio or the other pages that show it. The
waterfall redraws its last 260 rows at the new zoom. When a pixel covers
several bins, the trace shows the strongest and the weakest of them, so a
narrow carrier stays visible at any zoom. **Peak** looks only at what is on
screen. **CSV** always holds the whole span.

Detail comes from the FFT size. At 2.4 MS/s, 1,024 bins are 2.3 kHz apart
and 16,384 bins are 146 Hz apart. A larger FFT needs more samples for each
row, so rows come more slowly at low sample rates.

**auto levels** lets the colour range follow the band. Untick it and type the
lowest and highest dB to compare two bands or antennas with the same colours.

### Lost samples

When the computer or the USB link cannot keep up, samples go missing on their
way from the radio, and the picture does not show it. The panel then says so
above the trace: how often, since when, when last, and about how many seconds
of signal are missing. A short signal can fall into such a gap. An orange mark
at the left edge of the waterfall shows each row with one. The line starts with
"The radio is losing samples" while it goes on, and with "The radio lost
samples" once 20 seconds passed without a new loss. **Start** and **Retune**
count from 0 again.

The panel names what helps: the next lower sample rate this radio has, another
USB port on the computer itself, less work for the computer. Now and then a
radio's driver keeps a loss quiet. The panel finds the longer ones with the
clock and says that the driver did not report them. What the numbers mean for
each radio is in [monitoring](monitoring.md#lost-samples).

### Levels, markers and averaging

**Gain** takes a number of dB, or stays empty for the radio's automatic gain.
Under automatic gain the levels move with the band, so the panel says so;
set a fixed gain to compare levels over time or between antennas.

**FFTs per row** controls the number of Hann-windowed FFTs averaged in
linear power at the receiver (1 to 32, default 4). Press **Start** or
**Retune** to apply a change. A row takes at least
`FFTs per row × bins / sample rate` seconds of samples. The page warns
when that exceeds 0.1 s. For example, 32 FFTs of 4,096 samples at
100 kS/s take 1.31 s. Live reception slows down and consecutive rows
of a recording overlap. Reduce the averaging or FFT size for faster updates.

The trace shows dBFS per FFT bin. A full-scale tone centred on a bin
reads 0 dBFS. A tone between bins spreads over several bins and its
peak reads lower. Use **channel** to measure the power across those bins.

- **trace** shows live rows or smooths the trace and noise density over
  4, 16 or 64 rows in the browser. The mean becomes exponential after
  the first 4, 16 or 64 rows. This leaves the waterfall unchanged.
- **max hold** and **min hold** keep each bin's highest and lowest level
  (red and green); **Reset** starts the averaging and the holds again.
- **Markers**: click the spectrum or the waterfall for marker 1, shift-click
  for marker 2, or press **Peak** for marker 1 on the strongest bin. Each
  marker shows its bin's centre frequency, its level and how far it sits
  over the noise floor. With both, the line shows their frequency and level
  difference. Markers keep their frequency when you retune, and report
  "out of span" if the new span does not contain them.
- **floor** estimates noise density in dBFS/Hz for comparison across FFT
  sizes and sample rates. **Row peak** is the strongest bin of the latest
  row in dBFS. A peak alone cannot establish that a tone is present.
- **channel**: the power over the width around marker 1. This is the sum of
  the bins' power divided by the Hann window's noise bandwidth (1.5 bins).
  The channel uses an odd number of bins and is never wider than the width
  you ask for. **S/N** is the signal over the noise floor in that width.
- **CSV** downloads the trace: each bin's centre frequency in Hz and its
  level, plus the holds that are on.

The floor and row peak are measured before clipping to the colour range.
The trace and markers come from 8-bit rows scaled to that range, so a bin under
the bottom of that range reads at the bottom (a few dB under the floor).
This is good enough for comparisons and S/N. It is not a calibrated power
meter: dBFS depends on the gain, and the box knows no antenna or cable
losses.

The view follows the radio's device entry like its stations do: the
converter boards it declares widen the range (a bladeRF with `xb200: auto`
shows 2 m, an RTL-SDR with `direct_samp: 2` shows HF, an Airspy with
`upconverter: spyverter` shows HF through the SpyVerter while VHF goes
straight in), and its `ppm` corrects the axis. The width menu lists only
rates the radio's driver takes: an Airspy R2 asked for 2.4 MS/s keeps
sampling at 10 MS/s without a word, which would put every signal at the
wrong place. Spectrum and gain tuning require the driver to confirm the
requested sample rate within 1 Hz.

![Live spectrum of a simulated 2 m band, zoomed in on a part of it: the strip on top shows the whole span, the red line holds the strongest levels](img/live-spectrum.png)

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
python3 -m sdrdsp spectrum --source rtlsdr:serial=00000001 --freq 145.25M --near 145.5M:100k
```

The JSON stream opens with `start` (frequency, sample rate, bins, target
rows per second and a `warning` if the FFTs need longer than one row
interval). Each `row` carries `floor_dbfs_hz`, `peak_dbfs`, `min_db`,
`max_db` and `data`, then the stream ends with `end` or `error`.
The floor and peak are null for a silent row.
Decode `data` from base64 and use `min_db + byte / 255 * (max_db - min_db)`
for each displayed bin, lowest frequency first. The colour range follows
the band over a few seconds. Older feeds show an approximate floor from
the displayed bins.

A radio's rows also carry `overflows`, the number of times its driver
reported lost samples since the start, and after a loss `lost_s`,
`lost_first_t` and `lost_last_t`: how many seconds of signal are missing, and
when the first and the last loss came, on the clock of the row's `t`. No FFT
goes across a gap.

With `--near FREQ:SPAN` a row has no picture but the exact levels around one
signal, from all samples (up to 3 million a second), for a level meter: the
[Point page](pointing.md) and the Fox hunt panel use it.

### Comparing noise measurements

`sdrdsp spectrum`, `waterfall`, `autotune` and `noisemap` share the same
noise and tone scales. For complex IQ, the noise bandwidth in Hz is
`enbw_bins × sample_rate / bins`. The Hann window has an equivalent
noise bandwidth of about 1.5 bins. The floor estimate subtracts
`10 log10(noise bandwidth in Hz)` from the median tone-scaled bin and
corrects the median's low bias for white Gaussian noise (about 1.59 dB
for one FFT, 0.37 dB for four). This estimate assumes most bins contain
noise. Strong wideband signals or a narrow survey can skew it.

The waterfall reports the median row density and strongest bin across
the selected time span. Gain and noise sweeps ignore receiver DC and
measure the usable part of the passband. Keep gain and signal path fixed
and compare similar frequency intervals. In particular, doubling the
sample rate at constant noise density doubles total noise power. The
same noise samples relabelled at twice the rate have half the density.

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

## Sensors panel

The **Sensors** panel shows what the ISM sensors around the box report:
one card per sensor that a `decoder: rtl_433` station hears (model, id and
channel tell two sensors of the same kind apart). Each card has the main
reading in large type (temperature, else humidity, power, pressure...),
its lowest and highest value in the window, the change over the last hour
(↑ ↓ →) and a small chart, then every other reading in common units:

| Reading | Unit | From rtl_433 fields |
| --- | --- | --- |
| Temperature (and a second probe) | °C | `temperature_C`, `_F`, `_K`, `temperature_1_C`, `temperature_2_C` |
| Humidity, soil moisture | % | `humidity`, `moisture` |
| Pressure | hPa | `pressure_hPa`, `pressure_kPa`, `pressure_PSI`, `pressure_psi` |
| Wind, gust | km/h | `wind_avg_km_h`, `_m_s`, `_mi_h`, `wind_spd_km_h`, `wind_max_*`, `wind_gust_km_h` |
| Wind direction | ° | `wind_dir_deg` |
| Rain total, rain rate | mm, mm/h | `rain_mm`, `rain_in`, `rain_rate_mm_h`, `rain_rate_in_h` |
| UV index, light | -, lux | `uvi`, `uv_index`, `uv`, `light_lux`, `light_klx` |
| Power, energy, current, voltage | W, kWh, A, V | `power_W`, `energy_kWh`, `total_kWh`, `cumulative_kWh`, `reading_kWh`, `current_A`, `voltage_V` |
| CO2, PM2.5, PM10 | ppm, µg/m³ | `co2_ppm`, `pm2_5_ug_m3`, `pm10_ug_m3`, `estimated_pm10_0_ug_m3` |
| Battery | ok / low / %, V | `battery_ok`, `battery_pct`, `battery_V`, `battery_mV` |
| Signal | dB | `rssi`, `snr` (rtl_433 `-M level`) |

Other values a sensor sends (codes, counters) are listed as they come, and
the card says how many readings arrived and how often (repeats of one burst
count once). **Name** gives a sensor a name ("Garden", "Freezer"),
**Hide** takes it off the panel; both are kept in
`/var/lib/sdrbox/sensors.json` (`sdrbox serve --sensor-names` for another
file). Sensors heard fewer than three times in the window and tyre-pressure
sensors (other people's cars) are left out unless **Passers-by and tyre
sensors** is ticked. rtl_433 marks them with `"type": "TPMS"`; the model is only
the name of the car, such as `Toyota`. The names in the table were compared with the
decoders of rtl_433 23.11 and of December 2026. On the command line:

```sh
sdrbox sensors                  # the last 24 hours
sdrbox sensors --window 7d --all --json
```

The data is at `GET /api/sensors?window=24h&min_count=3&tpms=0&hidden=0`;
`POST /api/sensors/name` with `{"key": "Nexus-TH/12/ch1", "name": "Garden", "hidden": false}`
names or hides one.

### An own sensor

Two small boards make [a weather sensor of your own](../firmware/weather-868/README.md): it sends
temperature, humidity and air pressure at 868 MHz in a way that rtl_433 knows, so it appears here
like one from a shop.

## Callsign log

The **Callsign log** lists every callsign the box heard: APRS packets from
the message log (Dire Wolf stations), WSPR spots from the radio log's
`ALL_WSPR.TXT` (`--wspr-log`) and the FT8, WSPR and similar spots that
[OpenWebRX+ reports](home-assistant.md#decodes-from-openwebrx-into-the-message-log). One row per callsign with its country (from
the prefix, for every country the ITU gives call signs to: `HB9` Switzerland,
`JA` Japan; a visitor such as `F/HB9XYZ` shows as France with a licence from
`CH`), when it was last and first heard, how often, by which station, how far away its
last position was (with `sdrbox serve --radio-home lat:lon`; the place of an
APRS object it sent does not count as its own), its last
message and the digipeater it came through, or for WSPR its locator, best
SNR and bands. A Swiss call sign for data on CB radio (`HE`, a letter and three
digits, such as `HEZ999`) is listed with the tag **CB data**: it is a real call sign,
but no amateur one, and the box accepts it nowhere as one
([cb-radio.md](cb-radio.md#what-the-box-does-with-such-a-call-sign)). APRS objects and tactical names (`WIDE1`, `RELAY`, `BEACON`)
are counted but only listed when **APRS objects and tactical names** is
ticked.

Click a callsign for everything it sent in the last 30 days, a **note** and
a **star** (starred callsigns come first). Notes belong to the callsign
without SSID, so `HB9XYZ-9` and `HB9XYZ-7` share one; they are kept in
`/var/lib/sdrbox/callsigns.json` (`--callsign-notes`). **CSV** exports the
list. On the command line:

```sh
sdrbox calls                    # the last 7 days (same as sdrbox calls list)
sdrbox calls list --window 30d --search HB9 --csv > calls.csv
sdrbox calls show HB9XYZ-9
sdrbox calls show F/HB9XYZ
```

The **Message log** on the **Decoders** page has a time window, **Show more** (up to 1000
rows) and a click on a sender searches for its messages. When the messages of
[paired boxes](fleet.md#one-message-log) are kept here too, it also has a choice of
box: all, this one or another. The CSV holds what the filters show.

The commands that only read the log (`sdrbox messages`, `runs`, `calls`, `netwatch show`) need no
`sudo` on an installed box when you are in the group `plugdev`, also while the service writes to it.

### Search by place

**From around** in the Message log takes a place and a distance, and shows only messages that
were sent from there: `46.5, 7.0`, a locator such as `JN36mm`, or the word `box` for where this
box stands. It works together with the other filters, over the whole log. On the
[Map](traffic-map.md), the details of each sender have a link to it. After an update it takes
some minutes until older messages are found by place, and the panel says up to when
([how it works](../sdrbox/README.md#search-by-place)).

## Clean up recordings

The **Clean up recordings** panel shows how full the data disk is and, for
each recordings folder under the data folder (`SDR_DATA`, `/srv/sdr`), how
many recordings it holds, how big and how old: `iq` (recorder stations),
`recordings` (sdrdsp and workbench captures), `captures`, `audio`,
`satellites`, `decoded`, `hunt`, `tdoa`, `tdoa-node` and `invent`.
`projects`, `backups`, `profiles`, `validation` and `state` are never listed
and never touched.

Deleting always takes two steps. Pick folders, an age and optionally a
minimum size (or tick single recordings under **Show**), press **Preview**:
the panel lists exactly what would go and how much space that frees. Tick
"gone for good" and **Delete** removes that list and nothing else; if a
recording appeared or changed in between, it asks to preview again. Never
deleted: files changed in the last 15 minutes (still being written), SigMF
recordings with annotations or a **Keep** mark (the button sets
`"sdrbox:keep": true` in the `.sigmf-meta`), and folders holding a `.keep`
file. A SigMF recording's `.sigmf-meta` and `.sigmf-data` go together, and
day folders left empty are removed. Separately, the age limits in
`/etc/sdr-box.conf` (`IQ_RETENTION_DAYS` for `iq`, `DECODED_RETENTION_DAYS`
for `decoded`, `audio`, `satellites`) still delete by age through
systemd-tmpfiles, Keep mark or not: move a recording you want for good to
`projects/`.

```sh
sdrbox recordings                                  # sizes per folder
sdrbox recordings list --folder iq --sort largest  # ids, sizes, marks
sdrbox recordings clean --older-than 14d           # shows what would go
sdrbox recordings clean --older-than 14d --folder iq --yes
sdrbox recordings keep 3f2a9c1b7d4e                # protect one recording
```

To keep the dashboard from deleting anything (a shared club box), set
`recordings: {allow_delete: false}` in the stations file; the panel then
only shows sizes and previews.

The walk is deliberately bounded for small hosts: at most 50,000 directory
entries in one refresh, 10,000 entries and 5,000 retained recordings per
folder, 12 directory levels, and 4 MiB per SigMF metadata document. The panel
marks partial counts with `≥` and explains which limit was reached. Preview
and deletion fail closed for an affected folder; malformed, unreadable or
oversized SigMF metadata is treated as protected rather than silently deleted.

## Gadgets panel

The **Gadgets** panel is the playful side of the box
([gadgets.md](gadgets.md)): the **sensor bestiary**, every rtl_433 device
type heard in the last 30 days with its class, count, number of
individuals (salted hashes, never IDs) and rarity, plus achievements; and
the **signal hunter**'s latest catches (time, frequency, length, strength
and what the pulse analyzer thinks it is) from `<data dir>/hunt/hunt.jsonl`
(`sdrbox serve --hunt-dir` for another folder). Each catch also shows what
a decoder made of it at the same moment (rtl_433 within 1.5 s on the same
frequency), and a **Fox** button sends its frequency to the fox-hunt meter;
the heading says whether a hunter station runs now. The same data is at
`GET /api/gadgets`.

## Tracks and fox hunt panels

**Tracks** follows every sender (aircraft, ship, APRS station, pager,
sensor) over time and across radios and decoders, and links what belongs
together: an aircraft and its ACARS, one sender heard by several radios,
hunter bursts a decoder understood, senders always heard together. With **whole log** it
finds a sender in all messages kept and lists [every visit](tracks.md#every-visit-of-a-sender).
**Fox hunt** is a live level meter with a beep for a hidden transmitter,
with readings, bearings and where they cross. The
[Point page](pointing.md) is the same for a phone in the field, with a compass. A
[KrakenSDR or Doppler unit](tracks.md#bearings-from-a-direction-finder) can
take the bearings by itself. **Mark** needs something to
save: a meter level, a bearing, a position or a note. The live **Decoded** feed
shows each decode's sender, level, radio, frequency and how often it was
heard. All three: [tracks.md](tracks.md).

## Pagers panel

The **Pagers** panel is the pager decoders in one place: POCSAG, FLEX and
5-tone. Receive only.

- **Listen live**: pick a radio, a channel (DAPNET, the amateur paging
  network, on 439.9875 MHz by default) and the modes (POCSAG 512, 1200,
  2400 by default; FLEX, FLEX_NEXT and the 5-tone calls ZVEI, CCIR, EEA and
  EIA if you want them; only the modes the installed multimon-ng has are
  offered), then press Listen. The radio runs
  multimon-ng as the quick station `pager@<radio>` (any radio: the RTL-SDR
  through rtl_fm, the others through `sdrdsp rx`), checked against the
  radio's range like the feature menu. Stop ends it.
- **Latest pages** shows the time, speed, RIC, type, text, station and
  [level](tracks.md#aprs-and-pager-levels) from the message store. Live
  sdrdsp stations report periodic channel power in dBFS. Missing or stale
  readings show as unavailable. **Most paged** lists the RICs heard most,
  their last message and the speeds heard. Click a RIC to see only its pages.
- **Decode a recording**: a SigMF file from the data folder, read by
  sdrdsp's own decoders, with the channel if it is not the recording's
  centre: POCSAG (every speed at once, up to two wrong bits per codeword
  fixed, either FSK polarity), FLEX 1600, 5-tone, or all three. No
  multimon-ng and no radio needed. See [gadgets](gadgets.md#pocsag-pages)
  for what each decoder reads.
- **Self-test**: made-up pages at 512, 1200 and 2400 baud sent through
  noise and read back, to prove the decoder works on this box.

Most paging outside amateur radio is not meant for the public. When the
stations file names a region whose notes say so (Switzerland: telecom
secrecy), the panel shows that note: decode DAPNET and your own pagers.
API: `GET /api/pagers?days=7&ric=`, `GET /api/pagers/files`,
`POST /api/pagers/start` (`{"device": "nesdr", "freq": "439.9875M",
"modes": ["POCSAG1200"]}`), `POST /api/pagers/decode` (`{"path":
"recordings/...", "freq": "", "baud": "auto", "decoders": "pocsag,flex,selcall"}`;
`decoders` defaults to `pocsag`), `POST /api/pagers/cancel`
and `POST /api/pagers/demo`.

## TETRA networks panel

The **TETRA networks** panel lists the TETRA networks and carriers the box
hears: network (country and network code), location area, whether the
carrier is a cell's main carrier, its share of traffic slots, how much of
its signalling is encrypted and when it was last heard. **Monitor live**
runs the `tetra` experiment on a radio over a band slice (default 420
MHz); **Scan a recording** reads a SigMF file; **Self-test** scans a
made-up scene. It reads only the broadcast system information: no voice,
no messages, no addresses. Details, limits and the API:
[tetra.md](tetra.md).

## DMR networks panel

The **DMR networks** panel lists the DMR channels on the air: colour code,
Tier III network and site, equipment maker, use of both time slots and
whether calls are flagged as encrypted. **Monitor** runs the `dmr`
experiment on a radio over a band slice (default 438.8 MHz) and collects
what it hears over hours or days. **Find channels** reads a SigMF file,
**Check one channel** looks at a single frequency in it, and **Run
self-test** decodes a made-up band. No voice, messages or radio and
talkgroup numbers. Details, limits and the API: [dmr.md](dmr.md).

## Networks across radios panel

The **Networks across radios** panel lets several radios watch DMR, TETRA and
[TETRAPOL](tetrapol.md) networks together. Tick the radios and the bands: **Show the plan** says who
would do what, **Start** begins and **Stop** ends it on all of them. A strip per
band shows which radio listens where and which channels are known. Below stands one
card per network with its cells or sites and which of them announce each other,
control and traffic channels, who hears each one, and which announced channels no
radio covers yet. DMR and TETRAPOL channels carry their number and how its frequency was found.
**Over days** draws how full each cell or site was, and marks new and silent ones. How the
radios are divided, the bands, the commands and the limits:
[network-watch.md](network-watch.md).

## Station watch panel

The **Station watch** panel (Decoders page) is a short list of DMR, TETRA and TETRAPOL
stations to keep an eye on, on top of the network watch. For each one it shows whether it is
on the air, its level, error rate, load and when it was last heard. It alerts when one goes
quiet while a radio listens there, until it is heard again. See [station-watch.md](station-watch.md).

## Clear calls panel

The **Clear calls** panel (Decoders page) records DMR and TETRA calls that are not encrypted,
on up to 16 channels of one radio (a TETRA carrier counts as two), and lists them with
their share of wrong bits. Clear text messages are listed below them. **Play** needs a voice decoder for each system, which you
build on the box yourself. Channels outside the amateur bands need **test mode**, for at
most 24 hours, or the permanent switch, which is turned on by a command on the box: the panel
shows it whole. Both name who answers for it and why. Test mode, playing and reading what
came from outside the amateur bands need a [login](#login-token), or a dashboard that only its
own computer reaches. On Windows calls are recorded and measured but not heard, for there is
no voice decoder for it yet. Encrypted calls and messages are never kept. What the law
says, the settings, the files and the API: [clear-traffic.md](clear-traffic.md).

## Satellites worth recording panel

The **Satellites worth recording** panel (Decoders page) lists the passes of amateur
satellites and the ISS in the next 24 hours: when, how high, on which frequency, what is
sent, one to three stars and the reasons for them. Passes that a schedule will record
are marked. **Record** adds a pass and **Leave out** drops one, and **Undo** takes either
back. These buttons need a schedule with `satellites: amateur`; without one the panel is
a list to look at. **Details** shows a pass by itself: its way across the sky, where to tune
from its rise to its end and right now, distance, height, sun or shadow. How passes are rated and how to switch the recording on:
[amateur-satellites.md](amateur-satellites.md).

## Weather satellites panel

The **Weather satellites** panel (Decoders page) says what each weather satellite sends today,
the antenna it takes and which radios of the box fit, with the passes or broadcasts of the
next 24 hours. **Record** picks one and **Leave out** drops one; both need a schedule for the
satellite, and the panel says when there is none. **Point at it** opens the
[Point page](pointing.md#a-dish) at its frequency. Satellites that were switched off, or that
nothing here receives, are listed below with the reason. Antennas to build and schedules to
copy: [weather-satellites.md](weather-satellites.md).

## Satellite pictures panel

The **Satellite pictures** panel (Decoders page) lists the satellite passes that were
recorded and decoded afterwards, with the highest elevation and the result. **Show**
opens a pass. For a weather satellite the menu above the picture holds all of its
pictures, and a click on it opens the full size. For an amateur satellite there are its
pictures, packets and Morse text, how strong the signal was, and its
[Doppler shift](amateur-satellites.md#the-doppler-shift): the whole recording as a picture,
with the measured curve and the one from the orbit. From that the box names the
satellites in it and says how far off their frequencies are. **Decode again** repeats a pass
that gave nothing. What is needed, the settings and the files:
[satellite-pictures.md](satellite-pictures.md) for the weather satellites and
[amateur-satellites.md](amateur-satellites.md#what-happens-after-a-pass) for the others.

## FM stations panel

The **FM stations** panel (Spectrum & RF page) names the stations on the FM
band by what they send themselves (RDS). **Find stations** runs the
`fm-stations` experiment on a radio over a slice of the band (default 98 MHz,
2.4 MHz wide on most radios). The list keeps one row per station: name,
country, distance, transmitter, programme type, code, level and when it was
last heard. Stations from far away stand first with the mark **distant**,
because that kind of reception can end within the hour. Distances need the
box's position. They are exact where a [register](rf-map.md#official-registers)
on the RF map or [your own list](rf-map.md#your-own-list) there knows the
transmitter, and "at least" where only the country is known. The registers used
are named below the list. The band is that of the country in `regions:` or
`licence:` (from 76 MHz in Japan and Brazil). How it works and its limits:
[inventions.md](inventions.md#fm-stations).

If the radio [lost samples](monitoring.md#lost-samples), or the computer was too
slow to scan every block, a line under the running station says how often and
how much. A station can then be missing from the list, or have no name yet. The
TETRA and DMR panels show the same line.

`GET /api/fm?hours=24` gives the list, `POST /api/fm/listen`
(`{"device": "rtl", "freq": "98M"}`) starts the finder.

## GPS interference panel

The **GPS interference** panel (Tracking page) shows whether GPS works in the
sky around the box. Each aircraft reports over ADS-B how accurate its own GPS
position is, and the box stores those reports with its other decodes. The
panel counts poor reports per area of 50 km and per hour, for the last hour up
to the last two days, and says in one sentence what they mean:

| Dot | Meaning |
| --- | --- |
| green | GPS works well for the aircraft heard |
| yellow | some aircraft report poorly, but never did better: old equipment is the usual reason |
| red | several aircraft lost an accuracy that they had before, or most in an area have none: interference is likely |
| grey | too few aircraft so far |

It needs a running Aircraft (ADS-B) station and no radio of its own. It counts
aircraft and names none. A check reads at most the newest 200,000 reports and
its answer is kept for two minutes. How it decides and what it cannot see:
[inventions.md](inventions.md#gps-watch). `GET /api/gpswatch?hours=6` gives the
same as JSON.

## Gain and sensitivity panel

Each radio's real gain stages with their ranges, what every station runs
with and where that setting came from, the best setting stored per band
(floor rise, SNR, headroom, decodes per setting), **Tune now** (quick or
full sweep, with a chart of noise floor and SNR per step), sliders to set
the stages by hand and **Pin for band**, the auto-tune policy, and the TX
stages with the TX page's caps. Each radio is a fold with a one-line
summary; only radios running something open by default. How the tuner works and when it runs:
[gain.md](gain.md).

## ADS-B receivers panel

Every running ADS-B station (from the stations file or a radio's menu)
feeds the merged readsb behind the map on `:8078`, so several radios add
to one map. The **ADS-B receivers** panel compares them over the last 15
minutes: messages per second, aircraft now and with a position, aircraft
seen, aircraft only that receiver heard, furthest range, and the median
signal on the same aircraft against the others. A polar plot draws each
receiver's furthest position per 15° direction over the merged coverage.
**Reset comparison** starts counting again after an antenna or gain
change. The panel also says when no map answers on port 8078, or when the map
runs without the traffic the box receives. Details and test tips:
[adsb.md](adsb.md#comparing-the-receivers). On Windows the panel compares the same
way, without a merged readsb and its map.

![The ADS-B receivers panel with three simulated receivers (made-up aircraft)](img/adsb-receivers.png)

API: `GET /api/adsb/compare` (the report, the state of the merged readsb and
of the map, each station's Beast port) and `POST /api/adsb/compare/reset`.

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
  plot of each number per block. A line above them says when blocks were left
  out because the analysis is too slow, or when the radio lost samples
  ([monitoring.md](monitoring.md#lost-samples)). **Stop** ends the run.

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
(band plans, Swiss rules, propagation services). **Nearby repeaters** matches
the local RF Map directory with logged callsigns and survey readings, shows
shift and tone, and gives a [scan list](ham-info.md#scan-list-for-chirp) at
`GET /api/hamwx/repeaters.csv`. **Beacons** says which HF beacon sends now.
A background thread refreshes the snapshot served by `GET /api/hamwx`.
`POST /api/hamwx/refresh` requests fresh weather at most once per minute.
Only the **Downlinks** button queries SatNOGS DB for a listed satellite.

## Rules where you stand

Below Ham info: the country the box is in, the call it uses on the air there,
its locator, and the amateur bands and power of its licence next to those
across the nearest borders or in any country with a rule file
([countries.md](countries.md)). It warns when the GPS puts the box in another
country than the saved position. `GET /api/rules`, and `GET /api/rules?to=IT`
for one more country; nothing is asked on the internet.

**Calling and emergency frequencies** below the bands are those of the country
the box is in, and what the country under **Compare with** has besides. A click
opens the RF map at that frequency. Those of other services are marked "listen
only, never transmit". A beacon
[keeps off](transmit.md#calling-and-emergency-frequencies) the amateur ones.

## GPS panel

For a single run, open **Overview → GNSS-SDR** at `/#p-gnss-sdr`.
Choose an idle radio, select **Position fix** or **Satellites and clock**
and press **Run**. **Sky plot and calibration** opens **Tracking → GPS**
at `/track#p-gps`. The two panels share the same receiver and results.

The **GPS** panel ([gps.md](gps.md)) shows the satellites heard on 1575.42
MHz in a sky plot, each radio's clock error measured against GPS next to the
`ppm:` it runs with, and the latest position fix with its Maidenhead locator
(six characters, eight when the pointer rests on it). Snapshots run by
themselves on idle radios every 30 minutes. **Measure clock** and **Get
position** request one now. **Apply** needs a recent, reliable result from
the same radio and `--allow-edit` to write its correction. **Use as station
location** follows the RF map's location permissions and can save a fix
to the dashboard location file even when station editing is disabled.
A snapshot gives way when a station starts on its radio.

## Calibration panel

Open **Spectrum & RF → Calibration** to measure a free radio against DAB
or a continuous carrier. Check the antenna and bias tee first. Review a
real clock measurement before choosing **Save** to update the stations file.

Use **Noise sweep** with a labelled antenna to compare bands and gains.
The dashboard limits each sweep to eight bands, eight gains, 128 captures
and 67,108,864 samples. Review the antenna ranking and choose **Download
report (Markdown)** to export recent results. See
[Calibration](calibration.md) for power checks and capture limits.

## Clock reference panel

Under **Spectrum & RF → Clock reference**, choose **Probe** beside a
receiver or **Probe idle radios**. The dashboard shows the expected
clock, available evidence, reading time and any reason a probe was skipped.
After a radio is plugged in again, its state is unknown until the next
reading. A free HackRF or Airspy is read by itself after about 20 seconds, a
bladeRF when you press **Probe**.
With editing enabled, save the expected clock after a successful probe.
The firmware selects the physical input. The GPSDO section reports gpsd,
PPS and USB observations separately. **Measured against DAB+** shows each
radio's last clock error and whether it fits the reference. **Measure** takes
a new one on a free radio
([what the results mean](clock-reference.md#is-the-10-mhz-right-measure-it-against-dab)). Follow the
[Airspy and PortaPack checks](clock-reference.md#checking-a-receiver-on-debian)
before connecting a reference.

## Traffic map

The **Map** tab opens `/map`: every decode with a position
(APRS, aircraft, ships, sensors, radiosondes, WSPR spots), satellites, the
receivers and, where the box has them, measured coverage and ADS-B range,
with trails and a time slider. See [traffic-map.md](traffic-map.md).

## RF map panel

The **RF map** panel lives on **Spectrum & RF** at
`/spectrum#p-rf-map`. It shows `sdrdsp rfmap` ([rf-map.md](rf-map.md)): the
estimated noise around the box for one frequency, on a grid around the
stations file's `location:`. Pick a band (80 m to 2.4 GHz) or type a
frequency, a radius (2 to 40 km) and the detail, then a layer: the
quietness score, total noise, man-made noise from land use, power lines, railways
and plants (the estimate or its upper end), the strongest transmitter in the band, front-end overload from all
strong signals, WiFi density (or only the places where somebody counted), or the
ITU-R P.372 environment. A cell shows the
average over its area ([what a cell stands for](rf-map.md#what-a-cell-stands-for)). Hover it
for every layer there. On top: the box (cross), the suggested quiet
sites (numbered, also listed with a map link), transmitters (triangles,
filled when they are in the band; mobile base stations are small dots) and
lines. Hover a transmitter for its name, channels and power. A strip shows the box's spot
across all the bands. A table below it says for each kind of line and plant how loud it is
at 30 m, how sure that is and
[what it rests on](rf-map.md#power-lines-railways-and-plants).

Zoom with **+** and **−** on the map, Ctrl + wheel, a double-click, two
fingers or the keyboard, and drag to move. **Map this view** calculates the
map again for the area on screen
([zoom, move and pick a spot](rf-map.md#zoom-move-and-pick-a-spot)). The
settings beside the map fold away and stay as you left them in this browser.

The heatmap is built from what the box knows about the area: open data
(see [Open data for the area](#open-data-for-the-area)) and your own
readings ([Measured points](#measured-points-a-real-survey)). Nothing is
made up: with neither, or without a position, the panel shows the real map
alone and says what is missing. **made-up demo town** shows sdrdsp's demo
scene on purpose. **Measured points** shows or hides the readings.

To view terrain alone, choose a location and open **Terrain tiles**.
Use **Download missing tiles** or **Show elevation**. The
[dashboard walkthrough](rf-map.md#download-terrain-in-the-dashboard)
covers offline use, coverage, storage and privacy. **Terrain shadows**
uses local elevations to model obstructions between transmitters and
receivers. Large areas, dense transmitter lists and fine grids take
longer. **Cancel** stops a calculation. Changing a band or map option
replaces the current calculation. The box calculates one map at a time.
Pages that ask for the same map share the result. A page that asks for
another map waits up to a minute for its turn, then says so. The controller
stops a calculation when no page waits for it any more. Revisiting an
unchanged area can [reuse a computed map](rf-map.md#revisit-a-map).
`GET /api/rfmap?freq=145M&radius=15k&cells=61&count=5&demo=0&terrain=0`
(`&lat=..&lon=..` for another spot than the box), `POST /api/rfmap/cancel`.

### Open data for the area

The **Open data** section says what the box holds for the map on screen: how
many areas, how much of this map they cover and how old the data is.

- **HAM repeaters and sites** can
  [download HearHam](rf-map.md#find-nearby-repeaters-without-a-csv) once
  or update daily on the box, and in and near Austria the ÖVSV's list too.
  Nearby receive channels appear as diamonds on the map and in a table.
  This lookup sends no coordinates.
- **Get open data for this area** asks OpenStreetMap's Overpass service
  once for the masts (with their FM, DAB, TV or mobile tags), airports,
  navaids, radars, power lines, substations, electrified railways and trams,
  wind turbines, solar plants and land use of the area (the chosen radius around the box or the spot, up to
  40 km), and keeps the answer on the box. Every map of that area is then
  computed from the box's own copy, offline too. Several areas are kept
  side by side (home, a hilltop, a club site); a map uses every area that
  overlaps it. When the area is covered the button reads **Refresh this
  area**; the panel suggests a refresh after 90 days and never refreshes
  by itself (each request is deliberate: Overpass is a shared, free
  service with [fair-use limits](https://wiki.openstreetmap.org/wiki/Overpass_API#Public_Overpass_API_instances),
  and the request tells it where the box is).
- **Get** next to an official [register](rf-map.md#official-registers)
  downloads it once: real channels and powers instead of guesses. The panel
  offers the registers of the country on the map: Switzerland, Austria,
  France, the United States and Canada. The whole file is fetched, so the
  server does not learn which part interests you. The registers of the
  United Kingdom and Italy are [files you download
  yourself](rf-map.md#registers-that-come-by-hand): **Import a file…** next
  to them picks the right type.
- **Import a file…** adds a transmitter or repeater list CSV, an OpenCelliD
  or WiGLE export (WiFi counts only are kept), a file from Ofcom, AGCOM or
  the FCC, or an Overpass JSON answer. Imports add to what is there (the
  same transmitter twice counts once); **replace what is there** starts that
  kind afresh. For a box that is never online, **Overpass query for this
  area** downloads the query: run it on any computer at
  [overpass-turbo.eu](https://overpass-turbo.eu/) (Export, raw data as JSON)
  and import the file here.
- **Kept areas** lists every area with its age and what it held, with
  **Forget** for each (and for each imported list).

The store is `<context store>/rfmap` (`sdrbox serve --rfmap-dir` for
another folder). sdrbox runs sdrdsp as its own user, so data got from the
panel is always where the panel reads it; `sdrdsp rfmap fetch` run by hand
as another user lands in that user's folder unless `--dir` points at the
box's store. `GET /api/rfmap/data?lat=&lon=&radius=`,
`POST /api/rfmap/fetch` `{"lat", "lon", "radius"}`,
`POST /api/rfmap/register` `{"id": "ch-broadcast"}`,
`POST /api/rfmap/import?kind=repeaters|transmitters|opencellid|wigle|overpass|measurements|ofcom|agcom|fcc|acma&replace=0`
(streamed file body, 2 MiB for repeaters or up to 64 MiB otherwise),
`DELETE /api/rfmap/data/<area or kind>`,
`GET /api/rfmap/query?lat=&lon=&radius=`.
One fetch, import or other store mutation runs at a time; a concurrent import
is rejected before its request body is read.

### WiFi: counted, not guessed

Without a count the WiFi layer shows what is typical of the land use and says
so. The **WiFi** section replaces that with real numbers:

- **Count with this box's WiFi card** asks the box's own card (not this
  device's) how many networks it hears, and keeps the number at the box, at
  this device or where you click. The box needs a WiFi card and `nmcli` or
  `iw`. The page names the bands that the card cannot hear, because their
  networks are missing from the number.
- **Ask WiGLE for this map** asks wigle.net, with your own free account, how
  many networks others have seen in each of 25 squares. **remember on the
  box** keeps the token in a file that only sdrbox's user can read. **Forget
  the account** deletes it.
- A WiGLE export from the phone app goes through **Import a file…**, packed
  or not.

Only numbers are kept, never names or addresses of access points. What each
way sends and how counts and estimates combine:
[WiFi networks](rf-map.md#wifi-networks). `GET|POST /api/rfmap/wifi`,
`GET|POST|DELETE /api/rfmap/wigle`.

### Measured points: a real survey

The **Survey** row takes noise readings and builds them into the map.
**Measure here** takes one reading with the chosen radio at the map's
frequency: `sdrdsp noisemap` over 1 MHz, at the radio's survey gain
(RTL-SDR 30, Airspy 15, HackRF and bladeRF 30), receive only, about two
seconds. The reading is placed:

- **at this device's position**: the browser's own (a laptop or phone
  carried around; browsers give it only over https or on localhost),
- **where I click on the map**: the next click on the RF map,
- **at the box**: the box's last GPS fix (GPS panel) when it is less than
  10 minutes old, else the box's position.

**Check radios** rescans the receivers and checks for a recent GPS fix.
The dashboard prefers a free receiver. The full 1 MHz must fit inside
the hardware's direct tuning range. Remote, disconnected, leased or
unsupported radios show why they cannot take a reading. If a station is
using the receiver, **Pause this station once for a reading** allows a
single interruption. Changing stations invalidates that permission.
The dashboard reports a failed restart separately from a saved reading.
Choose a free receiver for a walking survey. If the box has no saved
position, the first device or GPS reading centres the map for this view.
It leaves the station coordinates unchanged.

Use the **Antenna** label to distinguish setups. For switchable ports
**Force off** overrides the configured bias tee during capture. A resumed
station uses its own setting. Confirm that the connected equipment accepts
DC before using a powered socket. A driver may leave power on after a job.
See [antenna power](bias-tee.md) before swapping equipment.

**Start walking** repeats a reading every 10 to 60 s once this device
has moved 10 to 100 m. The browser needs location permission over trusted
HTTPS or localhost. If that is unavailable, use **where I click on the
map** for individual readings. Walking waits for a fresh fix and releases
the location watch on **Stop walking** or when leaving the page. Keep the
page open and screen on during a walk.

How readings shape the map: a reading is dBFS from one radio at one gain,
so readings are compared only with others from the same radio, gain,
antenna label, bias setting and band, against their median. Near readings the heatmap follows them,
far from any it is the open-data estimate; one lone reading is drawn but
changes nothing (two or more shape the map). Readings alone already make a
map ("built from N measured points only"); with open data, they correct it
where the estimate is wrong (a noisy neighbour, a quiet valley). The dots
are the readings, green quieter and red noisier than the survey's median;
hover one for its value, radio, gain, time and place. The layer
**Measured noise** shows only the readings, smoothed, near where they were
taken.

**readings as CSV** downloads every reading
(`time,lat,lon,freq_mhz,floor_db,device,driver,gain,source,...`);
**Import a file… > Measured points CSV** adds readings from another box or
tool (`lat,lon,freq_mhz,floor_db` at least; `noise_dbfs` also works).
**Kept areas** shows how many readings are kept, with **Forget all** (it
asks twice). `GET /api/rfmap/radios?freq=`, `POST /api/rfmap/measure`
`{"device", "freq", "lat"?, "lon"?, "source"?, "acc_m"?, "take_over"?}`,
`GET /api/rfmap/measurements.csv`. With `sdrbox --simulate`, readings are
simulated (a made-up noise field) and marked so.

The optional `antenna` label accepts up to 48 printable characters.
Use `bias_tee: false` to force an eligible port off for one reading.
The measurement endpoint cannot enable an unconfigured power supply.
For a configured powered port send `confirm_dc: true` and the current
`receiver_id` returned by the radios endpoint. Include this identifier
with `take_over: true` to limit permission to the displayed station.
Refresh after a receiver or station change. See [regional repeaters and profiles](rf-map.md#regional-repeaters-and-survey-profiles).

### Surveying another spot

**Pick a spot…** turns the panel into a plain map (see below). Click a
place, or type coordinates, a locator or a map link under **Go to**, and
**Map this spot** draws the RF map around it instead of around
the box, for a site you plan to visit or a field day. A note says which
spot is shown; **Back to the box** returns. The box's position does not
change. A name works too: press Enter, then **Search for this name**. Only
that button asks an outside server, OpenStreetMap's
[Nominatim](https://nominatim.org/). It gets the name you typed and the box's
network address, never the box's position, and nothing is kept. Get or import the open data for the spot as for the box.

### Real map above or below the heatmap

The RF map can draw a real street map with it, so a quiet cell becomes "that
field behind the railway". The first choice puts the real map **above the
heatmap** (the default: blended in, so roads, rivers and names darken the
noise colours without washing them out) or **below the heatmap** (the
heatmap see-through on top of the map), or no map; **⇅ swap** goes to the
other side. Two sliders set the **map** and **heatmap** opacity (0 to
100 %); each side keeps its own pair (above: map 60 %, heatmap 100 %;
below: map 100 %, heatmap 55 %), and the choices are kept in the browser.
The demo town is made up, so it never gets a real map under it.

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

**Pick a spot…** turns the panel into a plain map: drag to move
it, use the wheel or **+**/**−** to zoom, click a place (or type it under
**Go to**: coordinates, a Maidenhead locator, a link from a map site or a
[name](#surveying-another-spot); or
**Use this device's position**, which browsers allow only
over https or on localhost). **Map this spot** surveys it without moving the
box ([above](#surveying-another-spot)); **Save as position** writes the stations file's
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

## Antenna survey panel

The **Antenna survey** panel measures which antenna hears how far and in
which direction, from the aircraft, ships and APRS stations the radios
decode: a short wizard per radio (what to listen to, antenna type, heading
of a directional one, height, where it sits), a timed listen with the map
filling in, then coverage per antenna, the best radio per direction, gaps
with their likely cause, the radio horizon and terrain skyline, a noise
check per band, a comparison with the previous survey and advice. With
**Every source in turn** one radio goes round aircraft, GPS, repeaters,
networks, FM transmitters, APRS, ships, ACARS and balloons, and the result
says for each band what the antenna does there. The RF
map's **antenna survey** checkbox shows the last survey's directions as
wedges from the box. Details: [antenna-survey.md](antenna-survey.md).

## 3D reception map panel

The **3D reception map** panel shows the space this antenna covers as a
body over the terrain, in three shells: as far as anything was ever heard, where
half of the aircraft are heard, and where 9 of 10 are. It counts which aircraft were
missed and why, says what 3, 6 or 10 dB more signal would bring, and has a point for every
place a signal came from. It fills itself from the positions in all stored decodes, keeps them
longer than the message store does, and tells a direct line of sight from a
signal that bent over a ridge or was reflected. The antenna positioning
helper compares every direction with an antenna that hears evenly and says
what to change; the planner works out what another height or place would
bring and finds the best places nearby. The land up to 200 km around can show
how a signal gets here from every place, direct, bent, reflected or scattered,
and which bands should be open from there. Live traffic, a cut through any
direction and the level over time are there too.

Below the picture are chapters that open on a click, listed under **Look closer** beside it:
how many of the messages of aircraft and ships arrive, the hours of the day in which the
antenna hears less than usual, two antennas in one picture, weather balloons, and transmitters
that never move. **Every band** puts all sources in one list. **play a day** lets the aircraft of the last seven days fly through the picture,
and **File for a 3D printer or Blender** saves the covered space. Details:
[reception-3d.md](reception-3d.md).

## Job logs

Every station that runs a program has a **Log** button. It shows the last
lines the program printed (its command line and state on top), updated with
the page. The same lines come from
`GET /api/stations/<name>/log?lines=200`.

## Editing stations

With editing on, the Stations panel gets **Add station** and an **Edit**
button per row: device, job, frequency, sample rate, gain, decoder,
OpenWebRX+ profiles, **bias tee** (as the radio says, on or off for this
station; [bias-tee.md](bias-tee.md)), start at boot, and any other keys as
`key: value` lines. A station with the bias tee on shows a **bias tee** tag
in the Stations panel and on its radio's card.

- A new name has [letters, digits, `-`, `_` and `.`](../sdrbox/README.md#names). A station with another
  name in the file needs a new one with its first change here.
- Each change is checked like `sdrbox check`, and against the schedules (a
  station a schedule uses cannot be deleted). A refused change writes nothing
  and the dialog shows why.
- **Delete** asks once more on the button itself (**Delete?**) before it
  removes the station.
- The old file is copied to the backup folder first
  (`/var/lib/sdrbox/backups/stations.yaml.<time>.bak`). Only the changed values
  are written: comments and layout stay. When that is not possible, for
  example because two stations share one YAML anchor, the file is written out
  whole and only the backup has its comments. The dialog says so.
- A power cut while it writes loses nothing: the new text is in the backup
  folder first, and sdrbox completes the change at its next start. If the file
  does not load for another reason, the message names the newest backup that does.
- When the station does not start again after the change, the dialog says why.
- When something else changed the file at the same moment, nothing is written
  and the dialog asks you to try again.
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

## HTTPS and certificates

The packaged service encrypts port 8080 with TLS before it accepts the login
token. On first start its root preparation step runs:

```bash
sudo sdrbox certificate --if-missing
```

This writes a self-signed leaf certificate to
`/etc/sdrbox/tls/server.crt` and its private key to `server.key`. The key is
`root:sdrbox-tls` mode `0640`; only the service's dedicated supplementary
group can read it. The certificate covers the machine's validated hostname,
`<hostname>.local`, `localhost`, `127.0.0.1`, `::1` and the addresses currently
assigned to local interfaces. Address discovery uses a bounded local `ip`
query and never waits for DNS. Keys use OpenSSL/OS randomness, not received
radio samples.

A self-signed certificate **encrypts** traffic but does not prove the box's
identity until you verify and pin it. Compare this fingerprint over a trusted
local or SSH session before accepting/importing the certificate:

```bash
openssl x509 -in /etc/sdrbox/tls/server.crt -noout -fingerprint -sha256
curl --cacert /etc/sdrbox/tls/server.crt https://$(hostname):8080/api/auth
```

For phone location, a browser may still refuse access after you bypass a
certificate warning. See [Phone location for fox hunts and RF surveys](tracks.md#phone-location-for-fox-hunts-and-rf-surveys)
for trust settings, permission checks and a test that leaves the station
unchanged.

Prefer the hostname or `.local` name. SANs are recorded in the managed marker:
a valid-pair restart does no address discovery and never rotates a pinned
identity just because DHCP changed. Reissue explicitly after adding a stable
management/VPN address, then verify and redistribute the new certificate:

```bash
sudo sdrbox certificate --ip-san 10.8.0.2
# or: --dns-san radio.example.net (both options are repeatable)
sudo systemctl restart sdrbox
```

For a public/operator-issued pair, point `--ssl-certfile`/`--ssl-keyfile` at
it in a systemd drop-in instead.

`sdrbox certificate --if-missing` keeps a valid pair and repairs only material
marked as sdrbox-managed. It renews a managed certificate within 30 days of
expiry while retaining its private key. Run `sudo sdrbox certificate` for an
explicit renewal, or `--force` only when you intentionally want a new key and
fingerprint; then restart the service. Existing operator material is never
silently overwritten. Certificate creation refuses an implausible clock, so
fix time synchronisation first if its startup message asks you to.

A manual listener supplies both files together:

```bash
sdrbox serve --host 0.0.0.0 \
  --ssl-certfile /path/server.crt --ssl-keyfile /path/server.key
```

Token authentication on a non-loopback plaintext listener is refused. The
high-risk compatibility switch `--allow-plaintext-auth` is for an already
encrypted exact-peer tunnel or temporary migration only; anyone who can
observe that network can replay the bearer token and session cookie. An open
network listener remains a different, explicit `--allow-open-network` choice.

## Login token

The packaged systemd service listens on the LAN and creates a random login
token on its first start (without printing it to the journal). Read it with
`sudo cat /etc/sdrbox/token`. A hand-started `sdrbox serve` listens only on
`127.0.0.1` by default, where an absent token is still convenient and safe.
With a token, the page asks for it once per browser and keeps a login cookie
for 30 days.

Copy the complete line, including any hyphens and underscores. **Show token**
lets you check the pasted text in private. Submitting hides it again and
removes surrounding whitespace. Internal spaces are significant. If login
fails, check the address, clear any saved password and read the current
token on the box. A custom `--token-file` overrides the packaged path.

If the token has been shared, replace it when the radios are idle. This
restarts the dashboard, interrupts running jobs and signs out all browsers.
Keep the replacement private and update any clients that use the old value.

```bash
sudo sdrbox token               # writes /etc/sdrbox/token (root:plugdev, 0640), prints it
sudo systemctl restart sdrbox
```

sdrbox reads `/etc/sdrbox/token` at start (`--token-file` to use another).
An absent or empty file means no login on a loopback listener. A network bind
without a token is refused unless the operator explicitly supplies
`--allow-open-network`. Scripts send the token as a header:

```bash
curl --cacert /etc/sdrbox/tls/server.crt \
  -H "Authorization: Bearer $(sudo cat /etc/sdrbox/token)" \
  https://$(hostname):8080/api/status
```

Host headers are restricted to the listener address, this machine's host and
mDNS names, and the socket's actual destination address. Add a reverse-proxy or DNS alias with
`--trusted-host dashboard.example.net` (repeat as needed). When HTTPS ends at
a reverse proxy, add `--secure-cookie` so the browser never sends the session
cookie over plain HTTP. Direct TLS enables Secure cookies automatically.

The server admits at most 256 concurrent HTTP connections/tasks and queues at
most 256 pending TCP connections by default. These ceilings leave ample room
above the separate 32-client dashboard event-stream budget while bounding idle
or stalled clients. Tune them with `--http-concurrency N`, `--http-backlog N`
and `--event-clients N`; packaged services can place those options in
`SDRBOX_ARGS` in `/etc/default/sdrbox`. Excess active requests receive HTTP 503.

When several people share the box, they can log in by name instead, each with
a role: [accounts.md](accounts.md).

**Log out** in the header ends the browser's login. A new token (run
`sudo sdrbox token` again and restart) logs every browser out. Every request
that changes something also needs the header `X-Sdrbox: 1`, so other web
pages open in a LAN browser cannot drive the dashboard.

## API

A name or a call in an address may have a slash, as in `F/HB9XYZ` or
`HB9XYZ/P`. Write it as it is or as `%2F`: both reach the same place, also
behind a proxy that decodes `%2F`. A call has at most 20 characters.

| Request | What it does |
| --- | --- |
| `GET /api/auth` | whether a login is needed and there; on a box with [accounts](accounts.md) also `you`: `name`, `role`, `may` (`look`, `operate`, `manage`, `transmit`), `callsign` |
| `POST /api/login` | `{token}`, or `{name, password}` on a box with accounts; `fresh` in the answer: this person first chooses a password with `POST /api/account/password` `{old, new}` |
| `GET` / `POST /api/people`, `POST /api/people/{name}/role`, `/password`, `/off`, `/on`, `DELETE /api/people/{name}` | the People panel, for admins |
| `GET /api/status` | devices, stations, health, extension data, `editable`. `features` holds `id`, `ok` and `why` per radio, `feature_names` each feature's `label`, `group` and `run` once |
| `GET /api/events` | server-sent events: `status` with `{status, feed}` when either changes; with `?delta=1`, `status` once and then `delta` with `{status: changed keys, gone, feed_new or feed}` |
| `GET /api/feed?station=&limit=` | newest decodes first |
| `GET /api/stations/{name}/log?lines=` | the job's last output lines |
| `POST /api/stations/{name}/start` / `stop` | start or stop a station; 409 with the header `X-Sdrbox-Kept` when that would cut a planned run, a booking or somebody else's station short ([the question before a start](radio-plan.md#a-question-before-a-start)) |
| `GET /api/radioplan?hours=24`, `POST /api/radioplan/book`, `POST` / `DELETE /api/radioplan/book/{id}` | who has each radio, what is planned and left out; book a radio, move the end of a booking, end it ([for scripts](radio-plan.md#for-scripts)) |
| `POST /api/devices/{name}/free` | stop everything on a device (for SDR++ or GNU Radio) |
| `GET /api/features` | every radio's menu: hardware facts and each feature with `ok` or `why` ([menus](#every-radios-menu)) |
| `POST /api/devices/{name}/features/{id}/start` | start a menu entry as the station `<id>@<name>`; 409 with the reason when the radio cannot |
| `POST /api/refresh` | rescan USB (the header then says how many receivers are present) |
| `GET /api/firstrun`, `POST /api/firstrun/find` | `pending`: whether this box still waits for its first radios. Look for them and start the setup: `found`, `queued` and a `message`; 409 on a box that is set up, 429 while a setup runs ([first radios](#no-radios-found-yet)) |
| `GET` / `POST /api/health` | health results / run the checks now |
| `GET /api/config` | the stations as written in the file, devices, whether editing is possible and why not |
| `PUT /api/stations/{name}` | add or change a station: `{"station": {...}, "rename_from": "old"}` |
| `DELETE /api/stations/{name}` | delete a station |
| `GET /api/auth`, `POST /api/login`, `POST /api/logout` | login state, log in with `{"token": ...}`, log out |
| `GET /api/spectrum/sources` | radios (free or why not, default tuning, their stations and bands) and recordings for the live spectrum |
| `GET /api/spectrum/stream?source=device:{name}&freq=&rate=&bins=&fps=&gain=&average=&near=` | server-sent events `start`, `row`, `end`, `error` ([live spectrum](#live-spectrum)); `source=capture:{id}` plays a recording. `bins` is a power of two up to 16384; `gain` is `auto` or -20 to 130 dB; `average` is 1 to 32 FFTs per row (default 4). `near=FREQ:SPAN` (Hz, a span of 10 kHz to 1 MHz) asks for the levels around one signal instead of a picture, from all samples up to 3 million a second: a `row` then has `near: {hz, step, mean, peak}` in 1/100 dB (`peak`: the strongest 8 ms), `noise`, `noise_peak`, `full_scale` (the share of overdriven samples) and `at`, the time in the middle of its samples. `start` carries `units` (`dBFS`), `enbw_bins`, `gain` and `average`. A radio's `row` carries `overflows` and what was [lost](#lost-samples) |
| `GET /api/spectrum` | the views running now, their pages and rows, and for a radio `overflows`, `lost_s`, `lost_since` and `lost_last` ([lost samples](monitoring.md#lost-samples)) |
| `GET /api/occupancy?days=&band=`, `POST /api/occupancy/start` | which channels were in use at which hours; start watching a band ([band occupancy](band-occupancy.md#by-hand-and-by-address)) |
| `GET /api/radiohistory?days=` | each radio over 1, 7, 30 or 90 days ([radio history](monitoring.md#radio-history)) |
| `GET /api/tracks/find?q=&kind=`, `GET /api/tracks/history?kind=&ident=` | senders in the whole message log, and every visit of one ([tracks.md](tracks.md#every-visit-of-a-sender)) |
| `GET /api/gain`; `POST /api/gain/tune`, `/pin`, `/unpin`, `/forget`, `/policy`, `/cancel` | gain stages, stored settings per radio and band, tuning, pins and the auto-tune policy ([gain](gain.md)) |
| `POST /api/gain/calibrate`, `POST /api/gain/amp` | remove a bladeRF x40 or x115's DC offset on the band of `freq`; check whether a HackRF's receive amplifier still works: `{"device", "freq", "pause"}`, and `pause` lets it stop the radio's station meanwhile |
| `GET /api/calibration` | clock history and drift per radio, antenna ranking ([calibration](calibration.md)) |
| `POST /api/calibration/measure`, `POST /api/calibration/apply` | measure DAB or a continuous carrier, apply a verified correction with station editing enabled |
| `GET /api/calibration/history.json` | download recent clock history, including GPS |
| `POST /api/calibration/noise`, `GET /api/calibration/report.md` | run an antenna sweep or download a recent Markdown report |
| `GET /api/clock`, `POST /api/clock/probe` | review last readings or probe idle radios. Add `?device=airspy` to the probe for a single configured receiver, `?stale=true` to leave out what was read in the last 10 minutes |
| `POST /api/clock/expectation` | save a recently probed receiver's [expected clock](clock-reference.md#set-the-expected-clock) with editing enabled |
| `GET /api/tdoa?last=` | TDOA nodes, references, hunt state and the latest fixes ([TDOA](tdoa.md#hunt-mode-and-the-live-map)) |
| `POST /api/tdoa/hunt?on=true` / `false`, `POST /api/tdoa/run` | start or stop hunt mode, one fix now |
| `GET /api/tdoa/nodes` | each TDOA node: how it records, reachable, round trip, clock offset, radio state |
| `GET /api/tdoa-node`, `POST /api/tdoa-node/record`, `GET`/`DELETE /api/tdoa-node/record/{id}` | on a remote TDOA node: record at an agreed time, fetch the file ([WireGuard](wireguard.md)). Opens with the dashboard's token or a [fleet key](fleet.md#who-trusts-whom) made with `--record` or `--record-only` |
| `GET /api/invent`, `GET /api/invent/files` | the inventions catalogue; recordings and logs to run them on ([Invent panel](#invent-panel)) |
| `POST /api/invent/{name}/demo` / `run` | an invention's demo `{"seed": 1}`, or a run on a data-folder file `{"path": ..., "set": {...}}` |
| `GET /api/pagers`, `GET /api/pagers/files` | latest POCSAG pages, most-paged RICs, radios that can listen; recordings to decode ([Pagers panel](#pagers-panel)) |
| `POST /api/pagers/start` / `decode` / `demo` | listen on a radio `{"device", "freq", "modes"}`, decode a data-folder recording `{"path", "freq", "baud", "decoders"}`, the self-test |
| `GET /api/stationwatch`, `POST /api/stationwatch/add`, `/remove` | the [station watch](station-watch.md): what is on the list and how it is heard; add or remove a station |
| `GET /api/decodertest`, `POST /api/decodertest/run`, `/save`, `/demo`, `/cancel` | the [decoder test](decoder-test.md): results and progress; run it on a recording, keep the result, try made-up signals, stop |
| `GET /api/fox`, `/layer`, `/export`, `POST /api/fox/reading`, `/bearing`, `/auto`, `/forget` | the [fox hunt](tracks.md): readings, bearings and where they cross, for the map and as a file; add one, measure by itself, forget |
| `GET /api/satplan?hours=24` (1 to 48), `GET /api/satplan/pass?satellite=&start=`, `POST /api/satplan/choose` | passes of amateur satellites, rated, with reasons; one pass every few seconds (direction, distance, Doppler shift, sun); record one or leave it out: `{"satellite", "start", "record": true}`, `false`, or `null` for neither ([Satellites worth recording panel](#satellites-worth-recording-panel)) |
| `GET /api/weathersats`, `POST /api/weathersats/choose` | weather satellites: signals, radios that fit, next passes; record one or leave it out: `{"satellite", "start", "record": true}` or `false` ([Weather satellites panel](#weather-satellites-panel)) |
| `GET /api/satpictures`, `GET /api/satpictures/{id}/{number}`, `GET /api/satpictures/{id}/doppler`, `GET /api/satpictures/{id}/doppler.png`, `POST /api/satpictures/{id}/decode` | decoded satellite passes and what is being decoded now; one picture (PNG); the [Doppler curves](amateur-satellites.md#the-doppler-shift) in a pass and the recording as a picture; decode a pass again ([Satellite pictures panel](#satellite-pictures-panel)) |
| `GET /api/adsb/online`, `POST /api/adsb/online` (`{"minutes": 10}`), `POST /api/adsb/online/stop` | Aircraft that the antenna misses, against online data; asks the service only after the POST ([adsb.md](adsb.md#what-the-antenna-misses)) |
| `GET /api/adsb/meter`, `POST /api/adsb/meter/zero` | Level of senders that stand still, and the change since zero, for moving the antenna ([adsb.md](adsb.md#a-meter-for-turning-and-moving-it)) |
| `GET /api/adsb/compare`, `POST /api/adsb/compare/reset` | ADS-B receivers compared, state of the merged readsb and the map, ports; start the comparison again ([ADS-B receivers panel](#ads-b-receivers-panel)) |
| `POST /api/hamwx/downlinks/{norad}` | [SatNOGS downlinks](ham-info.md#satellite-downlinks) for a satellite on the current pass list |
| `GET /api/hamwx` | space weather, band outlook, sun, passes and box statistics ([Ham info panel](#ham-info-panel)) |
| `POST /api/hamwx/refresh` | fetch every space-weather source now (at most once a minute) |
| `GET /api/rules` (`?to=IT`) | bands, power, visitor's call, calling and emergency frequencies here and across the next borders ([Rules where you stand](#rules-where-you-stand)) |
| `GET /api/gps` | GPS radios, sky, clocks, latest fix, history ([GPS panel](#gps-panel)) |
| `GET /api/moving` | a [station that moves](gps.md#a-station-that-moves): the place now, how sure, how old, whether it moves |
| `PUT /api/moving` | `{"on": true}` lets the place follow the GPS, `{"on": false}` goes back to the saved one |
| `POST /api/gps/capture` | request a snapshot or fix. Overview sends e.g. `{"device":"bladerf","fix":true,"immediate":true,"fix_seconds":45}`. Omit `fix_seconds` for the configured duration. Omit `immediate` to allow queuing |
| `POST /api/gps/cancel` | send `{"id":"…"}` from `running.id` to stop that run only. A stale ID returns 409 |
| `POST /api/gps/apply-ppm` | write a verified clock correction with its radio name and receipt |
| `GET /api/rfmap?freq=&radius=&cells=&count=&demo=&terrain=&elevation=&lat=&lon=` | RF layers, quiet sites and band strip. Use `elevation=1` for local heights, `terrain=1` to model shadows ([RF map panel](#rf-map-panel)) |
| `GET`, `POST`, `DELETE /api/rfmap/terrain?lat=&lon=&radius=` | check local tiles, download missing tiles or clear dashboard downloads in this area |
| `POST /api/rfmap/terrain/cancel`, `POST /api/rfmap/cancel` | stop a terrain download or map calculation, respectively |
| `GET /api/rfmap/radios`, `POST /api/rfmap/measure`, `GET /api/rfmap/measurements.csv` | measured points: radios for a reading, one reading here, every reading as CSV ([Measured points](#measured-points-a-real-survey)) |
| `GET /api/rfmap/data`, `POST /api/rfmap/fetch`, `POST /api/rfmap/import?kind=`, `DELETE /api/rfmap/data/{name}`, `GET /api/rfmap/query` | the RF map's open data: what is kept, get an area once, import a file, forget, the Overpass query for an offline box ([Open data for the area](#open-data-for-the-area)) |
| `POST /api/rfmap/register` `{"id"}` | download an official transmitter register (`ch-broadcast`, `ch-mobile`, `at-broadcast`, `fr-transmitters`, `us-broadcast`, `ca-broadcast`) once ([registers](rf-map.md#official-registers)) |
| `POST /api/rfmap/place` `{"name"}` | find a place by name with OpenStreetMap's Nominatim, at most one question a second. Only the name is sent |
| `GET /api/rfmap/wifi`, `POST /api/rfmap/wifi` | can the box's WiFi card count networks; count now and keep the number ([WiFi](#wifi-counted-not-guessed)) |
| `GET`, `POST`, `DELETE /api/rfmap/wigle` | is a WiGLE account remembered; ask WiGLE for this map's counts; forget the account |
| `GET /api/sensors?window=&min_count=&tpms=&hidden=`, `POST /api/sensors/name` | ISM sensors with readings, min/max, trend and chart; name or hide one ([Sensors panel](#sensors-panel)) |
| `GET /api/callsigns?window=&q=&all=`, `GET /api/callsigns/{call}`, `GET /api/callsigns/export.csv`, `POST /api/callsigns/note` | callsigns heard, one callsign's messages, CSV, notes and stars ([Callsign log](#callsign-log)) |
| `GET /api/recordings`, `GET /api/recordings/items?folder=&sort=` | data disk, recordings per folder, one folder's recordings ([Clean up recordings](#clean-up-recordings)) |
| `GET /api/perf`, `/api/perf/compare`, `/api/perf/{id}` | [benchmark](benchmarks.md) reports: the list, two compared, one whole |
| `GET /api/fieldtests`, `/report`, `POST /api/fieldtests/result`, `DELETE /api/fieldtests/result/{id}` | the [field tests](field-tests.md): the list with your results, a text for the GitHub issue; note a result, take it back |
| `GET /api/report?days=1` | the [station report](station-report.md) of 1, 7 or 30 days; `{"pending": true}` while the log is still being read, then ask again |
| `GET /api/autopilot` | recovery (stations waiting, tries, next try), rules (fired, last, result), rule runs, recent automation events ([maintenance](maintenance.md#rules-react-to-what-the-box-hears)) |
| `POST /api/autopilot` | `{"recover": true/false, "rules": true/false, "usb_reset": true/false}`: the Automation panel's switches |
| `POST /api/devices/{name}/usb-reset` | reset the USB of a radio that does not answer, once ([clock reference](clock-reference.md#when-the-10-mhz-goes-away)) |
| `POST /api/autopilot/rules/{name}` | `{"enabled": true/false}`: one rule on or off |
| `POST /api/autopilot/recover/{station}` | try a waiting station now |
| `POST /api/alerts/test` | Automation panel test alert. Requires `--allow-edit` and configured targets. Shares the System page limit of one test per minute |
| `GET /api/fleet` | this box and every paired one: state, health, radios, stations, newest decodes ([fleet.md](fleet.md)) |
| `GET /api/fleet/nearby` | the boxes on this network that [let themselves be found](fleet.md#find-boxes-on-this-network); takes 1.5 s |
| `POST /api/fleet/boxes/{name}/stations/{station}/start`, `/stop` | start or stop a station on a paired box that allows it; 409 for a station with a slash in its name, which only that box's own dashboard starts |
| `POST /api/fleet/boxes/{name}/messages/keep`, `/stop` | keep a copy of a paired box's [message log](fleet.md#one-message-log) here, or stop (with `--allow-edit`) |
| `GET /api/fleet/box/messages?source=&after=&at=&since=&limit=` | one page of this box's own message log, as another box asks for it; only with a key that may read it |
| `GET /api/fleet/box`, `GET /api/fleet/box/places`, `POST /api/fleet/box/stations/{name}/start`, `/stop` | the same for this box alone, as others ask it, and where the senders are that it heard in the last hour. Opens with the dashboard's token or this box's [fleet key](fleet.md#who-trusts-whom); a key made without `--control` gets 403 on the last two |
| `GET /api/system/qualification.json` | Download a hardware snapshot from memory. Available without editing. See [fields and limits](support-levels.md#hardware-snapshot). |
| `GET /api/online`, `POST /api/online` | what the box asks online by itself, and `{"offline": true}` or `{"releases": true}` to change it (needs `--allow-edit`) |
| `GET /api/system/storage`, `/backups`, `/backups/plan?name=`, `/report`, `/biastee`, `/alerts`, `/host` | the [System page](#system-page): storage, archives, a restore dry run, the diagnostics report job, bias tee, alert targets, host checks |
| `GET /api/checkup`, `POST /api/checkup/run`, `/checkup/cancel` | the [station check-up](checkup.md): radios, the check that runs, results with advice; start one (`{"device", "freq", "take_over"}`), stop it |
| `POST /api/system/backups`, `/backups/verify`, `/report`, `/alerts/test` | back up now, verify an archive, generate the report, send a test alert (all but the report need `--allow-edit`) |
| `POST /api/recordings/preview`, `POST /api/recordings/delete`, `POST /api/recordings/keep` | what `{"folders", "older_than", "larger_than", "ids"}` would delete and its `token`; delete with the same choices and token; set or clear a Keep mark |

Messages, schedules and the OpenWebRX+ bridge add their own routes; see
[sdrbox/README.md](../sdrbox/README.md#api). Some panels list theirs in their own guide.
Every route is in the interactive docs at `/docs`.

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
listed in the summary at the top. Run it with sudo for the kernel log. On
Windows it asks for less: the drivers, the CPU, the tools of the radios, the
clock, the health log and the stations file.

A report is meant for an issue, so it leaves out tokens and passwords, positions,
the user's name in paths, and the names, addresses and fingerprints of this box and
of the paired ones. Still read it before you post it: station names and callsigns
are in it. The tools of the radios open a free one for a moment. One that a station
uses cannot be opened: they then find none or ask for permissions, and nothing is wrong.
