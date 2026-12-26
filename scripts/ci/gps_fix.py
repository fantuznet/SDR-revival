#!/usr/bin/env python3
"""CI: a position from the public GPS recording, with a second run when GNSS-SDR finds none.

    python3 scripts/ci/gps_fix.py rec.sigmf-meta --workdir DIR --lat 41.27485 --lon 1.98770

Runs `sdrdsp gps fix` and requires a position within 50 m of the given place.
GNSS-SDR works in threads and does not give the same result twice: it may
lose a satellite once and start on it again, and this recording has only the
four satellites a fix needs. So a run that ends well but without a position is
shown with GNSS-SDR's own words and done once more, and the log says so. A
crash, a wrong position or a missing navigation file fails at once.

Leaves the files of the run that counted in DIR.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

TRIES = 2
MAX_OFF_M = 50.0
LOG_LINES = 60


def run_fix(meta: str, workdir: Path) -> dict:
    """One `sdrdsp gps fix`; its JSON answer (also without a fix)."""
    argv = [sys.executable, "-m", "sdrdsp", "gps", "fix", meta, "--workdir", str(workdir)]
    proc = subprocess.run(argv, stdout=subprocess.PIPE, text=True, check=False)
    try:
        result = json.loads(proc.stdout)
    except ValueError:
        result = None
    if not isinstance(result, dict):
        raise SystemExit(f"FAIL: sdrdsp gps fix ended with status {proc.returncode}, no result")
    return result


def receiver_log(workdir: Path) -> list[str]:
    """The end of GNSS-SDR's console output, without its clock ticks."""
    try:
        text = (workdir / "gnss-sdr.out").read_text(errors="replace")
    except OSError as exc:
        return [f"(no gnss-sdr.out: {exc.strerror})"]
    lines = [ln for ln in text.splitlines() if ln.strip() and "Current receiver time" not in ln]
    return lines[-LOG_LINES:]


def off_by_m(position: dict, lat: float, lon: float) -> float:
    k = 111_320.0
    east = (position["lon"] - lon) * k * math.cos(math.radians(lat))
    return math.hypot((position["lat"] - lat) * k, east)


def check(meta: str, workdir: Path, lat: float, lon: float, *, fix=run_fix, out=print) -> int:
    """0 when a position near (lat, lon) was found; `fix` runs the receiver."""
    result: dict = {}
    for attempt in range(1, TRIES + 1):
        shutil.rmtree(workdir, ignore_errors=True)
        result = fix(meta, workdir)
        if "error" in result:
            out(f"FAIL: {result['error']}")
            return 1
        shown = {k: result.get(k) for k in ("ok", "seconds", "position", "tracked", "why")}
        out(json.dumps(shown, indent=1))
        if result.get("ok"):
            if attempt > 1:
                out(f"::warning::GNSS-SDR found the position only in run {attempt} of {TRIES}")
            break
        why = result.get("why")
        out(f"GNSS-SDR gave no position in run {attempt} of {TRIES}. Its last lines (log_tail):")
        for line in result.get("log_tail") or []:
            out(f"    {line}")
        out(f"The end of gnss-sdr.out (at most {LOG_LINES} lines, without the clock):")
        for line in receiver_log(workdir):
            out(f"    {line}")
        if result.get("returncode"):
            out(f"FAIL: {why}")
            return 1
        if attempt == TRIES:
            out(f"FAIL: no position in {TRIES} runs: {why}")
            return 1
        out(f"::warning::no GPS position in run {attempt} ({why}); running GNSS-SDR once more")
    position = result["position"]
    off = off_by_m(position, lat, lon)
    out(f"fix {off:.1f} m off, {position['fixes']} fixes, spread {position['spread_m']} m")
    if off >= MAX_OFF_M:
        out(f"FAIL: more than {MAX_OFF_M:.0f} m off")
        return 1
    if not result.get("nav_files"):
        out("FAIL: GNSS-SDR left no RINEX navigation file")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("meta", help="SigMF recording centred on GPS L1")
    p.add_argument("--workdir", required=True, type=Path, help="emptied before each run")
    p.add_argument("--lat", required=True, type=float)
    p.add_argument("--lon", required=True, type=float)
    a = p.parse_args(argv)
    return check(a.meta, a.workdir, a.lat, a.lon)


if __name__ == "__main__":
    sys.exit(main())
