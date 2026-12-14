# Weak signals in heavy noise

`sdrdsp weak` pulls signals out of noise that hides them from a waterfall,
and removes noise that is not random (clicks, bursts, local interference).
Everything is numpy, runs on recordings (`.sigmf-meta`) and decoder logs,
and each method has a simulated scene that checks its own answer:

```sh
python3 -m sdrdsp weak demo all
```

```text
ok  matched       0.05 s     2047-chip code at -18 dB per sample, found at the exact sample
ok  fold          0.04 s     400 repeats of a pulse at -12 dB
ok  carrier       0.10 s     unknown carrier at -32 dB per sample
ok  cyclo         0.07 s     BPSK at -10 dB: symbol rate and carrier from its cycles
ok  kurtosis      0.05 s     steady carrier and radar bursts told apart, bursts removed
ok  blank         0.05 s     655 ignition clicks removed: +18 dB on a weak carrier
ok  coherence     0.06 s     what two receivers with their own loud local noise hear in common
ok  combine       0.07 s     4 receivers aligned and summed: +6 dB
ok  coincidence   0.00 s     30 real events among 1200 local ones on 3 nodes
```

Every detector also runs on noise alone in its demo, so one that always
fires cannot pass. Thresholds come from the statistics of noise for a
false-alarm probability (`--pfa`, default 1e-3 for the whole search), not
from hand-tuned numbers.

## Which method when

| You know... | Method | Gain | Command |
| --- | --- | --- | --- |
| the waveform (preamble, sync word, chirp, PN code) | matched filter | N samples of template: 10 log N dB | `weak match rec --template sync.sigmf-meta` |
| it repeats with a known period | epoch folding | coherent N, incoherent about sqrt(N) | `weak fold rec --period 0.5` |
| nothing, but it is a narrow carrier | long FFT + averaging | FFT length; averaging lowers the threshold | `weak scan rec` |
| nothing, but it is digital | cyclostationary analysis | finds symbol rate and carrier below the noise | `weak scan rec` (cycles_hz) |
| the band has bursts or clicks | spectral kurtosis, noise blanker | removes non-Gaussian noise before integrating | `weak scan rec --blank --excise` |
| two or more receivers hear it | coherence, align and combine | local noise averages away; N receivers: 10 log N dB | `weak coherence a b`, `weak combine a b c` |
| events from several channels or nodes | coincidence | rejects single-site interference, with a p-value | `weak coincide box.jsonl pi.jsonl` |

### Matched filter

Correlating with the known waveform is the best any receiver can do in
white noise: the output SNR is the template length times the input SNR. A
2047-sample code at -18 dB comes out at +15 dB. The statistic per lag is
normalised so pure noise averages 1, and the threshold covers every lag
searched. Doppler or clock offset larger than about 1 / template duration
smears the peak; split the template, or search a few frequency offsets.

### Folding (coherent and incoherent integration)

For a signal that repeats every P samples (a beacon, a radar pulse, a
pulsar), averaging the repeats shrinks the noise. Coherent folding averages
complex samples and gains N, but only if the phase repeats (same carrier,
locked clocks: use the 10 MHz reference). Incoherent folding averages power
and gains roughly sqrt(N) with any phase.

### Carrier search

An FFT of length L is a bank of narrow filters: a carrier sits
`10 log(L / 1.5)` dB above one Hann bin's noise. Averaging M spectra does
not raise the carrier further but shrinks the noise spread by sqrt(M),
which lowers the threshold. Keep the carrier within a bin per FFT (drift
less than rate / L), so correct the radio's ppm first (`sdrbox calibrate`).

### Cyclostationary analysis

Noise is stationary. A modulated signal is not: its statistics repeat every
symbol. The lag product `x[n+l] x*[n]` of a digital signal has spectral
lines at the symbol rate even at -10 dB SNR, and BPSK's conjugate product
`x[n] x[n]` has a line at twice its carrier offset. A plain tone has no
cycle frequency, so this tells a modulated signal from both noise and
carriers without knowing the modulation. `weak scan` reports the cycle
frequencies it finds.

### Spectral kurtosis and the noise blanker

Spectral kurtosis (SK) measures, per frequency bin, how Gaussian the power
is over time: 1 for noise, below 1 for steady carriers, above 1 for
anything that comes and goes (radar, switching supplies, frequency hoppers,
clicks). Bins with SK above 1 only raise the floor when you average, so
`--excise` zeroes those time-frequency cells first. The noise blanker
removes short impulses at full bandwidth, before any filter smears them;
its threshold comes from the median, which the impulses do not inflate.

### Several receivers: coherence and combining

Each receiver has its own noise: its LNA, the PC next to it, a neighbour's
plasma TV. Noise that is local to one receiver does not appear at the
other, so the cross spectrum of two receivers keeps only what both hear.
The magnitude-squared coherence has an exact threshold for independent
noise, `1 - pfa^(1/(M-1))` over M frames.

`weak combine` lines up the same signal from several receivers with the
TDOA correlator ([tdoa.md](tdoa.md)), rotates each to a common phase and
adds them with maximal-ratio weights. With independent noise the SNR grows
with the number of receivers. Use recordings started together (`sdrbox tdoa
capture`) and, for long coherent sums, the shared 10 MHz reference.

### Coincidence between channels or nodes

A meteor ping, a lightning click or a burst shows up at several receivers
within milliseconds; interference at one site does not. `weak coincide`
groups events from JSON-lines logs within a window and reports how many
chance coincidences the event rates predict (per combination of k channels,
`k w^(k-1) prod(r_i) T`) and a Poisson p-value. Pair it with the
meteor counter or the sferics counter in [inventions.md](inventions.md).

## Python

```python
from sdrdsp.weak import detect

stat, dets = detect.matched_filter(x, template)
k = detect.spectral_kurtosis(x, rate, nfft=256)
clean, frac = detect.blank_impulses(x, k=6)
out = detect.align_and_combine([a, b, c], rate, max_lag=50e-6)
```

The environment can also explain what you hear: see
[environment.md](environment.md) for correlating detections and noise
floors with storms, flares and geomagnetic activity.
