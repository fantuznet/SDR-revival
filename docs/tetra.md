# TETRA network monitor

The box can tell which TETRA networks and cells are on the air around it,
how busy each carrier is and how much of its signalling is encrypted. It
reads only what every TETRA base station broadcasts in the clear so that
terminals can find and join it. The decoder is the box's own
(`sdrdsp/tetra/`, numpy only). OpenWebRX+ has a TETRA mode as well
(dxlAPRS). It plays the speech of one unencrypted carrier and does not list
networks or cells.

Evidence level (see [support-levels.md](support-levels.md)): tested on
synthetic signals, whose bit stream
[osmo-tetra](https://osmocom.org/projects/tetra/wiki)'s `tetra-rx`, an
independent decoder, also reads in CI, and **on real signals on 2026-12-24**.
A bladeRF x115 (5 MS/s, gain 45 dB, 4 s per recording) found four Swiss
networks on 13 carriers between 420 and 431 MHz. Up to 213 synchronisation bursts
per main carrier passed their checksum, with SYSINFO on each. The eight
main carrier readings put the radio's error at 0.13 to 0.21 ppm, except one weak
carrier next to a strong one (-0.24 ppm). A DAB+ measurement minutes
later gave 0.17 ppm. The 10 MHz GPS clock was not connected that day, and
no second decoder has read these recordings
([#200](https://github.com/fantuznet/sdr-revival/issues/200)).

## What it reads, and what it never reads

| Read | From |
| --- | --- |
| Network: mobile country code (MCC), network code (MNC), colour code | BSCH in every synchronisation burst (fixed scrambling, no key) |
| Cell: main carrier and uplink frequency, location area, services offered, whether air interface encryption is offered, minimum access level | SYSINFO in the BNCH |
| Security: class 1, 2 or 3 and whether radios must authenticate | extended services in SYSINFO, sent by some cells |
| Neighbour cells: cell number, main carrier and uplink, location area, network if it is another one, load | D-NWRK-BROADCAST, a message to every radio, sent every few seconds by cells that say so in their synchronisation burst |
| Carriers handed out: where the cell sends radios for a call, and how often | channel allocation in the header of clear MAC-RESOURCE messages |
| Timing: timeslot, frame and multiframe numbers, sharing mode | BSCH |
| Load: the share of slots the base station marks as traffic | access-assignment field of every slot |
| Encryption in use: the share of signalling PDUs flagged encrypted | encryption-mode field of each MAC-RESOURCE header |
| Your radio's frequency error (ppm) | the measured main carrier against the frequency the cell announces |

Never read: voice, short data messages, group or subscriber identities
(MAC addresses are skipped, never returned), call content of any kind.
Only one kind of message is opened: the network broadcast, and only when it
is sent in the clear to the address that means everybody. Of a clear message that
sends radios to another carrier, the carrier number is counted. Who is sent there
is stepped over.
Traffic slots are counted and not decoded at all. Recording the speech and text
messages of clear traffic is a separate job with its own permission, `sdrdsp calls`: see
[clear-traffic.md](clear-traffic.md). This monitor does not use it. There is **no
decryption** in the box, and a test fails if decryption or speech
functions appear in `sdrdsp/tetra/`. Decrypting with keys you hold
yourself (your own lab network) is out of scope for now: it would need a
TETRA lab base station, which needs its own licence.

In Switzerland and France the 380-400 MHz public-safety networks are
TETRAPOL (Polycom, INPT), not TETRA. The monitor does not read TETRAPOL;
the `trunk-id` experiment names it from the waveform. TETRA in these
countries is mostly civil: transport, airports, utilities, industry, in
410-430 and 450-470 MHz.

Telecommunications secrecy: in Switzerland and France company and
public-service radio is not meant for the public, and its content is
protected. The monitor reads only the broadcast system information, not
content. The dashboard panel shows your region's note. Check your local
law before you keep or share even this information.

### Security classes

The class says what the cell **offers**. The share of encrypted signalling
says what is **used**.

| Class | Meaning |
| --- | --- |
| 1 | No air interface encryption |
| 2 | Encryption with a fixed key (SCK) that all radios share |
| 3 | Encryption with keys that change: one per radio (DCK) and one per area (CCK). Radios always authenticate |

"Clear radios accepted too" means that the cell also serves class 1 radios.
The bit layout is that of ETSI EN 300 392-7 clause A.8.77. It was checked
against an independent implementation
([tetra-bluestation](https://github.com/MidnightBlueLabs/tetra-bluestation)),
not yet against a real network whose class is known.

### Neighbour cells

One receiver sees the layout of a network, also of cells too far away to
hear. A neighbour whose band or network is left out in the message shares
it with the cell that announces it. A long list comes in fragments over
several frames, which the decoder puts together. A live scan of 2.5 s
catches the message only now and then, so the panel keeps what it heard
during the chosen period.

## How it works

```mermaid
flowchart LR
    iq["IQ<br/>36 kS/s - 20 MS/s"] --> ch["one FFT:<br/>shift, filter,<br/>144 kS/s"]
    ch --> dem["pi/4-DQPSK:<br/>RRC 0.35, timing,<br/>4th-power frequency"]
    dem --> grid["slot grid from<br/>training sequences"]
    grid --> bsch["BSCH: Viterbi,<br/>CRC, MCC/MNC/CC"]
    bsch --> seed["scrambling seed<br/>from the identity"]
    seed --> rest["SYSINFO, slot use,<br/>PDU headers,<br/>neighbour cells"]
```

* Physical layer: 18 000 symbols/s, 255 symbols (510 bits) per slot,
  continuous downlink. The receiver tries eight timing phases and picks the
  one with the strongest pi/4-DQPSK line, removes up to ±2.25 kHz of
  residual frequency error with the 4th power of the phase steps, and
  re-estimates both every 24 slots, so a 20 ppm sample clock is no
  problem.
* Slot grid: the 38-bit synchronisation training sequence and the two
  22-bit normal training sequences, correlated on soft bits.
* Channel coding: CRC-16, the rate-1/4 K=5 mother code punctured to 2/3
  (soft-decision Viterbi, all blocks of a recording at once), block
  interleaving, and the 32-bit scrambler seeded with the network identity;
  RM(30,14) for the access-assignment field.
* Scan: the averaged spectrum of a wideband recording, every 25 kHz raster
  channel (with the 6.25 and 12.5 kHz offsets) at least 8 dB above the
  noise and not merely the flank of a stronger neighbour. Each channel is
  cut out of one FFT of the recording. Once a main carrier has given the
  radio's error, the remaining channels are tuned with it.

Budgets: a single-carrier decode reads at most 120 s of a recording, in
24-slot chunks; a scan decodes at most 16 channels (`--max`, up to 64),
strongest first, from 4 s; the generator writes at most 60 s and 40 M
samples; a message in fragments may have 2048 bits; the panel reads the
message store one hour at a time (at most 10 000 results, or that many per
five minutes in a busier hour; 7 days)
and keeps at most 200 carrier rows and 200 neighbour cells per network.

## Use

```sh
python3 -m sdrdsp tetra demo                     # self-test, no radio
python3 -m sdrdsp tetra bands                    # bands, captures per radio
# record a slice of a band, then scan it
python3 -m sdrdsp record hackrf 420M --rate 10M --seconds 4 --out /srv/sdr/tetra
python3 -m sdrdsp tetra scan /srv/sdr/tetra.sigmf-meta
python3 -m sdrdsp tetra decode /srv/sdr/tetra.sigmf-meta --freq 420.1125M
# live: one scan per 2.5 s block, one JSON line each
python3 -m sdrdsp invent live tetra hackrf --freq 420M
```

Frame 18, which carries the synchronisation bursts, comes once per
multiframe (1.02 s), so record at least 1.1 s; 3-4 s gives several bursts.
Any radio works. A 2.4 MS/s RTL-SDR sees about 2 MHz, an Airspy R2 9 MHz,
a HackRF about 18 MHz and a bladeRF up to 30 MHz. To cover a network or a
band with several radios, let the box divide it between them:
[network-watch.md](network-watch.md).

`sdrdsp tetra synth OUT --freq F [--encrypted 0.3 --traffic 0.2]` writes a
made-up carrier (SigMF). With `--bits FILE` it also writes the bit stream
one byte per bit, which osmo-tetra's `tetra-rx` reads directly.

## Compare a scan with an independent GPSDO reading

Use an authorised recording and measure the receiver error against a
known reference independently, at the same settings. The example assumes
a HackRF at 32 dB and a receiver reading 0.1 ppm high. Substitute the
actual values. A GPS fix or PLL flag alone cannot establish a 0 ppm error.

```sh
sdrdsp tetra scan /srv/sdr/tetra.sigmf-meta > scan.json
sdrdsp tetra verify scan.json --source recording --radio hackrf --gain-db 32 --gpsdo-ppm 0.1
```

The sign matches the scan. A measured frequency above the advertised
main carrier gives a positive error. `sdrbox calibrate ppm` and
`sdrdsp calibrate dab` report the error of the radio's **clock**, which has
the opposite sign: a slow clock (-0.17) makes every signal read high
(+0.17). Turn the sign around before using their result here. The verifier recomputes ppm from
those two frequencies for each main carrier with at least two valid BSCH
decodes, MCC/MNC and SYSINFO. It ignores the scan's rounded ppm summary.
Check the reported network against the expected network separately.

| Result | Interpretation |
| --- | --- |
| `pass` (exit 0) | At least one eligible carrier. All agree with the reference within 0.5 ppm, inclusive. |
| `fail` (exit 1) | All eligible carriers differ by more than 0.5 ppm. |
| `inconclusive` (exit 1) | Missing `--gpsdo-ppm`, no eligible carrier, or conflicting measurements. |
| Input error (exit 2) | Check the JSON, gain, reference and input limits. |

Use `--source synthetic` for generated samples. The source, radio family,
gain and independent reference are operator declarations. The command
opens only the saved scan (regular file, at most 256 KiB and 64 carrier
rows). It cannot certify the hardware or recording origin. The full scan
contains the recording path. Keep it private and review even the smaller
comparison report for local restrictions before sharing. See the
[field checklist](field-checklist.md) for the remaining evidence.

## Dashboard

The **TETRA networks** panel on the Decoders page:

* **Monitor live**: pick a radio and a centre frequency (default 420 MHz).
  The radio runs the `tetra` experiment, tuned to the middle of the slice.
  Its results go into the message store and the panel folds them into one
  row per carrier. "Last day" really covers the day, however many scans
  were made since. **Traffic** is the share over all scans of the period, since one
  scan of 2.5 seconds easily falls between two calls. Beside a running monitor the
  panel shows which slice the radio really received, which depends on its sample rate.
* **Scan a recording** from the data folder.
* **Neighbour cells they announce**: main carrier, location area, load, and
  whether the box hears that cell too.
* **Self-test**: two made-up networks, three carriers, one encrypted, and
  the neighbour cells one of them announces.

API: `GET /api/tetra?hours=24`, `GET /api/tetra/files`,
`POST /api/tetra/listen` (`{"device": "hackrf", "freq": "420M"}`),
`POST /api/tetra/scan` (`{"path": "recordings/x.sigmf-meta"}`),
`POST /api/tetra/demo`, `POST /api/tetra/cancel`. A station in the
stations file does the same:
`tetra: {device: hackrf, run: sdrdsp, command: invent, name: tetra, freq: 420M}`.

## Compared with other open-source TETRA receivers

| Project | What it does | Why the box does not use it directly |
| --- | --- | --- |
| [osmo-tetra](https://osmocom.org/projects/tetra/wiki) (Osmocom, AGPL) | Reference lower and upper MAC, GNU Radio demodulators, MM/CMCE parsing; recent versions include TEA ciphers and a key file | Packaged only in Debian testing; prints subscriber addresses, can dump voice, ships cipher code. Used in CI as the reference decoder |
| telive / osmo-tetra-sq5bpf | Live voice and SDS listening on top of osmo-tetra, neighbour cell lists | Built around content. The box records the speech and texts of clear traffic in a job of its own, with its own permission ([clear-traffic.md](clear-traffic.md)) |
| [tetra-bluestation](https://github.com/MidnightBlueLabs/tetra-bluestation) (Apache-2.0) | A TETRA base station in Rust, for your own lab network | It transmits. Its PDU definitions served as a second source for the security class |
| [TETRA-Kit](https://www.rtl-sdr.com/tetra-kit-a-new-open-source-tetra-decoder) | C++ decoder with a recorder for calls and SDS | Same: built around content |
| [sdrtrunk](https://github.com/DSheirer/sdrtrunk) (Java, GPL-3.0) | Trunked radio on a pool of radios; its README now lists TETRA (and TETRAPOL) decoders with audio | A desktop application built around calls |
| SDR# / SDR++ TETRA plugins | Demodulator and network info inside a GUI | Windows/GUI-bound, not scriptable on a headless box |

Ideas taken: osmo-tetra's soft bit stream format for interoperability
(`--bits`), showing the network list first, and the neighbour cells of
osmo-tetra-sq5bpf. In CI, osmo-tetra's `tetra-rx` takes the same
neighbour-cell messages, whole and in fragments, out of our signal.

## Not yet

* The security class was read from made-up signals only, not yet from a
  network whose class is known. Neighbour cells were read on real networks on
  26 December 2026 ([network-watch.md](network-watch.md#how-far-it-is-proven)),
  but not compared with a known list
  ([#296](https://github.com/fantuznet/SDR-revival/issues/296)).
* Secondary control channels and carriers without sync bursts are reported
  only as "pi/4-DQPSK, no sync burst".
* DMR has its own decoder and live monitor: [DMR networks](dmr.md). Several
  radios can watch both together: [network-watch.md](network-watch.md).
