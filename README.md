# SDR box

**Put every radio you own to work.** Plug in your RTL-SDR, Airspy, HackRF and
bladeRF receivers. SDR box gives each one a job, such as aircraft, weather satellites,
sensors, digital networks or ham bands, keeps it running, and shows on one
dashboard what they hear and how far your antenna really reaches.

<p align="center">
  <a href="https://fantuznet.github.io/SDR-revival/dashboard/spectrum.html?capture=coverage-0"><picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="docs/img/coverage-turning.png">
    <img src="docs/img/coverage-turning.webp" width="830" alt="The space around a real antenna, turning: dots where aircraft were heard, and the covered space as a blue body, red where it reaches much less far">
  </picture></a>
  <br>
  <sub><b>Real reception.</b> Where one antenna heard aircraft in three days. Red: something near the antenna is in the way.
  <a href="https://fantuznet.github.io/SDR-revival/dashboard/spectrum.html?capture=coverage-0">Turn it yourself</a></sub>
</p>

<p align="center">
  <a href="https://fantuznet.github.io/SDR-revival/dashboard/"><img src="https://img.shields.io/badge/Try_it-in_your_browser-2457C5?style=for-the-badge" alt="Try it in your browser"></a>
  <a href="#get-it"><img src="https://img.shields.io/badge/Download-Linux_%C2%B7_Pi_%C2%B7_Windows-16794b?style=for-the-badge" alt="Download for Linux, Raspberry Pi or Windows"></a>
  <a href="docs/README.md"><img src="https://img.shields.io/badge/Read-the_guides-3F4551?style=for-the-badge" alt="Read the guides"></a>
</p>

<p align="center">
  <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" height="20"></a>
  <a href="https://github.com/fantuznet/sdr-revival/releases/latest"><img src="https://img.shields.io/github/v/release/fantuznet/sdr-revival?sort=semver&amp;logo=github" alt="Latest release" height="20"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/fantuznet/sdr-revival" alt="License: MIT" height="20"></a>
</p>

- **Works on its own.** What your radios hear stays on your box. No account, no cloud, and one switch for [what it asks online](docs/privacy.md).
- **Several radios at once.** Each one has its job, a schedule and a watchdog, and lends itself to you when you want to tune by hand.
- **Built on programs you know.** [OpenWebRX+](https://github.com/luarvique/openwebrx), [readsb](https://github.com/wiedehopf/readsb), [rtl_433](https://github.com/merbanan/rtl_433), [Dire Wolf](https://github.com/wb2osz/direwolf), [SatDump](https://github.com/SatDump/SatDump) and GNU Radio, with decoders of its own beside them.
- **Receives only**, until you, as a licensed amateur, allow it to transmit.

## What you can do with it

| [Watch the spectrum](docs/dashboard.md#live-spectrum) | [See everything on one map](docs/traffic-map.md) | [Read the sensors around you](docs/dashboard.md) |
| --- | --- | --- |
| [![Live spectrum and waterfall](https://fantuznet.github.io/SDR-revival/img/cards/spectrum.jpg)](https://fantuznet.github.io/SDR-revival/dashboard/spectrum.html#p-live-spectrum) | [![Map with aircraft, ships, balloons and the measured coverage](https://fantuznet.github.io/SDR-revival/img/cards/traffic.jpg)](https://fantuznet.github.io/SDR-revival/dashboard/map.html) | [![Cards of weather sensors with their history](https://fantuznet.github.io/SDR-revival/img/cards/sensors.jpg)](https://fantuznet.github.io/SDR-revival/dashboard/decode.html#p-sensors) |
| [**Compare two antennas**](docs/antenna-survey.md) | [**Locate a transmitter**](docs/tdoa.md) | [**Know which ham band is open**](docs/ham-info.md) |
| [![Reach of two antennas by direction](https://fantuznet.github.io/SDR-revival/img/cards/survey.jpg)](https://fantuznet.github.io/SDR-revival/dashboard/spectrum.html#p-antenna-survey) | [![Four receivers, crossing hyperbolas and the computed position](https://fantuznet.github.io/SDR-revival/img/cards/tdoa.jpg)](https://fantuznet.github.io/SDR-revival/tdoa.html) | [![For each hour of the next day, which short-wave bands are open](https://fantuznet.github.io/SDR-revival/img/cards/ham.jpg)](https://fantuznet.github.io/SDR-revival/dashboard/ham.html) |

These six pictures come from the [browser demo](https://fantuznet.github.io/SDR-revival/),
which plays back the real dashboard on **simulated** radios: click one to use it.
There are also [digital radio networks](docs/network-watch.md),
[weather satellites](docs/satellite-pictures.md),
[amateur satellites](docs/amateur-satellites.md), a [GPS receiver](docs/gps.md),
[several boxes on one page](docs/fleet.md),
[logins and roles for people who share a box](docs/accounts.md),
[your sensors in Home Assistant](docs/home-assistant.md), a [weekly report](docs/station-report.md), a [touch screen](docs/kiosk.md),
a [wall screen](docs/kiosk.md#wall-view), [which channels are busy at which hours](docs/band-occupancy.md),
[two antennas compared](docs/side-by-side.md) and
[dozens of experiments](docs/inventions.md), from the winds aloft to the speed of light in a cable.

<p align="center">
  <a href="docs/helix-holder/README.md"><img src="docs/img/helix-holder.png" width="520" alt="A printed mast that holds a coil of copper wire over a metal plate, from the front and from behind, on a wooden stick"></a>
  <br>
  <sub><b>An antenna to print and build:</b> it should hear weather satellites at 1.7 GHz from your hand, without a dish.
  <a href="docs/helix-holder/README.md">Print files</a> · <a href="docs/helix-antenna.md">other ways to build it</a>. A drawing so far: nobody has built it yet.</sub>
</p>

## Measured on real radios

![Satellite picture from Spain over Sardinia and Italy to the Balkans, with clouds over the sea and the mountains](docs/img/meteor-mediterranean.jpg)

<sub>Part of a picture from the weather satellite Meteor-M2-4, received with an Airspy R2 in December 2026. SatDump decoded it and added the colours and borders. [How it works](docs/satellite-pictures.md)</sub>

<table>
  <tr>
    <td width="50%" valign="top"><p align="center"><a href="https://fantuznet.github.io/SDR-revival/measured.html#coverage"><b>Where an antenna hears aircraft</b></a></p><img src="https://fantuznet.github.io/SDR-revival/img/cards/realmap.jpg" width="100%" alt="Squares where a real RTL-SDR heard aircraft, around an antenna drawn away from its real place"></td>
    <td width="50%" valign="top"><p align="center"><a href="docs/windows.md#aircraft"><b>The box’s own aircraft decoder</b></a></p><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/real-decoder-dark.svg"><img src="docs/img/real-decoder.svg" width="100%" alt="Aircraft messages read from three recordings of a minute: SDR box’s own decoder 12,534, 7,749 and 6,143; dump1090x 6,291, 5,069 and 3,742"></picture></td>
  </tr>
  <tr>
    <td width="50%" valign="top"><p align="center"><a href="docs/adsb.md#with-a-bladerf"><b>One calibration, twenty times the messages</b></a></p><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/real-offset-dark.svg"><img src="docs/img/real-offset.svg" width="100%" alt="Aircraft messages in 9 seconds on a bladeRF x115 at three gain settings: 554, 790 and 547 with its offset measured away, 22, 40 and 22 with it left in"></picture></td>
    <td width="50%" valign="top"><p align="center"><a href="docs/clock-reference.md#is-the-10-mhz-right-measure-it-against-dab"><b>Clocks that agree with GPS</b></a></p><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/real-clocks-dark.svg"><img src="docs/img/real-clocks.svg" width="100%" alt="Clock error against DAB+: Airspy R2 and HackRF One on a GPS clock within 0.002 ppm, a bladeRF x115 on its own crystal 0.252 ppm low"></picture></td>
  </tr>
</table>

Each one is a single series on one box, and the links lead to its record. The antenna is drawn away
from its real place. In the decoder comparison a third of the box's messages had a
repaired bit, and it needs far more computing than dump1090x.
[All measurements](https://fantuznet.github.io/SDR-revival/measured.html) ·
[How far each decoder is proven](https://fantuznet.github.io/SDR-revival/decoders.html)

> [!IMPORTANT]
> The software, packages and images are extensively tested in CI with
> simulated radios and recordings. Work on real radios has begun, and what
> was seen there applies to that radio, computer and driver, not to every
> combination. [Support levels](docs/support-levels.md) says what is proven, and the
> [hardware milestone](https://github.com/fantuznet/SDR-revival/milestone/1) what is still open.

## Get it

| I want to | Choose |
| --- | --- |
| Look around without installing or owning a radio | [Browser demo](https://fantuznet.github.io/SDR-revival/) |
| Try it from a USB stick | [Debian or Ubuntu live image](image/README.md#live-usb-image), ending in `amd64.iso` for Intel and AMD PCs or `arm64.iso` for ARM UEFI machines |
| Set up a Raspberry Pi 3 or 4 | [SD card image](docs/raspberry-pi.md) with `-pi-` in the name, ending in `.img.xz`. Tested on an emulated Pi so far, so [tell us](#take-part) how yours did |
| Add it to a Linux PC | [The installer](#install-it-on-a-linux-pc), the [apt repository](docs/apt-repository.md) or the [`_all.deb` packages](docs/install.md) for Debian 13 and Ubuntu 26.04 |
| Try it on Windows 10 or 11 | [Setup program](docs/windows.md) `sdrbox-windows-x64-<version>-setup.exe`, or the `.zip` to run without installing |

All files are under **Assets** of the [latest release](https://github.com/fantuznet/SDR-revival/releases/latest).
Compare an image with its `.sha256` file and packages with `SHA256SUMS`: this finds a damaged download,
but it is not a signature. [More ways to check](#security-and-release-integrity). **Writing an image erases the selected drive.**

The live image needs no password and no installation: write it to a stick, start the PC from it, plug in the
radios and open the dashboard. You can keep changes on the stick or on a
[data disk](docs/storage-and-profiles.md), and install to a disk from the boot menu once you like it.

### Install it on a Linux PC

On Debian 13 or Ubuntu 26.04, from a release tag. Take the newest one from the
[releases](https://github.com/fantuznet/SDR-revival/releases) in place of `v0.31.0`. On Ubuntu,
first run `sudo add-apt-repository universe`.

```bash
git clone --branch v0.31.0 --depth 1 https://github.com/fantuznet/sdr-revival.git ~/sdr-box && cd ~/sdr-box
sudo ./scripts/01-install.sh --with-debs   # drivers, Docker, blacklist, the three packages, decoders
sudo reboot                                # applies the kernel blacklist and your new groups
cd ~/sdr-box
docker compose -f openwebrx/docker-compose.yml up -d
docker exec -it openwebrx openwebrx admin adduser operator  # choose your own username
```

Then open `https://<box>:8080` for the dashboard and `http://<box>:8073` for OpenWebRX+. The
dashboard makes its own certificate, so [check its fingerprint](docs/dashboard.md#https-and-certificates)
before you trust it. It finds the radios by itself; `sudo sdrbox setup` asks you what each one should do.
If something is off, run `sudo sdrbox doctor` and see [Troubleshooting](docs/troubleshooting.md).

New releases can come with [`apt upgrade`](docs/apt-repository.md), from a signed repository.
[Installation](docs/install.md) has the other updates, the other ways to install, what each package contains and how
to remove it all. [Your first evening with the box](docs/first-evening.md) says what to do next.

### Try it with simulated radios

On any computer with Python 3.11 or newer:

```bash
git clone https://github.com/fantuznet/sdr-revival && cd sdr-revival
python3 -m venv .venv && . .venv/bin/activate
pip install -e './sdrbox[web,sat]' numpy
sdrbox --config sdrbox/examples/stations.yaml --simulate demo serve   # open http://localhost:8080
```

## Security and release integrity

| You want to | Go to |
| --- | --- |
| Report a security hole, in private | [Security policy](SECURITY.md) |
| Check that a download is whole and was built here | [Verify a download](docs/release-integrity.md#verify-a-download) |
| Know what is signed on each platform | [Each kind of file](docs/release-integrity.md#each-kind-of-file). The Windows programs are **not signed yet** |
| See which checks run, and their results | [Checks that run](docs/release-integrity.md#checks-that-run): [CI](https://github.com/fantuznet/SDR-revival/actions/workflows/ci.yml), [CodeQL and dependency review](https://github.com/fantuznet/SDR-revival/actions/workflows/security.yml), [releases](https://github.com/fantuznet/SDR-revival/actions/workflows/release.yml) |
| Run the box safely at home | [Security and backups](docs/security.md) |

Each release is locked once it is public, and GitHub records which workflow built its files. That
shows where a file comes from, not that it has no faults.

## Radios

| Radio | On the reference box |
| --- | --- |
| RTL-SDR (Blog V3, NooElec NESDR) | Aircraft on 1090 MHz day and night; airband, marine radio, sensors |
| Airspy R2, with a SpyVerter for short wave | 2 m and 70 cm, weather satellites, or short wave |
| [bladeRF x115](docs/bladerf.md), with an XB-200 | 6 m, 2 m and 1.25 m, digital networks, transmit bench |
| HackRF One, also with a PortaPack | Exploring by hand, GNU Radio, transmit |

[Airspy HF+](docs/airspy-hf.md), [SDRplay RSP](docs/sdrplay.md), RTL-SDR Blog V4 and HackRF Pro are supported in software
and have not been tried on a real one. Short wave through the SpyVerter and
transmitting have no result from the reference box yet. [More radio models](docs/more-radios.md) says which others work and which one to buy.
The PC of the reference box is an old Intel i5. A Raspberry Pi 4 can carry [part of the work](docs/raspberry-pi.md).

## How it fits together

![Architecture: radios on USB, sdrbox gives each one a job, one dashboard controls them](docs/img/architecture.svg)

`sdrbox` assigns the radios to receivers and decoders, supervises them and serves the dashboard.
`sdrdsp` is the optional layer for signal processing and experiments, on the command line and as
[GNU Radio flowgraphs](gnuradio/README.md). It also works on recordings, so you can try it without a radio:

```bash
python3 -m sdrdsp testsignal /tmp/test                          # makes a recording
python3 -m sdrdsp rx file:/tmp/test.sigmf-meta 145.25M nbfm     # listens to it
```

More in [Architecture](docs/architecture.md).

## When something else fits better

| You want | Look at |
| --- | --- |
| Several radios with different jobs, day and night, and to know how well your antennas hear | **SDR box** |
| To tune by hand and listen in the browser, alone or with others | [OpenWebRX+](https://github.com/luarvique/openwebrx). SDR box sets it up and shares the radios with it |
| One radio and a fast waterfall on the desktop | [SDR++](https://github.com/AlexandreRouma/SDRPlusPlus), [Gqrx](https://github.com/gqrx-sdr/gqrx) or [SDRangel](https://github.com/f4exb/sdrangel) |
| Pictures and data from many kinds of satellites | [SatDump](https://github.com/SatDump/SatDump). SDR box runs it after a pass of a Meteor, MetOp or other weather satellite that it recorded |
| WiFi and Bluetooth beside the radio signals | [Intercept](https://github.com/smittix/intercept) |

## Take part

SDR box was built by one person and is looking for more: people who run it, report what
their radio did, or change it. You don't have to write code.

| You want to | Go to |
| --- | --- |
| Ask a question, or show your station | [Discussions](https://github.com/fantuznet/SDR-revival/discussions) |
| Say what your radio or computer did, good or bad | [Hardware report](https://github.com/fantuznet/SDR-revival/issues/new?template=hardware-report.yml): the most useful thing you can send |
| Try something that waits for a radio the maintainer doesn't have | [Help wanted](https://github.com/fantuznet/SDR-revival/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22help%20wanted%22) |
| Find a first task | [Good first issues](https://github.com/fantuznet/SDR-revival/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22), then [Contributing](CONTRIBUTING.md#your-first-contribution). The whole box runs with simulated radios |
| Report a fault or ask for a feature | [New issue](https://github.com/fantuznet/SDR-revival/issues/new/choose) |
| Report a security hole | [In private](SECURITY.md) |

## Documentation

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

**[All guides, one line each](docs/README.md)**

## Transmit

Only for licensed amateurs, and off until you allow it. SDR box sends with a HackRF or bladeRF inside
the amateur bands of [your licence and the country you are in](docs/countries.md), with a Morse ID, at the
lowest gain, and into a dummy load first. It pauses the receivers near that frequency, and the dashboard asks for a login,
an arm and confirm step and shows a STOP button. **Preview the signal** works out its spectrum and
sends nothing. Nothing in the installation transmits. Use a band filter, and read
[Transmit](docs/transmit.md) and the [safety rules](gnuradio/README.md#transmit-tests-licensed-amateurs-only) first.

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

<!-- project-badges:start -->
| What | State |
| --- | --- |
| **Checks** | <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/nightly.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/nightly.yml/badge.svg" alt="Nightly tests" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/live-image.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/live-image.yml/badge.svg" alt="Live USB image" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/pi-image.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/pi-image.yml/badge.svg" alt="Raspberry Pi image" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/perf.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/perf.yml/badge.svg" alt="Benchmarks" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/links.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/links.yml/badge.svg" alt="External links" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/firmware-pins.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/firmware-pins.yml/badge.svg" alt="Firmware pins" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/actions/workflows/pages.yml"><img src="https://github.com/fantuznet/sdr-revival/actions/workflows/pages.yml/badge.svg" alt="Demo website" height="20"></a> |
| **Release** | <a href="https://github.com/fantuznet/sdr-revival/releases/latest"><img src="https://img.shields.io/github/v/release/fantuznet/sdr-revival?sort=semver&amp;logo=github" alt="Latest release" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/releases"><img src="https://img.shields.io/github/downloads/fantuznet/sdr-revival/total?logo=github&amp;label=downloads" alt="Downloads" height="20"></a> <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/changelog-Keep_a_Changelog-E05735?logo=keepachangelog&amp;logoColor=white" alt="Keep a Changelog" height="20"></a> <a href="https://semver.org/"><img src="https://img.shields.io/badge/versioning-SemVer-3F4551?logo=semver&amp;logoColor=white" alt="SemVer" height="20"></a> <a href="LICENSE"><img src="https://img.shields.io/github/license/fantuznet/sdr-revival" alt="License: MIT" height="20"></a> |
| **Runs on** | <a href="docs/install.md"><img src="https://img.shields.io/badge/Debian-13_trixie-A81D33?logo=debian&amp;logoColor=white" alt="Debian 13" height="20"></a> <a href="docs/install.md"><img src="https://img.shields.io/badge/Ubuntu-26.04_LTS-E95420?logo=ubuntu&amp;logoColor=white" alt="Ubuntu 26.04" height="20"></a> <a href="docs/raspberry-pi.md"><img src="https://img.shields.io/badge/Raspberry_Pi_OS-trixie-A22846?logo=raspberrypi&amp;logoColor=white" alt="Raspberry Pi OS" height="20"></a> <a href="docs/windows.md"><img src="https://img.shields.io/badge/Windows-setup_program_%7C_zip-0078D4" alt="Windows setup program and zip" height="20"></a> <a href="image/README.md#live-usb-image"><img src="https://img.shields.io/badge/amd64-PC_%C2%B7_live_USB-0A7BBB" alt="amd64" height="20"></a> <a href="docs/raspberry-pi.md"><img src="https://img.shields.io/badge/arm64-Pi_3%2F4_%C2%B7_UEFI-0A7BBB" alt="arm64" height="20"></a> |
| **Radios** | <a href="docs/support-levels.md"><img src="https://img.shields.io/badge/RTL--SDR-implemented%20%C2%B7%20bring--up%20in%20progress-0A7BBB" alt="RTL-SDR implemented; physical bring-up in progress" height="20"></a> <a href="docs/support-levels.md"><img src="https://img.shields.io/badge/Airspy_R2-implemented%20%C2%B7%20bring--up%20in%20progress-0A7BBB" alt="Airspy R2 implemented; physical bring-up in progress" height="20"></a> <a href="docs/support-levels.md"><img src="https://img.shields.io/badge/HackRF_One-implemented%20%C2%B7%20bring--up%20in%20progress-0A7BBB" alt="HackRF One implemented; physical bring-up in progress" height="20"></a> <a href="docs/support-levels.md"><img src="https://img.shields.io/badge/bladeRF_x115-implemented%20%C2%B7%20bring--up%20in%20progress-0A7BBB" alt="bladeRF x115 implemented; physical bring-up in progress" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/milestone/1"><img src="https://img.shields.io/github/milestones/progress-percent/fantuznet/sdr-revival/1?label=hardware%20bring-up" alt="Hardware bring-up milestone" height="20"></a> |
| **Built with** | <a href="sdrbox/pyproject.toml"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.11+" height="20"></a> <a href="docs/diagrams.md"><img src="https://img.shields.io/badge/GNU_Radio-3.10-6C2DC7" alt="GNU Radio 3.10" height="20"></a> <a href="openwebrx/docker-compose.yml"><img src="https://img.shields.io/badge/OpenWebRX%2B-1.2.134_pinned-1F6FEB?logo=docker&amp;logoColor=white" alt="OpenWebRX+ 1.2.134 pinned" height="20"></a> <a href="docs/gpu.md"><img src="https://img.shields.io/badge/GPU-Vulkan_(optional)-AC162C?logo=vulkan&amp;logoColor=white" alt="Vulkan optional" height="20"></a> |
| **Code** | <a href=".github/workflows/ci.yml"><img src="https://img.shields.io/badge/coverage-%E2%89%A585%25_gate-2E7D32" alt="Coverage gate 85%" height="20"></a> <a href="ruff.toml"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json" alt="Ruff" height="20"></a> <a href=".github/workflows/ci.yml"><img src="https://img.shields.io/badge/shell-ShellCheck-4EAA25?logo=gnubash&amp;logoColor=white" alt="ShellCheck" height="20"></a> <a href=".github/dependabot.yml"><img src="https://img.shields.io/badge/Dependabot-weekly-025E8C?logo=dependabot&amp;logoColor=white" alt="Dependabot" height="20"></a> |
| **Activity** | <a href="https://fantuznet.github.io/SDR-revival/"><img src="https://img.shields.io/badge/demo-live_dashboard-0A7BBB?logo=githubpages&amp;logoColor=white" alt="Live demo" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/commits/main"><img src="https://img.shields.io/github/last-commit/fantuznet/sdr-revival/main" alt="Last commit" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/graphs/commit-activity"><img src="https://img.shields.io/github/commit-activity/m/fantuznet/sdr-revival" alt="Commit activity" height="20"></a> <a href="https://github.com/fantuznet/sdr-revival/issues"><img src="https://img.shields.io/github/issues/fantuznet/sdr-revival" alt="Open issues" height="20"></a> |
<!-- project-badges:end -->

## Licence

MIT, see [LICENSE](LICENSE).
