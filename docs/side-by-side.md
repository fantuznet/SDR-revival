# Two radios side by side

The **Side by side** panel (**Spectrum & RF** page, below **Live spectrum**) lets two
radios listen to the same band at once and says which one hears it better. Use it to
compare two antennas, two places for an antenna, a filter or a preamplifier in one of
the cables, or two gain settings.

> Tried with simulated radios and calculated signals only, not with two real radios yet.

You need two radios that nothing else uses. The lists show the others with the reason
why they are not free. While the panel runs it holds both radios. It lets them go when
you press **Stop** or **Hide**, leave the page or turn to another tab. A station that
starts on one of them takes it back at once, and the panel says which one that was.

## Compare two antennas

1. Put the two antennas where they will stay, each on its own radio. Two radios of the
   same model are best.
2. Set a fixed gain for each, for example the one that **Gain & sensitivity** found.
   With `auto` a radio changes its gain while you measure.
3. Choose a band with several steady signals from different directions: FM broadcast,
   DAB+, repeaters, airport weather. Press **Start**.
4. Wait until the average is complete (15 seconds, or longer for weak signals) and
   read the sentence above the picture.
5. Press **Keep this result**, then **Stop**. Change the two antenna cables over at
   the radios and press **Start** again. The panel then says how much of the
   difference belongs to the antennas and how much to the radios.

Without step 5 you compare an antenna *with its radio and cable*. A stick with a noisy
input can hide a good antenna.

## What it shows

| Part | What it says |
| --- | --- |
| Sentence | By how much one radio hears the signals that both have better: the middle of all differences, and the smallest and largest one. Then how many signals only one hears. Under 1 dB it says "no clear difference" |
| Upper picture | Both spectra, radio A as a filled shape and radio B as a line, in dB over the radio's own noise |
| Lower picture | The difference, up where A is better and down where B is. Without a signal it is zero |
| Two waterfalls | The same part of the band at both radios |
| Table | Each signal with its frequency, width and level over the noise at each radio |

## How it compares

- **Over the noise, not in dBFS.** The dBFS of a radio depend on its gain and its
  converter, so the levels of two radios say nothing about each other. The panel takes
  the noise of each radio as zero: the level that a tenth of the band lies under.
- **The same width for both.** Two radios with different sample rates have FFT bins of
  different widths. The panel first puts both into the same steps, by power, and leaves
  out the outer tenth of each radio's span at either side, where filters fall off.
- **Crystals that are off.** When most signals of B stand a little higher or lower than
  those of A, the panel moves them onto each other and says by how much, in kHz and ppm.
  It goes up to 40 ppm; [calibration](calibration.md) removes the cause.
- **The middle is cut out.** Many radios have a line of their own there. The panel tunes
  a little beside the frequency you typed, so that yours stays visible.
- **A signal** stands 6 dB over the noise at one radio. The other one hears it, too, when
  it is there 3 dB over the noise. What is on the air for less than a twentieth of the
  time is counted but not compared: each radio looks at a part of the samples only, and
  whether it catches a short signal is luck.

## What it cannot tell

- **Too much gain** makes a radio look worse than its antenna: a strong station
  overloads it and the noise rises. Lower the gain and see whether the result changes.
- **Noise from the house** counts as noise. An antenna that hears stronger signals and
  still more noise comes out worse, which is right for listening, but says nothing
  about the antenna's own gain.
- **A band full of signals** has no free noise to measure. The panel says so. Choose
  a band with gaps.
- **Fading and directions.** Signals change from minute to minute, and each comes from
  one direction only. For the whole circle use the
  [antenna survey](antenna-survey.md); for aircraft the ADS-B receivers panel
  ([adsb.md](adsb.md)).
- The two radios do not run in step. This is a comparison of levels. Phase and direction
  finding need [other tools](bearing.md).

## What it costs

One `sdrdsp spectrum` for each radio, five rows a second, as two live spectra would. The
comparison itself is done by your browser. The panel uses the addresses of the
[live spectrum](dashboard.md#live-spectrum) and has none of its own. If a radio is open in
a live spectrum already, starting here tunes it there, too.
