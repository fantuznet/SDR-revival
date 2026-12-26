# Station check-up

Is the antenna in a quiet place, what disturbs it, and what helps? The check-up measures one
radio at one frequency for about 20 seconds and answers in plain words. It is the panel
**Station check-up** on the System page, and a command:

```sh
sdrbox checkup airspy --freq 145M      # measure, compare with the check before, say what to do
sdrbox checkup stick                   # 1090 MHz, for aircraft
sdrbox checkup --last                  # the last result again, nothing is measured
```

It only receives, and it never starts by itself. In the panel, a radio whose station runs can be
used too: with your yes the station pauses and goes on afterwards. A planned run, such as a satellite
pass, is never interrupted, and one that begins during a check gets the radio. On the command line, stop the station first. The last 200 results are
kept in `checkups.json` in the data folder.

**The first check says little, the second says a lot.** Change one thing, such as a cable, a power
supply or the place of the antenna, and check again: the box sets both results side by side.

## What it measures

| | How | What it is good for |
| --- | --- | --- |
| Noise | The middle value of the spectrum, in dBFS per Hz, always at the same gain | Only to compare: the same radio, frequency and gain on another day. From 3 dB on it is reported as a change |
| Carriers that never stop | Narrow lines that are there in every one of eight looks | Clocks, switching supplies, screens, network cables near the antenna |
| Where a line comes from | The radio tunes a little higher and looks again. A line on the air stays where it is, one from the radio's own clocks moves along | No work on the antenna changes a line of the radio itself |
| A reference that leaks | Lines on the multiples of 10 MHz ([below](#does-a-reference-clock-leak)) | A GPS clock and its cables |
| Clipping | Samples at the end of the scale | A transmitter near by overloads the radio |

The carriers stand in a table with two numbers. **Over the noise** compares with the noise of a
12.5 kHz channel: above 0 dB it is heard there. **Share of the noise** compares the carrier with all
the noise in the band, which counts for a wide receiver such as one for aircraft.

## What the numbers mean

- **Below 10 % of the noise** in total: too weak to matter for a wide receiver.
- **As strong as the noise or stronger**: at one station such a carrier at 1089.93 MHz cost the
  aircraft decoder 10 to 28 % of its messages, the weak ones. At 1 % nothing could be measured
  ([#413](https://github.com/fantuznet/SDR-revival/issues/413)).
- **On your own frequency** every carrier over the noise of the channel is in the way. It may also
  be what you want to hear, such as a beacon: look at it in the live spectrum.

These limits come from one antenna and one decoder. Take them as a first guide.

## Does a reference clock leak

A 10 MHz reference leaks at its multiples, 109 × 10 MHz = 1090 MHz among them. A receiver with a
crystal of its own sees them all off by the same parts per million, because its crystal is off. So
the check looks at the six multiples next to your frequency and searches for one offset that fits
several of them. It also works out how easily chance alone would do that, from the number of other
lines around.

- **Carriers sit on the multiples**: at least three fit, and chance would do it less than once in
  a thousand checks. *It may be that*: two fit.
- **The radio runs from this very reference** (`clock: external`): then it has the multiples inside,
  and finding them proves nothing. Take the reference's cable off the radio, plug its USB in again so
  that it starts on its own crystal, and check once more. What stays comes through the antenna.
- Multiples close to those of an RTL-SDR's own 28.8 MHz are left out.

What was measured at one station
([#413](https://github.com/fantuznet/SDR-revival/issues/413)): the clock on a power bank in place of a
long unshielded USB cable took the added noise away and left the carrier with 10 % of the power
instead of 24 to 39 %. With the 10 MHz cable off, the rest was gone. So first give the clock a
supply of its own or a short, shielded USB cable, then try a short and well shielded 10 MHz cable, more
distance between the clock with its cables and the antenna, and ferrites. Change one at a time.

## Directions the antenna misses

Half a minute cannot tell where an antenna hears nothing. The panel therefore repeats what two
longer measurements found, when they have run: the [antenna survey](antenna-survey.md), and the
[comparison with online aircraft](adsb.md#what-the-antenna-misses).

## The measurement alone

`sdrdsp steady` measures without a stations file and prints one JSON line:

```sh
sdrdsp steady rtlsdr:serial=00000001 --freq 1090M
sdrdsp steady hackrf --freq 433.5M --comb off
sdrdsp steady simulate --freq 1090M              # a made-up radio with a leaking clock
```

## Limits

- Tried on made-up signals only. The list for real radios is
  [#453](https://github.com/fantuznet/SDR-revival/issues/453).
- It says that something disturbs, and since when. It does not find the source: walk with a
  portable receiver, or switch things off one by one.
- Interference that comes and goes, such as from a motor or a heating control, is not a steady
  carrier. It shows as more noise, if it was on during the check.
- A radio on an edge node cannot be checked from the main box. Check it there.
- When the noise is that of the radio itself (a small antenna, little gain), a weak source hides under
  it. The panel says so for the RTL-SDR and the HackRF, whose 8 bits make it likely.
