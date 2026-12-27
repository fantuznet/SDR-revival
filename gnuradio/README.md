# GNU Radio on the SDR box

Two ways in, sharing the same radios:

| | What | Best for |
| --- | --- | --- |
| **Flowgraphs** (`gnuradio/flowgraphs/*.grc`) | Open in GNU Radio Companion, see every block, drag sliders | learning, quick experiments, changing the DSP |
| **`python3 -m sdrdsp`** (`sdrdsp/`) | Command line: `rx`, `multi`, `record`, `testsignal`, `tx-test` | running unattended, many channels at once, scripting; jobs the sdrbox controller can run |

`sdrdsp` is the signal-processing side of the box. It is separate from
`sdrbox`, the controller that assigns radios to jobs and serves the
dashboard: a radio the controller marks `run: free` is the one to use here
(see [docs/diagrams.md](../docs/diagrams.md#5-how-the-dsp-tools-fit-under-the-controller)).

Both use GNU Radio 3.10's built-in SoapySDR blocks, so one code path covers
the RTL sticks, Airspy, HackRF and bladeRF. Everything also runs on a SigMF
recording instead of a radio, which is how it is tested (no hardware in CI).

Diagrams of all of this: [docs/diagrams.md](../docs/diagrams.md).

## Setup

`04-workstation.sh` already installs GNU Radio, the Soapy modules and
`python3-soapysdr` on Debian 13 and Ubuntu 26.04 (same package names on both).
To check:

```bash
python3 -c "from gnuradio import gr, soapy; print(gr.version())"   # 3.10.x
SoapySDRUtil --find                                                # lists attached radios
python3 -m sdrdsp devices                                          # presets + what is attached
make -C gnuradio check                                             # compile all .grc, run tests
```

Stop OpenWebRX+ first if it is using the radio you want (`docker compose stop`
in `openwebrx/`): a radio serves one program at a time.

## Flowgraphs

Open them all with `make -C gnuradio grc` (this puts the `sdrdsp` package on
`PYTHONPATH`, which the TX flowgraphs need).

| File | Radio | What it does |
| --- | --- | --- |
| `rx_fm_broadcast_rtlsdr.grc` | RTL-SDR Blog V3 / NESDR | 88–108 MHz broadcast FM (variable `deemph`: 50 or 75 µs); tunes 250 kHz off the station so the RTL's DC spike stays clear |
| `rx_nbfm_2m_airspy.grc` | Airspy R2 | Parks at 145.0 MHz, 2.5 MS/s; a slider picks any 12.5 kHz channel in 144–146 MHz; squelch |
| `rx_am_airband_nesdr.grc` | NESDR (by serial) | VHF airband AM with AGC; 8.33 kHz steps |
| `rx_explorer_hackrf.grc` | HackRF One | 1 MHz–6 GHz, 10 MS/s spectrum and waterfall; LNA/VGA sliders, amp off |
| `rx_bladerf_xb200_2m.grc` | bladeRF x115 + XB-200 | 2 m NBFM below the bladeRF's 300 MHz floor; a snippet attaches the XB-200 and retunes |
| `record_sigmf.grc` | any (`--driver`) | Waterfall + SigMF recording (cf32); runs from the command line too |
| `play_sigmf_nbfm.grc` | none | Plays back a recording through the NBFM chain: try it before any radio is plugged in |
| `tx_hackrf_nbfm_test.grc` | HackRF One | NBFM test with Morse ID; guarded (see below) |
| `tx_bladerf_cw_test.grc` | bladeRF x115 | CW beacon test with Morse ID; guarded |

Every RX flowgraph has the same channel chain: frequency-xlating filter
(shift + integer decimation), polyphase resampler to the exact channel rate,
channel filter, squelch, demodulator, volume, sound card.

Command-line use of the generated scripts (`make -C gnuradio compile` writes
them to `gnuradio/build/`):

```bash
python3 gnuradio/build/record_sigmf.py --driver airspy -f 137.9e6 -r 2.5e6 -g 15 -o /srv/sdr/iq/noaa.sigmf-data
python3 -m sdrdsp testsignal /tmp/test && python3 gnuradio/build/play_sigmf_nbfm.py
```

`tools/make_grc.py` laid the flowgraphs out; after that, edit them in GRC and
save. Re-running the tool overwrites GRC edits.

## `python3 -m sdrdsp`

```bash
# One channel to the speakers. The device default rate/gain come from sdrdsp/devices.py.
python3 -m sdrdsp rx rtlsdr:serial=00000001 98.5M wbfm
python3 -m sdrdsp rx airspy 145.500M nbfm --center 145.0M --squelch -50 --meter
python3 -m sdrdsp rx rtlsdr:serial=00000002 124.8M am --center 125M --out udp:127.0.0.1:7360
python3 -m sdrdsp rx airspy 7.074M nbfm --upconverter 120M --setting biastee=true   # SpyVerter HF
python3 -m sdrdsp rx bladerf 50.5M nbfm --setting xb200=auto                           # XB-200

# Many channels from one config (see config/receivers.example.toml)
python3 -m sdrdsp multi config/receivers.example.toml --meter
# ...with the channels sharing one FFT on a GPU (or --accel cpu); see docs/gpu.md
python3 -m sdrdsp accel
python3 -m sdrdsp multi config/receivers.example.toml --accel vulkan

# Record IQ; --channel keeps only a slice (200 kHz of a 20 MS/s HackRF stream is 1% of the disk)
python3 -m sdrdsp record hackrf 433.92M --rate 8M --channel 200k --seconds 60 --out /srv/sdr/iq
python3 -m sdrdsp record airspy 137.9M --rate 2.5M --seconds 900 --label meteor

# No radio: make a test recording, then demodulate it like a radio
python3 -m sdrdsp testsignal /tmp/test --mode nbfm --center 145M --offset 250k
python3 -m sdrdsp rx file:/tmp/test.sigmf-meta 145.25M nbfm --out wav:/tmp/test.wav
```

A HackRF and a bladeRF add a constant of their own at the frequency they are tuned to. With
`--channel` they are therefore tuned beside the channel (200 kHz, or its width if that is more).
A channel wider than about 40 % of the sample rate has no room beside it and stays in the middle:
choose a higher `--rate` for it.

Broadcast FM (`wbfm`) takes the treble down by the time constant the station
used: 50 µs in Europe and most of the world, 75 µs in most of the Americas and
South Korea. `rx` and `multi` follow the country in `/etc/sdrbox/stations.yaml`
and use 50 µs without one. `--deemphasis 50` or `75` sets it by hand, and so
does `deemphasis = 75` at the top of the `multi` file or on one channel
([who uses which](../docs/regions.md#broadcast-fm-treble)). The flowgraph
`rx_fm_broadcast_rtlsdr.grc` has the variable `deemph`, 50 µs unless you change
it.

Outputs: `audio` (default sound card), `wav:<path>`, `udp:<host>:<port>`
(raw S16LE mono 48 kHz, e.g. into Direwolf or `aplay`), `null`.

### Events as JSON lines

With `--events`, `rx` and `multi` print one JSON object per line on stdout
(all other output goes to stderr). This is how the sdrbox controller reads
an `sdrdsp` job's results into its Decoded feed.

```bash
python3 -m sdrdsp testsignal /tmp/cw --morse "CQ DE HB9GUS" --wpm 20     # keyed carrier, no radio
python3 -m sdrdsp rx file:/tmp/cw.sigmf-meta 145.25M nbfm --out null --events morse
# {"event":"morse","freq":145250000,"text":"CQ DE HB9GUS","wpm":20.3,"t":0.3,"duration_s":7.265,"peak_db":-10.4}
python3 -m sdrdsp rx airspy 145.5M nbfm --squelch -45 --out null --events signal
# {"event":"signal","freq":145500000,"state":"open","t":12.41,"level_db":-31.2}
# {"event":"signal","freq":145500000,"state":"close","t":15.02,"duration_s":2.61,"peak_db":-28.9}
```

- `signal`: the channel level (5 ms windows) rose above the threshold
  (`--threshold`, else `--squelch`, else −40 dBFS) or fell 3 dB below it.
- `morse`: on/off keying turned into text once a transmission ends (a
  silence of about two word gaps, or the end of the stream). Works for CW and
  for a keyed FM carrier; dot length, and so the speed, is found from the signal.
- `t` counts seconds of stream, so a recording that plays faster than real
  time gives the same numbers as the live signal.
- `record --events` prints a line when the recording starts and when it is done
  (path, rate, length, and `overflows`: how often the radio lost samples
  meanwhile, with `lost_s` for how many seconds). In `multi`, a channel can set `events = "signal"` and
  `threshold = -50` itself; lines carry the channel name.

`sdrdsp record` and `scripts/record-iq.sh` (`sdr-record`) write the same SigMF
metadata. Use `sdr-record` for the radio's native format at full rate with
nothing in between; use `sdrdsp record` to cut a narrow slice, or from Python.
If the radio lost samples, both write `sdrbox:lost_s` into the metadata, and
`sdrbox:overflows` where the radio's driver or program tells it: the recording is
shorter than the time it took, and its later parts come too early. Every sdrdsp command that reads a
radio says on stderr when samples are lost
([docs/monitoring.md](../docs/monitoring.md#lost-samples)).

## Transmit tests (licensed amateurs only)

```bash
# Rehearse without a radio: writes the exact baseband to SigMF, then listen to it
python3 -m sdrdsp tx-test hackrf 433.450M nbfm --callsign HB9GUS --dry-run /tmp/tx
python3 -m sdrdsp rx file:/tmp/tx.sigmf-meta 433.45M nbfm

# On the bench: radio → band-pass filter → attenuator → dummy load
python3 -m sdrdsp tx-test hackrf 433.450M nbfm --callsign HB9GUS --dummy-load
python3 -m sdrdsp tx-test bladerf 432.050M cw --callsign HB9GUS --dummy-load --gain -20
```

What it sends: `VVV DE <call>` in Morse (CW, or 800 Hz MCW on FM), then a
carrier or a 1 kHz tone for `--carrier-seconds` (default 5), then `DE <call> K`.
Then it stops. `--text` replaces the VVV.

Two more modes, used by the dashboard's TX page ([docs/transmit.md](../docs/transmit.md)):

```bash
# APRS: AX.25 UI frames from your call (SSID allowed) to APZSDR, AFSK1200 on NBFM
python3 -m sdrdsp tx-test hackrf 144.800M aprs --callsign HB9GUS-7 --aprs-text ">test" --packets 2 --dry-run /tmp/aprs
# Playback of your own IQ recording, centred on the frequency, with a CW ID before and after
python3 -m sdrdsp tx-test hackrf 433.0M playback --file rec.sigmf-meta --callsign HB9GUS --dry-run /tmp/pb
# Only the plan, as JSON (no GNU Radio, no radio); exit code 3 when refused
python3 -m sdrdsp tx-test bladerf 432.5M cw --callsign HB9GUS --check
python3 -m sdrdsp tx-bands   # the band allowlist every TX path uses, as JSON
python3 -m sdrdsp country    # bands, power and call where the box stands, and across the border
# Level, width, spectrum and waterfall of the first seconds, as JSON (no radio)
python3 -m sdrdsp tx-test hackrf 433.450M nbfm --callsign HB9GUS --preview
```

`--max-seconds` (default 300) refuses anything longer and stops the radio by
then. Playback goes out at the recording's sample rate (HackRF 2 to 20 MS/s)
and the whole span must fit inside one band.

![CW test ID envelope](../docs/images/examples/tx_cw_envelope.png)

The safety rails, all tested in `tests/`:

- **Band guard.** Before the radio opens, the signal (± its bandwidth) *and*
  the LO must lie inside one band from the allowlist: `$SDRDSP_TX_BANDS`, else
  `/etc/sdrdsp/tx-bands.toml`, else `config/tx-bands.toml` in a checkout, else
  the built-in 2 m, 70 cm and 23 cm (copy `config/tx-bands.example.toml` to change it, after
  checking the [BAKOM amateur radio pages](https://www.bakom.admin.ch/en/amateur-radio)).
  A band file can only narrow the built-in allocations of the licence it
  names (`licence = "CH-HB9"` by default, [others](../docs/countries.md)): a band
  outside them rejects the whole file, and each transmission is checked against
  them again, abroad also against the visited country's rules. While the last
  GPS fix puts the box in another country than its saved position, nothing is
  sent ([both ways out](../docs/countries.md#when-the-gps-says-something-else)).
  `tx-test` and the flowgraphs look again every second while they send, and
  at the limits themselves at each full hour, because some change on a date.
  The TX flowgraphs run the same check through their `tx_plan` variable, and
  their `on_air` variable puts the country's prefix in front of the call.
- **Clock error.** A HackRF can be 20 ppm off, a bladeRF 2 ppm, so the edges of
  the band stay clear by that much on both sides: 2.9 kHz on 2 m and 8.8 kHz on
  70 cm for a HackRF. If yours is better, because it runs on a GPS clock or you
  measured it, say so with `--clock-ppm 1`. For playback the rate of the
  recording is what must fit.
- **LO offset.** The radio tunes 100 kHz below the signal (`--lo-offset`) so
  LO leakage is not on top of it, or as far above it when below would leave
  the band (CW on 144.050 MHz: LO 144.150 MHz); the guard checks the leak is
  in band too. The offset plus half the signal width must stay within 0.4 of
  `--rate`, which must be one the radio sends (HackRF 2 to 20 MS/s, bladeRF
  0.16 to 40 MS/s): past half the rate the offset would wrap round and put
  the signal where the band check never looked.
- **Low power by default.** HackRF VGA 0 dB with the amp (about 11 dB) off
  (`--allow-amp` to enable, refused below 100 MHz where it breaks easily);
  bladeRF −20 dB. Both radios are well under
  100 mW even at full gain, but their harmonics are not small: keep the filter.
  GNU Radio's own bladeRF block sends nothing below 17 dB, whatever it shows, so
  the flowgraph sets its gain past the block. Take that part (`exact_gain`) over
  into a flowgraph of your own.
- **Explicit confirmation.** Nothing transmits without `--dummy-load`
  (`--dummy-load yes` for the flowgraphs), a callsign, and a finite duration
  (a carrier of the flowgraphs lasts 300 s at most).
- **TX guard.** Before keying up, `tx-test` asks sdrbox (`--sdrbox`, default
  `https://127.0.0.1:8080`, or `$SDRBOX_URL`; private certificates use
  `$SDRBOX_CA_CERT`) to pause the receive stations
  tuned near the TX frequency and to free the transmitting radio, then
  resumes them. If sdrbox cannot be reached it refuses; add `--no-guard` when
  no receiver can be hit. The token comes from `$SDRBOX_TOKEN` or
  `/etc/sdrbox/token`. See [docs/rf-frontend.md](../docs/rf-frontend.md#transmitting-in-the-same-box).

Pick a frequency from the IARU Region 1 band plan that suits a test, away
from calling channels, repeater inputs and beacons.

## Tests

```bash
make -C gnuradio check        # or: python3 -m pytest -q tests
```

- `tests/test_pure.py`: units, band guard, Morse timing and decoding, signal events, SigMF, configs (no GNU Radio needed)
- `tests/test_flowgraphs.py`: synthetic recordings in each radio's own format
  (cu8, ci8, ci16, cf32) at each radio's rates, demodulated end to end; record → play;
  `multi` with three channels; TX loopback (the dry-run baseband is received and
  the ID and test tone come back out)
- `tests/test_sdrbox_sdrdsp.py`: the sdrbox controller runs `run: sdrdsp` stations
  on a Morse-keyed recording (`source: file:...`) and the decoded text and signal
  events arrive in its message feed; a record job writes SigMF and reports it
- `tests/test_grc.py`: every `.grc` compiles; the playback flowgraph runs headless;
  the TX flowgraphs refuse out-of-band frequencies and a missing dummy-load answer

The other files in `tests/` cover the rest of sdrdsp, one file per module
(inventions, gadgets, weak signals, TDOA, GPS, the accelerator and more);
layout and markers are in [docs/testing.md](../docs/testing.md).

CI runs all of them on Debian 13 and Ubuntu 26.04.

## Still to verify on the real radios

Written and tested against recordings only. On first contact, expect to check:
Soapy setting names per driver version (`biastee`, `direct_samp`, `xb200`:
`SoapySDRUtil --probe="driver=bladerf"` lists them), gain ranges, the
bladeRF's XB-200 auto filter choice, and real CPU load with `multi` on the i5.
