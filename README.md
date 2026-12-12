# SDR box

One Intel i5 PC running five receivers at once, with one
web UI (OpenWebRX+) and tools for exploring, satellites and ham-band transmit.

Plan, device comparison and what each device can decode: see the project plan doc ("SDR Box plan: multi-SDR Linux setup").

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

## Quick install (packages)

Three packages, built from this repository, install the whole box in one
step on Debian 13 or Ubuntu 26.04 (enable universe on Ubuntu first:
`sudo add-apt-repository universe`):

```bash
git clone <this repo> ~/sdr-box && cd ~/sdr-box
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
install below. The packages are architecture-independent; the build is plain
`dpkg-deb` (no debhelper), reproducible from a commit, and CI installs them in
clean Debian and Ubuntu containers on every pull request.

## Setup, in order

Plug devices in one at a time; each step ends with a check.

```bash
git clone <this repo> ~/sdr-box && cd ~/sdr-box
./scripts/00-host-report.sh           # CPU class, memory, USB 2/3 controllers, disks
sudo ./scripts/01-install.sh          # packages, blacklists, udev, Docker, health timer
sudo reboot

./scripts/02-check-devices.sh rtlsdr   # both RTL sticks; warns on duplicate serials
./scripts/02-check-devices.sh airspy
./scripts/03-update-firmware.sh hackrf # read first: keeps Mayhem on the PortaPack
./scripts/02-check-devices.sh hackrf   # PortaPack in HackRF mode
./scripts/02-check-devices.sh bladerf  # x115, FPGA autoloaded from the package

./scripts/02-check-devices.sh all --together   # all streams at once: USB load test
./scripts/05-smoke-test.sh             # receive-only smoke test of all five radios, JSON report

sudo ./scripts/04-workstation.sh      # build tools, decoders, Python, data folders, logging, USB tuning

cd openwebrx && docker compose up -d
docker exec -it openwebrx python3 openwebrx.py admin adduser <name>
# then http://<box-ip>:8073 and docs/openwebrx-devices.md
```

## Workstation layer (04-workstation.sh)

| Area | What it sets up |
| --- | --- |
| Build | gcc, CMake, Ninja, Meson, ccache, headers for libusb, FFTW, VOLK, liquid-dsp, SoapySDR, all four drivers, GNU Radio |
| Decoders | rtl_433, multimon-ng, Direwolf, welle.io, gnss-sdr, WSJT-X, fldigi, gr-satellites, SatDump, Inspectrum, Gqrx (each installed on its own; missing ones are listed) |
| Python | `/opt/sdr-box/venv` with numpy, scipy, matplotlib, SoapySDR bindings, `sigmf`, JupyterLab |
| Data | `/srv/sdr/{iq,decoded,audio,satellites,projects}`, group plugdev; IQ deleted after 14 days, decoded after 180 (see `/etc/sdr-box.conf`); `projects` is never cleaned |
| Logging | persistent journal capped at 1 GB; `/var/log/sdr-box/*.log` rotated weekly (health, recordings, builds) |
| Tuning | usbfs buffer limit removed (the 16 MB default breaks several SDRs streaming at once), USB autosuspend off, CPU governor `performance` |
| Time | chrony, so FT8 and satellite decoders have the clock right |
| Shortcuts | `sdr-check`, `sdr-record`, `sdr-build` |

### Recording IQ

```bash
sdr-record rtlsdr:00000001 1090M 2.4M 60 40 adsb-test
sdr-record airspy 137.9M 2.5M 900 15 meteor-pass
```

Each recording is a SigMF pair (`.sigmf-data` + `.sigmf-meta` with frequency,
rate, time and device), readable by SatDump, Inspectrum, GNU Radio and Python.

| Device and rate | Sample format | Disk per hour |
| --- | --- | --- |
| RTL-SDR at 2.4 MS/s | 8-bit unsigned (cu8) | about 17 GB |
| Airspy R2 at 10 MS/s | 16-bit (ci16) | about 144 GB |
| HackRF at 20 MS/s | 8-bit signed (ci8) | about 144 GB |
| bladeRF at 10 MS/s | 16-bit (ci16) | about 144 GB |
| bladeRF at 40 MS/s | 16-bit (ci16) | about 576 GB, needs an SSD |

Record narrow and short where you can: a 15-minute Meteor pass at 2.5 MS/s on the
Airspy is about 9 GB.

### Building tools from source

`sdr-build <git-url>` clones into `/opt/sdr-box/src`, detects CMake, Meson or
Make, and installs to `/usr/local`. Re-run it to update. Examples are in the
script header (libacars, dumpvdl2, dumphfdl, acarsdec, newer rtl-sdr).

## Ports

Run `lsusb -t` after plugging in. bladeRF goes on a rear USB 3 port; HackRF and
Airspy each on their own rear port; the RTL sticks can share. If
`--together` fails on HackRF or Airspy, add a PCIe USB 3 card for a second
controller.

## Health check

`sdr-healthcheck.timer` runs `02-check-devices.sh all --quick` daily at 04:30,
stopping OpenWebRX+ for about two minutes. Results go to
`/var/log/sdr-box/health.log`, one tab-separated line per check.

```bash
systemctl list-timers sdr-healthcheck.timer
column -t -s $'\t' /var/log/sdr-box/health.log | tail -n 20
```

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
| [docs/diagrams.md](docs/diagrams.md) | System, software layers, receive chain, multi-receiver, TX sequence, roadmap (Mermaid) |
| [docs/hardware.md](docs/hardware.md) | The five radios, coverage chart, TX bench, USB layout, makers' links |
| [docs/firmware.md](docs/firmware.md) | Firmware versions and recovery |
| [docs/openwebrx-devices.md](docs/openwebrx-devices.md) | OpenWebRX+ device profiles |
| [gnuradio/README.md](gnuradio/README.md) | Flowgraphs, `sdrdsp` commands, TX safety rails, tests |
| [image/README.md](image/README.md) | USB installer image (Debian 13 / Ubuntu 26.04) that sets the box up unattended; erases the disk |
| [docs/releasing.md](docs/releasing.md) | Cutting a tagged release; what it contains; [CHANGELOG.md](CHANGELOG.md) |

![The five radios](docs/images/hardware/devices.svg)

## Transmit

TX only on bands your HB9 licence covers, through a band filter, into a dummy
load first. The setup scripts never transmit. `python3 -m sdrdsp tx-test` and
the two TX flowgraphs do, and only inside `config/tx-bands.toml`, with a Morse
ID, at the lowest gain, after `--dummy-load`; see
[gnuradio/README.md](gnuradio/README.md#transmit-tests-licensed-amateurs-only).

## Checks (CI)

Every pull request runs [CI](.github/workflows/ci.yml) on Debian 13 and
Ubuntu 26.04; the single **CI gate** check passes only when all of these do:

| Job | What it checks |
| --- | --- |
| Lint and static checks | `ruff check` and `ruff format --check` (config in `ruff.toml`), shellcheck on every `*.sh`, flowgraph structure (`scripts/ci/check_grc.py`), markdownlint, relative links and anchors (lychee), workflow files (actionlint) |
| Packages | every apt package list resolves on each distro |
| sdrbox tests | controller tests against simulated devices, coverage at least 85% |
| GNU Radio flowgraphs | every `.grc` compiles with `grcc`; receive and TX-guard chains run on synthetic recordings |
| Package install | `scripts/ci/install-test.sh`: build the `.deb` files, `apt install` them in a clean container, check files, user, `sdrbox check`/`status`/`setup`, `systemd-analyze verify`, the dashboard's `/api/status`, lintian, then purge |
| Installer script | `scripts/01-install.sh --no-docker --no-gui --with-debs` in a clean container, then the same checks |
| Smoke test and release tooling | `scripts/05-smoke-test.sh` against stub radio tools (PASS and FAIL paths, never transmits), `scripts/ci/release.py` tests, CHANGELOG format |
| Installer configs | rendered preseed through `debconf-set-selections -c`; autoinstall against Subiquity's JSON schema |

Run the quick ones locally before pushing:

```sh
pip install -r .github/ci-requirements.txt
ruff check . && ruff format --check .
python3 scripts/ci/check_grc.py
(cd sdrbox && pytest)
docker run --rm -v "$PWD:/src" -w /src debian:trixie scripts/ci/install-test.sh   # package install test
```

External links are checked weekly ([links.yml](.github/workflows/links.yml)),
and Dependabot proposes GitHub Actions and Python updates every Monday.

## Status

Written before the hardware was unpacked; not yet run on the real devices.
Expect small fixes on first run (tool output formats vary between versions).

## Licence

MIT, see [LICENSE](LICENSE).
