"""Self-test of the balloon decoder on made-up signals. No radio needed."""

from __future__ import annotations

import tempfile
from pathlib import Path

from .. import sigmf_io
from . import scan, synth

# The other makes, with the serial numbers of the published recordings in tests/.
OTHERS = {
    "DFM-09": synth.Balloon("637797", 47.4, 8.1, 9_000, 11.0, 4.0, 4.8, frequency=402.52e6),
    "M10": synth.Balloon("803-2-10732", 48.8, 2.1, 12_000, 14.0, 3.0, 5.4, frequency=402.85e6),
    "M20": synth.Balloon("911-2-00269", 47.6, 4.2, 18_000, 9.0, 7.0, 5.0, frequency=403.3e6),
}


def demo(seed: int = 1) -> dict:
    rate, centre = 1_024_000, 403_000_000
    sent = [
        synth.Balloon("S1234567", 46.7, 7.2, 9_000, 25.0, -8.0, 5.1, frequency=402.7e6),
        synth.Balloon("T7654321", 46.3, 6.6, 24_000, 6.0, 3.0, -28.0, frequency=403.1e6,
                      firmware="new", level_db=-6),
        synth.Balloon("M7654321", frequency=403.4e6, encrypted=True),
    ]  # fmt: skip
    kinds = tuple([""] * len(sent) + list(OTHERS))
    sent += OTHERS.values()
    with tempfile.TemporaryDirectory(prefix="sonde-") as tmp:
        x = synth.scene(sent, centre, rate, 5.0, snr_db=22, seed=seed, kinds=kinds)
        meta = sigmf_io.write_samples(Path(tmp) / "band", x, rate, centre)
        out = scan.survey(meta)
    found = out["sondes"]
    got = [
        next((s for s in found if abs(s["frequency_hz"] - b.frequency) < 200), None) for b in sent
    ]
    up, down, closed = got[:3]
    placed = [(s, b) for s, b in zip(got, sent, strict=True) if s and not b.encrypted]
    checks = {
        "every_balloon_found": len(found) == len(sent) and all(got),
        # A DFM says its number in two halves, which takes longer than this recording.
        "serial": [s and s["serial"] for s in got]
        == [None if kind == "DFM-09" else b.serial for kind, b in zip(kinds, sent, strict=True)],
        "position": all(
            abs(s["lat"] - b.lat) < 0.01 and abs(s["lon"] - b.lon) < 0.01 for s, b in placed
        ),
        "height_and_climb": all(
            abs(s["alt_m"] - b.alt) < 200 and abs(s["climb_ms"] - b.climb_ms) < 0.5
            for s, b in placed
        ),
        "wind": bool(up and abs(up["wind_ms"] - 26.2) < 0.5 and abs(up["wind_from_deg"] - 288) < 2),
        "phase": bool(up and down and (up["phase"], down["phase"]) == ("climbing", "falling")),
        "encrypted_left_alone": bool(closed and closed["encrypted"] and closed["lat"] is None),
    }
    return {"ok": all(checks.values()), "checks": checks, **out}
