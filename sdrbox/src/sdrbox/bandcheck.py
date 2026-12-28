"""Compare two fixed-gain noise checks, including surveys from separate boxes."""

from __future__ import annotations

import json
from pathlib import Path

from . import coverage, fileio, survey

MAX_EXPORT = 8 << 20  # at most two exports per invocation, read one at a time
MAX_ROWS = 65  # 64 bands in noisemap, plus one list of skipped bands
MATCH = ("driver", "rate", "gain", "gain_stages", "bias_tee", "bins")


def _path(run: dict, radio: str) -> dict:
    """Validate only the selected path. Never print free text from an imported file."""
    setup = run.get("setup", {})
    if not isinstance(setup, dict) or not isinstance(setup.get("receivers", []), list):
        raise ValueError("invalid survey receiver list")
    selected = None
    for rx in setup.get("receivers", []):
        if not isinstance(rx, dict):
            raise ValueError("invalid survey receiver")
        if rx.get("device") == radio:
            if selected is not None or not isinstance(rx.get("antenna", {}), dict):
                raise ValueError("invalid receive path in survey")
            selected = coverage.receive_path(rx.get("antenna", {}).get("receive_path"))
    return selected or {}


def _read(folder: survey.Folder, source: str, radio: str | None) -> tuple[bool, dict, int, dict]:
    path = folder._file(source) if survey.ID_RE.fullmatch(source) else Path(source)
    try:
        run, _ = fileio.read_json_object(path, MAX_EXPORT)
    except (OSError, ValueError) as exc:
        raise ValueError("use a saved survey ID or regular Survey JSON file up to 8 MiB") from exc
    noise = run.get("noise")
    if run.get("state") != "done" or type(run.get("demo")) is not bool:
        raise ValueError("use a finished survey with its simulation flag")
    if not isinstance(noise, dict) or not noise:
        raise ValueError("no noise check in this survey")
    if radio is None:
        if len(noise) != 1:
            raise ValueError("choose one receiver with --radio or --other-radio")
        radio = next(iter(noise))
    rows = noise.get(radio)
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError("expected 1 to 65 noise rows for the selected receiver")
    by_band = {}
    for raw in rows:
        if isinstance(raw, dict) and raw.get("error"):
            continue
        row = survey.checked_noise(raw) if isinstance(raw, dict) else None
        if (
            not row
            or type(raw["signals"]) is not int
            or any(k in raw and k not in row for k in ("adc_limited", "gain_stages", "bins"))
        ):
            raise ValueError("invalid noise reading in survey")
        band = tuple(row.pop("band"))
        if band in by_band:
            raise ValueError("duplicate band in the noise check")
        driver, power = raw.get("driver"), raw.get("bias_tee")
        row["driver"] = driver if isinstance(driver, str) and driver in survey.NOISE_GAIN else None
        row["bias_tee"] = power if type(power) is bool else None
        by_band[band] = row
    if not by_band:
        raise ValueError("no measured bands for the selected receiver")
    return run["demo"], by_band, len(rows) - len(by_band), _path(run, radio)


def _reason(a: dict | None, b: dict | None) -> str:
    if a is None or b is None:
        return "missing band"
    if max(a["clip_pct"], b["clip_pct"]) >= 0.01:
        return "clipping"
    if a.get("adc_limited") or b.get("adc_limited"):
        return "ADC floor"
    if any(
        not r["rate"]
        or not r.get("bins")
        or not r["driver"]
        or r["bias_tee"] is None
        or (r["driver"] in ("hackrf", "rtlsdr") and "adc_limited" not in r)
        for r in (a, b)
    ):
        return "incomplete settings"
    return ", ".join(k for k in MATCH if a.get(k) != b.get(k))


def compare(args, folder: survey.Folder) -> dict:
    if not args.id or (args.other_radio is not None and not args.against):
        raise ValueError("use survey bands ID_OR_FILE [--against ID_OR_FILE --other-radio NAME]")
    demo, left, omitted, path = _read(folder, args.id, args.radio)
    result = {"demo": demo, "omitted_rows": [omitted], "bands": []}
    right = {}
    changed = []
    if args.against:
        simulated, right, omitted, other = _read(folder, args.against, args.other_radio)
        if simulated != demo:
            raise ValueError("keep simulated and real surveys separate")
        result["omitted_rows"].append(omitted)
        changed = coverage.path_changes(path, other)
        result["path_changed"] = changed
    for lo, hi in sorted(left.keys() | right.keys()):
        a, b = left.get((lo, hi)), right.get((lo, hi))
        row = {"band_hz": [lo, hi], "a": a}
        if right:
            reason = _reason(a, b)
            if changed and not reason:
                reason = "receive path: " + ", ".join(changed)
            row.update(
                b=b,
                withheld=reason or None,
                signals_change=None if reason else b["signals"] - a["signals"],
                floor_change_db=None if reason else round(b["floor_db"] - a["floor_db"], 2),
            )
        result["bands"].append(row)
    return result


def _cell(r: dict | None) -> str:
    if not r:
        return "-"
    flag = " clip" if r["clip_pct"] >= 0.01 else " ADC" if r.get("adc_limited") else ""
    return f"{r['signals']} / {r['floor_db']:.1f}{flag}"


def report(args, folder: survey.Folder, out) -> int:
    try:
        result = compare(args, folder)
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if args.json:
        out.write(json.dumps(result, allow_nan=False) + "\n")
        return 0
    if result["demo"]:
        out.write("Simulated survey\n")
    pair = len(result["omitted_rows"]) == 2
    out.write("MHz | A peaks / floor dBFS")
    if pair:
        out.write(" | B peaks / floor dBFS | B-A peaks / floor dB or reason withheld")
    out.write("\n")
    for row in result["bands"]:
        lo, hi = row["band_hz"]
        out.write(f"{lo / 1e6:.10g}-{hi / 1e6:.10g} | {_cell(row['a'])}")
        if pair:
            change = (
                row["withheld"] or f"{row['signals_change']:+d} / {row['floor_change_db']:+.2f}"
            )
            out.write(f" | {_cell(row['b'])} | {change}")
        out.write("\n")
    if any(result["omitted_rows"]):
        out.write("Some bands were skipped or failed. Check the original surveys.\n")
    out.write("Peaks exceed the local floor by 10 dB. Traffic and interference vary with time.\n")
    return 0
