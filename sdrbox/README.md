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
python3 -m venv .venv && .venv/bin/pip install -e '.[web,test,sat]'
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
| `sdrbox serve` | Run the autostart stations, health checks, schedules and the dashboard |
| `sdrbox openwebrx render` | Print the OpenWebRX+ device config sdrbox would write (dry run) |
| `sdrbox messages search [words] [--kind --station --since --until]` | Search stored decodes (`--json`, `--csv`) |
| `sdrbox messages stats` | Stored decodes per kind and station |
| `sdrbox schedule list [--hours 24]` | Upcoming scheduled runs and satellite passes, conflicts resolved |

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
`args: [...]` for extra flags. Decoders that print JSON lines (rtl_433,
AIS-catcher) feed the dashboard's Decoded panel; Direwolf and multimon-ng
text lines are parsed into the same kind of message.

## Message store

Every decode is kept in SQLite (`/var/lib/sdrbox/messages.db`, WAL mode;
`--db PATH` or `store: {path: ...}` to move it, `--no-store` to turn it
off). Each message gets a kind (`adsb`, `ais`, `aprs`, `pager`, `ism`,
`other`) and its key fields in indexed columns (ICAO hex and flight, MMSI
and ship name, callsign, pager address, sensor model and id); the whole
message is kept as JSON. Search is full text (SQLite FTS5, LIKE where the
library lacks it). readsb and dump1090 write `aircraft.json` instead of
printing lines, so sdrbox reads `<data-dir>/decoded/<station>/aircraft.json`
every few seconds and stores an aircraft when it first appears, when its
flight or squawk changes, and at most once a minute otherwise.

```yaml
store:
  retention_days: 30      # older messages are deleted hourly
  aircraft_interval: 60   # seconds between repeats of an unchanged aircraft
```

The dashboard's Message log panel searches it; `since`/`until` take epoch
seconds, ISO 8601 or `15m`/`2h`/`7d` (ago).

## Schedules and satellite passes

A `schedules:` section starts a station at set times or for every pass of
a satellite, then gives the device back to the station that ran before
(usually the autostart one). See the end of
[examples/stations.yaml](examples/stations.yaml).

```yaml
location: {lat: 47.37, lon: 8.54, alt: 410}   # metres
schedules:
  meteor-passes:
    station: meteor                     # a run: recorder station
    satellites: [METEOR-M2-3, METEOR-M2-4]
    min_elevation: 20                   # degrees; lower passes are skipped
    priority: 10
  evening-airband:
    station: airband
    at: weekdays 18:00                  # or: daily 06:30,18:00 | mon,wed 07:00 | every 30m
    duration: 2h
```

- `at:` takes `[days] HH:MM[,HH:MM]` or `[days] every N m|h`, where days is
  `daily` (default), `weekdays`, `weekends`, `mon,wed,fri` or `mon-fri`.
  Times are the box's local time.
- Satellite passes run from AOS to LOS. Recorder stations record exactly
  that long into files named by start time and satellite, e.g.
  `20261210T103643Z_airspy_137.9000MHz_meteor-m2-3.sigmf-data`.
  Satellites are found by name (`METEOR-M2-3`, `METEOR-M2-4`, `ISS`) or
  NORAD number. NOAA 15, 18 and 19 were switched off in 2025.
- Pass prediction needs `pip install 'sdrbox[sat]'` (the small `sgp4`
  package). Orbital elements come from CelesTrak as OMM JSON (by catalog
  number), cached in `/var/lib/sdrbox/tle` for 12 h; offline boxes can point
  `satellites: {tle_file: ...}` or `--tle-file` at a TLE or OMM file.
- A scheduled run takes the device from whatever runs on it (logged). Two
  runs on one device that overlap: the higher `priority` wins, then the one
  that starts first; the other is skipped and shown with the reason.
- If someone stops the scheduled station by hand, or starts another on its
  device, sdrbox leaves the device alone at the end of the run.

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
`POST /api/refresh`, `GET /api/openwebrx/render`, `POST /api/openwebrx/sync`,
`GET /api/messages?q=&kind=&station=&since=&until=&limit=&offset=`,
`GET /api/messages/stats`, `GET /api/messages/export.csv` (same filters),
`GET /api/schedule?hours=24`, `POST /api/schedule/{name}/run-now`.
Interactive docs at `/docs`.

## Not done yet

- Satellite recordings are raw IQ; decoding them (SatDump) is still manual.
- AIS NMEA sentences (`!AIVDM`) are not decoded; use a decoder that prints
  JSON, such as AIS-catcher.
- Not yet run on the real hardware.
