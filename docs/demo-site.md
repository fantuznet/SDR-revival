# The demo website

A small website shows what the box does without a radio or an install:
**<https://fantuznet.github.io/SDR-revival/>**. Every page replays the
repository's own code run on synthetic signals; every place on it is made
up (the example nodes file and the inventions' scenes).

![How the demo website is built](img/demo-site.svg)

| Page | What it replays | Made by |
| --- | --- | --- |
| [Dashboard replay](https://fantuznet.github.io/SDR-revival/dashboard/) | The real sdrbox dashboard, fed a 45 s recording of `sdrbox serve --simulate demo`: its six themed controller pages with their tabs, including the RF map's explicit demo town on Spectrum & RF. Buttons are read-only. The dedicated Map and Transmit pages remain live-only because this recording has neither their live feeds nor control actions. | `record_dashboard()` + `site/assets/replay.js` |
| [TDOA hunt](https://fantuznet.github.io/SDR-revival/tdoa.html) | A car with a transmitter drives a loop; four nodes record it once a minute and `sdrdsp tdoa locate` finds it. Hyperbolas, 1-sigma ellipses, true route, the expected-error map, the measured delays and clock offsets. | `tdoa.simulate` + `tdoa.locate` + `tdoa.plan` |
| [ADS-B](https://fantuznet.github.io/SDR-revival/adsb.html) | Made-up flights encoded as Mode S position frames, decoded back by `sdrdsp.modes`; the nodes' clocks fitted from the aircraft (`adsb-sync`) and the multilateration error by range. | `mlat.simulate` + `modes.Tracker` + `mlat.analyse` |
| [Signals](https://fantuznet.github.io/SDR-revival/signals.html) | A 2 m band scene (CW beacon, APRS, 1750 Hz tone, weak carrier, wideband FM burst) scrolling as a waterfall. | `testsignal.make_iq` + `waterfall.compute` |
| [Inventions](https://fantuznet.github.io/SDR-revival/inventions.html) | Every `sdrdsp invent demo`, with charts; the ISM census (estimated and true positions) and drone Remote ID on a map. New inventions appear by themselves. | `sdrdsp.inventions` |

Maps use OpenStreetMap tiles when the browser can reach them and a plain
grid otherwise (Leaflet 1.9.4 is in `site/vendor/`, no CDN).

| Dashboard replay | TDOA hunt |
| --- | --- |
| ![Dashboard replay](img/demo-dashboard.png) | ![TDOA hunt](img/demo-tdoa.png) |
| **ADS-B** | **Signals** |
| ![ADS-B](img/demo-adsb.png) | ![Signals](img/demo-signals.png) |

## Build it yourself

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e './sdrbox[web,sat]' numpy
python3 tools/make_site.py --out _site      # about 2 minutes; --quick for a smaller one
python3 -m http.server -d _site 8000         # open http://localhost:8000
```

`--no-dashboard` skips the dashboard recording (then sdrbox need not be
installed). `_site/` is not kept in git.

## How it is published

[`.github/workflows/pages.yml`](../.github/workflows/pages.yml) builds the
site on every push to main, opens every standalone demo and representative
dashboard pages in Chromium
(`sdrbox/tests_ui/test_site.py`) and deploys it to GitHub Pages. Pull
requests run the same browser test on a quicker build in the CI job
"Dashboard in a browser". One-time setting for a repository admin:
**Settings > Pages > Build and deployment > Source: GitHub Actions**.

## Pictures in the docs

The diagrams are drawn by `tools/make_diagrams.py` (plain SVG) and the
screenshots by `tools/site_screenshots.py _site` (Playwright; map tiles left
out). Run both after changing a page, and commit `docs/img/`:

```sh
python3 tools/make_diagrams.py
python3 tools/site_screenshots.py _site
```
