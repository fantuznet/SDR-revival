"""Optional comparison against a fake HID clock and a separate stand-in CLI."""

import argparse
import io
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from test_bodnar import SETTINGS, FakeHid, device

from sdrbox import bodnar
from sdrbox import bodnar_compare as compare

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux hidraw only")


def detail(d):
    return {
        "usb_id": f"1dd2:{d.product_id}",
        "path": d.path,
        "serial": d.serial,
        "status": {"sat_lock": True, "pll_lock": True, "loss_count": 3},
        "valid": True,
        "config": {"out1": True, "out2": True, "level_ma": 8},
        "freq": {"fout1": {"exact": "10000000/1"}, "fout2": {"exact": "25000000/1"}},
    }


@pytest.fixture
def run(tmp_path, monkeypatch):
    exe = tmp_path / "helper with spaces"
    parser = argparse.ArgumentParser()
    compare.add_command(parser.add_subparsers())
    args = parser.parse_args(["compare", "--lbgpsdo", str(exe)])
    monkeypatch.setenv("SDRBOX_TOKEN", "test-only")

    def invoke(source, *, json_output=True, d=None, fake=None):
        args.json = json_output
        d = d or device()
        if not d.supported:
            args.lbgpsdo = None
            args.lbe142x = exe
        fake = fake or FakeHid(SETTINGS)
        closed = tmp_path / "closed"
        closed.unlink(missing_ok=True)
        original_close = fake.close

        def close():
            original_close()
            closed.touch()

        fake.close = close
        exe.write_text(
            f"#!{sys.executable}\n"
            "import os,sys,time\n"
            f"assert sys.argv[1:] == ['detail','--json','--device={d.path}','--serial={d.serial}']\n"
            f"assert os.path.exists({str(closed)!r})\n"
            "assert 'SDRBOX_TOKEN' not in os.environ\n" + source
        )
        exe.chmod(0o700)
        out = io.StringIO()
        try:
            code = compare.cmd_compare(args, out, d, fake)
            return code, json.loads(out.getvalue()) if json_output else out.getvalue()
        finally:
            assert fake.closed and not fake.sent

    return invoke


def emit(rows):
    return f"print({json.dumps(rows)!r})"


@pytest.mark.parametrize("pid", [bodnar.CLASSIC, bodnar.MINI])
def test_same_clock_read_twice_and_project_only_known_values(run, pid):
    d = device(pid)
    row = detail(d)
    row["unknown"] = "private"
    if pid == bodnar.MINI:
        del row["freq"]["fout2"]
    code, doc = run(emit([row]), d=d)
    assert code == 0 and doc["native"] == doc["lbgpsdo"]
    assert doc["differences"] == [] and doc["native"]["hz1"] == "10000000"
    assert ("hz2" in doc["native"]) == (pid == bodnar.CLASSIC)
    assert "private" not in str(doc) and d.serial not in str(doc)


def test_agreement_on_unlocked_clock(run):
    row = detail(device())
    row["status"]["pll_lock"] = False
    code, doc = run(emit([row]), fake=FakeHid(SETTINGS, status=(3, 2)))
    assert code == 3 and not doc["differences"] and not doc["native"]["pll_lock"]


def test_clock_flag_is_separate_from_a_receiver_fix(run):
    row = detail(device())
    row["status"].update(sat_lock=False, locked=False, loss_count=1)
    row["receiver"] = {"fix_ok": True}
    code, doc = run(emit([row]), fake=FakeHid(SETTINGS, status=(1, 0x45)))
    assert code == 3 and doc["differences"] == [] and not doc["native"]["sat_lock"]
    row["status"]["locked"] = True
    with pytest.raises(bodnar.BodnarError, match="invalid lbgpsdo status"):
        run(emit([row]), fake=FakeHid(SETTINGS, status=(1, 0x45)))


def test_field_differences_use_exact_frequency_not_rounded_value(run):
    row = detail(device())
    row["freq"]["fout1"] = {"exact": "30000001/3", "value": 10000000.0}
    row["status"]["loss_count"] = 4
    row["valid"] = False
    code, doc = run(emit([row]))
    assert code == 4 and doc["differences"] == ["loss_count", "plan_valid", "hz1"]
    code, text = run(emit([row]), json_output=False)
    assert code == 4 and "30000001/3" in text and text.count("differs") == 3


@pytest.mark.parametrize(
    "change",
    [
        {"serial": "other"},
        {"path": "/dev/hidraw9"},
        {"usb_id": "1dd2:2211"},
        {"status": {"loss_count": True, "sat_lock": False, "pll_lock": True}},
        {"valid": 1},
        {"config": {"out1": True, "out2": True, "level_ma": 10}},
        {"freq": {"fout1": {"exact": "1/0"}}},
    ],
)
def test_wrong_identity_or_malformed_values_never_match(run, change):
    with pytest.raises(bodnar.BodnarError, match=r"different clock|invalid lbgpsdo"):
        run(emit([detail(device()) | change]))


@pytest.mark.parametrize(
    ("source", "error"),
    [
        ("print('[]')", "exactly one"),
        ("print('[{},{}]')", "exactly one"),
        ("print('oops')", "invalid lbgpsdo JSON"),
        ("""print('{"a":1,"a":1}')""", "invalid lbgpsdo JSON"),
        ("sys.exit('private output')", "exited with code 1"),
        ("print('x'*20000)", "stdout exceeded"),
        ("print('x'*5000,file=sys.stderr)", "stderr exceeded"),
    ],
)
def test_rejects_ambiguous_failed_or_truncated_output(run, source, error):
    with pytest.raises(bodnar.BodnarError, match=error) as exc:
        run(source)
    assert "private output" not in str(exc.value)


@pytest.mark.parametrize("pid", ["2210", "2444"])
def test_isolated_helper_import_error_does_not_leak_details(run, pid, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/private/packages")
    monkeypatch.setenv("LBGPSDO_SIMULATE", "normal")
    d = device(pid)
    fake = numbered(d)[0] if pid == "2444" else FakeHid(SETTINGS)
    with pytest.raises(bodnar.BodnarError, match=r"installed.*executable") as exc:
        run(
            """assert os.getcwd() == "/"
assert os.environ["PYTHONSAFEPATH"] == os.environ["PYTHONNOUSERSITE"] == "1"
assert "PYTHONPATH" not in os.environ and "LBGPSDO_SIMULATE" not in os.environ
sys.exit("private path: ModuleNotFoundError: No module named 'lbgpsdo_hid'")""",
            d=d,
            fake=fake,
        )
    assert "private" not in str(exc.value)


@pytest.mark.fault
def test_deadline_reaps_helper_and_releases_slot(run, tmp_path, monkeypatch):
    pid = tmp_path / "pid"
    with monkeypatch.context() as patch:
        patch.setattr(compare, "TIMEOUT", 1)
        with pytest.raises(bodnar.BodnarError, match="second limit"):
            run(f"with open({str(pid)!r}, 'w') as f: f.write(str(os.getpid()))\ntime.sleep(60)")
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
    assert run(emit([detail(device())]))[0] == 0


def test_invalid_selection_or_native_failure_never_runs_helper(run):
    args = argparse.Namespace(lbgpsdo=Path("relative"))
    for d in (device(serial=""), replace(device(), path="unknown"), device("2444"), device()):
        with pytest.raises(bodnar.BodnarError):
            compare.cmd_compare(args, io.StringIO(), d, lambda _: pytest.fail("opened HID"))
    with pytest.raises(bodnar.BodnarError, match="no status"):
        run("sys.exit(3)", fake=FakeHid(SETTINGS, frames=[]))


def numbered(d, flags=0x67):
    from test_bodnar_142x import report

    class Numbered(FakeHid):
        def get_feature(self, report_id, size):
            assert (report_id, size) == (0x4B, 60)
            return bytes(report(flags))

    row = detail(d)
    row["status"].update(antenna_ok=True, mode="PLL")
    row["outputs"] = [
        {
            "output": 1,
            "enabled": None if d.product_id == "2443" else True,
            "frequency": 10_000_000,
            "low_level": False,
            "pps": bool(flags & 0x80),
        }
    ]
    if d.product_id != "2443":
        row["outputs"].append(
            {"output": 2, "enabled": True, "frequency": 25_000_000, "low_level": False}
        )
    return Numbered(SETTINGS), row


@pytest.mark.parametrize("pid", ["2443", "2444", "226f"])
def test_numbered_report_comparison(run, pid):
    d = device(pid)
    fake, row = numbered(d)
    code, doc = run(emit([row]), d=d, fake=fake)
    fields = doc["native"]
    assert code == 0 and fields == doc["lbe142x"] and d.serial not in str(doc)
    if pid == "226f":
        assert set(fields) == {"sat_lock", "pll_lock", "antenna_ok"}
    elif pid == "2443":
        assert fields["out1"] is None and fields["hz1"] == "10000000"
    else:
        assert fields["out2"] and fields["hz2"] == "25000000"


@pytest.mark.parametrize("pid", ["2443", "2444", "226f"])
@pytest.mark.parametrize("flag", [False, None, 1])
def test_numbered_report_rejects_invalid_aggregate_lock(pid, flag):
    _, row = numbered(device(pid))
    row["status"]["locked"] = flag
    with pytest.raises(bodnar.BodnarError, match="invalid LBE-142x status"):
        compare._newer_fields(row, pid, native=False)


def test_numbered_output_and_pulse_mismatch(run):
    d = device("2444")
    fake, row = numbered(d, 0xE7)
    row["outputs"][1]["frequency"] += 1
    code, doc = run(emit([row]), d=d, fake=fake)
    assert code == 4 and doc["differences"] == ["hz2"]
    assert doc["native"]["hz1"] == "1" and doc["lbe142x"]["pps1"]


@pytest.mark.parametrize(
    "field,value",
    [("output", True), ("low_level", 1), ("frequency", -1), ("pps", "1"), ("enabled", 1)],
)
def test_bad_numbered_report_is_not_compared(run, field, value):
    d = device("2444")
    fake, row = numbered(d)
    row["outputs"][0][field] = value
    with pytest.raises(bodnar.BodnarError, match="invalid LBE-142x"):
        run(emit([row]), d=d, fake=fake)


def test_compare_numbered_cli_selection(tmp_path, monkeypatch):
    from sdrbox import cli

    cfg = tmp_path / "stations.yaml"
    cfg.write_text("gpsdo: {serial: AA}\ndevices: {}\nstations: {}\n")
    d = device("2443", serial="AA")
    fake, row = numbered(d)
    monkeypatch.setattr(compare, "_detail", lambda device, path: row)
    args = cli.build_parser().parse_args(
        ["gpsdo", "--config", str(cfg), "compare", "--lbe142x", "/trusted/lbe142x"]
    )
    out = io.StringIO()
    assert bodnar.cmd_gpsdo(args, out, opener=fake, finder=lambda: [d]) == 0
    assert "lbe142x" in out.getvalue() and not fake.sent
    with pytest.raises(bodnar.BodnarError, match="read-only"):
        bodnar._select([d], d.serial)
