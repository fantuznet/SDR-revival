"""Minimal SigMF 1.x reader and writer (no extra packages needed).

Writes the same metadata as scripts/record-iq.sh, so recordings from either
tool open in SatDump, Inspectrum, SDR++ and the `sigmf` Python package.
"""

import json
import os
import platform
from datetime import UTC, datetime
from pathlib import Path

from .boxpaths import replace

# Our own SigMF namespace: "sdrbox:<key>" fields in "global", declared in
# core:extensions so other tools know they may ignore them.
NAMESPACE = "sdrbox"
EXTENSION = {"name": NAMESPACE, "version": "1.0.0", "optional": True}

# SigMF datatype -> (bytes per complex sample, numpy dtype of one component)
DATATYPES = {
    "cf32_le": (8, "<f4"),
    "ci16_le": (4, "<i2"),
    "ci8": (2, "i1"),
    "cu8": (2, "u1"),
}


def paths(base) -> tuple:
    """'x', 'x.sigmf-meta' or 'x.sigmf-data' -> (data path, meta path)."""
    base = str(base)
    for ext in (".sigmf-meta", ".sigmf-data", ".sigmf"):
        if base.endswith(ext):
            base = base[: -len(ext)]
            break
    return Path(base + ".sigmf-data"), Path(base + ".sigmf-meta")


def write_meta(
    base,
    datatype,
    sample_rate,
    frequency,
    hw="",
    description="",
    author="",
    recorder="sdrdsp",
    start=None,
    extra=None,
) -> Path:
    if datatype not in DATATYPES:
        raise ValueError(f"unsupported SigMF datatype {datatype}")
    _, meta_path = paths(base)
    start = start or datetime.now(UTC)
    meta = {
        "global": {
            "core:datatype": datatype,
            "core:sample_rate": float(sample_rate),
            "core:version": "1.0.0",
            "core:recorder": recorder,
            "core:hw": hw,
            "core:description": description,
            "core:author": author,
        },
        "captures": [
            {
                "core:sample_start": 0,
                "core:frequency": float(frequency),
                "core:datetime": start.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            }
        ],
        "annotations": [],
    }
    if extra:
        meta["global"].update(extra)
    if any(k.startswith(NAMESPACE + ":") for k in meta["global"]):
        meta["global"]["core:extensions"] = [EXTENSION]
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return meta_path


def add_fields(base, pairs: dict) -> None:
    """Put more sdrbox:<key> fields into a recording's description."""
    _, meta_path = paths(base)
    meta = json.loads(meta_path.read_text())
    meta["global"].update(namespaced(pairs))
    meta["global"].setdefault("core:extensions", [EXTENSION])
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")


def lost(fields: dict) -> dict:
    """What the "global" fields say is missing in a recording: `overflows` and
    `lost_s` as in streamloss.py. Empty when they say nothing, or no usable number."""
    out = {}
    for key in ("overflows", "lost_s"):
        n = fields.get(f"{NAMESPACE}:{key}")
        if isinstance(n, int | float) and not isinstance(n, bool) and 0 < n < 1e9:
            out[key] = n
    return out


def _os_name() -> str:
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.system()


def host_fields() -> dict:
    """Where a recording was made: OS, kernel, CPU family, host name."""
    return {
        f"{NAMESPACE}:host": platform.node(),
        f"{NAMESPACE}:os": _os_name(),
        f"{NAMESPACE}:kernel": platform.release(),
        f"{NAMESPACE}:arch": platform.machine(),
        f"{NAMESPACE}:pid": os.getpid(),
    }


def namespaced(pairs: dict) -> dict:
    """{"gain": 30} -> {"sdrbox:gain": 30}; keys with a namespace stay as they are."""
    return {(k if ":" in k else f"{NAMESPACE}:{k}"): v for k, v in pairs.items()}


def add_annotations(base, annotations, replace_source=None) -> int:
    """Append SigMF annotations (dicts with core:sample_start ...) to a recording.

    replace_source: first drop annotations whose "sdrbox:source" equals it, so
    writing the decodes of the same run twice does not duplicate them.
    Returns the number of annotations in the file afterwards.
    """
    _, meta_path = paths(base)
    raw = json.loads(meta_path.read_text())
    keep = raw.get("annotations") or []
    if replace_source is not None:
        keep = [a for a in keep if a.get(f"{NAMESPACE}:source") != replace_source]
    merged = sorted(keep + list(annotations), key=lambda a: a.get("core:sample_start", 0))
    raw["annotations"] = merged
    g = raw.setdefault("global", {})
    exts = g.setdefault("core:extensions", [])
    if not any(e.get("name") == NAMESPACE for e in exts):
        exts.append(EXTENSION)
    tmp = meta_path.with_suffix(".sigmf-meta.tmp")
    tmp.write_text(json.dumps(raw, indent=2) + "\n")
    replace(tmp, meta_path)
    return len(merged)


def read_meta(base, *, max_bytes: int | None = None) -> dict:
    """Return {'data': Path, 'datatype', 'sample_rate', 'frequency', 'raw': dict}."""
    data_path, meta_path = paths(base)
    if max_bytes is None:
        raw = json.loads(meta_path.read_text())
    else:
        with meta_path.open("rb") as f:
            text = f.read(max_bytes + 1)
        if len(text) > max_bytes:
            raise ValueError(f"SigMF metadata exceeds {max_bytes} bytes")
        raw = json.loads(text)
    if not isinstance(raw, dict) or not isinstance(raw.get("global"), dict):
        raise ValueError(f"{meta_path}: not SigMF metadata (no 'global' object)")
    g = raw["global"]
    caps = raw.get("captures") or [{}]
    datatype = g["core:datatype"]
    if datatype not in DATATYPES:
        raise ValueError(
            f"{meta_path}: datatype {datatype} not supported (use one of {', '.join(DATATYPES)})"
        )
    if not isinstance(caps, list) or not isinstance(caps[0], dict):
        raise ValueError(f"{meta_path}: captures must be a list of objects")
    try:
        rate = float(g["core:sample_rate"])
        freq = float(caps[0].get("core:frequency") or 0.0)
    except (TypeError, ValueError):
        raise ValueError(
            f"{meta_path}: core:sample_rate and core:frequency must be numbers"
        ) from None
    return {
        "data": data_path,
        "datatype": datatype,
        "sample_rate": rate,
        "frequency": freq,
        "raw": raw,
    }


def read_samples(base, start: int = 0, count: int | None = None):
    """Complex64 numpy array of `count` samples from `start`, whatever the datatype."""
    import numpy as np

    meta = read_meta(base)
    bps, comp = DATATYPES[meta["datatype"]]
    total = meta["data"].stat().st_size // bps
    start = max(0, min(int(start), total))
    stop = total if count is None else min(total, start + int(count))
    if stop <= start:  # an empty recording (stopped at once) or window: mmap refuses 0 bytes
        return np.zeros(0, np.complex64)
    if meta["datatype"] == "cf32_le":
        return np.array(np.memmap(meta["data"], dtype=np.complex64, mode="r")[start:stop])
    raw = np.memmap(meta["data"], dtype=comp, mode="r")[2 * start : 2 * stop].astype(np.float32)
    if meta["datatype"] == "cu8":
        raw = (raw - 127.5) / 127.5
    elif meta["datatype"] == "ci8":
        raw /= 128.0
    else:
        raw /= 32768.0
    return (raw[0::2] + 1j * raw[1::2]).astype(np.complex64)


def write_samples(base, samples, sample_rate, frequency, datatype="cf32_le", **meta) -> Path:
    """Write complex samples with metadata; returns the meta path.

    datatype cf32_le keeps everything; ci16_le (half the size) and ci8 (a
    quarter) scale full scale (+-1.0) to the integer range and clip above it,
    which is what an 8-bit RTL-SDR delivers anyway.
    """
    import numpy as np

    if datatype not in ("cf32_le", "ci16_le", "ci8"):
        raise ValueError(f"cannot write SigMF datatype {datatype} (cf32_le, ci16_le or ci8)")
    data_path, _ = paths(base)
    data_path.parent.mkdir(parents=True, exist_ok=True)
    x = np.asarray(samples, dtype=np.complex64)
    if datatype == "cf32_le":
        x.tofile(data_path)
    else:
        full, dtype = (32767, "<i2") if datatype == "ci16_le" else (127, "i1")
        inter = np.empty(2 * len(x), np.float32)
        inter[0::2], inter[1::2] = x.real, x.imag
        np.clip(np.rint(inter * full), -full, full).astype(dtype).tofile(data_path)
    return write_meta(base, datatype, sample_rate, frequency, **meta)
