"""`sdrbox perf check` / `sdrbox perf baseline`: hold the signal side to a baseline.

    sdrbox perf check report.json --baseline perf/baselines.json
    sdrbox perf check first.json rerun.json ...   # best of several runs counts
    sdrbox perf baseline report.json --baseline perf/baselines.json

A baseline file keeps, per machine key (the report label in lowercase with
dashes, the CPU feature level and "volk" when VOLK was profiled, as sdrdsp
reports them, then "quick" or "full", e.g. "debian-trixie-x86-64-v3-quick"),
the value of every guarded number. Results say themselves how each number
may move (their `guard` field, written by sdrdsp; see
sdrdsp.txtiming.guard):

    min    higher is better: fail below baseline * (1 - tol) - abs
    max    lower is better:  fail above baseline * (1 + tol) + abs
    exact  must stay put:    fail further than abs + tol * |baseline| away

`norm` numbers are speeds or CPU costs: they are divided (speeds) or
multiplied (costs) by the run's machine speed index first, so a slower
runner is not read as a slower change. sdrdsp results with `realtime_x` and
no guard of their own get one: realtime_x may drop 40 % after that scaling,
cpu_per_channel may rise 80 %.

Software Vulkan uses the same index on both sides of a like-for-like
comparison. This compares raw performance while keeping the units of
existing baselines. Cross-profile comparisons still adjust for the CPU.

A guarded number with no baseline yet is listed as new (not a failure); a
baselined number that disappears, or whose benchmark is skipped or broken,
fails. Record new numbers with `sdrbox perf baseline` (the CI job summary
shows the entry to paste, too).
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = 1
SDRDSP_AREAS = ("stream", "dsp", "scans", "decoders", "tx")
DEFAULT_BASELINE = Path("perf/baselines.json")
NO_BASELINE = 3  # exit status: nothing to compare with (a re-run would not help)
DEFAULT_GUARDS = {
    "realtime_x": {"kind": "min", "tol": 0.4, "norm": True},
    "cpu_per_channel": {"kind": "max", "tol": 0.8, "norm": True},
}


# Units of the extra fields a result may guard (the value has its own unit).
FIELD_UNITS = {
    "realtime_x": "x realtime",
    "cpu_per_channel": "cores",
    "cpu_per_s": "cores",
    "samples_error": "samples",
    "peak_dbfs": "dBFS",
    "carrier_error_hz": "Hz",
    "tone_hz": "Hz",
    "baud_ppm": "ppm",
    "first_sample_ms": "ms",
    "longest_stall_ms": "ms",
    "latency_us": "us",
    "edge_error_us": "us",
    "jitter_us": "us",
    "underruns": "count",
    "decoded": "packets",
}


def _slug(text: object) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")


def machine_key(report: dict) -> str:
    """label, CPU feature level and VOLK profile (when sdrdsp reports them),
    mode: numbers from a machine with AVX-512 or a tuned VOLK never become
    the yardstick of one without."""
    env = report.get("sdrdsp") or {}
    parts = [_slug(report.get("label", ""))]
    if env.get("cpu_level"):
        parts.append(_slug(env["cpu_level"]))
    if env.get("volk_profiled"):
        parts.append("volk")
    parts.append("quick" if report.get("quick") else "full")
    return "-".join(p for p in parts if p)


def guards_of(result: dict) -> dict[str, dict]:
    if result.get("guard"):
        return dict(result["guard"])
    if result.get("area") not in SDRDSP_AREAS:
        return {}
    return {field: g for field, g in DEFAULT_GUARDS.items() if field in result}


def metric_id(result: dict, field: str) -> str:
    base = f"{result['area']} / {result['name']}"
    return base if field == "value" else f"{base} :: {field}"


def _software_vulkan(result: dict) -> bool:
    if result.get("area") != "dsp" or result.get("accel") != "vulkan":
        return False
    if "vulkan_type" in result:
        return result["vulkan_type"] == "cpu"
    # Earlier reports only label the type in "GPU: <device name> (<type>)".
    note = result.get("note")
    return isinstance(note, str) and note.startswith("GPU: ") and note.endswith(" (cpu)")


def _reference_index(entry: dict | None) -> float | None:
    index = (entry or {}).get("speed_index")
    if isinstance(index, int | float) and not isinstance(index, bool) and 0 < index < float("inf"):
        return index
    return None


def metrics(report: dict, *, vulkan_index: float | None = None) -> dict[str, dict]:
    """Every guarded number of a report: id -> {value, unit, guard} (value
    already scaled by the speed index where the guard says norm). Broken or
    skipped benchmarks map to {"missing": reason}."""
    index = (report.get("sdrdsp") or {}).get("speed_index") or 0
    out: dict[str, dict] = {}
    for r in report.get("results", []):
        # Lavapipe throughput does not track the single-core FFT speed index.
        speed = vulkan_index if vulkan_index and _software_vulkan(r) else index
        guards = guards_of(r)
        if r.get("skipped") or r.get("error"):
            # Its numbers are gone; any baseline of this benchmark then fails.
            out[f"{r['area']} / {r['name']}"] = {
                "missing": r.get("error") or r.get("note") or "skipped"
            }
            continue
        for field, g in guards.items():
            value = r.get(field)
            if isinstance(value, bool) or not isinstance(value, int | float):
                continue
            value = float(value)
            unit = r.get("unit", "") if field == "value" else FIELD_UNITS.get(field, "")
            if g.get("norm") and speed:
                value = value / speed if g["kind"] == "min" else value * speed
                unit += " ÷ speed" if g["kind"] == "min" else " × speed"
            out[metric_id(r, field)] = {"value": value, "unit": unit, "guard": g}
    return out


def best(
    reports: Sequence[dict], base: dict[str, dict], *, vulkan_index: float | None = None
) -> dict[str, dict]:
    """The best value of each number over several runs of the same commit."""
    merged: dict[str, dict] = {}
    for rep in reports:
        for k, m in metrics(rep, vulkan_index=vulkan_index).items():
            have = merged.get(k)
            if have is None or "missing" in have:
                merged[k] = m
                continue
            if "missing" in m:
                continue
            kind = m["guard"]["kind"]
            if kind == "min":
                better = m["value"] > have["value"]
            elif kind == "max":
                better = m["value"] < have["value"]
            else:
                ref = base.get(k, {}).get("value", have["value"])
                better = abs(m["value"] - ref) < abs(have["value"] - ref)
            if better:
                merged[k] = m
    return merged


def limit(guard: dict, baseline: float) -> tuple[float, float]:
    """(lowest, highest) allowed value."""
    tol, slack = guard.get("tol", 0.0), guard.get("abs", 0.0)
    kind = guard["kind"]
    if kind == "min":
        return baseline * (1 - tol) - slack, float("inf")
    if kind == "max":
        return float("-inf"), baseline * (1 + tol) + slack
    span = slack + tol * abs(baseline)
    return baseline - span, baseline + span


def _fmt(v: float) -> str:
    if v in (float("inf"), float("-inf")):
        return "–"
    if v == 0:
        return "0"
    a = abs(v)
    return f"{v:,.0f}" if a >= 1000 else f"{v:.1f}" if a >= 10 else f"{v:.3g}"


def check(
    reports: Sequence[dict], entry: dict | None, *, same_profile: bool = True
) -> tuple[bool, list[dict]]:
    """Compare; rows of {id, status, baseline, now, low, high, unit, delta}."""
    base = (entry or {}).get("metrics", {})
    index = _reference_index(entry) if same_profile else None
    now = best(reports, base, vulkan_index=index)
    gone = {k: m["missing"] for k, m in now.items() if "missing" in m}
    rows = []
    for k in sorted(set(base) | set(now)):
        b, m = base.get(k), now.get(k)
        if k in gone and b is None:
            continue  # reported below, against the numbers it should have had
        row = {"id": k, "unit": (m or b or {}).get("unit", "")}
        if b is None:
            row.update(status="new", now=m["value"])
        elif m is None or "missing" in m:
            bench = k.split(" :: ")[0]
            why = gone.get(bench) or "not in this report"
            row.update(status="fail", baseline=b["value"], now=None, why=why)
        else:
            lo, hi = limit(m["guard"], b["value"])
            ok = lo <= m["value"] <= hi
            delta = (m["value"] - b["value"]) / abs(b["value"]) * 100 if b["value"] else None
            row.update(
                status="ok" if ok else "fail",
                baseline=b["value"],
                now=m["value"],
                low=lo,
                high=hi,
                delta=delta,
                kind=m["guard"]["kind"],
            )
        rows.append(row)
    # Skipped or broken benchmarks with nothing baselined: shown, not failed.
    for bench, why in gone.items():
        if not any(r["id"].split(" :: ")[0] == bench for r in rows):
            rows.append({"id": bench, "unit": "", "status": "new", "now": None, "why": why})
    failed = any(r["status"] == "fail" for r in rows)
    return not failed, rows


def markdown(rows: Iterable[dict], key: str, entry: dict | None, report: dict) -> str:
    rows = list(rows)
    fails = [r for r in rows if r["status"] == "fail"]
    new = [r for r in rows if r["status"] == "new"]
    ok = [r for r in rows if r["status"] == "ok"]
    speed = (report.get("sdrdsp") or {}).get("speed_index")
    lines = [f"### Signal-path guard: `{key}`", ""]
    if entry is None:
        lines += [
            f"No baseline for `{key}` yet: nothing was compared. Record one with "
            "`sdrbox perf baseline` (the entry is below).",
            "",
        ]
    else:
        lines += [
            f"{len(ok)} within baseline, **{len(fails)} past it**, {len(new)} new. "
            f"Machine speed index {speed} (baseline {entry.get('speed_index')}), "
            f"baseline recorded {entry.get('recorded', '?')} at {entry.get('commit') or '?'}.",
            "",
        ]

    def table(sel: list[dict]) -> list[str]:
        out = ["| Number | Baseline | Now | Change | Allowed | |", "|---|---|---|---|---|---|"]
        for r in sel:
            now = "–" if r.get("now") is None else _fmt(r["now"])
            base = "–" if r.get("baseline") is None else _fmt(r["baseline"])
            delta = "" if r.get("delta") is None else f"{r['delta']:+.1f} %"
            allowed = ""
            if "low" in r:
                allowed = (
                    f"≥ {_fmt(r['low'])}"
                    if r["kind"] == "min"
                    else f"≤ {_fmt(r['high'])}"
                    if r["kind"] == "max"
                    else f"{_fmt(r['low'])} … {_fmt(r['high'])}"
                )
            mark = {"ok": "✅", "fail": "❌", "new": "🆕"}[r["status"]]
            why = f" {r['why']}" if r.get("why") else ""
            out.append(
                f"| {r['id']} ({r['unit']}) | {base} | {now} | {delta} | {allowed} | {mark}{why} |"
            )
        return out

    if fails:
        lines += ["**Past the baseline:**", "", *table(fails), ""]
    if ok or new:
        lines += ["<details><summary>Every guarded number</summary>", ""]
        lines += [*table(ok + new), "", "</details>", ""]
    return "\n".join(lines) + "\n"


def make_entry(reports: Sequence[dict], commit: str | None = None) -> dict:
    """A baseline entry from one or more runs (each number at its worst over
    the runs, so normal runner noise stays inside the tolerance)."""
    speeds = [(r.get("sdrdsp") or {}).get("speed_index") for r in reports]
    index = min((s for s in speeds if s), default=None)
    merged: dict[str, dict] = {}
    for rep in reports:
        for k, m in metrics(rep, vulkan_index=index).items():
            if "missing" in m:
                continue
            have = merged.get(k)
            if have is None:
                merged[k] = m
                continue
            kind = m["guard"]["kind"]
            if (kind == "min" and m["value"] < have["value"]) or (
                kind == "max" and m["value"] > have["value"]
            ):
                merged[k] = m
    first = reports[0]
    return {
        "label": first.get("label"),
        "recorded": datetime.now(UTC).strftime("%Y-%m-%d"),
        "commit": commit or (first.get("host") or {}).get("commit"),
        "cpu": (first.get("host") or {}).get("cpu"),
        "speed_index": index,
        "metrics": {
            k: {"value": round(m["value"], 6), "unit": m["unit"]} for k, m in sorted(merged.items())
        },
    }


def find_entry(data: dict, key: str, report: dict) -> tuple[str, dict | None]:
    """The entry for key; else one of the same label and mode on another CPU
    level or VOLK profile (shared runners land on different CPU models)."""
    machines = data.get("machines", {})
    if key in machines:
        return key, machines[key]
    label = _slug(report.get("label", ""))
    mode = "quick" if report.get("quick") else "full"
    for other in sorted(machines):
        if other.startswith(label + "-") and other.endswith("-" + mode):
            return other, machines[other]
    return key, None


def load_baselines(path: Path) -> dict:
    if not path.exists():
        return {"schema": SCHEMA, "machines": {}}
    data = json.loads(path.read_text())
    if data.get("schema") != SCHEMA:
        raise ValueError(f"{path}: baseline schema {data.get('schema')}, expected {SCHEMA}")
    return data


def _load_reports(paths: Sequence[str], out) -> list[dict] | None:
    from .perf import load

    try:
        return [load(p) for p in paths]
    except (OSError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return None


def cmd_check(args, out) -> int:
    reports = _load_reports(args.reports, out)
    if reports is None:
        return 2
    try:
        data = load_baselines(Path(args.baseline))
    except (OSError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    key = args.key or machine_key(reports[0])
    used, entry = find_entry(data, key, reports[0])
    ok, rows = check(reports, entry, same_profile=used == key)
    text = markdown(rows, key, entry, reports[0])
    if entry is not None and used != key:
        text += (
            f"\nNo baseline for `{key}` itself (another CPU level or VOLK profile than "
            f"recorded): compared with `{used}`, speeds scaled by the speed index. "
            "Record this machine too to compare like with like.\n"
        )
    elif _reference_index(entry) and any(
        _software_vulkan(r) for r in reports[0].get("results", [])
    ):
        text += "\nSoftware Vulkan rows use the baseline speed index in both columns.\n"
    if args.print_entry or entry is None:
        text += (
            "\n<details><summary>Baseline entry from this run</summary>\n\n```json\n"
            + json.dumps({key: make_entry(reports)}, indent=1)
            + "\n```\n\n</details>\n"
        )
    out.write(text)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    for r in rows:
        if r["status"] == "fail":
            now = "missing" if r.get("now") is None else _fmt(r["now"])
            sys.stderr.write(
                f"::error::perf guard {key}: {r['id']} = {now} {r['unit']}, "
                f"baseline {_fmt(r['baseline'])}{' (' + r['why'] + ')' if r.get('why') else ''}\n"
            )
    if entry is None:
        return 0 if args.allow_missing else NO_BASELINE
    return 0 if ok else 1


def cmd_baseline(args, out) -> int:
    reports = _load_reports(args.reports, out)
    if reports is None:
        return 2
    path = Path(args.baseline)
    try:
        data = load_baselines(path)
    except (OSError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    key = args.key or machine_key(reports[0])
    data["machines"][key] = make_entry(reports, args.commit)
    data["machines"] = dict(sorted(data["machines"].items()))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n")
    out.write(f"{path}: {key} = {len(data['machines'][key]['metrics'])} numbers\n")
    return 0


def add_commands(psub) -> None:
    c = psub.add_parser("check", help="fail when a report moved past its recorded baseline")
    c.add_argument("reports", nargs="+", help="JSON reports of one commit (best of them counts)")
    c.add_argument("--baseline", default=str(DEFAULT_BASELINE), help="baseline file")
    c.add_argument("--key", help="machine key (default from the report label and mode)")
    c.add_argument("--summary", metavar="FILE", help="also append the Markdown here")
    c.add_argument(
        "--allow-missing", action="store_true", help="pass when this machine has no baseline yet"
    )
    c.add_argument(
        "--print-entry", action="store_true", help="also print this run as a baseline entry"
    )
    c.set_defaults(func=cmd_check)
    b = psub.add_parser("baseline", help="record reports as the baseline of their machine")
    b.add_argument("reports", nargs="+", help="JSON reports (each number at its worst counts)")
    b.add_argument("--baseline", default=str(DEFAULT_BASELINE), help="baseline file to update")
    b.add_argument("--key", help="machine key (default from the report label and mode)")
    b.add_argument("--commit", help="commit the numbers come from (default from the report)")
    b.set_defaults(func=cmd_baseline)
