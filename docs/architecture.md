# sdrbox: unified multi-receiver control

Status: the architecture is implemented and exercised with simulated devices,
recordings, API/browser tests and packaged installs. Initial RTL-SDR and Airspy
R2 runs on Debian 13 have produced hardware evidence; the full reference
appliance and the remaining device/platform combinations are still being
qualified. See [Support and qualification levels](support-levels.md).

## Goal

One Linux box (Debian 13 or Ubuntu 26.04) with five SDRs plugged in. Each
receiver is given a job ("ADS-B on 1090 MHz", "2 m APRS", "HF waterfall in
OpenWebRX+", "free for SDR++/TX"), and one web page shows and changes who
does what, whether each device is healthy, and what has been decoded or
recorded.

![Architecture: radios on USB, sdrbox gives each one a job, one dashboard controls them](img/architecture.svg)

## Principle: orchestrate, don't reinvent

Good receivers and decoders already exist. sdrbox does not do DSP itself. It
decides which program gets which device, starts and supervises that program,
watches health, and shows it all in one dashboard.

| Need | Existing software sdrbox drives |
| --- | --- |
| Listening, waterfall, many demodulators in a browser | OpenWebRX+ (Docker) |
| ADS-B | readsb / dump1090-fa; `sdrdsp adsb` on Windows, where neither runs |
| ISM sensors 433/868 MHz | rtl_433 |
| APRS, packet | Dire Wolf (fed by rtl_fm or `sdrdsp rx`), or the built-in APRS decoder in a [shared capture](shared-capture.md) |
| Pagers, misc | multimon-ng (fed the same way) |
| Ships (AIS) | AIS-catcher ([ais-acars.md](ais-acars.md)) |
| Aircraft messages (ACARS) | acarsdec with libacars |
| Satellites | SatDump (sdrbox records each pass and runs it afterwards) |
| Raw capture | `scripts/record-iq.sh` (SigMF) |
| Own receive chains, many channels per radio, slices of IQ | `sdrdsp` (GNU Radio, this repository) |
| Exploration, TX | SDR++, GNU Radio, PortaPack (device marked "free") |
| Device access | SoapySDR (one API for all four device families) |

## Pieces

```mermaid
flowchart LR
  subgraph USB
    RTL1[RTL-SDR V3]
    RTL2[NESDR]
    AIR[Airspy R2]
    BLD[bladeRF x115]
    HRF[HackRF]
  end
  INV[Inventory<br/>SoapySDR enumerate<br/>by serial] --> MGR
  CFG[stations.yaml<br/>device to job] --> MGR
  MGR[sdrbox daemon<br/>leases + supervisor] -->|start/stop| JOBS
  subgraph JOBS[Jobs]
    OWRX[OpenWebRX+<br/>generated device config]
    DEC[Decoders<br/>readsb, rtl_433, direwolf]
    REC[IQ recorder]
  end
  MGR --> HLT[Health probes<br/>presence, sample test, USB bus]
  MGR --> API[REST + WebSocket API]
  API --> UI[Dashboard<br/>port 8080]
  UI -. link .-> OWRX
```

1. **Inventory.** Lists devices through SoapySDR, keyed by serial number,
   so a re-plug never swaps two RTL sticks. A built-in simulated driver
   gives fake devices for tests and for running on a laptop.
2. **Stations file** (`/etc/sdrbox/stations.yaml`). One entry per job:
   which device (by serial), centre frequency, sample rate, gain, and what
   runs (`openwebrx`, `decoder`, `recorder`, `sdrdsp`, `free`).
3. **Lease manager.** One device, one owner. Moving a device from
   OpenWebRX+ to a decoder releases it from the first before starting the
   second. Marking a device `free` stops everything on it so SDR++ or a
   TX flowgraph can take it. Each take of a lease is a separate hold: an
   owner may take a radio it already holds, and the radio is free again once
   every hold is given back. A job, view or probe that ends late gives back
   only its own hold, so it cannot free the radio under a newer job or view
   with the same name.
4. **Supervisor.** Runs each job as a child process (or a container for
   OpenWebRX+), restarts it with backoff if it dies, keeps its log tail.
   Stopping sends SIGTERM, then SIGKILL after 5 s, and waits at most 2 s
   more for the child to exit. If a USB call is still stuck, the job stays
   in `stopping` and keeps its lease until the worker confirms exit.
   The TX guard refuses new sessions (HTTP 409) while a job is stopping.
   A failed new session restores receivers it already paused. At shutdown,
   the supervisor signals all jobs before waiting on shared deadlines.
   Optional [progress checks](station-health.md) follow live sample
   counts or ADS-B writer updates. [Linux station limits](station-limits.md)
   apply to the process tree of each configured job.
5. **OpenWebRX+ bridge** (`sdrbox/openwebrx.py`). Writes the `sdrs` section
   of OpenWebRX+'s settings for the devices assigned to it, then restarts
   the container; a device that leaves is removed live when sdrbox has an
   OpenWebRX+ login, and an addition waits for listeners to leave (up to
   10 minutes). OpenWebRX+ keeps doing the listening UI. Details:
   [openwebrx-devices.md](openwebrx-devices.md).
6. **Health.** Every few minutes: is the device on the bus, which USB
   controller it is on, and for idle devices a short sample read that
   checks for dropped samples. Results also go to the existing
   `/var/log/sdr-box/health.log`.
7. **API and dashboard.** FastAPI (Python). One page shell with tabs
   (Overview, Guide, Decoders, Tracking, Spectrum & RF, Ham radio, Lab, Fleet,
   System, Map, Point, Transmit; [dashboard.md](dashboard.md#pages)): the Overview has a card
   per device with its job, status, health and a menu, the decoded-messages
   feed and a link to OpenWebRX+; feature panels sit on the page of their
   theme.
8. **CLI.** `sdrbox status`, `sdrbox check`, `sdrbox doctor` and the other
   subcommands for SSH use; stations start and stop from the dashboard or
   its API (`POST /api/stations/<name>/start`).
9. **Message store** (`store.py`, a feature in `extensions.FEATURES`).
   Listens to the manager's `message` events (and `line` events, which
   small parsers turn into messages for Direwolf and multimon-ng) and
   writes each decode into SQLite: one `messages` table in WAL mode, one
   connection behind a lock, with kind (`adsb`, `ais`, `aprs`, `pager`,
   `ism`, `other`), ident and label in indexed columns, the full message as
   JSON, and an FTS5 index (LIKE when SQLite lacks FTS5). A poller reads
   readsb/dump1090 `aircraft.json` and stores new or changed aircraft. Old
   rows go after `retention_days`, or earlier when they take more room than `max_mb`
   (`logroom.py`). Messages of paired boxes (`fleetlog.py`) are in
   a second table, `box_messages`, with the name of the box; `box_log` holds how far
   each box's log was read. A query sees them only when it names a `box`, so no
   feature counts them as this box's reception. The places of the messages are in tables of
   their own (`places`, `box_places`), which `places.py` fills from the messages afterwards, in
   steps, so that storing one costs no more; triggers remove the place of a deleted message, and
   `placed` holds how far it came. API: `/api/messages`, `/stats`,
   `/export.csv`; CLI: `sdrbox messages`.
10. **Scheduler** (`scheduler.py`, `satpass.py`). Reads `schedules:` and
    `location:` from stations.yaml. Each entry is either cron-like (`at:
    weekdays 18:00`, `every 30m`) with a duration, or a list of satellites
    whose passes above `min_elevation` are predicted with `sgp4` (optional
    extra `sdrbox[sat]`) from CelesTrak OMM elements, cached for 12 h.
    Every few seconds it plans the next 24 h: overlapping runs on one
    device are settled by priority, then start time, and the losers are
    marked skipped with a reason. A due run starts its station (stopping
    whatever ran on the device) and remembers that station; at the end it
    stops its own and restarts the remembered one, unless someone changed
    the device meanwhile. The clock is injected, so tests step through
    time without waiting. API: `/api/schedule`,
    `/api/schedule/{name}/run-now`; CLI: `sdrbox schedule list`.
    **Who gets which radio** (`radioplan.py`) adds no second timetable: a
    booking is a run above all others in the same plan, and the panel shows that
    plan with who holds each radio now. `origin.py` carries who asked for a start
    (a person, another box, a schedule, a rule) down to the manager. The manager
    answers a start that would cut a run short with `RadioKept`: status 409 and
    the header `X-Sdrbox-Kept`, which `static/radioask.js` turns into a question.
    API: `/api/radioplan`; CLI: `sdrbox plan` ([radio-plan.md](radio-plan.md)).
    The manager's `run_finished` event tells the **satellite pictures**
    (`satpictures.py`) that a pass is recorded. One worker thread reduces the
    recording (`sdrdsp reduce`) and runs SatDump on it, both at the lowest
    priority, and keeps `pass.json` and the pictures in
    `SDR_DATA/satellites/`. API: `/api/satpictures`; CLI: `sdrbox satpictures`
    ([satellite-pictures.md](satellite-pictures.md)). Which signal a satellite sends on
    which frequency, and when, is in `weathersats.yaml` (`weathersats.py`): the
    scheduler, the decoder, the Point page and the panel **Weather satellites** share it.
    API: `/api/weathersats`; CLI: `sdrbox weathersats`
    ([weather-satellites.md](weather-satellites.md)).
    A schedule with `satellites: amateur` takes them from the list in
    `satellites.yaml` (`satcatalog.py`). The **pass planner** (`satplan.py`)
    rates every pass, the scheduler takes the best ones and tunes the station
    for each. `satsignals.py` then has `sdrdsp downlink` take the Doppler shift
    off the recording and decode it, in the same worker thread. `sdrdsp doppler`
    measures every moving signal in the recording, and `satdoppler.py` compares
    them with the orbits of all satellites that were up. API:
    `/api/satplan`; CLI: `sdrbox satplan`
    ([amateur-satellites.md](amateur-satellites.md)).
11. **Metrics** (`metrics.py`). Subscribes to `line` and `message` events,
    counts dropped-sample lines per station, follows the kernel log for USB
    errors, and adds health checks (new drops, USB errors, low disk) through
    `manager.health_checks`. `GET /metrics` renders everything in the
    Prometheus text format. Details: [monitoring.md](monitoring.md).
12. **Power** (`power.py`). Runs uhubctl for devices with `power: {hub,
    port}`; with `--auto-power-cycle` a watcher cycles a radio whose station
    failed or that vanished while in use, then restarts the station, within a
    cooldown and a daily cap.
13. **TX guard** (`txguard.py`). Stations never transmit; `sdrdsp
    tx-test` calls `POST /api/tx/begin` before keying up. The guard works out
    each station's RF range (decoder frequency and rate, OpenWebRX+ profile
    bands), stops the running ones within `guard` of the TX frequency plus
    those listed, frees the transmitting radio, and restarts them on `POST
    /api/tx/end` or after `max_seconds`. The TX page (`txconsole.py`, off
    unless `serve --allow-tx`, a token and `licence: callsign`) runs `sdrdsp
    tx-test` as a separate supervised process through the same guard, holds
    the radio's lease meanwhile, and logs every step
    ([transmit.md](transmit.md)). A beacon (`txbeacon.py`, off unless
    `tx_console: beacon`) repeats one confirmed request the same way: each
    transmission is checked, guarded and logged like a new one.
    `gpsplace.py` keeps the last GPS fix next to the saved position. sdrdsp
    (`gpsfix.py`) compares the two before and while anything transmits.
14. **Regions** (`regions.py`, data in `sdrbox/regions/*.yaml` and
    `/etc/sdrbox/regions/`). Adds region profiles to the OpenWebRX+
    catalogue (`openwebrx.section_for`), and serves notes and presets.
    `regions.plan` picks the band plan of the ITU region; the quick starts,
    the survey and the Ham info panel ask it too. It never touches TX
    limits. Details: [regions.md](regions.md).
15. **Bench and backup** (`bench.py`, `backup.py`). CLI-only: `sdrbox bench`
    runs `sdrdsp bench` per radio and judges the numbers
    ([bringup.md](bringup.md)); `sdrbox backup`/`restore` archive the
    configuration ([security.md](security.md#backups)).
16. **ADS-B and RTL serials** (`adsb.py`, `rtlserial.py`, `rtleeprom.py`).
    CLI-only: `sdrbox adsb env` writes the tar1090 map's settings from the
    stations file (position stays out of git); `sdrbox rtl-serial` lists and
    rewrites RTL stick serials, `sdrbox rtl-eeprom` reads, backs up and sets
    the rest of the EEPROM (bias-tee flag). readsb itself is an ordinary decoder station that
    serves Beast on 30005 ([adsb.md](adsb.md)). Devices may be marked
    `clock: external` (10 MHz reference); `bench` then checks the lock.

17. **Field tests** (`fieldtests.py`, list in `fieldtests.yaml`). What was tried on real
    radios, one test for each GitHub issue, in a panel of the Guide page and as `sdrbox
    fieldtests`. Results of the box are kept in `fieldtests.json` and sent nowhere.
    `scripts/ci/field_tests.py` compares the list with the issues, outside of the box
    ([field-tests.md](field-tests.md#how-the-list-stays-true)).

### Which radio runs which decoder

| Decoder | RTL-SDR | Airspy | HackRF | bladeRF | Radio on an edge node |
| --- | --- | --- | --- | --- | --- |
| readsb (ADS-B) | readsb's RTL driver | airspy_adsb into readsb | readsb's HackRF driver | Nuand's ADS-B FPGA into readsb | no: run it on the node |
| dump1090 | yes | no (use readsb) | no (use readsb) | no (use readsb) | no |
| rtl_433 | its RTL driver | `sdrdsp iq` slice | `sdrdsp iq` slice | `sdrdsp iq` slice | RTL-SDR: SoapyRemote, others: `sdrdsp iq` over it |
| direwolf (APRS) | rtl_fm | `sdrdsp rx` NBFM | `sdrdsp rx` NBFM | `sdrdsp rx` NBFM | `sdrdsp rx` over SoapyRemote |
| multimon (pagers) | rtl_fm | `sdrdsp rx` NBFM | `sdrdsp rx` NBFM | `sdrdsp rx` NBFM | `sdrdsp rx` over SoapyRemote |
| ais-catcher (AIS) | its RTL driver | its Airspy driver | its HackRF driver | `sdrdsp iq` slice | `sdrdsp iq` over SoapyRemote |
| acarsdec (ACARS) | its RTL driver | its Airspy driver | `sdrdsp iq` slice | `sdrdsp iq` slice | `sdrdsp iq` over SoapyRemote |
| recorder | record-iq.sh | record-iq.sh | record-iq.sh | record-iq.sh | no: use `run: sdrdsp`, `command: record` |

On Windows readsb and dump1090 stations run `sdrdsp adsb` on all four radios, and
over SoapyRemote too ([windows.md](windows.md#aircraft)). Recorder stations run
`sdrdsp record` there.

For Dire Wolf and multimon-ng on anything but a local RTL stick (or an RTL
stick behind an upconverter, `offset:`), sdrbox runs
`sdrdsp rx <radio> <freq> nbfm --out fd:3:<rate> | decoder`: the same audio
rtl_fm would give, 48 kHz for Dire Wolf and 22050 Hz for multimon-ng. This
needs the `sdrdsp` package (GNU Radio); the job says so in its log when it is
missing. On those radios `rate:` is the radio's sample rate (default
2.5 MS/s on an Airspy R2, 2 MS/s on a HackRF or bladeRF), `gain:` its gain, and
HackRF, bladeRF and remote RTL sticks tune 250 kHz off the channel so their
DC spike stays out of it (`center:` to choose another tuning). The same
`sdrdsp rx` reads `source: file:<rec>.sigmf-meta` to replay a recording into
the station's decoder. AIS-catcher and acarsdec get raw IQ instead, a slice
of the band from `sdrdsp iq` ([ais-acars.md](ais-acars.md)).

rtl_433 looks for pulses in the level of everything it is given. All 2 to
2.5 MHz of an Airspy or a HackRF hold ten times the noise of the 250 kHz it gets
from an RTL-SDR, so these radios give it a 250 kHz slice too. On made-up
sensors it then decoded signals 12 dB weaker, for about the same CPU time. On
real radios the slice heard 155 messages in six minutes on an Airspy R2 where
the whole band gave 72, and 87 in 12 minutes on a HackRF One where it gave 10 in
six. Two cases keep the wide view: a station with `rate:` (`rate: 2.5M` hears sensors
spread over the whole band), and a computer without GNU Radio, where rtl_433
opens the radio itself and the log says so. On a HackRF avoid both: the constant at its
centre, 25 dB above the noise of the slice at LNA 32 and VGA 32, then lies in the band
rtl_433 listens to. Right on it a HackRF One heard 2 messages in 85 seconds, and 9 to 12
from beside it, where the slice is taken
([measured](https://github.com/fantuznet/SDR-revival/issues/268)). On Windows the
samples reach rtl_433 and AIS-catcher through a named pipe
([windows.md](windows.md#samples-for-the-decoders)).

The dashboard's station editor checks this table when a station is saved:
a decoder the radio cannot run is refused with the reason, before the file
changes.

## sdrdsp jobs

`run: sdrdsp` stations run this repository's GNU Radio receiver as a
supervised job, `python3 -m sdrdsp rx|record|multi`, the signal hunter
`python3 -m sdrdsp gadget hunt` ([gadgets.md](gadgets.md#signal-hunter)) or
a live experiment `python3 -m sdrdsp invent live`
([inventions.md](inventions.md#live-input-sdrdsp-invent-live))
(`sdrbox/sdrdsp_jobs.py` builds the command line):

```yaml
watch-2m:  {device: nesdr, run: sdrdsp, command: rx, freq: 145.5M, mode: nbfm,
            squelch: -45, events: signal}
meteor-iq: {device: airspy, run: sdrdsp, command: record, freq: 137.9M, rate: 2.5M,
            channel: 200k, seconds: 900}
replay:    {device: nesdr, run: sdrdsp, command: rx, freq: 145.25M, mode: nbfm,
            events: morse, source: file:recordings/cw.sigmf-meta}
hunter:    {device: nesdr, run: sdrdsp, command: hunt, band: 868, threshold: 12}
```

- The device spec (`rtlsdr:serial=...`), rate, gain, the converter `offset`
  (`--upconverter`) and the device `options` (`--setting xb200=auto`) come
  from the matched device; recordings and WAV files go under the data
  directory (`/srv/sdr/recordings/<station>/`, `/srv/sdr/audio/<station>/`).
- `mode: wbfm` takes the treble of broadcast FM from the country (50 or 75 µs,
  [regions.md](regions.md#broadcast-fm-treble)). `deemphasis: 50` or `75`
  on the station wins.
- `source: file:<path>.sigmf-meta` replaces the radio with a recording
  (relative to the data directory). sdrbox still holds the station's device.
- An inline [shared capture](shared-capture.md) uses `command: multi`
  with a `channels` list. One station holds one receiver and each channel
  can report signal activity, Morse or APRS to the feed. In the separate
  `receivers.toml` mode, the operator must keep any additional receivers
  free of other jobs.
- A Linux [edge IQ station](edge-iq.md) sends one fixed receive channel
  to a dedicated local reader, which can connect through restricted SSH.
  The reader cannot retune the radio.
- Continuous `rx` and `multi` jobs restart on exit. Recordings, file
  replays, timed inline groups and edge IQ transfers end on their own.
- With `--events`, sdrdsp prints one JSON object per line: signal open/close
  with level and duration, decoded Morse text, recording start/done. The
  supervisor already turns JSON lines into decoded messages, so these reach
  the dashboard feed (and any message store) like rtl_433's output.
- The interpreter and the checkout default to `python3` and this
  repository; `SDRBOX_SDRDSP_PYTHON` and `SDRBOX_SDRDSP_DIR` change them (the
  interpreter must have GNU Radio, which a venv usually does not).
- **Never transmit.** The allowed station commands are `rx`, `record`,
  `multi`, `edge-iq`, `hunt` and `invent` (always `invent live`, receive
  only). A station
  with `command: tx-test` (or any TX command, or a TX word in `args`) fails
  validation when the stations file loads, and the final command line is
  checked again before it runs, so a station built in code is refused too.

The end-to-end test `tests/test_sdrbox_sdrdsp.py` (GNU Radio CI job) makes a
recording of a carrier keyed in Morse with `sdrdsp testsignal --morse`, runs
a `run: sdrdsp` station on it through sdrbox's Manager and Supervisor, and
checks that the decoded text, and in another run each key-down as a signal
event, arrive in the manager's feed. A second fixture combines two
frequencies in one recording and checks that the controller receives
Morse and APRS messages with the correct channel labels.

## Example stations.yaml

```yaml
devices:
  rtl-v3:   {match: {driver: rtlsdr, serial: "00000001"}}
  nesdr:    {match: {driver: rtlsdr, serial: "00000002"}}
  airspy:   {match: {driver: airspy}}
  bladerf:  {match: {driver: bladerf}}  # XB-200 is opt-in, see docs/bladerf.md
  hackrf:   {match: {driver: hackrf}}

stations:
  adsb:     {device: rtl-v3,  run: decoder, decoder: readsb, freq: 1090M, rate: 2.4M}
  ism:      {device: nesdr,   run: decoder, decoder: rtl_433, freq: 433.92M}
  wide:     {device: airspy,  run: openwebrx, profiles: [all]}
  vhf-uhf:  {device: bladerf, run: openwebrx, profiles: [ham, satellite]}
  explore:  {device: hackrf,  run: free}
```

## Delivery and qualification state

Delivery and physical qualification are separate. A row marked implemented
has code and repeatable automated evidence; it is not automatically qualified
for every radio, driver, operating system and USB topology.

| Area | Delivery state | Current evidence and remaining work |
| --- | --- | --- |
| Inventory, configuration, leases, supervisor and health | implemented | unit/property tests with simulated devices and fake jobs; complete the per-radio and all-radio bring-up records |
| REST API, event stream and dashboard | implemented | API and browser tests in simulated mode; continue real long-running operator use |
| Decoder, recorder and `sdrdsp` jobs | implemented | synthetic/recorded end-to-end tests, including TX refusal for station jobs; qualify each physical device path |
| OpenWebRX+ bridge | implemented | configuration/merge tests and initial RTL-SDR/Airspy operation; listener continuity and device-specific endurance remain tracked issues |
| SQLite message store and schedules | implemented | concurrent-store, fake-clock and fixture-orbit tests; qualify unattended retention and scheduled physical captures |
| Debian/Ubuntu packaging and system integration | implemented | clean install, upgrade and purge in CI containers; maintain dated workstation records |
| Live, Raspberry Pi and Windows distributions | built and smoke-tested | CI build/configuration tests; physical boot and real-radio records remain incomplete |
| GNU Radio examples and Lab features | implemented by feature | simulated or recorded evidence varies; each feature must state its own input and qualification level |

The current cross-platform snapshot, evidence definitions and physical record
template are in [support-levels.md](support-levels.md). Hardware acceptance is
tracked by the
[bring-up milestone](https://github.com/fantuznet/SDR-revival/milestone/1),
not by this architecture page.

## Not in scope

- Stations never transmit: `sdrdsp tx-test` is refused as a station
  command. TX is by hand (SDR++, GNU Radio, PortaPack, `sdrdsp tx-test`) or
  from the TX page, one supervised transmission at a time
  ([transmit.md](transmit.md)).
- No DSP inside sdrbox. Receive chains run in separate sdrdsp processes.
