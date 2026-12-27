"""Read one TETRAPOL carrier from IQ samples: whose it is and how it is used.

The receiver takes the carrier to bits (phy.py), finds its frames and the scrambling code,
and tells a control channel from a traffic channel: a control channel names its cell, a
traffic channel carries voice, or repeats one and the same frame while it is at rest.
On a control channel it reads what the cell says to all radios: network, cell, location area,
the cells next door. It counts how full the channel is and notes which channels radios are
sent to and whether the call is marked as encrypted (link.py).

Of a traffic channel nothing is read. Its frames are counted, and the speech in them never
leaves the decoder (coding.py). The numbers of radios and groups are not looked at anywhere.

Budgets: at most MAX_SECONDS of a recording, worked on in pieces of PIECE_S seconds.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from .. import fastfft
from . import coding, link, phy

MAX_SECONDS = 120.0
PIECE_S = 10.0
CODE_FRAMES = 40  # frames that decide the scrambling code
FIRST_FRAMES = 12  # and as many that are enough where the signal is good
MIN_MARGIN = 0.02  # by how much the best code must beat the next: noise gives 0.005
MIN_FRAMES = 8
MIN_READ = 0.3  # share of frames whose check fits: noise gives 0.08
STEADY = 0.5  # what is left of a frame when all are averaged: of frames that differ, a third
STEADY_FIT = 0.95  # the average of a repeated frame has few errors, or is no TETRAPOL
SAME_STEPS = 0.95  # of a carrier that repeats a frame, this share of bits comes again
SURE_READ, SURE_MARGIN = 0.8, 0.1  # no need to try another place
DMR_FRAMES = 3  # 60 ms: a DMR channel at rest repeats its two bursts after so many frames
DMR_AGAIN, DMR_NEXT = 0.8, 0.7  # bits that come again then, and at most from frame to frame
CONTROL, TRAFFIC, OTHER = "control", "traffic", "data"
NO_CELL_FRAMES = 110  # a cell names itself in every 100 frames: with these read, it is none


@dataclass
class _Heard:
    """What the pieces of one carrier gave, added up."""

    offsets: list[float] = field(default_factory=list)
    quality: list[float] = field(default_factory=list)
    kinds: Counter = field(default_factory=Counter)
    codes: Counter = field(default_factory=Counter)
    ways: Counter = field(default_factory=Counter)
    infos: list[link.SystemInfo] = field(default_factory=list)
    near: dict[int, link.Neighbour] = field(default_factory=dict)
    own: dict[int, link.OwnChannel] = field(default_factory=dict)
    grants: Counter = field(default_factory=Counter)
    rest: int = 0  # frames that only repeat the ones before
    repeats: list[bool] = field(default_factory=list)  # whether a stretch comes again every 20 ms
    used: int = 0  # blocks of the signalling channel with a message
    idle: int = 0  # and with a filler


def coarse_offset(spec: np.ndarray, rate: float, near_hz: float, search_hz: float) -> float:
    """The middle of the strongest 8 kHz within +-search_hz of a place, from an FFT."""
    n = len(spec)
    hz = rate / n
    width = max(1, round(8_000 / hz))
    bins = np.arange(round((near_hz - search_hz) / hz), round((near_hz + search_hz) / hz) + 1)
    wide = np.arange(bins[0] - width, bins[-1] + width + 1)
    power = np.abs(spec[wide % n]) ** 2
    total = np.concatenate([[0.0], np.cumsum(power)])
    box = total[width:] - total[:-width]  # box[i] = sum of power[i : i + width]
    first = bins - width // 2 - wide[0]
    best = int(bins[int(np.argmax(box[first]))])
    part = np.arange(best - width // 2, best - width // 2 + width)
    weight = np.abs(spec[part % n]) ** 2
    return float(np.sum(weight * part) / max(float(np.sum(weight)), 1e-30) * hz)


def _control(kind: np.ndarray, bits: np.ndarray, heard: _Heard) -> None:
    """Read a run of frames of a control channel."""
    rows: list[np.ndarray | None] = [
        b if k == coding.DATA else None for k, b in zip(kind, bits, strict=True)
    ]
    starts: Counter = Counter()  # the number of the first frame in the round of 200
    for m in link.messages(rows):
        content = link.Broadcasts().push(m) if m.blocks == 4 else None
        info = link.SystemInfo.parse(content) if content else None
        if info:
            heard.infos.append(info)
            starts[(100 * info.second_half - m.first) % link.SUPERFRAME] += 1
    if not starts:
        return
    start = starts.most_common(1)[0][0]
    paging = heard.infos[-1].second_paging
    # Only the frames that carry signalling go on. Those that call radios stay closed.
    mine = [
        row
        for i, row in enumerate(rows)
        if link.channel_of((start + i) % link.SUPERFRAME, paging) == "signalling"
    ]
    broadcasts = link.Broadcasts()
    for m in link.messages(mine):
        if m.idle:
            heard.idle += m.blocks
            continue
        if not m.whole:
            continue
        heard.used += m.blocks
        if content := broadcasts.push(m):
            for cell in link.neighbours(content) or ():
                heard.near[cell.channel] = cell
            for own in link.own_channels(content):
                heard.own[own.channel] = own
        if sent := link.grant(m):
            heard.grants[sent] += 1


def _read(places: list[phy.Frames]) -> tuple[phy.Frames, int, np.ndarray, np.ndarray] | None:
    """(frames, scrambling code, kinds, bits) of the place in a stretch that reads best."""
    best, found = 0.0, None
    for run in places:
        coded = coding.coded_soft(run.soft)
        mean = coded.mean(axis=0, keepdims=True)
        # One frame again and again: chance would read it a hundred times, so it must fit well.
        steady = np.abs(mean).sum() > STEADY * np.abs(coded).sum() / max(1, len(coded))
        for many in (1,) if steady else (FIRST_FRAMES, CODE_FRAMES):
            middle = max(0, (len(coded) - many) // 2)
            code, margin, fit = coding.find_scramble(
                mean if steady else coded[middle : middle + many]
            )
            if margin > SURE_MARGIN:
                break
        if margin < MIN_MARGIN or (steady and fit < STEADY_FIT):
            continue
        kind, data = coding.decode_frames(coded, code)
        share = float(np.mean(kind != coding.BROKEN))
        if share < SURE_READ and _is_dmr(run.soft.ravel()):
            continue
        if len(kind) >= MIN_FRAMES and share >= MIN_READ and share * margin > best:
            best, found = share * margin, (run, code, kind, data)
            if share > SURE_READ and margin > SURE_MARGIN:
                break
    return found


def _at_rest(kind: np.ndarray, bits: np.ndarray) -> int:
    """How many frames are the one that the channel repeats, 0 if it does not repeat one."""
    data = bits[kind == coding.DATA]
    if len(data) < MIN_FRAMES:
        return 0
    same = (data[1:] == data[:-1]).all(axis=1)
    return int(same.sum()) + 1 if same.mean() > 0.5 else 0


def _again(soft: np.ndarray, frames: int = 1) -> float:
    """The share of bits that come again after so many frames, whatever they say. 0 when
    the stretch is too short to tell."""
    steps, later = soft[1:] * soft[:-1] < 0, frames * phy.FRAME_BITS
    again = steps[later:] == steps[:-later]
    return float(again.mean()) if len(again) >= MIN_FRAMES * phy.FRAME_BITS else 0.0


def _repeats(soft: np.ndarray) -> bool:
    return _again(soft) >= SAME_STEPS


def _is_dmr(soft: np.ndarray) -> bool:
    """A DMR channel at rest sends the same 60 ms for ever. Cut into frames of 20 ms these are
    three different ones, and one of three fits by chance far more often than MIN_READ expects
    of noise. The traffic of a TETRAPOL carrier comes again by two thirds at the most."""
    return _again(soft, DMR_FRAMES) >= DMR_AGAIN and _again(soft) < DMR_NEXT


def _piece(x: np.ndarray, heard: _Heard) -> None:
    """One stretch of a channel at 64 kS/s."""
    bits = phy.demodulate(x)
    heard.offsets += bits.offsets_hz
    heard.quality += bits.quality
    heard.repeats += [_repeats(bits.soft[start:end]) for start, end in bits.runs]
    for places in phy.find_frames(bits):
        if (read := _read(places)) is None:
            continue
        run, code, kind, data = read
        good = int(np.sum(kind != coding.BROKEN))
        heard.kinds.update(kind.tolist())
        heard.codes[code] += good
        heard.ways[run.direction] += good
        rest = _at_rest(kind, data)
        heard.rest += rest
        talk = np.sum(kind == coding.VOICE) >= np.sum(kind == coding.DATA)
        if not rest and not talk and run.direction == phy.DOWN:
            _control(kind, data, heard)


def _cell(infos: list[link.SystemInfo]) -> tuple[dict | None, dict | None]:
    """(network, cell) as most of the messages say."""
    if not infos:
        return None, None
    connected = [i for i in infos if i.connected]
    plain = Counter(
        link.SystemInfo(False, **{k: v for k, v in vars(i).items() if k != "second_half"})
        for i in connected or infos
    )
    i = plain.most_common(1)[0][0]
    cell = {
        "connected": i.connected,
        "location_area": i.location_area,
        "base_network": i.base_network,
        "switch": i.switch,
        "station": i.station,
        "simulcast": i.simulcast,
        "min_level_dbm": i.min_level_dbm,
        "up_scrambling_code": i.up_scrambling,
    }
    if not i.connected:
        return None, cell
    return {"country_code": i.country, "network": i.network, "version": i.version}, cell


def _encryption(grants: list[dict]) -> str:
    """What the calls the cell set up say about themselves, in words."""
    closed = sum(g["encrypted"] for g in grants)
    clear = sum(g["clear"] for g in grants)
    if not closed + clear:
        return "unknown: no call was set up while listening"
    if not clear:
        return "encrypted: every call set up while listening is marked so"
    if not closed:
        return "clear: no call set up while listening is marked as encrypted"
    return "mixed: some calls are marked as encrypted"


def _granted(grants: Counter) -> list[dict]:
    rows: dict[tuple[int, int], dict] = {}
    for g, times in sorted(grants.items(), key=lambda i: (i[0].channel, i[0].scrambling)):
        row = rows.setdefault(
            (g.channel, g.scrambling),
            {"channel": g.channel, "scrambling_code": g.scrambling, "times": 0,
             "encrypted": 0, "clear": 0},
        )  # fmt: skip
        row["times"] += times
        if g.encrypted is not None:
            row["encrypted" if g.encrypted else "clear"] += times
    return list(rows.values())


def describe(heard: _Heard, seconds: float) -> dict:
    """The report of a carrier, without its frequency."""
    frames = sum(heard.kinds.values())
    voice, data = heard.kinds[coding.VOICE], heard.kinds[coding.DATA]
    report: dict = {
        "seconds": round(seconds, 3),
        "modulation_quality": round(float(np.median(heard.quality)), 3) if heard.quality else 0.0,
        "tetrapol": frames > 0,
        "frames": frames,
        "frames_read": voice + data,
    }
    if not frames:
        report["note"] = "no TETRAPOL carrier found here"
        if heard.repeats and all(heard.repeats):
            report["repeats"] = True
            report["note"] = (
                "repeats 160 bits that are no known TETRAPOL frame: another system, or "
            )
            report["note"] += "a channel at rest"
        return report
    network, cell = _cell(heard.infos)
    signals = data > voice and not heard.rest
    kind = CONTROL if cell or signals else TRAFFIC
    if signals and not cell and voice + data >= max(NO_CELL_FRAMES, 0.95 * frames):
        kind = OTHER
    on_air = min(1.0, frames * phy.FRAME_S / seconds)
    report |= {
        "kind": kind,
        "direction": heard.ways.most_common(1)[0][0],
        "scrambling_code": heard.codes.most_common(1)[0][0],
        "on_air_share": round(on_air, 3),
        "voice_share": round(voice / max(1, voice + data), 3),
        "network": network,
        "cell": cell,
    }
    if cell:
        report["neighbours"] = [vars(n) for _, n in sorted(heard.near.items())]
        report["own_channels"] = [
            {"channel": o.channel, "scrambling_code": o.scrambling, "use": o.use}
            for _, o in sorted(heard.own.items())
        ]
        report["granted"] = _granted(heard.grants)
        blocks = heard.used + heard.idle
        report["signalling_share"] = round(heard.used / blocks, 3) if blocks else None
        report["encryption"] = _encryption(report["granted"])
    elif kind == TRAFFIC:
        # Frames that do not repeat: somebody has the channel.
        report["used_share"] = round(on_air * (1 - heard.rest / max(1, voice + data)), 3)
    elif kind == OTHER:
        report["note"] = "signalling or data without a cell's name: a channel some cell keeps"
    else:
        report["note"] = "data frames, but too few or too weak to read a cell's name"
    return report


def decode_iq(
    x: np.ndarray,
    rate: float,
    centre_hz: float = 0.0,
    offset_hz: float | None = None,
    search_hz: float = 12_000.0,
) -> dict:
    """Describe the carrier at offset_hz from the centre. None: the strongest one near it."""
    if rate < 2 * phy.KEEP_HZ:
        raise ValueError(f"TETRAPOL needs at least {2 * phy.KEEP_HZ / 1000:g} kS/s")
    x = np.asarray(x)[: int(MAX_SECONDS * rate)]
    if len(x) < 0.2 * rate:
        raise ValueError("record at least 0.2 s")
    probe = fastfft.fft(x[: int(min(len(x), PIECE_S * rate))])
    if offset_hz is None:
        offset_hz = coarse_offset(probe, rate, 0.0, search_hz)
    heard = _Heard()
    step = int(PIECE_S * rate)
    pieces = max(1, round(len(x) / step))
    for i in range(pieces):
        spec = probe
        if pieces > 1:
            spec = fastfft.fft(x[i * step : len(x) if i == pieces - 1 else (i + 1) * step])
        _piece(phy.channel(spec, rate, offset_hz), heard)
    return finish(heard, len(x) / rate, centre_hz, offset_hz)


def decode_channel(spec: np.ndarray, rate: float, centre_hz: float, offset_hz: float) -> dict:
    """Describe a carrier from the FFT of a whole recording (one FFT, many channels)."""
    heard = _Heard()
    _piece(phy.channel(spec, rate, offset_hz), heard)
    return finish(heard, len(spec) / rate, centre_hz, offset_hz)


def finish(heard: _Heard, seconds: float, centre_hz: float, offset_hz: float) -> dict:
    error = float(np.median(heard.offsets)) if heard.offsets else 0.0
    return {
        "frequency_hz": centre_hz + offset_hz + error,
        "offset_hz": offset_hz + error,
        **describe(heard, seconds),
    }


def decode_recording(meta_path, offset_hz: float | None = None, search_hz: float = 12_000.0):
    from .. import sigmf_io

    meta = sigmf_io.read_meta(meta_path)
    rate = float(meta["sample_rate"])
    x = sigmf_io.read_samples(meta_path, 0, int(MAX_SECONDS * rate))
    out = decode_iq(x, rate, float(meta["frequency"] or 0), offset_hz, search_hz)
    out["recording"] = str(meta_path)
    return out
