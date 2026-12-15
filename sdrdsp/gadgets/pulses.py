"""ProtoView-style pulse analyzer: what is this burst?

Input: signed durations in µs (a .sub, or a recording sliced by
captures.iq_to_pulses). Output, per distinct frame:

- the duration classes (marks and spaces separately, 30 % tolerance) and the
  shortest one, TE, from which the symbol rate follows;
- the line code that explains the frame best: PWM (mark length carries the
  bit, the period stays the same), pulse distance (fixed mark, the space
  carries the bit), Manchester (every duration is 1 or 2 TE) or NRZ;
- the bits (hex) and how often the frame repeats;
- the families it looks like, from a small table of well known chips and
  sensors. A family is a hint, not a decode: use rtl_433 for the real one.

Rolling-code remotes (KeeLoq-style, 66 bits PWM) are named as such and
nothing more is done with them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

TOLERANCE = 0.30


@dataclass
class Frame:
    durations: list[int]
    start_us: int
    repeats: int = 1
    te: float = 0.0
    marks: list[float] = field(default_factory=list)
    spaces: list[float] = field(default_factory=list)
    encoding: str = "unknown"
    bits: str = ""
    families: list[str] = field(default_factory=list)

    @property
    def length_us(self) -> int:
        return sum(abs(d) for d in self.durations)

    def as_dict(self) -> dict:
        return {
            "start_us": self.start_us,
            "length_us": self.length_us,
            "pulses": len(self.durations),
            "repeats": self.repeats,
            "te_us": round(self.te, 1),
            "symbol_rate": round(1e6 / self.te) if self.te else 0,
            "mark_classes_us": [round(m) for m in self.marks],
            "space_classes_us": [round(s) for s in self.spaces],
            "encoding": self.encoding,
            "bits": len(self.bits),
            "hex": bits_to_hex(self.bits),
            "families": self.families,
        }


def classes(values, tol: float = TOLERANCE) -> list[float]:
    """Cluster durations: sorted, a new class starts when a value is more than
    tol above the running mean. Returns the class means, shortest first."""
    out: list[list[float]] = []
    for v in sorted(values):
        if out and v <= (sum(out[-1]) / len(out[-1])) * (1 + tol):
            out[-1].append(v)
        else:
            out.append([v])
    return [sum(c) / len(c) for c in out]


def nearest(v: float, cls: list[float]) -> int:
    return min(range(len(cls)), key=lambda i: abs(cls[i] - v))


def bits_to_hex(bits: str) -> str:
    if not bits:
        return ""
    pad = (-len(bits)) % 4
    b = bits + "0" * pad
    return "".join(f"{int(b[i : i + 4], 2):X}" for i in range(0, len(b), 4))


def split_frames(durations, gap_us: float | None = None) -> list[Frame]:
    """Cut at long spaces. Default gap: 5x the typical (median) duration, at least 2 ms."""
    d = list(durations)
    if not d:
        return []
    if gap_us is None:
        mags = sorted(abs(x) for x in d)
        gap_us = max(2000.0, 5 * mags[len(mags) // 2])
    frames: list[Frame] = []
    cur: list[int] = []
    t = start = 0
    for x in d:
        if x < 0 and -x >= gap_us:
            if cur:
                frames.append(Frame(cur, start))
            cur = []
            t += -x
            start = t
            continue
        cur.append(x)
        t += abs(x)
    if cur:
        frames.append(Frame(cur, start))
    return [f for f in frames if len(f.durations) >= 4]


def _pwm(fr: Frame) -> str | None:
    """Two mark classes, the period (mark + space) roughly constant: long mark = 1."""
    d = fr.durations
    marks = [x for x in d if x > 0]
    mc = classes(marks)
    sc = classes([-x for x in d if x < 0])
    if len(mc) == 1 and len(sc) == 1 and 2 <= max(mc[0], sc[0]) / min(mc[0], sc[0]) <= 4:
        # Every bit the same (code 000... or 111...): short mark = 0, long mark = 1.
        bit = "1" if mc[0] > sc[0] else "0"
        return bit * (len(d) // 2)
    if len(mc) != 2 or mc[1] < 1.6 * mc[0]:
        return None
    period = mc[0] + mc[1]
    bits = []
    for i in range(0, len(d) - 1, 2):
        m, s = d[i], -d[i + 1]
        if abs((m + s) - period) > period * 0.35:
            continue
        bits.append("1" if nearest(m, mc) == 1 else "0")
    if len(d) % 2 == 1:  # a lone last mark (stop pulse) carries no bit
        pass
    return "".join(bits) if len(bits) >= 0.8 * (len(d) // 2) else None


def _distance(fr: Frame) -> str | None:
    """One mark class, two (or three: sync) space classes: long space = 1."""
    d = fr.durations
    mc = classes([x for x in d if x > 0])
    sc = classes([-x for x in d if x < 0])
    if len(mc) != 1 or len(sc) < 2 or sc[1] < 1.6 * sc[0]:
        return None
    bits = []
    for x in d:
        if x < 0:
            k = nearest(-x, sc)
            if k <= 1:
                bits.append(str(k))
    return "".join(bits)


def _manchester(fr: Frame, te: float) -> str | None:
    """Every duration 1 or 2 TE: expand to half bits, pair them, 10 -> 1, 01 -> 0."""
    half = []
    for x in fr.durations:
        n = round(abs(x) / te)
        if n not in (1, 2) or abs(abs(x) - n * te) > te * TOLERANCE:
            return None
        half += [1 if x > 0 else 0] * n
    for shift in (0, 1):
        h = half[shift:]
        pairs = [(h[i], h[i + 1]) for i in range(0, len(h) - 1, 2)]
        bad = sum(1 for a, b in pairs if a == b)
        if pairs and bad <= 1:
            return "".join("1" if a > b else "0" for a, b in pairs if a != b)
    return None


def _nrz(fr: Frame, te: float) -> str:
    out = []
    for x in fr.durations:
        n = max(1, round(abs(x) / te))
        out.append(("1" if x > 0 else "0") * n)
    return "".join(out)


# (name, test) - te in µs, f the frame. Order: most specific first.
FAMILIES = [
    (
        "EV1527-style learning-code remote (20-bit ID + 4 buttons)",
        lambda f: f.encoding == "pwm" and len(f.bits) in (24, 25) and 180 <= f.te <= 600,
    ),
    (
        "PT2262/SC5262-style fixed-code remote (12 tri-state digits)",
        lambda f: (
            f.encoding == "pwm"
            and len(f.bits) in (24, 25)
            and 180 <= f.te <= 600
            and _tristate_ok(f.bits[:24])
        ),
    ),
    (
        "KeeLoq-style rolling-code remote (66 bits; identified only)",
        lambda f: f.encoding == "pwm" and 64 <= len(f.bits) <= 67 and 250 <= f.te <= 500,
    ),
    (
        "Nexus/Rubicson-style weather sensor (36-bit pulse distance)",
        lambda f: f.encoding == "distance" and 32 <= len(f.bits) <= 40 and 350 <= f.te <= 700,
    ),
    (
        "Oregon Scientific v2.1/v3-style sensor (Manchester, ~1 kbit/s)",
        lambda f: f.encoding == "manchester" and 400 <= f.te <= 1100 and len(f.bits) >= 32,
    ),
    (
        "TPMS-style tyre sensor (Manchester, 10-20 kbit/s, short burst)",
        lambda f: f.encoding == "manchester" and 35 <= f.te <= 110 and 48 <= len(f.bits) <= 128,
    ),
    (
        "Doorbell or simple button (short PWM code, many repeats)",
        lambda f: f.encoding == "pwm" and 12 <= len(f.bits) <= 32 and f.repeats >= 8,
    ),
]


def _tristate_ok(bits: str) -> bool:
    """PT2262 digits are pairs 00, 11 or 01 (float); 10 never occurs."""
    return len(bits) == 24 and all(bits[i : i + 2] != "10" for i in range(0, 24, 2))


def analyse_frame(fr: Frame) -> Frame:
    d = fr.durations
    marks = [x for x in d if x > 0]
    spaces = [-x for x in d if x < 0]
    fr.marks = classes(marks)
    fr.spaces = classes(spaces)
    fr.te = min(fr.marks[0] if fr.marks else 1e9, fr.spaces[0] if fr.spaces else 1e9)
    for name, fn in (
        ("manchester", lambda: _manchester(fr, fr.te)),
        ("pwm", lambda: _pwm(fr)),
        ("distance", lambda: _distance(fr)),
    ):
        bits = fn()
        if bits:
            fr.encoding, fr.bits = name, bits
            break
    else:
        fr.encoding, fr.bits = "nrz", _nrz(fr, fr.te)
    return fr


def analyse(durations, gap_us: float | None = None) -> dict:
    """Everything the analyzer knows about a pulse list, ready for JSON."""
    frames = [analyse_frame(f) for f in split_frames(durations, gap_us)]
    groups: list[Frame] = []
    for f in frames:
        same = next((g for g in groups if g.bits == f.bits and g.encoding == f.encoding), None)
        if same:
            same.repeats += 1
        else:
            groups.append(f)
    for g in groups:
        g.families = [name for name, test in FAMILIES if test(g)]
    total = sum(abs(x) for x in durations)
    return {
        "pulses": len(durations),
        "length_ms": round(total / 1000, 2),
        "frames": len(frames),
        "distinct": [g.as_dict() for g in groups],
    }


def summary(result: dict) -> str:
    """One line: the best frame's encoding, bits and family."""
    if not result["distinct"]:
        return "no frames"
    best = max(result["distinct"], key=lambda g: (g["repeats"], g["bits"]))
    fam = best["families"][0] if best["families"] else "unknown family"
    return (
        f"{best['encoding']} {best['bits']} bits TE {best['te_us']:g} µs x{best['repeats']}: "
        f"{best['hex']} ({fam})"
    )


def diagram(durations, us_per_char: float | None = None, width: int = 96) -> list[str]:
    """Pulse picture for a terminal: '█' carrier, '_' silence, long gaps shortened."""
    d = list(durations)
    if not d:
        return []
    if us_per_char is None:
        us_per_char = max(1.0, min(abs(x) for x in d))
    chars = []
    for x in d:
        n = max(1, round(abs(x) / us_per_char))
        if x < 0 and n > 12:
            chars.append("_" * 4 + "/" + "_" * 4)
            continue
        chars.append(("█" if x > 0 else "_") * n)
    line = "".join(chars)
    return [line[i : i + width] for i in range(0, len(line), width)]
