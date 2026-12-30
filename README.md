# SDR box

<!-- project-badges:start -->
<p align="center">
  <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/live-image.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/live-image.yml/badge.svg" alt="Live USB image" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/pi-image.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/pi-image.yml/badge.svg" alt="Raspberry Pi image" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/releases/latest"><img src="https://img.shields.io/github/v/release/fantuznet/sdr-revival?sort=semver&amp;logo=github" alt="Latest release" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/releases"><img src="https://img.shields.io/github/downloads/fantuznet/sdr-revival/total?logo=github&amp;label=downloads" alt="Downloads" height="20"></a>
  <br>
  <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/nightly.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/nightly.yml/badge.svg" alt="Nightly tests" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/perf.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/perf.yml/badge.svg" alt="Benchmarks" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/windows.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/windows.yml/badge.svg" alt="Windows build" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/pages.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/pages.yml/badge.svg" alt="Demo website" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/firmware-pins.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/firmware-pins.yml/badge.svg" alt="Firmware pins" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/links.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/links.yml/badge.svg" alt="External links" height="20"></a>
  <br>
  <a href=".github/workflows/ci.yml"><img src="https://img.shields.io/badge/coverage-%E2%89%A585%25_gate-2E7D32" alt="Coverage gate 85%" height="20"></a>
  <a href="ruff.toml"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json" alt="Ruff" height="20"></a>
  <a href=".github/workflows/ci.yml"><img src="https://img.shields.io/badge/shell-ShellCheck-4EAA25?logo=gnubash&amp;logoColor=white" alt="ShellCheck" height="20"></a>
  <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/changelog-Keep_a_Changelog-E05735?logo=keepachangelog&amp;logoColor=white" alt="Keep a Changelog" height="20"></a>
  <a href="https://semver.org/"><img src="https://img.shields.io/badge/versioning-SemVer-3F4551?logo=semver&amp;logoColor=white" alt="SemVer" height="20"></a>
  <a href="openwebrx/docker-compose.yml"><img src="https://img.shields.io/badge/OpenWebRX%2B-1.2.134_pinned-1F6FEB?logo=docker&amp;logoColor=white" alt="OpenWebRX+ 1.2.134 pinned" height="20"></a>
  <br>
  <a href="docs/install.md"><img src="https://img.shields.io/badge/Debian-13_trixie-A81D33?logo=debian&amp;logoColor=white" alt="Debian 13" height="20"></a>
  <a href="docs/install.md"><img src="https://img.shields.io/badge/Ubuntu-26.04_LTS-E95420?logo=ubuntu&amp;logoColor=white" alt="Ubuntu 26.04" height="20"></a>
  <a href="docs/raspberry-pi.md"><img src="https://img.shields.io/badge/Raspberry_Pi_OS-trixie-A22846?logo=raspberrypi&amp;logoColor=white" alt="Raspberry Pi OS" height="20"></a>
  <a href="image/README.md#live-usb-image"><img src="https://img.shields.io/badge/amd64-PC_%C2%B7_live_USB-0A7BBB" alt="amd64" height="20"></a>
  <a href="docs/raspberry-pi.md"><img src="https://img.shields.io/badge/arm64-Pi_3%2F4_%C2%B7_UEFI-0A7BBB" alt="arm64" height="20"></a>
  <br>
  <a href="sdrbox/pyproject.toml"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.11+" height="20"></a>
  <a href="docs/diagrams.md"><img src="https://img.shields.io/badge/GNU_Radio-3.10-6C2DC7" alt="GNU Radio 3.10" height="20"></a>
  <a href="docs/gpu.md"><img src="https://img.shields.io/badge/GPU-Vulkan_(optional)-AC162C?logo=vulkan&amp;logoColor=white" alt="Vulkan optional" height="20"></a>
  <a href=".github/dependabot.yml"><img src="https://img.shields.io/badge/Dependabot-weekly-025E8C?logo=dependabot&amp;logoColor=white" alt="Dependabot" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/commits/main"><img src="https://img.shields.io/github/last-commit/fantuznet/sdr-revival/main" alt="Last commit" height="20"></a>
  <br>
  <a href="https://fantuznet.github.io/SDR-revival/"><img src="https://img.shields.io/badge/demo-live_dashboard-0A7BBB?logo=githubpages&amp;logoColor=white" alt="Live demo" height="20"></a>
  <a href="docs/windows.md"><img src="https://img.shields.io/badge/Windows-setup_program_%7C_zip-0078D4" alt="Windows setup program and zip" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/issues"><img src="https://img.shields.io/github/issues/fantuznet/sdr-revival" alt="Open issues" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/milestone/1"><img src="https://img.shields.io/github/milestones/progress-percent/fantuznet/sdr-revival/1?label=hardware%20bring-up" alt="Hardware bring-up milestone" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/graphs/commit-activity"><img src="https://img.shields.io/github/commit-activity/m/fantuznet/sdr-revival" alt="Commit activity" height="20"></a>
  <br>
  <a href="docs/support-levels.md"><img src="https://img.shields.io/badge/RTL--SDR-implemented%20%C2%B7%20bring--up%20in%20progress-0A7BBB" alt="RTL-SDR implemented; physical bring-up in progress" height="20"></a>
  <a href="docs/support-levels.md"><img src="https://img.shields.io/badge/Airspy_R2-implemented%20%C2%B7%20bring--up%20in%20progress-0A7BBB" alt="Airspy R2 implemented; physical bring-up in progress" height="20"></a>
  <a href="docs/support-levels.md"><img src="https://img.shields.io/badge/HackRF_One-implemented%20%C2%B7%20bring--up%20in%20progress-0A7BBB" alt="HackRF One implemented; physical bring-up in progress" height="20"></a>
  <a href="docs/support-levels.md"><img src="https://img.shields.io/badge/bladeRF_x115-implemented%20%C2%B7%20bring--up%20in%20progress-0A7BBB" alt="bladeRF x115 implemented; physical bring-up in progress" height="20"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/fantuznet/sdr-revival" alt="License: MIT" height="20"></a>
</p>
<!-- project-badges:end -->

<p align="center">
  <a href="https://github.com/fantuznet/SDR-revival/releases"><img src="https://img.shields.io/badge/Download-Releases-16794b?style=for-the-badge&amp;logo=github" alt="Download from GitHub Releases"></a>
</p>

In [Releases](https://github.com/fantuznet/SDR-revival/releases), open
**Assets** on the latest stable version. Choose the file for your machine and
download its matching checksum. Release automation keeps a new release as a
private draft until the core packages, Windows bundle and image matrix have
been verified, so a published latest release should contain the complete set.

| I want to | Choose |
| --- | --- |
| Explore without installing or owning a radio | [Browser demo](https://fantuznet.github.io/SDR-revival/) with made-up signals, and [measurements from real radios](https://fantuznet.github.io/SDR-revival/measured.html) |
| Try the desktop from a USB stick | [Debian or Ubuntu live ISO](image/README.md#live-usb-image) ending in `amd64.iso` for Intel/AMD PCs or `arm64.iso` for ARM UEFI machines |
| Set up a Raspberry Pi | [Raspberry Pi OS or Ubuntu](docs/raspberry-pi.md) with `-pi-` in the name and the extension `.img.xz` |
| Add SDR box to an existing Linux system | [Debian packages](docs/install.md) ending in `_all.deb` for Debian 13 or Ubuntu 26.04 |
| Try it on Windows 10 or 11 | [Setup program](docs/windows.md) named `sdrbox-windows-x64-<version>-setup.exe`, or the `.zip` to run without installing |

Use the image's `.sha256` file for a USB stick or SD card and `SHA256SUMS`
for packages. Checksums detect download corruption; they are not signatures.
**Writing an image erases the selected drive.** GitHub's **Source code**
archives are for building the software yourself, not prebuilt installations.

<p align="center">
  <a href="https://fantuznet.github.io/SDR-revival/signals.html#tuner"><img src="docs/img/demo-tuner.png" width="48%" alt="Tune the simulated waterfall to a pulsed signal at 650 kHz"></a>
  <a href="https://fantuznet.github.io/SDR-revival/inventions.html"><img src="docs/img/experiment-cards.png" width="48%" alt="Coax measurements and a chart showing six simulated meteor echoes"></a>
  <br>
  <a href="https://fantuznet.github.io/SDR-revival/signals.html#tuner">Tune a waterfall</a> · <a href="https://fantuznet.github.io/SDR-revival/inventions.html">Explore 41 radio experiments</a>
</p>

SDR box is a local-first controller that assigns several software-defined
radios to existing receivers and decoders, supervises them, and presents their
health and decoded data in one dashboard. `sdrdsp` is the optional GNU Radio
DSP and experimentation layer. The Intel i5 and five named radios form the
reference appliance, not a minimum requirement. See the
[architecture](docs/architecture.md), [platform and radio matrix](docs/platforms.md)
and [qualification levels](docs/support-levels.md).

![Architecture: radios on USB, sdrbox gives each one a job, one dashboard controls them](docs/img/architecture.svg)

> [!IMPORTANT]
> The software, packages and images are extensively tested in CI with
> simulated radios and recordings. Physical qualification is still in
> progress and applies to a named device, host, driver and operation—not every
> combination that the code can address. See
> [Support and qualification levels](docs/support-levels.md) and the
> [hardware bring-up milestone](https://github.com/fantuznet/SDR-revival/milestone/1).

## Interface at a glance

These current interface captures use simulated data. They demonstrate the
controller and browser workflows, not physical radio qualification.

| [Controller dashboard](docs/dashboard.md) | [Live spectrum](docs/dashboard.md#live-spectrum) | [Touch kiosk](docs/kiosk.md) |
| --- | --- | --- |
| ![sdrbox dashboard showing six simulated receivers, station controls, decoded messages and the OpenWebRX+ bridge](docs/img/sdrbox-dashboard.png) | ![Live spectrum and waterfall of a simulated 2 m band, zoomed in on a part of the span](docs/img/live-spectrum.png) | ![Touch kiosk receiver, map and screensaver views on an 800×480 display](docs/img/kiosk.png) |

## See it working, no radio needed

The [demo website](https://fantuznet.github.io/SDR-revival/) replays the
box on synthetic signals in your browser: the whole dashboard with its 2D and
3D maps, calibration, decoders and self-tests, a TDOA hunt, ADS-B aircraft, a
waterfall and every experiment. Those places are made up.

[Real measurements](https://fantuznet.github.io/SDR-revival/measured.html)
shows what real radios did: where an antenna hears aircraft, on a map and in
3D, how three radios keep time against DAB+, gain sweeps, TETRA and DMR
networks. The antenna is drawn away from its real place.
[Decoders](https://fantuznet.github.io/SDR-revival/decoders.html) says how far
each decoder is proven. How the site is built:
[docs/demo-site.md](docs/demo-site.md).

| [**Real antenna, on a map**](https://fantuznet.github.io/SDR-revival/measured.html#coverage) | [**The same antenna in 3D**](https://fantuznet.github.io/SDR-revival/dashboard/spectrum.html?capture=coverage-0) |
| --- | --- |
| ![Squares where a real RTL-SDR heard aircraft, around an antenna drawn away from its real place](docs/img/demo-real-map.png) | ![The space a real antenna covers, by direction and height; red where it reaches much less far](docs/img/demo-real-3d.png) |

| [Dashboard replay](https://fantuznet.github.io/SDR-revival/dashboard/) | [TDOA hunt on a map](https://fantuznet.github.io/SDR-revival/tdoa.html) |
| --- | --- |
| ![Replay of six synthetic receiver cards, station controls and decoded messages](docs/img/demo-dashboard.png) | ![Synthetic TDOA map with four receiver nodes, hyperbolas and a computed fix](docs/img/demo-tdoa.png) |
| [**ADS-B aircraft**](https://fantuznet.github.io/SDR-revival/adsb.html) | [**Waterfall of the 2 m band**](https://fantuznet.github.io/SDR-revival/signals.html) |
| ![Polar plot of synthetic ADS-B aircraft with callsigns, altitude, heading and range](docs/img/demo-adsb.png) | ![Synthetic 2 m waterfall with carriers and an annotated signal list](docs/img/demo-signals.png) |

## Try it from a USB stick

Each published [release](https://github.com/fantuznet/sdr-revival/releases/latest)
includes live USB images of the whole box for Debian 13 and Ubuntu 26.04
(amd64 and arm64). Our checks boot them all in a virtual machine and install the
amd64 ones there. Write one to a stick, boot, plug in the radios and open the
dashboard. Keep changes on the stick if you like, and install to a disk from the
boot menu when you are happy.
No password is baked in; see [image/README.md](image/README.md#live-usb-image).
The GPU accelerator (Vulkan) is built in. Plug in a disk labelled
`SDRBOX-DATA` and recordings and captures go there instead of RAM; save a
**profile** to bring your stations and settings to a fresh RAM-only boot,
permanent install or Raspberry Pi card. Import from a data disk is opt-in
([docs/storage-and-profiles.md](docs/storage-and-profiles.md)).

## Stable Linux quick start

On a Debian 13 or Ubuntu 26.04 PC, install from a reviewed release tag rather
than mutable `main`. Check the latest stable tag on the
[Releases page](https://github.com/fantuznet/SDR-revival/releases); replace
`v0.26.0` below when a newer release is available. On Ubuntu, enable universe
first with `sudo add-apt-repository universe`.

```bash
git clone --branch v0.26.0 --depth 1 https://github.com/fantuznet/sdr-revival.git ~/sdr-box && cd ~/sdr-box
sudo ./scripts/01-install.sh --with-debs   # drivers, Docker, blacklist, the three packages below, decoders
sudo reboot                                # applies the kernel blacklist and your new groups
cd ~/sdr-box
docker compose -f openwebrx/docker-compose.yml up -d
docker exec -it openwebrx openwebrx admin adduser operator  # choose your own username
```

To update, fetch the tags, review the next release's notes, switch explicitly
to that tag, then rerun the installer:

```bash
cd ~/sdr-box
SDRBOX_RELEASE=v0.26.0          # replace with the reviewed newer release tag
git fetch --depth 1 origin tag "$SDRBOX_RELEASE"
git switch --detach "$SDRBOX_RELEASE"
sudo ./scripts/01-install.sh --with-debs
./scripts/01-install.sh --check --with-debs
```

The installer rebuilds the packages from that checkout and re-applies the
OpenWebRX+ compose file. Running directly from `main` is the development path;
use it only when you intend to test unreleased changes.
The other routes (packages only, release `.deb` files, images) and when
they fit: [docs/install.md](docs/install.md#which-procedure-debian-13-or-ubuntu-2604-pc).

`./scripts/build-debs.sh --install` builds and installs only the three
packages (no Docker, backports or decoders): it suits a box the line above
already set up. It asks for sudo and installs from a copy in `/tmp`.
The installer keeps earlier builds in `dist/` and passes only the current
build to APT. For a manual install, select the three matching package
filenames explicitly. Check the installed versions with
`dpkg-query -W sdr-box sdrbox sdrdsp`.

| Package | What it installs |
| --- | --- |
| `sdr-box` | Metapackage: drivers and SoapySDR modules from `config/packages/base.list`, GNU Radio, the kernel blacklist, `sdr-healthcheck.timer`; recommends the decoders and bladeRF firmware |
| `sdrbox` | Controller and dashboard (`/usr/bin/sdrbox`, distro `python3-fastapi`/`uvicorn`, no venv), `sdrbox.service` as user `sdr` (group plugdev), first-boot setup, `/etc/sdrbox/stations.yaml`, udev access, `sdr-record`, `sdr-check` |
| `sdrdsp` | GNU Radio command-line tools (`sdrdsp rx`, `record`, `multi`, `tx-test`) and the flowgraphs in `/usr/share/sdrdsp/flowgraphs` |

On the first boot, `sdrbox-firstboot.service` runs `sdrbox setup --firstboot`:
it writes a stations file for the radios it finds, then enables the dashboard
on port 8080. With no radio plugged in the dashboard starts all the same, with
a **Find radios** button for later. To choose yourself (SpyVerter on the
Airspy? XB-200 on the bladeRF? which RTL stick does ADS-B?), run
`sudo sdrbox setup`; it shows the proposal and a diff and keeps a backup. Run
it again after you plug in another radio: it adds what is new and keeps what you
wrote. With `--callsign HB9XYZ` or `--country US` it also writes your licence
country and the regions to receive in. With a saved position it suggests the
regions, and the neighbours near a border.
Remove everything with `sudo apt purge sdr-box sdrbox sdrdsp`.

The packages are architecture-independent, except
the optional GPU accelerator `sdrdsp-vulkan` (amd64 and arm64, add `--gpu`;
[docs/gpu.md](docs/gpu.md)). The build is plain
`dpkg-deb` (no debhelper), reproducible from a commit, and CI installs them in
clean Debian and Ubuntu containers on every pull request.

Then open `https://<box>:8080` for the dashboard and `http://<box>:8073` for
OpenWebRX+. The package creates a self-signed dashboard certificate, so verify
its fingerprint and trust it explicitly as described in
[Dashboard TLS](docs/dashboard.md#https-and-certificates); it encrypts the
login but is not a public identity. If something is off, run `sudo sdrbox
doctor` and see
[docs/troubleshooting.md](docs/troubleshooting.md). Prefer to see each step?
[docs/install.md](docs/install.md) runs the scripts one at a time, with a
check after each.

## CI package targets

Two first-class Linux package targets are kept in step and tested in clean CI
containers. That proves package installation and simulated execution, not
every physical radio, kernel and USB-controller combination; see
[qualification levels](docs/support-levels.md).

| | Ubuntu 26.04 LTS | Debian 13 (trixie) |
| --- | --- | --- |
| Extra archive enabled | universe | contrib (bladeRF FPGA and FX3 images), trixie-backports (SDR++) |
| SDR++ | not in the archive: upstream nightly .deb, or `sdr-build` | trixie-backports |
| HackRF tools | 2026.01.3 | 2024.02.1 (fine: the HackRF runs Mayhem) |
| bladeRF | 2024.05 | 2024.05 |
| Compose v2 package (main archive) | docker-compose-v2 | docker-compose |
| Admin rights | sudo is installed | install sudo, or run as root with `SDRBOX_USER=<you>` |

Package names live in `config/packages/*.list`, shared by both. CI resolves
every list on `ubuntu:26.04` and `debian:trixie` on each push and fails if a
base package is missing on either. Distribution differences are handled in
`scripts/lib.sh` (`detect_distro`, `setup_repos`).

## Hardware

This is the intended reference arrangement. It is not a claim that every row
has completed physical qualification; follow the linked support record above.

| Device | Reference role |
| --- | --- |
| RTL-SDR Blog V3 | ADS-B 1090 MHz with readsb, 24 hours |
| NooElec NESDR | OpenWebRX+: airband or marine VHF |
| Airspy R2 (+ SpyVerter R2 for HF) | OpenWebRX+: 2 m / 70 cm, or HF with the SpyVerter |
| [bladeRF x115 + XB-200](docs/bladerf.md) (XB-300 spare) | OpenWebRX+: 6 m, 2 m, 1.25 m; TX bench |
| HackRF One + PortaPack (Mayhem) | Free for SDR++ exploring and GNU Radio TX |
| [Airspy HF+](docs/airspy-hf.md) (planned, not tried on a real one) | OpenWebRX+: short wave without a converter, 2 m |

**Overview** shows [matched receivers](docs/dashboard.md#which-receivers-are-shown).
Select **Show unavailable** to check a missing USB serial, or open
[Guided setup](docs/monitoring.md#guided-setup) to check clocks and converters.
The full Linux setup also offers manual [OpenWebRX+ profiles](docs/openwebrx-devices.md#manual-hf-and-vhf-stations)
for the RTL-SDR Blog V4, Airspy HF+ and [SDRplay RSP](docs/sdrplay.md). Check driver
support on the host and in the container before starting.
[More radio models](docs/more-radios.md) says which others work, and what the rest would need.

**Ham radio → [HF listening](docs/ham-info.md#hf-listening)** helps plan a
shortwave session. Pick a dial frequency, check the converter offset and
dipole length, then compare the path forecast with local noise in RF Map.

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
make -C gnuradio check                                          # compile + the offline test suite
```

## Documentation

Start with the page for the task at hand:

| Task | Start here |
| --- | --- |
| See current priorities and follow-up issues | [Project roadmap](docs/roadmap.md) and [operator needs](docs/operator-needs.md) |
| Choose a platform and understand what has actually been tested | [Support and qualification levels](docs/support-levels.md), then [Platforms and radios](docs/platforms.md) |
| Install or update a Linux PC | [Installation](docs/install.md), then [Your first evening with the box](docs/first-evening.md) |
| Boot a live system, prepare a Pi or use Windows | [USB images](image/README.md), [Raspberry Pi](docs/raspberry-pi.md), [Windows](docs/windows.md) |
| Configure and operate the controller | [Dashboard](docs/dashboard.md), [Controller reference](sdrbox/README.md), [Troubleshooting](docs/troubleshooting.md) |
| Bring up a physical radio | [Bring-up plan](docs/bringup.md), [Hardware reference](docs/hardware.md), [Inventory](docs/inventory.md) |
| See what the box asks online, and stop it | [Privacy](docs/privacy.md) |
| Understand deployment security or report a vulnerability | [Security and backups](docs/security.md), [Hardening review and follow-ups](docs/security-review.md), [Security policy](SECURITY.md) |
| Develop or release the project | [Contributing](CONTRIBUTING.md), [Architecture](docs/architecture.md), [Releasing](docs/releasing.md) |

Detailed reference:

| Page | What is in it |
| --- | --- |
| [docs/support-levels.md](docs/support-levels.md) | The difference between implementation, simulated/recorded tests, packaging, physical qualification and endurance evidence |
| [docs/security-review.md](docs/security-review.md) | P0/P1 remediation evidence and the remaining security qualification/defence-in-depth register |
| [docs/development-practices.md](docs/development-practices.md) | Project-management, testing/CI, security, performance, documentation and release working agreement |
| [docs/testing.md](docs/testing.md) | How the project is tested: what runs on every pull request and every night, where each test lives, markers, property-based tests, coverage floors |
| [docs/platforms.md](docs/platforms.md) | **Capability matrix by platform and radio**: what the PC install, live USB, Pi images and Windows bundle carry, `sdrbox extras`, and which hardware paths are implemented; qualification is tracked separately |
| [docs/install.md](docs/install.md) | The scripts one at a time, workstation layer, IQ recording, USB ports, health check, `--dry-run`/`--check`, uninstall |
| [docs/demo-site.md](docs/demo-site.md) | **Demo website**: replays of the dashboard, a TDOA hunt, ADS-B, a waterfall and the inventions on synthetic data; how it is built and published |
| [docs/storage-and-profiles.md](docs/storage-and-profiles.md) | **External data disk and box profiles**: recordings and validation results on a disk labelled `SDRBOX-DATA`, profiles for RAM-only live boots, permanent installs and Pi cards, zram and live-session speed |
| [docs/dashboard.md](docs/dashboard.md) | The dashboard: pages by theme (Overview, Guide, Decoders, Tracking, Spectrum & RF, Ham radio, Lab, Fleet, System, Map, Point, Transmit), light, dark and red night colours, live view, job logs, editing stations, login token, API |
| [docs/guide.md](docs/guide.md) | **Guide page** (`/guide`): nine goals, from the first aircraft to a clock calibration, each with its steps; a strip goes along to the tools, and the box sees which steps are done |
| [docs/fleet.md](docs/fleet.md) | **Several boxes on one page** (`/fleet`): the PC and its Pi nodes with health, radios, stations and decodes; pairing with a code, what a node lets the main box do, TDOA recordings with a key that opens nothing else, what the other boxes hear on the map and, if both sides want it, in one message log |
| [docs/traffic-map.md](docs/traffic-map.md) | **Map page** (`/map`): APRS, aircraft, ships, sensors, sondes, WSPR spots, satellites, receivers and fox hunt bearings on one map, with trails, a time slider and replay |
| [docs/bearing.md](docs/bearing.md) | **Direction finding** · Compare frequencies, modes and antennas in the dashboard or CLI. Check switched levels, calibrated pairs and arrays against a known beacon |
| [docs/pointing.md](docs/pointing.md) | **Point page** (`/point`): a Yagi or another directional antenna turned by hand, with a phone as its instrument panel: signal meter with a tone, compass, bearings that cross on the map, the antenna's pattern, where to point through a satellite pass, and a check against known directions. Tested on simulated radios only so far |
| [docs/transmit.md](docs/transmit.md) | **TX page** (`serve --allow-tx`): CW beacon, test tone, APRS, playback of your recordings from the HackRF or bladeRF; band allowlist, callsign ID, arm and confirm, STOP, audit log |
| [docs/first-evening.md](docs/first-evening.md) | **Your first evening with the box**: seven things to do, from the update to aircraft on a Windows PC, with what came out on real radios |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Symptoms and fixes for the first run on the radios, and for reception that is weak, silent or wrong; `sdrbox doctor` |
| [docs/field-tests.md](docs/field-tests.md) | **Field tests**: every check on a real radio, which ones passed, when and with which radio, and which are still open; the same list as in the dashboard (Guide page), where you note your own |
| [sdrbox/README.md](sdrbox/README.md) | The controller: stations file, decoders, message store, schedules, commands |
| [docs/architecture.md](docs/architecture.md) | How sdrbox is built |
| [docs/diagrams.md](docs/diagrams.md) | System, software layers, receive chain, multi-receiver and TX sequence (Mermaid) |
| [docs/bringup.md](docs/bringup.md) | **The first run on the radios**: steps with pass marks, `sdrbox bench`, the 10 MHz GPSDO as clock reference |
| [docs/windows.md](docs/windows.md) | **Windows (setup program or zip)**: sdrbox, dashboard, sdrdsp, GNU Radio, SoapySDR and the radios' drivers, decoders with Windows builds, aircraft with sdrdsp; the driver step without Zadig, updates, where files go, what works |
| [docs/raspberry-pi.md](docs/raspberry-pi.md) | **Raspberry Pi 3 / 4 edge node**: what each Pi can carry (bladeRF only on a Pi 4), SD-card images (Raspberry Pi OS or Ubuntu), the Pi's radios used from the main box |
| [docs/kiosk.md](docs/kiosk.md) | **Touch kiosk**: the dashboard full screen on a Pi touch screen (official 7", HDMI or SPI panels) or any monitor, with an idle screensaver of live data; settings from the SD card |
| [docs/adsb.md](docs/adsb.md) | ADS-B on its own RTL stick and the aircraft map (readsb + tar1090), serials per stick |
| [docs/airspy-hf.md](docs/airspy-hf.md) | **Airspy HF+** Dual Port and Discovery: what it can receive, its driver, rates and gain |
| [docs/sdrplay.md](docs/sdrplay.md) | **SDRplay RSP**: the program of its maker that you install by hand, inputs, rates, gain and bias tee |
| [docs/more-radios.md](docs/more-radios.md) | **More radio models**: which ones work, which could come next and what each needs, which one to buy |
| [docs/ais-acars.md](docs/ais-acars.md) | Ships (AIS-catcher) and aircraft messages (acarsdec) on any of the radios |
| [docs/bias-tee.md](docs/bias-tee.md) | **Bias tee (antenna port power)**: which of the radios has one (voltage, current, revision), `bias_tee:` on a radio or a station, how every job gets it, safety with DC-shorted antennas |
| [docs/rf-frontend.md](docs/rf-frontend.md) | Antennas and which radio gets which, filters, LNAs and bias tee, input limits, ADS-B near an airport, dish converters, scope and logic analyzer, TX guard, 10 MHz reference, grounding, interference, heat |
| [docs/workbench.md](docs/workbench.md) | **Capture workbench** ("Wireshark for radio"): recordings with rich SigMF metadata, replay through any station's decoder, live and replay runs side by side, waterfall with decodes |
| [docs/tdoa.md](docs/tdoa.md) | **Locating transmitters (TDOA)** from the PC and edge nodes: a DAB+ reference removes clock offsets; aircraft (ADS-B) measure node clocks and check the accuracy |
| [docs/wireguard.md](docs/wireguard.md) | **Remote TDOA nodes over WireGuard**: nodes record at an agreed time and send the file; WireGuard, chrony and pairing |
| [docs/gain.md](docs/gain.md) | **Gain and sensitivity**: every radio's real gain stages, auto-tuning per radio and band before a station starts, learning from decoded traffic, pins from the dashboard |
| [docs/calibration.md](docs/calibration.md) | **Calibration**: clock error from DAB+ (no generator), carrier or GPSDO lock, drift log, gain and noise-floor maps, antenna ranking, report |
| [docs/checkup.md](docs/checkup.md) | **Station check-up** (`sdrbox checkup`, System page): noise and carriers that never stop at one radio, a leaking 10 MHz clock among them, compared with the check before, and what to do |
| [docs/rf-chain.md](docs/rf-chain.md) | RF chain per radio and 10 MHz clock distribution (Mermaid) |
| [docs/clock-reference.md](docs/clock-reference.md) | **Clock reference**: which radio runs from the 10 MHz GPSDO and which from its crystal (`sdrbox clock`), compared with `clock:`; the 10 MHz checked against DAB+ transmitters; GPSDO fix, satellites and PPS from gpsd; kernel PPS; Leo Bodnar GPS clock status, guarded settings, [passive and on-demand satellite readings](docs/bodnar-telemetry.md) and [read-only LBE-142x checks](docs/bodnar-142x.md) |
| [Field checklist](docs/field-checklist.md) | Verify GPSDO identity and lock flags, OpenWebRX+ listener continuity, TETRA frequency measurements and the DMR channel scan. |
| [docs/dmr.md](docs/dmr.md) | **DMR networks** (`sdrdsp dmr`, dashboard Decoders page): every DMR channel in a band slice, live or in a recording, with colour code, Tier III network, site and announced neighbour sites, vendor systems by name, use of both time slots and encryption flags; no voice, no addresses, no decryption; tested on synthetic signals and against DSDcc, including one public off-air sample, and on one idle amateur repeater received by the box |
| [docs/tetra.md](docs/tetra.md) | **TETRA network monitor** (`sdrdsp tetra`, dashboard Decoders page): which TETRA networks and cells are on the air, location areas, neighbour cells, load, security class and encryption flags from the broadcast signalling only; no voice, no addresses, no decryption; tested on synthetic signals, against osmo-tetra and on real networks received with a bladeRF |
| [docs/satellite-pictures.md](docs/satellite-pictures.md) | **Pictures from weather satellites** (`sdrbox satpictures`, dashboard Decoders page): Meteor-M passes are recorded, cut down to the satellite's channel (`sdrdsp reduce`), decoded with SatDump and shown with their number of frames |
| [docs/amateur-satellites.md](docs/amateur-satellites.md) | **Amateur satellites and the ISS** (`sdrbox satplan`, `sdrdsp downlink`, dashboard Decoders page): which of some thirty satellites are worth recording tonight and why, one station tuned for each pass, then pictures (SSTV), packets (1200 and 9600 baud) and Morse beacons without the Doppler shift. The Doppler curve of a pass names every satellite in the recording and says how far off its frequency is. On the first real passes the curves worked; nothing was decoded from one yet |
| [docs/tetrapol.md](docs/tetrapol.md) | **TETRAPOL networks** (Polycom, INPT; `sdrdsp tetrapol`, and in the network watch): which cells are on the air, their channels, neighbours and load, and whether calls are marked as encrypted, from what a cell tells every radio; no speech, no messages, no radio or group numbers, no decryption; tested on synthetic signals, against TETRAPOL-kit and for an hour on real networks |
| [docs/network-watch.md](docs/network-watch.md) | **DMR, TETRA and TETRAPOL networks across several radios** (`sdrbox netwatch`, dashboard Decoders page): some radios stay on the control channels, the others visit the channels those hand out and search the bands; one view per network with who hears what, also what a paired box heard; the plan follows the networks to their neighbour sites, DMR and TETRAPOL channel numbers get their frequencies, and the load of each site is kept for a year. Tested on made-up networks, and with two real radios on TETRA and one DMR network |
| [docs/clear-traffic.md](docs/clear-traffic.md) | **Clear DMR and TETRA calls** (`sdrdsp calls`, dashboard Decoders page): records calls that are not encrypted, with the share of wrong bits, and makes sound of them with voice decoders that you build yourself; keeps clear text messages too. Amateur bands at any time, other channels only in test mode or with a switch of the box's administrator, the [exception for skilled, licensed operators](docs/clear-traffic.md#the-exception-for-skilled-licensed-operators) who are authorized for a network; nothing encrypted is ever kept. Tested on made-up signals and, for DMR speech, one public off-air sample, not yet with the box's own radios |
| [docs/inventions.md](docs/inventions.md) | **Inventions**: 41 receive-only experiments (one is a fuzzer for the box's own parsers) with ratings, diagrams, references and runnable code (`sdrdsp invent`): winds aloft from airliners, drone Remote ID, WSPR and APRS panels, meteor counting, ISM census, hydrogen line, speed of light from a coax stub, Inmarsat wobble, DMR/TETRA/PMR446 identification, TETRA and DMR network monitors, weather balloons on the map, FM stations by name with distant reception, GPS interference seen through aircraft, trunked-radio traffic, sidereal day, atmospheric refraction, presence, solar flares, passive radar and more |
| [docs/privacy.md](docs/privacy.md) | **What goes online**: every service the box asks by itself, what it learns and when, one switch that stops it all, and the optional check for a new version |
| [docs/data-sharing.md](docs/data-sharing.md) | **Data hub** (`sdrdsp hub`): fetch space weather, WSPR, OpenSky, SatNOGS, SondeHub, aprs.fi and APRS-IS data; export your decodes as JSON lines, GeoJSON or CSV; share with WSPRnet and APRS-IS (opt-in, off by default) |
| [docs/tracks.md](docs/tracks.md) | **Tracking**: every sender over time across radios and decoders, links (aircraft and its ACARS, several radios, hunter bursts decoded, senders heard together), the live feed's details, and a **fox hunt** panel with a level meter, bearings and where they cross |
| [docs/gadgets.md](docs/gadgets.md) | **Gadgets** in the spirit of Flipper Zero and PortaPack Mayhem (`sdrdsp gadget`): Flipper `.sub` and Mayhem `.C16` captures to and from SigMF, a ProtoView-style pulse analyzer, a signal hunter, the sensor bestiary, a fox-hunt meter, and for licensed hams a waterfall painter, POCSAG pages and AX.25 chat through the TX guard |
| [docs/weak-signals.md](docs/weak-signals.md) | **Weak signals in heavy noise** (`sdrdsp weak`): matched filter, folding, carrier search, cyclostationary detection, spectral kurtosis, noise blanker, cross-receiver coherence and combining, coincidence between nodes |
| [docs/environment.md](docs/environment.md) | **Environment context** (`sdrdsp context`): earthquakes, lightning, storms, Kp, solar flux, flares, ionosondes, and honest correlation tests against what the radios hear |
| [docs/propagation.md](docs/propagation.md) | **Propagation** (`sdrdsp prop`): terrain from Copernicus/SRTM, line of sight, diffraction, reflections, troposcatter, ducting from the weather, HF model, and an advice-only TX-window planner for the ham bands |
| [docs/gps.md](docs/gps.md) | **GPS** (`sdrdsp gps`, dashboard panel): satellites on L1 with any Airspy, HackRF, bladeRF or RTL-SDR, each radio's clock error against GPS (parts per billion, no 10 MHz input), position fix with GNSS-SDR, snapshots whenever a radio is idle. A [station that moves](docs/gps.md#a-station-that-moves) (car, boat, camper) takes its place from gpsd all the time |
| [docs/ham-info.md](docs/ham-info.md) | **Ham info** (`sdrdsp spacewx`, dashboard panel): solar flux, sunspots, Kp, flares, protons, NOAA scales and alerts, 3-day forecast, band outlook and MUF, grey line, aurora odds, satellite passes with optional SatNOGS downlinks, nearby repeaters with shift and tone from HearHam, the ÖVSV (Austria) and local directories, a scan list for CHIRP, HF beacons sending now (`sdrdsp beacons`), APRS and WSPR matches, local noise readings, and checked references (IARU R1 band plans, Swiss rules, SWPC) |
| [docs/antenna-survey.md](docs/antenna-survey.md) | **Antenna survey**: coverage per antenna and direction from ADS-B, AIS and APRS positions, gaps, horizon, composite of all radios, before/after; one radio through [every source in turn](docs/antenna-survey.md#every-source-in-turn) with the result band by band; noise check on ticked bands (satellite downlinks too) and a GPS sky view |
| [docs/reception-3d.md](docs/reception-3d.md) | **3D reception map**: the space the antenna really covers over the terrain, how often aircraft are heard in it, what is missed and why, what more signal would bring, every place a signal came from in the kept history, direct against bent or reflected per point, the land up to 200 km around by how a signal gets here and which bands should be open, live traffic, antenna positioning advice, what another height or place would bring, the best places nearby, how many messages of aircraft and ships arrive, reception by the hour, a day played back, two antennas in one picture, weather balloons and fixed senders as tests, [every band](docs/reception-3d.md#every-band) with what it heard and missed, files for Google Earth, a 3D printer and Blender, before/after an antenna change and over time |
| [docs/rf-map.md](docs/rf-map.md) | **RF-pollution map** (`sdrdsp rfmap`): noisy and quiet places from OpenStreetMap, the transmitter registers of Switzerland, Austria, France, Italy, the UK, the USA and Canada (Australia: not tried on the real file yet), your own lists, OpenCelliD and WiFi counts, got from the panel; zoom, move and pick any spot; [automatic repeater overlays](docs/rf-map.md#find-nearby-repeaters-without-a-csv); measured points from a radio on a walk; quiet sites and TDOA node layouts |
| [docs/ideas.md](docs/ideas.md) | Techniques from other SDR projects: what was taken, what is still open |
| [docs/inventory.md](docs/inventory.md) | Inventory per item (serials, revisions, firmware, photos) and what is still to get |
| [docs/gpu.md](docs/gpu.md) | **GPU acceleration** (Vulkan, optional): many channels from one stream through one shared FFT, on an old GTX 750, Intel/AMD graphics or a Pi 4; automatic CPU fallback |
| [docs/acceleration.md](docs/acceleration.md) | **CPU and GPU acceleration**: SIMD level of this CPU (SSE2 to AVX-512, NEON), VOLK profiled per CPU at boot, optional CUDA, `sdrdsp cpu`; why not OpenCL, Windows ML, DirectML |
| [docs/nvidia.md](docs/nvidia.md) | **NVIDIA cards, Maxwell first** (GTX 745, GTX 750): the right driver branch (580 is the last) and its apt pin, NVK status per distribution, monitoring, limits, GTX 745 vs 750 speed |
| [docs/system-tuning.md](docs/system-tuning.md) | **System limits for SDR**: USB buffers, autosuspend, socket buffers, CPU governor, zram, service limits on by default; real-time priority, writeback and IRQ balancing on request (`sdrbox tune`) |
| [docs/benchmarks.md](docs/benchmarks.md) | `sdrbox perf`: DSP, decoders, streaming, API and storage on Debian vs Ubuntu, x86-64 vs ARM64; what each radio needs; tuning suggestions |
| [Station health](docs/station-health.md) and [resource limits](docs/station-limits.md) | Opt-in progress checks, bounded restart attempts and Linux cgroup budgets |
| [Shared capture](docs/shared-capture.md) and [edge IQ](docs/edge-iq.md) | Multiple receive channels on one radio or a fixed stream to a restricted SSH reader |
| [Dashboard backups](docs/security.md#dashboard-backups) | Request a private snapshot from the System page and check it on the host |
| [docs/radio-plan.md](docs/radio-plan.md) | **Who gets which radio** (dashboard Overview, `sdrbox plan`): what holds each radio now, what is planned, who wins and why, warnings ahead of time; book a radio for a while or for one program |
| [docs/maintenance.md](docs/maintenance.md) | **Unattended running**: `sdrbox clean` (disk space, file owners, hourly), alerts by ntfy, webhook or e-mail, what the box does when a file, the disk, the network or the clock fails, recovery of failed stations and radios plugged in late, rules that react to decodes (alert, start a station), schedules that retry and refresh orbital elements, the sdrbox and Raspberry Pi watchdogs |
| [docs/monitoring.md](docs/monitoring.md) | Lost samples and what they mean for each radio, USB errors, Prometheus `/metrics`, power-cycling a hung radio |
| [docs/security.md](docs/security.md) | Firewall for the web ports (Docker-proof), logins, pinned OpenWebRX+ image, backups |
| [SECURITY.md](SECURITY.md) | Supported security-fix policy and vulnerability reporting without publishing sensitive details |
| [docs/regions.md](docs/regions.md) | Receiving in your country: CH, FR, IT, DE, AT, ES, GB and US built in, a band plan for each ITU region, several countries at once; which country counts (`regions:`, the position or the licence); what may be received; visiting prefixes |
| [docs/countries.md](docs/countries.md) | **Rules by country** (`sdrdsp country`, dashboard panel): amateur bands, power, licence classes and visitors in 14 countries; transmitting abroad as F/HB9XYZ, in the USA with the call district; no transmitting while the GPS says another country; what changes across the next border; calling and emergency frequencies; add your own country |
| [docs/hardware.md](docs/hardware.md) | The radios, the rest of the inventory (antennas, GPSDO, test gear), coverage chart, TX bench, USB layout, makers' links |
| [docs/firmware.md](docs/firmware.md) | Firmware versions and recovery |
| [docs/openwebrx-devices.md](docs/openwebrx-devices.md) | OpenWebRX+ device profiles |
| [gnuradio/README.md](gnuradio/README.md) | Flowgraphs, `sdrdsp` commands, TX safety rails, tests |
| [image/README.md](image/README.md) | USB installer image (Debian 13 / Ubuntu 26.04) that sets the box up unattended; erases the disk |
| [docs/releasing.md](docs/releasing.md) | Cutting a tagged release; what it contains; [CHANGELOG.md](CHANGELOG.md) |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Working on the repository: checks, CI, pull requests, reporting hardware results |

![The five radios](docs/images/hardware/devices.svg)

## Transmit

TX only on bands your amateur licence covers, through a band filter, into a dummy
load first. The setup scripts never transmit. `python3 -m sdrdsp tx-test` and
the two TX flowgraphs do, and only inside the TX band allowlist (`sdrdsp tx-bands`), which can
narrow but never widen the built-in amateur allocations of the licence (Swiss HB9 unless you name
another), abroad only what the visited country allows too ([docs/countries.md](docs/countries.md)), with a Morse
ID, at the lowest gain, after `--dummy-load`; see
[gnuradio/README.md](gnuradio/README.md#transmit-tests-licensed-amateurs-only).
`tx-test` first asks sdrbox to pause the receive stations near the TX
frequency and resumes them afterwards (the TX guard,
[docs/rf-frontend.md](docs/rf-frontend.md#transmitting-in-the-same-box)).
The dashboard's TX page runs the same `tx-test` behind a token login, an arm
and confirm step and a STOP button ([docs/transmit.md](docs/transmit.md)).
`tx-test --preview`, or **Preview the signal** on that page, works out the
signal's spectrum and width first and sends nothing. The page can also repeat a
signal as a [beacon](docs/transmit.md#repeat-it-a-beacon), once the stations
file allows it.

## Status

The controller, packages, Windows version and images have broad automated
coverage against simulated radios, recordings and containers. Initial Debian
13 runs with an RTL-SDR, an Airspy R2, a HackRF One and a bladeRF x115 have
produced useful evidence and fixes; that does not yet qualify every operation
on those devices. On Windows 11 there is a first record with one RTL-SDR.
Transmitting, all-radio endurance, the other radios on Windows, and boots on a
real Pi or arm64 machine still need recorded results.

The current evidence and the exact meaning of each status are in
[Support and qualification levels](docs/support-levels.md). The
[Hardware bring-up milestone](https://github.com/fantuznet/sdr-revival/milestone/1)
tracks one issue per radio and the all-radio run. Follow
[the bring-up plan](docs/bringup.md) and attach a `sdrbox bench` table plus a
reviewed `sdrbox doctor` report; a code path existing is not by itself a
physical support claim.

## Licence

MIT, see [LICENSE](LICENSE).
