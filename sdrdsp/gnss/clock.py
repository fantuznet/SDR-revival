"""The radio's clock error from GPS: measured Doppler minus predicted Doppler.

Every satellite's signal arrives shifted by its own motion (predicted from
the ephemeris, the position and the time) and by the radio's clock error,
which is the same for all of them. A radio whose clock runs fast by e
tunes e * 1575.42 MHz too high, so every satellite shows up that much
lower: e = (predicted - measured) / L1. Positive means fast, as in
`sdrdsp bench`, `sdrdsp calibrate` and the stations file's `ppm:`.

The predicted Doppler changes by under a hertz per second, so the host
clock (NTP) is plenty; a 100 m error in the position changes nothing.
Without an ephemeris, the median Doppler of the satellites heard is a rough
estimate (+-1-2 ppm), still enough to find a HackRF's 20 ppm.
"""

from __future__ import annotations

import math
import statistics

L1 = 1575.42e6
MATCH_HZ = 60.0  # a satellite further than this from the others' offset is dropped
MEDIAN_SIGMA_HZ = 2500.0  # spread of satellite Dopplers seen from the ground


def estimate(found: list[dict], predicted: list[dict] | None, applied_ppm: float = 0.0) -> dict:
    """Clock error (ppm) of the radio; found = acquire.satellites, predicted =
    ephemeris.predict at the recording's time (None: no ephemeris).

    applied_ppm is the correction the recording was made with (`--ppm`): the
    result is the radio's whole error, the value for the stations file.
    """
    strong = [s for s in found if not s.get("weak")]
    if predicted:
        pred = {p["prn"]: p for p in predicted}
        pairs = [(s, pred[s["prn"]]) for s in strong if s["prn"] in pred]
        pairs = [(s, p) for s, p in pairs if p["elevation"] > -5]
        resid = [s["doppler_hz"] - p["doppler_hz"] for s, p in pairs]
        if len(resid) >= 2:
            mid = statistics.median(resid)
            keep = [r for r in resid if abs(r - mid) <= MATCH_HZ]
            if len(keep) >= 2:
                off = statistics.fmean(keep)
                sd = statistics.pstdev(keep) if len(keep) > 1 else 0.0
                sigma = max(sd / math.sqrt(len(keep)), 0.05)
                res_ppm = -off / L1 * 1e6
                return {
                    "method": "ephemeris",
                    "ppm": round(applied_ppm + res_ppm, 4),
                    "residual_ppm": round(res_ppm, 4),
                    "applied_ppm": applied_ppm,
                    "sigma_ppm": round(sigma / L1 * 1e6, 5),
                    "offset_hz": round(off, 2),
                    "spread_hz": round(sd, 2),
                    "satellites": len(keep),
                    "dropped": len(resid) - len(keep),
                }
    if len(strong) >= 3:
        d = [s["doppler_hz"] for s in strong]
        off = statistics.median(d)
        res_ppm = -off / L1 * 1e6
        sigma = MEDIAN_SIGMA_HZ / math.sqrt(len(d))
        return {
            "method": "doppler-median",
            "ppm": round(applied_ppm + res_ppm, 2),
            "residual_ppm": round(res_ppm, 2),
            "applied_ppm": applied_ppm,
            "sigma_ppm": round(sigma / L1 * 1e6, 2),
            "offset_hz": round(off, 1),
            "satellites": len(d),
            "note": "rough: no ephemeris yet (run a position fix once to get one)",
        }
    return {
        "method": None,
        "ppm": None,
        "satellites": len(strong),
        "note": "too few satellites for a clock estimate",
    }
