"""Pagers panel: live POCSAG pages from the store, starting multimon-ng on a
radio, and sdrdsp's POCSAG decoder on recordings (python3 -m sdrdsp.panel)."""

import dataclasses
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings, build
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.store import Store
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import pagers

ROOT = Path(__file__).resolve().parents[2]
MULTIMON_MODES = pagers.multimon_modes  # the real probe, before the fixture stubs it


@pytest.fixture(autouse=True)
def sdrdsp_here(monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))
    # whatever multimon-ng this machine has (or not): unknown, every mode offered
    monkeypatch.setattr(pagers, "multimon_modes", lambda: None)


@pytest.fixture
def box(example_config_path, tmp_path):
    conf = cfg.load(example_config_path)
    conf = dataclasses.replace(conf, sections={**conf.sections, "regions": ["CH"]})
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path / "data"),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    m.message_store = Store(tmp_path / "messages.db")
    ext = pagers.make_extension(None, conf, m)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as c:
        c.manager, c.ext = m, ext
        yield c
        m.shutdown()


def _page(ric, msg, proto="POCSAG1200", func=3):
    return {"protocol": proto, "address": ric, "function": func, "message": msg}


def test_latest_pages_and_most_paged(box):
    store = box.manager.message_store
    now = time.time()
    store.add("pager@nesdr", _page(1234567, "QRV?"), now - 300, "multimon")
    store.add("pager@nesdr", _page(1234567, "QRT 73", "POCSAG512"), now - 60, "multimon")
    store.add("pager@nesdr", _page(208, "0123", func=0), now - 120, "multimon")
    store.add("pager@nesdr", _page(9, "old"), now - 30 * 86400, "multimon")
    store.add("ism", {"model": "Nexus-TH", "id": 7, "temperature_C": 3.1}, now, "rtl_433")
    res = box.get("/api/pagers").json()
    assert res["store"] and res["total"] == 3 and res["days"] == 7
    assert [p["message"] for p in res["items"]] == ["QRT 73", "0123", "QRV?"]
    assert res["items"][0] == {
        "time": pytest.approx(now - 60),
        "station": "pager@nesdr",
        "protocol": "POCSAG512",
        "ric": "1234567",
        "function": 3,
        "message": "QRT 73",
        "level": None,
    }
    top = res["rics"][0]
    assert (top["ric"], top["count"], top["message"]) == ("1234567", 2, "QRT 73")
    assert res["ric_count"] == 2 and res["protocols"] == {"POCSAG1200": 2, "POCSAG512": 1}
    # one RIC; a longer look back finds the old page too
    one = box.get("/api/pagers", params={"ric": "208"}).json()
    assert [p["message"] for p in one["items"]] == ["0123"] and one["total"] == 1
    assert box.get("/api/pagers", params={"days": 60}).json()["total"] == 4
    # the region's note about pagers (telecom secrecy in CH) is shown
    assert any(n.startswith("CH:") and "pagers" in n for n in res["notes"])
    assert res["dapnet_hz"] == 439_987_500 and "FLEX" in res["modes"]


def test_no_store_still_answers(box):
    box.manager.message_store = None
    res = box.get("/api/pagers").json()
    assert res["store"] is False and res["items"] == [] and res["rics"] == []


def test_listen_on_a_radio_with_channel_and_speeds(box):
    rec = {r["device"]: r for r in box.get("/api/pagers").json()["receivers"]}
    assert rec["nesdr"]["ok"] and set(rec) == set(box.manager.config.devices)
    r = box.post("/api/pagers/start", json={"device": "nesdr"})
    assert r.status_code == 200, r.text
    st = box.manager.station("pager@nesdr")
    assert st.freq == 439_987_500 and st.extra["modes"] == ["POCSAG512", "POCSAG1200", "POCSAG2400"]
    running = box.get("/api/pagers").json()["running"]
    assert [(x["station"], x["quick"]) for x in running] == [("pager@nesdr", True)]
    # another channel and speeds replace it; multimon-ng gets exactly those modes
    r = box.post(
        "/api/pagers/start",
        json={"device": "nesdr", "freq": "439.9125M", "modes": ["FLEX", "POCSAG1200"]},
    )
    assert r.status_code == 200, r.text
    st = box.manager.station("pager@nesdr")
    assert st.freq == 439_912_500 and st.extra["modes"] == ["POCSAG1200", "FLEX"]
    m = box.manager
    real = dataclasses.replace(m.settings, demo=False)
    argv = " ".join(build(st, m.resolved["nesdr"].device, m.config.devices["nesdr"], real))
    assert "multimon-ng -t raw -a POCSAG1200 -a FLEX -" in argv and "439912500" in argv


@pytest.mark.parametrize(
    ("body", "code", "why"),
    [
        ({"device": "nope"}, 404, "unknown device"),
        ({"device": "nesdr", "freq": "7.1M"}, 409, "between 25 MHz and 1 GHz"),
        ({"device": "nesdr", "freq": "lots"}, 409, "bad frequency"),
        ({"device": "nesdr", "modes": ["POCSAG9600"]}, 409, "unknown mode"),
        ({"device": "nesdr", "modes": "POCSAG1200"}, 409, "must be a list"),
        # A fresh setup leaves the expansion off. The native UHF band still works.
        ({"device": "bladerf", "freq": "169.65M"}, 409, "outside this radio's range"),
        ({"device": "bladerf", "freq": "439.9875M"}, 200, ""),
    ],
)
def test_listen_refuses_what_cannot_run(box, body, code, why):
    r = box.post("/api/pagers/start", json=body)
    assert r.status_code == code, r.text
    if why:
        assert why in r.json()["detail"]


def test_listen_with_explicit_bladerf_expansion(box):
    m = box.manager
    spec = m.config.devices["bladerf"]
    m.config = dataclasses.replace(
        m.config,
        devices={
            **m.config.devices,
            "bladerf": dataclasses.replace(spec, options={"xb200": "auto"}),
        },
    )
    m.refresh()
    r = box.post("/api/pagers/start", json={"device": "bladerf", "freq": "169.65M"})
    assert r.status_code == 200, r.text


def test_self_test_reads_back_every_speed(box):
    r = box.post("/api/pagers/demo")
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["ok"] and {p["baud"] for p in res["pages"]} == {512, 1200, 2400}
    assert box.post("/api/pagers/demo").json()["time"] == res["time"]  # cached


def _recording(path: Path):
    """A 512 baud page on 439.9875 MHz, made by sdrdsp itself (no radio)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-m", "sdrdsp", "gadget", "pocsag", "send", "--ric", "1234567"]
    argv += ["--text", "HB9 box test", "--baud", "512", "--freq", "439.9875M"]
    argv += ["--callsign", "N0CALL", "--out", str(path)]
    subprocess.run(argv, cwd=ROOT, check=True, capture_output=True)


def test_decode_a_recording_from_the_data_folder(box, tmp_path):
    data = tmp_path / "data"
    _recording(data / "recordings" / "pg")
    (tmp_path / "outside.sigmf-meta").write_text("{}")
    files = box.get("/api/pagers/files").json()["files"]
    assert [f["path"] for f in files] == ["recordings/pg.sigmf-meta"]
    r = box.post(
        "/api/pagers/decode",
        json={"path": "recordings/pg.sigmf-meta", "freq": "439.9875M", "baud": "auto"},
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert [(p["ric"], p["text"], p["protocol"]) for p in res["pages"]] == [
        (1234567, "HB9 box test", "POCSAG512")
    ]
    assert res["input"] == "recordings/pg.sigmf-meta"
    assert box.get("/api/pagers").json()["last_decode"]["pages"] == res["pages"]
    for body in (
        {"path": "../outside.sigmf-meta"},
        {"path": "/etc/passwd"},
        {"path": "recordings/pg.sigmf-meta", "baud": "9600"},
        {"path": "recordings/pg.sigmf-meta", "freq": "441M"},  # outside the recording
    ):
        assert box.post("/api/pagers/decode", json=body).status_code == 422, body
    assert box.post("/api/pagers/cancel").json() == {"cancelled": False}


def test_decode_flex_and_5_tone_recordings(box, tmp_path):
    """The panel's other decoders: a FLEX frame and a 5-tone call, made by sdrdsp."""
    rec = tmp_path / "data" / "recordings"
    rec.mkdir(parents=True)
    run = [sys.executable, "-m", "sdrdsp", "gadget"]
    subprocess.run(
        [*run, "flex", "send", "--capcode", "1234567", "--text", "FLEX box test",
         "--freq", "439.9875M", "--out", str(rec / "fx")],
        cwd=ROOT, check=True, capture_output=True,
    )  # fmt: skip
    subprocess.run(
        [*run, "selcall", "send", "12245", "--standard", "CCIR", "--freq", "439.9875M",
         "--out", str(rec / "sc")],
        cwd=ROOT, check=True, capture_output=True,
    )  # fmt: skip
    fx = box.post(
        "/api/pagers/decode",
        json={"path": "recordings/fx.sigmf-meta", "decoders": "pocsag,flex,selcall"},
    )
    assert fx.status_code == 200, fx.text
    assert [(p["ric"], p["protocol"], p["text"]) for p in fx.json()["pages"]] == [
        (1234567, "FLEX1600", "FLEX box test")
    ]
    sc = box.post("/api/pagers/decode", json={"path": "recordings/sc.sigmf-meta",
                                              "decoders": ["selcall"]})  # fmt: skip
    assert sc.status_code == 200, sc.text
    (call,) = sc.json()["pages"]
    assert (call["ric"], call["protocol"], call["kind"]) == ("12245", "CCIR", "5-tone (12E45)")
    bad = box.post("/api/pagers/decode", json={"path": "recordings/sc.sigmf-meta",
                                               "decoders": "pocsag,nope"})  # fmt: skip
    assert bad.status_code == 422 and "decoders" in bad.text


def test_five_tone_and_flex_next_go_to_multimon(box):
    r = box.post(
        "/api/pagers/start",
        json={"device": "nesdr", "freq": "160.3M", "modes": ["ZVEI1", "FLEX_NEXT", "POCSAG1200"]},
    )
    assert r.status_code == 200, r.text
    st = box.manager.station("pager@nesdr")
    assert st.extra["modes"] == ["POCSAG1200", "FLEX_NEXT", "ZVEI1"]
    m = box.manager
    real = dataclasses.replace(m.settings, demo=False)
    argv = " ".join(build(st, m.resolved["nesdr"].device, m.config.devices["nesdr"], real))
    assert "multimon-ng -t raw -a POCSAG1200 -a FLEX_NEXT -a ZVEI1 -" in argv


def test_modes_follow_the_installed_multimon(box, monkeypatch):
    have = {"POCSAG512", "POCSAG1200", "POCSAG2400", "FLEX", "ZVEI1", "SCOPE"}
    monkeypatch.setattr(pagers, "multimon_modes", lambda: have)
    box.ext._probed = False
    res = box.get("/api/pagers").json()
    assert res["modes"] == ["POCSAG512", "POCSAG1200", "POCSAG2400", "FLEX", "ZVEI1"]
    assert res["modes_checked"] is True
    r = box.post("/api/pagers/start", json={"device": "nesdr", "modes": ["FLEX_NEXT"]})
    assert r.status_code == 409 and "has no FLEX_NEXT" in r.json()["detail"]
    assert (
        box.post("/api/pagers/start", json={"device": "nesdr", "modes": ["ZVEI1"]}).status_code
        == 200
    )


def test_multimon_modes_reads_the_help_banner():
    banner = "multimon-ng 1.6.2\n  (C) 1996/1997 by Tom Sailer\nAvailable demodulators: POCSAG512 FLEX FLEX_NEXT ZVEI1\n"

    def run(argv, **kw):
        assert argv == ["multimon-ng", "-h"] and kw["timeout"] == pagers.PROBE_TIMEOUT_S
        return subprocess.CompletedProcess(argv, 1, stdout="usage: ...", stderr=banner)

    assert MULTIMON_MODES(run) == {"POCSAG512", "FLEX", "FLEX_NEXT", "ZVEI1"}

    def missing(argv, **kw):
        raise FileNotFoundError(argv[0])

    def hangs(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    assert MULTIMON_MODES(missing) is None
    assert MULTIMON_MODES(hangs) is None
    quiet = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, stdout="", stderr="")  # noqa: E731
    assert MULTIMON_MODES(quiet) is None
    assert pagers.parse_modes(["ZVEI1"], {"ZVEI1"}) == ["ZVEI1"]
    with pytest.raises(ValueError, match="offers none of these"):
        pagers.parse_modes(["CCIR"], set())


def test_summary_and_parsers():
    s = pagers.summary([])
    assert s == {"rics": [], "ric_count": 0, "protocols": {}}
    assert pagers.parse_freq("439.9875M") == 439_987_500
    assert pagers.parse_modes(None) == ["POCSAG512", "POCSAG1200", "POCSAG2400"]
    assert pagers.region_notes(None) == []
