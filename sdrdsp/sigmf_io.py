"""Minimal SigMF 1.x reader and writer (no extra packages needed).

Writes the same metadata as scripts/record-iq.sh, so recordings from either
tool open in SatDump, Inspectrum, SDR++ and the `sigmf` Python package.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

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
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return meta_path


def read_meta(base) -> dict:
    """Return {'data': Path, 'datatype', 'sample_rate', 'frequency', 'raw': dict}."""
    data_path, meta_path = paths(base)
    raw = json.loads(meta_path.read_text())
    g = raw["global"]
    caps = raw.get("captures") or [{}]
    datatype = g["core:datatype"]
    if datatype not in DATATYPES:
        raise ValueError(
            f"{meta_path}: datatype {datatype} not supported (use one of {', '.join(DATATYPES)})"
        )
    return {
        "data": data_path,
        "datatype": datatype,
        "sample_rate": float(g["core:sample_rate"]),
        "frequency": float(caps[0].get("core:frequency", 0.0)),
        "raw": raw,
    }
