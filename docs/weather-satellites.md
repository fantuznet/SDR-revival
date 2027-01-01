# Weather satellites: what they send, and antennas to build

What can still be received in the open, which antenna and radio it takes, and how to
build the antenna. What happens to a recording afterwards is in
[satellite-pictures.md](satellite-pictures.md).

> [!NOTE]
> Meteor-M N2-4 on 137.9 MHz was received with this box. Everything at 1.7 GHz has been
> tried with made-up signals only: SatDump 1.2.2 decoded all of them. The dimensions
> below come from people who receive these satellites ([sources](#sources)). The checks on
> a real dish are in [issue 595](https://github.com/fantuznet/SDR-revival/issues/595).

## What they send today

The list is `sdrbox/src/sdrbox/weathersats.yaml`, with a source for each satellite, last
checked on 30 December 2026. `sdrbox weathersats` prints it, and the Decoders page shows
it under **Weather satellites** with the radios of the box that fit.

| Satellite | Signal | Antenna | Radio |
| --- | --- | --- | --- |
| Meteor-M N2-4, N2-3 | LRPT, 137.9 MHz (at times 137.1) | simple, need not turn | any |
| Meteor-M N2-4, N2-3 | HRPT, 1700 MHz (at times 1705) | dish of 60 cm, better 80, that follows | any that reaches 1.7 GHz, from 2.4 MS/s |
| MetOp-B, MetOp-C | AHRPT, 1701.3 MHz (at times 1707) | dish of 70 cm, better 80, that follows | from 4 MS/s: Airspy R2, HackRF, bladeRF |
| Arctic Weather Satellite | 1707 MHz | dish of 60 cm, better 80, that follows | from 3 MS/s |
| Elektro-L3 | LRIT, 1691 MHz, at 00:42 UTC and every 3 hours | dish of 80 cm, better 100, that stands still | any that reaches 1.7 GHz |
| Elektro-L3 | HRIT, 1691 MHz, at 00:12 UTC and every 3 hours | dish of 100 cm, better 125, that stands still | from 2 MS/s |

And what people often look for and cannot find:

- **NOAA-15, 18 and 19** are gone. NOAA switched them off on 19 August, 6 June and
  13 August 2025. Their pictures can still be made from
  [old recordings](#old-noaa-recordings).
- **NOAA-20, NOAA-21 and Suomi NPP** send at 7.8 GHz only. That takes a dish of some 2 m
  that a motor turns.
- **MetOp-A** was switched off in November 2021. The new MetOp-SG satellites send at
  7.8 GHz only.
- **Meteosat (MSG)** has not sent ready pictures to small stations since 2018. Its raw
  signal at 1686.83 MHz needs a dish of 3 to 4 m, and the new Meteosat-12 encrypts it. The
  usual way to these pictures is [EUMETCast](https://www.eumetsat.int/eumetcast): EUMETSAT
  sends them through a television satellite. It takes a TV dish, a DVB-S2 receiver card or
  box, and a free registration. That is television technology,
  so the radios here play no part in it.
- **Elektro-L3** is the replacement that a home station can reach: the same kind of
  picture, the whole disc of the Earth with Europe and Africa. It was moved to 14.5° west in
  October 2026. Times and power may still change.

## Omnidirectional or a dish?

It depends on the frequency alone.

- **At 137 MHz an antenna that hears the whole sky is enough.** Nobody turns anything, and
  the box records every pass by itself.
- **At 1.7 GHz the antenna has to look at the satellite.** The signals carry four to fifty times
  as much data as at 137 MHz, so an omnidirectional antenna hears far too little of them.
  A [long helix](#a-long-helix-without-a-dish) is the least that works, with a beam of some 40°. A dish
  of 80 cm has a beam of about 15°, as wide as a fist and a half held out. Within 4.5° of
  the satellite you lose less than 1 dB. A hand can do that, and a satellite that stands
  still needs no hand at all.

```console
$ sdrbox weathersats dish 80
A dish of 80 cm at 1700 MHz: about 20.5 dBi, a beam of 15.4°.
Aim within 4.5° and you lose less than 1 dB.
```

Dishes of 60 to 100 cm made for television work. A 2.4 GHz grid antenna works too, but it
is linear and gives away 3 dB unless it gets a new feed.

## Build one for 137 MHz

The quickest is a **V-dipole**: two rods of 53 cm, 2 to 4 mm thick, that lie flat with an
angle of 120° between them, one on the inner conductor and one on the shield of the cable.
The V opens towards north or south, 2 m or more above the ground, free of
metal. It hears satellites above some 20° well. A **QFH** (two twisted loops, about 60 cm
high) hears low passes better and takes an afternoon more to build.

The rods of an old television antenna, a terminal block and a piece of plastic are all it
takes. A filter for 137 MHz helps where FM transmitters are near.

## Build one for 1.7 GHz

There are two ways. A long helix alone is quicker to build and much easier to aim. A dish with
a short helix in front hears more, and is the way to MetOp without gaps and to Elektro-L3.

### A long helix, without a dish

**[Drawings in three levels](helix-antenna.md)**, from a drain pipe with a tin lid to one for outdoors, with
templates to print, and [a holder for a 3D printer](helix-holder/README.md). None of them has been built yet.

Nine to eleven turns on a metal plate, held in the hand. Somebody in Europe received Meteor-M N2-3 at
1700 MHz with it at 10 to 13 dB, down to the horizon, and MetOp-B from some 10° up. The
carrier of Elektro-L3 was 10 dB over the noise, its LRIT only just enough
([how it was built](https://blog.metislair.com/docs/Radio/Improving%20the%20direct%20reception%20helix.html),
and [the first version](https://blog.metislair.com/docs/Radio/Creating%20a%20helix%20for%20direct%20satrx.html)).

- The drawings have all sizes. Diameter and wire are those of the feed below, with 28 mm from turn to turn. Nine turns
  take 1.7 m of wire and are some 25 cm long.
- **It is wound to the right**, as a normal screw: no dish mirrors the wave here.
- The plate is 17 by 17 cm or larger. Edges bent up by a few centimetres gave 1.5 dB more.
- The height over the ground matters: move it up and down by half a metre and stay where it is
  strongest. One metre up was 4 dB better than on the ground.
- The amplifier with its filter belongs right behind it, [as with a dish](#the-amplifier-right-behind-the-feed).

It cannot become the feed of a dish later: that one turns the other way.

### The feed of a dish: a short helix

![The helix from the side and from behind, with its dimensions](img/helix-feed.svg)

For a dish, one feed serves all satellites of the table at 1.7 GHz. They send right-handed circular
waves. A dish mirrors them, so its feed must be **left-handed**.

| Part | Dimension |
| --- | --- |
| Wire | about 1 m of solid copper, 2.5 mm thick |
| Inner diameter | 55 to 56 mm |
| From turn to turn | 25 to 30 mm |
| Turns | 5 to 5.5 for a TV dish (offset, the arm comes from below), 3 to 3.5 for a round one with the feed in front of its middle |
| Plate behind it | metal, round or square, 13 cm or more |
| Hole for the socket | 27.5 mm from the middle of the plate, below the inner edge of the wire |

1. Wind the wire around a tube of 50 to 55 mm. It springs open a little.
2. Pull it to its length. Look at it from the end where the socket will be: going away from
   you, the wire turns **to the left**, against a normal screw. Wound the other way it hears
   almost nothing through a dish.
3. Hold the turns with a plastic rod or a printed holder with a hole for each turn. No metal. The
   [holder in this repository](helix-holder/README.md) is for the long helix and turns the other way: it does not fit here.
4. Drill the plate, screw in an N or SMA socket and solder the wire to its pin. The first
   quarter turn runs flat, some millimetres above the plate, and rises only then.
5. Tune it with that first quarter turn: closer to the plate or farther from it. On a network
   analyser that reaches 1.7 GHz aim at −15 dB or better between 1690 and 1710 MHz.
   Without one, tune for the strongest carrier of Elektro-L3 later.

A **can** works too: 13 cm in diameter, 17 cm long, with a probe of 44 mm in its side wall. It
is linear, so it costs 3 dB. For a first test with a strong satellite that may do.

### The amplifier, right behind the feed

At 1.7 GHz a metre of thin cable (RG174) swallows more than 1 dB, and mobile phones send
right beside the band. So the chain is:

> helix, a few centimetres of cable or a plug, **filter and amplifier for 1.7 GHz**,
> cable to the radio

- Take an amplifier with a filter for about 1690 MHz, noise below 1 dB. The boards sold as
  *GOES* amplifiers fit. Cheap wide amplifiers without a filter (the SPF5189Z boards)
  are overloaded by phones, television and radar in most places.
- It needs power through the cable. Compare what it draws with what the radio gives
  ([bias-tee.md](bias-tee.md)): an RTL-SDR Blog gives 180 mA, a HackRF only 50 mA at 3.3 V.
  A bladeRF x115 and many sticks give none. Then a separate bias tee
  feeds it, with its DC block towards the radio.
- It sits outdoors: a plastic box with a hole at the lowest point.

### The dish

![An offset dish looks 25 degrees above its face, upside down 25 degrees below it](img/offset-dish.svg)

The middle of the helix goes where the opening of the LNB was, and it looks at the middle of the
dish. Slide it along the arm by a few centimetres and keep the place with the strongest signal.
A TV dish does not look where its face looks, but some 25° higher. Turned upside down it looks as much
lower, which is easier for passes near the horizon.

For a dish that follows by hand, 60 to 80 cm on a stick or a camera tripod with a
smooth head is about what one can turn. For Elektro-L3 it is screwed down.

## Which radio

| Radio | At 1.7 GHz |
| --- | --- |
| Airspy R2 | All of the table, at 10 MS/s (2.5 MS/s for Meteor and Elektro). Its maker names 1.7 GHz as the upper end; MetOp at 1701.3 MHz is commonly received with it. Its 4.5 V feed an amplifier |
| HackRF One | All of the table, at 8 MS/s. Its files are half as large, with 8 bits. It needs the amplifier outdoors more than the others |
| bladeRF x115 | All of the table, at 5 MS/s. The amplifier needs its own supply |
| RTL-SDR Blog V3, V4, NESDR | Elektro LRIT and HRIT and Meteor HRPT at 2.4 MS/s, where the stick is still sensitive (some get deaf when warm). Too narrow for MetOp |

`sdrbox weathersats list` says what each signal takes, and the panel names the radios of the box.

## Schedules to copy

These are in [examples/stations.yaml](../sdrbox/examples/stations.yaml), switched off.

```yaml
stations:
  metop:       {device: airspy, run: recorder, freq: 1701.3M, rate: 10M, bias_tee: true, autostart: false}
  meteor-hrpt: {device: airspy, run: recorder, freq: 1700M, rate: 2.5M, bias_tee: true, autostart: false}
  elektro:     {device: airspy, run: recorder, freq: 1691M, rate: 2.5M, bias_tee: true, autostart: false}

schedules:
  metop-passes:
    station: metop
    satellites: [METOP-B, METOP-C]
    passes: chosen           # only those picked on the dashboard: somebody has to turn the dish
    min_elevation: 15
    decode: {keep: frames}   # 33 GB a pass: keep what SatDump got out of it
  meteor-hrpt-passes:
    station: meteor-hrpt
    satellites: [METEOR-M2-4, METEOR-M2-3]
    passes: chosen
    min_elevation: 15
    decode: {keep: frames}
  elektro-pictures:
    station: elektro
    satellites: [ELEKTRO-L3]
    services: lrit           # hrit as well, with a larger dish: leave this line out
    min_elevation: 10
    decode: {keep: frames}
```

`bias_tee: true` puts voltage on the antenna socket. Leave it out unless an amplifier wants it.

| Value | Meaning |
| --- | --- |
| `passes: chosen` | records nothing by itself. **Record** in the panel **Weather satellites** picks a pass, and that one goes before other runs on the radio. Without this line every pass is recorded, and **Leave out** drops one |
| `services:` | which broadcasts of a satellite that stands still. It has no passes: the box records it at the times of its timetable, from a minute before |
| `decode: {keep: frames}` | after a pass that gave a picture the recording is deleted, by the rules of [`keep: reduced`](satellite-pictures.md#settings). The frames stay (`.cadu`, some 370 MB for a long MetOp pass). SatDump makes all pictures again from them |

Room on the disk while a pass is recorded and decoded:

| Recording | Size |
| --- | --- |
| MetOp, 14 minutes, Airspy at 10 MS/s | 34 GB |
| MetOp, 14 minutes, HackRF at 8 MS/s | 13 GB |
| MetOp, 14 minutes, bladeRF at 5 MS/s | 17 GB |
| Meteor HRPT, 14 minutes at 2.5 MS/s | 8.4 GB |
| Elektro LRIT, 13 minutes at 2.5 MS/s | 7.8 GB |

Do not record where a slow or nearly full disk cannot follow: 10 MS/s are 40 MB every second.

A satellite may be in two schedules, such as Meteor on 137.9 MHz by itself and on 1700 MHz when
chosen. A chosen pass then goes to the dish. One radio cannot do both at a time.

## The first evening at 1.7 GHz

1. `sdrbox weathersats test` decodes made-up signals of all kinds. It shows that SatDump
   and this computer are ready before anybody stands outside.
2. On the Decoders page open **Point at it** beside Elektro-L3. The
   [Point page](pointing.md#a-dish) runs on a phone. Type the diameter of the dish if there is one, start the
   meter and choose the carrier at 1693 MHz. It is always there. From Switzerland it is in the
   south-south-west, some 32° high.
3. Move the antenna slowly until the carrier is strongest. Now you know that feed, amplifier and
   radio work. Correct **Beam above the phone** until the page says **On the aim**.
4. Leave a dish there over the next LRIT broadcast, or pick a pass of MetOp that goes higher
   than 40° but not higher than 70°. A pass right overhead moves too fast for a hand.
5. During the pass the station records, and the meter of the Point page reads along from the
   same recording. The page says how to turn.

Roughly, over the noise in the width of the signal: HRPT needs 0.5 to 1 dB, LRIT 2, HRIT 3 and MetOp 4 dB.
A few dB more give a picture without lines. The meter can show less than there is while the
dish is not yet in the beam, and phone masts can look like a satellite: a real one follows the page.

A Meteor-M or MetOp satellite can change over to its second frequency. The box does not
notice that by itself. After a pass without a single frame the result names the other frequency:
set the `freq` of the station to it for the next pass.

`sdrbox weathersats passes` lists the passes of the next 24 hours in a terminal.

## Old NOAA recordings

The sound of a pass, as WXtoImg and others saved it, becomes a picture again:

```bash
sdrbox satpictures decode "NOAA-19 2024-06-01 08.15.30.wav"
sdrbox satpictures decode pass.wav --satellite NOAA-18 --time 2024-06-01T08:15Z
```

The satellite and the time come from the file name, or from the two options.
SigMF recordings work as well.

## Made-up signals

`sdrbox weathersats test` makes each signal, gives it to SatDump as a recording of the box and
counts the frames. To try other settings or another program, write such a recording yourself. It holds
frames without content, so there is no picture in it, only for `apt`:

```bash
python3 -m sdrdsp weathersignal metop /tmp/metop --snr 8 --offset 30k    # writes /tmp/metop.sigmf-data
python3 -m sdrdsp weathersignal apt /tmp/noaa-19                         # the sound of a NOAA pass
```

`--snr` is the energy of a symbol over the noise, in dB. In these tests SatDump 1.2.2 read MetOp at 5 dB
but not at 3.5, and LRIT at 0 dB.

## What is not built

Decoding while receiving, without the large file, the old GOES-15 over the Indian Ocean, and a
dish that follows by itself are in [issue 596](https://github.com/fantuznet/SDR-revival/issues/596).

## Sources

- [Easy HRPT guide](https://www.a-centauri.com/articoli/easy-hrpt-guide) by A-Centauri: which
  satellites send, feeds, dishes, amplifiers and the least signal that decodes.
- [Beginner's guide to HRPT](https://sgcderek.github.io/blog/beginner-hrpt-guide.html) by
  sgcderek: helix dimensions, hand tracking, offset dishes upside down.
- [L-band guide](https://blog.metislair.com/docs/Radio/L%20band%20weather%20satellite%20reception%20guide.html)
  of Meti: feeds and their tuning, and the long helix that needs no dish.
- [Elektro-L3 at 14.5° west](https://www.rtl-sdr.com/elektro-l3-arrives-at-14-5w-and-begins-testing-l-band-lrit-and-hrit/)
  on the RTL-SDR blog: timetable, first reception in Europe.
- [NOAA's notice](https://ospo.noaa.gov/data/messages/2025/08/MSG_20250819_1547.html) of the end
  of NOAA-15, and [WMO OSCAR](https://space.oscar.wmo.int/) for frequencies and plans.
- [SatDump](https://github.com/SatDump/SatDump), which decodes all of it. It can also track and
  decode live, without this box.
