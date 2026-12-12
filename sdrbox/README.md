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

```bash
sudo apt install python3-soapysdr soapysdr-module-all   # device access for all four families
sudo /opt/sdr-box/venv/bin/pip install -e "$PWD[web]"    # venv from 04-workstation.sh
                                                         # (it must see system packages for SoapySDR)
sudo mkdir -p /etc/sdrbox && sudo cp examples/stations.yaml /etc/sdrbox/
sdrbox devices          # real serial numbers; put them in /etc/sdrbox/stations.yaml
sdrbox check            # validates the file
sdrbox status           # which device is plugged in and what it will run
sudo cp ../systemd/sdrbox.service /etc/systemd/system/ && sudo systemctl enable --now sdrbox
```

## Commands

| Command | What it does |
| --- | --- |
| `sdrbox devices` | SDRs on the bus, by driver and serial |
| `sdrbox check` | Validate the stations file |
| `sdrbox status` | Configured devices, presence, the job each would run |
| `sdrbox serve` | Run the autostart stations, health checks and the dashboard |
| `sdrbox openwebrx render` | Print the OpenWebRX+ device config sdrbox would write (dry run) |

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

`run: sdrdsp` runs this repository's GNU Radio receiver (`command: rx`,
`record` or `multi`), with `source: file:<rec>.sigmf-meta` to replay a
recording instead of the radio; its signal and Morse events feed the
Decoded panel too. `tx-test` is refused: sdrbox never transmits. See
[architecture.md](../docs/architecture.md#sdrdsp-jobs).

`run: openwebrx` stations give their device to OpenWebRX+: sdrbox writes
OpenWebRX+'s device list and restarts the container. See
[openwebrx-devices.md](../docs/openwebrx-devices.md).

## API

`GET /api/status`, `GET /api/feed?station=`, `GET|POST /api/health`,
`POST /api/stations/{name}/start|stop`, `POST /api/devices/{name}/free`,
`POST /api/refresh`, `GET /api/openwebrx/render`, `POST /api/openwebrx/sync`.
Interactive docs at `/docs`.

## Not done yet

- Scheduled jobs (satellite passes), decoded-message storage.
- Not yet run on the real hardware.
