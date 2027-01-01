# Capability matrix by platform and radio

The SDR box runs on five kinds of system: a PC install (Debian 13 or
Ubuntu 26.04), the live USB images, a system installed from a live USB, the
Raspberry Pi SD-card images (Raspberry Pi OS or Ubuntu), and
Windows ([windows.md](windows.md)). They all follow **one list**,
[`sdrbox/src/sdrbox/components.txt`](../sdrbox/src/sdrbox/components.txt),
so a decoder or a toolkit added to the box shows up everywhere it fits, and
CI fails an image that misses one of its defaults.

This page describes what is packaged or implemented. It does not mean every
combination has run on physical hardware. The evidence terms and current
qualification snapshot are in [Support and qualification levels](support-levels.md).

On a running box, see what it has and what it could add:

```bash
sdrbox extras                       # installed / default here / what it gives you
sdrbox extras list --json           # the same, for scripts
sudo sdrbox extras install ais-acars more-decoders
sdrbox extras check                 # exit 1 if a default piece of this platform is missing
```

`sdrbox extras install` runs [`scripts/components.sh`](../scripts/components.sh)
from the repository copy (`/opt/sdr-box/src` on the images, or your
checkout). On a box installed only from the `.deb` files it prints how to
get the scripts. The platform comes from `/etc/sdr-box-platform` (written by
the live and Pi image builds), else from the board (`sdrbox board`); set
`SDRBOX_PLATFORM=pc|live|pi|win` to override it. On Windows the platform is
`win`, and `sdrbox extras install` explains that nothing is added to it afterwards.

## What each platform installs

"default" is installed out of the box; "add" is one
`sudo sdrbox extras install <id>` away; "-" does not fit that platform.

<!-- platforms:start -->
| Component | What it gives you | PC | Live USB | Raspberry Pi | Windows |
| --- | --- | --- | --- | --- | --- |
| `sdrdsp` | DSP toolkit: live spectrum, listen and watch, burst hunter, gadgets, live experiments, transmit (GNU Radio) | default | default | default | default |
| `decoders` | ISM sensors (rtl_433), pagers (multimon-ng), APRS (Dire Wolf) | default | default | default | default |
| `adsb` | Aircraft: ADS-B on every radio (readsb, airspy_adsb, bladeRF_adsb; on Windows sdrdsp) | default | default | default | default |
| `ais-acars` | Ships (AIS-catcher) and aircraft messages (ACARS, acarsdec) | default | default | default | default |
| `airspy-hf` | Airspy HF+ driver for SoapySDR: a package where the distribution has it, else built from source | default | default | default | default |
| `sdrplay` | SDRplay RSP driver for SoapySDR: needs SDRplay's own API service, which you install by hand first | add | add | add | - |
| `more-decoders` | Weather satellites (SatDump), FT8/WSPR (WSJT-X), digital modes (fldigi), DAB radio (welle.io), GNSS (gnss-sdr), cubesats (gr-satellites) | default | default | add | - |
| `desktop` | Desktop SDR apps: SDR++, Gqrx, Inspectrum | default | default | - | - |
| `gpu` | GPU acceleration for sdrdsp (Vulkan, sdrdsp accel) | add | default | - | - |
| `kiosk` | Touch-screen kiosk: the dashboard full screen on an attached display | add | add | default | - |
| `openwebrx` | OpenWebRX+ web receiver (Docker container) | default | - | - | - |
<!-- platforms:end -->

Why the dashes:

- **Desktop apps on the Pi**: the Pi images are headless edge nodes (no
  desktop). Run SDR++ or GNU Radio on the PC against the Pi's radios over
  SoapyRemote instead ([raspberry-pi.md](raspberry-pi.md)).
- **GPU on the Pi**: sdrdsp's Vulkan path is not tested on the Pi's V3D
  GPU; the CPU path is used.
- **OpenWebRX+ on the live USB and the Pi**: it is a Docker container, too
  big for the live image's 2 GiB limit and for a Pi 3. sdrbox's own
  dashboard, spectrum and decoders work without it.
- **Windows**: the setup program and the zip carry sdrdsp with GNU Radio, rtl_433,
  multimon-ng, Dire Wolf and AIS-catcher (acarsdec has no Windows build, so
  `ais-acars` shows as partly installed). sdrdsp also decodes aircraft there
  ([windows.md](windows.md#aircraft)), because readsb and the other ADS-B programs
  are Linux only, like the desktop apps from Debian/Ubuntu, the Vulkan package, the
  kiosk and OpenWebRX+; install SDR++, SatDump or WSJT-X for
  Windows from their own sites if you want them next to sdrbox.
- **More decoders on the Pi** are optional: SatDump, WSJT-X and fldigi are
  happier on the PC; add them with `sudo sdrbox extras install more-decoders`
  on a Pi 4.

The PC install (`scripts/01-install.sh`) installs its defaults after the
base packages; `--no-extras` skips them and `--skip-extras adsb,kiosk`
leaves some out. `01-install.sh --check` lists any default component that
is missing.

### Decoders built from source

readsb, AIS-catcher, acarsdec and `bladeRF_adsb` are built on the box at a fixed
version, `airspy_adsb` is downloaded at one. All of them stand in one list,
[`decoder-pins.txt`](../sdrbox/src/sdrbox/decoder-pins.txt). After an update of
SDR box, `sdrbox extras` marks a decoder that is older than the list with
`update`, and the dashboard's **System > Host** panel names it.

- On a PC, the next `sudo ./scripts/01-install.sh --with-debs` builds it again,
  which takes a few minutes. `--no-rebuild` keeps the old one.
- On a Raspberry Pi the installer only says so, because building takes much longer
  there and needs the compiler back on the card. Start it when it suits you, with
  `--rebuild` or with `sudo sdrbox extras install adsb` (or `ais-acars`).

A running station keeps the old program until it starts again. A decoder outside
`/usr/local/bin`, or a newer readsb that you built yourself, is left alone.

OpenWebRX+ is the exception: `01-install.sh` installs Docker but does not
start the container, so `openwebrx` shows as missing until it runs.
`sudo sdrbox extras install openwebrx` runs
[`scripts/12-openwebrx.sh`](../scripts/12-openwebrx.sh): it installs Docker and
Compose v2 if they are missing and starts `openwebrx/docker-compose.yml`. The
component counts as installed when a container named `openwebrx` exists. Only
a user who may run `docker` can see that container, so ask with `sudo`, or as
a member of group `docker`.

## What each radio can do

The same rules as the dashboard menus (every radio's drop-down lists all of
these; what a radio cannot do stays greyed out with the reason). "with ..."
needs that converter board declared on the device in the stations file
(`direct_samp: 2`, `upconverter: spyverter`, `xb200: auto`):
[rf-frontend.md](rf-frontend.md).

Here, “yes” means the software path and device capability are implemented. It
does not replace a physical qualification record for that radio, driver and
operation.

<!-- radios:start -->
| Feature | RTL-SDR | Airspy R2 / Mini | Airspy HF+ | SDRplay RSP | HackRF One | bladeRF x115 |
| --- | --- | --- | --- | --- | --- | --- |
| Free for SDR++ / GNU Radio (explore) | yes | yes | yes | yes | yes | yes |
| Live spectrum and waterfall | yes | yes | yes | yes | yes | yes |
| Aircraft (ADS-B, readsb) | yes | yes | no | yes | yes | yes |
| ISM sensors 433 MHz (rtl_433) | yes | yes | no | yes | yes | yes |
| ISM sensors 868 MHz (rtl_433) | yes | yes | no | yes | yes | yes |
| APRS 144.800 MHz (Dire Wolf) | yes | yes | yes | yes | yes | with XB-200 |
| CB packet radio, channel 24, 27.235 MHz (Dire Wolf) | yes | yes | yes | yes | yes | with XB-200 |
| Ships (AIS 162 MHz, AIS-catcher) | yes | yes | yes | yes | yes | with XB-200 |
| Aircraft messages (ACARS 131.5-131.8 MHz, acarsdec) | yes | yes | yes | yes | yes | with XB-200 |
| Pagers, DAPNET 439.9875 MHz (multimon-ng) | yes | yes | no | yes | yes | yes |
| Watch 2 m calling 145.500 MHz (signal events) | yes | yes | yes | yes | yes | with XB-200 |
| Watch 70 cm 433.500 MHz (signal events) | yes | yes | no | yes | yes | yes |
| Airband guard 121.500 MHz (AM, signal events) | yes | yes | yes | yes | yes | with XB-200 |
| Watch CB channel 9, 27.065 MHz FM (signal events) | yes | yes | yes | yes | yes | with XB-200 |
| Burst hunter 433 MHz (gadget hunt) | yes | yes | no | yes | yes | yes |
| Burst hunter 868 MHz (gadget hunt) | yes | yes | no | yes | yes | yes |
| Record Meteor-M LRPT pass (137.9 MHz, 15 min) | yes | yes | yes | yes | yes | with XB-200 |
| Experiment: meteors (live) | yes | yes | yes | yes | yes | with XB-200 |
| Experiment: hydrogen (live) | yes | yes | no | yes | yes | yes |
| Experiment: presence (live) | yes | yes | no | yes | yes | yes |
| Experiment: navaids (live) | yes | yes | yes | yes | yes | with XB-200 |
| Experiment: trunk-id (live) | yes | yes | no | yes | yes | yes |
| Experiment: sync-id (live) | yes | yes | no | yes | yes | yes |
| Experiment: tetra (live) | yes | yes | no | yes | yes | yes |
| Experiment: dmr (live) | yes | yes | no | yes | yes | yes |
| Experiment: radiosonde (live) | yes | yes | no | yes | yes | yes |
| Experiment: fm-stations (live) | yes | yes | no | yes | yes | with XB-200 |
| Experiment: known-senders (live) | yes | yes | no | yes | yes | with XB-200 |
| Experiment: doppler-pass (live) | yes | yes | yes | yes | yes | with XB-200 |
| Experiment: sid (live) | no | with SpyVerter | yes | yes | no | no |
| Experiment: sferics (live) | no | with SpyVerter | yes | yes | no | no |
| Experiment: clocks (live) | with direct sampling | with SpyVerter | yes | yes | yes | with XB-200 |
| Experiment: wspr (live) | with direct sampling | with SpyVerter | yes | yes | yes | with XB-200 |
| Experiment: gps-tof (live) | yes | yes | no | yes | yes | yes |
| Experiment: echo-tof (live) | yes | yes | no | yes | yes | with XB-200 |
| Experiment: moon-echo (live) | yes | yes | yes | yes | yes | with XB-200 |
| Experiment: faraday (live) | yes | yes | yes | yes | yes | with XB-200 |
| Experiment: radio-check (live) | yes | yes | no | yes | yes | with XB-200 |
| Experiment: talk-o-meter (live) | yes | yes | yes | yes | yes | with XB-200 |
| Experiment: band-music (live) | yes | yes | no | yes | yes | with XB-200 |
| Experiment: ism-census (live) | yes | yes | no | yes | yes | yes |
| Experiment: aprs (live) | yes | yes | yes | yes | yes | with XB-200 |
| Experiment: spectrum-watch (live) | no | no | no | no | yes | yes |
| Experiment: pmr446 (live) | yes | yes | no | yes | yes | yes |
| Experiment: coax-light (live) | yes | yes | yes | yes | yes | yes |
| FT8 on 20 m, 14.074 MHz USB (WSJT-X) | with direct sampling | with SpyVerter | yes | yes | yes | with XB-200 |
| DAB+ digital radio, Band III (welle.io) | yes | yes | no | yes | yes | with XB-200 |
| Weather satellite images, Meteor-M 137.9 MHz (SatDump) | yes | yes | yes | yes | yes | with XB-200 |
| Amateur cubesats, 435-438 MHz (gr-satellites) | yes | yes | no | yes | yes | yes |
| GPS L1 1575.42 MHz (gnss-sdr) | yes | yes | no | yes | yes | yes |
| Transmit | no, receive only | no, receive only | no, receive only | no, receive only | yes (TX guard) | yes (TX guard) |
<!-- radios:end -->

A feature whose programs are not installed on the box shows
`not installed on this box: sudo sdrbox extras install <id>` in the menu,
so nothing is hidden: everything the radio could do is listed, with the
one command that adds it.

Transmitting (HackRF and bladeRF) always goes through the TX guard, your
`tx-bands` file and a callsign: the dashboard's Transmit page
([transmit.md](transmit.md)), the gadgets ([gadgets.md](gadgets.md)) and
`sdrdsp tx-test --help`. It works the same on the PC, the live USB and the
Pi, which all carry sdrdsp.

## Adding a component

1. Add a line to `sdrbox/src/sdrbox/components.txt`: the programs that
   prove it is installed, how to install it (a script, `apt:@list` or
   `apt:pkg,pkg`) and its level on each platform.
2. If a dashboard feature runs it, set `needs="<id>"` on the feature in
   `sdrbox/src/sdrbox/capabilities.py`.
3. Run `python3 tools/make_platform_matrix.py` to refresh the tables above.

The live and Pi image builds then install it, and fail if it is missing.
