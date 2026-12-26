"""Follow one DMR channel without a gap and keep the speech of its clear calls.

The channel comes in as IQ at 48 kS/s, in pieces of any length. `Channel.push`
reads its bursts in windows that overlap, so that every burst is read once,
and `_Slot` puts the bursts of a time slot together into calls:

* A call starts with its first speech burst. Its link control says whether it is
  encrypted: in the header, in the terminator, and spread over the bursts of every
  360 ms in between.
* Speech waits until a link control behind it says "clear". What no link control
  has confirmed after WAIT_BURSTS is thrown away, and the call ends there.
* A link control or a privacy header that says "encrypted" throws the whole
  call away, also what was confirmed before.

What is kept of a burst is its 216 speech bits: three frames of 20 ms, in the
code that only a voice codec turns into sound (sound.py). Who is calling whom is
stepped over by the same parsers as in the network monitor (sdrdsp.dmr.link).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from ..dmr import coding, link
from ..dmr.decoder import (
    EMBEDDED,
    INFO,
    _agreed,
    _hits,
    _runs,
    _slot_parity,
    _soft_slots,
    _symbol_means,
    classify,
)
from ..dmr.receiver import SPS, _discriminator
from . import dmrdata
from .texts import Text

RATE = 48_000
WINDOW_S = 2.4
HOP_S = 1.2
EDGE_S = 0.6  # at the end of a window, left for the next one
SLOT_S = 0.03
BURST_S = 0.06  # from one burst of a slot to its next
END_S = 0.75  # a slot without speech for this long has ended its call
MIN_BURSTS = 6  # 360 ms: less is not a call
WAIT_BURSTS = 34  # about 2 s of speech wait for a link control that says "clear"
MAX_CALL_S = 600.0  # a longer call is kept in pieces
HYTERA = 0x68  # its networks use the protect flag for something else

SPEECH = np.r_[24:132, 180:288]  # of the 288 bits of a slot
FRAMES = 3  # of 72 bits in each burst
FRAME_BYTES = 9

# The first 24 bits of a speech frame are a Golay codeword, spread over the frame.
# How many of them were wrong is the usual measure of a DMR link's quality.
_FIRST = np.r_[0:72:4, 1:24:4]
CODE_BITS = len(_FIRST)


def _golay_24() -> coding.Short:
    rows = []
    for i in range(11, -1, -1):
        word = 1 << (i + 11)
        for k in range(22, 10, -1):
            if word >> k & 1:
                word ^= 0xC75 << (k - 11)
        parity = word & 0x7FF
        rows.append(parity << 1 | (1 + parity.bit_count()) & 1)
    return coding.Short(tuple(rows), 24)


GOLAY_24 = _golay_24()


def bit_errors(speech: np.ndarray) -> np.ndarray:
    """Wrong bits in the first codeword of each frame, for (n, 216) speech bits."""
    first = speech.reshape(-1, 72)[:, _FIRST]
    return GOLAY_24.decode(2.0 * first - 1)[1]


def says_clear(lc: np.ndarray) -> bool | None:
    """Whether a link control says that its call is clear. None: it is not about a call.

    Any sign of protection counts, so that a layout nobody described is not opened.
    """
    call = link.parse_lc(lc)
    if call is None:
        return None
    return not (call["privacy"] or (lc[0] and call["fid"] != HYTERA))


@dataclass
class Call:
    """A finished call that was clear from its first burst to its last."""

    start: float  # seconds from the start of the stream
    slot: str | None  # "1" or "2". None where nobody numbers them
    colour_code: int | None
    mode: str
    bursts: list[bytes | None]  # 27 bytes for each 60 ms. None where one was missed
    confirmed: int  # link controls that said "clear"
    unconfirmed: int = 0  # bursts at its end that were thrown away, for want of such a word
    more: bool = False  # it was too long for one piece and goes on in another one
    system: str = "dmr"

    @property
    def seconds(self) -> float:
        return round(len(self.bursts) * BURST_S, 2)

    @property
    def missed(self) -> int:
        return sum(b is None for b in self.bursts)

    @property
    def error_rate(self) -> float:
        """Share of wrong bits, in the bits that can be checked."""
        got = b"".join(b for b in self.bursts if b)
        speech = np.unpackbits(np.frombuffer(got, np.uint8)).reshape(-1, 216)
        errors = bit_errors(speech)
        return float(errors.sum()) / (len(errors) * CODE_BITS)


@dataclass
class _Burst:
    time: float
    index: int  # number of its slot on the 30 ms grid
    kind: str  # speech, header, terminator, encrypted, data, other
    speech: bytes = b""
    clear: bool | None = None  # what a header or terminator says
    part: tuple[int, np.ndarray] | None = None  # place and bits of an embedded link control
    colour: int | None = None
    mode: str = ""
    block: tuple[int, np.ndarray, np.ndarray] | None = None  # of data: type, bits, soft bits


STRONG, WEAK = 2, 1  # a checked header or terminator, and a link control of four bursts
ENOUGH = 2


class _Slot:
    """The call that one time slot carries now."""

    def __init__(self):
        self.stats = {"encrypted": 0, "unconfirmed": 0}
        self.colour, self.mode = None, ""
        self.data = dmrdata.Reader()
        self._reset()

    def _reset(self) -> None:
        self.kept: list[tuple[float, bytes]] = []
        self.waiting: list[tuple[float, bytes]] = []  # nothing has confirmed it yet
        self.parts: list = []
        self.words = self.trust = 0
        self.encrypted = False
        self.last = -1e9  # the last speech, or word about it

    def _finish(self, more: bool = False) -> Iterator[Call]:
        kept, waiting = self.kept, self.waiting
        if self.encrypted:
            self.stats["encrypted"] += 1
        elif len(kept) >= MIN_BURSTS and self.trust >= ENOUGH:
            start = kept[0][0]
            grid: dict = {round((t - start) / BURST_S): bits for t, bits in kept}
            bursts = [grid.get(i) for i in range(max(grid) + 1)]
            yield Call(start, None, self.colour, self.mode, bursts, self.words, len(waiting), more)
        elif len(kept) + len(waiting) >= MIN_BURSTS:
            self.stats["unconfirmed"] += 1
        self._reset()

    def _word(self, clear: bool | None, trust: int, when: float) -> None:
        """A link control was read. Encrypted once is encrypted to the end."""
        if clear is None:
            return
        self.last = max(self.last, when)
        if not clear:
            self.encrypted = True
            self.kept, self.waiting = [], []
        elif not self.encrypted:
            self.words += 1
            self.trust += trust
            self.kept += self.waiting
            self.waiting = []

    def _embedded(self, b: _Burst) -> None:
        """Four parts in a row, marked first to last, are one link control."""
        place, bits = b.part
        if place == 1:
            self.parts = []
        self.parts.append((place, bits, b.time))
        if place == 2:
            whole = [p for p, _, _ in self.parts] == [1, 3, 3, 2]
            if whole and b.time - self.parts[0][2] < 3.5 * BURST_S:
                lc = coding.embedded_lc_decode(np.concatenate([x for _, x, _ in self.parts]))
                if lc is not None:
                    self._word(says_clear(lc), WEAK, b.time)
            self.parts = []

    def push(self, b: _Burst) -> Iterator[Call | Text]:
        yield from self.quiet(b.time)
        if b.colour is not None:
            self.colour, self.mode = b.colour, b.mode
        if b.kind == "data":
            for begun, form, text in self.data.push(*b.block, b.time):
                yield Text(begun, None, self.colour, self.mode, text, form)
            return
        if b.kind in ("speech", "header"):
            self.data.drop()
        if b.kind == "speech":
            if not self.encrypted:
                self.waiting.append((b.time, b.speech))
            self.last = b.time
            if b.part:
                self._embedded(b)
            if len(self.waiting) > WAIT_BURSTS:
                if self.kept:  # it goes on, but nothing says any more that it is clear
                    late = self.waiting
                    yield from self._finish()
                    self.waiting, self.last = late, b.time
                self.waiting = self.waiting[-WAIT_BURSTS:]
            elif self.kept and self.kept[-1][0] - self.kept[0][0] > MAX_CALL_S:
                trust, waiting = self.trust, self.waiting
                yield from self._finish(more=True)
                self.trust, self.waiting, self.last = trust, waiting, b.time
        elif b.kind == "header":
            if self.kept or self.waiting:  # the end of the call before it was not heard
                yield from self._finish()
            self._word(b.clear, STRONG, b.time)
        elif b.kind == "encrypted":
            self._word(False, STRONG, b.time)
        elif b.kind == "terminator":
            if self.kept or self.waiting or self.encrypted:
                self._word(b.clear, STRONG, b.time)
                yield from self._finish()
            else:
                self._reset()

    def quiet(self, now: float) -> Iterator[Call]:
        """The time is `now`: a call without speech for a while has ended."""
        if now - self.last > END_S and (self.kept or self.waiting or self.encrypted or self.words):
            yield from self._finish()


class Channel:
    """One DMR channel. Give it IQ at 48 kS/s with push(), and take finished calls."""

    KEEP_HZ, STOP_HZ, HALF_HZ = 9_000, 16_000, 6_250  # what it needs of the band around it

    def __init__(self):
        self.iq = np.zeros(0, np.complex64)
        self.at = 0  # samples of the stream before self.iq
        self.read_to = 0.0  # bursts up to here have been read
        self.anchor: tuple[float, int] | None = None  # time and number of the newest burst
        self.parity: int | None = None  # which numbers are slot 1
        self.numbered = False
        self.slots = (_Slot(), _Slot())
        self.bursts = {"speech": 0, "all": 0}
        self.mode: str | None = None
        self.colour: int | None = None

    @property
    def now(self) -> float:
        return (self.at + len(self.iq)) / RATE

    def push(self, iq: np.ndarray) -> Iterator[Call | Text]:
        self.iq = np.concatenate([self.iq, iq.astype(np.complex64, copy=False)])
        window, hop = int(WINDOW_S * RATE), int(HOP_S * RATE)
        while len(self.iq) >= window:
            yield from self._window(self.iq[:window], EDGE_S)
            self.iq = self.iq[hop:]
            self.at += hop

    def gap(self) -> Iterator[Call | Text]:
        """Samples were lost: what is under way ends here."""
        yield from self.end()
        self.iq = np.zeros(0, np.complex64)
        self.anchor = self.parity = None
        self.numbered = False

    def end(self) -> Iterator[Call | Text]:
        """The stream is over."""
        if len(self.iq) > 0.1 * RATE:
            yield from self._window(self.iq, 0.0)
        self.at += len(self.iq)
        self.iq = np.zeros(0, np.complex64)
        for i, slot in enumerate(self.slots):
            slot.data.drop()
            yield from self._named(i, slot._finish())

    def stats(self) -> dict:
        both = [s.stats | {"closed_data": s.data.left_closed} for s in self.slots]
        return {key: sum(s[key] for s in both) for key in both[0]}

    def _named(self, parity: int, calls: Iterator[Call | Text]) -> Iterator[Call | Text]:
        for call in calls:
            if self.numbered:
                call.slot = str(1 + (parity + self.parity) % 2)
            yield call

    def _window(self, iq: np.ndarray, edge: float) -> Iterator[Call | Text]:
        begin, end = self.at / RATE, (self.at + len(iq)) / RATE - edge
        for b in sorted(self._bursts(iq, begin), key=lambda b: b.time):
            if self.read_to < b.time <= end:
                self.bursts["all"] += 1
                self.bursts["speech"] += b.kind == "speech"
                yield from self._named(b.index % 2, self.slots[b.index % 2].push(b))
                self.read_to = b.time + SLOT_S / 2
        for i, slot in enumerate(self.slots):
            yield from self._named(i, slot.quiet(end))

    def _bursts(self, iq: np.ndarray, begin: float) -> list[_Burst]:
        hz = _discriminator(iq, RATE)
        length = len(next(iter(link.SYNC.values())))
        if len(hz) < length * SPS:
            return []
        mean, variance = _symbol_means(hz, length)
        found = {name: _runs(_hits(hz, p, mean, variance)) for name, p in link.SYNC.items()}
        mode = max(found, key=lambda name: sum(map(len, found[name])))
        out = []
        for run in found[mode]:
            symbols, slots, times = _soft_slots(hz, run)
            if len(slots):
                # Counted from the sync word, like the hits: the start of the burst.
                out += self._read(symbols, slots, begin + times, mode)
        return out

    def _number(self, when: float) -> int:
        """The number of a slot on a grid that follows the repeater's clock."""
        if self.anchor is None:
            self.anchor = when, 0
        time, number = self.anchor
        return number + round((when - time) / SLOT_S)

    def _read(self, symbols, slots, times, mode) -> list[_Burst]:
        b = classify(symbols, mode)
        first = self._number(times[0])
        numbers = first + slots - slots[0]
        self.anchor = times[-1], int(numbers[-1])
        if mode == "repeater":
            bits = np.empty((len(b.soft), 24))
            bits[:, coding.CACH_ORDER] = b.soft[:, :24]
            parity = _slot_parity(*coding.TACT.decode(bits[:, :7]), numbers)
            if parity is not None:
                self.parity, self.numbered = parity, True
        colour = _agreed(b.colours())
        if colour is not None:
            self.mode, self.colour = mode, colour
        data_ok, embedded = b.sort(self.colour if colour is None else colour)
        out = []
        for i, when in enumerate(times):
            burst = _Burst(float(when), int(numbers[i]), "other", colour=colour, mode=mode)
            if b.voice[i] or embedded[i]:
                burst.kind = "speech"
                burst.speech = np.packbits(b.hard[i, SPEECH]).tobytes()
                if embedded[i] and (place := int(b.emb[i]) & 3):
                    burst.part = place, b.hard[i, EMBEDDED]
            elif data_ok[i] and (kind := int(b.types[i]) & 15) in dmrdata.KINDS:
                burst.kind = "data"
                burst.block = kind, b.hard[i, INFO], b.soft[i, INFO]
            elif data_ok[i]:
                self._block(kind, b.hard[i], burst)
            else:
                continue
            out.append(burst)
        return out

    @staticmethod
    def _block(kind: int, bits: np.ndarray, burst: _Burst) -> None:
        """What a header, a terminator or a privacy header says about the call."""
        if kind == link.PI:  # also when its content cannot be read: it is never sent in clear
            burst.kind = "encrypted"
        elif kind in (link.VOICE_HEADER, link.TERMINATOR):
            burst.kind = "header" if kind == link.VOICE_HEADER else "terminator"
            blocks, clean = coding.bptc_decode(bits[None, INFO])
            if clean[0] and coding.rs_ok(blocks[0], burst.kind):
                burst.clear = says_clear(blocks[0][:72])
