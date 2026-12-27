"""Read one DMR channel in depth: who runs it, how busy it is, what is encrypted.

The sync check in `receiver` proves that a channel is DMR. This follows the
30 ms slot grid through every burst:

* the CACH before each burst of a repeater numbers the two slots and carries
  the Short LC, four bursts at a time, with the Tier III system identity;
* slot types and embedded signalling say what each slot carries;
* control blocks, voice headers and embedded link control say who made the
  equipment and whether a call is flagged as encrypted;
* announcements of a Tier III control channel name the neighbour sites and
  the frequencies behind the network's channel numbers, and its grants say
  which of these channels it uses, and when. With the times at which the
  slots of a Tier III traffic channel are in use, a number can be matched to
  a carrier although the site never sends its frequency (sdrbox does that).

Speech frames, user data and addresses are never extracted (see `link`).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace

import numpy as np

from . import coding, link
from .receiver import MIN_SYNCS, SLOT, SPS, SYMBOL_RATE, _discriminator

MAX_SECONDS = 4.0
SYNC_AT = 66  # symbols from the start of the CACH to the sync word
MAX_GAP = 13  # slots; two calls at once still sync every 12 slots or less
EDGE_SLOTS = 6  # slots read beyond the first and last sync
SYNC_MATCH = 0.85  # normalised correlation of a slot's middle with a sync word
SHORT_LC_VOTES = 3  # readings of a vendor's Short LC (8-bit check) before it counts
MAX_NEIGHBOURS = 64
MAX_PLAN = 128  # channels
MAX_TIMES = 64  # grants, and stretches of use per slot, that a result times
SAME_CALL_S = 0.25  # a slot that pauses for less is in use all along

# Bit ranges in a 288-bit slot.
INFO = np.r_[24:122, 190:288]
SLOT_TYPE = np.r_[122:132, 180:190]
EMB = np.r_[132:140, 172:180]
EMBEDDED = slice(140, 172)


def _symbol_means(hz: np.ndarray, count: int) -> tuple[np.ndarray, np.ndarray]:
    """Mean and variance of the `count` symbols from every sample on, SPS samples apart."""

    def mean(x):
        total = np.zeros(len(x) + SPS)
        for k in range(SPS):
            np.cumsum(x[k::SPS], out=total[SPS + k :: SPS])
        return (total[count * SPS :] - total[: len(x) - (count - 1) * SPS]) / count

    centre = mean(hz)
    return centre, mean(hz**2) - centre**2


def _hits(
    hz: np.ndarray, pattern: np.ndarray, mean: np.ndarray, variance: np.ndarray
) -> list[tuple[int, float, float]]:
    """(sample, level, frequency offset) of every sync word, either polarity."""
    n = len(pattern)
    p = pattern - pattern.mean()
    level = np.empty(len(mean))
    for k in range(SPS):  # one timing phase at a time: a symbol is SPS samples
        level[k::SPS] = np.correlate(hz[k::SPS], p, "valid")
    level /= p @ p
    centre = mean - pattern.mean() * level
    error = np.sqrt(np.maximum(variance - level**2 * (p @ p) / n, 0))
    size = np.abs(level)
    good = (size > 1250) & (size < 2700) & (np.abs(centre) < 2500) & (error < size / 3)
    quality = np.where(good, 1 - error / np.maximum(size, 1), 0)
    near = np.lib.stride_tricks.sliding_window_view(np.pad(quality, SPS), 2 * SPS + 1)
    peaks = np.flatnonzero(good)
    peaks = peaks[np.argmax(near[peaks], axis=1) == SPS]
    return [(int(i), float(size[i]), float(centre[i])) for i in peaks]


def _runs(hits: list) -> list[list[tuple]]:
    """Group hits that stay on one 30 ms grid without a long gap."""
    runs: list[list] = []
    for hit in hits:
        for run in runs:
            gap = hit[0] - run[-1][0]
            slots = round(gap / SLOT)
            if 1 <= slots <= MAX_GAP and abs(gap - slots * SLOT) <= 4:
                run.append(hit)
                break
        else:
            runs.append([hit])
    return [run for run in runs if len(run) >= MIN_SYNCS]


def _soft_slots(hz: np.ndarray, run: list) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Soft symbols (nominally ±1, ±3) of consecutive slots, their slot numbers, and when
    each was on the air, in seconds."""
    at = np.array([h[0] for h in run], float)
    number = np.concatenate([[0], np.cumsum(np.rint(np.diff(at) / SLOT))])
    slots = np.arange(-EDGE_SLOTS, number[-1] + EDGE_SLOTS + 1)
    start = np.interp(slots, number, at)
    start += np.minimum(slots, 0) * SLOT + np.maximum(slots - number[-1], 0) * SLOT
    inside = (start >= SYNC_AT * SPS) & (start + 78 * SPS < len(hz))
    slots, start = slots[inside], start[inside]
    x = start[:, None] + (np.arange(144) - SYNC_AT) * SPS
    values = np.interp(x.ravel(), np.arange(len(hz)), hz).reshape(x.shape)
    level = np.interp(slots, number, [h[1] for h in run])
    centre = np.interp(slots, number, [h[2] for h in run])
    soft = 3 * (values - centre[:, None]) / level[:, None]
    return soft, slots.astype(int), start / (SYMBOL_RATE * SPS)


class _Reading:
    """Evidence gathered over all runs of one channel."""

    def __init__(self):
        self.colours: Counter = Counter()
        self.systems: Counter = Counter()
        self.control: Counter = Counter()
        self.makers: Counter = Counter()
        self.algorithms: Counter = Counter()
        self.short_lc: Counter = Counter()
        self.trunking: Counter = Counter()
        self.neighbours: dict = {}  # (announcing system, system) -> Neighbour, newest
        self.plan: dict = {}  # (announcing system, channel) -> (downlink, uplink), newest
        self.granted: Counter = Counter()  # channel number -> grants
        self.grant_times: list = []  # (seconds, channel number, slot)
        self.own_control: dict = {}  # (announcing system, channel) -> ControlChannel, newest
        self.used: list[list] = [[], []]  # per slot: seconds of every burst of a call
        self.use = [Counter(), Counter()]
        self.privacy = [Counter(), Counter()]  # voice link control: False clear, True flagged
        self.numbered = 0
        self.failed = 0


def _slot_parity(tact: np.ndarray, errors: np.ndarray, slots: np.ndarray) -> int | None:
    """0 or 1 so that (slot number + parity) % 2 is the CACH's channel bit."""
    clean = errors == 0
    votes = 1 - 2 * ((tact[clean] >> 2 & 1) ^ (slots[clean] % 2))
    if len(votes) < 4 or abs(votes.sum()) < 0.6 * len(votes):
        return None
    return int(votes.sum() < 0)


def _read_cach(soft: np.ndarray, slots: np.ndarray, r: _Reading) -> int:
    bits = np.empty((len(soft), 24))
    bits[:, coding.CACH_ORDER] = soft[:, :24]
    tact, errors = coding.TACT.decode(bits[:, :7])
    lcss = tact & 3
    for i in np.flatnonzero(lcss == 1):
        if lcss[i : i + 4].tolist() == [1, 3, 3, 2]:
            info = coding.short_lc_decode((bits[i : i + 4, 7:] > 0).ravel())
            if info is None:
                r.failed += 1
                continue
            lc = link.parse_short_lc(info)
            r.short_lc[lc["opcode"]] += 1
            if "system" in lc:
                r.systems[lc["system"]] += 1
    parity = _slot_parity(tact, errors, slots)
    if parity is None:
        return 0
    r.numbered += 1
    return parity


def _note_grant(channel: int, slot: int, when: float, r: _Reading) -> None:
    r.granted[channel] += 1
    if len(r.grant_times) < MAX_TIMES:
        r.grant_times.append((round(float(when), 2), channel, slot))


def _note_control(block: np.ndarray, when: float, r: _Reading) -> dict:
    c = link.parse_csbk(block)
    r.control[c["kind"]] += 1
    r.makers[c["fid"]] += 1
    if c["trunking"]:
        r.trunking[c["trunking"]] += 1
    if c.get("granted"):
        _note_grant(c["granted"], c["slot"], when, r)
    if "system" in c:
        r.systems[c["system"]] += 2  # a 16-bit check, against 8 in the Short LC
    if "neighbour" in c and len(r.neighbours) < MAX_NEIGHBOURS:
        r.neighbours[c["system"], c["neighbour"].system] = c["neighbour"]
    for own in c.get("control_channels", ()):
        if len(r.own_control) < MAX_NEIGHBOURS:
            r.own_control[c["system"], own.channel] = own
    return c


def _note_channel(channel: tuple[int, int, int], first: tuple[dict, float], r: _Reading) -> None:
    """A second block: the number and frequency of what the first one was about."""
    c, when = first
    number, system = channel[0], c.get("system")  # a grant does not name its system
    if len(r.plan) < MAX_PLAN:
        r.plan[system, number] = channel[1:]
    if "slot" in c:
        _note_grant(number, c["slot"], when, r)
    elif near := c.get("neighbour"):
        r.neighbours[system, near.system] = replace(near, channel=number)


def _read_blocks(
    kinds: np.ndarray,
    hard: np.ndarray,
    index: np.ndarray,
    slots: np.ndarray,
    times: np.ndarray,
    r: _Reading,
) -> None:
    """Check and parse the control, voice header and privacy blocks among data bursts."""
    wanted = np.isin(
        kinds,
        (link.PI, link.VOICE_HEADER, link.TERMINATOR, link.CSBK, link.MBC, link.MBC_NEXT),
    )
    if not wanted.any():
        return
    blocks, clean = coding.bptc_decode(hard[wanted][:, INFO])
    expected: dict = {}  # number of the slot where a second block is due -> the first one
    for kind, slot, at, when, block, ok in zip(
        kinds[wanted], index[wanted], slots[wanted], times[wanted], blocks, clean, strict=True
    ):
        if kind == link.CSBK and ok and coding.crc16_ok(block, "csbk"):
            _note_control(block, when, r)
        elif kind == link.MBC and ok and coding.crc16_ok(block, "mbc"):
            c = _note_control(block, when, r)
            if "channel_follows" in c:
                expected[at + 2] = c, when  # two slots on is the same time slot again
        elif kind == link.MBC_NEXT:
            # Second blocks of other and of longer messages are not looked into.
            first = expected.pop(at, None)
            told = first and ok and coding.crc16_ok(block, "mbc-last")
            if told and (channel := link.parse_channel(block)):
                _note_channel(channel, first, r)
        elif kind == link.PI and ok and coding.crc16_ok(block, "pi"):
            pi = link.parse_pi(block)
            r.algorithms[pi["algorithm"]] += 1
            r.makers[pi["fid"]] += 1
            r.privacy[slot][True] += 1
        elif kind in (link.VOICE_HEADER, link.TERMINATOR) and ok:
            name = "header" if kind == link.VOICE_HEADER else "terminator"
            if coding.rs_ok(block, name):
                _note_lc(block[:72], slot, r)
            else:
                r.failed += 1
        else:
            r.failed += 1


def _note_lc(lc: np.ndarray, slot: int, r: _Reading) -> None:
    call = link.parse_lc(lc)
    if call:
        r.privacy[slot][call["privacy"]] += 1
        r.makers[call["fid"]] += 1


@dataclass
class Bursts:
    """The bursts of one run as hard and soft bits, and what each of them is."""

    soft: np.ndarray  # (n, 288), above zero is 1
    hard: np.ndarray
    data: np.ndarray  # carries a data sync word
    voice: np.ndarray  # carries a voice sync word: the first burst of a superframe
    neither: np.ndarray  # modulated, without a sync word
    types: np.ndarray  # colour code and slot type of a data burst
    type_errors: np.ndarray
    emb: np.ndarray  # embedded signalling: colour code, a flag, place in the link control
    emb_errors: np.ndarray

    def colours(self) -> Counter:
        """Readings of the colour code without an error."""
        out = Counter((self.types[self.data & (self.type_errors <= 1)] >> 4).tolist())
        out += Counter((self.emb[self.neither & (self.emb_errors == 0)] >> 3).tolist())
        return out

    def sort(self, colour: int | None) -> tuple[np.ndarray, np.ndarray]:
        """Which bursts carry a usable slot type, and which are speech without a sync word."""
        data_ok = self.data & (self.type_errors <= 2)
        if colour is None:
            return data_ok, self.neither & (self.emb_errors == 0)
        data_ok &= self.types >> 4 == colour
        return data_ok, self.neither & (self.emb_errors <= 1) & (self.emb >> 3 == colour)


def classify(symbols: np.ndarray, mode: str) -> Bursts:
    """Say what every slot holds, from its 144 soft symbols."""
    soft = np.empty((len(symbols), 288))
    soft[:, 0::2] = np.clip(-symbols, -1, 1)
    soft[:, 1::2] = np.clip(np.abs(symbols) - 2, -1, 1)
    middle = symbols[:, SYNC_AT : SYNC_AT + 24]
    norm = np.linalg.norm(middle, axis=1) * np.sqrt(24)
    match = middle @ link.SYNC[mode] / np.maximum(norm, 1e-9)
    data = match > SYNC_MATCH
    voice = match < -SYNC_MATCH
    # A silent stretch or a bare carrier reads as the all-zero codeword.
    payload = symbols[:, 12:]
    error = np.abs(np.abs(np.abs(payload) - 2) - 1).mean(axis=1)
    modulated = (error < 0.6) & (payload.std(axis=1) > 1)
    return Bursts(
        soft,
        (soft > 0).astype(np.uint8),
        data,
        voice,
        ~data & ~voice & modulated,
        *coding.GOLAY.decode(soft[:, SLOT_TYPE]),
        *coding.QR.decode(soft[:, EMB]),
    )


def _read_run(
    symbols: np.ndarray, slots: np.ndarray, times: np.ndarray, mode: str, r: _Reading
) -> None:
    b = classify(symbols, mode)
    hard, voice, types, emb = b.hard, b.voice, b.types, b.emb
    parity = _read_cach(b.soft, slots, r) if mode == "repeater" else 0
    index = (slots + parity) % 2
    colours = b.colours()
    r.colours += colours
    data_ok, embedded = b.sort(_agreed(colours))

    for i in range(len(slots)):
        if voice[i] or embedded[i]:
            r.use[index[i]]["voice"] += 1
            r.used[index[i]].append(times[i])
        elif data_ok[i]:
            use = link.USE.get(int(types[i]) & 15, "other")
            r.use[index[i]][use] += 1
            if use in ("voice", "data"):
                r.used[index[i]].append(times[i])
        elif mode == "repeater" and 0 <= slots[i] <= slots[-1] - EDGE_SLOTS:
            r.use[index[i]]["unreadable"] += 1
    _read_blocks(
        types[data_ok] & 15, hard[data_ok], index[data_ok], slots[data_ok], times[data_ok], r
    )

    # Embedded link control: four voice bursts of one slot, marked first to last.
    lcss = np.where(embedded, emb & 3, 0)
    for i in np.flatnonzero(lcss == 1):
        if lcss[i : i + 7 : 2].tolist() == [1, 3, 3, 2]:
            lc = coding.embedded_lc_decode(hard[i : i + 7 : 2, EMBEDDED].ravel())
            if lc is None:
                r.failed += 1
            else:
                _note_lc(lc, index[i], r)


def _agreed(votes: Counter) -> int | None:
    """The value at least two readings and 80 % of them agree on."""
    if not votes:
        return None
    value, n = votes.most_common(1)[0]
    return value if n >= 2 and n >= 0.8 * votes.total() else None


def _encryption(clear: int, flagged: int, voice: int) -> str | None:
    if clear and flagged:
        return "mixed"
    if flagged:
        return "encrypted"
    if clear:
        return "clear"
    return "unknown" if voice else None


def _stretches(times: list[float]) -> list[list[float]]:
    """[start, end] of every stretch in which a slot was in use without a pause."""
    out: list[list[float]] = []
    for t in sorted(times):
        if out and t - out[-1][1] <= SAME_CALL_S:
            out[-1][1] = t
        elif len(out) < MAX_TIMES:
            out.append([t, t])
    return [[round(float(a), 2), round(float(b) + 0.03, 2)] for a, b in out]


def _layout(own: link.SystemCode, r: _Reading) -> dict:
    """Neighbour sites and channel frequencies as this network announces them."""
    near = {n.system: n for (by, _), n in r.neighbours.items() if by == own}
    # A grant with a frequency does not say whose it is: its carrier does.
    plan = {channel: pair for (by, channel), pair in r.plan.items() if by in (own, None)}
    return {
        "own_control_channels": [
            {"channel": c.channel, "colour_code": c.colour_code, "active": c.active}
            for (by, _), c in sorted(r.own_control.items(), key=lambda kv: kv[1].channel)
            if by == own
        ],
        "grant_times": [list(g) for g in r.grant_times],
        "neighbours": [
            {**code.describe(), "channel": near[code].channel, "online": near[code].online}
            for code in sorted(near, key=lambda c: (c.model, c.net, c.site))
        ],
        "channel_plan": [
            {"channel": channel, "frequency_hz": down, "uplink_hz": up}
            for channel, (down, up) in sorted(plan.items())
        ],
        "granted": [
            {"channel": channel, "times": n, "frequency_hz": plan.get(channel, (None,))[0]}
            for channel, n in sorted(r.granted.items())[:MAX_PLAN]
        ],
    }


def _trunking(r: _Reading) -> str | None:
    """Name of the vendor's trunking system, if its own signalling was read."""
    votes = Counter(r.trunking)
    for opcode, name in link.SHORT_LC_TRUNKING.items():
        if r.short_lc[opcode] >= SHORT_LC_VOTES:
            votes[name] += 1
    return votes.most_common(1)[0][0] if votes else None


def _describe(mode: str, hits: list, r: _Reading) -> dict:
    out = {
        "mode": mode,
        "mode_text": link.MODES[mode],
        "syncs": len(hits),
        "offset_hz": round(float(np.median([h[2] for h in hits])), 1),
        "colour_code": _agreed(r.colours),
        "system": None,
        "control_channel": False,
        "neighbours": [],
        "channel_plan": [],
        "granted": [],
        "own_control_channels": [],
        "grant_times": [],
        "trunking": None,
        "makers": sorted({m for fid in r.makers if (m := link.manufacturer(fid))}),
        "control": dict(r.control),
        "algorithms": sorted(r.algorithms),
        "failed_checks": r.failed,
        "slots": [],
    }
    if r.systems:
        code, votes = r.systems.most_common(1)[0]
        if votes >= 2:
            out["system"] = code.describe()
            out["control_channel"] = bool(r.short_lc[link.SYS_PARMS] or r.control["aloha"])
            out |= _layout(code, r)
    if mode == "repeater" and not out["system"]:
        out["trunking"] = _trunking(r)
    if mode != "repeater":
        out["type"] = "simplex"
    elif out["system"]:
        out["type"] = "tier3"
    elif r.control["manufacturer"] or out["trunking"]:
        out["type"] = "manufacturer"
    else:
        out["type"] = "conventional"
    # On a direct-mode carrier the sync word itself names the slot.
    names = ["1", "2"] if r.numbered else ["A", "B"]
    if mode.startswith("direct"):
        names = [mode[-1]] * 2
        r.use, r.privacy = ([a + b, Counter()] for a, b in (r.use, r.privacy))
    for name, use, privacy, used in zip(names, r.use, r.privacy, r.used, strict=True):
        readable = use.total() - use["unreadable"]
        if not use.total() or (mode != "repeater" and not readable):
            continue
        busy = use["voice"] + use["data"]
        out["slots"].append(
            {
                "slot": name,
                "bursts": {k: use[k] for k in sorted(use)},
                "traffic_share": round(busy / readable, 3) if readable else None,
                "encryption": _encryption(privacy[False], privacy[True], use["voice"]),
            }
        )
        if out["type"] == "tier3":  # elsewhere nobody hands out channels
            out["slots"][-1]["in_use"] = _stretches(used)
    clear = sum(p[False] for p in r.privacy)
    flagged = sum(p[True] for p in r.privacy)
    out["encryption"] = _encryption(clear, flagged, sum(u["voice"] for u in r.use))
    readable = sum(u.total() - u["unreadable"] for u in r.use)
    busy = sum(u["voice"] + u["data"] for u in r.use)
    total = sum(u.total() for u in r.use)
    out["traffic_share"] = round(busy / readable, 3) if readable else None
    out["readable_share"] = round(readable / total, 3) if total else None
    return out


def _read(hz: np.ndarray) -> dict | None:
    length = len(next(iter(link.SYNC.values())))  # every sync word has 24 symbols
    if len(hz) < length * SPS:
        return None
    mean, variance = _symbol_means(hz, length)
    found = {name: _runs(_hits(hz, p, mean, variance)) for name, p in link.SYNC.items()}
    mode = max(found, key=lambda name: sum(map(len, found[name])))
    if not found[mode]:
        return None
    reading = _Reading()
    for run in found[mode]:
        symbols, slots, times = _soft_slots(hz, run)
        if len(slots):
            _read_run(symbols, slots, times, mode, reading)
    return _describe(mode, [h for run in found[mode] for h in run], reading)


def decode(iq: np.ndarray, rate: float) -> dict | None:
    """Describe the DMR signal in one filtered channel, or None without repeated sync."""
    if not 24_000 <= rate <= 96_000:
        raise ValueError("DMR channel outside analysis limits")
    iq = iq[: int(MAX_SECONDS * rate)]
    if len(iq) < 0.07 * rate:
        return None
    hz = _discriminator(iq, rate)
    out = _read(hz)
    if out and out["colour_code"] is None:
        # With I and Q swapped, data sync looks like voice sync and nothing decodes.
        mirrored = _read(-hz)
        if mirrored and mirrored["colour_code"] is not None:
            return {**mirrored, "offset_hz": -mirrored["offset_hz"], "iq_swapped": True}
    return out and {**out, "iq_swapped": False}
