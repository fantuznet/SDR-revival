# sdrbox

Runs every SDR in the box from one place. Each receiver gets a job from
`stations.yaml` (a decoder, an OpenWebRX+ band, a recording, or "free" for
SDR++ and GNU Radio); sdrbox starts the job, restarts it if it dies, checks
health, and shows it all in one packaged dashboard at `https://<box>:8080`, with
a tab per theme (Overview, Guide, Decoders, Tracking, Spectrum & RF, Ham radio,
Lab, Fleet, System, Map, Point, Transmit).

sdrbox does no signal processing, and ordinary station jobs cannot transmit.
The optional, explicitly enabled TX page can supervise a separate guarded
`sdrdsp tx-test` process; it requires a token, licence configuration and the
TX safety steps. Design: [docs/architecture.md](../docs/architecture.md).

![dashboard](../docs/img/sdrbox-dashboard.png)

Use [Receiver diagnostics](../docs/monitoring.md#receiver-diagnostics) on
Overview for a read-only snapshot, [Direction finding](../docs/bearing.md)
on Spectrum & RF to plan an antenna trial, and [Scheduled pass diagnostics](../docs/satellite-pictures.md#scheduled-pass-diagnostics)
on Decoders to investigate missing results.

## Try it without hardware

```bash
cd sdrbox
python3 -m venv .venv && .venv/bin/pip install -e '.[web,test,sat]'
.venv/bin/sdrbox --config examples/stations.yaml --simulate demo serve --port 8080 --health-log /tmp/health.log
# open http://localhost:8080 : six fake receivers, fake decodes in the feed
.venv/bin/pytest -q
```

## On the box (Debian 13 or Ubuntu 26.04)

Install the packages (from the repository root):

```bash
./scripts/build-debs.sh --install
sudo sdrbox setup       # finds the radios, asks a few questions, writes /etc/sdrbox/stations.yaml
sdrbox status           # which device is plugged in and what it will run
sudo systemctl enable sdrbox && sudo systemctl restart sdrbox
```

The `sdrbox` package uses the distribution's `python3-fastapi`,
`python3-uvicorn`, `python3-yaml` and `python3-soapysdr` (no venv, security
updates come with the system) and installs:

| Path | What |
| --- | --- |
| `/usr/bin/sdrbox` | the command |
| `/etc/sdrbox/stations.yaml` | stations file (a conffile: your edits survive upgrades) |
| `/etc/sdrbox/token`, `/etc/sdrbox/tls/` | generated dashboard login token and self-signed HTTPS identity; verify/pin the certificate ([dashboard guide](../docs/dashboard.md#https-and-certificates)) |
| `/etc/sdrbox/fleet.key`, `/etc/sdrbox/fleet/` | this box's fleet key and those of the boxes it watches, when [paired](../docs/fleet.md) |
| `sdrbox.service` | HTTPS `sdrbox serve` on port 8080 as user `sdr`, with a dedicated `sdrbox-tls` key-reading group |
| `sdrbox-firstboot.service` | runs `sdrbox setup --firstboot` until `/etc/sdrbox/.configured` exists, then enables `sdrbox.service`. Without radios it only starts the dashboard |
| `sdrbox-find-radios.path` | runs the first-boot setup again when somebody presses **Find radios** on that dashboard |
| `/var/lib/sdrbox` | state, owned by `sdr` |
| `/usr/lib/udev/rules.d/60-sdr-box.rules` | the supported radios readable by group plugdev (for the service user) |
| `/usr/lib/sdr-box/scripts` | `record-iq.sh` (used by `run: recorder`), `02-check-devices.sh`; also as `sdr-record`, `sdr-check` |

### First-boot wizard: `sdrbox setup`

Looks for radios, recognises the ones this box is built around and proposes
a stations file:

| Radio found | Proposal |
| --- | --- |
| Two or three RTL sticks | ADS-B (`readsb`) on the one you pick (default a Blog V3 or V4), ISM (`rtl_433`) plus airband on the second (NESDR), APRS (Direwolf, 144.800 MHz in Europe, else the country's own frequency) on a third |
| One RTL stick | ADS-B, with ISM as a second station |
| RTL-SDR Blog V4 | The usual RTL decoders plus a [manual OpenWebRX+ station](../docs/openwebrx-devices.md#manual-hf-and-vhf-stations) for 40 m, 20 m and 2 m on a full Linux box. |
| [Airspy HF+](../docs/airspy-hf.md) Dual Port or Discovery | The same manual station on a full Linux box. On Windows APRS and ships by hand, on an edge node shared with the main box. |
| [SDRplay RSP](../docs/sdrplay.md) | The same manual station on a full Linux box. Left free on Windows and edge nodes. |
| Airspy R2 | asks for a SpyVerter (default **no**, also with `--yes`; `--spyverter` to say yes): yes writes `upconverter: spyverter` on the device and gives HF profiles with a 120 MHz offset and bias tee on, no gives 2 m / 70 cm and a Meteor recorder |
| bladeRF Classic x40 / x115 | Native 300 MHz and up by default. Confirm a fitted [XB-200](../docs/bladerf.md) with J62 disconnected for 6 m and 2 m. Use `--xb200-serial SERIAL` to select one Classic. |
| HackRF | `run: free`: it is the TX device for GNU Radio, SDR++ and the PortaPack |

It validates the proposal like `sdrbox check`, shows a diff against the
current file, and writes it with a timestamped backup
(`stations.yaml.<date>.bak`). Options: `--yes` (take every default),
`--dry-run`, `--spyverter/--no-spyverter`, `--xb200/--no-xb200`,
`--profile auto|edge|full` (edge is automatic on a Raspberry Pi),
`--callsign CALL` and `--country CODE` (write `licence:` and `regions:`, pick the
APRS and ACARS frequencies), `--new-stations` (below),
`--firstboot` (what `sdrbox-firstboot.service` runs), `--config FILE`. When a
position is saved, setup also suggests the
[regions to receive in](../docs/regions.md#suggested-by-setup). With no
radios it writes nothing ([what the dashboard shows then](../docs/dashboard.md#no-radios-found-yet)).
Try it without hardware:
`sdrbox --config /tmp/s.yaml setup --simulate demo`. With `--config FILE`,
jobs that sdrbox starts take the position and the licence from that file too
(`SDRBOX_STATIONS` names it to them).

### Running setup again

Run `sudo sdrbox setup` again after plugging in another radio. It adds to the
stations file and leaves alone what is yours:

| In the file | What setup does with it |
| --- | --- |
| A radio | Keeps its name and all its settings: `ppm`, `bias_tee`, `clock`, `power`, `options`, a converter |
| Its stations | Keeps them as they are, whoever made them. It adds none to a radio that has some, so a station you deleted stays deleted |
| A radio that is new | Adds it, with the stations of the table above, under names that are free. A job that another RTL stick does already is not given twice |
| A radio that is not plugged in | Warns, and keeps it with its stations. It goes only when you answer **n** to "Keep it?" on the terminal, never with `--yes` |
| `licence:` | Sets `country` and `callsign`, and only with `--callsign` or `--country`. `abroad_as` stays |
| `regions:` | Adds to the list only when you say so |
| Every other section, the comments, the order of the lines | Leaves them as they are |

What setup changes in a radio you have, always shown in the diff:

- `upconverter: spyverter` and `options: xb200` follow your answer or the
  option. The default answer is what the file says. An `xb200: auto` that nobody
  confirmed is asked about, and stops `--yes`
  ([why](../docs/bladerf.md#select-the-expansion-in-setup)).
- When one entry fits two radios, setup asks which radio to use and adds its
  serial to `match:`. This also helps after `sdrbox rtl-serial set` or when
  replacing a broken stick. For receivers without a serial, setup can use
  `device_id` or `label` to tell them apart. If an older file used one of those
  values as a serial, [verify the match](../docs/dashboard.md#which-receivers-are-shown)
  before starting the station.

Before it asks **Write?**, setup prints the diff and one line each for what is
new, what changed and what goes. Running it a second time changes nothing.
When the dashboard or an editor changed the file while setup was asking, setup
writes nothing and says so: run it again. A link to a file elsewhere stays a link.

`--new-stations` starts over with the stations: those of the radios that are
plugged in are replaced by new proposals. The radios' settings, the stations
of other radios and all other sections stay. Use it to change to another
`--profile`, or to give ADS-B to another stick.

The packaged example is not yours yet, so over an untouched example setup starts
from nothing. A file with a mistake is not touched at all: setup says what is
wrong. When the layout does not allow a change in place (two radios share one
YAML anchor), the file is written out whole, setup says so, and only the
backup has its comments.

All of this was tested with made-up radios, with a file that uses every section
of the documentation, and with random files and radios.

### Names

A name that works everywhere has letters, digits, `-`, `_` and `.`, at most 40 characters, the
first a letter or a digit. The dashboard and `sdrbox fleet join` make no others. A file written
by hand may hold any name, and it goes on working. `sdrbox check` lists the other names
with what each one costs, and the ones that cost something are also a warning in the health table:

| A name with | What does not work |
| --- | --- |
| Any other character, or more than 40 | A station: the dashboard saves a change only under a new name. A box in `remotes:`: `fleet join` cannot pair it again under this name |
| A slash, or more than 80 characters | A station: it cannot be started or stopped from [another box's Fleet page](../docs/fleet.md#who-trusts-whom) |
| A slash | A radio for OpenWebRX+: its page in the settings there does not open |
| A vertical bar | A radio for OpenWebRX+: its profiles cannot be chosen |
| `433:`, `on:`, `no:` without quotes | YAML does not read them as text. The dashboard cannot start the station, no station can use the radio. Put the name in quotes |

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
| `sdrbox check` | Validate the stations file; notes about the licence and about [names](#names) |
| `sdrbox status` | Configured devices, presence, the job each would run |
| `sdrbox serve` | Run the autostart stations, health checks, schedules and the dashboard |
| `sdrbox openwebrx render` | Print the OpenWebRX+ device config sdrbox would write (dry run) |
| `sdrbox messages search [words] [--kind --station --box --all-boxes --since --until --near --km]` | Search stored decodes, also [by place](#search-by-place) (`--json`, `--csv`) |
| `sdrbox messages stats` | Stored decodes per kind and station |
| `sdrbox schedule list [--hours 24]` | Upcoming scheduled runs and satellite passes, conflicts resolved |
| `sdrbox plan [show]`, `sdrbox plan book RADIO --for 30m`, `sdrbox plan with RADIO -- COMMAND`, `sdrbox plan end ID` | Who gets which radio; keep one for a while, or for one program ([docs/radio-plan.md](../docs/radio-plan.md)) |
| `sdrbox satpictures [list]`, `sdrbox satpictures decode RECORDING` | Decoded satellite passes; decode a recording of a weather satellite with SatDump ([docs/satellite-pictures.md](../docs/satellite-pictures.md)), of an amateur satellite with sdrdsp |
| `sdrbox satpictures doppler [PASS or RECORDING]` | Which satellites a pass holds by their Doppler curves, how far off their frequencies are, how near they came ([docs/amateur-satellites.md](../docs/amateur-satellites.md#the-doppler-shift)) |
| `sdrbox weathersats [list]`, `sdrbox weathersats passes`, `sdrbox weathersats dish CM`, `sdrbox weathersats test` | What weather satellites send today and what it takes; their next passes and broadcasts; gain and beam of a dish with its helix; decode made-up signals to see that this computer can ([docs/weather-satellites.md](../docs/weather-satellites.md)) |
| `sdrbox satplan [--hours 24] [--all]` | Passes of amateur satellites and the ISS that are worth recording, with the reasons ([docs/amateur-satellites.md](../docs/amateur-satellites.md)) |
| `sdrbox setup` | Detect the radios and write a stations file, or [add new radios to the one you have](#running-setup-again) |
| `sdrbox doctor [-o FILE \| --stdout]` | Read-only diagnostic report of the whole box, to attach to an issue |
| `sdrbox token [--file]` | Create the dashboard login token (`/etc/sdrbox/token`) |
| `sdrbox fleet share`, `sdrbox fleet join`, `sdrbox fleet status`, `sdrbox fleet leave <name>` | Show other boxes on this one's Fleet page ([docs/fleet.md](../docs/fleet.md)) |
| `sdrbox bench [names] [--together] [--carrier F] [--seconds N]` | Bring-up test per radio: dropped samples, rate, level, clock ppm ([docs/bringup.md](../docs/bringup.md)) |
| `sdrbox bias-tee status`, `sdrbox bias-tee info`, `sdrbox bias-tee set <device> on\|off` | Antenna port power: which radio has one (voltage, current), its setting, switch it by hand on a free radio. `sdrbox bias-tee launch` is what the launch hook runs before a job ([docs/bias-tee.md](../docs/bias-tee.md)) |
| `sdrbox rtl-serial [set <index> <serial>]` | List RTL stick serials, flag duplicates, write a new serial (one stick plugged in) |
| `sdrbox adsb [env --write FILE]` | Check the ADS-B station; write the map's settings ([docs/adsb.md](../docs/adsb.md)) |
| `sdrbox power-cycle <device> [--dry-run]` | Switch the radio's USB port off and on (uhubctl; `power:` in the stations file) |
| `sdrbox checkup [device] [--freq F] [--last]` | Noise and carriers that never stop at one radio, a leaking 10 MHz clock among them, with advice ([docs/checkup.md](../docs/checkup.md)) |
| `sdrbox usb-reset <device>` | Reset the USB of a radio that is plugged in and does not answer (Linux, [when the 10 MHz goes away](../docs/clock-reference.md#when-the-10-mhz-goes-away)) |
| `sdrbox regions [CODE...]` | Regions known and active; notes, profiles and presets ([docs/regions.md](../docs/regions.md)) |
| `sdrbox siggen status\|on\|off\|check\|calibrate` | A Si5351A clock generator as test signal, by cable and attenuator ([docs/signal-generator.md](../docs/signal-generator.md)) |
| `sdrbox report [--days 7] [--send] [--json]` | A day or a week of this box: heard, new, broken, passes, sensors ([docs/station-report.md](../docs/station-report.md)) |
| `sdrbox mqtt test [--listen SECONDS]`, `sdrbox mqtt show` | Home Assistant and other programs by MQTT: test the broker, see what OpenWebRX+ reports, print every topic ([docs/home-assistant.md](../docs/home-assistant.md)) |
| `sdrbox backup [-o FILE \| --dir D --keep N]`, `sdrbox restore FILE [--dry-run]` | Save and restore stations, settings and the message database |
| `sdrbox --version` | Installed version |

Add `--simulate demo` (or a YAML list of fake devices) to any command.
`sdrbox --help` lists every command; the others (`clean`, `alerts`, `tune`,
`extras`, `storage`, `profile`, `clock`, `firmware`, `nodes`, `perf`,
`board` and more) are described on their topic pages, such as
[maintenance.md](../docs/maintenance.md),
[system-tuning.md](../docs/system-tuning.md) and
[platforms.md](../docs/platforms.md).

The dashboard, `sdrbox devices`, `sdrbox status`, `sdrbox openwebrx render`,
`sdrbox gain` and `sdrbox bench` query the local SoapySDR drivers `airspy`,
`airspyhf`, `bladerf`, `hackrf`, `rtlsdr` and `sdrplay` (the device types
OpenWebRX+ is configured for; `LOCAL_DRIVERS` in `inventory.py`). For other
hardware (`lime`, `uhd`, `plutosdr`, ...), set `match.driver` on the device in
the stations file (up to 32 extra local driver names of 64 bytes each).
For a first installation try `sdrbox setup --extra-driver lime --dry-run`.
Remove `--dry-run` to review and save the proposal. Unrecognized models are
left free. The independent `sdrdsp devices --extra-driver lime` command
uses the same default list. Repeat `--extra-driver` for each additional
local driver. The smoke test restricts its Soapy checks to the requested
radio families and probes RTL-SDR and NESDR together.
These queries skip desktop audio and automatic network discovery, so the
journal stays free of PulseAudio/JACK/ALSA and SSDP probe errors. Only
configured [`remotes`](../docs/raspberry-pi.md) are queried for edge radios.
`sudo sdrbox doctor` still runs a full `SoapySDRUtil --find` for bug reports.

## Decoders it knows

| `decoder:` | Program | Devices |
| --- | --- | --- |
| `readsb` | readsb (ADS-B; Beast on 30005 for the map, `bias_tee`, `beast_port`) | RTL-SDR, Airspy (airspy_adsb), HackRF, bladeRF (bladeRF_adsb, or bladeRF-cli with FX3 2.5.0 and later) |
| `dump1090` | dump1090-fa (ADS-B) | RTL-SDR |
| `rtl_433` | rtl_433 (ISM sensors) | any (RTL directly, others as a 250 kHz slice from sdrdsp, or all of the band with `rate:`) |
| `direwolf` | rtl_fm (RTL) or sdrdsp (others) into Direwolf (APRS; `kiss_port`, `agw_port` [for other programs](#aprs-packets-for-other-programs)) | any |
| `multimon` | rtl_fm (RTL) or sdrdsp (others) into multimon-ng (POCSAG 512/1200/2400 by default; `modes:` for others such as FLEX) | any |
| `ais-catcher` | AIS-catcher (ships, map on :8100) | any ([docs/ais-acars.md](../docs/ais-acars.md)) |
| `acarsdec` | acarsdec (aircraft messages) | any |

On supported radios a station or device can request `bias_tee: true` to
power an LNA or active antenna. Keep it off until you have verified the
load. Edge IQ stations require antenna power off. See
[docs/bias-tee.md](../docs/bias-tee.md).

`run: recorder` uses `scripts/record-iq.sh` (SigMF); on Windows it runs
`sdrdsp record`, and the files go to `srv\sdr\recordings\<station>`. Extra flags in
`args: [...]` are unavailable on shared captures, edge IQ stations and
jobs using progress checks. Decoders that print JSON lines (rtl_433,
AIS-catcher) feed the dashboard's Decoded panel (Overview page); Direwolf and multimon-ng
text lines are parsed into the same kind of message.

### APRS packets for other programs

Programs such as YAAC, APRSIS32 or Xastir can read the packets of an APRS station
from Dire Wolf over the network. Both ports are off unless the station asks for them,
in the stations file or with the same line in the dashboard's **Edit station** window:

```yaml
aprs: {device: rtl-3, run: decoder, decoder: direwolf, freq: 144.8M,
       kiss_port: 8001, agw_port: 8000}
```

`kiss_port` speaks KISS over TCP, `agw_port` the AGW protocol; the other program's
manual says which it wants. Any port from 1024 to 65535 will do. Two stations need
different ones: the second does not start on a port that is taken.

- Dire Wolf has no login and answers on every network address of the computer. The
  box's firewall leaves these ports alone until you add them to `SDR_FIREWALL_PORTS`
  ([docs/security.md](../docs/security.md#web-ports-local-network-only)). Windows
  Firewall asks once.
- The other program can also send packets, and Dire Wolf takes them. sdrbox never
  gives it a transmitter. On Linux what it sends goes nowhere. **On Windows it is
  played on the first sound card**: switch off beacons and sending in the other program, and
  connect no radio with voice-activated transmit there.

## Unattended stations

The box goes on when [something breaks](../docs/maintenance.md#when-something-breaks):
a damaged stations file or message log, a full disk, a lost network, a clock
that is set. The health panel says what happened.

Enable [progress checks](../docs/station-health.md) only for stations
with a periodic indicator. Linux hosts can also apply [per-station
budgets](../docs/station-limits.md). The dashboard displays the operator’s
settings. Configure these options in the station file.

Use [shared capture](../docs/shared-capture.md) for several channels on a
single receiver or [edge IQ](../docs/edge-iq.md) to send a fixed receive
channel over SSH. The System page supports [private backup
requests](../docs/security.md#dashboard-backups) with a separate local socket.

## Message store

Every decode is kept in SQLite (`/var/lib/sdrbox/messages.db`, WAL mode;
`--db PATH` or `store: {path: ...}` to move it, `--no-store` to turn it
off). Each message gets a kind (`adsb`, `ais`, `aprs`, `pager`, `ism`,
`acars`, `other`) and its key fields in indexed columns (ICAO hex and flight, MMSI
and ship name, callsign, pager address, sensor model and id, ACARS
registration and text); the whole
message is kept as JSON. Search is full text (SQLite FTS5, LIKE where the
library lacks it). readsb and dump1090 write `aircraft.json` instead of
printing lines, so sdrbox reads `/run/sdrbox-jobs/decoded/<station>/aircraft.json`
(in RAM; `<data-dir>/decoded/<station>/` outside the systemd service) every few seconds and stores an aircraft when it first appears, when its
flight or squawk changes, and at most once a minute otherwise.

```yaml
store:
  retention_days: 30      # older messages are deleted hourly
  max_mb: 2000            # room for this box's own messages, see below
  aircraft_interval: 60   # seconds between repeats of an unchanged aircraft
  boxes_max_mb: 500       # room for the messages of paired boxes
```

### How large it may get

This box's own messages may take `max_mb` megabytes, from 10. Without it the limit is a
tenth of the disk that holds the database, at most 4 GB: 1.6 GB on a 16 GB card, 4 GB on
a PC. At the limit the oldest messages are deleted, whatever their age. That happens in
small steps, so decoders go on storing. A change of the setting counts when sdrbox starts again.

- The health check and **Storage** on the [System page](../docs/dashboard.md#system-page) warn
  from 60 % of the limit, but only when the log will reach it before `retention_days` is
  over. They say how many days are left. At the limit they say how far back the log goes.
- After an update, a database that is over the default limit already is left alone for a
  week, with a warning that names the day. `max_mb` in the file counts at once.
- What counts is the room in the file. Of a file that also holds [messages of paired
  boxes](../docs/fleet.md#its-limits), this box's part is estimated from the length of the messages.
- SQLite uses the room of deleted messages again, but the file does not get smaller.
- Runs and recordings stay when their messages go. A run then says up to when its decodes
  are gone, a comparison leaves that time out, and annotations in a recording are not
  written again from half a run. A run without any message left is deleted a year after it
  ended, or later where messages are kept longer.

An older sdrbox ignores `max_mb`. All of this was tested with made-up messages, up to a file of 570 MB.

The messages of [paired boxes](../docs/fleet.md#one-message-log) can be kept here
too, in a table of their own (`box_messages`). Every search, count and panel means
this box's own messages unless it asks for others: `box=attic`, or `box=*` for all.

The dashboard's Message log panel (Decoders page) searches it; `since`/`until` take epoch
seconds, ISO 8601 or `15m`/`2h`/`7d` (ago).

### Search by place

```bash
sdrbox messages search --near 46.5,7.0 --km 20 --since 7d
sdrbox messages search --near box --km 5 --kind aprs   # around the place of this box
sdrbox messages search --near=-33.9,18.4               # "=" when it begins with a minus
```

This finds messages that say where they were sent from: aircraft, ships, APRS, weather
balloons and any other decode with a latitude and longitude. `--near` also takes a locator
of 6 or 8 characters, or `box`: the position set in the dashboard, else `location:` in the
stations file. `--km` is 10 without it and at most 2000. The API has the same as
`near=` and `km=`, and `area=south,west,north,east` for a rectangle.

An index of the places makes it fast (`places.py`). sdrbox makes it by itself:

- New messages are in the search at once, and in the index within ten minutes.
- After an update, sdrbox reads the older messages in the background, newest first, for one
  second in six. Until it is through, a search says from when on it is complete. A restart or a
  power cut loses nothing: it goes on where it was.
- On the command line, a search first finishes the index as far back as it needs it.
- The index takes about 75 bytes for each message with a place, a twelfth of an aircraft's.
  That counts towards `max_mb`.

Measured with 1,000,000 made-up messages (890 MB) on a server processor:

| | |
| --- | --- |
| Making the index, beside a decoder that stored 50 messages a second | 53 s of work, so about 5 minutes at one second in six; about 13 minutes on a fifth of one core |
| The longest a decoder waited meanwhile | 0.05 s, or 0.17 s on a fifth of one core |
| Within 5, 50 and 300 km, over the whole log | 0.04, 0.13 and 0.25 s |

And with the real log of a box with four radios, on a PC from 2012 (Core i5-3470), on 27
December 2026. The third column is a copy of it with every message twenty times:

| | 46,637 messages (115 MB) | 932,740 messages (1.9 GB) |
| --- | --- | --- |
| The dashboard answers after a start, with the index still to be made | 1.6 s | not measured |
| Making the index, with a restart half way | 33 s | 9.5 minutes |
| The index takes | 0.7 MB | 14 MB |
| Within 5, 50 and 300 km, over the whole log, with 1000 messages shown | 0.2 s | 0.2 to 0.4 s |

The search found the same number of messages as reading every one of them. A Raspberry Pi is
still to be tried ([#481](https://github.com/fantuznet/SDR-revival/issues/481)). An older sdrbox can go on with
the file: it takes no notice of the index, and the next newer one adds what is missing.

Not found by place are ACARS messages that carry the aircraft's position inside a report
(ADS-C, [#507](https://github.com/fantuznet/SDR-revival/issues/507)), and aircraft of which only an old position is known (`lastPosition`).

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
- Satellite passes run from AOS to LOS. A station that records starts 8 seconds
  before its time, because opening the radio takes that long, so its file can
  begin a little early. After another run on the same radio it starts on time.
  Files are named by start time and satellite, e.g.
  `20261210T103643Z_airspy_137.9000MHz_meteor-m2-3.sigmf-data`.
  Meteor passes are then decoded with SatDump, if it is installed; `decode:`
  changes or stops that ([satellite-pictures.md](../docs/satellite-pictures.md)).
  `satellites: amateur` records the most promising passes of some thirty amateur
  satellites and the ISS, tunes the station for each and decodes it afterwards
  ([amateur-satellites.md](../docs/amateur-satellites.md)).
  `passes: chosen` records only passes that somebody picked on the dashboard, and a satellite
  that stands still (`ELEKTRO-L3`) is recorded at the times of its broadcasts
  ([weather-satellites.md](../docs/weather-satellites.md#schedules-to-copy)).
  Satellites are found by name (`METEOR-M2-3`, `METOP-B`, `ISS`) or
  NORAD number. NOAA 15, 18 and 19 were switched off in 2025.
- Pass prediction needs `pip install 'sdrbox[sat]'` (the small `sgp4`
  package). Orbital elements come from CelesTrak as OMM JSON (by catalog
  number), cached in `/var/lib/sdrbox/tle` for 12 h and fetched again every
  12 h while sdrbox runs (the old ones stay in use if that fails); offline
  boxes can point `satellites: {tle_file: ...}` or `--tle-file` at a TLE or
  OMM file.
- A scheduled run takes the device from whatever runs on it (logged), unless
  the schedule says `preempt: false`: then it waits until the device is idle
  or runs its start-at-boot station. Two runs on one device that overlap: the
  higher `priority` wins, then the one that starts first; the other is skipped
  and shown with the reason. A booking by a person wins over both. All rules,
  bookings and `sdrbox plan`: [radio-plan.md](../docs/radio-plan.md).
- `station:` can be a list with one station per radio, and `at_least: 40m` allows a
  shorter run. So a run that something is in the way of goes to a free radio, or
  gives up its beginning or end, before it is left out.
- If someone stops the scheduled station by hand, or starts another on its
  device, sdrbox leaves the device alone and calls the run "cut short".
- A run that cannot start (its radio is off the bus) is tried again every
  30 s until its window ends; the Schedule panel shows it as "retrying". A run
  whose program breaks off is started again too, at most 20 times.

Failed stations are started again by themselves, and `rules:` react to
decodes (alerts, timed station starts): see
[maintenance.md](../docs/maintenance.md#recovery-stations-come-back-by-themselves).

For `run: sdrdsp`, use `command: rx` for one channel and `command: multi`
for several. Set `source: file:<rec>.sigmf-meta` on a single-channel or
inline group station to replay a recording. Signal, Morse and APRS events
appear in the Decoded panel. Stations are receive-only. See the
[full command list](../docs/architecture.md#sdrdsp-jobs).

`run: openwebrx` stations give their device to OpenWebRX+: sdrbox writes
OpenWebRX+'s device list and restarts the container, removing a device live
instead when it has an OpenWebRX+ login and holding additions while
listeners are connected. See
[openwebrx-devices.md](../docs/openwebrx-devices.md).

## API

`GET /api/status`, `GET /api/feed?station=`, `GET|POST /api/health`,
`POST /api/stations/{name}/start|stop`, `POST /api/devices/{name}/free`,
`POST /api/refresh`, `GET /api/openwebrx/render`, `POST /api/openwebrx/sync`,
`GET /api/messages?q=&kind=&station=&box=&since=&until=&near=&km=&area=&limit=&offset=`,
`GET /api/messages/stats`, `GET /api/messages/export.csv` (same filters),
`GET /api/schedule?hours=24`, `POST /api/schedule/{name}/run-now`,
`GET /api/radioplan?hours=24`, `POST /api/radioplan/book`,
`POST|DELETE /api/radioplan/book/{id}`,
`GET|POST /api/autopilot`, `POST /api/autopilot/rules/{name}`,
`POST /api/autopilot/recover/{station}`, `POST /api/alerts/test`,
`GET /api/events` (live updates), `GET /api/stations/{name}/log`,
`GET /api/config`, `PUT|DELETE /api/stations/{name}` (with `--allow-edit`),
`GET /metrics` (Prometheus), `POST /api/devices/{name}/power-cycle`,
`POST /api/devices/{name}/usb-reset`,
`GET /api/checkup`, `POST /api/checkup/run|cancel` (station check-up),
`GET /api/radiohistory?days=1|7|30|90` ([radio history](../docs/monitoring.md#radio-history)),
`GET /api/occupancy`, `POST /api/occupancy/start` ([band occupancy](../docs/band-occupancy.md)),
`GET /api/tracks/find|history` ([every visit of a sender](../docs/tracks.md#every-visit-of-a-sender)),
`GET /api/tx`, `POST /api/tx/begin|end` (TX guard), `GET /api/regions`,
`GET /api/spectrum/sources`, `GET /api/spectrum/stream` (live spectrum),
`GET /api/pagers`, `POST /api/pagers/start|decode|demo` (Pagers panel).
[RF Map repeater listings](../docs/rf-map.md#find-nearby-repeaters-without-a-csv)
use `GET /api/rfmap/hearham` for local status and
`POST /api/rfmap/hearham?action=refresh|enable|disable|forget` (the same with `oevsv` for Austria's list) for a
one-time download, daily updates, pausing updates or deleting the snapshot.
The shared cache holds at most 50,000 listings and 8 MiB. The single
download worker accepts up to 24 MiB, 16 KiB per record and 45 seconds
per download. Manual CSV imports keep their separate limits.
The [RF map's other data](../docs/rf-map.md#data) comes from
`POST /api/rfmap/fetch` (OpenStreetMap), `POST /api/rfmap/register` (official
transmitters), `POST /api/rfmap/wifi` (the box's WiFi card) and
`POST /api/rfmap/wigle` (your WiGLE account).

Interactive docs at `/docs`. Details, editing and login:
[docs/dashboard.md](../docs/dashboard.md).

The packaged service creates a login token on first start; read it with
`sudo cat /etc/sdrbox/token`. A hand-started server defaults to loopback, and
a network listener without a token needs an explicit `--allow-open-network`.
The token protects API routes and `/metrics`; scripts send it as
`Authorization: Bearer <token>`, while the browser stores only a derived
session value. The `X-Sdrbox` header below is an additional cross-site request
guard, not a substitute for authentication.
To stop other web pages in a LAN browser from driving it, every `POST`, `PUT`
and `DELETE` must carry the header
`X-Sdrbox: 1` (the dashboard sends it; with curl add `-H 'X-Sdrbox: 1'`).
Deployment boundaries and remote-access guidance are in
[Security and backups](../docs/security.md).

## Not done yet

- Of the [weather satellites](../docs/weather-satellites.md), only Meteor-M on 137.9 MHz was
  received for real. MetOp, Elektro-L3 and the others at 1.7 GHz ran on made-up signals.
- AIS NMEA sentences (`!AIVDM`) are not decoded; use a decoder that prints
  JSON, such as AIS-catcher.
- Physical qualification is in progress. Initial Debian 13 runs cover parts of
  the RTL-SDR, Airspy and HackRF receive paths; the full five-radio appliance,
  bladeRF, transmitting, other platforms and endurance combinations still need
  dated records. See
  [Support and qualification levels](../docs/support-levels.md) and the
  [bring-up plan](../docs/bringup.md).
