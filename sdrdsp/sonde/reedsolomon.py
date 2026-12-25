"""Reed-Solomon (255, 231) over GF(256): repairs up to twelve damaged bytes of a word.

Field polynomial 0x11D, roots alpha^0 to alpha^23. word[i] is the coefficient of
x^i: 24 check bytes first, then the 231 bytes of the message.
"""

from __future__ import annotations

import numpy as np

N, CHECKS = 255, 24
K = N - CHECKS
MAX_ERRORS = CHECKS // 2


def _tables() -> tuple[np.ndarray, np.ndarray]:
    exp, log = np.zeros(2 * N, np.int64), np.zeros(256, np.int64)
    x = 1
    for i in range(N):
        exp[i] = exp[i + N] = x
        log[x] = i
        x = x << 1 ^ (0x11D if x & 0x80 else 0)
    return exp, log


EXP, LOG = _tables()


def _mul(a: int, b: int) -> int:
    return int(EXP[LOG[a] + LOG[b]]) if a and b else 0


def _generator() -> list[int]:
    g = [1]
    for i in range(CHECKS):
        root = int(EXP[i])
        g = [
            (g[j - 1] if j else 0) ^ (_mul(g[j], root) if j < len(g) else 0)
            for j in range(len(g) + 1)
        ]
    return g


GENERATOR = _generator()


def encode(message) -> np.ndarray:
    """231 message bytes to a word of 255."""
    message = np.asarray(message, np.uint8)
    if len(message) != K:
        raise ValueError(f"a word holds {K} message bytes")
    rest = [0] * CHECKS + [int(b) for b in message]
    for i in range(N - 1, CHECKS - 1, -1):
        lead = rest[i]
        if lead:
            for j, g in enumerate(GENERATOR):
                rest[i - CHECKS + j] ^= _mul(g, lead)
    return np.concatenate([np.array(rest[:CHECKS], np.uint8), message])


def _evaluate(poly, logs: np.ndarray) -> np.ndarray:
    """The polynomial (lowest coefficient first) at alpha^logs."""
    out = np.zeros(len(logs), np.int64)
    for i, c in enumerate(poly):
        if c:
            out ^= EXP[(LOG[c] + i * logs) % N]
    return out


def syndromes(word) -> np.ndarray:
    return _evaluate(np.asarray(word).tolist(), np.arange(CHECKS))


def _locator(s: list[int]) -> tuple[list[int], int]:
    """Berlekamp-Massey: the shortest polynomial that explains the syndromes."""
    cur, prev = [1], [1]
    size, shift, last = 0, 1, 1
    for n in range(CHECKS):
        d = s[n]
        for i in range(1, size + 1):
            if i < len(cur):
                d ^= _mul(cur[i], s[n - i])
        if d == 0:
            shift += 1
            continue
        factor = _mul(d, int(EXP[N - LOG[last]]))
        new = cur + [0] * max(0, len(prev) + shift - len(cur))
        for i, c in enumerate(prev):
            new[i + shift] ^= _mul(factor, c)
        if 2 * size <= n:
            size, prev, last, shift = n + 1 - size, cur, d, 1
        else:
            shift += 1
        cur = new
    return cur[: size + 1], size


def correct(word) -> tuple[np.ndarray, int | None]:
    """The repaired word and how many bytes were wrong, or the word as it was and None."""
    word = np.asarray(word, np.uint8)
    s = syndromes(word).tolist()
    if not any(s):
        return word, 0
    locator, size = _locator(s)
    if size > MAX_ERRORS or len(locator) != size + 1:
        return word, None
    where = np.flatnonzero(_evaluate(locator, -np.arange(N) % N) == 0)
    if len(where) != size:
        return word, None
    omega = [0] * CHECKS
    for i, c in enumerate(locator):
        for j in range(CHECKS - i):
            omega[i + j] ^= _mul(c, s[j])
    inverse = -where % N
    top = _evaluate(omega, inverse)
    slope = _evaluate([c if i % 2 == 0 else 0 for i, c in enumerate(locator[1:])], inverse)
    fixed = word.copy()
    for at, a, b in zip(where, top, slope, strict=True):
        if b == 0:
            return word, None
        # The first root is alpha^0, which leaves one factor X in the magnitude.
        fixed[at] ^= _mul(int(at_power(at)), _mul(int(a), int(EXP[N - LOG[b]])))
    return (fixed, size) if not syndromes(fixed).any() else (word, None)


def at_power(at: int) -> int:
    return int(EXP[at % N])
