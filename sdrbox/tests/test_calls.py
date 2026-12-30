"""Recording clear calls from the dashboard: who may open what, the job, the kept calls."""

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.commands import Settings, build
from sdrbox.config import Station
from sdrbox.inventory import DEMO_DEVICES, Device, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.sdrdsp_jobs import NeverTransmit, assert_receive_only, validate
from sdrbox.store import classify
from sdrbox.supervisor import Supervisor
from sdrbox.txguard import station_ranges
from sdrbox.web import create_app

from sdrbox import callchannels, calls, callsdemo, components, gain, location
from sdrbox import config as cfg

TOKEN = "a-token-for-the-tests"
HOME, OTHER = 438_512_500, 451_212_500
ASK = {"who": "HB9XYZ", "reason": "our own repeater", "hours": 2}


@pytest.fixture(autouse=True)
def switches(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRDSP_CLEAR_TRAFFIC", str(tmp_path / "clear-traffic.toml"))
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "location.yaml"))
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", str(tmp_path / "none"))
    # The helper runs with the interpreter of the tests, which has numpy.
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)


def _box(example_config_path, tmp_path, demo, token, args=None):
    conf = cfg.load(example_config_path)
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=demo, data_dir=tmp_path / "data"),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    ext = calls.make_extension(args, conf, m)
    ext.attach(m)
    app = create_app(m, autostart=False, extensions=[ext], token=token)
    headers = {"X-Sdrbox": "1", **({"Authorization": f"Bearer {token}"} if token else {})}
    client = TestClient(app, headers=headers)
    client.manager, client.ext = m, ext
    return client


HERE = SimpleNamespace(host="127.0.0.1", trusted_host=[])  # what `serve` was started with
LAN = SimpleNamespace(host="0.0.0.0", trusted_host=[])


@pytest.fixture(params=["login", "alone", "open"])
def demo(request, example_config_path, tmp_path):
    """A dashboard with a login, one that only its own computer reaches, one for everybody."""
    token = TOKEN if request.param == "login" else None
    args = HERE if request.param == "alone" else LAN
    with _box(example_config_path, tmp_path, True, token, args) as c:
        c.login, c.private = token is not None, request.param != "open"
        yield c


@pytest.fixture
def box(example_config_path, tmp_path, monkeypatch):
    pytest.importorskip("numpy")  # `sdrdsp calls` needs it
    monkeypatch.setattr(components, "installed", lambda cid: True)
    with _box(example_config_path, tmp_path, False, TOKEN) as c:
        yield c


def _keep(box, kind="amateur", name="120000-438.51250-1", sound=b"RIFFsound"):
    """A call as the recorder leaves it."""
    home = box.ext.folder / "2026-12-26"
    home.mkdir(parents=True, exist_ok=True)
    about = {**callsdemo.call(callsdemo.CALLS[0], time.time()), "id": f"2026-12-26/{name}"}
    about["allowed"] = {"kind": kind, "who": "HB9XYZ", "reason": "test"}
    del about["sound"]
    (home / f"{name}.json").write_text(json.dumps(about))
    (home / f"{name}.dmr").write_bytes(b"SDRDMR1\n" + b"\x01" + bytes(27))
    if sound:
        (home / f"{name}.wav").write_bytes(sound)
    return about["id"]


def test_the_panel_of_the_demo(demo):
    got = demo.get("/api/calls").json()
    assert got["private"] == demo.private and got["trouble"] is None
    assert got["allowed"]["test"]["who"] == "HB9XYZ"
    assert got["total"] == len(callsdemo.CALLS) + len(callsdemo.TEXTS)
    assert all(calls.CALL_ID.fullmatch(c["id"]) for c in got["calls"])
    assert {c["allowed"]["kind"] for c in got["calls"]} == {"amateur", "test"}
    assert any(r["ok"] for r in got["receivers"]) and got["running"] == []
    assert any("Telecommunications Act" in n for n in got["notes"])
    text = json.dumps(got).lower()
    assert "talkgroup" not in text and "radio_id" not in text


def test_a_radio_records(demo):
    r = demo.post(
        "/api/calls/start", json={"device": "rtl-3", "channels": "438.5125M, tetra:438.7M"}
    )
    assert r.status_code == 200, r.text
    st = demo.manager.quick["calls@rtl-3"]
    assert st.extra == {"command": "calls", "channels": [str(HOME), "tetra:438700000"]}
    assert demo.ext.status() == {"recording": ["calls@rtl-3"]}
    wait_for(lambda: demo.ext.latest.get("calls@rtl-3"))
    got = demo.get("/api/calls").json()
    assert got["running"][0]["channels"] == [str(HOME), "tetra:438700000"]
    said = got["latest"]["calls@rtl-3"]["channels"]
    assert [c["frequency_hz"] for c in said] == [HOME, 438_700_000] and said[1]["encrypted"] == 1
    # Record once more: the job goes on, and the panel keeps what it said a minute ago.
    pid = demo.manager.supervisor.jobs()["calls@rtl-3"].summary()["pid"]
    same = {"device": "rtl-3", "channels": "438.5125M, tetra:438.7M"}
    assert demo.post("/api/calls/start", json=same).status_code == 200
    assert demo.ext.latest["calls@rtl-3"]["channels"] == said
    assert demo.manager.supervisor.jobs()["calls@rtl-3"].summary()["pid"] == pid
    duplicate = {**same, "channels": "438.5M, tetra:438500000"}
    assert demo.post("/api/calls/start", json=duplicate).status_code == 422
    assert demo.manager.supervisor.jobs()["calls@rtl-3"].summary()["pid"] == pid
    # Other channels are another job, of which nothing is known yet.
    demo.manager.start_quick, start = (
        lambda st: SimpleNamespace(summary=dict),
        demo.manager.start_quick,
    )
    other = {"device": "rtl-3", "channels": "438.5125M"}
    assert demo.post("/api/calls/start", json=other).status_code == 200
    assert "calls@rtl-3" not in demo.ext.latest
    demo.manager.start_quick = start
    assert demo.post("/api/stations/calls@rtl-3/stop").status_code == 200
    assert demo.ext.status() is None


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"device": "nothing", "channels": "438.5M"}, 409),
        ({"device": "rtl-3", "channels": ""}, 422),
        ({"device": "rtl-3", "channels": "438.5M, somewhere"}, 422),
        ({"device": "rtl-3", "channels": "5G"}, 422),
        ({"device": "rtl-3", "channels": ["438.5M"] * 17}, 422),
        ({"device": "rtl-3", "channels": "p25:438.5M"}, 422),
        ({"device": "rtl-3", "channels": [f"tetra:{430 + i / 10}M" for i in range(9)]}, 422),
        ({"device": "rtl-3", "channels": {"a": 1}}, 422),
        ({"device": "rtl-3"}, 422),
    ],
)
def test_what_cannot_be_recorded_is_said(demo, body, code):
    r = demo.post("/api/calls/start", json=body)
    assert r.status_code == code and r.json()["detail"], r.text
    assert not demo.manager.quick


def test_test_mode_needs_a_private_dashboard(demo):
    assert demo.post("/api/calls/test/stop").json()["allowed"]["test"] is None  # closing does not
    r = demo.post("/api/calls/test", json={**ASK, "channels": "451.2125M"})
    if not demo.private:
        assert r.status_code == 403 and "login" in r.json()["detail"]
        assert demo.get("/api/calls").json()["allowed"]["test"] is None
        assert not demo.get("/api/calls?private=1&asked=1").json()["private"]
        return
    assert r.status_code == 200, r.text
    test = demo.get("/api/calls").json()["allowed"]["test"]
    assert test["channels"] == [OTHER] and test["until"] > time.time() + 7000
    (health,) = demo.ext.health()
    assert health.status == "PASS" and "1 channels outside the amateur bands" in health.detail
    for bad in ({"who": 5}, {"reason": None}, {"hours": "2"}, {"hours": True}, {"channels": "x"}):
        assert demo.post("/api/calls/test", json={**ASK, **bad}).status_code == 422
    assert demo.post("/api/calls/test", json={"hours": 2}).status_code == 422


def test_calls_of_others_are_played_on_a_private_dashboard_only(demo):
    ours = _keep(demo)
    theirs = _keep(demo, "test", "120001-451.21250-1")
    silent = _keep(demo, name="120002-438.51250-x-12", sound=None)
    r = demo.get(f"/api/calls/sound/{ours}")
    assert r.status_code == 200 and r.content == b"RIFFsound"
    assert r.headers["content-type"] == "audio/wav" and r.headers["cache-control"] == "no-store"
    assert demo.get(f"/api/calls/sound/{theirs}").status_code == (200 if demo.private else 403)
    if not demo.private:
        assert demo.post(f"/api/calls/sound/{theirs}").status_code == 403
    assert demo.get(f"/api/calls/sound/{silent}").status_code == 404
    for bad in ("2026-12-26/notes", "2026-12-26/120009-438.51250-1", "x/120000-438.51250-1"):
        assert demo.get(f"/api/calls/sound/{bad}").status_code == 404
    assert demo.get("/api/calls/sound/2026-12-26/..%2F..%2Fsecret").status_code == 404


def test_texts_of_others_are_shown_on_a_private_dashboard_only(demo):
    texts = {c["allowed"]["kind"]: c for c in demo.get("/api/calls").json()["calls"] if "text" in c}
    assert texts["amateur"]["text"].startswith("Exercise") and set(texts) == {"amateur", "test"}
    assert texts["test"]["text"] == ("Test 3 of the new handhelds" if demo.private else None)


def test_who_reaches_the_dashboard():
    for host, names, alone in (
        ("127.0.0.1", [], True), ("::1", [], True), ("localhost", [], True),
        ("0.0.0.0", [], False), ("192.168.1.20", [], False), ("", [], False),
        ("127.0.0.1", ["box.example"], False),
    ):  # fmt: skip
        assert calls.only_here(SimpleNamespace(host=host, trusted_host=names)) == alone
    assert not calls.only_here(None)


def test_a_proxy_makes_it_a_dashboard_for_others(example_config_path, tmp_path):
    with _box(example_config_path, tmp_path, True, None, HERE) as here:
        assert here.get("/api/calls").json()["private"]
        for header in ("X-Forwarded-For", "Forwarded", "x-real-ip"):
            through = {header: "192.168.1.20"}
            assert not here.get("/api/calls", headers=through).json()["private"]
            assert here.post("/api/calls/test", json=ASK, headers=through).status_code == 403


def test_who_asks_does_not_make_it_private(example_config_path, tmp_path):
    """Behind a proxy or a tunnel everybody seems to sit at this computer."""
    with _box(example_config_path, tmp_path, True, None, LAN) as lan:
        near = TestClient(lan.app, headers=lan.headers, client=("127.0.0.1", 50000))
        assert not near.get("/api/calls").json()["private"]
        assert near.post("/api/calls/test", json=ASK).status_code == 403


def test_how_to_switch_it_on_by_hand(demo, monkeypatch, tmp_path):
    how = demo.get("/api/calls").json()["terminal"]
    assert how["switch_on"].startswith("sudo sdrdsp calls switch on --who")
    assert calls.terminal()["test"].startswith("sudo -u sdr ") or os.name == "nt"
    monkeypatch.setattr(calls.oscompat, "WINDOWS", True)
    monkeypatch.setenv("SDRBOX_HOME", str(tmp_path))
    how = calls.terminal()
    assert how["switch_off"] == "sdrdsp calls switch off" and "sudo" not in str(how)
    assert how["open"] == f"start {tmp_path / 'sdr-shell.cmd'}"
    (tmp_path / "installed.txt").touch()
    assert "Start menu" in calls.terminal()["open"]
    monkeypatch.delenv("SDRBOX_HOME")
    assert calls.terminal()["open"] == "open a command prompt"


def test_a_dashboard_with_a_login_shows_nothing_without_it(demo):
    if not demo.login:
        pytest.skip("this one has none")
    ours = _keep(demo)
    demo.headers.pop("Authorization")
    for path in ("/api/calls", f"/api/calls/sound/{ours}"):
        assert demo.get(path).status_code == 401
    assert demo.post("/api/calls/test", json=ASK).status_code == 401


# --- with the real `sdrdsp calls` ------------------------------------------------------------


def test_kept_calls(box):
    first, second = _keep(box), _keep(box, name="120001-438.51250-2")
    got = box.get("/api/calls").json()
    assert got["trouble"] is None and got["total"] == 2 and got["bytes"] > 0
    assert [c["id"] for c in got["calls"]] == [second, first] and got["calls"][0]["sound"]
    assert box.post("/api/calls/delete", json={"ids": [first]}).json() == {"deleted": [first]}
    assert [c["id"] for c in box.get("/api/calls").json()["calls"]] == [second]
    for bad, code in (([], 422), ("x", 422), (["../../etc/passwd"], 404), ([first], 422)):
        assert box.post("/api/calls/delete", json={"ids": bad}).status_code == code
    assert "no voice decoder" in box.post(f"/api/calls/sound/{second}").json()["detail"]


def _past(box, call_id):
    """This call's time was over a second ago."""
    path = box.ext.folder / f"{call_id}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "until": time.time() - 1}))
    return path


def test_a_call_past_its_time_is_not_played(box):
    call = _keep(box)
    assert box.get(f"/api/calls/sound/{call}").content == b"RIFFsound"
    _past(box, call)
    for ask in (box.get, box.post):
        r = ask(f"/api/calls/sound/{call}")
        assert r.status_code == 404 and r.json()["detail"] == "no such call"


def test_the_list_is_read_again_when_something_in_it_ends(box, monkeypatch):
    """A call, or test mode, may end within the seconds for which the list is remembered."""
    now, asked = [1000.0], []
    clock = SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0], strftime=time.strftime)
    monkeypatch.setattr(calls, "time", clock)
    keep = [{**callsdemo.call(row, 1e9), "until": until} for row, until in
            zip(callsdemo.CALLS, (1001.0, 1e9), strict=False)]  # fmt: skip
    test = {"kind": "test", "who": "HB9XYZ", "reason": "test", "channels": [], "until": 1003.0}

    def ask(argv, *_):
        asked.append(now[0])
        left = [c for c in keep if c["until"] > now[0]]
        allowed = {"permanent": None, "test": test if test["until"] > now[0] else None}
        return {"total": len(left), "bytes": 1, "calls": left, "allowed": allowed}

    monkeypatch.setattr(box.ext, "ask", ask)
    seen = []
    for now[0] in (1000.0, 1000.9, 1001.0, 1002.9, 1003.0, 1012.9, 1013.0):
        got = box.get("/api/calls").json()
        seen.append((now[0], len(got["calls"]), bool(got["allowed"]["test"])))
    assert seen == [
        (1000.0, 2, True), (1000.9, 2, True), (1001.0, 1, True), (1002.9, 1, True),
        (1003.0, 1, False), (1012.9, 1, False), (1013.0, 1, False),
    ]  # fmt: skip
    assert asked == [1000.0, 1001.0, 1003.0, 1013.0]  # in between, no program is started


def test_calls_past_their_time_go_without_a_recorder_or_an_open_page(box, monkeypatch):
    past, fresh = _keep(box), _keep(box, name="120001-438.51250-2")
    path = _past(box, past)
    monkeypatch.setattr(calls, "FIRST_TIDY_S", 0.01)
    box.ext.start()
    try:
        wait_for(lambda: not path.exists(), timeout=30)
    finally:
        box.ext.stop()
    assert not path.with_suffix(".wav").exists() and not path.with_suffix(".dmr").exists()
    assert [c["id"] for c in box.get("/api/calls").json()["calls"]] == [fresh]
    assert not box.ext.tidying.is_alive()


def test_the_cleaning_goes_on_after_a_failure(box, monkeypatch, caplog):
    asked = []

    def ask(argv, *_):
        asked.append(argv[0])
        raise calls.PanelError("too many experiments still running")

    monkeypatch.setattr(box.ext, "ask", ask)
    box.ext.tidy()
    assert not asked  # nothing is kept: no program is started for it
    _keep(box)
    monkeypatch.setattr(calls, "FIRST_TIDY_S", 0.01)
    monkeypatch.setattr(calls, "TIDY_S", 0.01)
    box.ext.start()
    wait_for(lambda: len(asked) > 2)
    box.ext.stop()
    assert set(asked) == {"list"} and "too many experiments" in caplog.text


def test_the_demo_has_nothing_to_clean(demo):
    demo.ext.start()
    assert demo.ext.tidying is None
    demo.ext.stop()


def test_the_script_for_the_voice_decoder(box, monkeypatch):
    command = box.get("/api/calls").json()["voice_command"]
    if os.name != "nt":
        root, script = command.split(" ", 1)
        assert root == "sudo" and script.endswith("scripts/13-voice-codecs.sh")
        assert os.access(script, os.X_OK)
    monkeypatch.setattr(calls.oscompat, "WINDOWS", True)
    assert box.ext.voice_command() == "sdrdsp calls codecs"


def test_a_new_call_shows_at_once(box):
    assert box.get("/api/calls").json()["total"] == 0
    _keep(box)
    assert box.get("/api/calls").json()["total"] == 0  # read a moment ago
    box.ext.on_message("calls@rtl-3", time.time(), {"event": "call", "id": "x"})
    assert box.get("/api/calls").json()["total"] == 1


def test_the_recorder_says_what_it_may_not(box):
    r = box.post("/api/calls/start", json={"device": "rtl-3", "channels": "451.2125M"})
    assert r.status_code == 422 and "not in an amateur band" in r.json()["detail"]
    r = box.post("/api/calls/start", json={"device": "rtl-3", "channels": "430.1M, 438.5M"})
    assert r.status_code == 422 and "at once" in r.json()["detail"]
    assert not box.manager.quick and box.ext.health() == []


def test_both_programs_look_for_the_same_switches(box, tmp_path):
    r = box.post("/api/calls/test", json={**ASK, "channels": "451.2125M"})
    assert r.status_code == 200, r.text
    fixed, test = calls.switches()
    assert test.exists() and test.parent == location.path().parent
    fixed.write_text('enabled = true\nwho = "HB9XYZ"\nreason = "our network"\n')
    box.ext.forget()
    said = [h.detail for h in box.ext.health()]
    assert len(said) == 2 and "all channels" in said[0] and "test mode opens 1" in said[1]
    fixed.write_text("enabled = yes")
    box.ext.forget()
    assert [h.status for h in box.ext.health()] == ["PASS", "WARN"]
    assert box.post("/api/calls/test/stop").status_code == 200 and not test.exists()
    r = box.post("/api/calls/test", json={**ASK, "hours": 48})
    assert r.status_code == 422 and "24 hours" in r.json()["detail"]


def test_a_switch_from_a_terminal_shows_at_once(box):
    got = box.get("/api/calls").json()
    fixed, _ = calls.switches()
    assert got["allowed"]["permanent"] is None
    assert os.path.samefile(Path(got["allowed"]["switch_file"]).parent, fixed.parent)
    fixed.write_text('enabled = true\nwho = "HB9XYZ"\nreason = "our network"\n')
    assert box.get("/api/calls").json()["allowed"]["permanent"]["who"] == "HB9XYZ"
    fixed.unlink()
    assert box.get("/api/calls").json()["allowed"]["permanent"] is None


# --- the station -------------------------------------------------------------------------------


def _station(**extra):
    return Station("c", "rtl-3", "sdrdsp", extra={"command": "calls", **extra})


def test_the_command_line(example_config_path, tmp_path):
    conf = cfg.load(example_config_path)
    dev = Device.from_kwargs(next(d for d in DEMO_DEVICES if d["driver"] == "rtlsdr"))
    st = _station(channels=["438.5125M", "Tetra: 438.7M"])
    argv = build(st, dev, conf.devices["rtl-3"], Settings(data_dir=tmp_path))
    at = argv.index("calls")
    assert argv[at + 1] == "live" and "--leased" in argv
    assert argv[argv.index("--folder") + 1] == str(callchannels.folder(tmp_path))
    assert argv[-4:] == ["--freq", str(HOME), "--freq", "tetra:438700000"]
    ((low, high),) = station_ranges(st, conf)
    assert low <= HOME - 2.4e6 and high >= 438_700_000 + 2.4e6
    assert gain.station_freq(st) == (HOME + 438_700_000) / 2


@pytest.mark.parametrize(
    "raw",
    [{}, {"channels": []}, {"channels": ["438.5M"], "freq": "438.5M"}, {"channels": "nowhere"},
     {"channels": ["438.5M"], "source": "file:x.sigmf-meta"}],
)  # fmt: skip
def test_a_station_with_a_mistake(raw):
    with pytest.raises(ValueError):
        validate({"command": "calls", **raw})


def test_no_station_turns_a_switch():
    for action in ("switch", "test", "delete"):
        with pytest.raises(NeverTransmit):
            assert_receive_only(["python3", "-m", "sdrdsp", "calls", action, "on"])
    with pytest.raises(ValueError):
        validate({"command": "calls", "channels": ["438.5M"], "args": ["tx"]})


def test_the_message_log_names_a_call():
    one, status = callsdemo.lines([HOME], time.time(), 0)
    kind, _, label = classify(one)
    assert kind == "other" and "438.51250 MHz" in label and "4.32 s" in label
    note = {"event": "call", "kind": "text", "system": "tetra", "frequency_hz": 438_900_000}
    assert classify(note)[2] == "tetra text message 438.90000 MHz"
    assert classify(status)[2] is None


@pytest.mark.parametrize(
    "channels",
    [
        ["438.5M", "tetra:438500000"],
        ["tetra:438.5M", "dmr:438500000"],
        ["438.5M", "438500000"],
    ],
)
def test_duplicate_channels_rejected_before_start(channels):
    with pytest.raises(callchannels.CallsError, match="twice"):
        validate({"command": "calls", "channels": channels})
    with pytest.raises(callchannels.CallsError, match="twice"):
        callchannels.parse_channels(channels)
    assert len(callchannels.parse_channels(["438.5M", "tetra:438.7M"])) == 2


def test_duration_and_deferred_sound_on_a_station(example_config_path):
    from sdrbox.commands import restarts

    conf = cfg.load(example_config_path)
    dev = Device.from_kwargs(next(d for d in DEMO_DEVICES if d["driver"] == "rtlsdr"))
    limits = {"channels": ["438.5M"], "seconds": 60, "no_sound": True}
    st = _station(**limits)
    argv = build(st, dev, conf.devices["rtl-3"], Settings())
    assert float(argv[argv.index("--seconds") + 1]) == 60
    assert "--no-sound" in argv
    assert not restarts(st)
    assert restarts(_station(channels=["438.5M"]))
    for bad in (
        {"seconds": 0},
        {"seconds": -1},
        {"seconds": True},
        {"seconds": float("nan")},
        {"seconds": float("inf")},
        {"seconds": "60"},
        {"no_sound": "false"},
        {"args": ["--seconds", "30"]},
    ):
        with pytest.raises(ValueError):
            validate({"command": "calls", **limits, **bad})


def test_preview_never_takes_a_radio_and_start_rechecks_the_plan(box):
    options = {
        "device": "rtl-3",
        "channels": "438.5M, tetra:438.7M",
        "seconds": 60,
        "no_sound": True,
        "rate": "1.024M",
        "gain": 12.5,
    }
    res = box.post("/api/calls/check", json=options)
    assert res.status_code == 200, res.text
    plan = res.json()
    assert plan["channels"] == ["dmr:438500000", "tetra:438700000"]
    assert plan["rate"] == 1024000 and not plan["rate_provisional"]
    assert plan["seconds"] == 60 and plan["no_sound"]
    assert not box.manager.quick
    for wrong in ({"rate": "4M"}, {"gain": 51}, {"channels": "451.5M"}):
        res = box.post("/api/calls/start", json={**options, **wrong})
        assert res.status_code == 422 and not box.manager.quick


def test_simulated_job_receives_only_checked_options(demo):
    options = {
        "device": "rtl-3",
        "channels": "438.5M",
        "seconds": 60,
        "no_sound": True,
        "rate": "1.024M",
        "gain": 12.5,
    }
    assert demo.post("/api/calls/check", json=options).json()["demo"]
    assert not demo.manager.quick
    assert demo.post("/api/calls/start", json=options).status_code == 200
    st = demo.manager.quick["calls@rtl-3"]
    assert st.rate == 1024000 and st.gain == 12.5
    assert st.extra["seconds"] == 60 and st.extra["no_sound"] is True
    for wrong in (
        {"gain": True},
        {"rate": False},
        {"rate": "0"},
        {"seconds": 0},
        {"no_sound": "no"},
        {"args": ["--anything"]},
    ):
        res = demo.post("/api/calls/start", json={**options, **wrong})
        assert res.status_code == 422 and demo.manager.quick["calls@rtl-3"] == st
