"""Reduce a wide recording to one channel: a tenth of the space, and what a decoder wants.

A radio records 2.5 MS/s where the signal is 100 kHz wide. SatDump found no
frame of a Meteor pass in such a file, and 1680 in the same recording cut down
to the satellite's channel (GitHub issue 367). The reduction runs over the
file once in blocks, on the processor's spare time if the caller asks for it.

    sdrdsp reduce pass.sigmf-meta small --width 120k --rate 250k

`follow` also keeps a passing satellite in the middle (carrier.py).
"""

from __future__ import annotations

import json
import math
import os
import shutil
from pathlib import Path

import numpy as np

from . import carrier, iqscan, sigmf_io

BLOCK = 1 << 14  # output samples in one block
LEVEL = 0.1  # rms of the loudest part, of full scale: 20 dB of room above it
LOOKS = 12  # places where the level is measured
RESERVE = 1 << 30  # bytes that stay free on the disk


def reduce(
    source,
    out,
    width: float = 120e3,
    rate: float = 250e3,
    offset: float = 0.0,
    follow: float | None = None,
) -> dict:
    """Write `width` Hz around the centre plus `offset` as ci16 at about `rate`.

    The rate becomes the recording's own divided by a whole number, never
    below `rate` unless the recording is slower. `follow` is the symbol rate of
    a satellite whose signal is then kept in the middle. A recording that was
    cut down to this channel before is copied, not filtered again. Returns
    what was written."""
    data, meta = sigmf_io.paths(os.path.abspath(out))
    if data.exists() or meta.exists():
        raise ValueError(f"{data.name} is there already")
    with iqscan.open_pair(source) as (mf, iq, size):
        raw = json.loads(mf.read(iqscan.MAX_METADATA + 1))
        mf.seek(0)
        datatype, in_rate, centre = iqscan.read_metadata(mf)
        count = iqscan.sample_count(size, datatype)
        if not count:
            raise ValueError("The recording is empty")
        if width <= 0 or abs(offset) + width / 2 > in_rate / 2:
            raise ValueError("The channel lies outside the recording")
        step = max(1, math.floor(in_rate / rate + 1e-9))
        out_rate = in_rate / step
        if width > 0.8 * out_rate:
            raise ValueError(f"{width:g} Hz need a rate of {width / 0.8:g} S/s or more")
        length = math.ceil(count / step)
        if follow is not None:
            carrier.check(out_rate, follow, length / out_rate)
        need = 4 * length + RESERVE
        data.parent.mkdir(parents=True, exist_ok=True)
        if (free := shutil.disk_usage(data.parent).free) < need:
            raise ValueError(f"Needs {need / 1e9:.1f} GB, {free / 1e9:.1f} GB are free")
        sizes = (BLOCK * step, BLOCK)
        shift = round(offset * sizes[0] / in_rate)
        edges = (width / 2, min(out_rate / 2, 0.75 * width))
        bps = sigmf_io.DATATYPES[datatype][0]
        before = raw["global"]
        cut = before.get("sdrbox:channel_hz") == width and datatype == "ci16_le"
        cut = cut and step == 1 and shift == 0
        middle = before.get("sdrbox:followed_baud") if shift == 0 else None
        constant = iqscan.spectrum(iq, 0, count, bps, datatype, in_rate)[2]

        def pieces(start, samples):
            for y in iqscan.cuts(
                iq, start * bps, samples, datatype, in_rate, [shift], sizes, edges, constant
            ):
                yield y[0]

        def level():
            """One factor for the whole file, from the loudest of a few places."""
            look = min(count, 2 * sizes[0])
            loudest = 0.0
            for i in range(LOOKS):
                y = np.concatenate(list(pieces((count - look) * i // (LOOKS - 1), look)))
                y = y[: math.ceil(look / step)]
                loudest = max(loudest, float(np.sqrt(np.mean(np.abs(y) ** 2))))
            return LEVEL * 32767 / loudest if loudest else 1.0

        scale = 1.0 if cut else level()
        part = data.with_name(data.name + ".part")
        left, clipped, followed = length, 0, None
        try:
            with open(part, "xb") as f:
                if cut:
                    iq.seek(0)
                    shutil.copyfileobj(iq, f, 1 << 20)
                else:
                    for y in pieces(0, count):
                        v = np.rint(y[:left].view(np.float32) * scale)
                        clipped += int(np.count_nonzero(np.abs(v) > 32767))
                        np.clip(v, -32767, 32767).astype("<i2").tofile(f)
                        left -= min(left, len(y))
            if follow is not None and cut and middle == follow:
                followed = {"baud": follow, "before": True}
            elif follow is not None and (followed := _middle(part, out_rate, follow)):
                middle = follow
            real = centre + shift * in_rate / sizes[0]
            if followed and "track" in followed:
                followed["centre"] = real
            _write_meta(raw, meta, out_rate, real, width, source, middle)
            part.replace(data)
        except BaseException:
            part.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            raise
    return {
        "event": "reduced",
        "path": str(meta),
        "rate": out_rate,
        "samples": length,
        "seconds": round(length / out_rate, 3),
        "width": width,
        "bytes": 4 * length,
        "from_bytes": size,
        "clipped": clipped,
        **({} if follow is None else {"followed": followed}),
    }


def _middle(path: Path, rate: float, baud: float) -> dict | None:
    """Put the satellite's signal in the middle of a written channel."""
    samples = np.memmap(path, dtype="<i2", mode="r+").reshape(-1, 2)
    track = carrier.follow(samples, rate, baud)
    if track is None:
        return None
    carrier.centre(samples, rate, track)
    first, last = track.ends()
    each = round(1 / carrier.HOP_S)  # one point a second, where the signal was clear
    points = [
        [round(float(t), 2), round(float(hz), 1)]
        for t, hz, clear in zip(track.seconds, track.hz, track.clear, strict=True)
        if clear
    ][::each]
    return {
        "baud": baud,
        "track": points,
        "clear_s": track.clear_s,
        "from_hz": round(first, 1),
        "to_hz": round(last, 1),
    }


def _write_meta(
    raw: dict, meta: Path, rate: float, centre: float, width: float, source, middle: float | None
) -> None:
    """The recording's own description with the new rate; notes about signals
    outside the channel would be wrong, so annotations are left out."""
    drop = ("core:sha512", "sdrbox:keep", "sdrbox:followed_baud")
    keep = {k: v for k, v in raw["global"].items() if k not in drop}
    keep |= {
        "core:datatype": "ci16_le",
        "core:sample_rate": rate,
        "core:recorder": "sdrdsp reduce",
        "sdrbox:reduced_from": Path(source).name,
        "sdrbox:channel_hz": width,
    }
    if middle is not None:
        keep["sdrbox:followed_baud"] = middle
    extensions = [
        e
        for e in keep.get("core:extensions", [])
        if isinstance(e, dict) and e.get("name") != sigmf_io.NAMESPACE
    ]
    keep["core:extensions"] = [*extensions, sigmf_io.EXTENSION]
    capture = {**raw["captures"][0], "core:sample_start": 0, "core:frequency": centre}
    doc = {"global": keep, "captures": [capture], "annotations": []}
    meta.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _words(followed: dict | None) -> str:
    if followed is None:
        return "No signal of that symbol rate was found, nothing was moved"
    if followed.get("before"):
        return "The signal was in the middle already"
    return (
        f"Signal clear for {followed['clear_s']:.0f} s, moved to the middle "
        f"from {followed['from_hz']:+.0f} to {followed['to_hz']:+.0f} Hz"
    )


def main(args) -> None:
    try:
        got = reduce(args.recording, args.out, args.width, args.rate, args.offset, args.follow)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"error: {exc}") from None
    if args.json:
        print(json.dumps(got))
    else:
        print(
            f"{got['path']}: {got['seconds']:.0f} s at {got['rate'] / 1e3:g} kS/s, "
            f"{got['bytes'] / 1e6:.0f} MB instead of {got['from_bytes'] / 1e6:.0f} MB"
        )
        if args.follow is not None:
            print(_words(got["followed"]))
