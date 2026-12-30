"""Amateur FM repeaters: which frequencies carry FM now, and with which CTCSS tone.

A repeater that somebody talks through sends its own tone all the time, and the
repeater lists have it. The frequency and the tone together name the repeater well
enough. Who talks is of no interest here: nothing is recorded and no voice is kept.
A signal without a tone, or on a frequency that no list has, is told as what it is.
"""

from __future__ import annotations

from .. import iqscan

RATE = 32e3
MOST = 24


def read(path, centre: float, t0=None, memory=None) -> dict:
    from ..inventions.trunk_id import identify

    out, plain = [], 0
    with iqscan.open_pair(path) as (mf, f, size):
        datatype, rate, centre = iqscan.read_metadata(mf)
        count = iqscan.sample_count(size, datatype)
        bps = iqscan.sigmf_io.DATATYPES[datatype][0]
        power, bin_hz, constant = iqscan.spectrum(f, 0, count, bps, datatype, rate)
        found = [s for s in iqscan.signals(power, bin_hz) if abs(s[0]) < 0.45 * rate]
        capped = len(found) > MOST
        found = found[:MOST]
        if found:
            iq, got_rate, exact = iqscan.extract(
                f, 0, count, datatype, rate, [off for off, _ in found], constant, RATE
            )
            for x, off, (_, level) in zip(iq, exact, found, strict=True):
                what = identify(x, got_rate)
                if not what["system"].startswith("analogue FM"):
                    continue
                plain += what["ctcss_hz"] is None
                out.append({"frequency_hz": round((centre + off) / 1250) * 1250,
                            "tone": what["ctcss_hz"], "level_db": round(level, 1)})  # fmt: skip
    return {"senders": sorted(out, key=lambda s: s["frequency_hz"]), "without_tone": plain,
            "capped": capped}  # fmt: skip
