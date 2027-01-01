"""Offline comparison of the reports produced by sdrbox bench."""

import json
import runpy
from dataclasses import replace
from pathlib import Path

import pytest
from sdrbox.bench import Outcome, judge
from sdrbox.config import DeviceSpec

from sdrbox import bodnar, clockref
from sdrdsp import bench

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compare-receiver-bench.py"
main = runpy.run_path(str(SCRIPT))["main"]


def report():
    stats, samples = bench.stream_simulated(100e6, 2.5e6, 30, keep=128)
    measurements = bench.summarize(
        "airspy:serial=PRIVATE", "airspy", 100e6, 2.5e6, 14, stats, samples
    )
    return {
        "host": "private-host",
        "seconds": 30,
        "carrier": None,
        "together": False,
        "results": [
            {
                "device": "receiver",
                "driver": "airspy",
                "status": "PASS",
                "exit_code": 0,
                "measurements": measurements,
            }
        ],
        "skipped": [],
    }


def run(tmp_path, stock, candidate, *args):
    paths = [tmp_path / "a.json", tmp_path / "b.json"]
    for path, value in zip(paths, [stock, candidate], strict=True):
        path.write_text(value if isinstance(value, str) else json.dumps(value))
    return main([*map(str, paths), *args])


def test_real_report_shape_and_stdout_with_missing_metrics(tmp_path, capsys):
    stock, candidate = report(), report()
    candidate["results"][0]["measurements"].update(noise_dbfs=-70, rate_measured=2499999)
    stock["results"][0]["measurements"].update(noise_dbfs=-65)
    stdout = (
        "Streaming 1 radio(s) one after another, 30 s each...\n"
        + json.dumps(candidate)
        + "\nSaved /temp/report.json\n"
    )
    assert run(tmp_path, stock, stdout) == 0
    out = capsys.readouterr().out
    assert "private-host" not in out and "PRIVATE" not in out
    rows = {line.split()[0]: line.split()[1:] for line in out.splitlines() if line}
    assert rows["noise_dbfs"] == ["-65", "-70", "-5"]
    assert rows["rate_measured"][-1] == "-1"
    assert rows["lost_s"] == rows["ppm"] == ["n/a"] * 3


@pytest.mark.parametrize(
    "field,value",
    [
        ("host", "other-host"),
        ("seconds", 60),
        ("together", True),
        ("carrier", 100.1e6),
        ("device", "renamed"),
        ("driver", "rtlsdr"),
        ("rate", 3e6),
        ("freq", 90e6),
        ("samples", 0),
        ("elapsed", None),
        ("gain", 7),
        ("gain_stages", "LNA=1"),
        ("selector", "airspy:serial=DIFFERENT"),
        ("skipped", ["other: not plugged in"]),
        ("exit_code", 1),
        ("measurements", None),
    ],
)
def test_different_conditions_suppress_deltas(tmp_path, capsys, field, value):
    changed = report()
    row = changed["results"][0]
    if field in changed:
        changed[field] = value
    elif field in row:
        row[field] = value
        if field == "driver":
            row["measurements"]["driver"] = value
    else:
        row["measurements"]["device" if field == "selector" else field] = value
    assert run(tmp_path, report(), changed) == 1
    out = capsys.readouterr().out
    assert "Cannot compare" in out and "rate_measured" not in out and "DIFFERENT" not in out


def test_failed_checks_remain_visible_and_missing_ids_are_flagged(tmp_path, capsys):
    changed = report()
    changed["results"][0]["status"] = "FAIL"
    changed["results"][0]["measurements"].update(overflows=3, lost_s=0.004, device=None)
    assert run(tmp_path, report(), changed) == 1
    out = capsys.readouterr().out
    assert "candidate FAIL" in out and "serial unavailable" in out
    assert "lost_s n/a 0.004 n/a" in " ".join(out.split())
    assert "overflows 0 3 +3" in " ".join(out.split())


def test_simulation_is_labelled_and_separate(tmp_path, capsys):
    sim = report()
    sim["results"][0]["measurements"].update(driver="simulate", device="simulate")
    assert run(tmp_path, sim, sim) == 0
    assert "simulated" in capsys.readouterr().out
    assert run(tmp_path, report(), sim) == 1


def test_invalid_reports_and_limits(tmp_path):
    changed = report()
    changed["results"] *= 2
    assert run(tmp_path, report(), changed) == 2
    changed = report()
    changed["skipped"] = ["missing"] * 64
    assert run(tmp_path, report(), changed) == 2
    for bad in [True, float("nan"), float("inf"), "2M"]:
        changed = report()
        changed["results"][0]["measurements"]["rate"] = bad
        assert run(tmp_path, report(), changed) == 2
    for bad in ["[]", "{", '{"a":1,"a":2}', " " * (1 << 20) + json.dumps(report())]:
        assert run(tmp_path, bad, report()) == 2


R2 = ("--check-r2", "receiver")


def r2(when, rate=2.5e6, ppm=None):
    """Synthetic examples in the shape of a completed R2 bench report."""
    data = report()
    seconds = 60 if ppm is None else 30
    data.update(time=when, seconds=seconds)
    m = data["results"][0]["measurements"]
    m.update(
        device="airspy:serial=ab12",
        gain_stages="LNA=9,MIX=6,VGA=10",
        samples=int(rate * seconds),
        elapsed=seconds,
        rate=rate,
        rate_measured=rate,
        rate_configured=rate,
    )
    if ppm is not None:
        data["carrier"] = m["carrier"] = 100.1e6
        m.update(
            ppm=ppm,
            carrier_snr_db=15,
            carrier_offset_hz=round(100.1e6 / (1 + ppm * 1e-6) - m["freq"], 2),
        )
    outcome = Outcome("receiver", "airspy", 0, m, "")
    judge(outcome, None, data["carrier"])
    data["results"][0]["checks"] = outcome.checks
    return data


REVIEW = "--review-r2-stock"


def review_stock(tmp_path, *reports):
    paths = []
    for index, data in enumerate(reports):
        path = tmp_path / f"private-path-{index}.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        paths.append(str(path))
    return main([REVIEW, *paths])


def test_stock_review_treats_each_file_independently_and_redacts_it(tmp_path, capsys):
    fast, slow = r2(2000, 10e6), r2(1000)
    fast["results"][0]["device"] = "private-radio"
    fast["results"][0]["checks"].append(("level", "INFO", "private-detail"))
    slow["results"][0]["measurements"]["lost_s"] = 0
    assert review_stock(tmp_path, fast, slow) == 0
    out, err = capsys.readouterr()
    first, second = out.split("Report 2")
    assert "Report 1" in first and "10 MS/s requested" in first and "600000000 I/Q pairs" in first
    assert "2.5 MS/s requested" in second and "150000000 I/Q pairs" in second
    assert "lost_s omitted" in first and "lost_s 0" in second
    assert out.count("within delivery targets") == 2
    assert out.isascii()  # also usable when redirected to an ASCII stream
    assert "private-" not in out + err and "ab12" not in (out + err).lower()


@pytest.mark.parametrize(
    "section,changes",
    [
        ("report", {"together": True}),
        ("report", {"skipped": ["private-radio: missing"]}),
        ("result", {"exit_code": 1}),
        ("result", {"status": "WARN"}),
        ("result", {"checks": []}),
        ("result", {"measurements": None}),
        ("measurements", {"device": None}),
        ("measurements", {"freq": 99e6}),
        ("measurements", {"gain_stages": None}),
        ("measurements", {"elapsed": None}),
        ("measurements", {"samples": 123}),
        ("measurements", {"rate_measured": 2.4e6}),
        ("measurements", {"overflows": 1}),
        ("measurements", {"timeouts": None}),
        ("measurements", {"lost_s": 0.0001}),
    ],
)
def test_stock_review_excludes_partial_or_inconsistent_runs(tmp_path, capsys, section, changes):
    data = r2(1000)
    row = data["results"][0]
    sections = {"report": data, "result": row, "measurements": row["measurements"]}
    sections[section].update(changes)
    assert review_stock(tmp_path, data) == 1
    out, err = capsys.readouterr()
    assert "REVIEW" in out and "within delivery targets" not in out
    assert "private-" not in out + err and "ab12" not in (out + err).lower()


def test_stock_review_requires_one_airspy_at_a_stock_rate_for_60s_without_carrier(tmp_path, capsys):
    multiple, other, short, carrier = r2(1000), r2(2000), r2(3000), r2(4000, ppm=0.1)
    extra = r2(1000)["results"][0]
    extra["device"] = "another"
    extra["measurements"]["device"] = "airspy:serial=ffee"
    multiple["results"].append(extra)
    other["results"][0]["driver"] = other["results"][0]["measurements"]["driver"] = "rtlsdr"
    short["seconds"] = 59
    short["results"][0]["measurements"].update(elapsed=59, samples=147500000)
    assert review_stock(tmp_path, multiple, other, short, carrier, r2(5000, 3e6)) == 1
    out = capsys.readouterr().out
    assert out.count("REVIEW") == 5 and "within delivery targets" not in out


def test_stock_review_preserves_precision_at_the_delivery_limit(tmp_path, capsys):
    # sdrdsp rounds the percentage to 0.001% but keeps the rate to 0.1 S/s.
    data = r2(1000)
    m = data["results"][0]["measurements"]
    m.update(rate_measured=2512500, rate_error_pct=0.5, samples=150750000)
    assert review_stock(tmp_path, data) == 0
    m.update(rate_measured=2512500.1, samples=150750006)
    assert review_stock(tmp_path, data) == 1
    assert "2.5125001 MS/s measured" in capsys.readouterr().out


def test_stock_review_preserves_reported_loss_even_on_failure(tmp_path, capsys):
    data = r2(1000)
    row = data["results"][0]
    row["status"] = "FAIL"
    row["measurements"].update(overflows=2, timeouts=3, errors=4, lost_s=0.005)
    assert review_stock(tmp_path, data) == 1
    out = capsys.readouterr().out
    for item in ("overflows 2", "timeouts 3", "errors 4", "lost_s 0.005", "REVIEW"):
        assert item in out


def test_stock_review_labels_simulation_and_keeps_later_results(tmp_path, capsys):
    simulated = r2(1000)
    simulated["results"][0]["measurements"].update(driver="simulate", device="simulate")
    assert review_stock(tmp_path, simulated, r2(2000)) == 1
    first, second = capsys.readouterr().out.split("Report 2")
    assert "SIMULATION ONLY" in first and "within delivery targets" not in first
    assert "within delivery targets" in second


def test_stock_review_reports_bad_inputs_without_disclosing_paths(tmp_path, capsys):
    missing = tmp_path / "private-missing.json"
    assert main([REVIEW, str(missing)]) == 2
    data = r2(1000)
    raw = json.dumps(data)
    data["results"][0]["measurements"]["samples"] = True
    for bad in ["{", '{"seconds":60,' + raw[1:], raw.ljust((1 << 20) + 1), data]:
        assert review_stock(tmp_path, bad, r2(2000)) == 2
        out, err = capsys.readouterr()
        assert "Report 2" in out and "within delivery targets" in out
        assert out.isascii()
        assert "private-" not in out + err


def test_stock_review_bounds_and_mode_conflicts(tmp_path):
    path = tmp_path / "report.json"
    raw = json.dumps(r2(1000))
    path.write_text(raw.ljust(1 << 20))
    assert main([REVIEW, str(path)]) == 0
    path.write_text(raw)
    paths = [str(path)] * 64
    assert main([REVIEW, *paths]) == 0
    for args in [[], [*paths, str(path)], [str(path), *R2], [str(path), "--gpsdo", *paths[:4]]]:
        with pytest.raises(SystemExit, match="2"):
            main([REVIEW, *args])
    for count in (1, 3):
        with pytest.raises(SystemExit, match="2"):
            main(paths[:count])


@pytest.mark.parametrize("rate", [2.5e6, 10e6])
def test_r2_check_uses_bench_rounding_and_omitted_loss(tmp_path, capsys, rate):
    stock, candidate = r2(1000, rate), r2(2000, rate)
    new = candidate["results"][0]["measurements"]
    new.update(samples=new["samples"] + round(rate * 0.0004), lost_s=0)
    assert run(tmp_path, stock, candidate, *R2) == 0
    out = capsys.readouterr().out
    assert "R2 report checks passed" in out and "ab12" not in out
    assert run(tmp_path, stock, candidate, "--check-r2", "other") == 1
    assert run(tmp_path, stock, stock, *R2) == 1


def test_r2_trials_must_run_at_different_times(tmp_path):
    assert run(tmp_path, r2(1000), r2(1059), *R2) == 1
    assert run(tmp_path, r2(1059), r2(1000), *R2) == 1
    assert run(tmp_path, r2(1060), r2(1000), *R2) == 0


@pytest.mark.parametrize(
    "key,value",
    [
        ("device", None),
        ("device", "airspy:serial="),
        ("device", "airspy:serial=0000"),
        ("device", "airspy:serial=ab12,serial=ffee"),
        ("driver", "simulate"),
        ("rate", 3e6),
        ("freq", 5e6),
        ("rate_configured", None),
        ("rate_configured", 2500002),
        ("rate_measured", 2490000),
        ("rate_measured", 2487000),
        ("rate_measured", None),
        ("rate_error_pct", 0.05),
        ("rate_error_pct", None),
        ("samples", 125),
        ("elapsed", 59.9),
        ("elapsed", 62),
        ("gain", None),
        ("gain_stages", None),
        ("gain_stages", "LNA=9,LNA=9,MIX=6"),
        ("gain_stages", "LNA=9,MIX=6,VGA=16"),
        ("ppm", 0.1),
        ("overflows", 1),
        ("errors", 1),
        ("timeouts", 1),
        ("lost_s", 0.001),
        ("lost_s", None),
        ("noise_dbfs", -200),
        ("dc_dbfs", None),
    ],
)
def test_r2_check_refuses_even_matching_bad_observations(tmp_path, key, value):
    stock, candidate = r2(1000), r2(2000)
    for data in (stock, candidate):
        data["results"][0]["measurements"][key] = value
    assert run(tmp_path, stock, candidate, *R2) == 1


@pytest.mark.parametrize("field", ["errors", "overflows", "timeouts"])
def test_r2_check_requires_explicit_counts_even_on_stock(tmp_path, field):
    stock = r2(1000)
    del stock["results"][0]["measurements"][field]
    assert run(tmp_path, stock, r2(2000), *R2) == 1


def test_r2_check_requires_all_pass_and_matching_identity(tmp_path):
    candidate = r2(2000)
    candidate["results"][0]["status"] = "WARN"
    assert run(tmp_path, r2(1000), candidate) == 0
    assert run(tmp_path, r2(1000), candidate, *R2) == 1
    candidate = r2(2000)
    candidate["results"][0]["checks"].append(("clock", "WARN", "bad"))
    assert run(tmp_path, r2(1000), candidate, *R2) == 1
    assert run(tmp_path, r2(1000), {**r2(2000), "host": None}, *R2) == 1
    assert run(tmp_path, r2(1000), {**r2(2000), "seconds": 10}, *R2) == 1
    stock, candidate = r2(1000), r2(2000)
    for data in (stock, candidate):
        other = r2(3000)["results"][0]
        other["device"] = "alias"
        other["measurements"]["device"] = "airspy:serial=00AB12"
        data["results"].append(other)
    assert run(tmp_path, stock, candidate, *R2) == 1


@pytest.mark.parametrize("ppm,seconds", [(None, 59), (0.15, 29)])
def test_r2_check_requires_the_bringup_duration(tmp_path, ppm, seconds):
    runs = [r2(when, ppm=ppm) for when in (1000, 2000)]
    for run_data in runs:
        run_data["seconds"] = seconds
        run_data["results"][0]["measurements"].update(elapsed=seconds, samples=int(seconds * 2.5e6))
    assert run(tmp_path, *runs, *R2) == 1


def test_r2_clock_requires_a_carrier_and_no_increase_in_absolute_error(tmp_path):
    stock = r2(1000, ppm=0.18)
    assert run(tmp_path, stock, r2(2000, ppm=-0.15), *R2) == 0
    assert run(tmp_path, stock, r2(2000, ppm=-0.19), *R2) == 1
    assert run(tmp_path, r2(3000, ppm=0.204), stock, *R2) == 1
    for field, value in [("carrier_snr_db", 9.9), ("ppm", None), ("carrier_offset_hz", 100000)]:
        candidate = r2(2000, ppm=0.15)
        candidate["results"][0]["measurements"][field] = value
        assert run(tmp_path, stock, candidate, *R2) == 1


@pytest.mark.parametrize("missing", ["sample rate", "dropped samples", "clock"])
def test_strict_comparison_requires_named_pass_checks(tmp_path, missing):
    stock, candidate = r2(1000, ppm=0.1), r2(2000, ppm=0.1)
    row = candidate["results"][0]
    row["checks"] = [c for c in row["checks"] if c[0] != missing]
    assert run(tmp_path, stock, candidate, *R2) == 1
    row["checks"] = [["level", "INFO", "readout"]]
    assert run(tmp_path, stock, candidate, *R2) == 1


GPS_SERIAL = "0C7B12345678"
PLAN = bodnar.plan(10_000_000, 25_000_000)


def snapshot(when, losses, flags=0, pid=bodnar.CLASSIC, serial="0x000000000000AB12", live=True):
    """Use the real clock report and Bodnar decoder with a read-only fake HID device."""

    class FakeClock:
        def read_input(self, size, timeout):
            return bytes([losses, flags])

        def get_feature(self, report_id, size):
            return bytes([3, PLAN.level]) + PLAN.pll_command()[2:]

        def close(self):
            pass

    gpsdo = bodnar.DeviceInfo("/fake", pid, "GPS Reference Clock", GPS_SERIAL, "1.17")
    clocks = bodnar.snapshot([gpsdo], opener=lambda _: FakeClock())
    radio = clockref.Reading(
        "airspy", serial, "Airspy R0/R2", "external", checked=when - 1, live=live
    )
    spec = DeviceSpec("receiver", {"driver": "airspy", "serial": "ab12"}, clock="external")
    devices = clockref.match_devices(
        [radio], {"receiver": spec}, cached_at=when if not live else None
    )
    return clockref.report([radio], devices, {"bodnar": clocks}, when) | {
        "gpsdo_feeds": {"1": ["receiver"]},
        "gpsdo_serial": GPS_SERIAL.lower(),
    }


def snapshots(**options):
    # Changes between the two trials are allowed, changes during a trial are not.
    return [snapshot(t, n, **options) for t, n in [(930, 3), (1010, 3), (1930, 8), (2010, 8)]]


def gpsdo_args(tmp_path, clocks):
    paths = []
    for index, clock in enumerate(clocks):
        path = tmp_path / f"clock-{index}.json"
        path.write_text(clock if isinstance(clock, str) else json.dumps(clock))
        paths.append(str(path))
    return "--gpsdo", *paths


@pytest.mark.parametrize("pid", [bodnar.CLASSIC, bodnar.MINI])
def test_gpsdo_brackets_single_radio_trials(tmp_path, capsys, pid):
    clocks = snapshots(pid=pid)
    clocks[0]["gpsdo_serial"] = ""  # only one identified clock
    stock, candidate = r2(1000), r2(2000)
    candidate["results"][0]["measurements"]["device"] = "airspy:serial=0x00AB12"
    assert run(tmp_path, stock, candidate, *R2, *gpsdo_args(tmp_path, clocks)) == 0
    out = capsys.readouterr().out
    assert "GPSDO snapshots agree" in out and "continuous lock separately" in out
    assert GPS_SERIAL.lower() not in out.lower() and "ab12" not in out.lower()


@pytest.mark.parametrize(
    "options",
    [
        {"live": False},
        {"serial": "0x000000000012AB12"},  # same suffix
        {"serial": "0x0000000000000000"},
        {"flags": 1},  # no GPS lock
        {"flags": 2},  # no PLL lock
        {"losses": 9},
    ],
)
def test_gpsdo_rejects_faulty_probes(tmp_path, options):
    clocks = snapshots()
    clocks[3] = snapshot(2010, **({"losses": 8} | options))
    assert run(tmp_path, r2(1000), r2(2000), *R2, *gpsdo_args(tmp_path, clocks)) == 1


@pytest.mark.parametrize(
    "target,changes",
    [
        ("radio", {"state": "present"}),
        ("radio", {"board": ""}),
        ("radio", {"board": "Airspy One (unverified model)"}),
        ("radio", {"board": "Airspy Mini"}),
        ("radio", {"in_use_by": ["decoder"]}),
        ("device", {"agrees": False}),
        ("device", {"clock": "internal"}),
        ("device", {"state": "present"}),
        ("snapshot", {"gpsdo_feeds": {}}),
        ("snapshot", {"gpsdo_feeds": {"1": ["receiver"], "2": ["receiver"]}}),
        ("snapshot", {"gpsdo_feeds": {"2": ["receiver"]}}),  # 25 MHz
        ("snapshot", {"gpsdo_serial": GPS_SERIAL[-4:]}),
        ("clock", {"identity_ok": False}),
        ("clock", {"command_identity_ok": False}),
        ("clock", {"product_id": "2444"}),
        ("clock", {"firmware": "1.18"}),
        ("clock", {"error": "timeout"}),
        ("clock", {"settings": None}),
        ("clock", {"settings": bodnar.settings_view(replace(PLAN, out1=False))}),
        ("clock", {"settings": bodnar.settings_view(replace(PLAN, out2=False))}),
        ("clock", {"settings": bodnar.settings_view(replace(PLAN, level=1))}),
        ("settings", {"raw": PLAN.to_json() | {"nc1_ls": 0}}),
        ("output", {"hz": 9_999_999}),
        ("output", {"enabled": 1}),
        ("output", {"n": 2}),
        ("status", {"locked": False}),
        ("status", {"sat_lock": False}),
        ("status", {"pll_lock": False}),
        ("status", {"loss_count": 256}),
        ("status", {"loss_count": None}),
    ],
)
def test_gpsdo_rejects_inconsistent_evidence(tmp_path, capsys, target, changes):
    clocks = snapshots()
    final = clocks[3]
    clock = final["bodnar"][0]
    rows = {
        "snapshot": final,
        "radio": final["radios"][0],
        "device": final["devices"][0],
        "clock": clock,
        "status": clock["status"],
        "settings": clock["settings"],
        "output": clock["settings"]["outputs"][0],
    }
    rows[target].update(changes)
    assert run(tmp_path, r2(1000), r2(2000), *R2, *gpsdo_args(tmp_path, clocks)) == 1
    out = capsys.readouterr().out
    assert "candidate after" in out and "Cannot compare" in out and "rate_measured" not in out
    assert GPS_SERIAL.lower() not in out.lower()


@pytest.mark.parametrize("rows", ["radios", "devices", "bodnar"])
def test_gpsdo_rejects_ambiguous_identity(tmp_path, rows):
    clocks = snapshots()
    clocks[0][rows].append(clocks[0][rows][0].copy())
    if rows == "devices":
        clocks[0][rows][1]["name"] = "alias"
    assert run(tmp_path, r2(1000), r2(2000), *R2, *gpsdo_args(tmp_path, clocks)) == 1


def test_gpsdo_must_select_same_identified_unit_and_feed(tmp_path):
    clocks = snapshots()
    final = clocks[3]
    final["bodnar"].append(final["bodnar"][0] | {"serial": "other"})
    assert run(tmp_path, r2(1000), r2(2000), *R2, *gpsdo_args(tmp_path, clocks)) == 0
    for serial in ("", "other"):
        final["gpsdo_serial"] = serial
        assert run(tmp_path, r2(1000), r2(2000), *R2, *gpsdo_args(tmp_path, clocks)) == 1
    for s in clocks:
        s["gpsdo_serial"] = s["bodnar"][0]["serial"] = "0000"
    assert run(tmp_path, r2(1000), r2(2000), *R2, *gpsdo_args(tmp_path, clocks)) == 1
    clocks = snapshots()
    for s in clocks:
        s["bodnar"][0]["settings"] = bodnar.settings_view(bodnar.plan(10_000_000, 10_000_000))
        s["gpsdo_feeds"] = {"2": ["receiver"]}
    assert run(tmp_path, r2(1000), r2(2000), *R2, *gpsdo_args(tmp_path, clocks)) == 0
    clocks[1]["gpsdo_feeds"] = {"1": ["receiver"]}
    assert run(tmp_path, r2(1000), r2(2000), *R2, *gpsdo_args(tmp_path, clocks)) == 1


def test_gpsdo_requires_separate_single_receiver_runs_in_either_order(tmp_path):
    stock, candidate = r2(1000), r2(2000)
    clocks = snapshots()
    reverse = clocks[2:] + clocks[:2]
    assert run(tmp_path, candidate, stock, *R2, *gpsdo_args(tmp_path, reverse)) == 0
    # The two streams are separate, but the same snapshot cannot cover both.
    reused = [*clocks[:2], clocks[1], snapshot(1090, 3)]
    assert run(tmp_path, stock, r2(1080), *R2, *gpsdo_args(tmp_path, reused)) == 1
    for trial in [stock, candidate]:
        other = r2(3000)["results"][0]
        other["device"] = "second"
        other["measurements"]["device"] = "airspy:serial=ffee"
        trial["results"].append(other)
    assert run(tmp_path, stock, candidate, *R2) == 0
    assert run(tmp_path, stock, candidate, *R2, *gpsdo_args(tmp_path, clocks)) == 1


@pytest.mark.parametrize("index,when", [(0, 820), (0, 941), (1, 1000), (2, 1941), (3, 2121)])
def test_gpsdo_requires_both_timestamps_within_window(tmp_path, index, when):
    clocks = snapshots()
    clocks[index] = snapshot(when, 3 if index < 2 else 8)
    assert run(tmp_path, r2(1000), r2(2000), *R2, *gpsdo_args(tmp_path, clocks)) == 1


def test_gpsdo_requires_r2_and_bounded_unique_files(tmp_path):
    clocks = snapshots()
    with pytest.raises(SystemExit, match="2"):
        run(tmp_path, r2(1000), r2(2000), *gpsdo_args(tmp_path, clocks))
    raw = json.dumps(clocks[0])
    for bad in ['{"now":930,' + raw[1:], " " * (1 << 20) + raw, "{}"]:
        clocks[0] = bad
        assert run(tmp_path, r2(1000), r2(2000), *R2, *gpsdo_args(tmp_path, clocks)) == 2
