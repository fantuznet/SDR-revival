"""Offline field summaries use only saved exports, including synthetic observations."""

import json
import os
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdrbox import qualification

pytestmark = [
    pytest.mark.checkout,
    pytest.mark.skipif(sys.platform != "linux", reason="Linux tool"),
]
SCRIPT = Path(__file__).resolve().parents[2] / "scripts/field-report.py"


@pytest.fixture
def main():
    return runpy.run_path(str(SCRIPT))["main"]


@pytest.fixture
def snapshot(tmp_path):
    manager = SimpleNamespace(backend=None, resolved={})
    path = tmp_path / "box.json"
    path.write_bytes(qualification.report(manager, True))
    return path


def test_cached_report_and_clock_are_separate_observations(main, snapshot, tmp_path, capsys):
    box = json.loads(snapshot.read_bytes())
    probe = {
        "firmware": "private",
        "age_s": 900,
        "source": "present",
        "usb_mbps": 480,
        "mayhem": True,
    }
    job = {"restarts": 2, "stalls": None, "age_s": 10, "station_overflow_lines": 5}
    row = {
        "present": True,
        "remote": False,
        "serial": "private",
        "last_idle_probe": probe,
        "active_job": job,
    }
    box.update(
        radios=[dict(row, driver="hackrf"), dict(row, driver="airspy"), dict(row, driver="other")],
        gpsdo=[
            {
                "model": "LBE-1418",
                "firmware": "1.17",
                "gps_lock": False,
                "pll_lock": True,
                "signal_losses": 5,
            }
        ],
        gpsdo_age_s=800,
    )
    snapshot.write_text(json.dumps(box))
    clock = tmp_path / "clock.json"
    clock.write_text(
        json.dumps(
            {
                "ok": True,
                "errors": [],
                "version": "0.4.7",
                "utc": "2026-12-24T10:00:00Z",
                "model": "GPS Reference Clock (dual output, LBE-1418 family)",
                "backend": "simulator",
                "firmware": "1.17",
                "simulated": True,
                "status": {
                    "clock_gps_flag": True,
                    "pll_lock": False,
                    "loss_count": 2,
                    "report_bytes": 64,
                },
                "settings": {"private": "private"},
            }
        )
    )
    main([str(snapshot), "--clock", str(clock)])
    out = capsys.readouterr().out
    assert "private" not in out and "other" not in out
    record = json.loads(out)
    assert record["physical_qualification"] == "not assessed"
    cached = record["hardware"]
    assert cached["simulated"] and cached["gpsdo_age_s"] == 800
    assert [r["driver"] for r in cached["radios"]] == ["hackrf", "airspy"]
    assert cached["radios"][0]["idle_probe"]["source"] == "present"
    assert cached["radios"][1]["active_job"]["stalls"] is None
    assert cached["gpsdo"][0]["pll_lock"] and not cached["gpsdo"][0]["clock_gps_flag"]
    companion = record["companion"]
    assert companion["simulated"] and companion["clock_gps_flag"] and not companion["pll_lock"]


def test_no_cached_data_or_clock(main, snapshot, tmp_path, capsys):
    clock = tmp_path / "clock.json"
    clock.write_text('{"ok":false,"errors":["private"]}')
    main([str(snapshot), "--clock", str(clock)])
    record = json.loads(capsys.readouterr().out)
    assert record["hardware"]["gpsdo"] is None
    assert record["companion"] == {"observation": "unavailable"}


def trace(*names):
    return {
        "schema": 1,
        "demo": False,
        "live_removal_configured": True,
        "hold_seconds": 60.0,
        "truncated": False,
        "events": [
            {
                "sequence": i,
                "event": name,
                "elapsed_ms": i * 1000,
                "listeners": 2 if name == "hold_started" else None,
            }
            for i, name in enumerate(("restart_requested", *names), 1)
        ],
    }


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ([], "no_new_events"),
        (
            ["live_request_ok", "hold_started", "listeners_left", "restart_requested"],
            "observed_listeners_left_then_restart_requested",
        ),
        (
            ["live_request_ok", "hold_started", "hold_expired", "restart_command_ok"],
            "observed_hold_expired_then_restart_command_ok",
        ),
        (["live_request_ok", "hold_started", "metrics_lost"], "check_listener_metrics"),
        (["live_request_ok", "hold_started", "restart_requested"], "review_event_sequence"),
        (
            [
                "live_request_ok",
                "hold_started",
                "listeners_left",
                "restart_requested",
                "restart_requested",
            ],
            "review_event_sequence",
        ),
        (
            ["live_request_failed", "hold_started", "listeners_left", "restart_failed"],
            "review_event_sequence",
        ),
    ],
)
def test_listener_delta(main, snapshot, tmp_path, capsys, events, expected):
    before, after = tmp_path / "before", tmp_path / "after"
    before.write_text(json.dumps(trace()))
    after.write_text(json.dumps(trace(*events)))
    main([str(snapshot), "--listeners", str(before), str(after)])
    assert json.loads(capsys.readouterr().out)["bridge_sequence"] == expected


def test_inconclusive_history():
    compare = runpy.run_path(str(SCRIPT))["continuity"]
    after = trace("live_request_ok", "hold_started", "listeners_left", "restart_requested")
    assert compare(dict(trace(), demo=True), after) == "demo"
    assert compare(trace(), dict(after, truncated=True)) == "history_truncated"
    assert compare(dict(trace(), hold_seconds=5), after) == "check_bridge_settings"
    assert compare(dict(trace(), events=[]), after) == "no_shared_baseline"
    after["events"][2]["listeners"] = 0
    assert compare(trace(), after) == "review_event_sequence"
    after["events"][2]["sequence"] = 6
    with pytest.raises(ValueError):
        compare(trace(), after)


@pytest.mark.parametrize(
    "bad",
    [
        "link",
        "fifo",
        "oversize",
        "deep",
        "duplicate",
        "infinite",
        "badrow",
        "schema",
        "radio_limit",
        "clock_limit",
    ],
)
def test_invalid_files_never_echo_content_or_paths(main, snapshot, tmp_path, capsys, bad):
    path = tmp_path / "private"
    if bad == "link":
        path.symlink_to(snapshot)
    elif bad == "fifo":
        os.mkfifo(path)
    elif bad == "oversize":
        path.write_bytes(snapshot.read_bytes() + b" " * 65536)
    elif bad == "deep":
        path.write_bytes(b"[" * 20000 + b"]" * 20000)
    elif bad in ("duplicate", "infinite"):
        extra = b'"schema":1' if bad == "duplicate" else b'"private":1e999'
        path.write_bytes(b"{" + extra + b"," + snapshot.read_bytes()[1:])
    else:
        values = {
            "badrow": {"radios": [{}]},
            "schema": {"schema": True},
            "radio_limit": {"radios": [{"driver": "other"}] * 33},
            "clock_limit": {"gpsdo": [{"model": None, "firmware": None}] * 9},
        }
        path.write_text(json.dumps(json.loads(snapshot.read_bytes()) | values[bad]))
    with pytest.raises(SystemExit) as error:
        main([str(path)])
    captured = capsys.readouterr()
    assert error.value.code == 2 and not captured.out and "private" not in captured.err
