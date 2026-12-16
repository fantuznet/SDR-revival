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

import math
import re
import shutil
import statistics
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from .. import sigmf_io

ITEM = {  # SigMF datatype -> (GNSS-SDR item_type, data type adapter)
    "ci16_le": ("ishort", "Ishort_To_Complex"),
    "ci8": ("ibyte", "Ibyte_To_Complex"),
    "cf32_le": ("gr_complex", "Pass_Through"),
}
FIRST_FIX_S = 40.0  # GNSS-SDR needs this much signal before it can fix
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


def config(data: Path, datatype: str, rate: float, out: Path, doppler_max: float = 10_000.0) -> str:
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
        "PVT.nmea_dump_filename=fix.nmea",
        "PVT.flag_nmea_tty_port=false",
        "PVT.flag_rtcm_server=false",
        "PVT.flag_rtcm_tty_port=false",
        "PVT.enable_monitor=false",
    ]
    return "\n".join(lines) + "\n"


def parse_output(text: str) -> dict:
    """Positions, tracked satellites and C/N0 from GNSS-SDR's console output."""
    text = ANSI.sub("", text)
    fixes = []
    for m in POSITION.finditer(text):
        fixes.append(
            {
                "when": m["when"],
                "sats": int(m["n"]),
                "lat": float(m["lat"]),
                "lon": float(m["lon"]),
                "alt": float(m["alt"]),
            }
        )
    tracked = sorted({int(p) for p in TRACKING.findall(text)})
    cn0: dict[int, int] = {}
    for prn, v in CN0.findall(text):
        cn0[int(prn)] = int(v)
    return {"fixes": fixes, "tracked": tracked, "cn0": cn0}


def _dist_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    k = 111_320.0
    return math.hypot((a[0] - b[0]) * k, (a[1] - b[1]) * k * math.cos(math.radians(a[0])))


def summarise(fixes: list[dict]) -> dict | None:
    """One position from many: the median, and how far the fixes spread (95%)."""
    if not fixes:
        return None
    # The first seconds of a solution wander; use the later half when there are many.
    use = fixes[len(fixes) // 2 :] if len(fixes) >= 10 else fixes
    lat = statistics.median(f["lat"] for f in use)
    lon = statistics.median(f["lon"] for f in use)
    alt = statistics.median(f["alt"] for f in use)
    d = sorted(_dist_m((f["lat"], f["lon"]), (lat, lon)) for f in use)
    spread = d[min(len(d) - 1, int(0.95 * len(d)))]
    return {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "alt": round(alt, 1),
        "fixes": len(fixes),
        "sats": max(f["sats"] for f in use),
        "spread_m": round(spread, 1),
        "first": fixes[0]["when"],
        "last": fixes[-1]["when"],
    }


def nmea_satellites(path: Path) -> list[dict]:
    """Elevation, azimuth and SNR of every satellite in the last GSV block."""
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return []
    block: dict[int, dict] = {}
    last: dict[int, dict] = {}
    for ln in lines:
        if not ln.startswith(("$GPGSV", "$GNGSV")):
            continue
        parts = ln.split("*")[0].split(",")
        try:
            total, idx = int(parts[1]), int(parts[2])
        except (IndexError, ValueError):
            continue
        if idx == 1:
            block = {}
        for k in range(4, len(parts) - 3, 4):
            try:
                prn = int(parts[k])
            except ValueError:
                continue

            def num(s: str) -> float | None:
                try:
                    return float(s)
                except ValueError:
                    return None

            block[prn] = {
                "prn": prn,
                "elevation": num(parts[k + 1]),
                "azimuth": num(parts[k + 2]),
                "cn0_dbhz": num(parts[k + 3]),
            }
        if idx == total:
            last = dict(block)
    return [last[k] for k in sorted(last)]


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
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    conf = work / "gnss-sdr.conf"
    conf.write_text(
        config(data.resolve(), meta["datatype"], meta["sample_rate"], work, doppler_max)
    )
    timeout = timeout or 120 + 3 * seconds
    try:
        proc = subprocess.run(
            [binary, f"--config_file={conf}", f"--log_dir={work}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=work,
        )
    except subprocess.TimeoutExpired:
        raise ReceiverError(f"gnss-sdr took longer than {timeout:.0f} s and was stopped") from None
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    (work / "gnss-sdr.out").write_text(ANSI.sub("", out))
    parsed = parse_output(out)
    position = summarise(parsed["fixes"])
    navs = sorted(p for p in work.iterdir() if re.search(r"\.(\d\dN|\d\dP|rnx)$", p.name))
    sats = nmea_satellites(work / "fix.nmea")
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
        if seconds < FIRST_FIX_S:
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
