"""Compare stock and candidate sdrbox bench reports or review individual R2 runs offline."""

import argparse
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdrbox" / "src"))

from sdrbox.fileio import read_regular_bytes

from sdrbox import bodnar

MAX_BYTES = 1 << 20  # per file, two reports and up to four clock snapshots
MAX_RADIOS = 64
MAX_STOCK_REPORTS = 64  # read one at a time
REPORT_ERRORS = (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError)
CLOCK_WINDOW = 120  # seconds on either side of a run
METRICS = (
    "elapsed",
    "samples",
    "rate_configured",
    "rate_measured",
    "rate_error_pct",
    "overflows",
    "lost_s",
    "timeouts",
    "errors",
    "noise_dbfs",
    "dc_dbfs",
    "carrier_offset_hz",
    "carrier_snr_db",
    "ppm",
)


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def number(value, *, positive=False):
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or abs(value) > sys.float_info.max / 2
        or (positive and value <= 0)
    ):
        raise ValueError("invalid measurement")
    return value


def identifier(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or not value.isprintable()
    ):
        raise ValueError("invalid identifier")
    return value


def read_json(path, *, bench=False):
    raw = read_regular_bytes(path, MAX_BYTES).data.decode("utf-8").strip()
    # --json on stdout adds a progress line and a save notification.
    if bench and raw.startswith("Streaming "):
        raw, _, footer = raw.partition("\n")[2].rpartition("\n")
        if not footer.startswith(("Saved ", "(could not write to ")):
            raise ValueError("incomplete output")
    report = json.loads(raw, object_pairs_hook=unique_fields)
    if not isinstance(report, dict):
        raise ValueError("invalid report")
    return report


def load(path):
    report = read_json(path, bench=True)
    results, skipped = report["results"], report["skipped"]
    if (
        not isinstance(results, list)
        or not isinstance(skipped, list)
        or not results
        or len(results) + len(skipped) > MAX_RADIOS
        or not isinstance(report["together"], bool)
    ):
        raise ValueError("invalid report")
    number(report["seconds"], positive=True)
    if report["carrier"] is not None:
        number(report["carrier"], positive=True)
    if report.get("host"):
        identifier(report["host"])
    radios = {}
    for row in results:
        name = identifier(row["device"])
        identifier(row["driver"])
        if (
            name in radios
            or row["status"] not in ("PASS", "WARN", "FAIL")
            or type(row["exit_code"]) is not int
        ):
            raise ValueError("invalid result")
        m = row["measurements"]
        if m is not None:
            if (
                not isinstance(m, dict)
                or m["event"] != "bench"
                or m["driver"] not in (row["driver"], "simulate")
            ):
                raise ValueError("invalid source")
            for key in ("freq", "rate"):
                number(m[key], positive=True)
            for key in (*METRICS, "carrier", "gain"):
                if m.get(key) is not None:
                    number(m[key])
            for key in ("samples", "overflows", "timeouts", "errors"):
                if m.get(key) is not None and (type(m[key]) is not int or m[key] < 0):
                    raise ValueError("invalid count")
            if m.get("lost_s") is not None and m["lost_s"] < 0:
                raise ValueError("invalid loss")
            for key in ("device", "gain_stages"):
                if m.get(key) is not None:
                    identifier(m[key])
        radios[name] = row
    return report, radios


def airspy_serial(text, *, selector=False):
    """Compare the entire hexadecimal serial, never just a matching suffix."""
    prefix = "airspy:serial=" if selector else ""
    match = re.fullmatch(prefix + r"(?:0[xX])?([a-fA-F0-9]{1,16})", text or "")
    return int(match[1], 16) if match else 0


def r2_problem(report, radios, name):
    """Check one observation after the two runs have passed the common checks."""
    if name not in radios or radios[name]["driver"] != "airspy":
        return "expected a named Airspy result"
    if not report.get("host") or not report.get("time"):
        return "missing host or run time"
    number(report["time"], positive=True)
    serials = set()
    for row in radios.values():
        measured = row["measurements"]
        if measured["driver"] == "simulate" or row["status"] != "PASS":
            return "all receivers must report PASS without simulation"
        checks = row.get("checks")
        if (
            not isinstance(checks, list)
            or not checks
            or any(
                not isinstance(check, list) or len(check) != 3 or check[1] not in ("PASS", "INFO")
                for check in checks
            )
        ):
            return "missing, malformed or unsuccessful bench checks"
        required = {"sample rate", "dropped samples"}
        if report["carrier"] is not None:
            required.add("clock")
        if not required.issubset({label for label, status, _ in checks if status == "PASS"}):
            return "missing required bench verdict"
        if row["driver"] == "airspy":
            serial = airspy_serial(measured.get("device"), selector=True)
            if not serial or serial in serials:
                return "missing or ambiguous Airspy serial"
            serials.add(serial)
    m = radios[name]["measurements"]
    carrier = report["carrier"]
    if m.get("carrier") != carrier or not 24e6 <= m["freq"] <= 1700e6:
        return "expected a native R2 tuning with the reported carrier"
    stages = (m.get("gain_stages") or "").upper().split(",")
    if (
        m.get("gain") is None
        or not 0 <= m["gain"] <= 21
        or len(stages) != 3
        or {s.partition("=")[0] for s in stages} != {"LNA", "MIX", "VGA"}
        or any(not re.fullmatch(r"[A-Z]+=(?:[0-9]|1[0-5])", s) for s in stages)
    ):
        return "need a gain step and LNA, mixer and VGA settings"
    if m.get("noise_dbfs") is None or m["noise_dbfs"] <= -200 or m.get("dc_dbfs") is None:
        return "missing level evidence or silent samples"
    # sdrdsp omits lost_s when it detects no loss. It always emits the counts.
    for key in ("overflows", "timeouts", "errors"):
        if m.get(key) != 0:
            return f"{key} missing or nonzero"
    if "lost_s" in m and m["lost_s"] != 0:
        return "invalid or nonzero lost_s"
    seconds, elapsed = report["seconds"], m["elapsed"]
    minimum = 30 if carrier else 60  # docs/bringup.md
    if seconds < minimum or not seconds - 0.0005 <= elapsed <= seconds + 1.001:
        return f"need at least {minimum} s and elapsed time consistent with the request"
    rate, actual = m["rate"], m.get("rate_measured")
    if (
        rate not in (2.5e6, 10e6)
        or m.get("rate_configured") is None
        or abs(m["rate_configured"] - rate) > 1
    ):
        return "expected a configured R2 rate of 2.5 or 10 MS/s"
    if actual is None or abs(actual - rate) > 0.005 * rate:
        return "measured rate missing or outside 0.5% of request"
    # summarize() rounds elapsed to 1 ms, throughput to 0.1 S/s and error to 0.001%.
    if abs(m["samples"] - elapsed * actual) > 0.0005 * actual + elapsed * 0.05 + 1:
        return "sample count disagrees with elapsed time and measured rate"
    if (
        m.get("rate_error_pct") is None
        or abs(m["rate_error_pct"]) > 0.5
        or abs(m["rate_error_pct"] - (actual - rate) * 100 / rate) > 0.000503
    ):
        return "missing or inconsistent rate error"
    if carrier is None:
        if any(m.get(key) is not None for key in ("carrier_offset_hz", "carrier_snr_db", "ppm")):
            return "carrier readings without a carrier"
    else:
        if (
            m.get("carrier_snr_db") is None
            or m["carrier_snr_db"] < 10
            or m.get("ppm") is None
            or abs(m["ppm"]) > 0.2
        ):
            return "need a carrier at 10 dB SNR or better and clock error within 0.2 ppm"
        offset = m.get("carrier_offset_hz")
        if (
            offset is None
            or not 0 < abs(carrier - m["freq"]) < rate / 2
            or not 1000 < abs(offset) < rate / 2
        ):
            return "missing or out-of-band carrier offset"
        observed = m["freq"] + offset
        if abs((carrier - observed) * 1e6 / observed - m["ppm"]) > 0.001:
            return "clock error disagrees with carrier offset"
    return None


class ClockProblem(Exception):
    """A saved snapshot cannot support this comparison."""


def clock_rows(snapshot, field, limit=MAX_RADIOS):
    rows = snapshot[field]
    if (
        not isinstance(rows, list)
        or len(rows) > limit
        or not all(isinstance(r, dict) for r in rows)
    ):
        raise ValueError("invalid clock rows")
    return rows


def check_reference(snapshot, name, serial, earliest, latest):
    """Join the named configuration to a unique, fresh reading by full serial."""
    key = f"airspy:{serial:x}"
    devices = [d for d in clock_rows(snapshot, "devices") if d["name"] == name or d["radio"] == key]
    radios = [
        r
        for r in clock_rows(snapshot, "radios")
        if r["key"] == key or (r["kind"] == "airspy" and airspy_serial(r["serial"]) == serial)
    ]
    if len(devices) != 1 or len(radios) != 1:
        raise ClockProblem("missing or ambiguous Airspy identity")
    device, radio = devices[0], radios[0]
    if (
        device["name"] != name
        or device["driver"] != "airspy"
        or device["radio"] != key
        or device["reading"] != radio
        or radio["kind"] != "airspy"
        or radio["key"] != key
        or airspy_serial(radio["serial"]) != serial
        or radio["board"] != "Airspy R0/R2"
    ):
        raise ClockProblem("Airspy identity differs from trial")
    if (
        device["clock"] != "external"
        or device["state"] != "external"
        or device["agrees"] is not True
        or radio["state"] != "external"
        or radio["live"] is not True
        or radio["why_old"] != ""
        or radio["in_use_by"] != []
    ):
        raise ClockProblem("need a live Airspy reading with external clock selected")
    checked, now = number(radio["checked"], positive=True), number(snapshot["now"], positive=True)
    if not earliest <= checked <= now <= latest or number(radio["age_s"]) != round(
        now - checked, 1
    ):
        raise ClockProblem(f"clock timestamps outside the expected {CLOCK_WINDOW} s window")
    return checked, now


def reference_output(snapshot, name):
    """Read the configured cable and validate the saved Bodnar divider settings offline."""
    feeds = snapshot["gpsdo_feeds"]
    if (
        not isinstance(snapshot["gpsdo_serial"], str)
        or not isinstance(feeds, dict)
        or any(not isinstance(v, list) or len(v) > MAX_RADIOS for v in feeds.values())
    ):
        raise ValueError("invalid GPSDO configuration")
    try:
        conf = bodnar.parse_conf({"serial": snapshot["gpsdo_serial"], "feeds": feeds})
    except ValueError:
        raise ClockProblem("invalid GPSDO serial or feeds") from None
    feed = next((n for n, names in conf.feeds.items() if name in names), None)
    if feed is None:
        raise ClockProblem("missing configured GPSDO feed")
    clocks = clock_rows(snapshot, "bodnar", bodnar.MAX_DEVICES)
    if not all(isinstance(c["serial"], str) for c in clocks):
        raise ValueError("invalid clock serial")
    if conf.serial:
        clocks = [c for c in clocks if c["serial"].lower() == conf.serial.lower()]
    if len(clocks) != 1:
        raise ClockProblem("missing or ambiguous GPSDO")
    clock = clocks[0]
    pid, serial = clock["product_id"], clock["serial"]
    if (
        clock["identity_ok"] is not True
        or clock["command_identity_ok"] is not True
        or clock["only_clock"] is not False
        or not bodnar.usable_serial(serial)
        or pid not in bodnar.MODELS
        or clock["supported"] is not True
        or clock["error"] != ""
    ):
        raise ClockProblem("need a uniquely identified Leo Bodnar LBE-1418 or Mini")
    status = clock["status"]
    if (
        not status
        or status["error"] != ""
        or any(status[k] is not True for k in ("locked", "sat_lock", "pll_lock"))
        or type(status["loss_count"]) is not int
        or not 0 <= status["loss_count"] <= 255
    ):
        raise ClockProblem("missing GPS lock, PLL lock or loss counter")
    count = bodnar.MODELS[pid][1]
    settings = clock["settings"]
    if not settings or feed > count or clock["outputs"] != count:
        raise ClockProblem("missing GPSDO settings or output")
    try:
        plan = bodnar.Settings.from_json(settings["raw"])
    except bodnar.BodnarError:
        raise ClockProblem("invalid GPSDO divider settings") from None
    if settings != bodnar.settings_view(plan, count):
        raise ClockProblem("GPSDO outputs disagree with divider settings")
    output = settings["outputs"][feed - 1]
    if (
        type(output["n"]) is not int
        or output["enabled"] is not True
        or output["exact"] is not True
        or output["hz"] != bodnar.REFERENCE_HZ
    ):
        raise ClockProblem("configured GPSDO output must be enabled at exactly 10 MHz")
    return (serial.lower(), pid, identifier(clock["firmware"]), feed, plan), status["loss_count"]


def gpsdo_problem(stock, candidate, name, paths):
    # The report timestamps the end of the entire batch, not individual streams.
    if len(stock[1]) != 1:
        return "GPSDO checks need a single-radio trial"
    reference = None
    previous_end = 0
    trials = (
        ("stock", stock, paths[:2]),
        ("candidate", candidate, paths[2:]),
    )
    # Either trial may come first. The same snapshots cannot bracket both.
    for label, (report, radios), pair in sorted(trials, key=lambda trial: trial[1][0]["time"]):
        m = radios[name]["measurements"]
        serial = airspy_serial(m["device"], selector=True)
        end = report["time"]
        start = end - m["elapsed"]
        losses = []
        for side, path, earliest, latest in (
            ("before", pair[0], start - CLOCK_WINDOW, start),
            ("after", pair[1], end, end + CLOCK_WINDOW),
        ):
            snapshot = read_json(path)
            try:
                checked, now = check_reference(snapshot, name, serial, earliest, latest)
                if checked <= previous_end:
                    raise ClockProblem("overlapping GPSDO trials")
                output, count = reference_output(snapshot, name)
                if reference is not None and reference != output:
                    raise ClockProblem("GPSDO identity, feed or settings changed")
            except ClockProblem as exc:
                return f"{label} {side} snapshot: {exc}"
            reference = output
            previous_end = now
            losses.append(count)
        if losses[0] != losses[1]:
            return f"{label} GPSDO loss counter changed"
    return None


def compare(stock, candidate, check_r2=None, gpsdo=None):
    a, left = stock
    b, right = candidate
    problems = []
    for label, report in (("stock", a), ("candidate", b)):
        if report["skipped"]:
            problems.append(f"{label} skipped {len(report['skipped'])} radio(s)")
    for key in ("seconds", "together", "carrier"):
        if a[key] != b[key]:
            problems.append(f"{key} differs")
    if not a.get("host") or not b.get("host"):
        print("Host identity unavailable. Verify the test host manually.")
    elif a["host"] != b["host"]:
        problems.append("host differs")
    if left.keys() != right.keys():
        problems.append("radio names differ")
    for name in sorted(left.keys() & right.keys()):
        one, two = left[name], right[name]
        x, y = one["measurements"], two["measurements"]
        print(f"{name} ({one['driver']})  stock {one['status']}  candidate {two['status']}")
        if one["driver"] != two["driver"]:
            problems.append(f"{name} driver differs")
        if one["exit_code"] or two["exit_code"] or not x or not y:
            problems.append(f"{name} failed or has no measurements")
            continue
        if x["driver"] == "simulate" or y["driver"] == "simulate":
            print(f"{name} includes simulated data")
        elif not all((m.get("device") or "").partition(":serial=")[2] for m in (x, y)):
            print(f"{name} receiver serial unavailable, verify identity manually")
        if any(not m.get("samples") or not m.get("elapsed") or m["elapsed"] < 0 for m in (x, y)):
            problems.append(f"{name} has no usable stream")
        for key in ("driver", "freq", "rate", "carrier", "gain", "gain_stages", "device"):
            if key == "device" and (not x.get(key) or not y.get(key)):
                continue
            if (
                key == "device"
                and check_r2 is not None
                and one["driver"] == "airspy"
                and airspy_serial(x[key], selector=True) == airspy_serial(y[key], selector=True)
            ):
                continue
            if x.get(key) != y.get(key):
                problems.append(f"{name} {key} differs")
    if check_r2 is not None and not problems:
        for label, run in (("stock", stock), ("candidate", candidate)):
            if problem := r2_problem(*run, check_r2):
                problems.append(f"{label} {problem}")
        if not problems:
            start_a = a["time"] - left[check_r2]["measurements"]["elapsed"]
            start_b = b["time"] - right[check_r2]["measurements"]["elapsed"]
            if max(start_a, start_b) < min(a["time"], b["time"]):
                problems.append("overlapping R2 runs")
            if a["carrier"] is not None and abs(right[check_r2]["measurements"]["ppm"]) > abs(
                left[check_r2]["measurements"]["ppm"]
            ):
                problems.append("candidate absolute clock error increased")
        if gpsdo and not problems and (problem := gpsdo_problem(stock, candidate, check_r2, gpsdo)):
            problems.append(problem)
    if problems:
        print("Cannot compare runs. " + ", ".join(problems))
        return 1
    print(
        f"{a['seconds']:g} s per radio, together={a['together']}. Change = candidate minus stock."
    )
    for name, row in left.items():
        x, y = row["measurements"], right[name]["measurements"]
        print(f"\n{name} at {x['freq']:g} Hz, {x['rate']:g} S/s")
        print(f"{'Metric':<20} {'Stock':>14} {'Candidate':>14} {'Change':>14}")
        for key in METRICS:
            old, new = x.get(key), y.get(key)
            before = "n/a" if old is None else f"{old:.10g}"
            after = "n/a" if new is None else f"{new:.10g}"
            delta = "n/a" if old is None or new is None else f"{new - old:+.8g}"
            print(f"{key:<20} {before:>14} {after:>14} {delta:>14}")
    if check_r2 is not None:
        print("R2 report checks passed. Verify hardware, firmware and continuity separately.")
    if gpsdo:
        print("GPSDO snapshots agree at both ends of each run. Verify continuous lock separately.")
    return int(any(row["status"] == "FAIL" for rows in (left, right) for row in rows.values()))


def stock_summary(report, radios):
    """Apply the single-run part of --check-r2. Never echo paths or labels from the file."""
    if any((row["measurements"] or {}).get("driver") == "simulate" for row in radios.values()):
        return 1, "SIMULATION ONLY — excluded from stock review"
    if len(radios) != 1 or report["together"] or report["skipped"]:
        return 1, "REVIEW — need one receiver, no parallel or skipped radios"
    name, row = next(iter(radios.items()))
    m = row["measurements"]
    if not m:
        return 1, "REVIEW — no measurements"
    if row["driver"] != "airspy":
        return 1, "REVIEW — expected an Airspy"
    if any(m.get(key) is None for key in ("elapsed", "samples", "rate_measured")):
        return 1, "REVIEW — missing elapsed time, sample count or measured rate"

    if row["exit_code"]:
        problem = "receiver returned an error"
    elif m["freq"] != 100e6 or report["carrier"] is not None:
        problem = "expected 100 MHz without a carrier test"
    else:
        problem = r2_problem(report, radios, name)

    def metric(key):
        return f"{m[key]:g}" if m.get(key) is not None else "missing"

    loss = metric("lost_s") if "lost_s" in m else "omitted"
    verdict = f"REVIEW — {problem}" if problem else "within delivery targets"
    return int(bool(problem)), (
        f"{m['rate'] / 1e6:g} MS/s requested, {m['rate_measured'] / 1e6:.6f} MS/s measured, "
        f"{m['elapsed']:.3f} s, {m['samples']} I/Q pairs, "
        f"overflows {metric('overflows')}, timeouts {metric('timeouts')}, "
        f"errors {metric('errors')}, lost_s {loss} — {verdict}"
    )


def review_stock(paths):
    result = 0
    for index, path in enumerate(paths, 1):
        try:
            code, summary = stock_summary(*load(path))
        except REPORT_ERRORS:
            code, summary = 2, "unreadable or invalid bench report"
        print(f"Report {index} — {summary}")
        result = max(result, code)
    print("Delivery only. Confirm R2 identity, stock firmware, clock and continuity separately.")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "reports", type=Path, nargs="+", help="stock then candidate, or individual stock reports"
    )
    parser.add_argument(
        "--review-r2-stock",
        action="store_true",
        help="screen up to 64 individual stock reports at 100 MHz, without a candidate",
    )
    parser.add_argument(
        "--check-r2",
        metavar="NAME",
        help="require comparable R2 receive measurements for this radio",
    )
    parser.add_argument(
        "--gpsdo",
        nargs=4,
        type=Path,
        metavar=("STOCK_BEFORE", "STOCK_AFTER", "CANDIDATE_BEFORE", "CANDIDATE_AFTER"),
        help="check saved sdrbox clock --json snapshots for a single-radio --check-r2 trial",
    )
    args = parser.parse_intermixed_args(argv)
    if args.review_r2_stock:
        if args.check_r2 is not None or args.gpsdo:
            parser.error("--review-r2-stock cannot be combined with --check-r2 or --gpsdo")
        if len(args.reports) > MAX_STOCK_REPORTS:
            parser.error(f"at most {MAX_STOCK_REPORTS} reports per review")
        return review_stock(args.reports)
    if len(args.reports) != 2:
        parser.error("comparison requires a stock report and a candidate report")
    if args.gpsdo and args.check_r2 is None:
        parser.error("--gpsdo requires --check-r2 NAME")
    try:
        stock, candidate = args.reports
        return compare(load(stock), load(candidate), args.check_r2, args.gpsdo)
    except REPORT_ERRORS:
        print(
            "Expected valid sdrbox bench reports and any requested clock snapshots, "
            "up to 1 MiB and 64 radios each.",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
