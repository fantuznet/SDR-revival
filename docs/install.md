# Installing the SDR box, step by step

The [README](../README.md) has the one-command package install. This page is
the long way: the scripts one at a time, each ending with a check, plus the
workstation layer, recording, ports and the daily health check. To undo it
all, see [Uninstall](#uninstall).

## Setup, in order

Plug devices in one at a time; each step ends with a check.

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
./scripts/02-check-devices.sh bladerf  # x115, FPGA autoloaded from the package

./scripts/02-check-devices.sh all --together   # all streams at once: USB load test
./scripts/05-smoke-test.sh             # receive-only smoke test of all five radios, JSON report

sudo ./scripts/04-workstation.sh      # build tools, decoders, Python, data folders, logging, USB tuning

cd openwebrx && docker compose up -d
docker exec -it openwebrx openwebrx admin adduser <name>
# then http://<box-ip>:8073 and docs/openwebrx-devices.md
```

### Before and after: dry run and check

```bash
./scripts/01-install.sh --dry-run      # what an install would add; changes nothing, no sudo
sudo ./scripts/01-install.sh
./scripts/01-install.sh --check        # exit 1 and a list if anything is missing
```

`--check` takes the same options as the install (`--no-docker`, `--no-gui`,
`--with-debs`), so it compares against what you asked for.

### Updating from the checkout

`git pull`, then run `sudo ./scripts/01-install.sh --with-debs` again. The
packages are built from the checkout and versioned by commit time between
releases (`0.10.0+git20261217.134512.ge1b094d`), so `dpkg -l sdrbox` shows
which commit is installed. The checkout always wins: if what is installed
sorts higher (a build from another branch, or the older `+gitN` numbering),
the install says so and replaces it anyway.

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

`04-workstation.sh` also enables the web-port firewall
(`sdr-box-firewall.service`) and the weekly backup (`sdrbox-backup.timer`);
see [security.md](security.md).

## Health check

`sdr-healthcheck.timer` runs `02-check-devices.sh all --quick` daily at 04:30,
stopping OpenWebRX+ for about two minutes. Results go to
`/var/log/sdr-box/health.log`, one tab-separated line per check.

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
