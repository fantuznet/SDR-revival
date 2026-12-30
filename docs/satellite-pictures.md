# Pictures from weather satellites

Meteor-M2-3 and Meteor-M2-4 send pictures of the ground below them on 137.9 MHz
(at times 137.1 MHz), as LRPT. The box records each pass by itself
([schedules](../sdrbox/README.md#schedules-and-satellite-passes)). When the pass
is over it decodes the recording with [SatDump](https://www.satdump.org/) and
shows the pictures under **Satellite pictures** on the dashboard's Decoders page.
MetOp, Meteor-M on 1.7 GHz, the Arctic Weather Satellite and Elektro-L3 take a dish:
[weather-satellites.md](weather-satellites.md) says what each satellite sends today and how to build
an antenna. The rest of this page holds for all of them.
NOAA 15, 18 and 19, which sent APT, were switched off in 2025; the box still decodes
[old recordings](weather-satellites.md#old-noaa-recordings) of them. Pictures and packets of
amateur satellites and the ISS have [a page of their own](amateur-satellites.md).

## What you need

1. An antenna for 137 MHz with a view of the sky, outdoors.
2. The schedule and the station from
   [examples/stations.yaml](../sdrbox/examples/stations.yaml): `meteor-passes` and
   `meteor`, with your `location:`.
3. SatDump: `sudo sdrbox extras install more-decoders`. The Windows bundle has none.

Nothing else is to set: passes of the satellites in
[the list](weather-satellites.md#what-they-send-today) are decoded unless you say otherwise.

## What happens after a pass

1. `sdrdsp reduce` cuts the recording down to the satellite's channel, 120 kHz
   wide at 250 kS/s, and keeps the satellite's signal in the middle of it. SatDump
   needs both: [why it is cut down](#why-the-recording-is-reduced-first),
   [why the signal is moved](#why-the-signal-is-moved-to-the-middle). The wide signals at
   1.7 GHz skip this step when they are in the middle of the recording: they fill most
   of it, and in tests cutting them out gained next to nothing.
2. SatDump decodes that and writes its pictures.
3. The pass appears in the panel with its highest elevation, the number of frames
   and the pictures. The most finished picture opens first, with the
   north on top.

One pass is decoded at a time, at the lowest priority for processor and disk, so
that running receivers do not suffer. On an Intel i5 from 2012 a pass of 13 minutes
took 2 minutes, up to 730 MB of memory (SatDump) and, for that time, 0.8 GB of disk.
Each of the two programs has 30 minutes. A decoding that a restart interrupted begins
anew.

SatDump also ends with "Done!" when it found nothing. The panel counts the
frames in its files. Zero frames alone cannot distinguish a weak signal,
an incorrect frequency or a decoder problem. **Decode again** repeats a pass
without a picture, for example after SatDump was installed, as long as the
recording is there.

The files are in `$SDR_DATA/satellites/<time>_<satellite>/`: `pass.json`, the last
lines of SatDump's log and everything it wrote. They go after
`DECODED_RETENTION_DAYS` (180 days), the recordings after `IQ_RETENTION_DAYS`
(14 days), both in `/etc/sdr-box.conf`.

## Scheduled pass diagnostics

On **Decoders → Satellite pictures**, expand **Scheduled pass diagnostics**
to see why a scheduled weather or amateur pass produced no result. The table
appears when observations are available. A row describes a scheduler decision
or a single recording segment. A restart can produce several segments with
the same scheduled start. The capture column gives the segment start time
in UTC to the second. Compare each segment's duration with the planned
window before judging coverage. For recovered segments the duration comes
from the sample count and rate. Otherwise a completed decoder supplies it.

**Overflows in whole run** shows the increase in that station's overflow
counter from just before the recorder started until the run finished.
Each segment of the run shows the same total. Never sum those rows.
Overflow reports alone cannot quantify the lost samples or explain a
failed decode. Check USB load and sample rate if reports recur.
The API field `run_overflows` is null when the counter was unavailable,
replaced or reset, the station already ran, the run never started, or the
recording was recovered after a restart.

| Observation | What to check |
| --- | --- |
| Skipped | Check the competing booking or higher-priority job in the radio plan. |
| Start failed | The scheduler gave up starting the station. Check its log and device availability. |
| No recording | The worker found no matching recording. Check disk space and recorder logs. |
| Recovered | The worker picked up a recording after a restart. It may cover only part of the pass. |
| Signal evidence, empty decode | Check the Doppler track, downlink mode and decoder support. A signal alone cannot identify a satellite. |
| No target detected | The amateur decoder finished without detecting the expected signal. Check the frequency, orbit and antenna. |
| Unknown | The result does not establish reception. Check the decoder state and the suggested next step. |

`GET /api/satpictures` includes the same read-only `observations` list.
Each row reports `capture`, `signal`, `decoder` and `next`. A `pass_id`
links a segment to its entry in `passes`. The newest 40 rows come from the
latest 100 pass entries and up to 40 decisions kept in memory since service
startup. Recorded segments retain their diagnostics with `pass.json`.
Forecasts, retries still in progress, manual starts and older entries without
schedule provenance are excluded. A missing row cannot establish a missed pass.

The decoder queue holds 20 jobs. **Decode again** returns HTTP 409 when
the queue is full and leaves the previous result intact. Try again after
a job finishes. An arriving scheduled pass can displace the oldest pass
still awaiting indexing, while queued decodes retain their slots. Check
the saved recordings for a pass marked **queue full**.

## Interrupted recordings

If the service comes back after a satellite has set, it now picks up an
interrupted scheduled recording for decoding. If the pass is still in
progress, the scheduler can also record the rest. Each recovered segment
of at least a minute gets its own entry in the panel. A successful decode
still depends on the signal and the decoder.

Starting with 0.27.0, each automatically decoded pass has a random identifier
before the satellite name in the filename and SigMF description. The service
keeps a matching note in `$SDR_DATA/satellites/.pending/` until the pass
entries are on disk. For [amateur satellites](amateur-satellites.md) the
note also carries the orbit used when recording began. On restart the
schedule must still be enabled for that station and satellite, with decoding
allowed. The usual retention rules apply after decoding.

The service checks up to 32 notes of 8 KiB each and up to 2,000 entries per
candidate recording folder. It leaves manual recordings and existing pass
entries alone. The pass directory appears only once its metadata and any
decoder plan are ready. If a directory without `pass.json` already occupies
that name, the service logs a warning and retries at the next restart.
A sharing violation during a metadata read on Windows gets a short retry.
If access to the directory, recording or metadata is still denied, the
worker keeps the note for the next startup. Restore access before restarting.
For an older recording, missing note, shorter fragment or
disabled schedule, use `sdrbox satpictures decode <recording>` to try it by
hand. Recovery has been tested with simulated passes.

## Settings

`decode:` in the schedule:

```yaml
schedules:
  meteor-passes:
    station: meteor
    satellites: [METEOR-M2-3, METEOR-M2-4]
    min_elevation: 20
    decode: {keep: reduced}
```

| Value | Meaning |
| --- | --- |
| nothing, or `true` | decode the satellites the box knows. The frequency of the station says which signal it is |
| `false` | only record |
| `keep: full` | the full recording stays (the default) |
| `keep: reduced` | after a pass that gave a picture, keep the reduced recording and delete the full one: 0.8 GB instead of 7.9 GB for 13 minutes at 2.5 MS/s |
| `keep: frames` | after a pass that gave a picture, delete the recording and keep the frames (`.cadu`) that SatDump got out of it. For the wide recordings at 1.7 GHz, of up to 34 GB |
| `freq: 137.1M` | the satellite's channel, when it is not the centre of the recording |
| `width: 120k` | how much around the channel is kept (default: what the signal takes) |
| `pipeline: NAME` | the SatDump pipeline, needed for any other weather satellite (`satdump` lists them) |

`keep: reduced` and `keep: frames` delete by the rules of
[Clean up recordings](dashboard.md#clean-up-recordings): not within 15 minutes, and
never a recording that is annotated or marked **Keep**. A pass without a picture
keeps its full recording, so that you can try other settings.

## By hand

```bash
sdrbox satpictures decode /srv/sdr/iq/2026-12-26/…_meteor-m2-4.sigmf-meta
sdrbox satpictures list                # the passes, newest first
```

It does the same as the dashboard and puts the result beside the others. `--satellite`,
`--pipeline`, `--freq`, `--width` and, for the sound of a NOAA pass, `--time` say what the file
name does not. The two steps one by one:

```bash
python3 -m sdrdsp reduce pass.sigmf-meta small --width 120k --rate 250k --follow 72k
mkdir out
satdump meteor_m2-x_lrpt baseband small.sigmf-data out --samplerate 250000 --baseband_format cs16 --costas_max_offset 1
```

Leave out `--costas_max_offset 1` when `sdrdsp reduce` says that it found no signal.

`sdrdsp reduce` works on every SigMF recording: it cuts out one channel (`--offset`
from the centre) and writes it as a new, smaller recording. The old one stays as it
is. A recording that was cut down to the same channel before is only copied.
`--follow` takes the symbol rate of an offset QPSK signal, for one pass of a satellite
of up to 45 minutes.

## Why the recording is reduced first

One real pass of Meteor-M2-4 (26 December 2026, highest 29°, Airspy R2 at
2.5 MS/s, outdoor 2 m / 70 cm antenna, at most 7.7 dB above the noise), decoded with
SatDump 1.2.2
([issue 367](https://github.com/fantuznet/SDR-revival/issues/367)):

| Given to SatDump | Frames | Picture |
| --- | --- | --- |
| the recording as it is, 2.5 MS/s | 0 | no |
| ±90 kHz at 250 kS/s, a short filter (201 taps) | 703 | yes |
| ±60 kHz at 250 kS/s, the same filter | 753 | yes |
| `sdrdsp reduce`, ±60 kHz at 250 kS/s | 1680 | yes |

With `sdrdsp reduce` the pictures are three times as high, with gaps where the signal
was weak: 742 of the 753 frames are among the 1680, the others come from parts of the
pass that gave nothing before. `sdrdsp reduce` has a steeper filter, removes the
receiver's constant at the centre and sets the level; which of them helps was not
looked into. Loudness alone made no difference in one test, and cutting narrow
interference lines out of the channel gave no frame at all.

## Why the signal is moved to the middle

Meteor-M2-4 sent 3.4 to 3.7 kHz below 137.9 MHz on 26 December 2026, and the Doppler
shift adds up to 3 kHz to either side. SatDump 1.2.2 often did not find the signal
again after a fade when it was more than about 1.5 kHz off, however strong it was. So
the result changed with every small change of the input
([issue 407](https://github.com/fantuznet/SDR-revival/issues/407)). The pass from
[above](#why-the-recording-is-reduced-first), cut to different widths:

| Width | Frames, only cut down | Moved to the middle | And SatDump held there |
| --- | --- | --- | --- |
| 100 kHz | 680 | 1749 | 1880 |
| 120 kHz | 1680 | 1674 | 1890 |
| 140 kHz | 795 | 1698 | 1892 |
| 160 kHz | 1138 | 1739 | 1892 |
| 180 kHz | 0 | 1662 | 1888 |

A second pass of the same day, highest 88°, gave 2483, 2359 and 2622 frames at 120 kHz.

- **How the signal is found**: the square of the samples has two lines, one symbol
  rate above and one below twice the carrier. `sdrdsp reduce --follow` looks for
  them every quarter of a second and takes the best path that a passing satellite can
  have. It needs no orbit and no exact clock. On the two passes it took about 45 s
  and was right to within 3 Hz where the signal was clear.
- **Held there**: `--costas_max_offset 1` lets SatDump's carrier loop move by 1 Hz
  only, so it does not wander off in a fade. The same option on a signal that was not
  moved gave no frame at all, so sdrbox uses it only after the signal was found.
- **No signal found**: the recording is only cut down, and SatDump runs as before.

## Limits

- **Meteor-M2-3 is much weaker than M2-4.** Its antenna did not open completely
  ([Wikipedia](https://en.wikipedia.org/wiki/Low-rate_picture_transmission)).
  A pass of 26 December 2026 that went up to 45° was at most 4.4 dB above the noise and gave
  no frame, with the antenna that received M2-4 at 29° with 8.3 dB. Most of that level was
  one steady line at the carrier. The satellite was found and followed for 8 minutes, but
  its data lay some 4 dB below the noise. For M2-3 take a better antenna or a preamplifier,
  or leave it out of `satellites:`.
- Two real passes of Meteor-M2-4 gave pictures so far, one of them by itself after a
  scheduled pass (26 December 2026, Airspy R2, 0.24.0). A pass on 137.1 MHz is still to be
  tried, and so is the 80 kBd mode (`pipeline: meteor_m2-x_lrpt_80k`).
- Following the signal needs one that is clear for 3 seconds. A steady interference line in
  the channel can be taken for it when the satellite is weak.
- SatDump writes the first line it received on top, so the files of a pass towards the
  north are upside down. The dashboard turns those pictures, also for **Full size**. It
  knows the direction from the orbit, so not for a pass decoded with
  `sdrbox satpictures decode` or before the box could do this.
- The pictures show the region around the box. Think of that before you publish them.
- SatDump can also decode during the pass, with its own
  [autotrack](https://github.com/SatDump/SatDump/tree/9fee0793c7d42bea2d401d330422e18c33c126fa/src-cli/legacy/autotrack). sdrbox records first, so a
  pass can be decoded again with other settings, and other programs can use the file.
