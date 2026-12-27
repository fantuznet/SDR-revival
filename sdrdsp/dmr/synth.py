"""Made-up DMR channels for tests and demos without a radio.

A repeater sends both 30 ms slots without a pause, each burst behind a CACH
with the slot number and a quarter of a Short LC. Slots carry idle bursts,
control blocks (a Tier III site's can announce neighbours and channels), data,
or voice calls (header, privacy header if the call is flagged as encrypted,
speech frames, terminator). Calls and the grants that send radios to them can be
given a time. A mobile radio keys its transmitter for one slot only.

Speech frames, data and addresses are random bits, or speech frames and blocks of
data that the caller brings along. There is no vocoder and no cipher here, and nothing
transmits: the output is an array or a file.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from . import coding, link
from .receiver import SYMBOL_RATE, _matched_filter

BASE_SPS = 10
BASE_RATE = SYMBOL_RATE * BASE_SPS
MAX_SECONDS = 30.0
MAX_RATE = 20e6
MAX_SAMPLES = 40_000_000
USES = ("idle", "voice", "encrypted", "data", "control")
SUPERFRAMES = 4  # of 360 ms in each made-up call
BURST_S = 0.06  # from one burst of a slot to its next
GROUP_VOICE = 49  # opcode of the grants made here
SAMPLE_ALGORITHM = 0x21
DUPLEX_HZ = 7_600_000  # made-up channel plans: uplink this much below the downlink


@dataclass
class Channel:
    """One DMR carrier as the generator should invent it."""

    freq_hz: float = 438_500_000.0
    colour: int = 1
    slots: tuple[str, str] = ("voice", "idle")
    system: link.SystemCode | None = None  # makes it a Tier III channel
    fid: int = 0  # manufacturer feature set of calls and other control blocks
    mode: str = "repeater"
    level_db: float = 0.0
    neighbours: tuple[tuple[link.SystemCode, int], ...] = ()  # other sites and their channel
    plan: tuple[tuple[int, int], ...] = ()  # channel number and downlink frequency
    grants: tuple[int, ...] = ()  # channels a control channel sends its radios to
    absolute: tuple[tuple[int, int], ...] = ()  # the same, with the frequency in the grant
    own_control: tuple[link.ControlChannel, ...] = ()  # at most two, as the site announces them
    grants_at: tuple[tuple[float, int, int], ...] = ()  # second, channel, slot: once, then
    calls_at: tuple[tuple[int, float, float], ...] = ()  # slot, first and last second
    trunking: str | None = None  # a vendor system instead of Tier III
    speech: tuple[bytes, ...] = ()  # 27 bytes per burst, over and over; else random bits
    given_at: tuple[tuple[int, float, list], ...] = ()  # slot, second, (data type, 196 bits) each

    def __post_init__(self):
        if not 0 <= self.colour <= 15:
            raise ValueError("the colour code is 0-15")
        if self.mode not in link.MODES:
            raise ValueError(f"the mode is one of {', '.join(link.MODES)}")
        if len(self.slots) != 2 or any(use not in USES for use in self.slots):
            raise ValueError(f"each slot is one of {', '.join(USES)}")
        if any(len(burst) != 27 for burst in self.speech):
            raise ValueError("a burst holds 27 bytes of speech")
        if self.trunking and self.trunking not in link.TRUNKING.values():
            raise ValueError(
                f"the system is one of {', '.join(dict.fromkeys(link.TRUNKING.values()))}"
            )


def _data_burst(kind: int, payload: np.ndarray, ch: Channel) -> np.ndarray:
    """264 bits: 196 payload bits around the slot type and data sync."""
    st = coding.GOLAY.encode(ch.colour << 4 | kind)
    sync = coding.int_bits(link.SYNC_WORDS[ch.mode], 48)
    return np.concatenate([payload[:98], st[:10], sync, st[10:], payload[98:]])


def _checked(info: np.ndarray, kind: str) -> np.ndarray:
    return coding.bptc_encode(np.concatenate([info, coding.crc16(info, kind)]))


def _control_blocks(ch: Channel, r: np.random.Generator) -> list[np.ndarray]:
    """One round of a control slot. Bits that hold addresses on the air are random."""
    info = r.integers(0, 2, 80).astype(np.uint8)
    info[:2] = 1, 0
    if ch.trunking:
        codes = [code for code, name in link.TRUNKING.items() if name == ch.trunking]
        fid, opcode = codes[int(r.integers(len(codes)))]
    else:
        fid, opcode = (0, link.ALOHA) if ch.system else (ch.fid, 61)
    info[2:16] = coding.int_bits(opcode << 8 | fid, 14)
    if not ch.system:
        return [_data_burst(link.CSBK, _checked(info, "csbk"), ch)]
    info[40:54] = ch.system.bits()
    out = [_data_burst(link.CSBK, _checked(info, "csbk"), ch)]

    def second_block(opcode, channel, down):
        """Number and frequencies of the channel that the block before was about."""
        fields = [(1, 1), (0, 1), (opcode, 6), (0, 4), (0, 4), (0, 4), (0, 2), (channel, 12)]
        for hz in (down - DUPLEX_HZ, down):
            fields += [(hz // 1_000_000, 10), (hz % 1_000_000 // 125, 13)]
        block = np.concatenate([coding.int_bits(value, n) for value, n in fields])
        return _data_burst(link.MBC_NEXT, _checked(block, "mbc-last"), ch)

    def announcement(kind, first, second):
        block = np.zeros(80, np.uint8)
        block[0] = kind != link.CHANNEL_FREQUENCY  # else a second block follows
        block[2:21] = coding.int_bits((link.BROADCAST << 8) << 5 | kind, 19)
        block[21:35] = first
        block[35] = 1  # radios must register
        block[40:54] = ch.system.bits()
        block[56:] = coding.int_bits(second, 24)
        return block

    for system, channel in ch.neighbours:
        block = announcement(link.ADJACENT_SITE, system.bits(), 0b11 << 22 | channel)
        out.append(_data_burst(link.CSBK, _checked(block, "csbk"), ch))
    if ch.own_control:
        pair = [*ch.own_control, link.ControlChannel(0, 0, False)][:2]
        colours = pair[0].colour_code << 4 | pair[1].colour_code
        first = colours << 2 | (not pair[0].active) << 1 | (not pair[1].active)
        numbers = pair[0].channel << 12 | pair[1].channel
        block = announcement(link.CONTROL_CHANNELS, coding.int_bits(first, 14), numbers)
        out.append(_data_burst(link.CSBK, _checked(block, "csbk"), ch))
    for channel in ch.grants:
        out.append(_data_burst(link.CSBK, _checked(_grant(channel, 1, r), "csbk"), ch))
    for channel, down in ch.absolute:
        block = _grant(link.FOLLOWS, 1, r)
        block[0] = 0
        out.append(_data_burst(link.MBC, _checked(block, "mbc"), ch))
        out.append(second_block(GROUP_VOICE, channel, down))
    for channel, down in ch.plan:
        block = announcement(link.CHANNEL_FREQUENCY, 0, link.FOLLOWS)
        out.append(_data_burst(link.MBC, _checked(block, "mbc"), ch))
        out.append(second_block(link.BROADCAST, channel, down))
    return out


def _grant(channel: int, slot: int, r: np.random.Generator) -> np.ndarray:
    """A block that sends radios to a channel. Who is sent there is random bits."""
    block = r.integers(0, 2, 80).astype(np.uint8)
    block[:29] = coding.int_bits(((1 << 7 | GROUP_VOICE) << 8) << 13 | channel << 1 | slot - 1, 29)
    return block


def _voice_call(
    ch: Channel, encrypted: bool, r: np.random.Generator, superframes: int = SUPERFRAMES
) -> list[np.ndarray]:
    """The bursts of one call in one slot, 60 ms apart."""
    lc = r.integers(0, 2, 72).astype(np.uint8)
    lc[:8] = 0  # group call
    lc[8:16] = coding.int_bits(ch.fid, 8)
    lc[16:24] = coding.int_bits(0x40 if encrypted else 0, 8)

    def with_lc(name, kind):
        block = np.concatenate([lc, coding.rs_parity(lc, name)])
        return _data_burst(kind, coding.bptc_encode(block), ch)

    bursts = [with_lc("header", link.VOICE_HEADER)] * 2
    if encrypted:
        info = r.integers(0, 2, 80).astype(np.uint8)
        info[:16] = coding.int_bits(SAMPLE_ALGORITHM << 8 | ch.fid, 16)
        bursts.append(_data_burst(link.PI, _checked(info, "pi"), ch))
    fragments = coding.embedded_lc_encode(lc).reshape(4, 32)
    sync = coding.int_bits(link.SYNC_WORDS[ch.mode] ^ 0xAAAAAAAAAAAA, 48)
    for frame in range(superframes):
        middles = [sync]
        for lcss, part in zip((1, 3, 3, 2, 0), (*fragments, np.zeros(32, np.uint8)), strict=True):
            emb = coding.QR.encode(ch.colour << 3 | lcss)
            middles.append(np.concatenate([emb[:8], part, emb[8:]]))
        for i, middle in enumerate(middles):
            speech = r.integers(0, 2, 216).astype(np.uint8)
            if ch.speech:
                given = ch.speech[(6 * frame + i) % len(ch.speech)]
                speech = np.unpackbits(np.frombuffer(given, np.uint8))
            bursts.append(np.concatenate([speech[:108], middle, speech[108:]]))
    bursts.append(with_lc("terminator", link.TERMINATOR))
    return bursts


def _at_their_time(ch: Channel, slot: int, out: list, r: np.random.Generator) -> None:
    """Put calls and grants with a time of their own over what the slot carries."""

    def put(second: float, bursts: list) -> None:
        at = round(second / BURST_S)
        room = max(0, len(out) - at)
        out[at : at + len(bursts)] = bursts[:room]

    for where, first, last in ch.calls_at:
        if where == slot:
            superframes = max(1, round((last - first) / (6 * BURST_S)))
            put(first, _voice_call(ch, False, r, superframes))
    for where, second, given in ch.given_at:
        if where == slot:
            put(second, [_data_burst(kind, payload, ch) for kind, payload in given])
    if "control" in ch.slots and ch.slots[slot - 1] == "control":
        for second, channel, granted in ch.grants_at:
            block = _data_burst(link.CSBK, _checked(_grant(channel, granted, r), "csbk"), ch)
            put(second, [block, block])  # sent twice: nobody acknowledges it


def _slot_bursts(ch: Channel, slot: int, count: int, r: np.random.Generator) -> list:
    """`count` bursts for one slot. None means the transmitter is off."""
    use = ch.slots[slot - 1]
    out: list = []
    quiet = None
    if ch.mode == "repeater":
        quiet = _data_burst(link.IDLE, coding.bptc_encode(r.integers(0, 2, 96, np.uint8)), ch)
    while len(out) < count:
        if use in ("voice", "encrypted"):
            out += [*_voice_call(ch, use == "encrypted", r), *[quiet] * 4]
        elif use == "data":
            header = _checked(r.integers(0, 2, 80, np.uint8), "data")
            out.append(_data_burst(link.DATA_HEADER, header, ch))
            out += [_data_burst(7, r.integers(0, 2, 196, np.uint8), ch) for _ in range(6)]
            out += [quiet] * 3
        elif use == "control":
            out += _control_blocks(ch, r)
        else:
            out.append(quiet)
    out = out[:count]
    _at_their_time(ch, slot, out, r)
    return out


def _cach(ch: Channel, count: int, r: np.random.Generator) -> np.ndarray:
    """24 bits before every burst: slot number and the Short LC in quarters."""
    info = np.zeros(28, np.uint8)
    if ch.system:
        control = "control" in ch.slots
        info[:4] = coding.int_bits(link.SYS_PARMS if control else link.PAYLOAD_PARMS, 4)
        info[4:18] = ch.system.bits()
    else:
        info[3] = 1  # activity update
        info[4:] = r.integers(0, 2, 24)
    parts = coding.short_lc_encode(info).reshape(4, 17)
    out = np.empty((count, 24), np.uint8)
    for i in range(count):
        tact = coding.TACT.encode((i % 2) << 2 | (1, 3, 3, 2)[i % 4])
        out[i] = np.concatenate([tact, parts[i % 4]])[coding.CACH_ORDER]
    return out


def symbols(ch: Channel, seconds: float, seed: int = 1) -> tuple[np.ndarray, np.ndarray]:
    """Symbol levels (±1, ±3) and whether the transmitter is on, 144 per slot."""
    r = np.random.default_rng(seed)
    count = max(4, math.ceil(seconds / 0.03))
    bits = np.zeros((count, 288), np.uint8)
    on = np.zeros((count, 144), bool)
    for slot in (0, 1):
        for i, burst in enumerate(_slot_bursts(ch, slot + 1, len(range(slot, count, 2)), r)):
            if burst is not None:
                bits[2 * i + slot, 24:] = burst
                on[2 * i + slot, 12:] = True
    if ch.mode == "repeater":
        bits[:, :24] = _cach(ch, count, r)
        on[:] = True
    pairs = bits.reshape(-1, 2)
    return (1 - 2.0 * pairs[:, 0]) * (1 + 2 * pairs[:, 1]), on.ravel()


def baseband(ch: Channel, seconds: float, seed: int = 1) -> np.ndarray:
    """Unit-amplitude FM at 48 kS/s."""
    if not 0 < seconds <= MAX_SECONDS:
        raise ValueError(f"the length must be 0-{MAX_SECONDS:g} seconds")
    levels, on = symbols(ch, seconds, seed)
    length = round(seconds * BASE_RATE)
    impulses = np.zeros(len(levels) * BASE_SPS)
    impulses[::BASE_SPS] = levels
    hz = np.convolve(impulses, _matched_filter(BASE_RATE), mode="same") * (648 * BASE_SPS)
    iq = np.exp((2j * np.pi / BASE_RATE) * np.cumsum(hz[:length]))
    if on.all():
        return iq
    # A radio reaches full power in the guard time, before the first symbol of its burst.
    early = np.convolve(on, np.ones(5), mode="same") > 0
    envelope = np.convolve(np.repeat(early, BASE_SPS).astype(float), np.ones(20) / 20, mode="same")
    return iq * envelope[:length]


def scene(
    channels: list[Channel],
    centre_hz: float,
    rate: float,
    seconds: float = 2.0,
    snr_db: float = 25.0,
    seed: int = 1,
) -> np.ndarray:
    """All channels in one recording. The SNR is that of a 0 dB channel in 12.5 kHz."""
    if not 48_000 <= rate <= MAX_RATE:
        raise ValueError("the rate must be 48 kS/s to 20 MS/s")
    n = round(seconds * rate)
    if n > MAX_SAMPLES:
        raise ValueError("too many samples: shorten the recording or lower the rate")
    spectrum = np.zeros(n, complex)
    for i, ch in enumerate(channels):
        offset = ch.freq_hz - centre_hz
        if abs(offset) > rate / 2 - 6_250:
            raise ValueError("every 12.5 kHz channel must fit in the recording")
        base = np.fft.fft(baseband(ch, seconds, seed + i))
        half = min(len(base), n) // 2
        at = round(offset * n / rate)
        gain = 10 ** (ch.level_db / 20) * n / len(base)
        spectrum[np.arange(at, at + half) % n] += base[:half] * gain
        spectrum[np.arange(at - half, at) % n] += base[-half:] * gain
    x = np.fft.ifft(spectrum)
    r = np.random.default_rng(seed)
    sigma = math.sqrt(10 ** (-snr_db / 10) * rate / 12_500 / 2)
    x += sigma * (r.normal(size=n) + 1j * r.normal(size=n))
    return (x / np.abs(x).max()).astype(np.complex64)
