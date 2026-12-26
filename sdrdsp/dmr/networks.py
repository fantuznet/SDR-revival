"""Find every DMR channel in a wideband recording and describe each one.

One radio sees 2 to 20 MHz at once, so one short recording can hold all the
DMR repeaters of a band slice. sdrdsp.iqscan finds the narrow signals and cuts
them out, and each goes to the single-channel decoder.

Budgets: MAX_SECONDS and MAX_SAMPLES of the recording, MAX_CHANNELS signals
(strongest first). Memory follows the block size, not the file size.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from .. import iqscan
from . import decoder

DEFAULT_CHANNELS = 32
MAX_CHANNELS = iqscan.MAX_SIGNALS
MAX_SECONDS = decoder.MAX_SECONDS
MAX_SAMPLES = 80_000_000
NOTHING = (
    "No DMR found. Many repeaters transmit only while somebody talks: record 2 to 4 seconds "
    "while they are busy, and check the frequency and the gain."
)


def _group(channels: list[dict]) -> list[dict]:
    """Tier III channels of the same network, by its size class and number."""
    nets: dict[tuple, dict] = {}
    heard = set()
    for ch in channels:
        code = ch["system"]
        if code is None:
            continue
        heard.add(tuple(code.values()))
        net = nets.setdefault(
            (code["model"], code["net"]),
            {"model": code["model"], "net": code["net"], "sites": set(), "channels": [],
             "control_channels": [], "neighbours": {}, "plan": {}, "granted": Counter()},
        )  # fmt: skip
        net["sites"].add(code["site"])
        net["channels"].append(ch["frequency_hz"])
        if ch["control_channel"]:
            net["control_channels"].append(ch["frequency_hz"])
        net["neighbours"] |= {(n["model"], n["net"], n["site"]): n for n in ch["neighbours"]}
        net["plan"] |= {c["channel"]: c["frequency_hz"] for c in ch["channel_plan"]}
        net["granted"].update({g["channel"]: g["times"] for g in ch["granted"]})
    out = []
    for _, net in sorted(nets.items()):
        plan = net.pop("plan")
        near = [
            {**n, "frequency_hz": plan.get(n["channel"]), "heard": where in heard}
            for where, n in sorted(net["neighbours"].items())
        ]
        granted = [
            {"channel": channel, "times": n, "frequency_hz": plan.get(channel)}
            for channel, n in sorted(net["granted"].items())
        ]
        out.append({**net, "sites": sorted(net["sites"]), "neighbours": near, "granted": granted})
    return out


def _survey(f, count: int, bps: int, datatype: str, rate: float, centre: float, limit: int) -> dict:
    """Scan `count` samples from the current position of a seekable file."""
    if count < 0.1 * rate:
        raise ValueError("Need at least 0.1 s of IQ; 2 to 4 s shows how busy a channel is")
    start = f.tell()
    power, bin_hz, constant = iqscan.spectrum(f, start, count, bps, datatype, rate)
    found = iqscan.signals(power, bin_hz)
    offsets = [offset for offset, _ in found[:limit]]
    channels = []
    if offsets:
        iq, out_rate, exact = iqscan.extract(f, start, count, datatype, rate, offsets, constant)
        for x, offset, (_, level) in zip(iq, exact, found, strict=False):
            ch = decoder.decode(x, out_rate)
            if ch is not None:
                offset += ch.pop("offset_hz")
                freq = round(centre - offset if ch["iq_swapped"] else centre + offset)
                channels.append({"frequency_hz": freq, "level_db": round(level, 1), **ch})
    channels.sort(key=lambda ch: ch["frequency_hz"])
    return {
        "source": "recording",
        "centre_hz": centre,
        "rate": rate,
        "seconds": round(count / rate, 3),
        "signals": min(len(found), MAX_CHANNELS),
        "examined": len(offsets),
        "capped": len(found) > limit,
        "dmr_channels": len(channels),
        "channels": channels,
        "networks": _group(channels),
        "note": "" if channels else NOTHING,
    }


def survey(path: str | Path, max_channels: int = DEFAULT_CHANNELS) -> dict:
    """Scan a bounded prefix of one regular SigMF IQ pair."""
    if not 1 <= max_channels <= MAX_CHANNELS:
        raise ValueError(f"Choose 1 to {MAX_CHANNELS} channels")
    try:
        with iqscan.open_pair(path) as (mf, data, size):
            datatype, rate, centre = iqscan.read_metadata(mf)
            total = iqscan.sample_count(size, datatype)
            count = min(total, int(MAX_SECONDS * rate), MAX_SAMPLES)
            bps = size // max(1, total)
            return _survey(data, count, bps, datatype, rate, centre, max_channels)
    except OSError:
        raise ValueError("Cannot open or read this SigMF pair safely") from None
