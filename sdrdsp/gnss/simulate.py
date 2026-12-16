"""A made-up GPS constellation and recordings of it (tests and demo mode).

The constellation looks like the real one (24 satellites, 6 planes at 55
degrees, 26 560 km), with its ephemeris reference at the hour the
recording is made, so its sky, Doppler and RINEX file make sense anywhere
and at any time. Recordings carry C/A codes, 50 bit/s data, the Doppler
each satellite has from where you are, and a chosen radio clock error, all
under the noise as on the air. Nothing here is ever sent to a radio.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from .. import sigmf_io
from ..inventions.gps_tof import CHIP_RATE, CODE_LEN, ca_code
from . import ephemeris as eph

SQRT_A = 5153.7
PLANES = "ABCDEF"


def constellation(when: datetime) -> list[eph.Ephemeris]:
    """24 healthy satellites, PRN 1-24, reference time = the hour of `when`."""
    hour = when.replace(minute=0, second=0, microsecond=0)
    t = eph.gps_seconds(hour)
    out = []
    for k in range(24):
        plane, slot = divmod(k, 4)
        out.append(
            eph.Ephemeris(
                prn=k + 1,
                toc=t,
                af0=0.0,
                af1=0.0,
                af2=0.0,
                crs=0.0,
                dn=0.0,
                m0=math.radians(slot * 90 + plane * 15) - math.pi,
                cuc=0.0,
                e=0.005,
                cus=0.0,
                sqrt_a=SQRT_A,
                toe=t,
                cic=0.0,
                omega0=math.radians(plane * 60) - math.pi,
                cis=0.0,
                i0=math.radians(55),
                crc=0.0,
                omega=0.0,
                omega_dot=-8e-9,
                idot=0.0,
            )
        )
    return out


def _d(v: float) -> str:
    s = f"{v:.12E}".replace("E", "D")
    return s.rjust(19)


def rinex_nav(ephs: list[eph.Ephemeris]) -> str:
    """RINEX 3.03 GPS navigation text for these ephemerides."""
    head = [
        "     3.03           N: GNSS NAV DATA    G: GPS              RINEX VERSION / TYPE",
        "sdrdsp gps simulate                                         PGM / RUN BY / DATE ",
        "MADE-UP CONSTELLATION FOR TESTS AND DEMO MODE ONLY          COMMENT             ",
        "                                                            END OF HEADER       ",
    ]
    lines = list(head)
    for e in ephs:
        when = eph.GPS_EPOCH + timedelta(seconds=e.toc)
        week, sow = divmod(e.toe, eph.WEEK_S)
        rows = [
            (0.0, e.crs, e.dn, e.m0),
            (e.cuc, e.e, e.cus, e.sqrt_a),
            (sow, e.cic, e.omega0, e.cis),
            (e.i0, e.crc, e.omega, e.omega_dot),
            (e.idot, 1.0, week, 0.0),
            (2.0, float(e.health), 0.0, 0.0),
            (sow, 4.0),
        ]
        lines.append(
            f"G{e.prn:02d} {when:%Y %m %d %H %M %S}" + "".join(_d(v) for v in (e.af0, e.af1, e.af2))
        )
        lines += ["    " + "".join(_d(v) for v in row) for row in rows]
    return "\n".join(lines) + "\n"


def recording(
    base: str | Path,
    when: datetime | None = None,
    lat: float = 46.5,
    lon: float = 7.0,
    alt: float = 500.0,
    clock_ppm: float = 0.0,
    seconds: float = 1.0,
    rate: float = 2.5e6,
    cn0: float = 45.0,
    seed: int = 1,
    nav: list[eph.Ephemeris] | None = None,
) -> tuple[Path, list[dict]]:
    """Write a ci16 SigMF recording at L1 of every satellite above 10 degrees.

    Returns (meta path, truth: prn, elevation, doppler as recorded)."""
    when = when or datetime.now(UTC)
    nav = nav or constellation(when)
    r = np.random.default_rng(seed)
    n = int(rate * seconds)
    t = np.arange(n) / rate
    x = (r.normal(0, math.sqrt(0.5), n) + 1j * r.normal(0, math.sqrt(0.5), n)).astype(np.complex64)
    mid = when + timedelta(seconds=seconds / 2)
    truth = []
    for p in eph.predict(nav, mid, lat, lon, alt):
        if p["elevation"] < 10:
            continue
        fd = p["doppler_hz"] - clock_ppm * 1e-6 * eph.L1
        level = cn0 - 3 * (1 - p["elevation"] / 90)  # low satellites a bit weaker
        amp = math.sqrt(10 ** (level / 10) / rate)
        delay = float(r.uniform(0, 1e-3))
        chips = ((t - delay) * CHIP_RATE * (1 + fd / eph.L1)) % CODE_LEN
        code = ca_code(p["prn"])[chips.astype(np.int64)]
        nbits = int(seconds * 50) + 2
        bits = r.choice([-1.0, 1.0], nbits)[((t - delay) * 50 + 1).astype(np.int64)]
        x += (amp * code * bits * np.exp(2j * np.pi * (fd * t + r.uniform()))).astype(np.complex64)
        truth.append({"prn": p["prn"], "elevation": p["elevation"], "doppler_hz": fd})
    # 8 dB of headroom over the noise keeps ci16 from clipping.
    x *= 0.1
    meta = sigmf_io.write_samples(
        base,
        x,
        rate,
        eph.L1,
        datatype="ci16_le",
        description="sdrdsp gps simulate: made-up constellation",
        recorder="sdrdsp gps simulate",
        start=when,
        extra=sigmf_io.namespaced(
            {"driver": "simulated", "simulated_clock_ppm": clock_ppm, "lat": lat, "lon": lon}
        ),
    )
    return meta, truth
