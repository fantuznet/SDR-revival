"""Which stations receive on a HackRF with its amplifier on, and what the TX guard does (#431)."""

import io
import json
import subprocess
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.cli import build_parser
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import gain, gainstore, rxamp, txguard

FAR = 1_296_000_000  # nothing here listens near it


@pytest.mark.parametrize(
    ("gain", "on"),
    [
        ("AMP=14,LNA=16,VGA=20", True), ("LNA=16, amp=14", True), ({"AMP": 14, "LNA": 8}, True),
        ({"amp": 14}, True), (52, True), ("60", True),
        ("AMP=0,LNA=40", False), ("LNA=40,VGA=62", False), ({"LNA": 40}, False), (51, False),
        (None, False), ("auto", False), ("", False), ("AMP=x", False), ({"AMP": None}, False),
    ],
)  # fmt: skip
def test_what_switches_the_amplifier_on(gain, on):
    assert rxamp.has_amp(gain) is on


def station(run="decoder", gain=None, **extra):
    return cfg.Station("s", "hackrf", run, freq=1_090_000_000, gain=gain, extra=extra)


def test_the_amplifier_of_a_station():
    on = rxamp.switched_on
    assert on(station(amp=True), {}) and not on(station(), {})
    assert on(station(gain_stages={"AMP": 14}), {})
    assert not on(station(gain_stages={"AMP": 0}, amp=True), {})
    # Overall dB reaches the driver in sdrdsp only; elsewhere the number is the LNA's.
    assert on(station("sdrdsp", gain=60, command="rx"), {})
    assert not on(station("sdrdsp", gain=30, command="rx"), {})
    assert not on(station("decoder", gain=60), {})
    assert not on(station("free", amp=True), {})
    # What the launcher set counts before what the file says.
    tuned = {"applied": {"s": {"setting": {"stages": {"AMP": 14, "LNA": 24, "VGA": 20}}}}}
    assert on(station(), tuned)
    off = {"applied": {"s": {"setting": {"stages": {"AMP": 0, "LNA": 24, "VGA": 20}}}}}
    assert not on(station(amp=True), off)
    # An edge-iq station of the same name uses the default gain, whatever ran before it.
    assert not on(station("sdrdsp", command="edge-iq"), tuned)


def test_the_amplifier_in_openwebrx():
    on, owrx = rxamp.switched_on, station("openwebrx")
    device = "sdrbox-hackrf"
    assert not on(owrx, {}) and on(station("openwebrx", gain=60), {})
    ours = {"openwebrx": {device: {"ours": {"70cm": ["AMP=14,LNA=8", "AMP=0,LNA=8"]}}}}
    assert not on(owrx, ours)  # the last one counts
    ours["openwebrx"][device]["ours"]["2m"] = ["AMP=14,LNA=8"]
    assert on(owrx, ours)
    assert on(owrx, {"openwebrx": {device: {"hand": {"70cm": 60.0}}}})
    band = type("Band", (), {"extra": {"rf_gain": "AMP=14"}})
    assert on(owrx, {}, [band])


RAW = {
    "devices": {
        "hackrf": {"match": {"driver": "hackrf"}},
        "blade": {"match": {"driver": "bladerf"}},
        "rtl": {"match": {"driver": "rtlsdr", "serial": "00000001"}},
    },
    "stations": {
        "planes": {
            "device": "hackrf",
            "run": "decoder",
            "decoder": "readsb",
            "freq": "1090M",
            "amp": True,
        },
        "listen": {
            "device": "hackrf",
            "run": "openwebrx",
            "profiles": ["70cm"],
            "autostart": False,
        },
        "ships": {
            "device": "rtl",
            "run": "decoder",
            "decoder": "ais-catcher",
            "freq": "162M",
            "amp": True,
        },
    },
}


@pytest.fixture
def box(tmp_path):
    m = Manager(cfg.parse(RAW), SimulatedBackend(DEMO_DEVICES), Settings(demo=True),
                Supervisor(LeaseManager(), backoff=(0.01,)))  # fmt: skip
    m.gain_store = gainstore.Store(tmp_path / "tuning.json")
    yield m
    m.shutdown()


def test_a_transmission_far_away_pauses_a_hackrf_with_its_amplifier_on(box):
    guard = txguard.TxGuard(box, txguard.GuardConfig(guard=5_000_000))
    box.start_station("planes")
    box.start_station("ships")
    out = guard.begin(145_500_000, device="blade", seconds=30)
    assert out["paused"] == {"planes": rxamp.WHY}  # an RTL-SDR has no such amplifier
    assert box.supervisor.get("planes").state == "stopped"
    assert guard.end()["resumed"] == ["planes"]
    assert wait_for(lambda: box.supervisor.get("planes").state in txguard.RUNNING)


def test_a_gain_set_by_hand_in_openwebrx_counts_too(box):
    guard = txguard.TxGuard(box, txguard.GuardConfig(guard=5_000_000))
    box.start_station("listen")
    assert guard.begin(FAR, device="blade", seconds=30)["paused"] == {}
    guard.end()
    with box.gain_store.edit() as data:
        data["openwebrx"] = {"sdrbox-hackrf": {"ours": {}, "hand": {"70cm": "AMP=14,LNA=8"}}}
    assert guard.begin(FAR, device="blade", seconds=30)["paused"] == {"listen": rxamp.WHY}


def test_a_station_near_the_frequency_keeps_its_own_reason(box):
    risk = txguard.at_risk(box, txguard.GuardConfig(), 1_090_000_000)
    assert risk["planes"].startswith("listens ")


def test_a_box_without_the_gain_page_reads_the_file_alone(box):
    del box.gain_store
    assert rxamp.listening(box, box.config.stations.values()) == {"planes": rxamp.WHY}


# -- does it still work? (#428) --------------------------------------------------------

RADIO = "hackrf:0000000000000000457863c82f3a2b4f"
BROKEN = {
    "event": "ampcheck",
    "verdict": "broken",
    "change_db": -27.1,
    "text": "The receive amplifier is broken: ...",
    "signals": [{"freq": 98_500_000, "off_dbfs": -40.0, "change_db": -27.1}] * 12,
}


@pytest.fixture
def panel(box, tmp_path, monkeypatch):
    """The gain page of a box with real-looking radios; what sdrdsp answers is in .answer."""
    box.settings = Settings(data_dir=tmp_path / "data", sdrdsp_python=sys.executable)
    ext = gain.Gain(box, box.gain_store, {"hackrf_rx_amp": True}, tmp_path / "launch")
    ext.attach(box)
    ext.ran, ext.answer, ext.during = [], BROKEN, lambda: None

    def popen(label):
        def run(argv, **_):
            ext.ran.append((label, argv[3:]))
            ext.during()
            return subprocess.CompletedProcess(argv, 0, json.dumps(ext.answer), "")

        return run

    monkeypatch.setattr(ext, "_popen", popen)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app, headers={"X-Sdrbox": "1"}) as client:
        client.ext = ext
        yield client


def test_the_check_keeps_its_verdict_with_the_radio(panel):
    got = panel.post("/api/gain/amp", json={"device": "hackrf"}).json()
    assert got["verdict"] == "broken" and got["signals"] == 12
    label, argv = panel.ext.ran[0]
    assert label == "amplifier check" and argv[:2] == ["ampcheck", RADIO.replace(":", ":serial=")]
    shown = next(r for r in panel.get("/api/gain").json()["radios"] if r["name"] == "hackrf")
    assert shown["amp"]["text"] == BROKEN["text"]
    # The tuner is allowed to try the amplifier, but not a broken one.
    assert not any("AMP 14" in label for label in shown["ladder"])
    panel.ext.answer = {**BROKEN, "verdict": "unclear", "change_db": None, "signals": []}
    assert panel.post("/api/gain/amp", json={"device": "hackrf"}).json()["verdict"] == "unclear"
    assert rxamp.known(panel.ext.store.read(), RADIO)["verdict"] == "broken"  # still known
    panel.ext.answer = {**BROKEN, "verdict": "works", "change_db": 11.0}
    panel.post("/api/gain/amp", json={"device": "hackrf"})  # repaired
    shown = next(r for r in panel.get("/api/gain").json()["radios"] if r["name"] == "hackrf")
    assert any("AMP 14" in label for label in shown["ladder"])


def test_a_station_pauses_for_the_check_and_comes_back(panel, box):
    box.start_station("planes")
    assert wait_for(lambda: box.supervisor.get("planes").state == "running")
    refused = panel.post("/api/gain/amp", json={"device": "hackrf"})
    assert refused.status_code == 409 and "planes" in refused.json()["detail"]
    panel.ext.during = lambda: seen.append(box.supervisor.get("planes").state)
    seen = []
    got = panel.post("/api/gain/amp", json={"device": "hackrf", "pause": True}).json()
    assert seen == ["stopped"] and got["restarted"] == ["planes"]
    assert wait_for(lambda: box.supervisor.get("planes").state in txguard.RUNNING)


def test_no_transmission_while_the_amplifier_is_tried(panel, box):
    guard = txguard.TxGuard(box, txguard.GuardConfig())
    refused = []

    def transmit():
        with pytest.raises(txguard.GuardBusy, match="hackrf receives with its amplifier on"):
            guard.begin(145_500_000, device="blade", seconds=30)
        refused.append(True)

    panel.ext.during = transmit
    assert panel.post("/api/gain/amp", json={"device": "hackrf"}).status_code == 200
    guard.begin(145_500_000, device="blade", seconds=30)  # afterwards it may
    busy = panel.post("/api/gain/amp", json={"device": "hackrf"})
    assert busy.status_code == 409 and "transmits" in busy.json()["detail"]
    guard.end()
    # The tuner tries the amplifier as well when the policy allows it.
    result = {
        "event": "autotune",
        "best": {"setting": {"stages": {"AMP": 0, "LNA": 32, "VGA": 20}}},
    }
    with box.gain_store.edit() as data:
        data["radios"] = {}  # forget the broken one
    panel.ext.answer = result
    tuned = panel.post("/api/gain/tune", json={"device": "hackrf", "freq": "144.8M"})
    assert tuned.status_code == 200 and len(refused) == 2


def test_only_a_hackrf_has_it(panel):
    got = panel.post("/api/gain/amp", json={"device": "rtl"})
    assert got.status_code == 422 and "only a HackRF" in got.json()["detail"]
    assert panel.post("/api/gain/amp", json={"device": "hackrf", "freq": "x"}).status_code == 422


@pytest.fixture
def command(tmp_path, monkeypatch):
    stations = tmp_path / "stations.yaml"
    stations.write_text(json.dumps(RAW))
    answer = dict(BROKEN)

    def run_tune(argv, folder, timeout, *, event):
        assert event == "ampcheck" and argv[3] == "ampcheck"
        if "error" in answer:
            raise gain.GainError(answer["error"])
        return answer

    monkeypatch.setattr(gain, "run_tune", run_tune)

    def call(*words):
        store = ["--store", str(tmp_path / "tuning.json")]
        args = build_parser().parse_args(
            ["--config", str(stations), "--simulate", "demo", "gain", *store, *words]
        )
        out = io.StringIO()
        return args.func(args, out), out.getvalue()

    call.answer = answer
    return call


def test_the_command_says_it_and_show_repeats_it(command):
    assert command("amp", "hackrf") == (0, BROKEN["text"] + "\n")
    code, text = command("show")
    assert code == 0 and f"{RADIO}: {BROKEN['text']}" in text
    assert command("amp", "rtl") == (2, "error: only a HackRF has this amplifier\n")
    command.answer["error"] = "cannot open the radio: held"
    assert command("amp", "hackrf", "392M") == (1, "error: cannot open the radio: held\n")
