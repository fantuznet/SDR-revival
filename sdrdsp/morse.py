"""Morse keying for station identification (CW, or MCW tone on FM)."""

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
    parts = [np.full(round(n * dot * rate), 1.0 if on else 0.0) for on, n in units(text)]
    env = np.concatenate(parts) if parts else np.zeros(0)
    ramp_n = max(1, int(rise * rate))
    ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, ramp_n))
    # Smooth each edge by convolving with a normalised ramp derivative.
    kernel = np.diff(np.concatenate(([0.0], ramp, [1.0])))
    kernel /= kernel.sum()
    return np.clip(np.convolve(env, kernel, mode="same"), 0.0, 1.0)


def duration(text: str, wpm: float) -> float:
    return sum(n for _, n in units(text)) * 1.2 / wpm
