"""Self-test of the balloon decoder on made-up signals. No radio needed."""

from __future__ import annotations

import tempfile
from pathlib import Path

from .. import sigmf_io
from . import scan, synth


def demo(seed: int = 1) -> dict:
    rate, centre = 1_024_000, 403_000_000
    sent = [
        synth.Balloon("S1234567", 46.7, 7.2, 9_000, 25.0, -8.0, 5.1, frequency=402.7e6),
        synth.Balloon("T7654321", 46.3, 6.6, 24_000, 6.0, 3.0, -28.0, frequency=403.1e6,
                      firmware="new", level_db=-6),
        synth.Balloon("M7654321", frequency=403.4e6, encrypted=True),
    ]  # fmt: skip
    with tempfile.TemporaryDirectory(prefix="sonde-") as tmp:
        x = synth.scene(sent, centre, rate, 5.0, snr_db=22, seed=seed)
        meta = sigmf_io.write_samples(Path(tmp) / "band", x, rate, centre)
        out = scan.survey(meta)
    got = {s["serial"]: s for s in out["sondes"]}
    up, down, closed = (got.get(b.serial) for b in sent)
    placed = [(got[b.serial], b) for b in sent[:2] if b.serial in got]
    checks = {
        "every_balloon_found": set(got) == {b.serial for b in sent},
        "frequency": all(abs(s["frequency_hz"] - b.frequency) < 200 for s, b in placed),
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
