# A bearing with two nearby antennas

Start with a steady, permitted test beacon at a known direction, in clear view
and well beyond the antenna spacing. Keep both antennas at the same height and
polarization. Record headings clockwise from true north. These experiments
only read files or measurements. They never switch antenna power or transmit.

| Equipment | First test | What the result means |
| --- | --- | --- |
| One directional antenna and one fixed reference | [Level sweep](#level-sweep), with one or two receivers | Strongest heading tested, sensitive to reflections |
| Two receivers with a common 10 MHz input | [Phase trial](#phase-trial) after checking coherence | Possible directions, often several |
| Two fixed omnidirectional antennas with only a switch | Compare levels and check stability | No unique azimuth |
| Several sites | [Cross bearings](tracks.md#fox-hunt) or [compare arrival times](tdoa.md) | Position only with adequate geometry and timing |

## Check the spacing

```sh
python3 -m sdrdsp bearing plan --freq 145M --spacing 3
```

Three metres gives at most 10.01 ns of propagation delay, about 0.024 samples
at 2.4 MS/s. A shared 10 MHz reference reduces frequency drift. The radios
can still start on different samples and lock their tuners at different
phases. A GPS lock alone cannot establish channel alignment.

For phase work start a little below half a wavelength. At 145 MHz half a wave
is 1.034 m, at 433.92 MHz it is 0.345 m. Larger spacings can give several
whole-cycle solutions. Even below half a wavelength, directions reflected
across the antenna line give the same phase. Record the distance between
antenna phase centres and the true heading from A to B.

## Level sweep

With two receivers, keep A fixed on a reference antenna. In a second visible
window use [Point](pointing.md) on B with a directional antenna. Set gains
manually, check for overload and sweep in both directions. Use **Check** to
compare the peak with the known beacon. A change at A while B turns can be
a change in transmitter power or fading. Repeat when A is stable.

With one receiver, use a suitable receive switch. Keep bias power off unless
every path is designed for it. At each heading let each switch settle and
measure A, then B, then A again with the same gain, bandwidth and level scale.
Use signal power in dBFS from a strong isolated carrier, not the Point page's
level over noise. Keep A fixed and rotate B. A made-up eight-heading sweep:

```sh
python3 -m sdrdsp bearing switch \
  --look   0 -60 -66 -60 --look  45 -60 -57 -60 \
  --look  90 -60 -50 -60 --look 135 -60 -57 -60 \
  --look 180 -60 -66 -60 --look 225 -60 -69 -60 \
  --look 270 -60 -70 -60 --look 315 -60 -69 -60
```

B peaks at 90°. Repeat in reverse with smaller steps before saving a bearing.
The tool subtracts the average of the two A readings from B. It requires 8–72
headings, no gap over 45°, at most 2 dB change between bracketing readings
and a unique peak at least 3 dB above the opposite half. These are screening rules.
A short fade between A readings can still fool them. If the two sweeps
disagree, keep both measurements and withhold the bearing.

## Phase trial

Use two simultaneous, sample-aligned SigMF recordings with identical centre
frequency and sample rate. Use only channels with a stable relative phase.
An Airspy and HackRF on the same GPSDO may fail this requirement. The command
does no time alignment or resampling. A steady tone alone cannot establish
that the streams were aligned.

1. Use a single narrow, unmodulated test signal offset from receiver DC.
   Keep the same paths, frequency, settings, gains and continuous streams
   throughout. Check radio clock input compatibility before connecting a
   reference. Calibration is specific to this setup.
2. Record a known direction, the direction under test, then the known direction
   again. For a first test use a beacon at two surveyed positions in separate
   time windows. Keep it stationary within each window. Allow time to settle.
3. Select three matching, disjoint windows by sample index. In this example A
   to B is east, the calibration source is north, and the beacon is at 145 MHz.
   Both receivers are tuned slightly away from it, for example 144.990 MHz
   at 80 kS/s. Replace the filenames and sample indices with your own.

```sh
python3 -m sdrdsp bearing phase A.sigmf-meta B.sigmf-meta \
  --freq 145M --spacing 0.8 --axis 90 --reference 0 \
  --starts 0 800000 1600000 --count 8192
```

The tool measures B minus A at the tone in eight blocks per window. It removes
the reference offset by interpolating the shorter phase arc at the time of
the test. For a distant source near
the horizon, corrected phase in cycles equals spacing in wavelengths times
the cosine of the angle from the A-to-B axis, modulo one cycle. The command
reports every matching horizontal bearing. In the synthetic test, 30° and
150° both fit. Repeat on a different axis with fresh calibration or use an
independent directional sweep. Do not mark both alternatives as measurements.

The tool refuses clipping, declared gaps, a weak or unstable tone, more than
10° phase movement within a window or between the reference windows, and
spacings above 16 wavelengths. Each metadata file is limited to 256 KiB and
each window to 262,144 samples. A slip and recovery between windows, missing
samples without timestamps, reflections or an elevated source can still
bias an apparently stable result. Recheck after any retune or restart.

## Moving sources and other boxes

At 145 MHz, 1 m/s of radial speed changes frequency by about 0.48 Hz. The
same shift fits many directions. Two close antennas see nearly the same shift
for a distant moving source. Oscillator drift can also mimic motion.
Use multiple short observations with their times. Do not combine bearings
across a moving track as though they described one stationary source.

For a stationary test, take bearings from separated sites with a good crossing
angle. Record the uncertainty and the same nominal frequency at each site.
For time differences, use [three or more receivers](tdoa.md) and a reference
signal. Fleet membership alone supplies neither time nor phase alignment.
A future differential Doppler experiment needs simultaneous calibrated
frequency estimates at separated sites and known motion or a track model.

These are synthetic and offline checks. No physical baseline has been qualified.
