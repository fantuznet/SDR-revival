"""A clock with Leo Bodnar's factory setting and no usable serial (#299).

An LBE-1418 on firmware 1.17 can report the serial 0000000000 and run its
oscillator at 6.1 GHz. The rules follow lbgpsdo 0.4.10. All USB traffic uses
FakeHid: nothing here was tried on a real clock."""

from __future__ import annotations

import argparse
import io
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_bodnar import SETTINGS, FakeHid, device
from test_bodnar_backup import MODELS, backup
from test_bodnar_ubx import packets, pvt, sat
from test_clockref_gpsdo import SET, TELEMETRY, clock  # noqa: F401

from sdrbox import bodnar, clockref

FACTORY = bodnar.Settings(
    out1=True, out2=True, level=3, fin=97_600, n3=1, n2_hs=10, n2_ls=6250,
    n1_hs=5, nc1_ls=122, nc2_ls=122,
)  # fmt: skip
ZERO = device(serial="0000000000")
OTHER = device(bodnar.CLASSIC, "0C7B99999999")


class Asked(FakeHid):
    """Answers a receiver query, as the real clock does."""

    def set_feature(self, data):
        super().set_feature(data)
        if data[1] == bodnar.CMD_UBX:
            self.frames += packets({b"\x01\x07": pvt(), b"\x01\x30": sat()}[data[2:4]])

    def read_input(self, size, timeout):
        return self.frames.pop(0) if self.frames else b"\0\0" + bytes(62)


def run(tmp_path, *argv, clocks=(ZERO,), hid=None, conf="devices: {}\nstations: {}\n"):
    """`clocks`: what USB shows, or a list of lists for one enumeration after the other."""
    stations = tmp_path / "stations.yaml"
    stations.write_text(conf)
    scans = [list(c) for c in clocks] if isinstance(clocks, list) else [list(clocks)]
    parser = argparse.ArgumentParser()
    bodnar.add_commands(parser.add_subparsers())
    args = parser.parse_args(["gpsdo", "--config", str(stations), *map(str, argv)])
    out = io.StringIO()
    code = bodnar.cmd_gpsdo(
        args, out, opener=hid, finder=lambda: scans.pop(0) if len(scans) > 1 else scans[0]
    )
    return code, out.getvalue()


# -- oscillator -----------------------------------------------------------------


def test_the_factory_oscillator_is_the_only_exception_to_the_range():
    assert FACTORY.fosc == 6_100_000_000 and FACTORY.fout1 == FACTORY.fout2 == 10_000_000
    assert FACTORY.problems() == []
    near = replace(FACTORY, n2_ls=6252)
    assert "outside 4.85 to 5.67 GHz" in near.problems()[0]
    assert bodnar.plan(10_000_000, current=FACTORY).fosc <= bodnar.FOSC_MAX


def test_the_factory_setting_can_be_backed_up_and_restored(tmp_path):
    known, path = device(), tmp_path / "factory.json"
    assert run(tmp_path, "backup", path, clocks=(known,), hid=FakeHid(FACTORY))[0] == 0
    assert "restore_warning" not in json.loads(path.read_text())["meta"]
    hid = FakeHid(SETTINGS)
    code, text = run(tmp_path, "restore", path, clocks=(known,), hid=hid)
    assert code == 0, text
    assert hid.settings == FACTORY


# -- status and receiver query ----------------------------------------------------


def test_status_tells_an_only_clock_from_an_ambiguous_one():
    row = bodnar.snapshot([ZERO], FakeHid(SETTINGS))[0]
    assert row["only_clock"] and row["can_query_receiver"]
    assert not row["identity_ok"] and not row["command_identity_ok"]
    assert "--only-clock" in " ".join(bodnar.summary([row]))
    mini = replace(device(bodnar.MINI), path="/dev/hidraw5")
    for others, only in (([replace(OTHER, path="/dev/hidraw4")], False), ([mini], True)):
        row = bodnar.snapshot([ZERO, *others], FakeHid(SETTINGS))[0]
        assert row["only_clock"] is row["can_query_receiver"] is only
    for unit in (device(), replace(ZERO, inventory_complete=False)):
        assert not bodnar.snapshot([unit], FakeHid(SETTINGS))[0]["only_clock"]
    old = bodnar.snapshot([replace(ZERO, firmware="1.05")], FakeHid(SETTINGS))[0]
    assert old["only_clock"] and not old["can_query_receiver"]


def test_the_receiver_of_an_only_clock_can_be_asked(tmp_path):
    hid = Asked(SETTINGS, frames=[])
    code, text = run(tmp_path, "telemetry", "--ask", hid=hid)
    assert code == 0 and "Fix: 3D" in text
    assert {c[1] for c in hid.sent} == {bodnar.CMD_UBX} and hid.settings == SETTINGS


# -- changes ------------------------------------------------------------------------


def test_a_change_needs_the_option_and_names_it(tmp_path):
    for argv in (["set", "--enable2", "off"], ["identify", "1"]):
        hid = FakeHid(SETTINGS)
        code, text = run(tmp_path, *argv, hid=hid)
        assert code == 1 and "--only-clock" in text and not hid.sent
        code, text = run(tmp_path, *argv, "--only-clock", hid=hid)
        assert code == 0 and len(hid.sent) == 1, text


@pytest.mark.parametrize(
    "then",
    [
        (ZERO, replace(OTHER, path="/dev/hidraw4")),
        (replace(ZERO, path="/dev/hidraw4"),),
        (replace(ZERO, serial=OTHER.serial),),
        (replace(ZERO, inventory_complete=False),),
        (),
    ],
    ids=["second clock", "other path", "serial returned", "too many clocks", "unplugged"],
)
@pytest.mark.parametrize(
    "argv", [["set", "--drive", "16", "--only-clock"], ["telemetry", "--ask"]], ids=lambda a: a[0]
)
def test_the_clock_is_looked_for_again_before_a_command(tmp_path, argv, then):
    hid = FakeHid(SETTINGS)
    code, text = run(tmp_path, *argv, clocks=[(ZERO,), then], hid=hid)
    assert code == 1 and "only GPS clock of its model" in text
    assert not hid.sent


def test_the_option_relaxes_nothing_for_a_clock_with_a_serial(tmp_path):
    twins = (device(), replace(device(), path="/dev/hidraw4"))
    hid = FakeHid(SETTINGS)
    argv = ["--serial", twins[0].path, "set", "--drive", "16", "--only-clock"]
    code, text = run(tmp_path, *argv, clocks=twins, hid=hid)
    assert code == 1 and "same USB serial" in text and not hid.sent


def test_a_configured_serial_still_has_to_match(tmp_path):
    hid = FakeHid(SETTINGS)
    conf = "devices: {}\nstations: {}\ngpsdo: {serial: 0C7B12345678}\n"
    code, text = run(tmp_path, "set", "--drive", "16", "--only-clock", hid=hid, conf=conf)
    assert code == 1 and "no Leo Bodnar GPS clock with serial" in text and not hid.sent


# -- backups -------------------------------------------------------------------------


def test_a_backup_without_a_serial_names_the_model(tmp_path):
    path = tmp_path / "zero.json"
    assert run(tmp_path, "backup", path, hid=FakeHid(FACTORY))[0] == 0
    meta = json.loads(path.read_text())["meta"]
    assert meta == {"usb_id": "1dd2:2210", "model": MODELS["2210"]}
    second = (ZERO, replace(OTHER, path="/dev/hidraw4"))
    argv = ["--serial", ZERO.path, "backup", tmp_path / "no.json"]
    assert run(tmp_path, *argv, clocks=second, hid=FakeHid(FACTORY))[0] == 1
    # It also fits once the clock reports its serial again.
    for clocks, opts in (((ZERO,), ["--only-clock"]), ((device(),), [])):
        hid = FakeHid(SETTINGS)
        code, text = run(tmp_path, "restore", path, *opts, clocks=clocks, hid=hid)
        assert code == 0 and hid.settings == FACTORY, text
    mini = (device(bodnar.MINI),)
    assert run(tmp_path, "restore", path, clocks=mini, hid=FakeHid(SETTINGS))[0] == 1


def test_a_backup_of_a_known_clock_does_not_fit_one_without_a_serial(tmp_path):
    path = tmp_path / "known.json"
    path.write_text(json.dumps(backup()))
    hid = FakeHid(SETTINGS)
    code, text = run(tmp_path, "restore", path, "--only-clock", hid=hid)
    assert code == 1 and "different from the selected clock" in text and not hid.sent


# -- dashboard -------------------------------------------------------------------------


@pytest.fixture
def zero(clock):  # noqa: F811
    client, ext, _ = clock
    ext.gpsdo_conf = bodnar.GpsdoConf()
    ext.stations_file.path.write_text("devices: {}\nstations: {}\n")
    hid = ext.bodnar_opener = Asked(SETTINGS, frames=[])
    ext.bodnar_finder = lambda: [ZERO]
    ext.bodnar_reader = lambda: bodnar.snapshot(ext.bodnar_finder(), hid)
    assert isinstance(client, TestClient)
    return client, ext, hid


def test_dashboard_asks_the_receiver_of_an_only_clock(zero):
    client, ext, hid = zero
    query = {"serial": "0000000000", "ask": True}
    response = client.post(TELEMETRY, json=query)
    assert response.status_code == 200 and response.json()["fix"] == "3D", response.text
    ext.bodnar_finder = lambda: [ZERO, replace(OTHER, path="/dev/hidraw4")]
    ext._telemetry_after -= clockref.TELEMETRY_INTERVAL + 1
    hid.sent.clear()
    assert client.post(TELEMETRY, json=query).status_code == 503 and not hid.sent


def test_dashboard_changes_an_only_clock_after_a_confirmation(zero):
    client, ext, hid = zero
    change = {"serial": "0000000000", "drive_ma": 16}
    response = client.post(SET, json=change)
    assert response.status_code == 422 and "USB serial" in response.json()["detail"]
    assert client.post(SET, json={**change, "only_clock": "yes"}).status_code == 422
    assert not hid.sent
    assert client.post(SET, json={**change, "only_clock": True}).status_code == 200
    assert len(hid.sent) == 1 and hid.settings.drive_ma == 16
    ext.bodnar_finder = lambda: [ZERO, replace(OTHER, path="/dev/hidraw4")]
    again = {**change, "drive_ma": 24, "only_clock": True}
    assert client.post(SET, json=again).status_code == 422
    assert len(hid.sent) == 1
