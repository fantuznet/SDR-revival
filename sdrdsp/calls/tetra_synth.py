"""A made-up TETRA carrier with calls on it, for tests and the self-test. Never transmitted.

The slots, frames and synchronisation bursts are those of a base station. The first
timeslot is its control channel, and says which slots the calls get. What is spoken is
handed in, two speech frames for each slot. A call can be flagged as encrypted, on the air
or from end to end; there is no cipher here, its bits are whatever the caller gave.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..tetra import coding, mac, mle, phy, synth
from ..tetra.mac import put
from . import sds, tchs, words

REPEAT = 36  # frames, 2 s: how often the set-up is said again for those who come late
IN_STEP = 9  # frames, 0.5 s: how often radios that encrypt take a slot to stay in step


def cell(encryption: bool) -> synth.Cell:
    """A cell that offers encryption on the air, or does not."""
    services = ["voice service", *([mac.AIR_ENCRYPTION] if encryption else [])]
    return synth.Cell(services=services)


@dataclass
class Talk:
    """A stretch of speech on a timeslot."""

    speech: np.ndarray  # (n, 274) bits
    slot: int = 2
    marker: int = 20
    frame: int = 10  # when it begins, counted from the start of the stream
    encrypted: bool = False  # the messages about it, and with them the slot
    radios: bool = False  # the radios encrypt from end to end
    said_clear: bool = False  # and the messages about it say that they do not
    ends_encrypted: bool = False  # the last message of a clear call
    says_who_may_talk: bool = True  # a word at its start and one at its end
    set_up: bool = True  # its set-up is said before it, and again and again
    carrier_hz: float | None = None  # on another carrier than the one that says so

    @property
    def frames(self) -> list[int]:
        """The TDMA frames that carry its speech."""
        out, f = [], self.frame + (3 if self.says_who_may_talk else 0)
        while len(out) < len(self.speech):
            if f % 18 != 17 and not (self.radios and f % IN_STEP == 0):
                out.append(f)
            f += 1
        return out

    @property
    def flag(self) -> int:
        return int(self.radios and not self.said_clear)


@dataclass
class Note:
    """A text message on the control channel."""

    text: str
    frame: int = 10
    protocol: int = 130
    alphabet: int = 1  # ISO 8859-1
    encrypted: bool = False

    def pieces(self) -> list[list[int]]:
        """The blocks that carry it, one in each frame."""
        body = short_data(self.text, self.protocol, self.alphabet)
        if self.encrypted:
            return [_resource(body[:200], 268, True, None, 0.0)]
        return mle.fragments(body, 268, address=1_234_567)


def short_data(
    text: str, protocol: int = 130, alphabet: int = 1, dated: bool = False, stored: bool = False
) -> list[int]:
    """D-SDS-DATA behind its LLC and MLE headers, from a made-up caller."""
    about = put(protocol, 8)
    if protocol >= 128:
        about += [*put(0, 4), *put(1, 2), 0, int(stored), *put(99, 8)]
        about += [*put(3, 5), *put(1, 3), *put(7_654_321, 24)] if stored else []
    about += [int(dated), *put(alphabet, 7), *(put(123_456, 24) if dated else [])]
    written = text.encode(sds.ALPHABETS.get(alphabet, "latin-1"))
    data = about + [int(b) for b in np.unpackbits(np.frombuffer(written, np.uint8))]
    caller = put(2, 2) + put(7_654_321, 24) + put(1234, 24)
    fields = put(1, 4), [0], put(2, 3), put(15, 5), caller, put(3, 2), put(len(data), 11), data, [0]
    return [bit for f in fields for bit in f]


@dataclass
class Carrier:
    cell: synth.Cell = field(default_factory=lambda: cell(True))
    talks: list[Talk] = field(default_factory=list)  # on its own slots
    says: list[Talk] = field(default_factory=list)  # calls of other carriers it sets up
    notes: list[Note] = field(default_factory=list)


def _message(kind: int, *fields: list[int]) -> list[int]:
    """A call control message behind its LLC and MLE headers. The call has a made-up name."""
    return put(2, 4) + put(2, 3) + put(kind, 5) + put(77, 14) + [b for f in fields for b in f]


def set_up(talk: Talk) -> list[int]:
    service = [*put(0, 3), talk.flag, *put(1, 2), *put(0, 2)]
    return _message(words.SETUP, put(5, 6), service, put(3, 2), [0], put(0, 4), [0])


def granted(talk: Talk) -> list[int]:
    return _message(words.GRANTED, put(3, 2), [0, talk.flag, 0, 0])


def ceased() -> list[int]:
    return _message(words.CEASED, [0, 0])


def _resource(body: list[int], n: int, encrypted: bool, talk: Talk | None, hz: float) -> list[int]:
    """The message in a block of n bits. With `talk`, it assigns that call's slot."""
    address = put(1_234_567, 24)
    after = [0, 0, 0]
    if talk:
        address += put(talk.marker, 6)
        band, number, offset = mac.carrier_fields(talk.carrier_hz or hz)
        after = [0, 0, 1, *put(0, 2), *put(1 << (4 - talk.slot), 4), *put(3, 2), 0, 0]
        after += [*put(number, 12), 1, *put(band, 4), *put(offset, 2), *put(0, 4), *put(1, 2)]
    rest = after + body
    if encrypted:  # as far as anybody without the key can see
        rest = [int(b) for b in np.random.default_rng(len(rest)).integers(0, 2, len(rest))]
    size = 16 + len(address) + len(rest)
    octets = -(-size // 8)
    head = mac.resource_header(2 * encrypted, octets, 6 if talk else 1, int(size % 8 > 0))
    pdu = head + address + rest
    pdu += [1] + [0] * (8 * octets - size - 1) if size % 8 else []
    return pdu + (mac.null_pdu_bits(n - len(pdu)) if n - len(pdu) > 16 else [0] * (n - len(pdu)))


def slot_bits(carrier: Carrier, seconds: float) -> np.ndarray:
    """The slots of so many seconds, 510 bits each, one after the other."""
    home = carrier.cell
    seed = coding.scramble_seed(home.mcc, home.mnc, home.colour)
    hz = home.dl_hz
    n_frames = round(seconds * phy.SYMBOL_RATE / phy.SLOT_SYMBOLS / 4)
    spoken = {(f, t.slot): t.speech[i] for t in carrier.talks for i, f in enumerate(t.frames)}
    used: dict[tuple[int, int], Talk] = {}
    for t in carrier.talks:
        for f in range(t.frame, t.frames[-1] + (3 if t.says_who_may_talk else 1)):
            used[f, t.slot] = t

    def control(bits: list[int], channel=coding.SCH_F) -> np.ndarray:
        return channel.encode(np.array(bits, np.uint8), seed)

    written: dict[int, list[int]] = {}
    for note in carrier.notes:
        f = note.frame
        for piece in note.pieces():
            f += f % 18 == 17
            written[f] = piece
            f += 1

    def said(f: int) -> list[int]:
        """What the control channel says in frame f."""
        if f in written:
            return written[f]
        for t in [*carrier.talks, *carrier.says]:
            times = range(t.frame - 3, t.frames[-1], REPEAT)
            if t.set_up and f in [k + (k % 18 == 17) for k in times]:
                return _resource(set_up(t), 268, t.encrypted, t, hz)
        return mac.null_pdu_bits(268)

    noise = np.random.default_rng(1)
    out = np.empty((n_frames * 4, phy.SLOT_BITS), np.uint8)
    for f in range(n_frames):
        fn, mn = f % 18 + 1, f // 18 % 60 + 1
        for tn in (1, 2, 3, 4):
            talk = used.get((f, tn))
            use = mac.AccessAssign(header=1, field1=talk.marker) if talk else mac.AccessAssign()
            if fn == 18:
                use = mac.AccessAssign()
            field_ = coding.scramble(coding.rm3014_encode(use.bits()), seed)
            if fn == 18 and tn == 4 - (mn + 1) % 4:
                sync = mac.Sync(home.mcc, home.mnc, home.colour, tn=tn, fn=fn, mn=mn)
                first = coding.BSCH.encode(np.array(sync.bits(), np.uint8), coding.BSCH_SEED)
                second = control(home.sysinfo().bits(), coding.SCH_HD)
                burst = phy.sync_burst(first, field_, second)
            elif fn == 18:
                empty = control(mac.null_pdu_bits(124), coding.SCH_HD)
                burst = phy.normal_burst(empty, field_, empty, split=True)
            elif (f, tn) in spoken:
                block = tchs.encode(spoken[f, tn], seed)[0]
                burst = phy.normal_burst(block[:216], field_, block[216:], split=False)
            elif talk and (talk.says_who_may_talk or talk.radios):  # half a slot for a word
                if talk.says_who_may_talk and f < talk.frames[0]:
                    word = _resource(granted(talk), 124, talk.encrypted, None, hz)
                elif f > talk.frames[-1]:
                    hidden = talk.encrypted or talk.ends_encrypted
                    word = _resource(ceased(), 124, hidden, None, hz)
                else:  # MAC-U-SIGNAL
                    word = [1, 1, 0, *noise.integers(0, 2, 121)]
                rest = noise.integers(0, 2, 216).astype(np.uint8)  # goes on with speech
                burst = phy.normal_burst(control(word, coding.SCH_HD), field_, rest, split=True)
            else:
                block = control(said(f) if tn == 1 else mac.null_pdu_bits(268))
                burst = phy.normal_burst(block[:216], field_, block[216:], split=False)
            out[4 * f + tn - 1] = burst
    return out.ravel()


def iq(carrier: Carrier, seconds: float, rate: float = 48_000.0, **more) -> np.ndarray:
    return synth.iq(slot_bits(carrier, seconds), rate, **more)
