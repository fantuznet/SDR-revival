# Gain and sensitivity

Every radio in the box has several gain stages, each with its own range
and step. One `gain:` number means
something different on every radio (tuner dB on an RTL-SDR, a linearity
step on an Airspy, the LNA alone on a HackRF), and without it
the programs' own defaults or AGC decide. sdrbox knows the
real stages, tunes them per radio and per band, remembers the best setting
per radio serial number, and learns from what the decoders receive.

- [The stages of each radio](#the-stages-of-each-radio)
- [What a station starts with](#what-a-station-starts-with)
- [Tune before launch, refine with traffic](#tune-before-launch-refine-with-traffic)
- [How the tuner picks a step](#how-the-tuner-picks-a-step)
- [Learning from decoded traffic](#learning-from-decoded-traffic)
- [Dashboard](#dashboard)
- [Command line](#command-line)
- [Stations file](#stations-file)
- [Transmit gain](#transmit-gain)
- [Limits](#limits)

## The stages of each radio

From the driver sources (libairspy, SoapyAirspy, SoapyRTLSDR, SoapyHackRF,
libbladeRF). `sdrbox gain stages <driver>` prints the same.

| Radio | Stage | Range | Notes |
| --- | --- | --- | --- |
| RTL-SDR (R820T/R828D) | TUNER | 0 to 49.6 dB in 29 fixed steps | no setting: tuner AGC |
| Airspy R2 | LNA, MIX, VGA | 0 to 15 each (register steps of about 1 to 1.5 dB) | or a preset, below |
| Airspy R2 | linearity / sensitivity preset | 0 to 21 | libairspy's tables of LNA/MIX/VGA; airspy_adsb, AIS-catcher and acarsdec take presets |
| [Airspy HF+](airspy-hf.md#gain) | LNA, RF | 0 or 6; -48 to 0 dB, 6 dB steps | the radio sets them itself; no tuning at the start of a station |
| [SDRplay RSP](sdrplay.md#gain) | IFGR, RFGR | 20 to 59 dB and 0 to 27 at most, both of reduction: 0 is the most gain | the radio sets them itself; `gain: 0` to `39` is 59 minus IFGR |
| HackRF One | AMP | off or on: about 11 dB (SoapySDR setting 0 or 14) | in front of everything: best noise figure, first to overload |
| HackRF One | LNA | 0 to 40 dB, 8 dB steps | |
| HackRF One | VGA | 0 to 62 dB, 2 dB steps | baseband; [how the box shares a gain out](#a-hackrfs-gain) |
| bladeRF 1 (x40/x115) | lna | 0, 3 or 6 dB (bypass, mid, max) | |
| bladeRF 1 | rxvga1 | 5 to 30 dB | |
| bladeRF 1 | rxvga2 | 0 to 30 dB, 3 dB steps | baseband |

The HackRF tuner estimates total receive gain using about 11 dB when
the amplifier is on. The actual gain varies with frequency. The station
configuration and SoapySDR still use `AMP: 14` for on and `AMP: 0` for
off. Existing settings and transmit power limits are unchanged.

### Is the HackRF's amplifier broken?

It breaks easily, and the radio works on without it, so it can go unnoticed.
A good one makes every signal about 11 dB stronger. A broken one makes them
weaker. On the box this was seen with, 20 signals between 50 and 462 MHz were
24 to 32 dB weaker with it on, and reception with it off was normal
([#428](https://github.com/fantuznet/SDR-revival/issues/428), with a chip that
can replace it).

To find out, press **Check the amplifier** on the HackRF in this panel, or:

```sh
sdrbox gain amp hackrf          # the radio's name in the stations file; it must be free
sdrbox gain amp hackrf 392M     # another band, where no FM station is strong
```

It listens to FM radio for a few seconds with the amplifier off, on, off and on
again, and compares the stations that stand out. A station of your own on that
radio pauses for it when you tick **pause the station**; an OpenWebRX+ station you
stop first. The answer stays with the radio
in the panel and in `sdrbox gain show`. The tuner then never tries a broken
amplifier, also not with `hackrf_rx_amp`. After a repair, check again. With
fewer than 3 steady signals there is no verdict. The box does not transmit while
the check runs.

The comparison tests the entire amplified receive path. It cannot isolate
the amplifier chip from its switches. A short, silent or non-finite capture
or a reported sample loss cancels the comparison. The tool requests AMP off
even if the measurement raises an error. A failed request leaves the physical
state unknown. Check the radio before using it again.

On 2026-12-27 `sdrdsp ampcheck` ran on the HackRF above and said "broken": 18 steady
FM signals were 21.8 dB weaker with the amplifier on (the middle one of all changes),
and as strong as before afterwards. A radio with a good amplifier, and the button on a
real radio, are not tried yet.

**In SoapyHackRF an overall gain of 52 dB or more switches the amplifier on.** In 0.31.0
and before the box passed such a number on, and the amplifier stayed on even when the stages said `AMP=0`, and for the programs after it too
([#646](https://github.com/fantuznet/SDR-revival/issues/646)). Now `AMP` in `gain_stages` or
`SDRDSP_GAIN_ELEMENTS` decides in every `sdrdsp` tool: measured on a real HackRF One on 2027-01-01,
in both directions. A number alone [never switches it on](#a-hackrfs-gain) any more.

`sdrdsp autotune hackrf` and the dashboard's tuner leave the amplifier off
unless you ask for it. How to keep it alive:
[transmit.md](transmit.md#do-not-break-the-hackrf).

A *setting* is one of:

```yaml
gain_stages: {TUNER: 33.8}                 # RTL-SDR
gain_stages: {preset: linearity, step: 14} # Airspy preset
gain_stages: {LNA: 10, MIX: 6, VGA: 9}     # Airspy by hand
gain_stages: {AMP: 0, LNA: 32, VGA: 24}    # HackRF
gain_stages: {lna: 6, rxvga1: 30, rxvga2: 9} # bladeRF
```

Values snap to the radio's steps. Stages left out keep the programs'
usual defaults. Every program gets the same setting: the tools that open
the radio themselves get their own flags (rtl_433 `-g` where it opens the
radio itself, readsb `--gain`,
`--hackrf-vgagain`, AIS-catcher `-gr`/`-gm`/`-gf`, bladeRF_adsb lna and
VGAs, airspy_adsb and acarsdec the nearest linearity step), and sdrdsp
sets each SoapySDR gain element from `$SDRDSP_GAIN_ELEMENTS`.

### A HackRF's gain

Without a setting, every tool of the box starts a HackRF at **LNA 40, VGA 28, amplifier off**
(68 dB). When it looks at a part of 76 to 108 MHz, the FM band, it takes **VGA 16** (56 dB).

A number is shared out the same way: the LNA gets as much of it as fits, in steps of 8 dB up to
40, and the VGA the rest, up to 62. So `--gain 48` is LNA 40 and VGA 8, and 102 is the most. The
amplifier stays off whatever the number is; `AMP: 14` in `gain_stages` switches it on. This is so for
`sdrdsp` by hand, `run: sdrdsp` stations, the measuring tools and OpenWebRX+. Up to 0.31.0 the
number went to SoapyHackRF, which gives the VGA a third of it and adds the amplifier from 52 dB on.

Measured on one HackRF One on 2027-01-01, with an outdoor antenna, a 1.75 MHz filter and the amplifier
off. The numbers say how much weaker a signal may be to stand out as much as with LNA 32, VGA 16,
which `--gain 48` was before
([#645](https://github.com/fantuznet/SDR-revival/issues/645)):

| LNA | VGA | 100 MHz | 433.9 MHz | 868.3 MHz | 1090 MHz | 2.44 and 2.46 GHz |
| --- | --- | --- | --- | --- | --- | --- |
| 24 | 24 | -1.1 dB | -1.4 dB | -1.3 dB | not measured | not measured |
| 32 | 16 | 0 | 0 | 0 | 0 | 0 |
| 32 | 48 | not measured | not measured | not measured | 7.9 dB | 8.9 dB |
| 40 | 8 | 0.4 dB | 0.4 dB | 0.4 dB | not measured | not measured |
| 40 | 16 | 3.2 dB | 6.1 dB | 6.2 dB | 6.2 dB | 7.0 dB |
| 40 | 22 | 3.9 dB | 8.9 dB | 9.2 dB | 9.3 dB | 10.6 dB |
| **40** | **28** | **4.2 dB** | **9.9 dB** | **10.3 dB** | **10.4 dB** | **12.5 dB** |
| 40 | 34 | 4.8 dB, 28 % of the samples at full scale | 10.2 dB | 10.6 dB | 10.8 dB | 13.2 dB |

With less gain the steps of the 8-bit converter are louder than what the antenna brings. At LNA 40 and
VGA 28 a strong FM station was just below full scale (0.002 % of the samples reached it), and a wider
view holds more stations. VGA 16 costs 1 dB there and leaves 12 dB more room.

This is one radio on one antenna. Near a strong transmitter less is right: when signals appear in the wrong
place or a noise check reports clipping, go down to `--gain 56` or `--gain 48`, or let the box
[tune the gain](#tune-before-launch-refine-with-traffic).

readsb keeps its LNA 32 and VGA 48 and `hackrf_sweep` its own start for now. At 1090 MHz the table puts LNA 40,
VGA 28 2.5 dB ahead of readsb's pair, but counting aircraft messages did not settle it: in three runs of 90
seconds each, with an RTL stick on another antenna beside it, the HackRF had 0 to 22 % of the stick's messages with
40/28 and 1 to 43 % with 32/48.

Tried with the program itself on the same HackRF One, 2027-01-01: the noise of a recording rose by
10.2 dB at 433.9 MHz and 9.8 dB at 868.3 MHz against 0.30.0, as the table says, and a whole view at 97.6 MHz stayed
9.4 dB below full scale with VGA 16, where VGA 28 filled it. Weather sensors at 433.92 MHz, as the box runs rtl_433,
in turns of 95 seconds: 7, 10 and 8 messages with the new start and none in three turns with the 30 dB of 0.30.0.
OpenWebRX+, AIS-catcher, the live view and the surveys have only run with simulated radios so far; the list is in
[#651](https://github.com/fantuznet/SDR-revival/issues/651).

AIS-catcher and rtl_433 on a HackRF start at LNA 40, VGA 28 too. There and in readsb `gain:` is the LNA
alone, and a station that names it keeps the VGA it had (`vga_gain:`, 40 in AIS-catcher, 48 in readsb).

Other programs start elsewhere, as read from their sources on 2027-01-01:

| Program | HackRF without a setting |
| --- | --- |
| [HackRF manual](https://hackrf.readthedocs.io/en/latest/setting_gain.html) | LNA 16, VGA 16, then up in equal steps |
| SoapyHackRF, and so OpenWebRX | LNA 16, VGA 16 |
| SDR++ | LNA 0, VGA 0: the user sets them |
| AIS-catcher | LNA 8, VGA 20 |
| rtl_433 | LNA 40, VGA 20 |
| readsb | LNA 40, VGA 48 |

### An Airspy has no gain in dB

SoapySDR offers one overall gain for every radio. On an Airspy its driver
fills the LNA first, then the mixer, then the VGA, so an overall 15 leaves the
VGA at 0 and weak signals below the converter's steps. The Airspy's automatic
gain has the same gap: it covers LNA and mixer, and the VGA stays where the
last program left it (0 after power-up). So 0 to 21 means a step of libairspy's
linearity preset everywhere, 15 where nothing is set (LNA 9, MIX 6, VGA 11):

- sdrdsp by hand (`--gain 15`), its spectrum, experiments and gadgets. Above
  21 a number is still SoapySDR's overall gain.
- rtl_433 with a `rate:`, where it opens the radio itself and gets each stage
  by name (`-g LNA=9,MIX=6,VGA=11`).
- OpenWebRX+ bands.
- The measuring tools: `sdrdsp bench`, `noisemap` and `tdoa`, the antenna
  survey, the RF map and the DAB+ calibration.

Up to version 0.23.0 the measuring tools passed on the overall number, so an
Airspy's stored noise results at 15 were taken with the VGA at 0. Results now
name the stages (`gain_stages`, for example `LNA=9,MIX=6,VGA=11`), and the
antenna ranking and the RF map keep results without them apart. The summary of
`sdrbox calibrate report` marks an old suggested gain with **measure again**.
How many dB lie between the two was not measured on a radio.

## What a station starts with

Stations that open a radio (decoders, recorders, `run: sdrdsp` jobs, and
the same stations started by a schedule) start through the gain launcher.
The first rule that applies wins:

1. The station's own `gain:` number or `gain_stages:`. Never changed.
2. `gain: agc` on the station: the radio's or program's own AGC.
3. A setting pinned from the dashboard for this radio and band.
4. A trial of a neighbouring setting (with `refine: explore`).
5. The radio's tuned setting for the band, if younger than
   `max_age_days` (14).
6. Otherwise, with `prelaunch: quick` (the default) or `gain: tune` on the
   station: a quick tune right before the program starts (two to ten
   seconds), stored for next time.
7. Otherwise the program's default, as before.

Settings are stored per radio *serial number* (so two RTL sticks keep their
own) and per *band*: 2 m, 70 cm, ISM 433, ADS-B, airband, FM broadcast (the
band of [your country](regions.md#the-band-plan-itu-regions-1-2-and-3)),
weather satellites, and so on. The list in `sdrbox/src/sdrbox/gainmodel.py`
includes an HF fallback below 30 MHz. Outside named bands the key is
the nearest MHz. For example, 300.4 MHz uses `~300M` and 300.6 MHz
uses `~301M`. Half-MHz ties go to the even key. Existing pins and
measurements keep their original keys. What sits in front
of the radio is part of the key: an upconverter, direct sampling, the
XB-200 or a powered mast preamp (bias tee) change the noise, so they get
their own setting. A station moved to another band is tuned for that band
the next time it starts, and gets its old setting back when it returns.

The store is `/var/lib/sdrbox/gain/tuning.json` (in backups). OpenWebRX+ starts
each of its bands at the pinned or tuned gain too, but never tunes by itself
([openwebrx-devices.md](openwebrx-devices.md#gain)).

## Remove the bladeRF's DC offset

A bladeRF 1 (x40, x115) adds a constant at the frequency it is tuned to, about
ten times its noise on 2026-12-24. The best correction depends on the gain and
the frequency. The gain launcher measures the correction at station startup
using the selected receive gain. It checks the hardware serial and FPGA
size with `bladeRF-cli info` before changing receiver settings. When an XB-200
is configured it also checks the J62 mode. Only a confirmed Classic with a
matching serial can proceed to `cal dc rx`. The calibration receives only.
The launcher can retry a busy identity check but never replays the calibration
command. A successful result needs exactly one valid I value and one valid Q
value, with no accompanying error from the tool. The panel keeps a warning
for a failed calibration and the station can still start.

- To set a band up: pin its gain, then start the station. Every later start,
  also after a reboot or a replug, repeats the calibration with that pin.
- After changing the antenna, press **Calibrate now** or restart the station.
  sdrbox does not notice a changed antenna.
- The panel's **Offset removed** column shows when each band was last
  calibrated. The radio holds one correction at a time, so the stored values
  are for information and are measured again at each start.

`dc_calibration: false` under `autotune:` disables the gain launcher's
calibration and the manual gain calibration controls. The [ADS-B software
decoder](adsb.md#with-a-bladerf) and [recordings](bladerf.md#why-decoders-tune-beside-the-signal)
still perform their own calibration. OpenWebRX+
opens the radio itself and changes bands on its own. The gain calibration
skips remote and simulated radios and the bladeRF 2.0.

## Tune before launch, refine with traffic

Both, because they answer different questions.

**Before launch** the question is: how much gain can this radio take on
this band without overloading? That only needs the band's noise and its
strongest signals, which a few short captures measure. Waiting for traffic
first would mean running the first hours with a setting that may clip or
intermodulate (a broadcast or paging transmitter nearby is enough), and a
decoder that is overloaded receives *less* traffic, so it could not learn
its way out. A quick tune costs two to ten seconds once per radio and band
(less when re-checking near an old setting), so it is done when there is
no fresh setting: the first start on a band, after `max_age_days`, or from
the dashboard. A scheduled satellite pass starts at the horizon, where
the satellite is still weak, which is exactly when the band's noise can be
measured without it.

**After traffic** the question is: which of the settings that do not
overload decodes best? Noise measurements cannot tell whether one more
step lets a weak beacon through or lets a strong one's splatter in, but the
decoders can. Two settings differ by a few percent of messages, so it
takes hours of traffic to tell them apart, which is why this runs in the
background and changes the setting only with good evidence.

## How the tuner picks a step

`sdrdsp autotune` keeps the radio open while walking a *ladder* of settings
from least to most gain. The ladders raise the front-end stages first
(they set the noise figure) and the baseband stages last: the RTL tuner
table, Airspy linearity 0 to 21, HackRF LNA 0 to 40 then VGA
(the RF amp only with `hackrf_rx_amp: true`), bladeRF lna, then rxvga1,
then rxvga2. At each step it captures a short burst and measures:

- the noise floor: the median of the spectrum, taken as the median over
  FFT blocks, so a packet that comes and goes is not floor
- the peak sample against ADC full scale, and how many samples clip
- the SNR of the steady signals (strongest bins over the floor)
- spurs that grow two to three times faster than the gain (third-order
  intermodulation: overload that does not clip yet), a noise floor that
  grows more than 3 dB faster than the strong signals (the same, all over the
  band), and strong signals that grow much less than the gain, and hardly any
  more in the steps above (compression)

A signal can also change by itself between two steps. Music moves the power of an
FM station from bin to bin by 10 dB and more. So the tuner adds up the power of the
strong signals, and measures the steps again between which an overload seems
to start: five more times since 0.25.1, twice before. Only what is still there counts. On an Airspy at two FM
broadcast frequencies on 2026-12-26, one capture of each step made the tuner stop
far too early in 40 and 53 % of the runs (step 3 to 9 of 21, with the best signal at 16 to 20).
With two more captures it chose 14 to 20 in all of them, and 18 three times out of three on the radio. These were 300 searches per
frequency, replayed from eight recorded rounds of all steps. A HackRF has larger steps. In 56
made-up FM bands, two more captures still took music for overload in 7, five in none.

The gain table of a radio is not exact either. On a real RTL-SDR the step from 8.7 to 12.5 dB
gave 1.3 dB in one band, and the steps above it 36 of 37 dB. Until 0.25.1 the tuner took one such
step for compression and closed everything above it: it chose 8.7 dB there, and 33.8 dB on the
aircraft band, where 49.6 dB had shown 42 aircraft instead of 18
([#501](https://github.com/fantuznet/SDR-revival/issues/501)). A receiver that is really full has less than
3 dB left, however far the gain goes up. So a small step counts as compression only if the steady
signals do not grow by 3 dB or more in at least two of the steps above it.

The last two RTL-SDR steps have too few steps above them for this check. If the
tuner suspects compression between adjacent settings at most 4 dB apart, it
uses the six captures at each setting to compare the same strong signals. It
allows the higher setting only if those signals gain more than 1 dB both in
power and in signal to noise. Clipping, headroom and intermodulation limits
still apply.

Tried on the same stick on 2026-12-27, the search of 0.25.1 and the repaired one in turn: in the
first band 8.7 dB before and 49.6 dB after, twice each; on the aircraft band 29.7, 33.8 and 49.6 dB
before, 44.5 and 49.6 dB after. The last 5 dB of the table gave 1.4 to 1.6 dB in signal to noise
there. The full search sometimes stopped early because the strongest steady signal
was a line of the stick's own clock at 1094.4 MHz, or 38 times 28.8 MHz
([#522](https://github.com/fantuznet/SDR-revival/issues/522)).

For an RTL-SDR the tuner now leaves out the bins around each multiple of
28.8 MHz when comparing signals and measuring their SNR. It allows 100 ppm
either side for clock error and three more FFT bins for leakage. This also
excludes real signals inside those windows. The spectral peak, noise floor
and checks for clipping and headroom still use the original measurements.
Synthetic captures cover both changes. A repeat on the stick and a second
receiver is still needed. The clock line lies outside the quick search at
1090 MHz, so it cannot explain the occasional lower gain there.

The standalone `sdrdsp autotune rtlsdr 1090M` search now uses the same
29 R820T/R828D settings as the dashboard. Its old generic 3 dB steps stopped
at 48 dB. Both modes can now test 49.6 dB. The headroom and overload checks
still decide whether to use it. Supply `--candidates` for a different tuner.

A radio hands its samples out in blocks, 55 ms long for a HackRF at 2.4 MS/s, and the ones from
before a change of gain come first. The tuner therefore waits by the clock until they are gone.
It also waits for the first samples before it sets a gain at all. A HackRF whose gain is set right
after the start can go deaf, and the next program on it starts deaf too; opening the radio again
brings the signal back. Before 0.25.1 the tuner did neither: on a real HackRF seven searches for
one FM station chose 24 to 92 dB. Afterwards fourteen of fourteen chose 52 or 56 dB.

A HackRF below 8 MS/s is tuned with the filter and the rate that keep other stations from
folding into the band (see `sdrdsp/hackrf.py`), as the receivers use it. Whether something clips is
read before that filter, from the samples of the converter.

Each step also reports an estimated noise density (`floor_dbfs_hz`) and
the strongest spectral bin (`peak_dbfs`) on the
[live spectrum scale](dashboard.md#comparing-noise-measurements).
Both use mean power over the FFT blocks, so short bursts can affect
them. The gain decision still uses the burst-resistant, per-bin
`floor_db` for the knee and SNR. `top_dbfs` measures the largest sample
for headroom. A full sweep reports the median density and highest
spectral peak across tuning points for each gain. Older saved results
without density show a dash until the next tune.

Airspy tuning defaults to the lowest supported rate advertised by
the receiver, usually 2.5 MS/s on an R2 or 3 MS/s on a Mini. An explicit
`--rate` must also be advertised by the attached model. Spectrum and
noise captures apply the same check before sending antenna power settings.
The SoapyAirspy sample-rate readback alone can echo an unsupported request.

A step is *usable* when nothing clips, peaks keep `headroom_db` (3 dB)
below full scale, and no intermodulation or compression has started at it
or below it. At low gain the ADC's own noise sets the floor and every dB
of gain is a dB of sensitivity. Once antenna and front-end noise set the
floor, more gain only eats headroom. The tuner asks for two things: the
floor has risen `knee_db` (4 dB) over the lowest step's floor, and the noise
that does not grow with the gain is less than a tenth of the floor. The
second needs gains in dB, which an Airspy's register steps are not. There the
tuner [measures the radio's own noise](#an-airspys-own-noise) instead. It picks
the first usable step that has both, or a higher usable one if the steady
signals reach their best SNR there; if the floor never reaches the knee (a deaf
antenna, or a band set by the ADC), the highest usable step. When even the
lowest step overloads, it picks that and says so: a band filter or an attenuator
is the cure, not gain.

Quick mode measures about seven spread-out steps, then the steps next to
the best one; when re-checking, the steps around the old best plus the
lowest one. Steps at the start of an overload are measured six times. Full mode measures every step at three points across the band.
`sdrdsp autotune simulate` runs the same search on a model receiver (ADC
noise, a front end with a third-order intercept, clipping) with a quiet
band or two strong nearby carriers.

### An Airspy's own noise

An Airspy's noise floor climbs twice. Up to linearity step 6 the VGA goes up,
and with it the noise behind the LNA and the mixer: about 5 dB. From step 6 to
12 only the LNA goes up, and the floor stays where it is, because the antenna
is not heard yet. It climbs again from about step 13. An R2 left at step 6
decoded no APRS in eight minutes. At step 17 it decoded as much as a HackRF
beside it ([#358](https://github.com/fantuznet/SDR-revival/issues/358)).

So the tuner measures each VGA value once more with the LNA and the mixer at 0,
which leaves the radio's own noise. It goes on until the floor is 10 dB over
that. If no usable step gets there, it takes the highest usable one.

Airspy results stored before this do not count any more, unless their setting
won by its decodes: a station tunes again at its next start, and OpenWebRX+'s
bands use the radio's own start gain until then. The panel and `sdrbox gain show`
mark them *older tuner*. The same goes for a result of any radio that compression
limited before the change of [#501](https://github.com/fantuznet/SDR-revival/issues/501). Pinned settings
stay: pin the new one yourself, or unpin the band.

## Learning from decoded traffic

While a station runs, sdrbox counts its decoded messages per setting, with
the time on air, and the message SNR where the decoder reports one
(rtl_433 now runs with `-M level`). RSSI is not used: it moves with the
gain itself.

- `refine: observe` (default): when another setting of the same radio and
  band has clearly decoded more, it becomes the band's best at the next
  start. "Clearly": at least `min_messages` (30) and most of `trial_hours`
  on air each, at least 15 % more messages per hour with a Poisson test
  z >= 2, or the same rate and a mean SNR 1.5 dB higher.
- `refine: explore`: also tries the settings next to the best one, for
  `trial_hours` (6) each, never one the last sweep found overloading,
  and keeps the winner. Each switch restarts the station, a gap of a few
  seconds. The same neighbour is not tried again for three days.
- `off`: nothing is counted.

Message rates follow the time of day, so a trial compares its hours with
all the hours of the current setting; equal-length trials at different
times even this out over days, and the thresholds are deliberately high.

## Dashboard

The **Gain & sensitivity** panel on **Spectrum & RF** (`/spectrum`) shows, per radio: the stages and their
ranges, what each station runs with and where the setting came from (its
own, pinned, tuned, trial, default), the stored settings per band with
floor in dBFS/Hz, floor rise, SNR, headroom, age and decodes per setting, and for the HackRF
and bladeRF their TX stages and the TX page's caps.

- **Tune now**: a quick tune or full sweep at a frequency, with a chart of
  noise floor and SNR per step (red: overload or intermodulation). A radio
  in use is only tuned with *pause the station*: the station stops for the
  run and starts again with the new setting. A
  [planned run or a booking](radio-plan.md#borrow-and-give-back) is never paused.
- **Calibrate now** (bladeRF 1): removes the radio's DC offset at the frequency
  in the same row, with the band's pinned or tuned gain. The dashboard
  reserves the radio while calibrating. *Pause the station* can temporarily
  stop a restarting receiver. A manual Stop or Free, a station or radio
  change, or an active TX guard prevents automatic resumption. Stop
  one-shot jobs, edge transfers and external programs yourself first.
- **Set by hand**: sliders for every stage (or the Airspy preset and step);
  **Pin for band** fixes it for that radio and band, over anything tuned.
- **Auto-tune policy**: the settings of the next section, kept in the gain
  store (no stations file edit needed).

API: `GET /api/gain`, `POST /api/gain/tune {device, freq, mode, pause}`,
`/api/gain/cancel`, `/api/gain/pin {device, band, setting}`,
`/api/gain/unpin`, `/api/gain/forget`, `/api/gain/policy`.

## Command line

```sh
sdrbox gain stages hackrf                    # stages, ranges, ladder
sdrbox gain show                             # what is stored, per radio and band
sudo sdrbox gain tune airspy 137.9M          # quick tune now (radio must be free)
sudo sdrbox gain tune airspy 137.9M --full   # every step, across the band
sudo sdrbox gain calibrate bladerf 1090M     # idle bladeRF 1 only, outside the dashboard
sudo sdrbox gain pin hackrf 2m LNA=32,VGA=20,AMP=0
sudo sdrbox gain pin airspy wxsat linearity:16
sudo sdrbox gain unpin hackrf 2m
sudo sdrbox gain forget hackrf               # or one band: forget hackrf 2m
sdrdsp autotune rtlsdr:serial=00000001 144.8M --steps
sdrdsp autotune simulate 433.92M --scenario busy
sdrdsp ampcheck hackrf                       # its receive amplifier, without sdrbox
```

`sdrbox gain launch PLAN` is what the supervisor runs for a station whose
gain sdrbox sets; it tunes if needed and then becomes the station's
program.

## Stations file

```yaml
autotune:                 # all optional
  prelaunch: quick        # quick | stored | off
  refine: observe         # off | observe | explore
  max_age_days: 14
  headroom_db: 3
  knee_db: 4
  airspy_preset: linearity   # or sensitivity (used by AIS-catcher and by run: sdrdsp)
  hackrf_rx_amp: false
  trial_hours: 6
  min_messages: 30
  tune_timeout: 25
  dc_calibration: true    # bladeRF 1: remove its DC offset at every start

stations:
  ism:   {device: nesdr, run: decoder, decoder: rtl_433, freq: 433.92M}   # tuned
  ads-b: {device: rtl-v3, run: decoder, decoder: readsb, freq: 1090M, gain: agc}
  aprs:  {device: hackrf, run: decoder, decoder: direwolf, freq: 144.8M,
          gain_stages: {LNA: 24, VGA: 30, AMP: 0}}
  sat:   {device: airspy, run: sdrdsp, command: record, freq: 137.9M, gain: tune}
```

## Transmit gain

TX stays on the TX page and its guard: the HackRF's TX VGA (0 to 47 dB)
and its amp (about 11 dB), the bladeRF's txvga1 (-35 to -4 dB) and txvga2 (0 to
25 dB). The Gain panel shows them with the caps from `tx_console:`
(`max_gain`, `allow_amp`); nothing here raises TX gain, and auto-tuning
never transmits.

## Limits

- Only the bladeRF ladder has met a real antenna. On an x115 at 1090 MHz the
  tuner used to stop at `rxvga1 25, rxvga2 0` or `30, 3`, where recordings
  gave a third to a half of the messages of the best setting, near
  `30, 15` ([issue 266](https://github.com/fantuznet/SDR-revival/issues/266)).
  The rule about the radio's own noise was added for that. With the noise
  levels measured there, a simulated x115 now gets `30, 9` to `30, 12`. A repeat on the
  radio is open. The other ladders and the headroom
  default are from the driver sources and the model receiver. A first
  `sdrbox gain tune --full` per radio and band on the real antennas, with
  a look at the chart, is the check.
- Frequency correction (ppm, `sdrbox calibrate ppm`, GPS) is separate and
  untouched.
- The quick tune needs the radio for a few seconds and sdrdsp with
  SoapySDR's Python module. Where that fails (no sdrdsp on the box, radio
  still busy), the station starts with the older setting or the program's
  default, and tuning is not retried for an hour.
- Automatic tuning skips `sdrdsp multi` jobs, including [shared
  captures](shared-capture.md). An inline group can use a single numeric
  `gain` for the entire passband. Playback uses the recording as captured.
  [Edge IQ](edge-iq.md) uses the receiver's default gain.
