"""RDS: the name and code an FM station sends beside its sound.

The Radio Data System (IEC 62106) puts 1187.5 bit/s on a 57 kHz subcarrier of
the demodulated FM signal. Four blocks of 26 bits make a group, each with 16
bits of data and a check word that also says which block it is. The first block
always is the programme's code (PI): the country in its first digit and a number
the regulator gives out. In North America the call sign gives the code.

`station(mpx, rate)` reads one demodulated FM signal, `read(bits)` the bits, and
`encode()` and `synth()` make test signals. Tables follow the standard.
"""

from __future__ import annotations

import math
import re
from collections import Counter

import numpy as np

from . import fastfft

BIT_RATE = 1187.5
SUBCARRIER, PILOT = 57_000, 19_000
BASE_RATE = 38_000  # what the subcarrier is brought to: 32 samples per bit
MAX_CLOCK = 150e-6  # largest error of the radio's sample clock

GENERATOR = 0x5B9
OFFSETS = {"A": 0x0FC, "B": 0x198, "C": 0x168, "C'": 0x350, "D": 0x1B4}
PLACE = {"A": 0, "B": 26, "C": 52, "C'": 52, "D": 78}
GROUP = 104
MIN_BLOCKS = 6  # good blocks on one alignment; noise makes that once in 100,000 recordings

TYPES = (
    "", "News", "Current affairs", "Information", "Sport", "Education", "Drama", "Culture",
    "Science", "Varied", "Pop music", "Rock music", "Easy listening", "Light classical",
    "Serious classical", "Other music", "Weather", "Finance", "Children's programmes",
    "Social affairs", "Religion", "Phone-in", "Travel", "Leisure", "Jazz music", "Country music",
    "National music", "Oldies music", "Folk music", "Documentary", "Alarm test", "Alarm",
)  # fmt: skip

# The same numbers mean other things in North America (NRSC-4).
AMERICAN_TYPES = (
    "", "News", "Information", "Sports", "Talk", "Rock", "Classic rock", "Adult hits", "Soft rock",
    "Top 40", "Country", "Oldies", "Soft", "Nostalgia", "Jazz", "Classical", "Rhythm and blues",
    "Soft rhythm and blues", "Foreign language", "Religious music", "Religious talk",
    "Personality", "Public", "College", "Spanish talk", "Spanish music", "Hip hop", "", "",
    "Weather", "Emergency test", "Emergency",
)  # fmt: skip

# Characters from 0x80 on: the standard's own Latin set, not ISO 8859-1.
HIGH = (
    "áàéèíìóòúùÑÇŞß¡Ĳ" "âäêëîïôöûüñçşǧıĳ" "ªα©‰Ǧěňőπ€£$←↑→↓" "º¹²³±İńűµ¿÷°¼½¾§"
    "ÁÀÉÈÍÌÓÒÚÙŘČŠŽÐĿ" "ÂÄÊËÎÏÔÖÛÜřčšžđŀ" "ÃÅÆŒŷÝÕØÞŊŔĆŚŹŦð" "ãåæœŵýõøþŋŕćśźŧ "
)  # fmt: skip

# Extended country code: the countries of code digits 1 to F. As in ETSI TS 101 756, whose
# tables of countries are those of RDS. A0 is the Americans' own, see american_country().
COUNTRIES = {
    0xE0: "DE DZ AD IL IT BE RU PS AL AT HU MT DE ES EG",
    0xE1: "GR CY SM CH JO FI LU BG DK GI IQ GB LY RO FR",
    0xE2: "MA CZ PL VA SK SY TN -- LI IS MC LT RS ES NO",
    0xE3: "ME IE TR MK -- -- -- NL LV LB AZ HR KZ SE BY",
    0xE4: "MD EE KG -- -- UA XK PT SI AM -- GE -- -- BA",
    0xA0: "US US US US US US US US US US US -- US US --",
    0xA1: "-- -- -- -- -- -- -- -- -- -- CA CA CA CA GL",
    0xA2: "AI AG EC FK BB BZ KY CR CU AR BR BM CW GP BS",
    0xA3: "BO CO JM MQ GF PY NI -- PA DM DO CL GD TC GY",
    0xA4: "GT HN AW -- MS TT PE SR UY KN LC SV HT VE VG",
    0xA5: "-- -- -- -- -- -- -- -- -- -- MX VC MX MX MX",
    0xA6: "-- -- BR -- -- -- -- -- -- -- -- BR BR -- PM",
    0xD0: "CM CF DJ MG ML AO GQ GA GN ZA BF CG TG BJ MW",
    0xD1: "NA LR GH MR ST CV SN GM BI AC BW KM TZ ET NG",
    0xD2: "SL ZW MZ UG SZ KE SO NE TD GW CD CI TZ ZM ER",
    0xD3: "-- -- EH -- RW LS -- SC -- MU -- SD -- -- --",
    0xF0: "AU AU AU AU AU AU AU AU SA AF MM CN KP BH MY",
    0xF1: "KI BT BD PK FJ OM NR IR NZ SB BN LK TW KR HK",
    0xF2: "KW QA KH WS IN MO VN PH JP SG MV ID AE NP VU",
    0xF3: "LA TH TO -- -- -- -- -- PG -- YE -- -- FM MN",
}
EUROPE = 0xE  # the first digit of the extended codes of Europe and around


def _remainder(value: int) -> int:
    for i in range(25, 9, -1):
        if value >> i & 1:
            value ^= GENERATOR << (i - 10)
    return value


# The remainder of a word is the XOR of the remainders of its bytes.
_TABLES = [np.array([_remainder(b << s & 0x3FFFFFF) for b in range(256)]) for s in (0, 8, 16)]
_TOP = np.array([_remainder(b << 24) for b in range(4)])


def _remainders(words: np.ndarray) -> np.ndarray:
    out = _TOP[words >> 24]
    for i, table in enumerate(_TABLES):
        out = out ^ table[words >> 8 * i & 0xFF]
    return out


# One wrong bit, or two in a row: longer bursts could turn one code into another.
_BURSTS = {_remainder(e << s): e << s for e in (1, 3) for s in range(26 if e == 1 else 25)}


def block(data: int, offset: str) -> int:
    """The 26 bits of one block."""
    return data << 10 | (_remainder(data << 10) ^ OFFSETS[offset])


def encode(groups) -> np.ndarray:
    """Bits of groups of four 16-bit values."""
    words = []
    for a, b, c, d in groups:
        words += [block(a, "A"), block(b, "B"), block(c, "C'" if b & 0x800 else "C"), block(d, "D")]
    shifts = np.arange(25, -1, -1)
    return (np.array(words, np.int64)[:, None] >> shifts & 1).astype(np.uint8).ravel()


def _text(codes: str) -> str:
    out = "".join(HIGH[ord(c) - 128] if ord(c) > 127 else c for c in codes)
    return " ".join("".join(c if c.isprintable() else " " for c in out).split())


def _align(remainders: np.ndarray) -> tuple[int, int]:
    """The start of a group (0 to 103), and how many good blocks agree."""
    score = np.zeros(GROUP, int)
    for name, offset in OFFSETS.items():
        at = np.flatnonzero(remainders == offset)
        score += np.bincount((at - PLACE[name]) % GROUP, minlength=GROUP)
    best = int(np.argmax(score))
    return best, int(score[best])


def _name(groups: list[dict]) -> str | None:
    """The station name: eight characters in four parts.

    Some stations change it every few seconds to send a text. Only parts that
    followed each other count as one name, and the most frequent one wins.
    """
    whole: Counter = Counter()
    parts: Counter = Counter()
    run: list[str] = []
    for g in groups:
        if g["B"] is None or g["B"] >> 12 != 0:
            continue
        at = g["B"] & 3
        if g["D"] is None:
            run = []
            continue
        pair = chr(g["D"] >> 8) + chr(g["D"] & 0xFF)
        parts[at, pair] += 1
        run = [*run, pair] if at == len(run) else [pair] if at == 0 else []
        if len(run) == 4:
            whole["".join(run)] += 1
            run = []
    if whole:
        return _text(whole.most_common(1)[0][0]) or None
    best = [
        max(((n, p) for (at, p), n in parts.items() if at == i), default=None) for i in range(4)
    ]
    if None in best or min(n for n, _ in best) < 2:
        return None
    return _text("".join(p for _, p in best)) or None


def read(bits: np.ndarray) -> dict | None:
    """What a run of bits says, or None when no station's code is certain."""
    if len(bits) < 2 * GROUP:
        return None
    weights = 1 << np.arange(26)  # convolve turns them round: the first bit is the highest
    words = np.convolve(np.asarray(bits, np.int64), weights, mode="valid")
    remainders = _remainders(words)
    start, good = _align(remainders)
    if good < MIN_BLOCKS:
        return None
    groups, codes, total = [], Counter(), 0
    for at in range(start - GROUP, len(words), GROUP):
        group = {}
        for name in ("A", "B", "C", "D"):
            i = at + PLACE[name]
            group[name] = None
            if not 0 <= i < len(words):
                continue
            total += 1
            word, rest = int(words[i]), int(remainders[i])
            second = name == "C" and group["B"] is not None and group["B"] & 0x800
            offset = OFFSETS["C'" if second else name]
            if rest == offset:
                if name == "A" or second:
                    codes[word >> 10] += 1
            elif name == "A" or rest ^ offset not in _BURSTS:
                continue  # a code is never repaired
            else:
                word ^= _BURSTS[rest ^ offset]
            group[name] = word >> 10
        groups.append(group)
    if not codes:
        return None
    code, votes = codes.most_common(1)[0]
    if code == 0 or votes < 2 or 2 * votes <= codes.total():
        return None
    second_blocks = [g["B"] for g in groups if g["B"] is not None]
    kinds = Counter(b >> 5 & 31 for b in second_blocks)
    ecc = Counter(
        g["C"] & 0xFF
        for g in groups
        if g["B"] is not None and g["B"] >> 11 == 2 and g["C"] is not None and g["C"] >> 12 & 7 == 0
    )
    return {
        "pi": f"{code:04X}",
        "name": _name(groups),
        "type": TYPES[kinds.most_common(1)[0][0]] if kinds else "",
        "ecc": ecc.most_common(1)[0][0] if ecc else None,
        "blocks_good": round(good / max(1, total), 3),
    }


def candidates(pi: str) -> list[tuple[int, str]]:
    """Every (extended code, country) that a code without its extended code can stand for."""
    digit = int(pi[0], 16)
    if digit == 0:
        return []
    found = [(ecc, row.split()[digit - 1]) for ecc, row in COUNTRIES.items()]
    return [(ecc, c) for ecc, c in found if c != "--"]


def country(pi: str, ecc: int | None) -> list[str]:
    """Countries a code can come from: one with the extended code, else several of Europe."""
    known = ecc in COUNTRIES
    rows = [c for e, c in candidates(pi) if (e == ecc if known else e >> 4 == EUROPE)]
    return list(dict.fromkeys(rows))


# -- North America ------------------------------------------------------------

# Codes of calls with three letters, from the table in NRSC-4, annex D.
THREE_LETTERS = {
    "KBW": 0x99A5, "KCY": 0x99A6, "KDB": 0x9990, "KDF": 0x99A7, "KEX": 0x9950, "KFH": 0x9951,
    "KFI": 0x9952, "KGA": 0x9953, "KGB": 0x9991, "KGO": 0x9954, "KGU": 0x9955, "KGW": 0x9956,
    "KGY": 0x9957, "KHQ": 0x99AA, "KID": 0x9958, "KIT": 0x9959, "KJR": 0x995A, "KLO": 0x995B,
    "KLZ": 0x995C, "KMA": 0x995D, "KMJ": 0x995E, "KNX": 0x995F, "KOA": 0x9960, "KOB": 0x99AB,
    "KOY": 0x9992, "KPQ": 0x9993, "KQV": 0x9964, "KSD": 0x9994, "KSL": 0x9965, "KUJ": 0x9966,
    "KUT": 0x9995, "KVI": 0x9967, "KWG": 0x9968, "KXL": 0x9996, "KXO": 0x9997, "KYW": 0x996B,
    "WBT": 0x9999, "WBZ": 0x996D, "WDZ": 0x996E, "WEW": 0x996F, "WGH": 0x999A, "WGL": 0x9971,
    "WGN": 0x9972, "WGR": 0x9973, "WGY": 0x999B, "WHA": 0x9975, "WHB": 0x9976, "WHK": 0x9977,
    "WHO": 0x9978, "WHP": 0x999C, "WIL": 0x999D, "WIP": 0x997A, "WIS": 0x99B3, "WJR": 0x997B,
    "WJW": 0x99B4, "WJZ": 0x99B5, "WKY": 0x997C, "WLS": 0x997D, "WLW": 0x997E, "WMC": 0x999E,
    "WMT": 0x999F, "WOC": 0x9981, "WOI": 0x99A0, "WOL": 0x9983, "WOR": 0x9984, "WOW": 0x99A1,
    "WRC": 0x99B9, "WRR": 0x99A2, "WSB": 0x99A3, "WSM": 0x99A4, "WWJ": 0x9988, "WWL": 0x9989,
}  # fmt: skip
CANADIAN_CALLS = ("CF", "CH", "CI", "CJ", "CK")
# The two stations with a call of Newfoundland, licensed before it joined Canada.
NEWFOUNDLAND = {"VOAR": 0xCEC4, "VOCM": 0xCEC5}


def american_country(pi: str) -> list[str]:
    """In North America the first digit alone tells the country. Networks in Canada and
    Mexico can use an American one."""
    # B_02 to B_09 are the networks of the CBC. AC__ and AFC_ are Canadian codes with a
    # zero that was moved (see call_code).
    cbc = pi[0] == "B" and "02" <= pi[2:] <= "09"
    if cbc or pi.startswith(("AC", "AFC")):
        return ["CA"]
    return {"0": [], "C": ["CA"], "F": ["MX"]}.get(pi[0], ["US"])


def _canadian_code(letters: str) -> str | None:
    """CFA is C101, CFAA C102, ... CFZZ C3C0, CHA C3C1 and so on to CKZZ, CEC3.
    No code ends in 00."""
    if letters in NEWFOUNDLAND:
        return f"{NEWFOUNDLAND[letters]:04X}"
    if letters[:2] not in CANADIAN_CALLS or not re.fullmatch("[A-Z]{1,2}", letters[2:]):
        return None
    first, second = ord(letters[2]) - 65, ord(letters[3]) - 64 if len(letters) == 4 else 0
    page, line = divmod((26 * CANADIAN_CALLS.index(letters[:2]) + first) * 27 + second, 255)
    return f"C{page + 1:X}{line + 1:02X}"


def call_code(call: str) -> str | None:
    """The code of an American (NRSC-4, annex D) or Canadian station, worked out from its
    call sign. Some stations send another one.

    None where the call does not tell it: relays with a number, and the CBC's own calls
    (CB..), which send the code of their network.
    """
    letters = call.upper().partition("-")[0]
    if letters in THREE_LETTERS:
        return f"{THREE_LETTERS[letters]:04X}"
    if not re.fullmatch("[KW][A-Z]{3}", letters):
        return _canadian_code(letters)
    a, b, c = (ord(x) - 65 for x in letters[1:])
    code = f"{(4096 if letters[0] == 'K' else 21672) + 676 * a + 26 * b + c:04X}"
    if code[1] == "0":  # receivers take this for "no other frequencies"
        code = "A" + code[0] + code[2:]
    return "AF" + code[:2] if code.endswith("00") else code


# -- the signal -------------------------------------------------------------


def _shape(hz: np.ndarray) -> np.ndarray:
    """The standard's cosine filter, in the transmitter and again in the receiver."""
    x = np.abs(hz) / (2 * BIT_RATE)
    return np.where(x < 1, np.cos(np.pi / 2 * np.minimum(x, 1)), 0)


def fast_length(n: int) -> int:
    """The largest product of 2, 3 and 5 up to n: other lengths transform much slower."""
    best = 1
    five = 1
    while five <= n:
        three = five
        while three <= n:
            best = max(best, three << (n // three).bit_length() - 1)
            three *= 3
        five *= 5
    return best


def _subcarrier(spectrum: np.ndarray, bin_hz: float) -> tuple[np.ndarray, float, float]:
    """The 57 kHz subcarrier around 0 Hz: samples, their rate, and where 57 kHz ended up."""
    centre = round(SUBCARRIER / bin_hz)
    size = 2 * fast_length(round(BASE_RATE / bin_hz / 2))
    offset = np.fft.ifftshift(np.arange(size) - size // 2)
    keep = np.where(np.abs(offset * bin_hz) < 2 * BIT_RATE, offset, 0)
    y = np.fft.ifft(spectrum[centre + keep] * _shape(offset * bin_hz))
    return y, size * bin_hz, SUBCARRIER - centre * bin_hz


def bits(mpx: np.ndarray, rate: float) -> tuple[np.ndarray, bool]:
    """The RDS bits of a demodulated FM signal, and whether it has a stereo pilot.

    The subcarrier is exactly 48 times the bit rate, so one measurement of its
    frequency gives the bit clock too, and no loop has to lock.
    """
    n = fast_length(max(1, len(mpx)))
    if rate < 2 * (SUBCARRIER + 2 * BIT_RATE) or n < rate / 2:
        return np.zeros(0, np.uint8), False
    spectrum = fastfft.rfft(mpx[:n])
    bin_hz = rate / n
    around = np.abs(spectrum[round((PILOT - 200) / bin_hz) : round((PILOT + 200) / bin_hz)])
    middle = len(around) // 2
    near = max(3, round(PILOT * MAX_CLOCK / bin_hz) + 2)
    peak = around[middle - near : middle + near + 1].max()
    stereo = bool(peak > 12 * np.median(around))

    y, base, zero = _subcarrier(spectrum, bin_hz)
    # Squaring takes the data off and leaves twice the carrier.
    square = y * y
    size = 4 << math.ceil(math.log2(len(square)))
    line = np.abs(np.fft.fft(square, size))
    hz = np.fft.fftfreq(size, 1 / base)
    line[np.abs(hz - 2 * zero) > 2 * SUBCARRIER * MAX_CLOCK] = 0
    carrier = hz[int(np.argmax(line))] / 2
    clock = 1 + (carrier - zero) / SUBCARRIER
    t = np.arange(len(y))
    square = square * np.exp(-4j * np.pi * carrier / base * t)
    # What phase is left changes slowly: a moving average of a tenth of a second.
    width = round(base / 10)
    total = np.cumsum(np.concatenate([np.zeros(width // 2 + 1), square, np.zeros(width // 2)]))
    slow = total[width // 2 * 2 :] - total[: len(total) - width // 2 * 2]
    phase = np.unwrap(np.angle(slow[: len(y)])) / 2
    wave = np.real(y * np.exp(-1j * (2 * np.pi * carrier / base * t + phase)))

    bit = base / BIT_RATE / clock
    count = int(len(wave) / bit) - 2
    best, value = -1.0, np.zeros(0)
    for shift in np.arange(32) / 32:
        at = (np.arange(count) + shift) * bit
        half = np.interp(at, t, wave) - np.interp(at + bit / 2, t, wave)
        if (power := float(half @ half)) > best:
            best, value = power, half
    signs = value > 0
    return (signs[1:] ^ signs[:-1]).astype(np.uint8), stereo


def station(mpx: np.ndarray, rate: float) -> dict:
    """Everything one FM station says about itself."""
    data, stereo = bits(mpx, rate)
    none = {"pi": None, "name": None, "type": "", "ecc": None, "blocks_good": 0.0}
    return {"stereo": stereo, **(read(data) or none)}


def synth(
    data: np.ndarray | None,
    rate: float,
    seconds: float | None = None,
    stereo: bool = True,
    ppm: float = 0.0,
    level: float = 3000.0,
    seed: int = 1,
) -> np.ndarray:
    """A made-up station's demodulated signal in Hz: sound, pilot and RDS bits."""
    r = np.random.default_rng(seed)
    length = (len(data) + 2) / BIT_RATE if data is not None else 0.0
    n = round((seconds or length) * rate)
    t = np.arange(n) / rate * (1 + ppm * 1e-6)
    # Sound as noise that falls off towards 15 kHz.
    hz = np.fft.rfftfreq(n, 1 / rate)
    sound = np.fft.irfft(np.fft.rfft(r.normal(size=n)) * (hz < 15_000) / (1 + hz / 2000), n)
    out = sound * (15_000 / sound.std())
    if stereo:
        out += 6750 * np.sin(2 * np.pi * PILOT * t)
    if data is not None:
        level_now, size = np.cumsum(data) % 2 * 2.0 - 1, 64
        pulses = np.zeros((len(data) + 2) * size)
        pulses[: len(data) * size : size] = level_now
        pulses[size // 2 : len(data) * size + size // 2 : size] = -level_now
        f = np.fft.fftfreq(len(pulses), 1 / (BIT_RATE * size))
        wave = np.real(np.fft.ifft(np.fft.fft(pulses) * _shape(f)))
        wave *= level / np.abs(wave).max()
        out += np.interp(t * BIT_RATE * size, np.arange(len(wave)), wave) * np.sin(
            2 * np.pi * SUBCARRIER * t
        )
    return out
