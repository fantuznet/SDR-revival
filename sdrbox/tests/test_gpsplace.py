"""The last GPS fix against the saved position: what the dashboard keeps, refuses and stops.

Made-up fixes and simulated radios. The comparison is the real one (sdrdsp/gpsfix.py of
this checkout, whose own rules tests/test_gpsfix.py covers).
"""

import io
import json
import os
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.cli import build_parser
from sdrbox.txconsole import ConsoleError
from sdrbox.web import create_app
from test_gps import done, setup, snap  # noqa: F401
from test_txbeacon import box  # noqa: F401
from test_txconsole import GOOD, RAW, FakeProc, at, audit, make, sdrdsp_env  # noqa: F401

from sdrbox import config as cfg
from sdrbox import gpsplace, location, txconsole, txguard

pytestmark = pytest.mark.checkout  # runs sdrdsp from the repository
pytest.importorskip("numpy")  # sdrdsp's --check needs it

GENEVA = (46.204, 6.143)
COMO = (45.8081, 9.0852)  # Italy
MILAN = (45.4642, 9.19)
TOKEN = {"Authorization": "Bearer secret-token-1", "X-Sdrbox": "1"}


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
    folder = tmp_path / "state"
    folder.mkdir()
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(folder / "location.yaml"))
    return folder


def fix(where, ago=0.0, **more):
    point = {"lat": where[0], "lon": where[1], "alt": 200.0, "time": time.time() - ago, "sats": 7}
    gpsplace.record({**point, **more})
    return gpsplace.fix()


def geneva(tmp_path, **kw):
    """A box in Geneva with a radio, unless the test says simulated."""
    return make(tmp_path, at(GENEVA), **{"simulate": False, "popen": FakeProc, **kw})


def refused(fn, *args, status, match):
    with pytest.raises(ConsoleError, match=match) as exc:
        fn(*args)
    assert exc.value.status == status
    return str(exc.value)


# -- the two files ---------------------------------------------------------------


def test_both_packages_mean_the_same_files_and_place():
    from sdrdsp import gpsfix

    assert gpsfix.fix_file() == gpsplace.fix_file()
    assert gpsfix.dismissed_file() == gpsplace.dismissed_file()
    assert (gpsfix.SAME_KM, gpsfix.MAX_BYTES) == (gpsplace.SAME_KM, gpsplace.MAX_BYTES)
    kept = fix(COMO, spread_m=6.0)
    assert gpsfix.last() == gpsfix.Fix(*COMO, kept["time"], 0.006)
    boot, up = gpsfix.uptime()  # both read it the same way, where there is one
    run = gpsplace.uptime()
    assert run.get("boot", "") == boot and abs(run.get("up", 0.0) - up) < 60
    assert gpsfix.stamp() == gpsplace.stamp()


def test_a_dismissal_ends_when_the_gps_moves_on():
    first = fix(COMO)
    before = gpsplace.stamp()
    kept = gpsplace.dismiss(first, GENEVA, "x" * 200)
    assert kept["fix"] == first and kept["saved"] == list(GENEVA) and len(kept["who"]) == 80
    assert abs(kept["time"] - time.time()) < 60 and gpsplace.stamp() != before
    fix((COMO[0] + 0.01, COMO[1]))  # a kilometre on: the same place
    assert gpsplace.dismissed_file().exists()
    fix(MILAN)
    assert not gpsplace.dismissed_file().exists()
    gpsplace.dismissed_file().write_text("{")  # unreadable: dismisses nothing, and goes
    fix(MILAN)
    assert not gpsplace.dismissed_file().exists()


def test_a_reader_in_the_way_delays_the_write(monkeypatch):
    """Windows refuses to replace a file that somebody has open."""
    real, left = os.replace, [3]

    def replace(a, b):
        if left[0]:
            left[0] -= 1
            raise PermissionError("in use")
        real(a, b)

    monkeypatch.setattr(gpsplace.os, "replace", replace)
    monkeypatch.setattr(gpsplace.time, "sleep", lambda s: None)
    assert fix(COMO)["lat"] == COMO[0]
    left[0] = gpsplace.TRIES
    with pytest.raises(PermissionError):
        fix(MILAN)


# -- the GPS extension writes ------------------------------------------------------


def capture(ext, fake, where, simulated=False):
    point = {"lat": where[0], "lon": where[1], "alt": 200.0, "sats": 7, "spread_m": 4.0}
    result = snap(fix={"ok": True, "position": point})
    fake.env["GPS_RESULT"] = json.dumps({**result, "simulated": simulated})
    ext.queue.append(("hackrf", True))
    ext.tick()
    assert done(ext)


def test_a_real_fix_is_kept_and_reported(setup):  # noqa: F811
    m, ext, fake, _ = setup
    told = []
    m.tx_guard = SimpleNamespace(
        console=SimpleNamespace(fix_arrived=lambda: told.append(ext.capture))
    )
    capture(ext, fake, COMO, simulated=True)
    assert gpsplace.fix() is None and not told
    capture(ext, fake, COMO)
    kept = gpsplace.fix()
    assert (kept["lat"], kept["lon"], kept["spread_m"], kept["device"]) == (*COMO, 4.0, "hackrf")
    assert wait_for(lambda: told == [None])
    # Also when the clock was set back since the fix before.
    fix(COMO, ago=-86400.0)
    capture(ext, fake, MILAN)
    assert gpsplace.fix()["lat"] == MILAN[0]


def test_a_fix_that_cannot_be_kept_is_tried_again(setup, files):  # noqa: F811
    _, ext, fake, _ = setup
    files.rmdir()
    capture(ext, fake, COMO)
    assert ext.last_fix["lat"] == COMO[0] and "gps-fix" in ext.place_error
    files.mkdir()
    ext.tick()
    assert ext.place_error is None and gpsplace.fix()["lat"] == COMO[0]


def test_a_clock_set_after_the_fix_does_not_make_it_old(setup, files, monkeypatch):  # noqa: F811
    """A Raspberry Pi that was off for three weeks takes its first fix with the old date."""
    if not gpsplace.uptime():
        pytest.skip("only Linux says how long it has been on")
    from sdrdsp import bands, gpsfix
    from sdrdsp.countries.where import locate

    _, ext, fake, _ = setup
    monkeypatch.setattr(ext, "_due", lambda _now: None)  # three weeks later it is
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() - 21 * 86400)
    files.rmdir()  # and it is kept at the second try only
    capture(ext, fake, COMO)
    monkeypatch.setattr(time, "time", real)  # a time source answers
    files.mkdir()
    ext.tick()
    kept = gpsfix.last()
    assert kept.time < real() - 20 * 86400
    assert bands.gps_verdict("CH-HB9", GENEVA, locate(*GENEVA))["counts"]
    ext.last_fix = {**ext.last_fix, "time": kept.time + 1}
    ext._fix_run = {}  # from the results log, after another start of the computer
    ext._keep_place()
    assert not bands.gps_verdict("CH-HB9", GENEVA, locate(*GENEVA))["counts"]


def test_the_fix_of_the_last_run_counts_after_a_restart(setup, monkeypatch):  # noqa: F811
    _, ext, fake, _ = setup
    monkeypatch.setattr(ext, "_loop", lambda: None)
    capture(ext, fake, COMO)
    gpsplace.fix_file().unlink()  # an update from a version that did not keep it
    ext._thread = None
    ext.start()
    assert gpsplace.fix()["lat"] == COMO[0]
    fix(MILAN, ago=-5)  # newer than the results log
    ext._thread = None
    ext.start()
    assert gpsplace.fix()["lat"] == MILAN[0]


# -- the Transmit page refuses ---------------------------------------------------------


@pytest.mark.parametrize("simulate", [False, True])
def test_the_page_refuses_until_the_position_is_corrected(tmp_path, sdrdsp_env, simulate):  # noqa: F811
    m, _, c = geneva(tmp_path, simulate=simulate)
    assert c.state()["enabled"] and c.state()["gps"] is None
    fix(COMO)
    st = c.state()
    assert not st["enabled"] and st["bands"] == [] and st["bands_error"] is None
    assert len(st["reasons"]) == 1 and st["reasons"][0] == st["gps"]["refused"]
    for words in ("in Italy", "in Switzerland", "save the right position", "dismiss"):
        assert words in st["gps"]["refused"]
    assert (st["gps"]["lat"], st["gps"]["alt"]) == (COMO[0], 200.0)
    refused(c.arm, GOOD, "x", status=403, match="in Italy")
    assert audit(tmp_path)[-1]["event"] == "refused" and not c.armed
    # The first way out: the position is saved, and Italy's rules count.
    location.write(*COMO)
    m.reload(cfg.parse(at(COMO)))
    assert c.state()["enabled"] and c.state()["rules"]["country"] == "Italy"
    assert c.arm(GOOD, "x")["confirm"] == "I/HB9GUS"


def test_a_dismissed_fix_and_what_ends_it(tmp_path, sdrdsp_env):  # noqa: F811
    m, _, c = geneva(tmp_path)
    seen = fix(COMO)
    got = c.dismiss_gps({"time": seen["time"]}, "10.0.0.7")["gps"]
    assert got["refused"] is None and got["dismissed"]["who"] == "dashboard, 10.0.0.7"
    assert abs(got["dismissed"]["time"] - time.time()) < 60
    line = audit(tmp_path)[-1]
    assert line["event"] == "gps-dismissed" and line["client"] == "10.0.0.7"
    assert line["gps"]["name"] == "Italy" and line["saved"] == list(GENEVA)
    assert c.arm(GOOD, "x")["confirm"] == "HB9GUS"
    fix((COMO[0] + 0.005, COMO[1]))
    assert c.state()["enabled"]
    fix(MILAN)
    refused(c.arm, GOOD, "x", status=403, match="in Italy")
    c.dismiss_gps({"time": gpsplace.fix()["time"]}, "x")
    assert c.state()["enabled"]
    m.reload(cfg.parse(at((46.95, 7.45))))  # another position than the one it was said about
    refused(c.arm, GOOD, "x", status=403, match="in Italy")


def test_no_old_or_agreeing_fix_changes_anything(tmp_path, sdrdsp_env):  # noqa: F811
    _, _, c = geneva(tmp_path)
    fix((46.21, 6.15))
    assert c.arm(GOOD, "x") and c.state()["gps"]["elsewhere"] is False
    fix(COMO, ago=8 * 86400)
    assert c.arm(GOOD, "x")
    gps = c.state()["gps"]
    assert gps["elsewhere"] and not gps["counts"] and gps["refused"] is None


def test_a_refusal_ends_with_the_time_the_fix_counts(tmp_path, sdrdsp_env, monkeypatch):  # noqa: F811
    now = [time.time()]
    _, _, c = geneva(tmp_path, clock=lambda: now[0])
    fix(COMO)
    assert not c.state()["enabled"]
    runs, real = [], c._control
    monkeypatch.setattr(c, "_control", lambda *a: runs.append(a) or real(*a))
    c.state()
    assert not runs  # kept between two polls of the page
    now[0] += 8 * 86400
    c.state()
    assert runs


def test_a_fix_that_cannot_be_read_stops_the_page(tmp_path, sdrdsp_env):  # noqa: F811
    _, _, c = geneva(tmp_path)
    gpsplace.fix_file().write_text('{"lat": 46.2')
    refused(c.arm, GOOD, "x", status=403, match="cannot verify")
    assert "GPS position" in c.state()["bands_error"]


def test_a_fix_that_was_not_kept_stops_the_page(tmp_path, sdrdsp_env):  # noqa: F811
    m, _, c = geneva(tmp_path)
    m.gps = SimpleNamespace(place_error="disk full")
    refused(c.arm, GOOD, "x", status=403, match="cannot be kept.*disk full")


def test_an_sdrdsp_that_does_not_look_at_the_gps_is_refused(tmp_path, monkeypatch):
    _, _, c = geneva(tmp_path)
    answer = {
        "licence": "CH-HB9",
        "ceiling": [[430000000, 440000000]],
        "bands": [{"name": "70 cm", "low": 430000000, "high": 440000000}],
    }

    def control(argv, cwd, timeout):
        return txconsole.ProcessOutput(0, json.dumps(answer), "")

    monkeypatch.setattr(c, "_control", control)
    assert c.state()["enabled"]  # nothing to compare
    fix(GENEVA)
    assert not c.state()["enabled"] and "update it" in c.state()["bands_error"]
    answer["gps"] = {"lat": 1}
    refused(c.arm, GOOD, "x", status=403, match="cannot verify")


@pytest.mark.parametrize("out", ["", "[]", '{"gps": null}', '{"gps": {"lat": 1}}'])
def test_a_refusal_that_cannot_be_read_is_one(tmp_path, monkeypatch, out):
    _, _, c = geneva(tmp_path)
    monkeypatch.setattr(
        c, "_control", lambda *a: txconsole.ProcessOutput(txconsole.GPS_REFUSED, out, "")
    )
    refused(c.arm, GOOD, "x", status=403, match="cannot verify")


# -- a fix that comes in later ------------------------------------------------------------


def test_a_fix_after_arming(tmp_path, sdrdsp_env):  # noqa: F811
    _, _, c = geneva(tmp_path)
    body = {"arm_id": c.arm(GOOD, "x")["arm_id"], "confirm": "HB9GUS"}
    fix(GENEVA)  # agrees, but what was confirmed was checked without it
    refused(c.fire, body, "x", status=409, match="new GPS position")
    body["arm_id"] = c.arm(GOOD, "x")["arm_id"]
    fix(COMO)
    refused(c.fire, body, "x", status=409, match="new GPS position")
    c.fix_arrived()
    assert not c.armed
    refused(c.fire, body, "x", status=409, match="not armed")
    refused(c.arm, GOOD, "x", status=403, match="in Italy")
    assert c.current is None and not [e for e in audit(tmp_path) if e["event"] == "fire"]


@pytest.mark.parametrize("simulate", [False, True])
def test_a_fix_stops_what_is_on_the_air(tmp_path, sdrdsp_env, simulate):  # noqa: F811
    kw = {} if not simulate else {"popen": txconsole.subprocess.Popen}
    _, guard, c = geneva(tmp_path, simulate=simulate, **kw)
    armed = c.arm({**GOOD, "text": "VVV " * 10}, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    fix(GENEVA)
    c.fix_arrived()
    assert c.current is not None and c.current.stop_reason is None  # it agrees
    tx = c.current
    fix(COMO)
    c.fix_arrived()
    assert "in Italy" in tx.stop_reason
    assert wait_for(lambda: c.current is None and guard.session is None)
    stop = [e for e in audit(tmp_path) if e["event"] == "stop"][-1]
    assert stop["client"] == "gps" and "in Italy" in stop["reason"]


@pytest.mark.parametrize("then", [COMO, (46.21, 6.15), None, "lat: [", "set: 2026-13-45"])
def test_another_saved_position_stops_what_is_on_the_air(tmp_path, sdrdsp_env, files, then):  # noqa: F811
    """sdrdsp gets the position from here and never sees that the file changed."""
    location.write(*GENEVA)
    _, guard, c = make(tmp_path, simulate=False, popen=FakeProc)
    armed = c.arm(GOOD, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    tx = c.current
    location.write(*GENEVA)  # saved again: the same place
    time.sleep(0.5)
    assert c.current is tx and tx.stop_reason is None
    if isinstance(then, tuple):
        location.write(*then)
    elif then:
        location.path().write_text(then)
    else:
        location.clear()
    assert wait_for(lambda: c.current is None and guard.session is None)
    assert "saved position has changed" in tx.stop_reason
    assert "saved position has changed" in audit(tmp_path)[-1]["stopped"]


def test_another_saved_position_stops_a_beacon_on_the_air(box, files):  # noqa: F811
    location.write(*GENEVA)
    b = box()
    first = datetime.fromtimestamp(b.ask()["next"], UTC)
    b.step(first.timestamp())
    tx = b.c.current
    time.sleep(0.5)
    assert b.c.current is tx and tx.stop_reason is None
    location.write(*COMO)
    assert wait_for(lambda: b.c.current is None)
    assert "saved position has changed" in tx.stop_reason
    b.step(b.c.beacon.next)  # and the next turn is not sent with the old call
    assert len(b.procs) == 1 and not b.c.beacon.on


@pytest.mark.parametrize("fault", ["error", "crash", "busy"])
def test_a_fix_that_cannot_be_compared_stops_too(tmp_path, sdrdsp_env, monkeypatch, fault):  # noqa: F811
    _, _, c = geneva(tmp_path)
    armed = c.arm(GOOD, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    tx = c.current
    fix(GENEVA)
    monkeypatch.setattr(txconsole.time, "sleep", lambda s, real=time.sleep: real(0.01))
    if fault == "busy":
        for _ in range(txconsole.TX_CONTROL_JOBS):
            assert c._control_slots.acquire(blocking=False)
    else:
        kind = OSError if fault == "error" else TypeError

        def broken(*_args):
            raise kind("sdrdsp is gone")

        monkeypatch.setattr(c, "_control", broken)
    c.fix_arrived()
    assert ("already running" if fault == "busy" else "sdrdsp is gone") in tx.stop_reason


def test_nothing_is_asked_while_nothing_is_armed(tmp_path, sdrdsp_env, monkeypatch):  # noqa: F811
    _, _, c = geneva(tmp_path)
    monkeypatch.setattr(c, "_control", lambda *a: pytest.fail("asked"))
    c.fix_arrived()


def test_a_newer_question_wins(tmp_path, sdrdsp_env, monkeypatch):  # noqa: F811
    """A slow answer from before the fix must not hide the refusal after it."""
    _, _, c = geneva(tmp_path)
    real, first = c._control, [True]

    def control(*args):
        answer = real(*args)
        if first:
            first.clear()
            fix(COMO)
            assert c.bands() == [] and c.gps_refused  # the page asks meanwhile
        return answer

    monkeypatch.setattr(c, "_control", control)
    c.bands(refresh=True)
    assert "in Italy" in c.gps_refused and c.reasons()


def test_a_beacon_ends_and_says_so(box):  # noqa: F811
    b = box(raw=at(GENEVA))
    b.ask()
    fix(COMO)
    b.c.fix_arrived()
    view = b.c.beacon.view()
    assert not view["on"] and "in Italy" in view["ended_why"] and not b.procs
    assert [r.status for r in b.c.beacon.health()] == ["WARN"]
    assert "in Italy" in b.events("beacon-ended")[-1]["reason"]
    with pytest.raises(ConsoleError, match="in Italy"):
        b.ask()


def test_a_beacon_looks_before_each_transmission(box):  # noqa: F811
    b = box(raw=at(GENEVA))
    first = datetime.fromtimestamp(b.ask()["next"], UTC)
    b.step(first.timestamp())
    assert len(b.procs) == 1
    b.finish()
    fix(COMO)  # nobody told the console
    b.step(b.c.beacon.next)
    assert len(b.procs) == 1 and not b.c.beacon.on
    assert "in Italy" in b.c.beacon.ended_why and b.c.beacon.health()


# -- who may dismiss, and when -----------------------------------------------------------


def test_dismissing_needs_the_login(tmp_path, sdrdsp_env):  # noqa: F811
    seen = fix(COMO)
    m, guard, c = geneva(tmp_path, token_set=False)
    refused(c.dismiss_gps, {"time": seen["time"]}, "x", status=403, match="no login")
    m, guard, c = geneva(tmp_path)
    app = create_app(m, autostart=False, extensions=[guard], token="secret-token-1")
    body, url = {"time": seen["time"]}, "/api/tx/gps/dismiss"
    with TestClient(app) as client:
        assert client.post(url, json=body, headers={"X-Sdrbox": "1"}).status_code == 401
        no_header = {"Authorization": TOKEN["Authorization"]}
        assert client.post(url, json=body, headers=no_header).status_code == 403
        assert client.get(url, headers=TOKEN).status_code == 405
        assert not gpsplace.dismissed_file().exists() and not c.state()["enabled"]
        r = client.post(url, json=body, headers=TOKEN)
        assert r.status_code == 200 and r.json()["gps"]["dismissed"]
        assert client.get("/api/tx/console", headers=TOKEN).json()["enabled"]
        rows = client.get("/api/tx/audit", headers=TOKEN).json()
        # The history on the page is redacted: no position in it.
        assert rows[0]["event"] == "gps-dismissed" and set(rows[0]) == {"time", "event"}


def test_a_dismissal_is_about_the_fix_the_person_saw(tmp_path, sdrdsp_env):  # noqa: F811
    _, _, c = geneva(tmp_path)
    seen = fix(COMO, ago=60)
    for bad in (None, {}, [], {"time": True}, {"time": "now"}):
        refused(c.dismiss_gps, bad, "x", status=400, match="time")
    fix(MILAN)
    refused(c.dismiss_gps, {"time": seen["time"]}, "x", status=409, match="newer")
    assert not gpsplace.dismissed_file().exists()


def test_nothing_is_dismissed_in_advance(tmp_path, sdrdsp_env):  # noqa: F811
    _, _, c = geneva(tmp_path)
    refused(c.dismiss_gps, {"time": 1}, "x", status=409, match="no GPS position")
    for seen in (fix(GENEVA), fix(COMO, ago=8 * 86400)):
        refused(c.dismiss_gps, {"time": seen["time"]}, "x", status=409, match="no GPS position")
    location.path().write_text("lat: x")
    fix(COMO)
    refused(c.dismiss_gps, {"time": 1}, "x", status=409, match="which country")
    assert not gpsplace.dismissed_file().exists()


def test_a_dismissal_that_cannot_be_written_down_does_not_count(tmp_path, sdrdsp_env, monkeypatch):  # noqa: F811
    _, _, c = geneva(tmp_path)
    body = {"time": fix(COMO)["time"]}
    log = tmp_path / "audit.jsonl"
    log.unlink(missing_ok=True)
    log.mkdir()
    refused(c.dismiss_gps, body, "x", status=503, match="audit log")
    log.rmdir()

    def full(*_args):
        raise OSError("disk full")

    with monkeypatch.context() as mp:
        mp.setattr(gpsplace, "_write", full)
        refused(c.dismiss_gps, body, "x", status=503, match="disk full")
    assert not c.state()["enabled"] and not gpsplace.dismissed_file().exists()


# -- the command line ------------------------------------------------------------------


def tx(tmp_path, *words):
    path = tmp_path / "stations.yaml"
    if not path.exists():
        path.write_text(cfg.yaml.safe_dump(at(GENEVA, RAW)))
    args = build_parser().parse_args(["--config", str(path), "tx", *words])
    args.switch, args.token_file = str(tmp_path / "on"), str(path)
    out = io.StringIO()
    return txguard.cmd_tx(args, out), out.getvalue()


def test_the_command_line_shows_and_dismisses(tmp_path, sdrdsp_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SUDO_USER", "alex")
    (tmp_path / "on").touch()
    code, text = tx(tmp_path, "dismiss-gps")
    assert code == 1 and "nothing to dismiss" in text
    assert "position" not in tx(tmp_path)[1]
    fix(COMO)
    code, text = tx(tmp_path)
    assert "NO  position" in text and "in Italy" in text and "can transmit" not in text
    code, text = tx(tmp_path, "dismiss-gps")
    assert code == 0 and "in Italy" in text
    assert json.loads(gpsplace.dismissed_file().read_text())["who"] == "command line, alex"
    code, text = tx(tmp_path)
    assert "dismissed by command line, alex" in text and "The TX page can transmit" in text
    assert tx(tmp_path, "dismiss-gps")[0] == 1
    fix(GENEVA)
    assert "agrees with the GPS" in tx(tmp_path)[1]


def test_the_command_line_dismisses_nothing_it_cannot_compare(tmp_path, sdrdsp_env):  # noqa: F811
    gpsplace.fix_file().write_text("{")
    code, text = tx(tmp_path, "dismiss-gps")
    assert code == 1 and "not dismissed" in text and not gpsplace.dismissed_file().exists()
    assert "NO  position" in tx(tmp_path)[1]


def test_the_command_line_says_what_sdrdsp_makes_of_the_gps(tmp_path, monkeypatch):
    from sdrbox import invent

    asked, said = [], {}

    def sdrdsp(words, timeout):
        asked.append(words)
        return {"gps": said}

    monkeypatch.setattr(invent, "sdrdsp_json", sdrdsp)
    fix(COMO)
    said.update(name="Como, Italy", elsewhere=True)
    text = tx(tmp_path)[1]
    assert "ok  position  the GPS said Como, Italy, too long ago to count" in text
    assert asked == [["country", f"--lat={GENEVA[0]}", f"--lon={GENEVA[1]}", "--gps"]]
    said.update(refused="the GPS puts the box in Italy")
    assert "NO  position  the GPS puts the box in Italy" in tx(tmp_path)[1]
    said.clear()
    assert "ok  position  agrees with the GPS" in tx(tmp_path)[1]
