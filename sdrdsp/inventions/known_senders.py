"""Senders that never move: which of them does this antenna hear?

VOR and ILS of airports, amateur beacons and repeaters, DAB+ transmitters, time senders,
the short-wave beacons of the NCDXF, and the satellites of Orbcomm, Iridium and Inmarsat:
all of them are on around the clock or by a timetable, and their place is known. That
makes them test signals for an antenna, free of charge and on every band. The frequency
says which kind is looked for. Each sender is told by what it sends (a name in Morse, a
tone, the code of a DAB+ transmitter, the shape of a second), so a carrier from the power
supply next door is not taken for a beacon.

In sdrbox every look goes into the 3D reception map (docs/reception-3d.md#every-band),
which says what should have been heard and was not. The readers are in sdrdsp/known.
"""

from __future__ import annotations

from .. import known

META = {
    "name": "known-senders",
    "title": "Known senders: beacons, VOR, DAB+ transmitters, time signals, satellites",
    "hardware": "Any receiver and the antenna to be judged",
    "input": "SigMF recording around the known senders, 2 seconds (DAB+) to 3 minutes "
    "(short-wave beacons)",
    "inventiveness": 4,
    "usefulness": 5,
    "difficulty": 1,
    "summary": "Names the senders that are always there, on eleven kinds of frequencies: free test "
    "signals for an antenna",
    "references": [
        ("DAB, ETSI EN 300 401 (transmitter identification)",
         "https://www.etsi.org/deliver/etsi_en/300400_300499/300401/"),
        ("welle.io (DAB+ receiver that reads TII)", "https://github.com/AlbrechtL/welle.io"),
        ("NCDXF/IARU beacons", "https://www.ncdxf.org/beacon/"),
        ("BIPM, time signals", "https://www.bipm.org/en/time-ftp/annual-reports"),
        ("OurAirports (places of the VOR)", "https://ourairports.com/data/"),
        ("ORBCOMM-receiver", "https://github.com/fbieberly/ORBCOMM-receiver"),
        ("gr-iridium", "https://github.com/muccc/gr-iridium"),
    ],
}  # fmt: skip


def demo(seed: int = 1) -> dict:
    import tempfile
    from pathlib import Path

    import numpy as np

    from .. import beacons, dabcal, sigmf_io
    from ..known import longwave, ncdxf, tii

    block = dabcal.CHANNELS["12C"] * 1e6
    dab = tii.add(dabcal.synthesize(1.6, block, 2.0, 15, seed), [(12, 3, 0, 0), (45, 17, -9, 60)],
                  -2.0 * block / 1e6, seed)  # fmt: skip
    t0 = 1_800_000_000.0  # a multiple of the three minutes of a round
    heard = {"OH2B": 25, "4X6TU": 2, "ZS6DN": 12}
    wave = ncdxf.simulate(t0, 180, beacons.BANDS[0], heard, seed=seed)
    long = longwave.simulate("DCF77", 20, 40, seed=seed)
    with tempfile.TemporaryDirectory(prefix="known-") as tmp:

        def look(name: str, x: np.ndarray, rate: float, hz: float) -> list[dict]:
            meta = sigmf_io.write_samples(Path(tmp) / name, x, rate, hz)
            return known.survey(meta, t0)["senders"]

        found = {
            "dab": look("dab", dab, dabcal.RATE, block),
            "ncdxf": look("ncdxf", wave, 8000, beacons.BANDS[0]),
            "time": look("time", long, 8000, 77.5e3),
        }
    steps = {s["call"]: s["steps"] for s in found["ncdxf"]}
    checks = {
        "two_transmitters_on_one_block": [(s["main"], s["sub"]) for s in found["dab"]]
        == [(12, 3), (45, 17)],
        "beacons_by_the_clock": set(steps) == set(heard),
        "a_strong_one_down_to_a_tenth_of_a_watt": steps.get("OH2B") == 4,
        "dcf77_by_its_seconds": [s["name"] for s in found["time"]] == ["DCF77"],
    }
    return {"ok": all(checks.values()), "checks": checks, "senders": found}


def run(path: str, opts: dict) -> dict:
    t0 = opts.get("t0")
    out = known.survey(path, None if t0 is None else float(t0), opts.get("memory"))
    return {**out, "count": len(out["senders"])}
