# One radio, several narrowband channels

An inline `channels` list in a [receiver station](architecture.md#sdrdsp-jobs)
starts one `sdrdsp multi` process. It opens the station's receiver once and
feeds the selected frequencies to separate decoders. All channels share
one gain, sample rate, clock correction, converter and [antenna power
setting](bias-tee.md). They start, stop, restart and hand over the radio
together.

## Try it

Add a station like this under `stations` in your stations file. Replace
`airspy` with an existing device name. Choose a rate the connected model
supports. This example assumes an Airspy R2. Use only frequencies and
traffic you are allowed to receive.

```yaml
stations:
  local-band:
    device: airspy
    run: sdrdsp
    command: multi
    autostart: false
    freq: 145M
    rate: 2.5M
    bias_tee: false
    channels:
      - {name: packets, freq: 144.8M, events: aprs}
      - {name: beacon, freq: 144.41M, events: morse, threshold: -47}
      - {name: calling, freq: 145.5M, events: signal, threshold: -45}
```

Start **local-band** from the dashboard and look for channel names in the
decoded feed. The JSON events also carry `channel` and `freq` (Hz). Use
**Stop** to release the whole receiver. Starting another station on the
same device replaces the entire group. Independent stations cannot retune
or attach to a running group.

For a test without hardware, use [demo mode](../CONTRIBUTING.md#working-on-it)
to see labelled example messages. To exercise the actual GNU Radio chain
from an existing recording, add `source: file:recordings/band.sigmf-meta`
to the station and match `freq` and `rate` to the recording's center and
sample rate. A relative path starts in the data directory. Metadata is
limited to 1 MiB. Replay uses the station's lease, opens no radio and
ends at EOF. A live group runs continuously unless you set `seconds`
to a whole number from 1 through 86400.

## Channel settings

Each name must be unique ignoring case. Start with an ASCII letter or
digit and use up to 32 letters, digits, dots, underscores or hyphens.
The whole passband must fit within the captured bandwidth. Leave at
least 6.5 kHz at the edge for `nbfm` (default) and 4.5 kHz for `am`. If the
wider FFT slice would cross the capture edge, the group reports this
in the station log and uses individual channel filters on the same
input stream.

| Events | Result |
| --- | --- |
| `signal` (default) | Signal opens and closes with level and duration |
| `morse` | Keyed carrier text and estimated speed. Continuous keying splits after 1024 marks |
| `aprs` | NBFM AFSK1200 AX.25 UI packets including sender, path and information field |

Set `threshold` from −160 to 0 dBFS for signal or Morse detection. The
default is −40 dBFS. APRS uses frame checks instead of a threshold and
processes seven seconds of samples at a time with 3.5 seconds of overlap.
Allow up to seven seconds for the first packet. Decodes follow the normal
dashboard feed and message retention policy. No audio files or network
outputs are created by the group.

## Limits and compatibility

- Each capture takes 2–8 channels and at most two APRS decoders. The input
  rate must be 48 kS/s to 10 MS/s. Rate multiplied by channel count cannot
  exceed 40 MS/s, even when a GPU is present. For eight channels, use at
  most 5 MS/s. Reduce rate and channel count if the hardware drops samples.
- The controller allows eight simultaneous inline groups. The plan sent
  to the receiver is limited to 8 KiB. Live groups need an unambiguous
  reported serial. The receiver, RF settings and outputs cannot be
  overridden by a channel.
- Use matching controller and DSP packages. Existing `receivers: file.toml`
  stations retain their separate file-based configuration. They still
  hold only their configured station device. Keep any secondary radios
  named by that TOML free of other jobs. To use the single-radio group,
  replace `receivers` with `channels`, set the center and rate and remove
  custom output, settings and argument overrides.
