"""Morse keying for station identification (CW, or MCW tone on FM), and decoding."""

import itertools

import numpy as np

CODE = {
    "A": ".-",
    "B": "-...",
    "C": "-.-.",
    "D": "-..",
    "E": ".",
    "F": "..-.",
    "G": "--.",
    "H": "....",
    "I": "..",
    "J": ".---",
    "K": "-.-",
    "L": ".-..",
    "M": "--",
    "N": "-.",
    "O": "---",
    "P": ".--.",
    "Q": "--.-",
    "R": ".-.",
    "S": "...",
    "T": "-",
    "U": "..-",
    "V": "...-",
    "W": ".--",
    "X": "-..-",
    "Y": "-.--",
    "Z": "--..",
    "0": "-----",
    "1": ".----",
    "2": "..---",
    "3": "...--",
    "4": "....-",
    "5": ".....",
    "6": "-....",
    "7": "--...",
    "8": "---..",
    "9": "----.",
    "/": "-..-.",
    "?": "..--..",
    "=": "-...-",
    ".": ".-.-.-",
    ",": "--..--",
}


def units(text: str):
    """Text -> list of (on, length_in_dot_units)."""
    out = []
    words = text.upper().split()
    for wi, word in enumerate(words):
        for ci, ch in enumerate(word):
            if ch not in CODE:
                raise ValueError(f"no Morse code for {ch!r}")
            for si, sym in enumerate(CODE[ch]):
                out.append((True, 1 if sym == "." else 3))
                if si < len(CODE[ch]) - 1:
                    out.append((False, 1))
            if ci < len(word) - 1:
                out.append((False, 3))
        if wi < len(words) - 1:
            out.append((False, 7))
    return out


def envelope(text: str, wpm: float, rate: float, rise: float = 0.005) -> np.ndarray:
    """Keying envelope 0..1 with raised-cosine edges (no key clicks)."""
    dot = 1.2 / wpm  # PARIS standard
    # Each element ends where the running total of dot units puts it, rounded
    # once: rounding every element on its own let the timing drift (about
    # 0.1 ms over a short message at 13 wpm, where a dot is 4430.77 samples).
    marks = units(text)
    ends = np.round(np.cumsum([n for _, n in marks]) * dot * rate).astype(int)
    env = np.zeros(ends[-1] if marks else 0)
    start = 0
    for (on, _), end in zip(marks, ends, strict=True):
        if on:
            env[start:end] = 1.0
        start = end
    ramp_n = max(1, int(rise * rate))
    ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, ramp_n))
    # Smooth each edge by convolving with a normalised ramp derivative.
    kernel = np.diff(np.concatenate(([0.0], ramp, [1.0])))
    kernel /= kernel.sum()
    return np.clip(np.convolve(env, kernel, mode="same"), 0.0, 1.0)


def duration(text: str, wpm: float) -> float:
    return sum(n for _, n in units(text)) * 1.2 / wpm


# ------------------------------------------------------------------ decoding

FROM_CODE = {v: k for k, v in CODE.items()}


def timing_unit(marks) -> float:
    """Dot length from key-down (start, end) times: the shortest marks and gaps.

    Inside a character, marks are 1 or 3 units and gaps 1 unit, so the values
    under twice the shortest one are all single units; their mean is the dot.
    """
    if not marks:
        return 0.0
    values = [e - s for s, e in marks]
    values += [b[0] - a[1] for a, b in itertools.pairwise(marks)]
    values = [v for v in values if v > 0]
    if not values:
        return 0.0
    shortest = min(values)
    singles = [v for v in values if v < 2 * shortest]
    return sum(singles) / len(singles)


def decode_marks(marks):
    """Key-down (start, end) times in seconds -> (text, words per minute).

    Marks shorter than 2 units are dots, longer ones dashes; gaps under 2
    units join elements, under 5 units end a character, longer ones a word.
    Unknown element groups come out as '*'.
    """
    unit = timing_unit(marks)
    if not unit:
        return "", 0.0
    words, word, char = [], [], ""
    for i, (start, end) in enumerate(marks):
        if i:
            gap = start - marks[i - 1][1]
            if gap >= 2 * unit:
                word.append(FROM_CODE.get(char, "*"))
                char = ""
                if gap >= 5 * unit:
                    words.append("".join(word))
                    word = []
        char += "." if end - start < 2 * unit else "-"
    word.append(FROM_CODE.get(char, "*"))
    words.append("".join(word))
    return " ".join(words), 1.2 / unit
