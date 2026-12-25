"""Classic and Mini backup interchange. All USB traffic uses FakeHid."""

import argparse
import io
import json
import os
from dataclasses import replace

import pytest
from test_bodnar import EXAMPLE, SETTINGS, FakeHid, device

from sdrbox import bodnar

# lbgpsdo 0.4.7 backup --simulate normal/mini, with fixed timestamps.
MODELS = {
    "2210": "GPS Reference Clock (dual output, LBE-1418 family)",
    "2211": "Mini GPS Reference Clock (single output)",
}


def backup(pid="2210"):
    return {
        **EXAMPLE,
        "fin": 8000000,
        "n3": 4,
        "n2_hs": 11,
        "n2_ls": 250,
        "n1_hs": 11,
        "nc1_ls": 50,
        "nc2_ls": 20,
        "meta": {
            "serial": "SIM00001",
            "usb_id": "1dd2:" + pid,
            "model": MODELS[pid],
            "firmware": "1.17",
            "saved": "2026-12-24T10:03:38Z",
            "tool": "lbgpsdo 0.4.7",
            "fout1": {"value": 10000000.0, "exact": "10000000/1"},
            "fout2": {"value": 25000000.0, "exact": "25000000/1"},
        },
    }


def run(path, clock, opener, action="restore", *opts):
    conf = path.parent / "stations.yaml"
    conf.write_text("devices: {}\nstations: {}\n")
    parser = argparse.ArgumentParser()
    bodnar.add_commands(parser.add_subparsers())
    args = parser.parse_args(["gpsdo", "--config", str(conf), action, str(path), *opts])
    out = io.StringIO()
    result = bodnar.cmd_gpsdo(args, out, opener=opener, finder=lambda: [clock])
    return result, out.getvalue()


@pytest.mark.parametrize("pid", MODELS)
@pytest.mark.parametrize(
    "reason",
    [None, "saved from the desktop app", "automatic backup before a change from the desktop app"],
)
def test_lbgpsdo_round_trip(tmp_path, pid, reason):
    path = tmp_path / "bound.json"
    clock = device(pid, "SIM00001")
    fake = FakeHid(SETTINGS)
    source = backup(pid)
    if reason:
        source["meta"]["reason"] = reason
    path.write_text(json.dumps(source))
    assert run(path, clock, fake, "restore", "--dry-run")[0] == 0
    assert not fake.sent
    assert run(path, clock, fake)[0] == 0
    assert [cmd[1] for cmd in fake.sent] == [bodnar.CMD_PLL]
    assert run(path, clock, fake, "backup")[0] == 0
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    saved = json.loads(path.read_text())
    assert saved.pop("meta") == {"usb_id": "1dd2:" + pid, "serial": "SIM00001"}
    source.pop("meta")
    assert saved == source
    assert run(path, clock, fake)[0] == 0
    assert len(fake.sent) == 1  # no change on repeat
    assert run(path, device(pid, "OTHER"), no_open)[0] == 1


def no_open(_path):
    pytest.fail("invalid backup or target must be rejected before opening USB")


@pytest.mark.parametrize(
    "meta",
    [
        None,
        [],
        {},
        {"usb_id": "1dd2:2210"},
        {"serial": "SIM00001"},
        {**backup()["meta"], "serial": "sim00001"},
        {**backup()["meta"], "usb_id": "1dd2:2211"},
        {**backup()["meta"], "model": MODELS["2211"]},
        {**backup()["meta"], "restore_warning": "do not restore"},
        {**backup()["meta"], "restore_warning": None},
        {**backup()["meta"], "new_field": True},
        {**backup()["meta"], "firmware": []},
        {**backup()["meta"], "reason": "hidden\nfield"},
        {**backup()["meta"], "reason": False},
        {**backup()["meta"], "fout1": {"exact": "10000000/1", "value": 25e6}},
    ],
)
def test_force_never_overrides_invalid_metadata(tmp_path, meta):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({**backup(), "meta": meta}))
    assert (
        run(path, device(serial="SIM00001"), no_open, "restore", "--force", "--confirm-drive")[0]
        == 1
    )


@pytest.mark.parametrize(
    "bad",
    [
        '{"level": 3, ' + json.dumps(EXAMPLE)[1:],
        '{"meta": {}, ' + json.dumps(backup())[1:],
        json.dumps(backup()).replace('"serial":', '"serial": "OTHER", "serial":'),
        json.dumps(backup()).replace('"exact":', '"exact": "1/1", "exact":'),
        json.dumps({**backup(), "level": True}),
        json.dumps({**backup(), "nc1_ls": 3}),
        json.dumps({k: v for k, v in backup().items() if k != "bw"}),
        json.dumps({**EXAMPLE, "nc2_ls": 300, "skew": 256}),
        pytest.param(" " * bodnar.MAX_BACKUP_BYTES + json.dumps(backup()), id="oversize"),
    ],
)
def test_reject_invalid_settings_before_usb(tmp_path, bad):
    path = tmp_path / "bad.json"
    path.write_text(bad)
    assert run(path, device(serial="SIM00001"), no_open)[0] == 1


@pytest.mark.parametrize(
    "clock",
    [
        replace(device(), inventory_complete=False),
        replace(device(serial="0000"), inventory_complete=False),
        device("2443"),
    ],
)
def test_backup_requires_supported_identifiable_clock(tmp_path, clock):
    path = tmp_path / "clock.json"
    assert run(path, clock, no_open, "backup")[0] == 1
    assert not path.exists()


def test_bad_readback_preserved_for_diagnosis_only(tmp_path):
    path = tmp_path / "bad.json"
    fake = FakeHid(replace(SETTINGS, nc1_ls=3))
    assert run(path, device(), fake, "backup")[0] == 0
    assert json.loads(path.read_text())["meta"]["restore_warning"]
    assert run(path, device(), no_open)[0] == 1


def test_legacy_defaults(tmp_path):
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps({k: v for k, v in EXAMPLE.items() if k not in ("skew", "bw")}))
    fake = FakeHid(SETTINGS)
    assert run(path, device(), fake)[0] == 0
    assert not fake.sent


@pytest.mark.parametrize("action", ["backup", "restore"])
def test_reused_hid_path_blocks_read_only_operations(tmp_path, action):
    clock = device(serial="SIM00001")
    path = tmp_path / "clock.json"
    original = json.dumps(backup())
    path.write_text(original)
    closed = []

    class SwappedHandle(bodnar.HidrawTransport):
        def __init__(self, path):
            assert path == clock.path

        def verify_writer(self, expected):
            assert expected == clock
            raise bodnar.BodnarError("clock identity changed")

        def close(self):
            closed.append(True)

    opts = ("--dry-run",) if action == "restore" else ()
    code, message = run(path, clock, SwappedHandle, action, *opts)
    assert code == 1 and "identity changed" in message
    assert closed == [True] and path.read_text() == original


@pytest.mark.skipif(os.name != "posix", reason="Linux hidraw")
def test_private_backup_never_follows_symlinks(tmp_path):
    target = tmp_path / "other"
    target.write_text("keep")
    path = tmp_path / "backup.json"
    path.symlink_to(target)
    assert run(path, device(), FakeHid(SETTINGS), "backup")[0] == 1
    assert path.is_symlink() and target.read_text() == "keep"
