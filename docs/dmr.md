# DMR networks

The box can find every Digital Mobile Radio (DMR) channel in a slice of a
band, live or in a recording, and tell what each one says about itself:
colour code, how busy its two time slots are, which Tier III network it
belongs to and whether calls are flagged as encrypted. The decoder is the
box's own (`sdrdsp/dmr/`, numpy only) and the sibling of the
[TETRA monitor](tetra.md).

Evidence (see [support-levels.md](support-levels.md)): **simulated**, plus
one public off-air sample. [DSDcc](https://github.com/f4exb/dsdcc), an
independent decoder, reads the made-up signal in CI, and both agree on
the DMR repeater sample in DSDcc's source package: colour code 4, slot 1
idle, slot 2 in use. The box also reads its calls as clear. That sample is
audio after the FM detector, turned back into IQ for the test. A second
independent decoder, [dsd-fme](https://github.com/lwvmobile/dsd-fme), reads
the made-up Tier III control channel in CI and agrees on the channels handed
out and how often, the frequencies sent with them, the channel plan, the site, its own
control channels and its neighbours. On
2026-12-24 a bladeRF x115 (2.5 MS/s, gain 45 dB) recorded an **amateur
repeater**: listed at its frequency with the published colour code,
10.5 dB over the noise, 131 syncs in 4 s, readable share 1.0. Both slots
were idle. The live monitor on the same radio (5 MS/s) listed that
repeater in two blocks in a row, also without a call. On 2026-12-26 the
live monitor on an Airspy R2 heard **two calls, one in each time slot**: 3.5 s
of speech time in slot 1 of one amateur repeater, with the published colour
code, and 2.2 s in slot 2 of another. Neither was encrypted. A comparison with a
DMR radio is still open
([#235](https://github.com/fantuznet/SDR-revival/issues/235)).
Neighbour sites and vendor names are checked against one Tier III and two
Capacity Plus blocks received off the air, published with the tests of
ok-dmrlib and SDRTrunk. Channel plans, channels handed out, Connect Plus and
XPT are checked on made-up signals only.

## What it reads, and what it never reads

| Read | From |
| --- | --- |
| Channel frequency and level | the spectrum and the carrier offset |
| Repeater, radio without a repeater, or direct mode with its slot | the sync word |
| Colour code (0-15) | slot type and embedded signalling of most bursts |
| Use of each slot: voice, data, control or idle | slot types and sync, with the slot number from the repeater's announcement channel (CACH) |
| Tier III network size, network number and site, control channel or not | Short LC and the control blocks C_ALOHA and C_BCAST |
| Channels handed out: the channel number a Tier III control channel sends radios to, and how often | channel grants (the numbers of who calls whom are stepped over) |
| When, inside a live block: a number was handed out, and a slot of a Tier III traffic channel was in use | the same grants, and the slot types. Only for matching [numbers to frequencies](network-watch.md#dmr-channel-numbers) |
| Neighbour sites, their channel number and whether they are connected | announcements of a Tier III control channel (C_BCAST, types Adjacent Site and Vote Now) |
| Channel plan: the frequency behind a channel number | two-block announcements (type Chan_Freq), and grants that carry the frequency |
| The site's own control channels, by number | announcements of type Ann_WD_TSCC |
| Equipment maker | feature set ID in calls and vendor control blocks |
| Vendor trunking system: Capacity Plus, Connect Plus or XPT | opcodes of the vendor's control blocks and Short LC |
| Encryption: clear, encrypted or mixed | privacy bit of each call's link control, and the privacy header |
| Algorithm number such as `0x21` | privacy header |

Never read: speech, messages, radio and talkgroup numbers, talker names,
positions, key numbers. The blocks that carry them are checked for errors,
the fields above are taken out, and the rest is dropped. No result, log,
stored message or API answer contains them. There is **no decryption**
in the box, and a test fails if speech or decryption functions appear in `sdrdsp/dmr/`.

Recording the speech and text messages of clear traffic is a separate job with its own
permission, `sdrdsp calls`: see [clear-traffic.md](clear-traffic.md). This monitor does not
use it.

Telecommunications secrecy: company radio is not meant for the public and
its content is protected in Switzerland and France. The dashboard panel
shows your region's note. Use recordings you may inspect, keep recordings
of other people's traffic private, and never attach them to an issue.
Amateur repeaters are the natural first target.

## Use

```sh
python3 -m sdrdsp dmr demo --networks            # self-test on a made-up band
python3 -m sdrdsp dmr bands                      # bands, captures per radio
# record the amateur 70 cm repeater outputs, then look
python3 -m sdrdsp record rtlsdr 439M --rate 2.4M --seconds 4 --out /srv/sdr/dmr
python3 -m sdrdsp dmr networks /srv/sdr/dmr.sigmf-meta
python3 -m sdrdsp dmr scan /srv/sdr/dmr.sigmf-meta --freq 438.5M   # one channel
# live: one scan per 2.5 s block, each printed as a line of JSON
python3 -m sdrdsp invent live dmr rtlsdr --freq 438.8M
```

Many repeaters transmit only while somebody talks, so record during a
conversation, or let the live monitor run for a while. 2 to 4 seconds are enough. An encryption flag comes at the
start of a call and then every 360 ms, and a Tier III site repeats its
identity several times a second.

`dmr networks` examines the 32 strongest signals (`--max`, up to 64).
`dmr synth OUT --colour 7 --slot1 voice --slot2 encrypted --network small:31:5`
writes a made-up channel to a SigMF file. `dmr demo` is the shorter
self-test of the sync check alone.

## Dashboard

The **DMR networks** panel on the Decoders page:

* **Monitor live**: pick a radio and the centre of a band slice (default
  438.8 MHz, the amateur 70 cm repeater outputs), then press **Monitor**.
  It takes the radio over from the job it runs now, like every Start
  button. The radio runs the [`dmr` experiment](inventions.md#dmr) until
  **Stop**.
  The line below shows which slice it hears and when the last scan came,
  or why there was none.
* **Channels heard live** lists every channel of the last hour, day or
  week: the facts above, the time voice and data were on the air in each
  slot, and when it was last heard.
* **Find channels** searches the full width of a recording and lists the
  channels and the Tier III networks they belong to.
* The network tables name the neighbour sites a control channel announces,
  with their frequency if it is known, else with the channel number. For channels heard
  live the box also [works frequencies out](network-watch.md#dmr-channel-numbers); in a
  recording it needs the site's channel plan. **heard** marks a site that was received
  itself.
* **Check one channel** looks at a single frequency, or at the centre of
  the recording if the field is empty.
* **Run self-test** decodes a made-up band with six channels, one of them
  with an encrypted call.

The file list shows up to 300 of the newest SigMF recordings in the box's
data folder. One check runs at a time. **Cancel the check**, or leaving
the page, stops it. The time limit is 45 seconds for one channel and 120
for a whole recording. A live monitor keeps running when you leave.

API: `GET /api/dmr?hours=24` (radios, monitors, channels heard),
`POST /api/dmr/listen` (`{"device": "rtl", "freq": "438.8M"}`),
`GET /api/dmr/files`, `POST /api/dmr/networks`
(`{"path": "recordings/x.sigmf-meta"}`), `POST /api/dmr/scan` (the same
with an optional `"freq": "438.5M"`), `POST /api/dmr/networks/demo` and
`POST /api/dmr/demo`. A station in the stations file does the same as
**Monitor**:
`dmr: {device: rtl, run: sdrdsp, command: invent, name: dmr, freq: 438.8M}`.

### How the live list is made

Every scan becomes one message in the [message store](architecture.md),
about 35,000 a day for each monitor, kept as long as other messages (30
days unless `retention_days` or the [size limit](../sdrbox/README.md#how-large-it-may-get)
says otherwise). The panel merges them:

* Sightings less than 4.5 kHz apart are one channel, so a radio that
  drifts while it warms up does not make new rows. Two radios with very
  different frequency errors may.
* Frequency, level, colour code and network are the newest ones read.
  Makers add up. A channel with both clear and encrypted calls shows
  `mixed`.
* Neighbour sites and channel numbers add up. A site named again replaces
  its older entry.
* Call time counts only bursts that could be read, 60 ms each. On a weak
  signal the real time is longer. A slot whose number could not be read
  is left without one.
* At most 300 channels and 10,000 stored results per hour are read, in a
  busier hour 10,000 per five minutes. The panel says when that leaves
  channels out.

A scan covers the width the radio delivers by default: 2.4 MHz with an
RTL-SDR, 2.5 MHz with an Airspy R2, 4 MHz with a HackRF, 5 MHz with a
bladeRF, a little less at the edges.
While the box transmits near the slice, scans pause.

To give a network with several channels or sites more than one radio, use
**Networks across radios** ([network-watch.md](network-watch.md)). It divides
the channels between them and fills this list too.

## Read a result

`dmr networks` prints one entry per channel:

| Field | Meaning |
| --- | --- |
| `frequency_hz`, `level_db` | Measured frequency, including your radio's own error, and level over the noise. |
| `mode`, `type` | `repeater`, `mobile`, `direct-1` or `direct-2`. The type is `tier3`, `manufacturer` (vendor control blocks seen), `conventional` or `simplex`. |
| `colour_code` | At least two readings, and 80 % of them, must agree. Otherwise null. |
| `system`, `control_channel` | Tier III identity as sent. Some radios show network and site one higher. |
| `neighbours` | Sites the control channel announces: identity, `channel` (a number in the network's plan, null if not given) and `online` (connected to the network, null if not said). |
| `channel_plan` | Channel numbers with their downlink and uplink frequency. Many networks program the plan into the radios and never send it. |
| `own_control_channels` | The site's own control channels: `channel`, `colour_code`, and `active` (false when it was withdrawn). |
| `granted`, `grant_times` | Channel numbers handed out and how often; and when, as `[second, number, slot]` from the start of the recording, 64 at most. |
| `trunking` | `Capacity Plus`, `Connect Plus` or `XPT`, or null. |
| `slots` | Bursts by use, `traffic_share` (voice and data among the bursts read) and `encryption` per slot. Slots are 1 and 2, or A and B when the numbers could not be read. On a Tier III channel `in_use` lists when the slot was in use, `[from, to]` in seconds, 64 stretches at most. |
| `encryption` | `clear`, `encrypted`, `mixed`, or `unknown` if a call was heard but not its flag. Null without calls. |
| `readable_share` | Share of the repeater's bursts that could be read. Low values mean a weak or disturbed signal. |
| `failed_checks` | Blocks dropped because their checksum was wrong. |
| `iq_swapped` | The recording has I and Q swapped. Frequencies are corrected for it. |

`networks` groups the Tier III channels by network. Its `neighbours` add
the frequency from the channel plan and `heard`, true if that site is in
the same recording. `capped` says that
more signals were found than examined.

`dmr scan` keeps the fields of the v0.20.0 check (`sync_count`,
`slot_syncs`, `data_syncs`, `voice_syncs`), which count base station sync
words in two relative slots, and adds the description above as `channel`.
`dmr` is true for repeaters and for radios without one.

A channel that is not listed is not proof of silence. It may have been
quiet, too weak, or closer than 9 kHz to a stronger signal.

## How it works

```mermaid
flowchart LR
    iq["IQ<br/>24 kS/s - 20 MS/s"] --> sp["spectrum:<br/>narrow signals<br/>over the noise"]
    sp --> ch["one FFT per block:<br/>every channel<br/>at 48 kS/s"]
    ch --> fm["FM detector,<br/>matched filter,<br/>4 800 symbols/s"]
    fm --> sync["sync words on a<br/>30 ms grid"]
    sync --> bits["slot types, CACH,<br/>control blocks"]
    bits --> out["checked fields:<br/>colour, network,<br/>use, flags"]
```

* DC: the constant that zero-IF radios add at the tuned frequency is
  measured and taken out, so a channel there is still found.
* Channels: signals at least 8 dB over the noise with quiet gaps 6.25 kHz
  to either side, so neighbours on a 12.5 kHz raster stay apart and wider
  signals (broadcast FM, TETRA) are left out. No raster is assumed.
* Sync: at least three sync words on one 30 ms grid. Frequency error up
  to ±2.5 kHz is measured on each and removed.
* Error correction: Golay (20,8), quadratic residue (16,7), Hamming and
  the block product code, then CRC or Reed-Solomon checks. A block that
  fails its check is counted and dropped.
* Announcements count only if they carry the identity of the network the
  channel belongs to. A vendor name needs one control block with a correct
  16-bit check, or three Short LCs, whose check has 8 bits.

Budgets: the first 4 seconds or 80 million samples of a recording for
`networks`, 2 seconds or 16 million for `scan`; 64 signals; 256 KiB of
metadata. The file is read in blocks, so memory does not grow with its
length. A 2-second recording at 20 MS/s took about 2 seconds and 220 MB
on a 4-core cloud machine. A live block of 2.5 seconds with eight
channels took 0.6 seconds at 2.4 MS/s and 0.9 at 5 MS/s. A Raspberry Pi
has not been measured; if the analysis is slower than the radio, blocks are dropped and
the station's log says so.

A recording needs one capture starting at sample zero, a positive centre
frequency and 24 kS/s to 20 MS/s in `cf32_le`, `ci16_le`, `ci8` or `cu8`.
Links are refused.

## Compared with other open-source DMR decoders

| Project | What it does | Why the box does not use it directly |
| --- | --- | --- |
| [DSDcc](https://github.com/f4exb/dsdcc) (C++, GPL-3.0) | One channel from FM audio: slot types, radio and talkgroup numbers, voice | Built around content, one channel at a time. Packaged in Debian and Ubuntu, so CI uses it as the reference |
| [dsd-fme](https://github.com/lwvmobile/dsd-fme) (C, ISC-style) | Speech, trunking and position maps for many digital modes | Built around content; installs from source. Its reading of announcements and vendor opcodes was compared with ours. CI builds one pinned commit as the reference for control channels, and with a voice codec to compare [recorded calls](clear-traffic.md#how-far-it-is-proven) |
| [SDRTrunk](https://github.com/DSheirer/sdrtrunk) (Java, GPL-3.0) | Decodes trunked radio systems, DMR included | A desktop application built around calls. Second opinion for the same fields |
| [digiham](https://github.com/jketterl/digiham/) (GPL-3.0) | DMR and YSF decoding behind OpenWebRX | In the OpenWebRX+ image too, but its digital voice modes stay hidden without an AMBE voice chip on USB, which the box does not have |
| [ok-dmrlib](https://pypi.org/project/ok-dmrlib/) (AGPL-3.0), [dmr-utils3](https://pypi.org/project/dmr-utils3/) (Python) | Channel coding and block parsing | Libraries without radio input. Used while writing the decoder to cross-check every code |

What the box needed is different: an overview of a whole band without
touching content. Taken from DSDcc: one colour code and burst kind per
slot as the common language of the CI check, and its sample recording.

## Not yet

* A call on a known repeater, with its time slot checked against a DMR
  radio ([#235](https://github.com/fantuznet/sdr-revival/issues/235)).
* The time a Tier III site announces. dsd-fme reads it as UTC and SDRTrunk
  as local time, so a result would be a guess.
* Neighbour lists of the vendor systems, and the name of Motorola's Capacity
  Max.
