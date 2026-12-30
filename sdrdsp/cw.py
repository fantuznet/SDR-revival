"""Morse beacons of satellites: a keyed carrier anywhere in a narrow channel.

Many amateur satellites send their name and a few values in Morse code, some
for twenty years. A person hears it at a few decibels; this reads it once the
Doppler shift is off, wherever in the channel the carrier is.

1. A spectrum every few milliseconds. In each BLOCK_S the keyed carrier is the
   line that stands high above the noise about half of the time and is gone in
   between. A steady carrier (on all the time) and data (on in many lines) are
   not taken.
2. That line is followed through the pass, mixed to zero, and its strength
   averaged over a good half of a dot: the narrower, the less noise.
3. The marks above the middle between key up and key down give the length of a
   dot: the one that marks and gaps fit best (WPM).
4. With it, the likeliest row of dots, dashes and gaps (1, 3, 7 and more dots
   long) is looked for as a whole (Viterbi), so a click or a short fade does not
   cut a dash in two. Rows that the signal hardly supports are dropped.

    sdrdsp downlink pass.sigmf-meta out --freq 435.605M --mode cw

numpy only.
"""

from __future__ import annotations

import numpy as np

from . import morse

RATE = 8000.0  # what the channel is brought to
WINDOW = 256  # samples of one spectrum (32 ms) ...
HOP = 64  # ... every 8 ms
BLOCK_S = 12.0  # the carrier is looked for in blocks this long
WPM = (8.0, 40.0)
HALF_FADE_S = 1.5  # the strength is taken over this long, either side
MIN_DB = 5.0  # key down over the noise, in one line of the spectrum
SEARCH_HZ = 3000.0  # either side of the middle
MIN_LETTERS = 6  # fewer in a row are not taken for a message
EVIDENCE = 2.0  # least support of a message by the signal: 4 is perfect, noise under 1
MAX_UNKNOWN = 0.25  # share of characters that are no Morse code


def _spectra(iq: np.ndarray, rate: float) -> tuple[np.ndarray, np.ndarray]:
    """(power per moment and line, the lines' frequencies), lowest first."""
    n = (iq.size - WINDOW) // HOP + 1
    window = np.hanning(WINDOW).astype(np.float32)
    freqs = np.fft.fftshift(np.fft.fftfreq(WINDOW, 1 / rate))
    keep = np.abs(freqs) <= SEARCH_HZ
    out = np.empty((max(0, n), int(keep.sum())), np.float32)
    for a in range(0, n, 4096):
        b = min(n, a + 4096)
        frames = np.lib.stride_tricks.sliding_window_view(
            iq[a * HOP : (b - 1) * HOP + WINDOW], WINDOW
        )
        s = np.fft.fft(frames[::HOP] * window, axis=1)
        out[a:b] = np.fft.fftshift(s.real**2 + s.imag**2, axes=1)[:, keep]
    return out, freqs[keep]


def _keyed(power: np.ndarray) -> tuple[int, float]:
    """(line of the keyed carrier, its strength over the noise in dB) in one block."""
    level = np.apply_along_axis(np.convolve, 0, power, np.ones(3) / 3, "valid")
    low, high = np.percentile(level, (20, 75), axis=0)
    floor = float(np.median(low)) or 1e-20  # of the noise in most lines
    noise_high = float(np.median(high)) or 1e-20
    score = high / noise_high
    score[(low > 8 * floor) | (high < 6 * low)] = 0  # never off: a carrier or data
    k = int(np.argmax(score))
    return k, 10 * np.log10(max(float(score[k]), 1e-9))


def carrier(iq: np.ndarray, rate: float = RATE) -> list[tuple[float, float, float]]:
    """[(time, offset in Hz, strength in dB)] of the keyed carrier, block by block."""
    power, freqs = _spectra(iq, rate)
    step = round(BLOCK_S * rate / HOP)
    out = []
    # Half over each other: a beacon as short as one block fills most of some block.
    for a in range(0, max(1, power.shape[0] - step // 2), step // 2):
        part = power[a : a + step]
        if part.shape[0] < 50:
            break
        k, db = _keyed(part)
        if db < MIN_DB:
            continue
        near = slice(max(0, k - 1), k + 2)
        on = part[part[:, k] > np.percentile(part[:, k], 60)][:, near].mean(axis=0)
        off = float((on * freqs[near]).sum() / on.sum())
        out.append(((a + part.shape[0] / 2) * HOP / rate, off, db))
    return out


def _track(points: list[tuple[float, float, float]]) -> list[list[tuple[float, float, float]]]:
    """Blocks that belong to one transmitter: near in time and in frequency."""
    out: list[list[tuple[float, float, float]]] = []
    for p in points:
        for run in out:
            t, off, _ = run[-1]
            if p[0] - t <= 6 * BLOCK_S and abs(p[1] - off) <= 40 + 5 * (p[0] - t):
                run.append(p)
                break
        else:
            out.append([p])
    return out


def _to_zero(x: np.ndarray, offs: np.ndarray, rate: float) -> np.ndarray:
    return x * np.exp(-2j * np.pi * np.cumsum(offs) / rate)


def _mean(x: np.ndarray, n: int) -> np.ndarray:
    """Over n samples each."""
    total = np.cumsum(np.concatenate(([0], x)))
    return (total[n:] - total[:-n]) / n


def _strength(
    iq: np.ndarray, rate: float, run, width_s: float, step_s: float
) -> tuple[np.ndarray, float, float]:
    """(amplitude along a run, its rate, its start in seconds)."""
    a = max(0, int((run[0][0] - BLOCK_S) * rate))
    b = min(iq.size, int((run[-1][0] + BLOCK_S) * rate))
    k = np.arange(a, b)
    base = _to_zero(iq[a:b], np.interp(k / rate, [p[0] for p in run], [p[1] for p in run]), rate)
    # Again, by the turn of the phase from one moment to the next: a filter a
    # few hertz wide needs the carrier to be in its middle.
    lag, block = round(0.012 * rate), round(4.0 * rate)
    at, more = [], []
    smooth = _mean(base, lag)
    for c in range(0, max(1, smooth.size - block // 2), block // 2):
        z = smooth[c : c + block]
        if z.size <= 2 * lag:
            break
        turn = z[lag:] * np.conj(z[:-lag])
        turn = turn[np.abs(turn) > np.percentile(np.abs(turn), 60)]
        at.append(c + z.size / 2)
        more.append(float(np.angle(turn.sum())) / (2 * np.pi * lag / rate))
    if len(at) >= 3:  # a block of noise says nothing: the middle of three
        more = [float(np.median(more[max(0, i - 1) : i + 2])) for i in range(len(more))]
    if at:
        base = _to_zero(base, np.interp(np.arange(base.size), at, more), rate)
    n = max(4, round(width_s * rate))
    step = max(1, round(step_s * rate))
    amp = np.abs(_mean(base, n))[::step]
    return amp, rate / step, (a + n / 2) / rate


def _levels(amp: np.ndarray, rate: float) -> tuple[np.ndarray, np.ndarray]:
    """Key up and key down level of every moment (a satellite that turns fades)."""
    step = max(1, round(2.0 * rate))
    half = round(3.0 * rate)
    at = np.arange(0, amp.size, step)
    low = np.array([np.percentile(amp[max(0, k - half) : k + half], 25) for k in at])
    high = np.array([np.percentile(amp[max(0, k - half) : k + half], 85) for k in at])
    k = np.arange(amp.size)
    return np.interp(k, at, low), np.interp(k, at, high)


def _marks(amp: np.ndarray, rate: float, t0: float, shortest: float) -> list[tuple[float, float]]:
    low, high = _levels(amp, rate)
    level = (amp - low) / np.maximum(high - low, 1e-12)
    # Down above 0.55, up below 0.45: noise on an edge makes no extra dot.
    state = np.zeros(amp.size, np.int8)
    state[level > 0.55] = 1
    state[level < 0.45] = -1
    known = np.maximum.accumulate(np.where(state != 0, np.arange(state.size), 0))
    # Of noise alone the high level is 2.6 times the low one, of a weak beacon 3.4 times.
    down = (state[known] == 1) & (high > 3.0 * low)
    edge = np.flatnonzero(np.diff(np.concatenate(([0], down.astype(np.int8), [0]))))
    marks = [[t0 + a / rate, t0 + b / rate] for a, b in edge.reshape(-1, 2)]
    out: list[list[float]] = []
    for m in marks:
        if out and m[0] - out[-1][1] < shortest:
            out[-1][1] = m[1]
        else:
            out.append(m)
    out = [m for m in out if m[1] - m[0] >= shortest]
    if not out:
        return []
    # Noise around a short beacon makes marks too, much weaker ones.
    strong = [float(amp[int((a - t0) * rate) : int((b - t0) * rate) + 1].mean()) for a, b in out]
    least = 0.4 * float(np.percentile(strong, 90))
    return [(a, b) for (a, b), s in zip(out, strong, strict=True) if s >= least]


def _misfit(on: np.ndarray, off: np.ndarray, unit: float) -> float:
    """How far marks (1 or 3 dots) and gaps (1, 3 or 7 and more) are from their
    length, in dots, on average."""
    a, b = on / unit, off / unit
    bad = np.minimum(np.abs(a - 1), np.abs(a - 3))
    worse = np.minimum(np.minimum(np.abs(b - 1), np.abs(b - 3)), np.maximum(0, 7 - b))
    return float((np.minimum(bad, 1).sum() + np.minimum(worse, 1).sum()) / max(1, a.size + b.size))


def dot(marks: list[tuple[float, float]]) -> tuple[float, float]:
    """(length of a dot in seconds, misfit) that these marks fit best."""
    m = np.asarray(marks)
    on, off = m[:, 1] - m[:, 0], m[1:, 0] - m[:-1, 1]
    best = (0.0, 9.0)
    for wpm in np.geomspace(WPM[0], WPM[1], 60):
        unit = 1.2 / wpm
        wrong = _misfit(on, off, unit)
        dots = np.count_nonzero(on < 2 * unit)
        # A dot a third as long would fit a message of dashes alone.
        if dots < on.size / 10:
            wrong += 0.3
        if wrong < best[1]:
            best = (unit, wrong)
    return best


# One step of the search is a quarter of a dot. (class, steps, cost): a sender by
# hand or a filter makes an element a little longer or shorter.
_ON = [(".", n, abs(n - 4) * 0.4) for n in (3, 4, 5)]
_ON += [("-", n, abs(n - 12) * 0.25) for n in range(10, 15)]
_OFF = [("", n, abs(n - 4) * 0.4) for n in (3, 4, 5)]
_OFF += [("c", n, 0.7 + abs(n - 12) * 0.2) for n in range(9, 16)]
_OFF += [("w", n, 1.5 + abs(n - 28) * 0.05) for n in range(20, 37)]
_STEPS = 4
_LONG = 37


def _gain(power: np.ndarray, key: np.ndarray, noise: float) -> np.ndarray:
    """How much likelier key down is than key up, step by step (natural logarithm)."""
    x = 2 * np.sqrt(power * key) / noise
    large = x - 0.5 * np.log(2 * np.pi * np.maximum(x, 1))
    bessel = np.where(x < 30, np.log(np.i0(np.minimum(x, 30))), large)
    # Neighbouring values share half of their samples: each counts half.
    return 0.5 * np.clip(bessel - key / noise, -8, 8)


def _evidence(power: np.ndarray, key: np.ndarray, noise: float, part: list) -> float:
    """How well the signal supports each step of a row, on average."""
    gain = _gain(power, key, noise)
    total = sum(
        float(gain[k : k + n].sum()) * (1 if kind in (".", "-") else -1) for kind, k, n in part
    )
    return total / sum(n for _, _, n in part)


def _likely(power: np.ndarray, key: np.ndarray, noise: float) -> list[tuple[str, int, int]]:
    """The likeliest [(class, first step, steps)] of a row of strengths."""
    gain = _gain(power, key, noise)
    total = np.concatenate(([0.0], np.cumsum(gain))).tolist()
    n = power.size
    down = [-1e9] * (n + 1)  # best with a mark that ends here
    up = [-1e9] * (n + 1)  # ... with a gap that ends here
    rest = [0.0] * (n + 1)  # ... with silence of any length up to here
    from_down: list = [None] * (n + 1)
    from_up: list = [None] * (n + 1)
    from_rest: list = [None] * (n + 1)
    for t in range(1, n + 1):
        best, how = -1e9, None
        here = total[t]
        for kind, steps, cost in _ON:
            if steps > t:
                continue
            k = t - steps
            before = max(up[k], rest[k])
            value = before + here - total[k] - cost
            if value > best:
                best, how = value, (kind, k)
        down[t], from_down[t] = best, how
        best, how = -1e9, None
        for kind, steps, cost in _OFF:
            if steps > t:
                continue
            value = down[t - steps] - cost
            if value > best:
                best, how = value, (kind, t - steps)
        up[t], from_up[t] = best, how
        rest[t], from_rest[t] = rest[t - 1], None
        if t >= _LONG and down[t - _LONG] - 3.0 > rest[t]:
            rest[t], from_rest[t] = down[t - _LONG] - 3.0, t - _LONG
    out = []
    t, state = n, "rest" if rest[n] >= down[n] else "down"
    while t > 0:
        if state == "rest":
            if from_rest[t] is None:
                t -= 1
            else:
                out.append(("w", from_rest[t], t - from_rest[t]))
                t, state = from_rest[t], "down"
        elif state == "down":
            kind, k = from_down[t]
            out.append((kind, k, t - k))
            t, state = k, "up" if up[k] > rest[k] else "rest"
        else:
            kind, k = from_up[t]
            out.append((kind, k, t - k))
            t, state = k, "down"
    return out[::-1]


def _text(row: list[tuple[str, int, int]]) -> str:
    out, char = "", ""
    for kind, _, _ in [*row, ("w", 0, 0)]:
        if kind in (".", "-"):
            char += kind
        elif kind and char:
            out += morse.FROM_CODE.get(char, "*") + (" " if kind == "w" else "")
            char = ""
    return " ".join(out.split())


def decode(iq: np.ndarray, rate: float = RATE, letters: int = MIN_LETTERS) -> list[dict]:
    """Every message in a channel: [{time, seconds, offset_hz, db, wpm, text}].
    letters: shorter ones are left out. Who asks for less must know what to expect."""
    iq = np.asarray(iq, np.complex64)
    out = []
    for run in _track(carrier(iq, rate)):
        # First with a width for 25 words a minute, then with the one that fits.
        amp, fs, t0 = _strength(iq, rate, run, 0.03, 0.004)
        marks = _marks(amp, fs, t0, 0.4 * 1.2 / WPM[1])
        if len(marks) < 2 * letters:
            continue
        shortest, _ = dot(marks)
        best = None
        # Noise makes short marks: the dot may be two or three times as long.
        for unit in (shortest, 2 * shortest, 3 * shortest):
            if 1.2 / unit < 0.9 * WPM[0]:
                break
            step = unit / _STEPS
            amp, fs, t0 = _strength(iq, rate, run, 2 * step, step)
            power = (amp * amp).astype(np.float64)
            noise, key = _powers(power, fs)
            row = _likely(power, key, noise)
            sure = _evidence(power, key, noise, row) if row else 0.0
            if best is None or sure > best[0]:
                best = (sure, unit, power, fs, t0, noise, key, row)
        _, unit, power, fs, t0, noise, key, row = best
        for part in _parts(row):
            a, b = part[0][1], part[-1][1] + part[-1][2]
            text = _text(part)
            if not _message(text, letters) or _evidence(power, key, noise, part) < EVIDENCE:
                continue
            on = np.concatenate([power[k : k + n] for kind, k, n in part if kind in (".", "-")])
            db = 10 * np.log10(max(float(on.mean()) / noise - 1, 1e-3))
            start, end = t0 + a / fs, t0 + b / fs
            here = min(run, key=lambda p: abs(p[0] - (start + end) / 2))
            out.append(
                {
                    "time": round(start, 2),
                    "seconds": round(end - start, 2),
                    "offset_hz": round(here[1]),
                    "db": round(db, 1),
                    "wpm": round(1.2 / unit),
                    "text": text,
                }
            )
    out.sort(key=lambda m: m["time"])
    return out


def _message(text: str, least: int = MIN_LETTERS) -> bool:
    """Not what noise or a carrier that blinks makes: a few letters again and
    again, mostly of one or two elements."""
    letters = text.replace(" ", "")
    long = sum(len(morse.CODE.get(c, "")) > 2 for c in letters)
    return (
        len(letters) >= least
        and len(set(letters) - {"*"}) >= 4
        and long >= 0.4 * len(letters)
        and letters.count("*") <= MAX_UNKNOWN * len(letters)
    )


def _powers(power: np.ndarray, rate: float) -> tuple[float, np.ndarray]:
    """(noise, strength of key down at every moment): a satellite that turns fades."""
    half = max(8, round(HALF_FADE_S * rate))
    step = max(1, half // 2)
    at = np.arange(0, power.size, step)
    parts = [power[max(0, k - half) : k + half] for k in at]
    # Half of the time the key is up, so a quarter is below the middle of the noise.
    noise = float(np.median([np.percentile(p, 25) for p in parts])) / np.log(2) or 1e-20
    high = np.array([np.percentile(p, 85) for p in parts])
    return noise, np.interp(np.arange(power.size), at, np.maximum(high - noise, 2.0 * noise))


def _parts(row: list[tuple[str, int, int]]) -> list[list[tuple[str, int, int]]]:
    """Messages, apart by pauses."""
    out: list[list[tuple[str, int, int]]] = [[]]
    for r in row:
        if r[0] == "w" and r[2] >= _LONG:
            out.append([])
        elif r[0] in (".", "-") or out[-1]:
            out[-1].append(r)
    return [p for p in out if p]
