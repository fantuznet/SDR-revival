# SDR box

One Intel i5 PC running five receivers at once, with one
web UI (OpenWebRX+) and tools for exploring, satellites and ham-band transmit.

Plan, device comparison and what each device can decode: see the project plan doc ("SDR Box plan: multi-SDR Linux setup").

## Quick start

Three packages, built from this repository, install the whole box in one
step on Debian 13 or Ubuntu 26.04 (enable universe on Ubuntu first:
`sudo add-apt-repository universe`):

```bash
git clone https://github.com/fantuznet/sdr-revival.git ~/sdr-box && cd ~/sdr-box
./scripts/build-debs.sh                 # needs only dpkg-deb; writes dist/*.deb
sudo apt install ./dist/*.deb           # sdr-box (metapackage), sdrbox, sdrdsp
sudo reboot                             # applies the kernel blacklist
```

| Package | What it installs |
| --- | --- |
| `sdr-box` | Metapackage: drivers and SoapySDR modules from `config/packages/base.list`, GNU Radio, the kernel blacklist, `sdr-healthcheck.timer`; recommends the decoders and bladeRF firmware |
| `sdrbox` | Controller and dashboard (`/usr/bin/sdrbox`, distro `python3-fastapi`/`uvicorn`, no venv), `sdrbox.service` as user `sdr` (group plugdev), first-boot setup, `/etc/sdrbox/stations.yaml`, udev access, `sdr-record`, `sdr-check` |
| `sdrdsp` | GNU Radio command-line tools (`sdrdsp rx`, `record`, `multi`, `tx-test`) and the flowgraphs in `/usr/share/sdrdsp/flowgraphs` |

On the first boot with radios plugged in, `sdrbox-firstboot.service` runs
`sdrbox setup --firstboot`: it writes a stations file for the radios it finds,
then enables the dashboard on port 8080. To choose yourself (SpyVerter on the
Airspy? XB-200 on the bladeRF? which RTL stick does ADS-B?), run
`sudo sdrbox setup`; it shows the proposal and a diff and keeps a backup.
Remove everything with `sudo apt purge sdr-box sdrbox sdrdsp`.

`sudo ./scripts/01-install.sh --with-debs` does the same after the base
install ([docs/install.md](docs/install.md)). The packages are architecture-independent, except
the optional GPU accelerator `sdrdsp-vulkan` (amd64 and arm64, add `--gpu`;
[docs/gpu.md](docs/gpu.md)). The build is plain
`dpkg-deb` (no debhelper), reproducible from a commit, and CI installs them in
clean Debian and Ubuntu containers on every pull request.

Then open `http://<box>:8080` for the dashboard and `http://<box>:8073` for
OpenWebRX+. If something is off, run `sudo sdrbox doctor` and see
[docs/troubleshooting.md](docs/troubleshooting.md). Prefer to see each step?
[docs/install.md](docs/install.md) runs the scripts one at a time, with a
check after each.

## Supported systems

Two first-class targets, kept in step and both tested:

| | Ubuntu 26.04 LTS | Debian 13 (trixie) |
| --- | --- | --- |
| Extra archive enabled | universe | contrib (bladeRF FPGA and FX3 images), trixie-backports (SDR++) |
| SDR++ | not in the archive: upstream nightly .deb, or `sdr-build` | trixie-backports |
| HackRF tools | 2026.01.3 | 2024.02.1 (fine: the HackRF runs Mayhem) |
| bladeRF | 2024.05 | 2024.05 |
| Compose package | docker-compose-v2 | docker-compose |
| Admin rights | sudo is installed | install sudo, or run as root with `SDRBOX_USER=<you>` |

Package names live in `config/packages/*.list`, shared by both. CI resolves
every list on `ubuntu:26.04` and `debian:trixie` on each push and fails if a
base package is missing on either. Distribution differences are handled in
`scripts/lib.sh` (`detect_distro`, `setup_repos`).

## Hardware

| Device | Role |
| --- | --- |
| RTL-SDR Blog V3 | OpenWebRX+: ADS-B 1090 MHz, 24 hours |
| NooElec NESDR | OpenWebRX+: airband or marine VHF |
| Airspy R2 + SpyVerter R2 | OpenWebRX+: HF via SpyVerter, or 2 m / 70 cm |
| bladeRF x115 + XB-200 (XB-300 spare) | OpenWebRX+: 6 m, 2 m, 1.25 m; TX bench |
| HackRF One + PortaPack (Mayhem) | Free for SDR++ exploring and GNU Radio TX |

## GNU Radio, and the sdrdsp tools

Nine GNU Radio Companion flowgraphs (one or more per radio, plus record,
playback and two guarded TX tests) and a small Python package, `sdrdsp`, for
receiving, multi-channel listening, SigMF recording and TX tests from the
command line. Everything also runs on recordings, so it can be tried before
the radios are plugged in. Guide: [gnuradio/README.md](gnuradio/README.md).

```bash
python3 -m sdrdsp testsignal /tmp/test                          # no radio needed
python3 -m sdrdsp rx file:/tmp/test.sigmf-meta 145.25M nbfm
python3 -m sdrdsp rx airspy 145.5M nbfm --center 145M --squelch -50
python3 -m sdrdsp multi config/receivers.example.toml --meter   # many channels, few radios
make -C gnuradio grc                                            # open the flowgraphs
make -C gnuradio check                                          # compile + 56 offline tests
```

## Documentation

| Page | What is in it |
| --- | --- |
| [docs/install.md](docs/install.md) | The scripts one at a time, workstation layer, IQ recording, USB ports, health check, `--dry-run`/`--check`, uninstall |
| [docs/dashboard.md](docs/dashboard.md) | The dashboard: live view, job logs, editing stations, login token, API |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Symptoms and fixes for the first run on the radios; `sdrbox doctor` |
| [sdrbox/README.md](sdrbox/README.md) | The controller: stations file, decoders, message store, schedules, commands |
| [docs/architecture.md](docs/architecture.md) | How sdrbox is built |
| [docs/diagrams.md](docs/diagrams.md) | System, software layers, receive chain, multi-receiver, TX sequence, roadmap (Mermaid) |
| [docs/bringup.md](docs/bringup.md) | **The first run on the radios**: steps with pass marks, `sdrbox bench`, the 10 MHz GPSDO as clock reference |
| [docs/raspberry-pi.md](docs/raspberry-pi.md) | **Raspberry Pi 3 / 4 edge node**: what each Pi can carry (bladeRF only on a Pi 4), SD-card images (Raspberry Pi OS or Ubuntu), the Pi's radios used from the main box |
| [docs/adsb.md](docs/adsb.md) | ADS-B on its own RTL stick and the aircraft map (readsb + tar1090), serials per stick |
| [docs/rf-frontend.md](docs/rf-frontend.md) | Antennas and which radio gets which, filters, LNAs and bias tee, input limits, ADS-B near an airport, dish converters, scope and logic analyzer, TX guard, 10 MHz reference, grounding, interference, heat |
| [docs/workbench.md](docs/workbench.md) | **Capture workbench** ("Wireshark for radio"): recordings with rich SigMF metadata, replay through any station's decoder, live and replay runs side by side, waterfall with decodes |
| [docs/tdoa.md](docs/tdoa.md) | **Locating transmitters (TDOA)** from the PC and edge nodes: a DAB+ reference removes clock offsets; aircraft (ADS-B) measure node clocks and check the accuracy |
| [docs/wireguard.md](docs/wireguard.md) | **Remote TDOA nodes over WireGuard**: nodes record at an agreed time and send the file; WireGuard, chrony and token setup |
| [docs/calibration.md](docs/calibration.md) | **Calibration**: clock error from DAB+ (no generator), carrier or GPSDO lock, drift log, gain and noise-floor maps, antenna ranking, report |
| [docs/rf-chain.md](docs/rf-chain.md) | RF chain per radio and 10 MHz clock distribution (Mermaid) |
| [docs/ideas.md](docs/ideas.md) | Techniques from other SDR projects: what was taken, what is still open |
| [docs/inventory.md](docs/inventory.md) | Inventory per item (serials, revisions, firmware, photos) and what is still to get |
| [docs/gpu.md](docs/gpu.md) | **GPU acceleration** (Vulkan, optional): many channels from one stream through one shared FFT, on an old GTX 750, Intel/AMD graphics or a Pi 4; automatic CPU fallback |
| [docs/benchmarks.md](docs/benchmarks.md) | `sdrbox perf`: DSP, decoders, streaming, API and storage on Debian vs Ubuntu, Intel vs ARM; what each radio needs; tuning suggestions |
| [docs/monitoring.md](docs/monitoring.md) | Dropped samples, USB errors, Prometheus `/metrics`, power-cycling a hung radio |
| [docs/security.md](docs/security.md) | Firewall for the web ports (Docker-proof), logins, pinned OpenWebRX+ image, backups |
| [docs/regions.md](docs/regions.md) | Several countries at once (CH, FR built in): profiles, presets, receive rules; TX stays with the licence |
| [docs/hardware.md](docs/hardware.md) | The radios, the rest of the inventory (antennas, GPSDO, test gear), coverage chart, TX bench, USB layout, makers' links |
| [docs/firmware.md](docs/firmware.md) | Firmware versions and recovery |
| [docs/openwebrx-devices.md](docs/openwebrx-devices.md) | OpenWebRX+ device profiles |
| [gnuradio/README.md](gnuradio/README.md) | Flowgraphs, `sdrdsp` commands, TX safety rails, tests |
| [image/README.md](image/README.md) | USB installer image (Debian 13 / Ubuntu 26.04) that sets the box up unattended; erases the disk |
| [docs/releasing.md](docs/releasing.md) | Cutting a tagged release; what it contains; [CHANGELOG.md](CHANGELOG.md) |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Working on the repository: checks, CI, pull requests, reporting hardware results |

![The five radios](docs/images/hardware/devices.svg)

## Transmit

TX only on bands your HB9 licence covers, through a band filter, into a dummy
load first. The setup scripts never transmit. `python3 -m sdrdsp tx-test` and
the two TX flowgraphs do, and only inside `config/tx-bands.toml`, with a Morse
ID, at the lowest gain, after `--dummy-load`; see
[gnuradio/README.md](gnuradio/README.md#transmit-tests-licensed-amateurs-only).
`tx-test` first asks sdrbox to pause the receive stations near the TX
frequency and resumes them afterwards (the TX guard,
[docs/rf-frontend.md](docs/rf-frontend.md#transmitting-in-the-same-box)).

## Status

Written before the hardware was unpacked; not yet run on the real devices.
Expect small fixes on first run (tool output formats vary between versions).
The first run is tracked in the
[Hardware bring-up milestone](https://github.com/fantuznet/sdr-revival/milestones),
one issue per radio, following [docs/bringup.md](docs/bringup.md); report
results with the "Hardware report" issue form, the `sdrbox bench` table and a
`sdrbox doctor` report attached.

## Licence

MIT, see [LICENSE](LICENSE).
