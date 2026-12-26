# Capture workbench: record, replay, compare

A packet analyser for radio, inside sdrbox. Record a band once and play it
back through any station's decoder as often as you like. Every live session
and every replay is kept as a *run* with its decodes, and two runs can be
put side by side: two radios on the same band, two antennas, or the same
recording with two settings.

```text
 radio ──► station (live run) ──────────────► decodes ──┐
   │                                                    │
   └──► sdrdsp record ──► capture (SigMF) ──► replay ──►├──► compare two runs
                          + metadata          (run)     │    dashboard: Captures, Runs
                          + annotations ◄── annotate ◄──┘
```

| Word | What it is |
| --- | --- |
| capture | A SigMF recording (`x.sigmf-meta` + `x.sigmf-data`) under `/srv/sdr/recordings/`, made by an `sdrdsp record` station, `sdr-record`, or any SigMF tool. |
| run | One session of a station and everything it decoded. *Live*: each start of a station on its radio. *Replay*: the station fed from a capture. |
| annotation | A decode written back into the capture's SigMF file, with its time and frequency, so Inspectrum, SigMF tools and the dashboard show it in place. |

![A synthetic 2 m scene as the waterfall shows it: CW, APRS, a tone, a carrier, a wideband burst](img/demo-signals.png)

The [demo website](https://fantuznet.github.io/SDR-revival/signals.html)
scrolls this scene live, and its
[dashboard replay](https://fantuznet.github.io/SDR-revival/dashboard/) has
the Captures and Runs panels ([how it is built](demo-site.md)).

## Metadata in each recording

`sdrdsp record` (and every `run: sdrdsp, command: record` station) writes the
standard SigMF fields plus an `sdrbox:` namespace, declared in
`core:extensions` so other tools may ignore it:

| Field | Example |
| --- | --- |
| `sdrbox:station`, `sdrbox:device`, `sdrbox:serial`, `sdrbox:label` | `meteor-iq`, `airspy`, `a74068c82f531693` |
| `sdrbox:driver`, `sdrbox:gain_db`, `sdrbox:ppm`, `sdrbox:settings`, `sdrbox:upconverter_hz` | how the radio was set |
| `sdrbox:clock` | `external` when the radio runs from the 10 MHz reference |
| `sdrbox:source_rate`, `sdrbox:channel_hz` | radio rate, and the slice kept with `--channel` |
| `sdrbox:host`, `sdrbox:os`, `sdrbox:kernel`, `sdrbox:arch` | the machine that recorded |
| `sdrbox:sdrbox`, `sdrbox:sdrdsp_gnuradio` | software versions |
| `sdrbox:antenna` | from the station's `antenna:` key, when set |

Add your own with `--meta key=value` on `sdrdsp record` (saved as
`sdrbox:key`).

## Replay

```sh
sdrbox captures list                                # id, start, frequency, rate, length
sdrbox captures show <capture>.sigmf-meta           # one capture's metadata and annotations
sdrbox captures show 3f2a9c01b7d4                   # the same, by the id the list prints
sdrbox replay /srv/sdr/recordings/meteor-iq/2026…sigmf-meta --station aprs
sdrbox replay <capture> --station watch-2m --realtime
```

The replay uses the station's own settings and decoder, but the recording
instead of the radio. No radio is opened, so a replay runs next to live
stations. By default it runs as fast as the CPU allows; `--realtime` plays
the recording at its own speed. The station's frequency has to be inside
the recording.

`show`, `replay` and `annotate` take a path or an id from `captures list`.
An id is looked up in the same folders as the list: `recordings/` under
`--data-dir` (default `/srv/sdr`) and the `workbench: captures:` folders.

The dashboard indexes capture IDs during a catalogue scan. Opening a listed
capture checks its current files directly. Refresh Captures after adding a
recording to make its ID available immediately. Otherwise an unknown ID
can trigger a new scan after 30 seconds. If a scan reaches its time, file
or metadata budget, the API marks the list as partial and returns HTTP 503
for unresolved IDs. Cached metadata also counts towards the scan budget.
While a scan runs, another request that needs a scan receives HTTP 429
with a one-second retry hint. Already indexed captures remain accessible.

| Station | How it is replayed |
| --- | --- |
| `run: sdrdsp`, `command: rx` | The same `sdrdsp rx` with `source: file:…`. Signal and Morse events carry their time in the recording (`t`). |
| `decoder: direwolf` | sdrdsp demodulates NBFM at the station's frequency, and the audio goes into Dire Wolf as rtl_fm's would. |
| `decoder: multimon` | The same, at 22050 Hz for multimon-ng, with the station's `modes`. |
| `decoder: rtl_433` | `rtl_433 -r` reads the samples directly (cu8, cs8, cs16 or cf32). |

ADS-B (readsb), OpenWebRX+ and recorder stations do not replay. Decodes of a
replay are stored as `<station>@replay`, so they never mix with live traffic
in the message log, and the run records the replay speed (`realtime_x`).

Dire Wolf will not start without a configuration file, so stations and
replays use `scripts/direwolf-rx.conf`. It is receive-only: it has no PTT,
no beacons and no digipeater.

## Runs and comparison

```sh
sdrbox runs list                    # live and replay runs, newest first
sdrbox runs show 15                 # metadata and decodes
sdrbox runs compare 12 15           # side by side
```

`compare` matches decodes that have the same content, ignoring levels and
timing fields:

- **Two replays** (the same recording through two settings or decoders)
  match on the time in the recording when the decoder gives one (0.25 s
  tolerance). Otherwise the content alone decides.
- **Two live runs** (two radios or antennas on the same band at the same
  time) only count the time both were running, and match within 2 s
  (`--tolerance`).

The result shows decodes per kind, what only one run caught, decodes per
minute and the median signal level. For decodes both runs caught, it also
gives the level difference: with the same signal, that is the difference
between the two antennas or radios. Each run stores the station settings,
the radio (driver, serial, ppm, clock) and the machine (OS, kernel, CPU,
sdrbox version and commit), so a comparison always says what was compared.

A run stays when its decodes are deleted, because they are too old or the [message log is
full](../sdrbox/README.md#how-large-it-may-get). It then says up to when they are gone. A
comparison of two live runs covers only the time after that.

## Annotations

```sh
sdrbox captures annotate <capture> --run 15
```

This writes the run's decodes into the recording's `annotations`
(`core:sample_start`, `core:sample_count`, frequency edges, label, and the
full decode in `core:comment`). Writing the same run again replaces its
annotations instead of adding a second copy. Only decodes that carry a time
in the recording can be placed: sdrdsp signal and Morse events can, while
Dire Wolf and multimon-ng lines cannot.

The replay overlay and SigMF writer use the same frequency edges. A
decoder can supply the full width in Hz as `bandwidth_hz`, `width_hz` or
`bw_hz`. Otherwise the event mode or the receiver mode saved with the run
sets the width. The receive filters span 9 kHz for AM, 13 kHz for NBFM,
200 kHz for WBFM and 40 kHz for IQ. These widths describe the receiver
passband. They do not measure the occupied bandwidth of the signal.
Without a known centre and width, the annotation marks time only.

## In the dashboard

Under **Clean up recordings**, choose **Show** beside a folder. SigMF rows
include the first capture frequency, sample rate and duration when available.
Duration uses complete complex samples in the paired data file. A dash
indicates a missing or unsupported value. **Open in Captures** takes you
to that recording, even if the panel is folded. The link appears for
non-empty recordings with a known duration in the current Captures index.
If a new recording is missing, refresh Captures and reopen the folder.

On the **Lab** page (`/lab`), the **Captures** panel lists the recordings. Click one to see:

- its waterfall, computed by `sdrdsp waterfall` from a memory map, so even a
  large recording opens quickly. The line under it gives the time range shown
  and what one pixel is worth (FFT bin width × row length), which is the
  precision of any measurement;
- the file's annotations (white) and the decodes of a replay run (orange),
  drawn on the waterfall;
- a station picker (stations that cannot replay this recording are greyed
  out, with the reason), a *real time* box and **Replay**.

The waterfall is a measuring tool, in the spirit of
[inspectrum](https://github.com/miek/inspectrum):

- **Hover** to read the frequency, the time in the recording and the level
  under the pointer (`≤`/`≥` where the colour scale clips).
- **Set measuring box by time and frequency** lets you place or adjust a
  box with the keyboard. Enter start and end times in seconds from the
  beginning of the recording, then low and high frequencies in Hz. Both
  ranges must increase and fit inside the visible waterfall. Press Enter
  or choose **Measure box**. The same fields update after a drag.
- **Drag** a box to measure it: start and end time, Δt and 1/Δt, bandwidth
  and centre frequency. *Symbols in box* splits the box into that many equal
  parts, draws where each one starts and gives the symbol rate (Bd): line
  the ticks up with the bits of a burst to read its baud rate. Esc or
  **Clear** removes the box.
- **Zoom to box**, or *Show from … s for … s*, recomputes the waterfall for
  just that time slice at full resolution. A box needs at least 16 samples
  to zoom. **Whole recording** goes back.
  A slice too short for 300 rows of 1024-point FFTs gets fewer rows (and,
  when very short, a smaller FFT) rather than blank rows.

Adding annotations or marking a capture to keep reuses its cached
waterfall. New samples, a replacement recording, a changed sample format,
rate or centre frequency, or new display parameters require a fresh render.

The **Runs** list (under Captures) shows live and replay runs, with a
station filter. Click a number to see a run's decodes, or tick two and
press **Compare**. For two live runs the comparison counts only the decodes
while both ran, and leaves out the replay-only rows (median level, replay
speed). Stations that start with sdrbox keep their live run: starting the
workbench closes only runs left over from an earlier start.

A running replay has a **Stop**
button. A finished replay of the open recording has **Write into
recording**, which does what `sdrbox captures annotate` does, and **Remove
from recording**, which takes that run's annotations out again (others
stay). Only a replay of that same recording can be written into it: a live
run's clock does not line up with the recording's samples. A recording with
annotations is kept by
[Clean up recordings](dashboard.md#clean-up-recordings) until they are
removed.

API (same login as the rest, POST needs the `X-Sdrbox` header):

| Endpoint | |
| --- | --- |
| `GET /api/recordings/items?folder=recordings` | SigMF rows include `frequency` (Hz), `sample_rate` (S/s), `seconds` and an optional `capture_id` for opening the recording. Keep and cleanup use the recording's own `id`. |
| `GET /api/captures`, `GET /api/captures/{id}` | catalogue; one capture with its SigMF metadata, runs and replayable stations |
| `GET /api/captures/{id}/waterfall?rows=&bins=&start=&seconds=` | waterfall, base64 bytes 0–255 |
| `POST /api/captures/{id}/replay` `{"station": "aprs", "realtime": false}` | starts a replay, answers `{"run": 17}` |
| `POST /api/captures/{id}/annotate` `{"run": 17}` (`"remove": true` to take them out) | writes a finished replay's decodes as SigMF annotations; answers `written`, `skipped` (no stream time) and the file's `total`. 409 for a running run or a run of another source, 429 while another annotation write runs |
| `GET /api/runs`, `GET /api/runs/{id}`, `POST /api/runs/{id}/stop` | runs, one run with decodes, stop a replay. Decodes with stream time include `freq_edges_hz` as a lower and upper edge or `null` for time only. |
| `GET /api/runs/compare?a=&b=` | comparison (JSON, plus a Markdown `text`) |

Recordings outside `/srv/sdr/recordings` can be listed too:

```yaml
workbench:
  captures: [/srv/sdr/archive, /media/usb/iq]
```

`sdrbox serve --no-workbench` turns the panel and run tracking off. Runs
need the message store (`--no-store` disables both).

## Trying it without a radio

```sh
python3 -m sdrdsp testsignal /srv/sdr/recordings/test/aprs --aprs 10 \
    --rate 1.2M --center 144.6M --offset 200k     # 10 APRS packets on 144.8 MHz
sdrbox replay /srv/sdr/recordings/test/aprs.sigmf-meta --station aprs
```

The test recording uses the same synthetic packets as the benchmarks, sent
with the 75 µs pre-emphasis a real radio uses. CI replays it into
multimon-ng and Dire Wolf and expects every packet back.
