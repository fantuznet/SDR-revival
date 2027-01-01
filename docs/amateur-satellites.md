# Amateur satellites and the ISS

Amateur satellites send pictures (SSTV), packets with their battery voltage and
temperatures, and Morse beacons, most of them between 435 and 438 MHz. The ISS sends
APRS packets and, some weeks a year, pictures. The box chooses the most promising passes
of a day, records them, decodes each one afterwards and shows what was in it. Nothing
here transmits.

> On 26 December 2026 the box recorded its first passes by itself, too weak to read a
> packet or a picture. Their [Doppler curves](#the-doppler-shift) were clear all the same,
> and showed four satellites. The decoders were tested on made-up signals and published
> recordings ([how well they work](#how-well-the-decoders-work), [limits](#limits)).

## What you need

1. An antenna for 70 cm (435 to 438 MHz) outdoors, with a view of the sky. One for 2 m
   and 70 cm also hears the few satellites near 145.9 MHz.
2. A radio that is free during the passes: any of the box's four kinds. The example uses
   the Airspy.
3. Your `location:` in the stations file, and `sdrbox[sat]` for the orbits (the box has
   it; else `pip install 'sdrbox[sat]'`).

The decoders are part of the box, also on Windows. gr-satellites is optional: it adds the
values inside the packets and reads two more satellites
([below](#gr-satellites-as-a-second-reader)).

## Switch it on

[examples/stations.yaml](../sdrbox/examples/stations.yaml) has both parts. In
`/etc/sdrbox/stations.yaml`:

```yaml
stations:
  amsat:
    {device: airspy, run: sdrdsp, command: record, freq: 437.5M, rate: 2.5M, channel: 125k,
     autostart: false}
schedules:
  amateur-satellites:
    station: amsat
    satellites: amateur      # the list below, or names: [ISS, RS40S]
    min_elevation: 20
    per_day: 12
    priority: 5
    enabled: true
```

The box tunes the station for each pass to what that satellite sends, so `freq:` only
stands for the time between them. With an RTL-SDR take `rate: 2.4M`.

The other stations of that radio pause during a pass and come back after it. Twelve
passes take some 2 hours a day. A schedule with a higher `priority:`, such as the one for
Meteor pictures, wins when two passes overlap.

| Setting | Meaning |
| --- | --- |
| `satellites: amateur` | all satellites of [the list](#which-satellites) |
| `satellites: [ISS, RS40S]` | only these, by name or NORAD number. With `tune: true` they are tuned and rated as those of the list are |
| `per_day: 12` | at most this many passes in any 24 hours, the best ones. `0`: only those that you choose in the panel |
| `min_elevation: 20` | lower passes are not considered, in degrees |
| `range: 430M-440M` | what the antenna can receive; other frequencies are left out |
| `decode: false` | only record |
| `decode: {keep: heard}` | after decoding, delete recordings in which nothing was heard (the default) |
| `decode: {keep: full}` | keep those too |
| `decode: {keep: none}` | delete every recording once it is decoded |

And for the list, at the top level:

```yaml
satellites:
  amsat_reports: false     # do not ask status.amsat.org which satellites were heard
  skip: [CO-57]
  add: [{name: MYSAT, norad: 99999, downlinks: [{freq: 437.1M, modes: [fsk], baud: 9600}]}]
```

## Which passes are worth it

Some thirty satellites pass over a hundred times a day, most of them low or with nothing
new. **Satellites worth recording** on the Decoders page lists the passes of the next
24 hours with their height, the frequency, one to three stars and the reasons. A pass is
rated by:

- **what is sent**: a picture counts more than a packet, a packet more than Morse;
- **the chance to hear it**: the reports of radio amateurs to
  [AMSAT](https://status.amsat.org) in the last three days. Without three of them it is
  how often the stations of [SatNOGS](https://network.satnogs.org) heard the satellite in
  the month before the list was checked. What this box itself read in the last three weeks
  weighs in more with each recording;
- **how high it climbs**: a low pass is far away and behind the houses;
- **a dated event**, such as a week of pictures from the ISS.

The next pass of the same satellite counts a little less than the last, so one good
satellite does not take the whole day. **Record** adds a pass whatever its rating, before
all others. **Leave out** drops one, and the next best takes its place. **Undo** goes back
to the rating. The box remembers these choices over a restart. **Point at it** opens the
[Point page](pointing.md#satellite), which shows where to turn an antenna held by hand
through that pass.

**Details** shows one pass by itself: its way across the sky, where to tune for each
frequency from its rise to its end, how far and how high up the satellite is, and whether
it is in the sun or in the Earth's shadow. During the pass one line says where it is
now and which frequency to tune to. In the evening and before dawn the panel also says
when you could see the satellite with your eyes: while it is in the sun and your sky is
dark.

The box asks AMSAT for one summary every 45 minutes. The request holds no position and no
name.

```bash
sdrbox satplan               # the best passes of the next 24 hours, with the reasons
sdrbox satplan --all --hours 12
```

## What happens after a pass

1. The recorder keeps one channel around the satellite's frequency, 125 kHz wide. Ten
   minutes take 300 MB. When the ISS sends pictures it is 500 kHz, so that its APRS
   packets are in the same recording: 1.2 GB for ten minutes.
2. `sdrdsp downlink` takes the Doppler shift off with the satellite's orbit, looks for the
   signal and runs the decoders of what this satellite sends. The noise it compares with
   follows the edge of the recording, where the recorder's filter takes it away. In the test environment a
   pass of 150 seconds took about 10 seconds. It runs at the lowest priority, one pass at a
   time.
3. The pass appears under **Satellite pictures**, with its pictures, packets or Morse
   text, how long the signal was there and how strong.
4. A recording without any signal is deleted. The others go after `IQ_RETENTION_DAYS`
   (14 days, in `/etc/sdr-box.conf`). Both by the rules of
   [Clean up recordings](dashboard.md#clean-up-recordings): not in the first 15 minutes,
   and never one that is annotated or marked **Keep**.

The results are in `$SDR_DATA/satellites/<time>_<satellite>/`: `pass.json`, `plan.json`
and `signals/`. They go after `DECODED_RETENTION_DAYS` (180 days).

The box also measures the [Doppler shift](#the-doppler-shift) of everything that moved in
the recording, and keeps the recording when it finds a satellite that way, even when no
decoder heard one.

A recording from elsewhere, or a second try with other settings:

```bash
sdrbox satpictures decode pass.sigmf-meta --satellite RS40S
sdrbox satpictures list
```

The orbit is that of today. For a recording that is older than some days give the orbital
elements of its day with `--tle-file`.

## The Doppler shift

A satellite comes nearer and goes away again at 7 km/s, so its signal arrives up to 10 kHz
higher and then lower at 437 MHz. How the frequency falls during a pass is as good as a
fingerprint: every satellite has its own curve. **Satellite pictures** shows it for each
recorded pass of an amateur satellite: the whole recording as a picture, what was
measured in it, the curve through that and the one that the orbit gives. **Take off the
shift of** puts a satellite's signal on a level line, which shows its keying and drift.

What the box reads from the curve:

| | What it means |
| --- | --- |
| Which satellite it was | The curve is compared with those of all satellites that were above the horizon, usually some sixty. So a signal gets the right name even when another satellite sends on nearly the same frequency, and one that nobody expected gets one too |
| How far off its frequency is | In Hz and in millionths (ppm), against the frequency on the list. The sum of the satellite's error and the radio's. After passes of three satellites the box tells the radio's part from it |
| Early or late | Old orbital elements, or a clock of the computer that is off. All satellites late by the same time means the clock |
| How near it came, and when | From how fast the frequency fell. A few km off, against the distance that the orbit gives |
| How often it sends | A beacon every 30 seconds, for example |
| How fast it turns | A steady signal of two minutes or more that grows and fades in time with the satellite's turning. The time given is that of the fading; an antenna with two equal sides fades twice in a turn |

The same for the command line, also for a recording from elsewhere:

```bash
sdrbox satpictures doppler                      # what the curves of all passes say
sdrbox satpictures doppler 20270102T190500Z_rs90s
sdrbox satpictures doppler pass.sigmf-meta --satellite RS90S
python3 -m sdrdsp doppler pass.sigmf-meta --picture pass.png    # only measure
```

**How it works.** `sdrdsp doppler` looks for signals 100 Hz to 14 kHz wide in every quarter
of a second, leaves out what stands still, and gives time, frequency and error of each
one. Two lines at the same time count as one signal in two tones. `satdoppler.py` then
fits the curve of each satellite to these points, with two unknowns: the frequency that was
sent and how early the satellite was. The same with the times mixed up says how well chance
does, and only what is clearly better counts. Satellites of one launch fly close behind each
other and have nearly the same curve; there the box asks
[SatNOGS DB](https://db.satnogs.org) which of them sends on that frequency. Orbits of
the satellites come from [CelesTrak's list for SatNOGS](https://celestrak.org/NORAD/elements/)
at most twice a day. CelesTrak and SatNOGS get no position; SatNOGS gets a satellite's
number.

**How well it works.** On 56 made-up passes with two satellites in noise the expected one was
found each time. The second one was named rightly in 30, in 5 more together with others of
the same curve, and never wrongly; in the other 21 it had sent five times or less. In 3 of
120 passes without a second one chance made one up. The usual error was 17 Hz for the
frequency, half a second for the time and 4 km for the distance.

On the first evening with the Airspy, which runs from a GPS clock:

| Recording of | Found by its curve | Beside its listed frequency | Sends every |
| --- | --- | --- | --- |
| RS90S | RS90S at 437.1800 MHz | −0.1 ppm | 30 s |
| | ASTROCAST 0.1 at 437.1466 MHz, which nobody expected | +0.2 ppm | 60 s |
| HC1PX | HC1PX at 437.0500 MHz | −0.1 ppm | 34 s |
| RS95S | RS95S at 436.9499 MHz | −0.3 ppm | 30 s |

The decoder had found a signal in the first of the three recordings only. By 27 December the
curves had named ten satellites, eight of them within 0.7 ppm of their listed frequencies. What is still to
be tried is in [issue 454](https://github.com/fantuznet/SDR-revival/issues/454).

**What several passes tell.**

- **A better orbit.** In the days after a launch the published orbits are poor. From three or
  more passes of one satellite within ten days, `sdrbox satpictures orbit` changes the
  published orbit until all the curves fit: when the satellite comes, how much earlier or
  later it gets every day, and how its plane lies. It keeps the last pass out, tells it in
  advance with both orbits, and says when the published one is as good. The two lines that it
  prints work in every satellite program. [strf](https://github.com/cbassa/strf) (`rffit`)
  does the same with more unknowns and by hand.
- **The frequency over the weeks.** A transmitter drifts with its temperature. **Frequency
  over the weeks** shows a point for each pass of a satellite, filled in the sun and open in
  the Earth's shadow, with the drift in Hz a week.
- **Satellites that nobody knows.** A signal without a fitting orbit is compared with
  CelesTrak's list of the last 30 days' launches. If nothing there fits either, the box says
  when it may pass again, one round later, from how fast its frequency fell.

```bash
sdrbox satpictures orbit LASARSAT                # say how good its orbit is, and print a better one
sdrbox satpictures orbit LASARSAT --out new.tle  # and write it to a file
```

**Weather satellites.** The middle of the wide signal of a Meteor-M is followed anyway, to cut
the recording down. It gets the same comparison: how far off the frequency is, from a strong
signal several times a day, and whether the computer's clock is right. These passes count
among the three satellites that tell the radio's error from the satellite's.

On 24 made-up satellites, each with four passes of 60 Hz error and an orbit that was up to
20 s wrong, the orbit a day later was 0 to 25 km off after the correction, and 5 to 334 km
before. Where the published orbit was within 7 km already, the correction was no gain. Of 150
steady signals none was said to turn, and of 150 that turned in 6 to 60 s each got the right
time. None of this has been tried on real passes yet.

**What the lines say when the box is not certain.** "Probably" stands before a name when the
points lie beside its curve by more than their error, and "but also" names others that fit
as well. A signal without any orbit that fits is called a satellite that is not known here.
A satellite that is missing in the list can get the name of one with almost the same curve.
Less than about five bursts, or a low pass in which the frequency hardly bends, are often
not enough.

> The curve, the distance and the time of a pass together say where the antenna stands. The
> dashboard shows them to you; take them out before you publish a result.

## Which satellites

Checked on 26 December 2026, with the frequencies. Sources:
[Seeksat's table of active satellites](https://seeksat.com/amateur-radio-satellites) and
[SatNOGS DB](https://db.satnogs.org) (both CC BY-SA 4.0), [AMSAT](https://www.amsat.org) and
[ARISS](https://www.ariss.org/upcoming-sstv-events.html). Satellites come and go, so the
rating counts more than this table.

| Satellite | NORAD | MHz | What it sends |
| --- | --- | --- | --- |
| ISS | 25544 | 437.550<br>437.825 | pictures, 31 December 2026 to 8 January 2027: ARISS SSTV Series 36, Robot 36, a picture of 36 s every two and a half minutes<br>packets, AFSK 1200 (APRS digipeater of the Russian segment, RS0ISS) |
| RS40S (UMKA-1) | 57172 | 437.625 | pictures (Robot 36, a picture every 200 s; telemetry in USP between them) and Morse |
| HC1PX (GALAPAGOS-UTE-SWSU) | 67279 | 437.050 | pictures |
| RS57S (MONITOR-4) | 57182 | 436.080 | pictures |
| RS58S (MONITOR-3) | 57180 | 435.290 | pictures |
| RS27S (UTMN-2) | 57203 | 436.125 | pictures |
| RS18S (SAKHACUBE-CHOLBON) | 67290 | 437.350 | pictures (now and then, else telemetry in USP) |
| RS90S (LUCA, LUCA-1) | 67287 | 437.180 | pictures (now and then, else telemetry in USP) |
| RS95S (QMR-KWT-2) | 67291 | 436.950 | pictures (now and then, else a voice repeater) |
| SONATE-2 | 59112 | 145.825<br>145.880<br>437.025 | packets, AFSK 1200 (APRS digipeater)<br>pictures (Martin 1, on some days)<br>packets, 9600 |
| LO-74 (CUBEBUG-2) | 39440 | 437.445 | packets, AFSK 1200 or 9600 |
| BUGSAT-1 (TITA) | 40014 | 437.445 | packets, AFSK 1200 or 9600 |
| KOSEN-1 | 49402 | 435.525 | packets, AFSK 1200, and Morse |
| ORIGAMISAT-2 | 68795 | 437.505 | packets, AFSK 1200, and Morse |
| LASARSAT | 62391 | 436.925 | packets, 9600 and Morse |
| CUBEBEL-2 | 57175 | 436.990 | packets, 9600 |
| GRBBETA | 60237 | 436.785 | packets, 9600 and Morse |
| KOSTKA | 69935 | 436.870 | packets, 9600 and Morse |
| MARINA | 69920 | 436.680 | packets, 9600 and Morse |
| UWE-4 | 43880 | 435.600 | packets, 9600 |
| CROCUBE | 62394 | 436.775 | packets, 9600 and Morse |
| RS-44 (DOSAAF-85, RS-44 & BREEZE-KM R/B) | 44909 | 435.605 | Morse (always on, beside the voice transponder) |
| CO-55 (CUTE-1) | 27844 | 436.8358 | Morse |
| CO-57 (CUBESAT XI-IV, XI-IV) | 27848 | 436.8475 | Morse |
| XI-V (CUBESAT XI-V, CO-58) | 28895 | 437.4631 | Morse |
| CO-65 (CUTE-1.7+APD II) | 32785 | 437.275 | Morse |
| CO-66 (SEEDS II, SEEDS) | 32791 | 437.485 | Morse |
| KKS-1 (KISEKI) | 33499 | 437.385 | Morse |
| ITUPSAT1 | 35935 | 437.325 | Morse |
| RS67S (COLIBRI-S) | 61746 | 436.835 | Morse |
| ARICA-2 | 68796 | 436.830 | Morse |
| AO-73 (FUNCUBE-1) | 39444 | 145.935 | FUNcube telemetry, 1200 baud BPSK (gr-satellites only) |
| AO-123 (ASRTU-1) | 61781 | 435.400 | 9600 baud BPSK (gr-satellites only) |

Of satellites that use a protocol of their own (USP, SSDV, LoRa) the box reads the parts
named here and nothing else.

## gr-satellites as a second reader

[gr-satellites](https://gr-satellites.readthedocs.io) knows how the packets of a few
hundred satellites are built. When it is installed (`sudo sdrbox extras install
more-decoders`; not on Windows), the box gives it the corrected recording as well, and its
text with the voltages and temperatures stands beside the packets. AO-73 and AO-123 need
it. Without it their passes are not chosen.

For the USP telemetry channels of RS40S, RS18S and RS90S the box gives
gr-satellites a temporary SatYAML file for FSK at 2400, 4800 and 9600 baud.
This works even if the installed catalogue lacks the satellite number.
The picture and Morse readers still run independently. The pass summary
shows when USP is expected and, if measurable, the interval between bursts
on the expected Doppler track. A regular burst does not prove a packet was
decoded. The telemetry count requires frames from a successful decoder run.

The automated tests exercise the handoff and failure cases with simulated
data. A stronger pass is still needed to verify reception on the air.
See [interrupted recordings](satellite-pictures.md#interrupted-recordings)
for what happens if the box restarts before the satellite sets.

## The decoder by itself

```bash
python3 -m sdrdsp downlink pass.sigmf-meta out --plan plan.json
python3 -m sdrdsp downlink pass.sigmf-meta out --freq 437.625M --mode sstv
```

`sdrdsp downlink` cuts the satellite's channel out of a recording, takes the Doppler
shift off and runs the decoders:

| `--mode` | What it reads |
| --- | --- |
| `sstv` | Pictures: Robot 36 and 72, PD 50 to 290, Martin 1 and 2, Scottie 1, 2 and DX. Robot 36, PD 120, Martin 1 and Scottie 1 also without the header, when the pass begins inside a picture |
| `afsk` | AX.25 packets at 1200 baud in tones, as APRS is |
| `fsk` | AX.25 packets at 1200 to 9600 baud, scrambled (G3RUH). `--baud` says which |
| `cw` | Morse beacons, 8 to 40 words a minute, anywhere within 3 kHz |

It writes the pictures as PNG, the packets as `packets.jsonl` and as `packets.kss` (KISS,
for `gr_satellites NAME --kiss_in packets.kss`), and says how long a signal was there and
how strong. A steady carrier from the ground does not count as a signal.

At 437 MHz the Doppler shift moves a satellite by up to 10 kHz to either side.
`plan.json` tells `sdrdsp downlink` how; the box writes it from the satellite's orbit.
Without it (`--freq`) the frequency is taken as steady, which finds little of a real pass.

## How well the decoders work

Measured with made-up signals in noise:

| Signal | Read down to |
| --- | --- |
| Robot 36 picture, 3 kHz deviation | whole at 6 dB over the noise in 15 kHz, parts of it at 4 dB |
| 9600 baud packets of 80 bytes | all at 12 dB for each bit (Eb/N0), 35 of 40 at 10 dB |
| 9600 baud packets of 240 bytes | 37 of 40 at 12 dB, 34 of 40 at 11 dB |
| Morse beacon, 12 or 20 words a minute | without errors at 3 dB over the noise in 500 Hz, about 1 % wrong letters at 0 dB |

Ten minutes of noise gave no Morse text and 40 seconds no packet and no picture. Two
published recordings of real satellites give the packets in them (KOYO, US01), and a
published Martin 1 picture comes out whole
([scripts/ci/recordings.sh](../scripts/ci/recordings.sh)).

## Compared with other projects

| Project | What it does | Here |
| --- | --- | --- |
| [SatNOGS](https://satnogs.org) | A network: volunteers' stations record passes that others order, and publish everything, with the station's position | The box decides by itself, with their statistics, and publishes nothing |
| [gr-satellites](https://github.com/daniestevez/gr-satellites) | Decodes the telemetry of a few hundred satellites; no pictures in SSTV, no schedule | Used as the second reader |
| [SatDump](https://www.satdump.org) | Weather and science satellites, with its own scheduler | Used for [weather satellites](weather-satellites.md) |
| [strf](https://github.com/cbassa/strf) | Radio observers use it to identify satellites from their Doppler curves and to determine their orbits, by hand in a waterfall viewer | The same idea by itself, for the passes that the box records. `sdrbox satpictures orbit NAME` corrects a poor orbit from several passes |
| [QSSTV](https://www.qsl.net/on4qz/) and other SSTV programs | Decode what a sound card hears | The box takes the Doppler shift off the recording first |

## L-band: Inmarsat and Iridium

These two need another antenna, so nothing of them is scheduled. A patch or helix antenna
for 1525 to 1660 MHz with an amplifier, fed by the radio's
[bias tee](bias-tee.md), is enough for both. For the
weather satellites at 1.7 GHz there is a [guide to build one](weather-satellites.md#build-one-for-17-ghz).

- **Inmarsat** (about 1.54 GHz) stands still in the south, so there is nothing to plan.
  The box reads the public safety bulletins for ships from the output of a separate
  STD-C decoder and drops all private messages
  ([the `inmarsat` experiment](inventions.md#inmarsat)).
- **Iridium** (1618 to 1626.5 MHz) needs 10 MS/s for the whole band, so an Airspy R2 or a
  HackRF, and [gr-iridium](https://github.com/muccc/gr-iridium) as a decoder. The calls and
  messages in it are private. Only the satellites' own broadcasts would be of use here.

What is missing is in [issue 423](https://github.com/fantuznet/SDR-revival/issues/423).

## Limits

- **From real passes only Morse and one part of a picture were read so far**: the names of ARICA-2 and ORIGAMISAT-2 and
  a line of MARINA's values, on 27 December 2026 with an Airspy R2 and an antenna that does
  not follow the satellite. Fades cost letters even 15 dB over the noise. On 1 January 2027 came 63
  lines of a Robot 36 picture from the ISS, read from the recording with the repaired decoder. Packets
  are still to come: [what to check on the box](https://github.com/fantuznet/SDR-revival/issues/422).
- The frequency of a satellite can be some kHz off its list, and old crystals drift with
  the temperature. The decoders look 3 kHz (Morse) to 6 kHz around it.
- One radio records one satellite at a time. Two that pass together are decided by their
  rating.
- A fixed antenna fades when the satellite turns. Pictures then have noisy lines and
  packets are lost.
- Voice and the linear transponders are not recorded. Listen to them in OpenWebRX+.
- Orbits from [CelesTrak](https://celestrak.org) are fetched every 12 hours. After weeks
  without a connection passes come seconds to minutes off, and the Doppler shift is wrong.
