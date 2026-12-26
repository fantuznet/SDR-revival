# Point a directional antenna by hand

The dashboard's **Point** page (`/point`) helps when you hold a directional
antenna, a Yagi for example, and look for the best direction. It is made for a
phone outdoors: large numbers, a tone, and one large button. It works on a PC
too.

| Tab | What it does |
| --- | --- |
| **Hunt** | Keeps bearings. Two or more from different places cross at the transmitter |
| **Pattern** | Draws the level all around while you turn the antenna once, and says where the signal comes from, how wide the beam is and how much weaker the back is |
| **Satellite** | Shows where to point through a pass, live, with the Doppler shift |

You turn the antenna. Nothing here drives a rotor, and nothing transmits. New to
it? The [Guide page](guide.md) leads through a hunt step by step.

> The page is tested with simulated radios, a made-up antenna and made-up
> compass readings. It has not been tried with a real Yagi and a real phone yet:
> [#414](https://github.com/fantuznet/SDR-revival/issues/414) lists what to check.

## What you need

- A radio that no station uses, with the directional antenna on it. The radio
  stays with the box, so either the cable reaches, or the box comes along: a
  laptop or a Raspberry Pi with a battery.
- A phone or PC with the dashboard open. For the phone's compass and position
  the browser wants the box's `https://` address:
  [phone location](tracks.md#phone-location-for-fox-hunts-and-rf-surveys).

## The meter

**Start** opens the live spectrum of the radio and measures one channel ten
times a second. The large number is the level **over the noise** beside the
channel, in dB. The bar and the tone use the same scale:

- The strongest level of the last 20 seconds is always near the top, so a
  strong signal does not run off the scale.
- **Scale** 40 dB shows everything, 10 dB makes small differences plain. Use the
  fine scale to find the exact maximum.
- **Tone: signal** climbs from 300 Hz to 2 kHz as the signal gets stronger.
  **Tone: aim** climbs as you turn towards the chosen aim or satellite.

Keep the gain **fixed**, which is the default. With automatic gain the radio
evens out the very differences you are looking for. Close to a transmitter tap
**−** until the page no longer says "too strong", or put an attenuator in.

With the tone off, the meter pauses while the screen is off or another tab is
in front.

## Which way the antenna points

Three ways, all in degrees from true north:

- **Tap or drag** the needle on the rose. The buttons beside it move it by 1° or
  5°, and the arrow keys work too.
- **Type** the direction.
- **Use this phone's compass.** Lay the phone flat on the boom with its top edge
  forward, or hold it upright so that the back camera looks where the antenna
  points. Either way it also measures how high the antenna points. iPhones, and
  Chrome in time, ask first whether the page may use the motion sensors.

A phone's compass counts from magnetic north. The page adds the declination of
your position (World Magnetic Model 2025).

Metal pulls a compass, and a Yagi is metal. Check it before you trust it: aim at
a direction you know, choose it under **Aim at** (the sun, a repeater, a place),
and tap **It points at … now**. The page keeps the difference as a correction
until you forget it. Correct again when you move the phone on the antenna.

**North up** or **Antenna up** turns the rose the way you like to read it.

## Aim at something

**Aim at** offers what the box knows, and the page then says how far to turn:

- where the bearings of the hunt cross
- the sun, while it is up
- the weak side of the [3D reception map](reception-3d.md): the direction where
  a directional antenna would add the most
- repeaters and beacons from the RF map's directory, with their frequency
- a direction, a locator or coordinates that you type

## Hunt

1. Set the frequency, start the meter and turn the antenna.
2. The rose paints the level of every direction you pointed to in the last
   minute. When you swing past the signal on both sides, the page offers the
   middle: **Strongest in the last minute at 123°**.
3. Say where you are: at the box, this phone's position, or typed.
4. Save the bearing, walk or drive to another place, and do it again.

The readings are the same as in the [Fox hunt panel](tracks.md#fox-hunt), and
both show them. The page opens the newest hunt until you name one. The [traffic
map](traffic-map.md) draws each bearing as a line, as wide as it is unsure,
with the crossing and the area around it.

## Pattern

Use a signal that stays on: a beacon, a repeater that is held open, or a
broadcast station.

- **With the compass**, tap **Start** and turn once around in about a minute. Go
  on past the start: the page stops by itself.
- **By hand**, choose a step (10°, 15°, 30° or 45°). At each stop hold the
  antenna still and tap the large button. The last stop is the first one again.

| Number | How it is found |
| --- | --- |
| **Signal from** | The middle between the two directions where the level is 3 dB down, not the single highest reading |
| **Sure to about** | One standard deviation, from the width of the beam, how lopsided it is, the step, and 5° for the hand and the compass |
| **Beam** | Degrees between the two 3 dB points |
| **Front to back** | The strongest direction against the opposite one (± 15°). "≥" means that the back is lost in the noise |
| **Over the noise** | The strongest direction |

The page also says when the numbers deserve doubt: the signal changed while you
turned, it pauses, you turned too fast, the gain was automatic, or a second
direction is almost as strong (a reflection, for example).

In simulated sweeps with 1.5 dB of fading and a hand 3° unsteady, two out of
three bearings were within the ± that the page gave. Reflections from houses
and hills are not in that test, and they cause larger errors.

The box keeps the last 50 sweeps. **Compare** puts one over another: another
antenna, another height, last year. The strength is only compared when radio,
gain, width and frequency were the same.

## Satellite

Choose a satellite. Before it rises the page counts down and shows where it
rises, how high it gets and where it sets. During the pass it shows direction,
height, distance and Doppler shift, and says **Turn right 12°, up 5°**. The
meter follows the Doppler shift. The grey edge of the rose is terrain that hides
the sky from the box's antenna, once the
[3D reception map](reception-3d.md) knows it.

The satellites are those of the traffic map (`map: satellites:`, and those of
your [schedules](../sdrbox/README.md#schedules-and-satellite-passes)) and of the
Ham info panel (`ham: satellites:`):

```yaml
map:
  satellites: [ISS, SO-50]
```

A link can open a pass: `/point?sat=ISS&freq=145800000`. The page also takes
`radio=`, `hunt=`, `bearing=` and `mode=hunt|sweep|sat`.

The angles were compared with PyEphem over two passes: within 0.04°, 0.5 km and
5 m/s.

## On the command line

```sh
sdrbox pointing list          # saved sweeps
sdrbox pointing show ID       # one of them in words (--json: everything)
sdrbox pointing pass ISS      # direction and height through the next pass
```

Sweeps are files in `<data dir>/pointing/`. Each one also downloads as CSV.

| Request | Answer |
| --- | --- |
| `GET /api/point?lat=&lon=` | Position, declination, sun, saved sweeps |
| `GET /api/point/aims` | Known stations, the weak side, the terrain's skyline |
| `GET /api/point/passes?lat=&lon=` | The next pass of each satellite |
| `GET /api/point/pass?sat=ISS` | `[time, azimuth, elevation, km, km/s away]` every few seconds |
| `POST /api/point/sweep` | Keeps `samples: [[bearing, level, noise, seconds], …]` and answers with the result |
| `GET`, `DELETE /api/point/sweep/ID` | One sweep; `ID.csv` for a table |

Without `lat` and `lon` the box's own position counts.

## How other projects do it

- [SDR ProTrack](https://www.rtl-sdr.com/sdr-protrack-an-android-radio-direction-finding-app-for-rtl-sdr-with-directional-antenna/)
  is an Android app for an RTL-SDR and a Yagi. It uses the phone's compass and
  points to the strongest signal. Here the radio may be any of the box's, and
  the phone needs no app.
- [Hackaday's field test of an HB9CV antenna](https://hackaday.com/2025/05/21/field-testing-an-antenna-using-a-field)
  draws the polar pattern from readings taken by hand and typed into a
  spreadsheet. The **Pattern** tab is that procedure without the spreadsheet.
- [gr-radiationpattern](https://github.com/luelista/gr-radiationpattern) turns
  the antenna with a stepper motor and records the level with GNU Radio. More
  exact, and it needs the turntable.
- [df-aggregator](https://github.com/ckoval7/df-aggregator) collects bearings
  from several direction finders and draws an ellipse around where they cross.
  The hunt here weighs each bearing by how sure it is and how far away it was
  taken.
- [Look4Sat](https://f-droid.org/en/packages/com.rtbishop.look4sat/) shows a pass
  as a polar path on a phone. The **Satellite** tab adds the level of your own
  radio to it.
- PortaPack Mayhem's Fox Hunt and Level apps are the model for the meter and its
  tone.
