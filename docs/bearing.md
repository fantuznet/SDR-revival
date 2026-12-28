# Bearings with nearby antennas

Start with a steady, permitted test beacon at a known direction, in clear view
and well beyond the antenna spacing. Keep both antennas at the same height and
polarization. Record headings clockwise from true north. These experiments
only read files or measurements. They never switch antenna power or transmit.

| Equipment | First test | What the result means |
| --- | --- | --- |
| One directional antenna and one fixed reference | [Level sweep](#level-sweep), with one or two receivers | Strongest heading tested, sensitive to reflections |
| Two receivers with a common 10 MHz input | [Phase trial](#phase-trial) after checking coherence | Possible directions, often several |
| Two fixed omnidirectional antennas with only a switch | Compare levels and check stability | No unique azimuth |
| Three or more receivers | [Array trial](#three-antennas-on-one-pc) with a triangle and optional independent monitors | Possible directions and repeatability |
| Several sites | [Cross bearings](tracks.md#fox-hunt) or [compare arrival times](tdoa.md) | Position only with adequate geometry and timing |

## Compare setups before recording

Open **Spectrum & RF → Direction finding** on the dashboard or use the CLI.
Compare up to 16 beacon frequencies per call. In the dashboard, separate
values in MHz with commas, for example `28, 145, 433.92`. In the CLI use
`--freq` once per value with a suffix such as `M` for MHz. Bare CLI numbers
are in Hz. Enter the RF at the antenna in
the range 1 kHz to 7 GHz. Use the longest distance between phase centres,
from 0.001 to 1000 m. With three qualified receivers, try the following.

```sh
python3 -m sdrdsp bearing configure --freq 145M --freq 433M --spacing 0.8 \
  --equipment mixed --channels 3 --clock verified --json
```

This triangle fits below half a wavelength at 145 MHz. At 433 MHz the same
spacing exceeds a wavelength and several headings may fit. The planner suggests
0.4 wavelengths as a starting point for **phase** trials, about 0.83 and 0.28 m
respectively. Check every baseline and antenna pattern. Very close elements can
couple. If 0.4 wavelengths exceeds 1000 m, the planner leaves the
spacing recommendation empty. For a shared layout, start with the highest frequency's spacing
and check for poor sensitivity on the lowest band. The spacing suggestion and alias flag do not apply to level sweeps.

![The dashboard favors 145 MHz for this simulated 0.8 m triangle and explains the other two bands](img/direction-finding.png)

The example above assumes a verified phase relationship. With a 3 m baseline,
half a wavelength fits across the baseline at about 50 MHz. At 145 and
433 MHz the same phase difference can fit several directions. For two
radios sharing a frequency reference, try a manual level sweep instead.

```sh
python3 -m sdrdsp bearing configure --freq 145M --freq 433M --spacing 3 \
  --equipment mixed --clock reference --method switched --mode fm --antenna yagi
```

- **Clock and channels.** Use `independent` by default or `reference` for a
  shared 10 MHz clock alone. Both lead to a level sweep. Select `verified`
  only after checking sample alignment and stable relative phase at each RF.
  Count only the qualified channels in that case. `--channels` accepts 1–5.
  Defaults are two for `mixed`, one for `single` and five for `kraken`.
  Keep free-running radios as [monitors](#free-running-receivers).
- **Method and antenna.** Automatic selection favors a pair, triangle or larger
  array with matched omnis or vertical dipoles for a qualified phase trial.
  Otherwise it suggests a fixed reference and rotating directional antenna
  such as a Yagi. A loop's opposing nulls can leave a 180° ambiguity. Override
  `--method`, `--mode` and `--antenna` independently to compare alternatives.
- **Mode and band.** Auto proposes a continuous carrier. For AM, isolate its
  carrier for phase work. For continuous FM, compare total in-channel power
  using fixed gain and bandwidth. SSB speech, packets and short bursts can
  change between switch positions. The steady-tone solver cannot follow that
  modulation. Prefer a clear local path over a distant HF skywave. At UHF,
  even small changes in cable length or position can shift phase appreciably.
  Recalibrate on each frequency and compare the results separately.

JSON lists each plan in input order. `preferred` means the setup passes the
planning rules. `conditional` includes cautions such as mirror bearings.
Both give `ready: true` for a trial. `unsuitable` lists obstacles that a
manual override cannot clear. Each plan suggests an alternative, such as a
shorter baseline or rotating a directional antenna. The planner highlights a
single preferred choice if one stands out among the frequencies supplied.
No selection probes or configures a receiver.

### Dashboard API

The dashboard submits one JSON request to `POST /api/bearing/plan` when
**Compare setups** is pressed. A typical body is shown below.

```json
{"frequencies":"145, 433.92","spacing":3,"equipment":"mixed","channels":2,"clock":"reference","mode":"fm","method":"auto","antenna":"yagi"}
```

The response uses the CLI's `plans` and `qualification` fields. The dashboard
accepts at most 2 KiB per request and runs one comparison at a time with a
ten-second timeout. Install matching versions of sdrbox and sdrdsp. Changing
any setting clears the previous recommendations.

### Five-channel KrakenSDR check

```sh
python3 -m sdrdsp bearing configure --equipment kraken --clock verified \
  --method array --freq 145M --spacing 0.8
```

Check direct tuning against the [KrakenSDR specifications](https://www.krakenrf.com/).
Verify calibration and synchronization on the unit after tuning. Trace all five
cables to their surveyed positions, check orientation and repeat a known beacon
trial across all ten pairs. A shared reference alone does not qualify the
channels. A pair tests one baseline and a triangle tests three. With four
qualified KrakenSDR inputs the planner suggests a three-channel subset.
None of those trials checks the remaining channels. The planner uses the
nominal 24–1766 MHz direct tuning range.
For recorded files use the [array trial](#three-antennas-on-one-pc).
For bearings already computed by the unit use the existing
[Kraken feed](tracks.md#bearings-from-a-direction-finder). These planning rules
have synthetic test coverage. Field qualification remains an operator check.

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

## Three antennas on one PC

Use a flat triangle with measured antenna positions in metres east and north
of a common origin. Two non-parallel baselines can remove the mirror ambiguity
in a single observation. Start with **each** side a little below half a wavelength. Avoid very short
baselines and check for mutual coupling. A larger triangle
can still have repeated solutions. Three pair measurements from three radios
share the same errors and give only two independent phase differences.

Assign each recording a role based on what has been verified.

| Input | Required | Contribution |
| --- | --- | --- |
| `--channel FILE EAST_M NORTH_M` | Simultaneous aligned samples, stable phase and the same centre frequency | Direction |
| `--monitor FILE TEST_MS` | An approximate time in this file when the signal is present | Nearby peak frequency and level only |

One computer does not synchronize USB start times. Verify alignment separately,
for example with a common split broadband calibration signal. Check phase
stability on the actual frequency. Leave any uncertain receiver, including a
free-running bladeRF or RTL-SDR, in the monitor role. No hardware changes are
needed for that role.

### Synchronized trial

Use the same known-beacon procedure as the [phase trial](#phase-trial).
For this 145 MHz example, use aligned captures containing reference, test and
reference at 0, 1000 and 2000 ms. Keep both reference windows and all test
windows on one continuous tune. The following coordinates describe a right
triangle with a longest side of about 0.92 m.

```sh
python3 -m sdrdsp bearing array --freq 145M --reference 0 \
  --channel A.sigmf-meta 0 0 --channel B.sigmf-meta 0.65 0 \
  --channel C.sigmf-meta 0 0.65 --starts-ms 0 1000 2000 \
  --duration-ms 16 --repeats 4
```

Four consecutive test windows cover **64 ms**. Choose a period short enough
that the source stays at effectively one heading. More observations can reduce
random variation. They cannot remove a fixed cable error or a steady reflection.
With a deliberately moving test source, evaluate short periods separately.

Native sample rates may differ. Each channel measures the same isolated tone
over the same elapsed time in eight blocks. This avoids combining unmatched
wideband samples. Verify that the tone lies inside **all** analogue passbands,
clear of receiver DC. Use times that give whole sample boundaries and a
multiple of eight samples per phase window. Different filters, clock changes
or retuning require fresh calibration.

Every pair has to fit every test window within 10° of phase. The search covers
360° in 0.02° steps and joins solutions across north. Each reported candidate
minimizes the summed squared phase residual within one compatible arc.

- `consistent` means three or more qualified channels left one arc at most
  20° wide. The grid step and arc width do not establish field accuracy.
- `ambiguous` preserves competing directions, a broad arc or a pair alone.
  Very small spacing may leave every heading possible.
- `inconsistent` means no common heading fits or the calibrated phase of
  a pair changed more than 10° between repeats. Check movement, multipath
  and alignment. A bad reference or an unstable input stops the trial.

### Free-running receivers

For two qualified channels and a free-running third radio, replace
`--channel C.sigmf-meta 0 0.65` with `--monitor C.sigmf-meta 1000`.
Use the actual elapsed time in C for the first test window. The tool reports
monitors in input order. With no qualified channels, the following reports
activity with status `monitor_only` and leaves bearings empty.

```sh
python3 -m sdrdsp bearing array --freq 145M --duration-ms 16 --repeats 4 \
  --monitor rtl.sigmf-meta 1000 --monitor blade.sigmf-meta 1035 --search-hz 5000
```

For example, 20 ppm at 145 MHz is 2900 Hz. The default ±2500 Hz search could
miss that RTL-SDR. Start with a known beacon, allow the receiver to warm up
and widen the search if needed. A wider search can pick up another carrier.
The strongest resolved narrow peak must clear the nearby median by 18 dB
and be within 28 dB of the strongest bin. Keep the entire search at least
four native bins from DC and two from the sampled band edges. One native bin
is 62.5 Hz at 16 ms. Check the analogue bandwidth too.

The offset is relative to the requested frequency. The span is the difference
between the highest and lowest detected offsets. A spur, fading, oscillator
drift or a different carrier can move the peak. Levels in dBFS depend on
gain and receiver settings. None of these values determines motion or adds
a directional observation.

The command accepts up to eight recordings in total, 3–12 repeats, 1024 to
262,144 samples per window and 8,388,608 complex samples across the trial.
Use [saved terrain and reflection data](bearing-terrain.md) to inspect the
possible paths for each bearing.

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
