"""Follow one TETRA carrier without a gap and keep the speech of its clear calls.

The carrier comes in as IQ at 48 kS/s, in pieces of any length. `Channel.push` reads its
timeslots in windows that overlap, so that every slot is read once, and `_Slot` puts the
speech of a timeslot together into calls.

A speech slot does not say whether it is encrypted, the network's messages do (words.py).
Speech waits for both answers, and is thrown away without them:

- Clear on the air: the message that assigned the slot to this call came in the clear, or
  the cell offers no encryption at all. Such messages come on the cell's control channel,
  often on another carrier, so the carriers of one job share what they hear (`Assigned`).
- Clear from end to end: the set-up of the call, or the word that gives somebody the right
  to talk, says so. Each time somebody else talks this has to be said again.

One encrypted message to the call, or one sign that the radios encrypt, throws the whole
call away, also what was confirmed before.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

import numpy as np

from ..tetra import coding, mac, phy
from ..tetra.receiver import find_slots
from . import sds, tchs, words
from .texts import Text

RATE = 48_000
WORK_RATE = 144_000
SPS = 8
SLOT_S = phy.SLOT_SYMBOLS / phy.SYMBOL_RATE
SLOT = 680  # samples of a slot at RATE
STEP_SLOTS, MARGIN_SLOTS = 24, 2
RECORD_S = 0.06  # the speech of one slot
RECORD_BYTES = 36
FRAMES, SPOKEN = 18, 17  # TDMA frames in a multiframe, and those that carry speech
END_S = 1.0  # a slot without speech for this long: somebody stopped talking
MIN_RECORDS = 6
WAIT_RECORDS = 334  # 20 s of speech wait for the messages that say it is clear
MAX_CALL_S = 600.0
EARLY_S = 5.0  # an assignment comes this long before its first speech, at the most
SEARCH_HZ = 6_000  # how far off the radio's clock may put a carrier
NEAR_HZ = 6_000
READABLE = 0.25  # the share of slots with a good checksum that makes speech of it
WEAK = 0.2  # below this there is no TETRA signal
MAX_ASSIGNED = 256


@dataclass
class Call:
    """A stretch of speech on one timeslot, clear from its first word to its last."""

    start: float  # seconds from the start of the stream
    slot: str | None
    colour_code: int | None
    bursts: list[bytes | None]  # 36 bytes for each 60 ms. None where one was missed
    wrong: int  # bits, of those that can be checked
    confirmed: int
    unconfirmed: int = 0
    more: bool = False
    system: str = "tetra"
    mode: str = "trunked"

    @property
    def seconds(self) -> float:
        return round(len(self.bursts) * RECORD_S, 2)

    @property
    def missed(self) -> int:
        return sum(b is None for b in self.bursts)

    @property
    def error_rate(self) -> float:
        got = len(self.bursts) - self.missed
        return self.wrong / (got * tchs.CODED_BITS) if got else 0.0


def record(speech: np.ndarray, good: bool) -> bytes:
    """One slot as it is kept: whether its checksum fitted, and its 274 bits."""
    return bytes([bool(good)]) + np.packbits(speech).tobytes()


@dataclass
class _Given:
    """A slot that a clear message assigned to a call."""

    when: float
    ends_with_radios: bool | None
    speech: bool | None
    told: float  # when that was said


class Assigned:
    """What the carriers of a job were told about the slots of all of them."""

    def __init__(self):
        self.slots: dict[tuple[float, int, int], _Given] = {}  # by carrier, timeslot, marker
        self.barred: dict[int, float] = {}  # markers that an encrypted message gave out, and when

    def hear(self, word: words.Word, hz: float, when: float) -> None:
        """A message on the carrier at hz."""
        if word.marker is None:
            return
        if word.encrypted:
            self.barred[word.marker] = when
            for key in [k for k in self.slots if k[2] == word.marker]:
                del self.slots[key]
            return
        if word.carrier is None:
            return
        number, band, offset = word.carrier
        if band is None:  # as on the carrier that says it
            band, _, offset = mac.carrier_fields(round(hz / 6_250) * 6_250)
        to = mac.downlink_hz(band, number, offset)
        for slot in word.slots:
            given = _Given(when, word.ends_with_radios, word.speech, when)
            for key in [k for k in self.slots if k[1] == slot and abs(k[0] - to) < NEAR_HZ]:
                old = self.slots.pop(key)
                if key[2] == word.marker and word.ends_with_radios is None:
                    given = _Given(when, old.ends_with_radios, old.speech, old.told)
            self.slots[to, slot, word.marker] = given
        while len(self.slots) > MAX_ASSIGNED:
            del self.slots[next(iter(self.slots))]
        self.barred.pop(word.marker, None)

    def find(self, hz: float, slot: int, marker: int) -> _Given | None:
        for (to, at, name), given in self.slots.items():
            if at == slot and name == marker and abs(to - hz) < NEAR_HZ:
                return given
        return None

    def forget(self, hz: float, slot: int, before: float) -> None:
        """The slot is free again."""
        for key in [k for k in self.slots if k[1] == slot and abs(k[0] - hz) < NEAR_HZ]:
            if self.slots[key].when < before:
                del self.slots[key]


@dataclass
class _Read:
    """One slot of the carrier after demodulation."""

    time: float
    kind: str  # sb, n, p
    soft: np.ndarray
    number: int = 0  # slots since the stream began, on the network's own count
    use: int | None = None  # what the network says it carries: 0 to 3, or a usage marker
    guessed: bool = False  # that could not be read, and is taken to be as before
    speech: np.ndarray | None = None
    good: bool = False
    wrong: int = 0
    signals: list[np.ndarray] = field(default_factory=list)  # signalling blocks, whole


class _Slot:
    """One of the four timeslots, and the call on it."""

    def __init__(self, channel: Channel, number: int):
        self.channel, self.number = channel, number
        self.listener = words.Listener()
        self.messages = sds.Messages()
        self.stats = {"encrypted": 0, "unconfirmed": 0}
        self.marker: int | None = None
        self.since = 0.0  # when the marker was first seen
        self.broken = self.said = -1e9  # what was said before is not about the speech of now
        self.other: int | None = None  # another marker, seen once
        self.free_since: float | None = None
        self.early: tuple[bool, float] | None = None  # a word before the marker was known
        self._begin()

    def _begin(self) -> None:
        """Somebody else talks: what the radios do from end to end has to be said again."""
        self.records: dict[int, bytes] = {}
        self.unsure: dict[int, tuple[bytes, int]] = {}  # until the marker is read again
        self.start = self.last = -1e9
        self.wrong = self.confirmed = 0
        self.encrypted = False
        self.radios: bool | None = None

    def _clear(self) -> bool:
        """Whether both answers are there."""
        given = self.channel.assigned.find(self.channel.hz, self.number, self.marker)
        if given and given.when < self.since - EARLY_S:
            given = None  # it was about an earlier call
        if given and given.speech is False:
            return False
        air = given is not None or self.channel.no_encryption
        barred = self.channel.assigned.barred.get(self.marker)
        if barred is not None and barred > self.since - EARLY_S:
            self._encrypted()
            return False
        radios = self.radios
        if radios is None and given and given.told >= self.said:
            radios = given.ends_with_radios
        if radios:
            self._encrypted()
        return air and radios is False and not self.encrypted

    def _encrypted(self) -> None:
        self.encrypted = True
        self.records, self.unsure = {}, {}

    def _finish(self, now: float, more: bool = False) -> Iterator[Call]:
        clear = bool(self.records) and self._clear()
        records = self.records
        if self.encrypted:
            self.stats["encrypted"] += 1
        elif len(records) >= MIN_RECORDS:
            good = sum(r[0] for r in records.values()) / len(records)
            if clear and good >= READABLE:
                first = min(records)
                line = [records.get(i) for i in range(first, max(records) + 1)]
                colour = self.channel.colour
                yield Call(self.start, str(self.number), colour, line, self.wrong, 1, more=more)
            else:
                self.stats["unconfirmed"] += 1
        radios, last = self.radios, self.last
        self._begin()
        if more:
            self.radios, self.last = radios, last
        else:
            self.said = now

    def push(self, s: _Read) -> Iterator[Call | Text]:
        """The next occurrence of this timeslot."""
        spoken = None
        if s.number // 4 % FRAMES != SPOKEN:  # not the frame for signalling
            yield from self._used(s)
            if s.use is not None and s.use >= 4 and s.speech is not None:
                spoken = SPOKEN * (s.number // 4 // FRAMES) + s.number // 4 % FRAMES
        for bits in s.signals:
            for text in self.messages.texts(s.number, bits, s.time):
                yield Text(
                    s.time, str(self.number), self.channel.colour, "trunked", text, "SDS", "tetra"
                )
            for word in self.listener.block(bits, s.kind == "p" and (s.use or 0) >= 4):
                self.channel.assigned.hear(word, self.channel.hz, s.time)
                yield from self._heard(word, s.time)
        if spoken is None:
            return
        if not self.records and not self.unsure:
            self.start = s.time
        self.last = s.time
        if self.encrypted:
            return
        self.unsure[spoken] = record(s.speech, s.good), s.wrong
        if s.guessed:
            return
        self.records |= {at: kept for at, (kept, _) in self.unsure.items()}
        self.wrong += sum(wrong for _, wrong in self.unsure.values())
        self.unsure = {}
        if len(self.records) > WAIT_RECORDS and not self._clear():
            if not self.encrypted:  # an answer may still come, for what is said from now on
                self.stats["unconfirmed"] += 1
                self._begin()
                self.last = s.time
        elif s.time - self.start > MAX_CALL_S:
            yield from self._finish(s.time, more=True)

    def _used(self, s: _Read) -> Iterator[Call]:
        """What the network says about the slot now."""
        if s.guessed or s.use is None or s.use == 1:  # 1: signalling for the call it is given to
            return
        if s.use >= 4:
            self.free_since = None
            if s.use == self.marker:
                self.other = None
            elif self.marker is None or s.use == self.other:
                yield from self._over(s.time)
                self.marker, self.since = s.use, s.time
                self.said = max(self.broken, s.time - EARLY_S)
                self.other = None
                if self.early and self.early[1] >= self.said:
                    self.radios = self.encrypted = self.early[0]
                self.early = None
            else:  # seen once it can be a reading error
                self.other, s.speech = s.use, None
            return
        if self.free_since is None:
            self.free_since = s.time
        if self.marker is not None and s.time - self.free_since > 4 * SLOT_S:  # said twice
            yield from self._over(s.time)
            self.channel.assigned.forget(self.channel.hz, self.number, self.free_since)
            self.marker = None

    def _heard(self, word: words.Word, now: float) -> Iterator[Call]:
        """A message in this timeslot. One with a marker gives out a slot, perhaps another."""
        hidden = word.encrypted or bool(word.ends_with_radios and word.marker is None)
        clear = word.says_who and word.marker is None and word.ends_with_radios is False
        if (hidden or clear) and (self.marker is None or self.other is not None):
            self.early = hidden, now  # it may be about the call that begins here
        if self.marker is None:
            if word.over:
                self.early = None
            return
        if hidden:
            self._encrypted()
            self.last = now
        elif word.over and word.marker is None:
            yield from self._over(now)
        elif clear:
            self.radios = False

    def _over(self, now: float) -> Iterator[Call]:
        if self.records or self.encrypted:
            yield from self._finish(now)
        self._begin()
        self.said = now

    def quiet(self, now: float) -> Iterator[Call]:
        if (self.records or self.encrypted) and now - self.last > END_S:
            yield from self._finish(now)


class Channel:
    """One TETRA carrier. Give it IQ at 48 kS/s with push(), and take finished calls."""

    KEEP_HZ, STOP_HZ, HALF_HZ = 12_600, 20_000, 12_500

    def __init__(self, hz: float = 0.0, assigned: Assigned | None = None):
        self.hz = hz
        self.assigned = Assigned() if assigned is None else assigned
        self.iq = np.zeros(0, np.complex64)
        self.at = 0
        self.offset: float | None = None  # of the carrier, from where it should be
        self.anchor: tuple[float, int] | None = None  # time and number of the newest slot
        self.numbered = False  # the numbers are the network's own
        self.identity: tuple[int, int, int] | None = None
        self.no_encryption = False
        self.slots = tuple(_Slot(self, n) for n in (1, 2, 3, 4))
        self.bursts = {"speech": 0, "all": 0}

    @property
    def now(self) -> float:
        return (self.at + len(self.iq)) / RATE

    @property
    def colour(self) -> int | None:
        return self.identity[2] if self.identity else None

    def push(self, iq: np.ndarray) -> Iterator[Call | Text]:
        self.iq = np.concatenate([self.iq, iq.astype(np.complex64, copy=False)])
        step, window = STEP_SLOTS * SLOT, (STEP_SLOTS + 2 * MARGIN_SLOTS) * SLOT
        while len(self.iq) >= window:
            yield from self._window(self.iq[:window], STEP_SLOTS * SLOT_S)
            self.iq = self.iq[step:]
            self.at += step

    def gap(self) -> Iterator[Call | Text]:
        """Samples were lost: what is under way ends here."""
        yield from self.end()
        self.anchor, self.numbered = None, False
        for slot in self.slots:
            slot.listener, slot.marker, slot.broken = words.Listener(), None, self.now
            slot.messages.pending.clear()

    def end(self) -> Iterator[Call | Text]:
        """The stream is over."""
        if len(self.iq) >= 3 * SLOT:
            yield from self._window(self.iq, len(self.iq) / RATE)
        self.at += len(self.iq)
        self.iq = np.zeros(0, np.complex64)
        for slot in self.slots:
            yield from slot._over(self.now)

    def stats(self) -> dict:
        each = [s.stats | {"closed_data": s.messages.left_closed} for s in self.slots]
        return {key: sum(s[key] for s in each) for key in each[0]}

    # -- one window --------------------------------------------------------------------------

    def _window(self, iq: np.ndarray, seconds: float) -> Iterator[Call | Text]:
        """Read the slots that begin in the `seconds` after the first margin."""
        begin = self.at / RATE
        found = self._demodulate(iq, begin, seconds)
        if found:
            self._number(found)
            self._synchronise(found)
        if found and self.numbered:
            self._decode(found)
            for s in found:
                self.bursts["all"] += 1
                self.bursts["speech"] += s.speech is not None
                yield from self.slots[s.number % 4].push(s)
        for slot in self.slots:
            yield from slot.quiet(begin + seconds)

    def _demodulate(self, iq: np.ndarray, begin: float, seconds: float) -> list[_Read]:
        if self.offset is None:
            self.offset = phy.coarse_offset(iq, RATE, SEARCH_HZ)
        x = phy.resample_band(iq, RATE, self.offset, WORK_RATE)
        steps, rest_hz, quality = phy.demod_symbols(x, SPS)
        if quality < WEAK:
            self.offset = None  # look again where the carrier is
            return []
        self.offset += 0.2 * rest_hz
        soft = phy.soft_bits(steps)
        slots = find_slots(soft)[1]
        if not slots:
            self.offset = None
        low = MARGIN_SLOTS * SLOT_S - SLOT_S / 2 if self.at else -1.0
        out = []
        for p, kind, _ in slots:
            t = (p // 2 + 1) / phy.SYMBOL_RATE
            if low <= t < seconds + MARGIN_SLOTS * SLOT_S - SLOT_S / 2:
                out.append(_Read(begin + t, kind, soft[p : p + phy.SLOT_BITS].copy()))
        return out

    def _number(self, found: list[_Read]) -> None:
        """Count the slots on a grid that follows the network's clock."""
        for s in found:
            if self.anchor is None:
                self.anchor = s.time, 0
            time, number = self.anchor
            s.number = number + round((s.time - time) / SLOT_S)
            self.anchor = s.time, s.number

    def _synchronise(self, found: list[_Read]) -> None:
        """Take the network's identity and slot count from its synchronisation bursts."""
        bursts = [s for s in found if s.kind == "sb"]
        if not bursts:
            return
        read = coding.BSCH.decode(np.array([s.soft[phy.SB_BLK1] for s in bursts]), 3)
        syncs = [
            (s, mac.Sync.parse(bits)) for s, (bits, ok) in zip(bursts, read, strict=True) if ok
        ]
        if not syncs:
            return
        who = Counter((y.mcc, y.mnc, y.colour) for _, y in syncs).most_common(1)[0][0]
        if who != self.identity:
            self.identity, self.no_encryption = who, False
        s, sync = syncs[-1]
        place = 4 * (sync.fn - 1) + sync.tn - 1
        shift = (place - s.number) % (4 * FRAMES)
        if shift:  # it began, or slots went missing: the numbers go on from here
            for other in found:
                other.number += shift
            self.anchor = self.anchor[0], self.anchor[1] + shift
        self.numbered = True

    def _decode(self, found: list[_Read]) -> None:
        seed = coding.scramble_seed(*self.identity)
        fields = [
            s.soft[phy.SB_BB]
            if s.kind == "sb"
            else np.concatenate([s.soft[phy.ND_BB1], s.soft[phy.ND_BB2]])
            for s in found
        ]
        bits, errors = coding.rm3014_decode_many(coding.descramble_soft(np.array(fields), seed))
        whole, half, spoken = [], [], []
        for s, b, wrong in zip(found, bits, errors, strict=True):
            signalling = s.number // 4 % FRAMES == SPOKEN
            if wrong <= 3:  # more cannot be corrected for certain
                a = mac.AccessAssign.parse(b)
                s.use = 2 if a.header == 0 else a.field1
            elif s.kind != "sb" and not signalling:
                slot = self.slots[s.number % 4]
                if s.time - slot.last < END_S:
                    s.use, s.guessed = slot.marker, True
            if s.kind == "sb":
                half.append((s, s.soft[phy.SB_BLK2]))
            elif s.kind == "p":
                half += [(s, s.soft[phy.ND_BLK1]), (s, s.soft[phy.ND_BLK2])]
            elif signalling or s.use is None or s.use < 4:
                whole.append((s, np.concatenate([s.soft[phy.ND_BLK1], s.soft[phy.ND_BLK2]])))
            else:
                spoken.append((s, np.concatenate([s.soft[phy.ND_BLK1], s.soft[phy.ND_BLK2]])))
        for kind, blocks in ((coding.SCH_HD, half), (coding.SCH_F, whole)):
            if not blocks:
                continue
            read = kind.decode(np.array([soft for _, soft in blocks]), seed)
            for (s, _), (block, ok) in zip(blocks, read, strict=True):
                if ok:  # speech in a half slot fails its checksum
                    self._signal(s, block)
        if spoken:
            speech, good, wrong = tchs.decode(np.array([soft for _, soft in spoken]), seed)
            for (s, _), *got in zip(spoken, speech, good, wrong, strict=True):
                s.speech, s.good, s.wrong = got[0], bool(got[1]), int(got[2])

    def _signal(self, s: _Read, block: np.ndarray) -> None:
        if tuple(block[:4]) == (1, 0, 0, 0):
            self.no_encryption = words.offers_no_encryption(mac.SysInfo.parse(block))
        else:
            s.signals.append(block)
