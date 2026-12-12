# SDR box

One Intel i5 PC on Ubuntu 26.04 LTS running five receivers at once, with one
web UI (OpenWebRX+) and tools for exploring, satellites and ham-band transmit.

Plan and background: see the project plan doc ("SDR Box plan: multi-SDR Linux setup").

## Hardware

| Device | Role |
| --- | --- |
| RTL-SDR Blog V3 | OpenWebRX+: ADS-B 1090 MHz, 24 hours |
| NooElec NESDR | OpenWebRX+: airband or marine VHF |
| Airspy R2 + SpyVerter R2 | OpenWebRX+: HF via SpyVerter, or 2 m / 70 cm |
| bladeRF x115 + XB-200 (XB-300 spare) | OpenWebRX+: 6 m, 2 m, 1.25 m; TX bench |
| HackRF One + PortaPack (Mayhem) | Free for SDR++ exploring and GNU Radio TX |

## Setup, in order

Plug devices in one at a time; each step ends with a check.

```bash
git clone <this repo> ~/sdr-box && cd ~/sdr-box
sudo ./scripts/01-install.sh          # packages, blacklists, udev, Docker, health timer
sudo reboot

./scripts/02-check-devices.sh rtlsdr   # both RTL sticks; warns on duplicate serials
./scripts/02-check-devices.sh airspy
./scripts/03-update-firmware.sh hackrf # read first: keeps Mayhem on the PortaPack
./scripts/02-check-devices.sh hackrf   # PortaPack in HackRF mode
./scripts/02-check-devices.sh bladerf  # x115, FPGA autoloaded from the package

./scripts/02-check-devices.sh all --together   # all streams at once: USB load test

cd openwebrx && docker compose up -d
docker exec -it openwebrx python3 openwebrx.py admin adduser <name>
# then http://<box-ip>:8073 and docs/openwebrx-devices.md
```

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

## Transmit

TX only on bands your HB9 licence covers, through a band filter, into a dummy
load first. The scripts here never transmit.

## Status

Written before the hardware was unpacked; not yet run on the real devices.
Expect small fixes on first run (tool output formats vary between versions).
