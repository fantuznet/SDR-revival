# The demo website

A website shows what the box does without a radio or an install:
**<https://fantuznet.github.io/SDR-revival/>**. Two kinds of pages:

- **Replays.** The repository's own code run on synthetic signals. Every
  place, name and signal on them is made up.
- **[Real measurements](https://fantuznet.github.io/SDR-revival/measured.html).**
  What real radios on one box measured and received, without the address
  ([Real captures](#real-captures)).

On the [dashboard replay](https://fantuznet.github.io/SDR-revival/dashboard/),
select **All demos** to return to the overview or **GitHub** to open the
[project repository](https://github.com/fantuznet/SDR-revival). The real
coverage viewer also links to GitHub beside **Back to the measurements**.

![How the demo website is built](img/demo-site.svg)

| Page | What it shows | Made by |
| --- | --- | --- |
| [Overview](https://fantuznet.github.io/SDR-revival/) | The box in pictures: maps, clocks and calibration, signals and decoders, experiments and tools, and which radios were tried. It opens with the real coverage, turning. The other pictures are taken from the pages below at every build, so they never show an old dashboard; the README shows six of the same. Each one shows a chart or a few values that can be read at that size; on a phone they stand in rows to swipe. | `tools/site_screenshots.py --cards` |
| [Dashboard replay](https://fantuznet.github.io/SDR-revival/dashboard/) | The real sdrbox dashboard, fed a 45 s recording of `sdrbox serve --simulate demo` that starts from a made-up day of traffic and an owner's first evening. All nine themed pages, the Map, Point, Transmit and touch-screen pages, a running live spectrum and the decoders' self-tests. Other buttons change nothing and say so. | `tools/site_day.py`, `tools/site_record.py`, `site/assets/replay.js` |
| [Real measurements](https://fantuznet.github.io/SDR-revival/measured.html) | Coverage of real antennas on a map and in the dashboard's own 3D view, gain sweeps, clock errors against DAB+, a bladeRF's offset, the aircraft decoder beside dump1090x, a satellite picture, TETRA and DMR networks, first messages. Every figure is quoted from these docs; a test compares the two. | `site/captures/`, `site/assets/measured.json`, `tools/site_real.py` |
| [Decoders](https://fantuznet.github.io/SDR-revival/decoders.html) | Every decoder and whether it was proven on a made-up signal, a published recording or a real radio ([support-levels.md](support-levels.md#decoders-on-real-signals)). | `site/decoders.html` |
| [Locate](https://fantuznet.github.io/SDR-revival/tdoa.html) | A car with a transmitter drives a loop; four nodes record it once a minute and `sdrdsp tdoa locate` finds it. Hyperbolas, 1-sigma ellipses, true route, the expected-error map, the measured delays and clock offsets. | `tdoa.simulate` + `tdoa.locate` + `tdoa.plan` |
| [Aircraft](https://fantuznet.github.io/SDR-revival/adsb.html) | Made-up flights encoded as Mode S position frames, decoded back by `sdrdsp.modes`; the nodes' clocks fitted from the aircraft (`adsb-sync`) and the multilateration error by range. | `mlat.simulate` + `modes.Tracker` + `mlat.analyse` |
| [Waterfall](https://fantuznet.github.io/SDR-revival/signals.html) | A 2 m band scene (CW beacon, APRS, 1750 Hz tone, weak carrier, wideband FM burst) scrolling as a waterfall, and a tuner over three simple signals: steady, pulsed and drifting. | `testsignal.make_iq` + `waterfall.compute`; the tuner is drawn by `site/assets/signals.js` |
| [Experiments](https://fantuznet.github.io/SDR-revival/inventions.html) | Every `sdrdsp invent demo`, with charts; the ISM census (estimated and true positions) and drone Remote ID on a map. New experiments appear by themselves. | `sdrdsp.inventions` |

For the dashboard replay, the recorder keeps the example schedules visible but
disabled in its temporary configuration. A satellite pass starting during the
build would otherwise take the simulated Airspy away from the receiver checkup.

Maps use OpenStreetMap tiles when the browser can reach them and a plain
grid otherwise (Leaflet 1.9.4 is in `site/vendor/`, no CDN).

Each page needs a `<title>` and a description. The build adds the rest from
them: the icon, the page's address for search engines and the preview that a
shared link shows, with one of the overview's pictures. GitHub Pages shows
`site/404.html` for an address that does not exist.

The former address <https://fantuz.github.io/SDR-revival/> forwards here. Its
redirect page is in the repository
[fantuz/fantuz.github.io](https://github.com/fantuz/fantuz.github.io).

| Real antenna, on a map | The same antenna in 3D |
| --- | --- |
| ![Real coverage on a map](img/demo-real-map.png) | ![Real coverage in 3D](img/demo-real-3d.png) |

| Dashboard replay | TDOA hunt |
| --- | --- |
| ![Dashboard replay](img/demo-dashboard.png) | ![TDOA hunt](img/demo-tdoa.png) |
| **Aircraft** | **Waterfall** |
| ![Aircraft](img/demo-adsb.png) | ![Waterfall](img/demo-signals.png) |
| **Tuner** | **Experiments** |
| ![Tune the simulated waterfall to a pulsed signal at 650 kHz](img/demo-tuner.png) | ![Coax measurements and a chart showing six simulated meteor echoes](img/experiment-cards.png) |

## Real captures

`tools/site_capture.py` runs on a box that has received something. It opens
the message store and the gain settings read-only, uses no radio, and writes
these files for `site/captures/`:

```sh
python3 tools/site_capture.py coverage --messages /var/lib/sdrbox/messages.db \
    --stations /etc/sdrbox/stations.yaml --heard "RTL-SDR=adsb" \
    --place "Geneva, right bank" --out coverage.json
python3 tools/site_capture.py gain --tuning /var/lib/sdrbox/gain/tuning.json --out gain.json
python3 tools/site_capture.py check coverage.json gain.json
```

`coverage.json` shows where an antenna hears aircraft and not where it stands:

- Receptions are added up in fixed squares of about 11 km, 1 km high, with a
  rough count. Only squares with two or more aircraft are kept, at least
  3 km up and 25 km or more from the drawn antenna: low, near aircraft say
  most about where an antenna is.
- The antenna is drawn at a random spot of a public district, never close to
  the real one.
- The file holds a month and a number of days. It has no position, distance,
  level, terrain, time, address, callsign or serial number.

What stays visible is the region: nobody can take that out of a coverage map.
Leave the file out if that is too much. `check` refuses every key and value
it does not know, and the build and the tests run it again, so nothing can be
added by hand unnoticed.

`gain.json` holds the noise floor per gain step, by kind of radio and band.

### A picture of a real signal

`waterfall.json` holds small waterfalls, one per radio and kind of signal. Record
a minute or more with a free radio, then export the signal:

```sh
sdr-record airspy 227.36M 2.5M 70 15 dab
python3 tools/site_capture.py waterfall --recording /srv/sdr/iq/DAY/NAME.sigmf-meta \
    --radio "Airspy R2" --kind dab --gain "15 dB" --out site/captures/waterfall.json
```

- Only signals meant for everybody can be exported: `dab`, `fm` and `beacon`
  (the amateur beacon bands). Any other frequency is refused, so pagers and
  conversations stay out.
- The file says how wide and long the picture is, which kind of radio it was, its
  gain and the month. The frequency, day, time, place and serial number stay
  on the box.
- A row lasts half a second or more, so neither Morse nor speech can be read
  from the picture.

There is no such file yet. **Real measurements** shows the pictures once it is
there ([#315](https://github.com/fantuznet/SDR-revival/issues/315)).

The 3D view of a capture is the dashboard's own
[3D reception map](reception-3d.md): `tools/site_real.py` runs
the box's code on the squares. Within a square the exact place of a reception
is unknown, so each dot stands at a random place in it.

## Build it yourself

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e './sdrbox[web,sat]' numpy
python3 tools/make_site.py --out _site      # about 2 minutes; --quick for a smaller one
python3 -m http.server -d _site 8000         # open http://localhost:8000
```

`--no-dashboard` skips the dashboard recording (then sdrbox need not be
installed). `--pictures` also takes the overview's pictures (about two minutes
more; needs Playwright with Chromium). Without it the overview has no
pictures. `_site/` is not kept in git.

## How it is published

[`.github/workflows/pages.yml`](../.github/workflows/pages.yml) builds the
site on every push to main, with its pictures, opens every page in Chromium
(`sdrbox/tests_ui/test_site.py`) and deploys it to GitHub Pages.
The same deployment carries the [apt repository](apt-repository.md#how-it-is-published) at `/apt`;
without it nothing is deployed. Pull requests run the same browser test on a quicker build in the CI job
"Dashboard in a browser". One-time setting for a repository admin:
**Settings > Pages > Build and deployment > Source: GitHub Actions**.

## Pictures in the docs

The diagrams are drawn by `tools/make_diagrams.py` (plain SVG) and the
screenshots by `tools/site_screenshots.py _site` (Playwright; map tiles left
out). The overview's own pictures are not kept in git. Run both after changing a page, and commit `docs/img/`:

```sh
python3 tools/make_diagrams.py
python3 tools/site_screenshots.py _site
python3 tools/site_screenshots.py _site --turning   # the real coverage, turning: README and overview
python3 tools/make_result_charts.py                 # charts of site/assets/measured.json, light and dark
```

A test compares the numbers in the charts with `measured.json`.

The satellite picture (`img/meteor-mediterranean.jpg`) is the one picture from a
satellite that is published; the maintainer agreed to it on 30 December 2026. A pass
shows the region around the antenna, so any other picture needs the maintainer's yes first.
