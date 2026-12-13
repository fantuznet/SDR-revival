"""Minimal SigMF 1.x reader and writer (no extra packages needed).

Writes the same metadata as scripts/record-iq.sh, so recordings from either
tool open in SatDump, Inspectrum, SDR++ and the `sigmf` Python package.
"""

import json
import os
import platform
from datetime import UTC, datetime
from pathlib import Path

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
    tmp.replace(meta_path)
    return len(merged)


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
