# sdrbox

Runs every SDR in the box from one place. Each receiver gets a job from
`stations.yaml` (a decoder, an OpenWebRX+ band, a recording, or "free" for
SDR++ and GNU Radio); sdrbox starts the job, restarts it if it dies, checks
health, and shows it all on one page at `http://<box>:8080`.

sdrbox does no signal processing and never transmits. Design:
[docs/architecture.md](../docs/architecture.md).

![dashboard](../docs/img/sdrbox-dashboard.png)

## Try it without hardware

```bash
cd sdrbox
python3 -m venv .venv && .venv/bin/pip install -e '.[web,test]'
.venv/bin/sdrbox --config examples/stations.yaml --simulate demo serve --port 8080 --health-log /tmp/health.log
# open http://localhost:8080 : five fake receivers, fake decodes in the feed
.venv/bin/pytest -q
```

## On the box (Debian 13 or Ubuntu 26.04)

Install the packages (from the repository root):

```bash
./scripts/build-debs.sh && sudo apt install ./dist/*.deb
sudo sdrbox setup       # finds the radios, asks a few questions, writes /etc/sdrbox/stations.yaml
sdrbox status           # which device is plugged in and what it will run
sudo systemctl enable --now sdrbox
```

The `sdrbox` package uses the distribution's `python3-fastapi`,
`python3-uvicorn`, `python3-yaml` and `python3-soapysdr` (no venv, security
updates come with the system) and installs:

| Path | What |
| --- | --- |
| `/usr/bin/sdrbox` | the command |
| `/etc/sdrbox/stations.yaml` | stations file (a conffile: your edits survive upgrades) |
| `sdrbox.service` | `sdrbox serve` on port 8080 as user `sdr`, group plugdev |
| `sdrbox-firstboot.service` | runs `sdrbox setup --firstboot` until `/etc/sdrbox/.configured` exists, then enables `sdrbox.service` |
| `/var/lib/sdrbox` | state, owned by `sdr` |
| `/usr/lib/udev/rules.d/60-sdr-box.rules` | the five radios readable by group plugdev (for the service user) |
| `/usr/lib/sdr-box/scripts` | `record-iq.sh` (used by `run: recorder`), `02-check-devices.sh`; also as `sdr-record`, `sdr-check` |

### First-boot wizard: `sdrbox setup`

Looks for radios, recognises the ones this box is built around and proposes
a stations file:

| Radio found | Proposal |
| --- | --- |
| Two RTL sticks | ADS-B (`readsb`) on the one you pick (default the V3), ISM (`rtl_433`) plus airband on the other (NESDR) |
| One RTL stick | ADS-B, with ISM as a second station |
| Airspy R2 | asks for a SpyVerter: yes gives HF profiles with a 120 MHz offset and bias tee on, no gives 2 m / 70 cm and a Meteor recorder |
| bladeRF x115 | asks for an XB-200: yes gives 6 m / 2 m / 70 cm (`xb200: auto`), no gives 70 cm / 23 cm (the x115 starts at 300 MHz) |
| HackRF | `run: free`: it is the TX device for GNU Radio, SDR++ and the PortaPack |

It validates the proposal like `sdrbox check`, shows a diff against the
current file, and writes it with a timestamped backup
(`stations.yaml.<date>.bak`). Options: `--yes` (take every default),
`--dry-run`, `--spyverter/--no-spyverter`, `--xb200/--no-xb200`,
`--config FILE`. Try it without hardware:
`sdrbox --config /tmp/s.yaml setup --simulate demo`.

### From a source checkout instead

```bash
sudo apt install python3-soapysdr soapysdr-module-all   # device access for all four families
sudo /opt/sdr-box/venv/bin/pip install -e "$PWD[web]"    # venv from 04-workstation.sh
                                                         # (it must see system packages for SoapySDR)
sudo mkdir -p /etc/sdrbox && sudo cp examples/stations.yaml /etc/sdrbox/
sudo cp ../systemd/sdrbox.service /etc/systemd/system/
sudo systemctl edit sdrbox   # [Service] ExecStart= then ExecStart=/opt/sdr-box/venv/bin/sdrbox ... serve
```

## Commands

| Command | What it does |
| --- | --- |
| `sdrbox devices` | SDRs on the bus, by driver and serial |
| `sdrbox check` | Validate the stations file |
| `sdrbox status` | Configured devices, presence, the job each would run |
| `sdrbox serve` | Run the autostart stations, health checks and the dashboard |
| `sdrbox setup` | Detect the radios and write a stations file (first-boot wizard) |
| `sdrbox --version` | Installed version |

Add `--simulate demo` (or a YAML list of fake devices) to any command.

## Decoders it knows

| `decoder:` | Program | Devices |
| --- | --- | --- |
| `readsb` | readsb (ADS-B) | RTL-SDR |
| `dump1090` | dump1090-fa (ADS-B) | RTL-SDR |
| `rtl_433` | rtl_433 (ISM sensors) | any (RTL directly, others via SoapySDR) |
| `direwolf` | rtl_fm into Direwolf (APRS) | RTL-SDR |
| `multimon` | rtl_fm into multimon-ng (POCSAG, set `modes:`) | RTL-SDR |

`run: recorder` uses `scripts/record-iq.sh` (SigMF). Any station can add
`args: [...]` for extra flags. Decoders that print JSON lines (rtl_433)
feed the dashboard's Decoded panel.

## API

`GET /api/status`, `GET /api/feed?station=`, `GET|POST /api/health`,
`POST /api/stations/{name}/start|stop`, `POST /api/devices/{name}/free`,
`POST /api/refresh`. Interactive docs at `/docs`.

## Not done yet

- OpenWebRX+ bridge: `run: openwebrx` stations hold the device but don't
  yet write OpenWebRX+'s device settings (next step).
- Scheduled jobs (satellite passes), decoded-message storage.
- Not yet run on the real hardware.
