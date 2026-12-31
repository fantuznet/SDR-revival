# Monitoring: dropped samples, USB errors, metrics, power cycling

`sdrbox serve` watches more than whether a job runs. This page lists what it
measures, where it shows up and how to act on it.

## Receiver diagnostics

In **Overview → Receiver diagnostics**, select **Read snapshot**. The
dashboard combines the current inventory and lease state with cached
clock observations, calibration and station counters. It never opens a
receiver or queries the clock. Request another snapshot to compare results.

| Observation | What to check next |
| --- | --- |
| Unavailable, unresponsive or busy | Check the inventory and existing station or reservation before trying to use the radio. USB error lines apply to the whole computer. An unavailable kernel monitor leaves the count unknown. |
| Reference lost, local crystal or input signal only | Check the age of the last idle probe and the expected source. Compare the receiver with the GPS and PLL flags on the reference. A locked reference alone cannot establish channel alignment. |
| Overflow reports rising between snapshots | Check the configured sample rate, USB bus load and other jobs. A report can cover multiple lost samples. |
| No messages | Check the progress watch, restarts and stall count. A quiet band can produce no messages even while samples arrive. |
| Missing program, progress timeout or resource limit | Inspect the failed station's log. For a scheduled recording, follow [the pass history](satellite-pictures.md#scheduled-pass-diagnostics). |

Overflow reports and messages are station totals across launches since
service start. Restarts and stalls belong to the current job. A blank
probe or calibration can mean the receiver changed, no result is cached,
or a probe is in progress. Simulated inventory is labelled.

`GET /api/system/receivers` is a local dashboard view containing names.
Use the separate System hardware download when preparing a report to
share. It omits receiver and station names. Both views use the same two
response slots and 64 KiB limit. The snapshot includes up to 32 receivers,
and checks the first 256 configured stations for previous failures.
A partial inventory is labelled.

### Guided setup

After **Read snapshot**, open **Guided setup** on a receiver. Both questions
start at **Not sure**. Trace the clock and antenna cables separately, then
choose what is connected. The advice changes as you answer.

- **Clock** — Compare the wiring with the configured expectation. Use
  [Clock reference](clock-reference.md) to check a supported idle receiver,
  or [Calibration](calibration.md) to measure frequency error. A connected
  cable cannot prove lock. Even a shared reference leaves sample timing
  and phase to be verified.
- **Converter** — For a direct input, check its tuning range. For an HF
  upconverter, check the local oscillator and use **Ham radio → HF listening**
  to plan the dial frequency. A SpyVerter with a 120 MHz oscillator puts
  7.1 MHz at 127.1 MHz. Apply the offset only once.
- **Downconverter or LNB** — Use the [offline converter](rf-frontend.md#plan-a-receive-frequency-offline)
  with the active oscillator. Keep the receiver [bias tee](bias-tee.md)
  off for an LNB and isolate its supply with a DC block toward the radio.
  A power request in the snapshot is a setting. Only a measurement can
  establish the actual voltage.

Answers are notes for the configured receiver on this page. They survive
another snapshot with the same receiver name and driver. Choose **Clear
answers** after swapping hardware. Removing the receiver from the snapshot
or reloading the page also clears its answers. Answering sends no requests,
changes no settings and supplies no power.

## What is watched

| Signal | Source | Health check | Metric |
| --- | --- | --- | --- |
| [Dropped samples](#lost-samples) | job output such as `O`, `overflow`, `lost N samples`, `async read failed`, and the rows of the live spectrum (as `spectrum view`) | WARN for each station with new drops | `sdrbox_stream_overflows_total{station}` |
| USB errors | the kernel log (`journalctl -k -f`): resets, disconnects, xHCI errors, over-current. libbladeRF resets a bladeRF each time a program opens it, so those resets do not count | WARN with the last kernel line | `sdrbox_usb_errors_total` |
| Free disk | the data folder (`SDR_DATA`, `/srv/sdr` by default) | WARN below what `sdrbox clean` keeps free (`MIN_FREE_GB`, 20 GB, at most 15 % of a small disk) or below `--min-free-gb` when given, FAIL below a quarter of it | `sdrbox_disk_free_bytes` |
| Names | the stations file | WARN `name` for a [name that something cannot use](../sdrbox/README.md#names) | |
| Message log size | the message database, once a minute | WARN `message log size` from 60 % of [its limit](../sdrbox/README.md#how-large-it-may-get), when it will be reached | |
| Message log | writing to the message database | WARN `message log` while decodes wait in memory because another program holds the database or the disk is full, and for an hour after some could not be stored | |
| Message log file | the message database, all the time; a damaged one is set aside | FAIL `message log` while [messages are only in memory](troubleshooting.md#a-damaged-message-log), WARN for a week after a damaged file was set aside, and while the clock is far ahead | |
| Parts of sdrbox | whether each one started, and its work in the background | FAIL with the name of a part that is off, WARN for [work that fails](maintenance.md#when-something-breaks) | |
| Stations file | whether the box runs with it | FAIL `stations file` while it runs with [the last one that worked](maintenance.md#a-damaged-stations-file) | |
| Job CPU and memory | `/proc`, the job's whole process group | | `sdrbox_job_cpu_seconds_total`, `sdrbox_job_memory_bytes` |
| Temperature | hottest sensor in `/sys/class/thermal` and `hwmon` | | `sdrbox_temperature_celsius` |
| NVIDIA GPU | `nvidia-smi` every 15 s, when NVIDIA's driver is installed ([nvidia.md](nvidia.md)) | WARN from 83 °C, FAIL from 92 °C; WARN when 95% of its memory is used | `sdrbox_gpu_info{model,driver}`, `sdrbox_gpu_temperature_celsius`, `sdrbox_gpu_utilization_ratio`, `sdrbox_gpu_memory_used_bytes`, `sdrbox_gpu_memory_total_bytes`, `sdrbox_gpu_clock_hertz`, `sdrbox_gpu_pstate`, power and fan where the card reports them |
| Antenna | the [3D reception map](reception-3d.md#over-time): level at the same distance and area heard, per day | WARN when the last two days are 3 dB weaker or the area shrank below 60 % | |
| Radios and stations | the manager | present / job state (as before) | `sdrbox_device_present`, `sdrbox_station_up`, `sdrbox_station_restarts_total`, `sdrbox_messages_total` |

The health checks run with the others (every 5 minutes, and `POST
/api/health`), land in the dashboard's health panel and in
`/var/log/sdr-box/health.log`. The service user reads the kernel log through
the `systemd-journal` group (set in `sdrbox.service`). Turn the kernel watch
off with `--kernel-log-cmd ''`, everything with `--no-metrics`. To be told
about problems instead of looking, and for the disk cleanup that runs by
itself, see [maintenance.md](maintenance.md).
`sdrbox gpu status` prints the GPU numbers by hand, and `sdrbox tune` checks
the system limits the box relies on ([system-tuning.md](system-tuning.md)).

## Lost samples

A radio sends at its sample rate and waits for nobody. When the computer or
the USB link cannot keep up, samples are thrown away and the next ones follow
without a seam. The picture and the decoder look normal, but a short signal can
be missing. Two signs tell, and they have the same names in every place:

- `overflows`: how often the radio's driver reported lost samples.
- `lost_s`: the seconds of signal that never came, measured with the clock.
  Results carry it only once something was lost.

Any number above 0 means that signal is missing. What helps, in this order: a
lower sample rate, another USB port (on the computer itself, not on a hub, and
not beside another busy radio), less work for the computer. More under
[streams drop when several radios run together](troubleshooting.md#streams-drop-when-several-radios-run-together).

### Where it is reported

| Tool | Where |
| --- | --- |
| Live spectrum, dashboard and kiosk | a line above the picture with how often, since when and how much, and an orange mark in the waterfall ([dashboard](dashboard.md#live-spectrum)) |
| `sdrdsp spectrum` | each row of a radio: `overflows`, and after a loss `lost_s`, `lost_first_t`, `lost_last_t` (on the clock of `t`) |
| `/api/status` and `/api/spectrum` | each running view: `overflows`, and after a loss `lost_s`, `lost_since`, `lost_last` (seconds since 1970). `metrics.overflows` in the status counts for each station and for `spectrum view` |
| `sdrdsp netwatch` | `overflows` in each JSON line. It counts only losses inside the decoded blocks, and has no `lost_s`, because the radio is retuned all the time. sdrbox takes this count and not the `O` marks: a mark from between two blocks costs nothing |
| `sdrdsp invent live` | `overflows` and `lost_s` in each update from a radio's IQ, and `blocks_left_out`, the blocks that a slow analysis did not get to. The Invent, TETRA, DMR and FM stations panels show all three. ADS-B lines keep the format other programs read, so there it is on stderr only |
| `sdrdsp record` | the `done` event, and `sdrbox:overflows` and `sdrbox:lost_s` in the recording's metadata if something was lost |
| `sdr-record`, and stations with `run: recorder` (on Windows those are `sdrdsp record`) | `sdrbox:lost_s` in the metadata, and `sdrbox:overflows` where the program tells it. A warning from 0.1 s on ([below](#recordings-by-sdr-record)) |
| `sdrdsp invent run` | on a recording whose metadata names a loss: a warning, and `overflows` and `lost_s` in the result of `fm-stations` |
| `sdrdsp autotune` | `overflows` in the result, and a warning |
| `sdrdsp bench` | `overflows`, and `lost_s` if signal is missing; `sdrbox bench` fails on both |
| `sdrdsp tdoa` | no result: behind a gap every time is wrong, so it is an error |
| `sdrdsp listen` | no answer: somebody can have sent in the gap, so it is an error and never "free" |

Every sdrdsp tool that reads a radio also says it on stderr, at most every 10
seconds, for example `sdrdsp: lost samples: 3 overflows, about 0.8 s of signal
missing since the start. A lower sample rate or another USB port helps.`
sdrbox counts that line. The programs of others, such as rtl_433, only leave the
driver's `O` marks. sdrbox counts those too, and takes them off the front of a
line so that a decode behind them is not lost.

A recording and a simulated radio lose nothing, so their rows have no
`overflows`. That is not the same as `"overflows": 0`, which is a radio whose
driver reported nothing.

### What one overflow means

It is an event, never a number of samples. One report covers all that was lost
since the last read, and each driver does it in its own way. This is from their
source code, not from tests on radios:

| Driver | What one overflow stands for | What it does not report |
| --- | --- | --- |
| SoapyRTLSDR (RTL-SDR) | its queue of 15 buffers was full. All 15 are thrown away at once: about 2 million samples, 0.8 s at 2.4 MS/s, and more if the program stayed away longer | losses inside the stick or on the USB bus |
| SoapyAirspy | the same with 8 buffers of 65,536 samples: about 0.05 s at 10 MS/s | samples that libairspy itself dropped. It counts them, and SoapyAirspy does not read that count |
| SoapyHackRF | the oldest buffers were overwritten: one or more of 131,072 samples, 6.5 ms each at 20 MS/s | the shortfalls that the HackRF's firmware counts |
| SoapyBladeRF | the hardware's time stamps jumped. An FPGA image with a wrong counter reports it without a loss ([firmware](firmware.md)) | |
| SoapyRemote (a radio on another computer) | what the driver on the other side reported | datagrams lost in the network: it prints an `S` and goes on |

So 3 overflows of an RTL-SDR can be 2.5 s of signal, and 3 of a HackRF 20 ms.
Compare `lost_s`, not `overflows`, between radios. rtl_433 prints its own `O`
next to the driver's, so its station can count one loss twice.

### What the clock adds, and what it cannot see

sdrdsp compares the samples that came with the time that went by. The delay
goes up and down with every buffer, and a program that was late catches up, so
it looks at the shortest delay of every 5 seconds: only a loss raises that for
good. This measures the length of a reported loss, and it finds a loss that the
driver kept quiet about. The page then says "the radio's driver did not report
it".

- A quiet loss shows up after 5 to 10 seconds. It is seen only if more than
  50 ms, or two buffers of 131,072 samples where that is longer, went missing
  within 5 seconds: 0.11 s at 2.4 MS/s.
- Less than that adds up while more than 0.1 % of the signal goes: one buffer
  of 6.5 ms every 3 seconds, for example, is reported after one to two minutes.
  A single small loss, or rarer ones, go unseen, because a clock that the system
  is setting right looks the same.
- `lost_s` can be some hundredths of a second off.
- It cannot say what was lost, only when: on a page the minute, in a row the
  second.
- A radio that always sends more slowly than its set rate looks like steady
  quiet losses.
- `sdrdsp netwatch`, `autotune` and `noisemap` go by the driver's word alone.
- `sdrdsp calibrate dab` leaves out the DAB frames behind a gap. When too few are
  left it measures once more, and its result has `lost_s` when signal was missing.

`sdrdsp tdoa`, `listen` and `bench` need a finer answer for a short time, so
they look at every read. A gap counts from 5 ms on, plus 0.2 ms for every second
of the capture because clocks differ. That is less than the shortest buffer
SoapyAirspy can drop (6.5 ms at 10 MS/s). A capture that ends late is not
refused at once: they read on for up to a second, and if the samples were only
waiting, nothing is missing. The time that a radio takes to start does not count.

Drivers that give time stamps (SoapyRTLSDR and SoapyBladeRF, also through
SoapyRemote) show more: a jump of more than two samples is a gap, so a single datagram
lost in the network is found. For an Airspy or HackRF on another computer there
are no time stamps, and a lost datagram there (0.1 ms or so) goes unseen. A
stamp of an RTL-SDR counts what the driver dropped, not what USB lost, and
that only the clock can show.

### Recordings by `sdr-record`

`sdr-record` starts the radio's own program. All four write as many samples as
they were asked for, so a gap does not show in the size of the file: the
recording only takes longer. What they say about a loss, from their source code:

| Program | What it says |
| --- | --- |
| `rtl_sdr` | nothing |
| `airspy_rx` | nothing, although libairspy counts the buffers it dropped |
| `hackrf_transfer` | with `-B`, how often the HackRF's own buffer ran over. It cannot see a loss in the computer |
| `bladeRF-cli` | `RX overrun` for each one, but only with `-v debug` |

`sdr-record` asks for both, keeps the count as `sdrbox:overflows` and leaves
these lines out of its output. The seconds come from the clock: it compares the
growing file with the time, in the same way as above. It sees a single gap from
0.05 s on, or from two buffers where that is longer (0.11 s at 2.4 MS/s). Smaller
gaps show once they add up to more than that and 0.2 ms for each second of the
recording, because the radio's clock can be off by as much. A gap in the last
second can go unseen.

It warns from 0.1 s on. That is about the shortest message people record for (a
frame of a Meteor weather satellite takes 0.11 s), so such a gap can have
swallowed a whole one. A recording that ends early is a warning of its own, with
the seconds that were not recorded.

All of this was tested with made-up drivers that lose a known number of samples,
with and without a report. No radio took part.

## Radio history

The counters above begin at zero with each start of sdrbox. The panel **Radio
history** on the System page keeps them, and shows each radio over the last day,
7, 30 or 90 days on one time axis:

| Row | What it shows | From |
| --- | --- | --- |
| In use | the station that ran, or a line while the radio was idle. Blank: sdrbox did not run | each start and stop, and the health check |
| Out of use | how much of the time the radio was not on USB, did not answer, or its station had given up | the health check, every 5 minutes |
| Lost samples | how often [samples were lost](#lost-samples), in stations and in the live spectrum | the counters |
| USB errors | resets, disconnects and other errors in the kernel log | the counters |
| Restarts | sdrbox started a station again after it stopped by itself | the counters |
| Clock, ppm | what each [calibration](calibration.md) and GPS check measured | the calibration log |

Rows with nothing in them are left out. Point at a moment, tap it, or use the
arrow keys, and every radio says what it did then. **What went wrong, as a list**
has the same as text.

How to read it:

- **Lost samples and USB errors at the same time**: a cable, a hub or its power.
  Try another cable and a port on the computer itself.
- **Lost samples alone**: the computer was busy or the sample rate is high. See
  which stations ran on the other radios at that moment.
- **Several radios with USB errors at the same moment**: what they share, so the
  hub, its power supply or the computer's USB controller.
- **A clock error that goes up and down with the day**: temperature. RTL-SDR
  sticks do this most. A radio on an external clock should stay flat, and a step
  there means that it lost its reference.
- **Out of use without USB errors**: the station's program or its settings, not
  the cable. The station's log says more.

What it cannot tell:

- An absence shorter than the health check's 5 minutes can go unseen. Its USB
  disconnect is counted all the same.
- A USB error counts for a radio when the kernel names the port that the radio is
  on, or a hub before it. The others are named above the chart, as errors that
  belong to none of the radios.
- Without the kernel log, or with `--no-metrics`, the panel says that USB errors
  or lost samples are not counted. An empty row is then not good news.
- It asks nothing of a radio, so a clock error appears only when something
  measured it.

The history is in `radiohistory.db` beside the messages, for 90 days, and is part
of the [backup](security.md#backups). Measured with 5 made-up radios it takes about 0.1 MB
a month, and 0.4 MB when each radio changes its station 40 times a day and loses
samples in 5 % of the time, plus up to 4 MB for SQLite's own log. A power cut
loses at most the last 15 minutes of what a radio did. Simulated radios keep
their history only in memory, and the demo shows a made-up one that says so.

`GET /api/radiohistory?days=1|7|30|90` gives the same as JSON. `radios` has for
each one `columns` (what it did, in seconds per `step_s`), `counts` (`lost`,
`usb-reset`, `usb-gone`, `usb-error`, `restarts` as `[column, number]`), `clock`
(`[time, ppm, …]`), and `known_s`, `away_s` and `failed_s`. `events` is the list,
newest first.

## Prometheus and Grafana

`GET /metrics` serves the Prometheus text format. It needs the same login as
the API: give Prometheus the dashboard token as a bearer token.

```yaml
# prometheus.yml
scrape_configs:
  - job_name: sdrbox
    scrape_interval: 30s
    scheme: https                       # the packaged service; plain http for a hand-started one
    tls_config:
      ca_file: /etc/prometheus/sdrbox.crt              # copy of /etc/sdrbox/tls/server.crt
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/sdrbox.token   # copy of /etc/sdrbox/token
    static_configs:
      - targets: ["sdrbox.local:8080"]
```

Useful alerts:

```yaml
- alert: SdrDroppedSamples
  expr: increase(sdrbox_stream_overflows_total[10m]) > 0
- alert: SdrUsbErrors
  expr: increase(sdrbox_usb_errors_total[10m]) > 0
- alert: SdrRadioMissing
  expr: sdrbox_device_present == 0
- alert: SdrDiskLow
  expr: sdrbox_disk_free_bytes < 20e9
- alert: SdrBoxDown                     # a paired box (docs/fleet.md)
  expr: sdrbox_fleet_box_up == 0
  for: 2m
```

## Power cycling a hung radio

RTL sticks in particular can stop answering after hours and come back only
after being unplugged. With a USB hub whose ports can be switched (see
[uhubctl's list](https://github.com/mvp/uhubctl#compatible-usb-hubs)), sdrbox
does the unplugging.

1. `sudo uhubctl` lists hubs, ports and what is plugged where.
2. Add the location to the device in the stations file:

   ```yaml
   devices:
     rtl-v3: {match: {driver: rtlsdr, serial: "00000001"}, power: {hub: "1-1", port: 2}}
   ```

3. Try it: `sdrbox power-cycle rtl-v3 --dry-run`, then without `--dry-run`.
4. Let sdrbox do it: add `--auto-power-cycle` to `SDRBOX_ARGS` in
   `/etc/default/sdrbox`. When a station on that radio gives up (failed), or
   the radio drops off the bus while a station uses it, sdrbox cycles the
   port once, waits for the radio and starts the station again. It waits
   `--power-cooldown` (10 minutes) between cycles and stops after
   `--power-max-per-day` (6), so a dead radio is reported, not cycled
   forever.

The udev rule from this repository lets group plugdev switch port power, so
sdrbox does not need root. Each cycle is shown in the dashboard feed and
under `power` in `/api/status`; `POST /api/devices/<name>/power-cycle` does
one by hand.
