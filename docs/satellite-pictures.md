# Pictures from weather satellites

Meteor-M2-3 and Meteor-M2-4 send pictures of the ground below them on 137.9 MHz
(at times 137.1 MHz), as LRPT. The box records each pass by itself
([schedules](../sdrbox/README.md#schedules-and-satellite-passes)). When the pass
is over it decodes the recording with [SatDump](https://www.satdump.org/) and
shows the pictures under **Satellite pictures** on the dashboard's Decoders page.
NOAA 15, 18 and 19, which sent APT, were switched off in 2025.

## What you need

1. An antenna for 137 MHz with a view of the sky, outdoors.
2. The schedule and the station from
   [examples/stations.yaml](../sdrbox/examples/stations.yaml): `meteor-passes` and
   `meteor`, with your `location:`.
3. SatDump: `sudo sdrbox extras install more-decoders`. The Windows bundle has none.

Nothing else is to set: passes of these two satellites are decoded unless you say
otherwise.

## What happens after a pass

1. `sdrdsp reduce` cuts the recording down to the satellite's channel, 120 kHz
   wide at 250 kS/s. SatDump needs this, see [the numbers](#why-the-recording-is-reduced-first).
2. SatDump decodes that and writes its pictures.
3. The pass appears in the panel with its highest elevation, the number of frames
   and the pictures. The most finished picture opens first.

One pass is decoded at a time, at the lowest priority for processor and disk, so
that running receivers do not suffer. On an Intel i5 from 2012 a pass of 13 minutes
took 2 minutes, up to 730 MB of memory (SatDump) and, for that time, 0.8 GB of disk.
Each of the two programs has 30 minutes. A pass that a restart interrupted is decoded
again.

SatDump also ends with "Done!" when it found nothing. The panel therefore counts
the frames in its files: "no picture, 0 frames" means that the signal was too weak
or not there. **Decode again** repeats a pass without a picture, for example after
SatDump was installed, as long as the recording is there.

The files are in `$SDR_DATA/satellites/<time>_<satellite>/`: `pass.json`, the last
lines of SatDump's log and everything it wrote. They go after
`DECODED_RETENTION_DAYS` (180 days), the recordings after `IQ_RETENTION_DAYS`
(14 days), both in `/etc/sdr-box.conf`.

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
| nothing, or `true` | decode the satellites the box knows |
| `false` | only record |
| `keep: full` | the full recording stays (the default) |
| `keep: reduced` | after a pass that gave a picture, keep the reduced recording and delete the full one: 0.8 GB instead of 7.9 GB for 13 minutes at 2.5 MS/s |
| `freq: 137.1M` | the satellite's channel, when it is not the centre of the recording |
| `width: 120k` | how much around the channel is kept |
| `pipeline: NAME` | the SatDump pipeline, needed for any other satellite (`satdump` lists them) |

`keep: reduced` deletes by the rules of
[Clean up recordings](dashboard.md#clean-up-recordings): not within 15 minutes, and
never a recording that is annotated or marked **Keep**. A pass without a picture
keeps its full recording, so that you can try other settings.

## By hand

```bash
sdrbox satpictures decode /srv/sdr/iq/2026-12-26/…_meteor-m2-4.sigmf-meta
sdrbox satpictures list                # the passes, newest first
```

It does the same as the dashboard and puts the result beside the others. `--satellite`,
`--pipeline`, `--freq` and `--width` say what the file name does not. The two steps
one by one:

```bash
python3 -m sdrdsp reduce pass.sigmf-meta small --width 120k --rate 250k
mkdir out
satdump meteor_m2-x_lrpt baseband small.sigmf-data out --samplerate 250000 --baseband_format cs16
```

`sdrdsp reduce` works on every SigMF recording: it cuts out one channel (`--offset`
from the centre) and writes it as a new, smaller recording. The old one stays as it
is.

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

## Limits

- **Meteor-M2-3 is much weaker than M2-4.** Its antenna did not open completely
  ([Wikipedia](https://en.wikipedia.org/wiki/Low-rate_picture_transmission)).
  A pass of 26 December 2026 that went up to 45° was at most 4.4 dB above the noise and gave
  no frame, with the antenna that received M2-4 at 29° with 8.3 dB. For M2-3 take a better
  antenna or a preamplifier, or leave it out of `satellites:`.
- One real pass gave pictures so far, decoded with the command. The start by itself after
  a scheduled pass ran in tests only. A strong pass and the 137.1 MHz channel are still
  to be compared.
- The pictures show the region around the box. Think of that before you publish them.
- SatDump can also decode during the pass, with its own
  [autotrack](https://docs.satdump.org/autotrack.html). sdrbox records first, so a
  pass can be decoded again with other settings, and other programs can use the file.
