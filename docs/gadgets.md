# Gadgets: Flipper Zero and Mayhem style toys

Eleven small tools in the spirit of the Flipper Zero's Sub-GHz apps and the
PortaPack Mayhem firmware, for the radios in the box: move captures between
a Flipper, the PortaPack and the PC, find out what a burst on 433 MHz is,
catch everything that keys up, collect the sensors in the neighbourhood,
hunt a fox, read FLEX pages, APRS packets and 5-tone calls from a
recording, and, for licensed amateurs,
paint the waterfall, page your own pager and chat between your own radios.

```sh
python3 -m sdrdsp gadget --help
```

| Gadget | Inspired by | What it does | Hardware |
| --- | --- | --- | --- |
| [`convert`](#capture-swap) | Flipper Sub-GHz files, Mayhem Capture/Replay | `.sub`, `.C16`/`.C8` and SigMF, either way | none (files) |
| [`pulses`](#pulse-analyzer) | ProtoView, Mayhem SubGhzD | bursts, line code, bits, chip family | none (files) |
| [`hunt`](#signal-hunter) | Mayhem Signal Hunter, Flipper Frequency Analyzer | a recording of every burst, with its analysis | any receiver |
| [`bestiary`](#sensor-bestiary) | Flipper Weather Station | every rtl_433 device type heard, with achievements | RTL stick + rtl_433 |
| [`fox`](#fox-hunt-meter) | Mayhem Fox Hunt / Level | level bar and a beep that rises | any receiver, directional antenna |
| [`paint`](#waterfall-painter) | Mayhem Spectrum Painter | text or a picture on a waterfall | file; HackRF/bladeRF with a licence |
| [`pocsag`](#pocsag-pages) | Mayhem POCSAG TX/RX | make and read pager messages | file; HackRF/bladeRF with a licence |
| [`flex`](#flex-pages) | Mayhem FLEX RX, PDW | make (file only) and read FLEX 1600 pages | none (files) |
| [`selcall`](#5-tone-calls) | Mayhem ZVEI/CCIR RX | make and read 5-tone calls (ZVEI, CCIR, EEA, EIA) | none (files) |
| [`aprs`](#aprs-packets) | Mayhem APRS RX, Dire Wolf | APRS and packet frames in a recording | none (files) |
| [`chat`](#ham-chat) | Flipper Sub-GHz Chat | text messages between your own radios | file; HackRF/bladeRF with a licence |

Only numpy is needed. A live radio needs python3-soapysdr; transmitting
needs GNU Radio (the sdrdsp package). Like the rest of the repository, all
of this is built and tested against simulated signals and files.

## What is not here, on purpose

Nothing replays, clones or brute-forces other people's remotes, garage
doors or car keys, nothing touches rolling codes beyond naming them, and
nothing jams. The pulse analyzer recognises a KeeLoq-style rolling-code
burst only to tell you that is what it is. A `.sub` converted to SigMF is a
recording to look at; this tool has no command to play it back on air.

## Transmitting: the rules

`paint`, `pocsag send` and `chat send` write a SigMF file by default
(`--out`, 48 kS/s centred on `--freq`) and key nothing. They transmit only
with `--tx hackrf` or `--tx bladerf`, and then:

1. **Band check.** The full signal and the radio's local oscillator (LO)
   must fit inside one [allowed TX band](transmit.md#limits). The shared
   planner checks 100 kHz below the signal first and tries 100 kHz above if
   the lower LO falls outside the band. It also checks the offset against
   the sample rate before opening the radio.
2. **Identification.** `--callsign` is required; every transmission ends
   with `DE <CALL>` in Morse (an FM tone for FM signals). Chat messages
   also carry the callsign as their AX.25 source.
3. **Dummy load first.** `--dummy-load` confirms a dummy load or a
   filtered antenna; the HackRF and bladeRF put out strong harmonics.
4. **TX guard.** Before the gadget opens the device, sdrbox pauses receive
   stations near the full signal span, including LO leakage. If the radio
   fails to open, the gadget releases the guard. Use `--no-guard` only
   when no receiver can be affected.

Pick a frequency your national band plan sets aside for the mode (digital
or experimental segments) and keep the power at the lowest gain.

## Capture swap

```sh
python3 -m sdrdsp gadget convert remote.sub remote.sigmf-meta          # Flipper -> SigMF
python3 -m sdrdsp gadget convert CAPTURE_0001.C16 capture.sigmf-meta    # Mayhem -> SigMF
python3 -m sdrdsp gadget convert capture.sigmf-meta burst.sub --mode ook
python3 -m sdrdsp gadget convert burst.sub BURST.C16 --rate 500k        # for the PortaPack
```

- **Flipper `.sub`** (`Flipper SubGhz RAW File`, version 1): `RAW_Data`
  lines are signed durations in µs (positive = carrier, negative = off),
  at most 512 per line. `BinRAW` files (`Bit_RAW`/`Data_RAW` at one `TE`
  per bit) are read too. Key files (`Protocol: Princeton` and the like)
  hold a decoded code but no timings, so they cannot become IQ.
- **Mayhem `.C16` / `.C8`**: interleaved signed I/Q (16 bit little-endian,
  or 8 bit) with a `.TXT` of the same name holding `center_frequency=` and
  `sample_rate=` (and `latitude=`/`longitude=` with a GPS fix, kept as
  SigMF metadata).
- **`.sub` to IQ** keys a carrier with the durations (OOK presets) or
  switches between two tones (2-FSK presets, deviation from the preset
  name); `--rate` sets the sample rate (1 MS/s default).
- **IQ to `.sub`** finds the strongest signal (or `--offset`), filters it,
  and slices the envelope (OOK) or the sign of the frequency (FSK, `--mode
  fsk`) halfway between noise and signal, at most 12 dB under the signal,
  with hysteresis. Glitches under 20 µs are merged away.

Mayhem can also open `.sub` files itself (the Flipper `.sub` support in its
file browser), so a `.sub` is often the easiest way between the three.

## Pulse analyzer

```sh
python3 -m sdrdsp gadget pulses remote.sub --diagram
python3 -m sdrdsp gadget pulses hunt/hunt-20261215T120000-0001-433.920M.sigmf-meta --json
```

The analyzer cuts the pulses into frames at long silences, clusters mark and
space lengths (30 % tolerance), takes the shortest as TE, and tries line
codes in turn: **Manchester** (every duration 1 or 2 TE), **PWM** (the mark
length carries the bit, the period stays the same: the EV1527/PT2262 family),
**pulse distance** (fixed mark, the space carries the bit: many weather
sensors), else **NRZ** at one bit per TE. Identical frames are counted as
repeats. Then it names the families the frame looks like:

| Family | Clue |
| --- | --- |
| EV1527-style learning-code remote | PWM, 24 bits, TE 180-600 µs |
| PT2262/SC5262-style fixed-code remote | the same, and the pairs are valid tri-state digits |
| KeeLoq-style rolling-code remote | PWM, 64-67 bits (identified only) |
| Nexus/Rubicson-style weather sensor | pulse distance, 32-40 bits, mark 350-700 µs |
| Oregon Scientific v2.1/v3-style sensor | Manchester, TE 400-1100 µs |
| TPMS-style tyre sensor | Manchester, TE 35-110 µs, 48-128 bits |
| Doorbell or simple button | short PWM code repeated 8 or more times |

A family is a hint from timing alone; `rtl_433 -r file` is the real decoder
for the ~250 protocols it knows. `--diagram` draws the first pulses as text
(`█` carrier, `_` silence, `/` a shortened long gap).

## Signal hunter

```sh
python3 -m sdrdsp gadget hunt --simulate                         # a made-up busy band
python3 -m sdrdsp gadget hunt --source rtlsdr --band 433 --out /srv/sdr/hunt
python3 -m sdrdsp gadget hunt --source file:/srv/sdr/band.sigmf-meta --threshold 10
```

The band is watched in 1 ms frames (four averaged 512-point FFTs at 2 MS/s,
three neighbouring bins together). Every bin keeps its own noise floor,
following over about 4 s, so a steady carrier fades into it while a burst
stands out. A catch starts when a bin is `--threshold` dB (12) over its
floor, with 5 ms from before the trigger, and ends after `--hold` ms (30)
of quiet or at `--max` ms (3000; then whatever kept it on joins the floor).
The DC spike of cheap radios is ignored.

Each catch becomes a small SigMF recording (ci16, band centre as its
frequency) and a line in `hunt.jsonl`:

```json
{"time": 1797300000.0, "freq": 434119219, "offset": 199219, "duration_ms": 215.2,
 "peak_db": 31.6, "snr_db": 56.5, "cut": false, "modulation": "ook",
 "summary": "pwm 24 bits TE 344 µs x4: 05A3C1 (EV1527-style learning-code remote ...)",
 "families": ["EV1527-style learning-code remote (20-bit ID + 4 buttons)"],
 "encoding": "pwm", "hex": "05A3C1", "file": "hunt-20261215T120000-0001-434.119M.sigmf-meta"}
```

`--band` picks 433 (433.92 MHz), 868 (868.5 MHz), 315 or 915 (other
regions) at 2 MS/s; `--freq` and `--rate` override. `--no-save` keeps only
the log. As an sdrbox station (`run: sdrdsp`, `command: hunt`) the hunter
gets its radio like any other job and writes to `<data dir>/hunt`
(`/srv/sdr/hunt`), where the **Gadgets** panel on the dashboard's Tracking page shows the latest
catches (`sdrbox serve --hunt-dir` for another folder):

```yaml
stations:
  hunter-868: {device: nesdr, run: sdrdsp, command: hunt, band: 868, threshold: 12}
```

`band`, `freq`, `rate`, `gain`, `settings`, `threshold`, `out` and
`seconds` are passed on; the hunter only listens, and sdrbox still refuses
any other gadget as a station.

Catches of other people's devices are metadata (time, frequency, timing,
family): keep them on the box.

## Sensor bestiary

```sh
rtl_433 -F json | tee -a ism.jsonl | python3 -m sdrdsp gadget bestiary
python3 -m sdrdsp gadget bestiary ism.jsonl
python3 -m sdrdsp gadget bestiary --db /var/lib/sdrbox/messages.db --days 30
```

Every rtl_433 model heard is a species: weather (☂), tyre (◎), doorbells
and buttons (♪), meters (▤), security (⚑) or other. Each gets a count, the
number of different individuals (a salted hash of model, ID and channel:
IDs are never shown) and a rarity: **common** (50 a day or more),
**uncommon**, **rare** (under 2 a day) or **shiny** (heard once). Then the
achievements: First catch, Collector (10 species), Naturalist (25),
Weather watcher, Tyre whisperer, Ding dong, Meter reader, Shiny hunter,
Crowd (one species with 10 individuals), Night owl (a catch between 01:00
and 05:00) and Two bands (433 and 868 MHz).

The **Gadgets** panel (Tracking page) builds the same list from the message store
(rtl_433 stations, last 30 days) with a random salt kept in
`/var/lib/sdrbox/bestiary.salt` (`--bestiary-salt`). The
[ISM census](inventions.md#ism-census) counts and locates the same
transmitters; the bestiary is its playful side.

## Fox-hunt meter

```sh
python3 -m sdrdsp gadget fox --simulate --audio - | aplay -f S16_LE -r 8000
python3 -m sdrdsp gadget fox --source airspy --freq 145.5M --audio - | aplay -f S16_LE -r 8000
python3 -m sdrdsp gadget fox --source file:/srv/sdr/walk.sigmf-meta --freq 145.5M --audio walk.wav
```

Ten times a second the channel level (`--bw`, 12 kHz) becomes a bar with a
slowly falling peak marker, and a beep whose pitch climbs from 300 Hz to
2 kHz over 40 dB above the quietest level of the last minute, beeping faster
as it climbs. Walk with a directional antenna and follow the pitch. A radio
is tuned 100 kHz below the fox so the DC spike stays out of the channel.
In the last metres the meter saturates: add an attenuator, or turn so your
body shields the antenna and listen for the dip.

The **Fox hunt** panel on the dashboard's Tracking page does the same in the browser on any
free radio, and keeps readings with bearings and places to work out where
the bearings cross: [tracks.md](tracks.md#fox-hunt). The [Point page](pointing.md) does it on
a phone, with a compass rose.

## Waterfall painter

```sh
python3 -m sdrdsp gadget paint --text "N0CALL ~" --freq 432.3M --callsign N0CALL
python3 -m sdrdsp gadget paint --image logo.pgm --width 10k --freq 432.3M --callsign N0CALL \
  --tx hackrf --dummy-load
```

Each picture row is `--row-seconds` (0.08 s) of signal: one tone
per column across `--width` (8 kHz), as loud as the pixel is bright, with
random phases so the peak power stays low. The bottom row goes first, so a
waterfall that scrolls down (SDR++, OpenWebRX, GQRX) shows it upright;
`--top-first` for the other kind. Text uses a built-in 5x7 font (`~` is a
heart), `--scale` 2 by default. Pictures: PGM/PBM out of the box, PNG/JPEG
with python3-pil, shrunk to `--max-columns` (120). Check the result before
going on air: open `paint.sigmf-meta` in the capture workbench on the dashboard's Lab page
(`sdrbox replay`, [workbench.md](workbench.md)), Inspectrum or SDR++.

## POCSAG pages

```sh
python3 -m sdrdsp gadget pocsag send --ric 1234 --text "dinner at 7" --freq 439.9875M \
  --callsign N0CALL
python3 -m sdrdsp gadget pocsag decode pocsag.sigmf-meta
python3 -m sdrdsp gadget pocsag decode band.sigmf-meta --freq 439.9875M --baud auto --json
python3 -m sdrdsp gadget pocsag send --ric 1234 --kind numeric --text "0123 456" \
  --freq 439.9875M --callsign N0CALL --tx hackrf --dummy-load
```

Full POCSAG: 576-bit preamble, batches of a sync word and 16 codewords,
BCH(31,21) plus parity, alphanumeric (7-bit), numeric (BCD) or tone-only
pages, 512/1200/2400 baud, 2-FSK at ±4.5 kHz (a 1 is the lower tone). The
decoder reads either polarity and:

- fixes up to two wrong bits per codeword (BCH syndrome table; the parity
  bit refuses three);
- finds a sync word with up to two wrong bits, and keeps the batch timing
  of a page whose sync is lost (up to two batches) while its codewords keep
  checking;
- measures and removes a carrier offset of up to ±4 kHz, and follows a
  transmitter whose bit clock is a little fast or slow;
- reads a codeword it cannot fix as it is and says so, instead of dropping
  the rest of the message;
- tells alphanumeric from numeric by content, and with `--charset DE`
  shows `[ \ ] { | } ~` as Ä Ö Ü ä ö ü ß, as German pagers do.

`decode` tries every speed unless `--baud` names one, cuts the recording
into transmissions (power above the noise floor) so each sender gets its
own bit clock, and reads long recordings in overlapping one-minute blocks
(`--max-seconds`, one hour by default); each page comes with its speed, the
second it started, its level in dBFS and how many bits were fixed. On
synthetic pages with 1 % of the bits wrong it reads 17 of 20 where the
previous decoder read none (simulated signals only; see the pull request
for the measurements). The dashboard's
[Pagers panel](dashboard.md#pagers-panel) runs the same decoder on a
recording, has a self-test, and starts multimon-ng on a radio for live
pages. Use it
to make known-good pages for the `decoder: multimon` stations without a
transmitter, or to page your own pager on a 70 cm amateur pager channel
(the ham paging network in many countries uses 439.9875 MHz). Only page
addresses (RICs) that are yours.

## FLEX pages

```sh
python3 -m sdrdsp gadget flex send --capcode 1234567 --text "FIRE ALARM" --out flex --freq 929.6125M
python3 -m sdrdsp gadget flex decode flex.sigmf-meta
python3 -m sdrdsp gadget flex decode band.sigmf-meta --freq 929.6125M --json
```

FLEX is the other big paging protocol: 2-FSK at 1600 bit/s and ±4.8 kHz,
frames of 1.875 s. `decode` reads the 1600 bit/s 2-level mode from a SigMF
recording (the 3200 bit/s and 4-level modes are named when their sync is
heard, not decoded): the frame's cycle and frame number, and for each page
its capcode and its alphanumeric, numeric or tone-only message, with the
fragment flag (K complete, F and C for parts of a long message) and how
many bits were fixed. Every word is repaired up to two wrong bits; a word
that cannot be repaired shows as `?` in its own page and costs no other
page. The carrier offset comes from both tone peaks, so a frame of idle
words (all on one tone) does not pull it off. Short addresses only
(capcodes 1 to 1933312); a page to a long two-word address is skipped.

`send` writes one frame as a SigMF NBFM recording for testing the live
decoders; it never transmits. `tests/test_flex.py` checks that multimon-ng
reads what it writes (alphanumeric, numeric and tone pages). On synthetic
frames with noise added it read all three test pages where multimon-ng,
fed the same signal as audio, read half a page or none (simulated signals
only).

## 5-tone calls

```sh
python3 -m sdrdsp gadget selcall send 12245 --standard CCIR --out call.wav
python3 -m sdrdsp gadget selcall decode call.wav
python3 -m sdrdsp gadget selcall decode band.sigmf-meta --freq 466.0M --standard ZVEI1 --json
```

Fire brigades, taxis, utilities and some amateur repeaters call a radio
with a sequence of audio tones, one per digit and no gaps between them; a
digit sent twice in a row goes out as the repeat tone E (12245 is sent as
12E45). `decode` reads ZVEI1, ZVEI2, ZVEI3, PZVEI, DZVEI, CCIR, EEA and EIA
(`--standard` to pick) from a SigMF NBFM recording or a WAV of FM audio,
and prints each call's number, its tones as sent, the standard and the tone
length it measured. It measures each window's energy at the sixteen tones
(and 1.5 % either side, for radios whose oscillator is off), counts a
window when one tone clearly stands above the rest, and joins the tones of
a call. Digits 0 to 9 sound the same in ZVEI1, ZVEI2, ZVEI3 and PZVEI, so a
call without letters is named ZVEI1; CCIR and EEA share their tones and
differ in tone length (100 and 40 ms), which `decode` tells apart. `send`
writes a test call for the live decoders (multimon-ng, the
[Pagers panel](dashboard.md#pagers-panel)) as a WAV, or as a SigMF NBFM
recording with `--freq`; it never transmits. On synthetic calls it read 12
of 12 with white noise twice the tones' level (RMS) and 9 of 12 at two and
a half times, and found no calls in six minutes of FM noise (simulated
signals only).

## APRS packets

```sh
python3 -m sdrdsp gadget aprs decode aprs.sigmf-meta
python3 -m sdrdsp gadget aprs decode band.sigmf-meta --freq 144.8M --json
python3 -m sdrdsp gadget aprs decode scanner.wav --all
```

A built-in AFSK 1200 receiver (`sdrdsp/afsk_rx.py`, numpy only), so a
recording can be read without Dire Wolf: a SigMF NBFM recording (the
channel at `--freq`, or the centre), or a WAV of FM audio from a scanner,
a sound card or Dire Wolf's own input. Each frame comes out as a TNC2 line,
as Dire Wolf prints it, with what the APRS parser makes of it underneath
(position, speed, altitude, weather, Mic-E message, digipeaters); `--json`
gives one object per frame, `--all` adds AX.25 frames that are not APRS.

How it reads a frame:

- the mark and space tone energy over each bit, in five slicers that weigh
  the two tones differently, because radios tilt one against the other
  (pre- and de-emphasis);
- a bit clock that follows the transmitter (a phase-locked loop on the
  tone changes, up to 3 % fast or slow), each bit read at the middle of its
  slot;
- NRZI, HDLC flags and bit stuffing, and the frame check; a frame that
  fails it is tried again with one bit, or one symbol, changed among the
  twelve bits read with the least margin, and kept only if the check then
  passes and the addresses are valid callsigns;
- every frame once, whichever slicer found it.

Long recordings are read in chunks and decoded in overlapping 30-second
blocks (`--max-seconds`, one hour by default). On synthetic packets it
read 8.8 of 10 in heavy noise where the chat gadget's old reader read 5.2,
and 8.0 of 10 with the space tone 12 dB down where the old one read 3.0
(simulated signals only; a minute of audio takes about half a second).

The parser (`sdrdsp/aprsparse.py`) is the one sdrbox's traffic map and the
APRS invention use: plain positions with ambiguity, compressed, Mic-E (with
its message, altitude and ambiguity), objects and items (killed ones
too), raw GPS sentences, Maidenhead squares, every weather field,
telemetry, PHG/RNG, `!DAO!` extra precision, and third-party packets.
APRS-IS hops (`TCPIP*`, `qAR` and the like) are not counted as digipeaters.

## Ham chat

```sh
python3 -m sdrdsp gadget chat send "anyone on?" "testing the box" --freq 432.6M --callsign N0CALL
python3 -m sdrdsp gadget chat listen --source file:chat.sigmf-meta
python3 -m sdrdsp gadget chat listen --source rtlsdr --freq 432.6M
```

A message is an AX.25 UI frame from your callsign to `SDRCHT`, sent as
AFSK 1200 on narrow FM (3 kHz deviation): the same signal as packet radio
and APRS, so Dire Wolf or any TNC reads it too. `listen` decodes it with the
[APRS receiver](#aprs-packets) from a recording or live, two-second blocks
overlapping so no message is cut;
`--all` prints every AX.25 UI frame, not only chat. Two boxes, or the box and
a handheld with a TNC, can talk this way; keep it to an amateur band and
identify, as above.

## Code and tests

- `sdrdsp/gadgets/`: `captures.py` (formats, pulses to and from IQ),
  `pulses.py` (analyzer), `hunt.py`, `bestiary.py`, `fox.py`, `paint.py`,
  `pocsag.py`, `flex.py`, `selcall.py`, `chat.py`, `txpath.py` (the only path to a transmitter),
  `samples.py` (made-up example signals), `cli.py`. The AFSK receiver is
  `sdrdsp/afsk_rx.py`, the APRS parser `sdrdsp/aprsparse.py` (sdrbox ships
  the same file).
- `sdrbox/src/sdrbox/gadgets.py` and `static/gadgets.js`: the dashboard
  panel and `GET /api/gadgets`.
- `tests/test_gadgets.py`: round trips through every format and modulation,
  the analyzer on each family, the hunter on a busy simulated band, POCSAG
  two-bit repair, damaged syncs, noise, offset and clock errors, chat
  through a 960 kS/s recording, the band check and the callsign rule.
  `tests/test_flex.py`: FLEX words, frames, noise, offset, a damaged word,
  file blocks and multimon-ng reading our frames. `tests/test_selcall.py`: every 5-tone standard, repeats, noise, an
  oscillator error and file blocks. `tests/test_afsk_rx.py`: the receiver against noise, tone tilt, speed
  errors, repairs and file blocks; `tests/test_aprsparse.py`: every APRS
  format. `sdrbox/tests/test_gadgets_panel.py`: the panel.
