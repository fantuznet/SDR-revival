# Installing the SDR box, step by step

## Which procedure? (Debian 13 or Ubuntu 26.04 PC)

For an ordinary installation, run the complete installer from a reviewed
release tag. This installs the drivers, system integration, packages, default
components and OpenWebRX+ setup from one immutable repository revision.
Start from stock Debian 13 (trixie) or Ubuntu 26.04 with sudo; on Ubuntu enable
universe first with `sudo add-apt-repository universe`.

### Install a stable release

Check the [Releases page](https://github.com/fantuznet/SDR-revival/releases)
and replace `v0.30.0` below when a newer stable version is available. Read its
upgrade notes before switching an existing box.

```bash
git clone --branch v0.30.0 --depth 1 https://github.com/fantuznet/sdr-revival.git ~/sdr-box && cd ~/sdr-box
sudo ./scripts/01-install.sh --with-debs   # drivers, Docker, blacklist, udev, the three packages, default components
sudo reboot                                # applies the kernel blacklist and your new groups
cd ~/sdr-box
docker compose -f openwebrx/docker-compose.yml up -d
docker exec -it openwebrx openwebrx admin adduser operator  # choose your own username
./scripts/01-install.sh --check --with-debs   # every line OK, exit 0
```

### Update to the next stable release

```bash
cd ~/sdr-box
SDRBOX_RELEASE=v0.30.0          # replace with the reviewed newer release tag
git fetch --depth 1 origin tag "$SDRBOX_RELEASE"
git switch --detach "$SDRBOX_RELEASE"
sudo ./scripts/01-install.sh --with-debs   # rebuilds and installs the packages, re-applies openwebrx/docker-compose.yml
./scripts/01-install.sh --check --with-debs
```

Do not run the first `git pull` shown in older instructions from a detached
release checkout; fetching and selecting the tag makes the revision explicit.
The installer is safe to re-run, installs the checkout's build even over a
newer-sorting one, and recreates the
OpenWebRX+ container only when its compose file changed (settings and users
stay in `/var/lib/openwebrx`). The aircraft map is updated the same way where
it runs, and decoders built from source (readsb, AIS-catcher, acarsdec) are
built again when the release names a newer version
([platforms.md](platforms.md#decoders-built-from-source)). An update needs no
reboot unless apt installed a new kernel. `dpkg -l sdrbox` shows which commit is installed.

New releases of the three packages can also come with `sudo apt upgrade`, from the
[signed apt repository](apt-repository.md). The installer renews the containers and the
decoders built from source as well.

The other routes, and when they fit:

| Route | Use it when | What it leaves out |
| --- | --- | --- |
| Release-tag checkout plus `sudo ./scripts/01-install.sh --with-debs` (above) | a stable full PC install or update | nothing |
| `main` checkout plus the same command | testing unreleased development changes | nothing, but the revision is not a stable release |
| `./scripts/build-debs.sh --install` | Debian/Ubuntu already set up by the line above, and you only want new packages | Docker, backports, contrib, the components (decoders, ADS-B), the compose update |
| The [apt repository](apt-repository.md) | new releases with `apt upgrade`, on a PC or a Raspberry Pi | as for `build-debs.sh`, and builds between releases |
| The three `_all.deb` files of a [release](https://github.com/fantuznet/sdr-revival/releases) in an empty directory | no git checkout, a fixed release | as for `build-debs.sh`. [Check them](release-integrity.md#verify-a-download), then follow the release notes to install all three together |
| Live USB, Raspberry Pi images | see [image/README.md](../image/README.md), [raspberry-pi.md](raspberry-pi.md) | |
| `sudo ./scripts/01-install.sh` without `--with-debs` | the scripts only, no controller or dashboard | sdrbox, sdrdsp, the dashboard |

Mixing routes is fine as long as the last thing run was the full line: run
`sudo ./scripts/01-install.sh --with-debs` after any other route and it brings
the box to the selected checkout's state. Confirm that checkout with
`git describe --tags --always --dirty` before granting it root privileges.

The rest of this page is the long way: the scripts one at a time, each
ending with a check, plus the workstation layer, recording, ports and the
daily health check. To undo it all, see [Uninstall](#uninstall).

## What gets installed

| Package | What it installs |
| --- | --- |
| `sdr-box` | Metapackage: drivers and SoapySDR modules from `config/packages/base.list`, GNU Radio, the kernel blacklist, `sdr-healthcheck.timer`; recommends the decoders and bladeRF firmware |
| `sdrbox` | Controller and dashboard (`/usr/bin/sdrbox`, distro `python3-fastapi`/`uvicorn`, no venv), `sdrbox.service` as user `sdr` (group plugdev), first-boot setup, `/etc/sdrbox/stations.yaml`, udev access, `sdr-record`, `sdr-check` |
| `sdrdsp` | GNU Radio command-line tools (`sdrdsp rx`, `record`, `multi`, `tx-test`) and the flowgraphs in `/usr/share/sdrdsp/flowgraphs` |

The installer keeps earlier builds in `dist/` and passes only the current
build to APT. For a manual install, select the three matching package
filenames explicitly. Check the installed versions with
`dpkg-query -W sdr-box sdrbox sdrdsp`.

### The first start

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
[gpu.md](gpu.md)). The build is plain
`dpkg-deb` (no debhelper), reproducible from a commit, and CI installs them in
clean Debian and Ubuntu containers on every pull request.

### Debian and Ubuntu side by side

Two first-class Linux package targets are kept in step and tested in clean CI
containers. That proves package installation and simulated execution, not
every physical radio, kernel and USB-controller combination; see
[qualification levels](support-levels.md).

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

## Development checkout and step-by-step setup

This longer route follows `main` and is useful for development or diagnosing
one stage. For a stable installation, use the tagged procedure above. Plug
devices in one at a time; each step ends with a check.

```bash
git clone https://github.com/fantuznet/sdr-revival.git ~/sdr-box && cd ~/sdr-box
./scripts/00-host-report.sh           # CPU class, memory, USB 2/3 controllers, disks
sudo ./scripts/01-install.sh          # packages, blacklists, udev, Docker, health timer,
                                      # then the default components (docs/platforms.md)
sudo reboot
sdrbox extras                         # what the box has, and what it could add

./scripts/02-check-devices.sh rtlsdr   # both RTL sticks; warns on duplicate serials
./scripts/02-check-devices.sh airspy
sdrbox firmware status               # firmware versions; updates: docs/firmware.md
./scripts/02-check-devices.sh hackrf   # PortaPack in HackRF mode
./scripts/02-check-devices.sh bladerf  # x115, FPGA image loaded from the PC

./scripts/02-check-devices.sh all --together   # all streams at once: USB load test
./scripts/05-smoke-test.sh             # receive-only smoke test of all five radios, JSON report

sudo ./scripts/04-workstation.sh      # build tools, decoders, Python, data folders, logging, USB tuning

sudo ./scripts/12-openwebrx.sh        # OpenWebRX+: Docker if needed, then openwebrx/docker-compose.yml up -d
docker exec -it openwebrx openwebrx admin adduser operator  # choose your own username
# then http://<box-ip>:8073 and docs/openwebrx-devices.md
```

### Checking a bladeRF

Connect one bladeRF and run
`./scripts/05-smoke-test.sh --devices bladerf --no-capture` to identify the
board and USB bus. Both the smoke test and daily health check recognize
Classic x40 and x115 boards, including older FX3 firmware, and the 2.0 micro.
The receive test defaults to 433.92 MHz. Both checks leave the expansion
and reference clock alone and skip streaming on a Classic unless J62 is
disabled. See [bladeRF setup](bladerf.md) to opt in to an XB-200.

### Before and after: dry run and check

```bash
./scripts/01-install.sh --dry-run      # what an install would add; changes nothing, no sudo
sudo ./scripts/01-install.sh
./scripts/01-install.sh --check        # exit 1 and a list if anything is missing
```

`--check` takes the same options as the install (`--no-docker`, `--no-gui`,
`--with-debs`), so it compares against what you asked for.

### Updating a development checkout

The installer stages just the packages built by the current run and checks
their installed versions with dpkg. Earlier files in `dist/` can stay in
place. If an older installer reported several versions of each package,
run `dpkg-query -W sdr-box sdrbox sdrdsp` on the workstation and rerun
the installer from the desired tag to bring the versions into agreement.

On `main`, `git pull`, then run `sudo ./scripts/01-install.sh --with-debs` again
([above](#which-procedure-debian-13-or-ubuntu-2604-pc)). The
packages are built from the checkout and versioned by commit time between
releases (`0.10.0+git20261217.134512.ge1b094d`), so `dpkg -l sdrbox` shows
which commit is installed. The checkout always wins: if what is installed
sorts higher (a build from another branch, or the older `+gitN` numbering),
the install says so and replaces it anyway. When an OpenWebRX+ container
made from `openwebrx/docker-compose.yml` exists, the install compares it with
the compose file: the service definition (image reference, ports, USB access,
volumes; Compose's config hash) and the image the reference resolves to. Only
when one of them differs does it run `docker compose up -d`, which recreates
the container and cuts listeners off for about 10 s; the output names what
changed. An unchanged container is left as it is ("OpenWebRX+ unchanged"),
running or stopped. Settings in `/var/lib/openwebrx` are not part of this
check: sdrbox updates OpenWebRX+ itself when it changes the device list
there ([OpenWebRX+ device setup](openwebrx-devices.md)). The installer
can create a local OpenWebRX+ user `sdrbox` for live device removal. It
preserves existing accounts and password files. See
[fewer restarts](openwebrx-devices.md#fewer-restarts) for setup and opt-out.

Package upgrades keep an edited `/etc/sdrbox/stations.yaml` without a
prompt: the installers pass dpkg `--force-confdef --force-confold`, so the
admin's copy of a changed configuration file wins. Copies that an earlier
install without `--with-debs` (or `04-workstation.sh`) put in `/etc` and
`/usr/local` (the blacklist, the udev rule, the health-check, firewall and
backup units, `sdr-record`, `sdr-check`) would hide the packaged ones and
their updates: `--with-debs` removes each copy that matches the packaged
file and enables its unit again from `/usr/lib`. A copy that differs is kept
and the install warns about it. Once the packages are installed, the scripts
no longer write those copies.

Run `sudo sdrbox doctor` and check **Local installer overrides** after
upgrading a machine that used the standalone scripts. The report lists
the local path alongside its packaged counterpart without reading their
contents. Compare the files locally before deciding which edits to keep.
The workstation installer now installs the helpers it needs alongside
`/usr/lib/sdr-box/scripts/lib.sh`. The `sdr-build` shortcut still works
without a second copy of the scripts tree in `/opt`.

On a PC the install turns off the distribution's `soapyremote-server`
(SoapySDRServer as root on every interface, which would lend the radios to
anyone on the LAN). Do not re-enable that unguarded unit. Raspberry Pi edge
nodes use `sdr-soapyremote.service`, a firewall-coupled unit that is disabled
until an exact management/VPN peer is configured. To use the same guarded
service deliberately on a PC checkout:

```bash
sudo install -m 0644 systemd/sdr-soapyremote.service /etc/systemd/system/
sudoedit /etc/sdr-box.conf  # set SDR_SOAPYREMOTE_NETS="10.8.0.2/32"
sudo systemctl daemon-reload
sudo systemctl enable --now sdr-box-firewall sdr-soapyremote
```

SoapyRemote has no authentication and bypasses sdrbox's TX guard; read
[security.md](security.md#soapyremote-exact-peers-only) before enabling it.

### Docker and Compose

OpenWebRX+ and the aircraft map run with `docker compose` (Compose v2). The
install takes both from the distribution's main archive, never from
backports:

| | Ubuntu 26.04 | Debian 13 |
| --- | --- | --- |
| Engine | docker.io | docker.io |
| Compose v2 | docker-compose-v2 | docker-compose (2.x, installs the `docker compose` plugin) |

An engine that is already there (Docker's own `docker-ce`) is kept, and if
Docker's apt repository is configured its `docker-compose-plugin` is used.
To use Docker's packages instead of the distribution's, add their
repository first ([Debian](https://docs.docker.com/engine/install/debian/),
[Ubuntu](https://docs.docker.com/engine/install/ubuntu/)), then run
`01-install.sh`. When no Compose v2 package is found the install warns and
goes on; `--check` lists it. Skip all of it with `--no-docker`.

On Debian the install also adds `<codename>-backports` for a newer SDR++.
If that suite cannot be fetched (a mirror without it, or Debian testing),
the install drops the source, says so, and continues.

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
`python3 -m sdrdsp reduce` cuts one channel out of it into a smaller recording
([satellite-pictures.md](satellite-pictures.md#by-hand)).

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

The decoder installers and `sdr-build` print the project and attempt number
for each Git clone or fetch. By default Git stops an HTTP transfer that stays
below 1,000 bytes per second for 60 seconds. Each attempt has a five-minute
limit, with up to two retries. If the download still fails, check your
connection and run the same command again. An update of a tracking branch
uses a fast-forward merge of the fetched revision. A detached checkout
stays at its current revision unless you specify another one.

## Ports

Run `lsusb -t` after plugging in. bladeRF goes on a rear USB 3 port; HackRF and
Airspy each on their own rear port; the RTL sticks can share. If
`--together` fails on HackRF or Airspy, add a PCIe USB 3 card for a second
controller.

`04-workstation.sh` also enables the web-port firewall
(`sdr-box-firewall.service`) and the weekly backup (`sdrbox-backup.timer`);
see [security.md](security.md).

## Health check

`sdr-healthcheck.timer` runs `02-check-devices.sh all --quick` daily at 04:30,
stopping OpenWebRX+ for about two minutes. Results go to
`/var/log/sdr-box/health.log`, one tab-separated line per check. A radio
that a station, OpenWebRX+ or SDR++ holds is not opened: it gets a WARN
("in use by another program") instead of a FAIL. With several RTL sticks,
the free ones are still tested. Each radio tool is stopped after 60 seconds
(`SDRBOX_TOOL_TIMEOUT`), a stream test after twice its length plus a minute,
and the whole check after 20 minutes, so a hung radio cannot stall it. Its SoapySDR
view asks only the drivers of the radios it tested
(`SoapySDRUtil --find=driver=<name>`), not the audio and network modules.

```bash
systemctl list-timers sdr-healthcheck.timer
column -t -s $'\t' /var/log/sdr-box/health.log | tail -n 20
```

## Uninstall

```bash
./scripts/uninstall.sh --dry-run             # list what would go
sudo ./scripts/uninstall.sh                  # files the scripts installed by hand
sudo ./scripts/uninstall.sh --packages       # ...and purge sdr-box, sdrbox, sdrdsp
```

It removes the blacklist, udev rule, health timer, backports source, logging
and tmpfiles settings, the `sdr-*` shortcuts and `/opt/sdr-box/{scripts,venv}`.
With `--packages` it backs up `/etc/sdrbox` to `/root/` first, then purges
the three packages. It never touches recordings (`/srv/sdr`), logs,
`/etc/sdr-box.conf`, device firmware, or the distribution's SDR drivers and
tools (remove those with apt). Reboot afterwards to get the kernel's DVB
drivers back.
