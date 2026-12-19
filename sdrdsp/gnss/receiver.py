"""Position fix from a recording with GNSS-SDR (gnss-sdr.org, GPLv3, packaged).

sdrdsp writes a GNSS-SDR configuration for the recording (file source, GPS
L1 C/A, 8 channels, RTKLIB single point), runs `gnss-sdr` on it and reads
back what it found: every position, the satellites it tracked, and the
broadcast ephemeris it decoded (a RINEX navigation file, kept for
sdrdsp.gnss.clock). GNSS-SDR needs about 40 s of signal for its first fix:
the ephemeris arrives in 30 s frames.

Only a file is ever opened: GNSS-SDR never touches a radio here, and it has
no transmit path.
"""

from __future__ import annotations

import io
import math
import os
import re
import secrets
import shutil
import stat
import statistics
import subprocess
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

from .. import procio, sigmf_io

ITEM = {  # SigMF datatype -> (GNSS-SDR item_type, data type adapter)
    "ci16_le": ("ishort", "Ishort_To_Complex"),
    "ci8": ("ibyte", "Ibyte_To_Complex"),
    "cf32_le": ("gr_complex", "Pass_Through"),
}
FIRST_FIX_S = 40.0  # GNSS-SDR needs this much signal before it can fix
NMEA_MAX_BYTES = 1 << 20
NMEA_MAX_LINE = 160
NMEA_MAX_FIXES = 4096
# GNSS-SDR's console reports every channel's tracking and each PVT epoch. A
# long fix stays well below this; a run over it is stopped and reports no fix.
RECEIVER_STDOUT_MAX = 8 * 1024 * 1024
RECEIVER_STDERR_MAX = 2 * 1024 * 1024
POSITION = re.compile(
    r"Position at (?P<when>\S+ \S+) UTC using (?P<n>\d+) observations is "
    r"Lat = (?P<lat>-?[\d.]+) \[deg\], Long = (?P<lon>-?[\d.]+) \[deg\], "
    r"Height\s*=\s*(?P<alt>-?[\d.]+) \[m\]"
)
TRACKING = re.compile(
    r"Tracking of GPS L1 C/A signal started on channel \d+ for satellite GPS PRN (\d+)"
)
CN0 = re.compile(r"satellite GPS PRN (\d+).*?with CN0=(\d+) dB-Hz")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class ReceiverError(RuntimeError):
    pass


def find_gnss_sdr() -> str | None:
    return shutil.which("gnss-sdr")


def internal_rate(rate: float) -> tuple[float, bool]:
    """(rate GNSS-SDR works at, whether to resample). Above ~4.1 MS/s an
    integer decimation brings it to 2-4 MS/s (GPS C/A needs 2.046 MS/s)."""
    if rate <= 4.1e6:
        return rate, False
    k = int(rate // 2.0e6)
    while k > 1 and rate / k < 2.046e6:
        k -= 1
    return rate / k, True


def config(
    data: Path,
    datatype: str,
    rate: float,
    out: Path,
    doppler_max: float = 10_000.0,
    *,
    nmea_name: str = "fix.nmea",
) -> str:
    """The GNSS-SDR configuration for one recording centred on L1."""
    if datatype not in ITEM:
        raise ReceiverError(
            f"GNSS-SDR cannot read {datatype} recordings here (use {', '.join(ITEM)})"
        )
    if rate < 2.046e6:
        raise ReceiverError(f"{rate / 1e6:g} MS/s is too slow: GPS C/A needs 2.046 MS/s or more")
    item, adapter = ITEM[datatype]
    fs, resample = internal_rate(rate)
    lines = [
        "; written by sdrdsp gps fix (sdrdsp/gnss/receiver.py)",
        "[GNSS-SDR]",
        f"GNSS-SDR.internal_fs_sps={fs:.0f}",
        "SignalSource.implementation=File_Signal_Source",
        f"SignalSource.filename={data}",
        f"SignalSource.item_type={item}",
        f"SignalSource.sampling_frequency={rate:.0f}",
        "SignalSource.samples=0",
        "SignalSource.repeat=false",
        "SignalSource.enable_throttle_control=false",
        "SignalConditioner.implementation=Signal_Conditioner",
        f"DataTypeAdapter.implementation={adapter}",
        "InputFilter.implementation=Pass_Through",
        "InputFilter.input_item_type=gr_complex",
        "InputFilter.output_item_type=gr_complex",
        "InputFilter.item_type=gr_complex",
    ]
    if resample:
        lines += [
            "Resampler.implementation=Direct_Resampler",
            f"Resampler.sample_freq_in={rate:.0f}",
            f"Resampler.sample_freq_out={fs:.0f}",
            "Resampler.item_type=gr_complex",
        ]
    else:
        lines += ["Resampler.implementation=Pass_Through", "Resampler.item_type=gr_complex"]
    lines += [
        "Channels_1C.count=8",
        "Channels.in_acquisition=1",
        "Channel.signal=1C",
        "Acquisition_1C.implementation=GPS_L1_CA_PCPS_Acquisition",
        "Acquisition_1C.item_type=gr_complex",
        "Acquisition_1C.coherent_integration_time_ms=1",
        "Acquisition_1C.pfa=0.01",
        f"Acquisition_1C.doppler_max={max(5000, math.ceil(doppler_max / 250) * 250)}",
        "Acquisition_1C.doppler_step=250",
        "Tracking_1C.implementation=GPS_L1_CA_DLL_PLL_Tracking",
        "Tracking_1C.item_type=gr_complex",
        "Tracking_1C.pll_bw_hz=35.0",
        "Tracking_1C.dll_bw_hz=2.0",
        "TelemetryDecoder_1C.implementation=GPS_L1_CA_Telemetry_Decoder",
        "Observables.implementation=Hybrid_Observables",
        "PVT.implementation=RTKLIB_PVT",
        "PVT.positioning_mode=Single",
        "PVT.iono_model=Broadcast",
        "PVT.trop_model=Saastamoinen",
        "PVT.output_rate_ms=1000",
        "PVT.display_rate_ms=1000",
        f"PVT.output_path={out}",
        f"PVT.nmea_dump_filename={nmea_name}",
        "PVT.flag_nmea_tty_port=false",
        "PVT.flag_rtcm_server=false",
        "PVT.flag_rtcm_tty_port=false",
        "PVT.enable_monitor=false",
    ]
    return "\n".join(lines) + "\n"


def _valid_fix(lat: float, lon: float, alt: float, sats: int) -> bool:
    return -90 <= lat <= 90 and -180 <= lon <= 180 and math.isfinite(alt) and 4 <= sats <= 32


def parse_output(text: str) -> dict:
    """Positions, tracked satellites and C/N0 from GNSS-SDR's console output."""
    text = ANSI.sub("", text)
    fixes = []
    for m in POSITION.finditer(text):
        try:
            lat, lon, alt, sats = float(m["lat"]), float(m["lon"]), float(m["alt"]), int(m["n"])
        except ValueError:
            continue
        if _valid_fix(lat, lon, alt, sats):
            fixes.append({"when": m["when"], "sats": sats, "lat": lat, "lon": lon, "alt": alt})
    tracked = sorted({int(p) for p in TRACKING.findall(text)})
    cn0: dict[int, int] = {}
    for prn, v in CN0.findall(text):
        cn0[int(prn)] = int(v)
    return {"fixes": fixes, "tracked": tracked, "cn0": cn0}


def _dist_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    k = 111_320.0
    dlon = math.remainder(a[1] - b[1], 360)
    return math.hypot((a[0] - b[0]) * k, dlon * k * math.cos(math.radians(a[0])))


def summarise(fixes: list[dict]) -> dict | None:
    """One position from many: the median, and how far the fixes spread (95%)."""
    if not fixes:
        return None
    # The first seconds of a solution wander; use the later half when there are many.
    use = fixes[len(fixes) // 2 :] if len(fixes) >= 10 else fixes
    lat = statistics.median(f["lat"] for f in use)
    # A stationary antenna can see both sides of the antimeridian.
    origin = use[0]["lon"]
    delta = statistics.median(math.remainder(f["lon"] - origin, 360) for f in use)
    lon = math.remainder(origin + delta, 360)
    alt = statistics.median(f["alt"] for f in use)
    d = sorted(_dist_m((f["lat"], f["lon"]), (lat, lon)) for f in use)
    spread = d[min(len(d) - 1, int(0.95 * len(d)))]
    summary = {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "alt": round(alt, 1),
        "fixes": len(fixes),
        "sats": max(f["sats"] for f in use),
        "spread_m": round(spread, 1),
        "first": fixes[0]["when"],
        "last": fixes[-1]["when"],
    }
    if "hdop" in use[0]:
        summary["hdop"] = round(statistics.median(f["hdop"] for f in use), 2)
    return summary


def _degrees(value: str, hemisphere: str, positive: str, negative: str) -> float:
    width = 2 if positive == "N" else 3
    if hemisphere not in (positive, negative) or not re.fullmatch(
        rf"[0-9]{{{width}}}[0-5][0-9](?:\.[0-9]+)?", value
    ):
        raise ValueError("invalid NMEA coordinate")
    degrees = int(value[:width]) + float(value[width:]) / 60
    return degrees if hemisphere == positive else -degrees


def _gga(parts: list[str]) -> dict:
    # Accept satellite solutions only. NMEA quality 6–8 includes dead
    # reckoning, manual input and simulation.
    if parts[6] not in {"1", "2", "4", "5"} or parts[10] != "M" or parts[12] != "M":
        raise ValueError("no GNSS position with height in metres")
    if not re.fullmatch(r"(?:[01]\d|2[0-3])[0-5]\d[0-5]\d(?:\.\d+)?", parts[1]):
        raise ValueError("invalid GGA UTC")
    lat = _degrees(parts[2], parts[3], "N", "S")
    lon = _degrees(parts[4], parts[5], "E", "W")
    sats, hdop = int(parts[7]), float(parts[8])
    # Convert mean sea level height to ellipsoidal height for the clock model.
    alt = float(parts[9]) + float(parts[11])
    if not _valid_fix(lat, lon, alt, sats) or not 0 < hdop < 99.99:
        raise ValueError("invalid GGA fix")
    return {"lat": lat, "lon": lon, "alt": alt, "when": parts[1], "sats": sats, "hdop": hdop}


def read_nmea(path: Path) -> tuple[list[dict], list[dict]]:
    """Valid GGA positions and last complete GSV sky from a bounded NMEA dump."""
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with open(path, "rb", opener=lambda name, mode: os.open(name, mode | flags)) as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return [], []
            data = fh.read(NMEA_MAX_BYTES + 1)
    except OSError:
        return [], []
    if len(data) > NMEA_MAX_BYTES:
        return [], []
    fixes: deque[dict] = deque(maxlen=NMEA_MAX_FIXES)
    block: dict[int, dict] = {}
    last: list[dict] = []
    expected = None
    for raw in io.BytesIO(data):
        if not raw.startswith((b"$GPGGA,", b"$GNGGA,", b"$GPGSV,", b"$GNGSV,")):
            continue
        if len(raw) > NMEA_MAX_LINE:
            expected = None
            continue
        sentence, _, check = raw[1:].rstrip(b"\r\n").partition(b"*")
        if not re.fullmatch(rb"[0-9A-Fa-f]{2}", check):
            expected = None
            continue
        checksum = 0
        for byte in sentence:
            checksum ^= byte
        if checksum != int(check, 16):
            expected = None
            continue
        try:
            parts = sentence.decode("ascii").split(",")
            if parts[0].endswith("GGA"):
                fixes.append(_gga(parts))
                continue
            total, idx, count = map(int, parts[1:4])
            groups = min(4, count - (idx - 1) * 4)
            if (
                not 1 <= idx <= total <= 8
                or total != (count + 3) // 4
                or (len(parts) - 4) // 4 != groups
            ):
                expected = None
                continue
            if idx == 1:
                block = {}
            elif expected != (parts[0], total, idx, count):
                expected = None
                continue
            for k in range(4, len(parts) - 3, 4):
                prn = int(parts[k])
                el, az = int(parts[k + 1]), int(parts[k + 2])
                cn0 = int(parts[k + 3]) if parts[k + 3] else None
                if not (1 <= prn <= 32 and 0 <= el <= 90 and 0 <= az <= 359):
                    raise ValueError("invalid GPS satellite")
                if cn0 is not None and not 0 <= cn0 <= 99:
                    raise ValueError("invalid C/N0")
                block[prn] = {"prn": prn, "elevation": el, "azimuth": az, "cn0_dbhz": cn0}
            if idx == total:
                expected = None
                if len(block) == count:
                    last = [block[k] for k in sorted(block)]
            else:
                expected = (parts[0], total, idx + 1, count)
        except (IndexError, ValueError):
            expected = None
    return list(fixes), last


def nmea_satellites(path: Path) -> list[dict]:
    return read_nmea(path)[1]


def fix(
    meta_path: str | Path,
    workdir: str | Path,
    doppler_max: float = 10_000.0,
    timeout: float | None = None,
    binary: str | None = None,
) -> dict:
    """Run GNSS-SDR on a SigMF recording; the fix, satellites and the nav file."""
    meta = sigmf_io.read_meta(meta_path)
    centre = meta["frequency"]
    if centre and abs(centre - 1575.42e6) > 1e3:
        raise ReceiverError(
            f"the recording is centred at {centre / 1e6:.4f} MHz; GNSS-SDR needs it on "
            "GPS L1, 1575.42 MHz (sdrdsp gps record does that)"
        )
    binary = binary or find_gnss_sdr()
    if not binary:
        raise ReceiverError(
            "gnss-sdr is not installed: sudo apt install gnss-sdr "
            "(or sudo sdrbox extras install more-decoders)"
        )
    data = meta["data"]
    bps = sigmf_io.DATATYPES[meta["datatype"]][0]
    seconds = data.stat().st_size / bps / meta["sample_rate"]
    work = Path(workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    # Never accept a fix left behind by a previous run in a reused workdir.
    nmea = work / "fix.nmea"
    if os.path.lexists(nmea):
        nmea = work / f"fix-{secrets.token_hex(8)}.nmea"
    conf = work / "gnss-sdr.conf"
    conf.write_text(
        config(
            data.resolve(),
            meta["datatype"],
            meta["sample_rate"],
            work,
            doppler_max,
            nmea_name=nmea.name,
        )
    )
    timeout = timeout or 120 + 3 * seconds
    try:
        proc = procio.run_bounded(
            [binary, f"--config_file={conf}", f"--log_dir={work}"],
            timeout=timeout,
            stdout_limit=RECEIVER_STDOUT_MAX,
            stderr_limit=RECEIVER_STDERR_MAX,
            cwd=work,
        )
    except subprocess.TimeoutExpired:
        raise ReceiverError(f"gnss-sdr took longer than {timeout:.0f} s and was stopped") from None
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    (work / "gnss-sdr.out").write_text(ANSI.sub("", out))
    parsed = parse_output(out)
    # GNSS-SDR's console wording varies. Prefer it when available and never
    # count the same observations twice by combining the two streams.
    gga, sats = read_nmea(nmea)
    position = summarise(parsed["fixes"] or gga) if proc.returncode == 0 else None
    if position is not None:
        position["source"] = "console" if parsed["fixes"] else "nmea-gga"
    navs = sorted(p for p in work.iterdir() if re.search(r"\.(\d\dN|\d\dP|rnx)$", p.name))
    result = {
        "ok": position is not None,
        "seconds": round(seconds, 1),
        "position": position,
        "tracked": parsed["tracked"],
        "satellites": sats,
        "nav_files": [str(p) for p in navs],
        "workdir": str(work),
        "returncode": proc.returncode,
        "processed": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if position is None:
        tail = [ln for ln in ANSI.sub("", out).splitlines() if ln.strip()][-3:]
        if proc.returncode:
            why = f"GNSS-SDR exited with status {proc.returncode}"
        elif seconds < FIRST_FIX_S:
            why = f"{seconds:.0f} s of signal: GNSS-SDR needs about {FIRST_FIX_S:.0f} s for a fix"
        elif not parsed["tracked"]:
            why = "no satellite tracked: antenna, bias tee (active antenna) or gain?"
        elif len(parsed["tracked"]) < 4:
            why = f"only {len(parsed['tracked'])} satellites tracked; a fix needs 4"
        else:
            why = "satellites tracked but no fix yet: a longer recording may help"
        result["why"] = why
        result["log_tail"] = tail
    return result
