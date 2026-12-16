"""The dashboard's TX page: arm, confirm, guard, stop, limits and the audit log.

The band check is the real one (`sdrdsp tx-test --check` from this checkout);
the transmitter is the --simulate stand-in or a fake process.
"""

import json
import subprocess
import sys
import threading

import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import oscompat, txconsole, txguard

pytestmark = pytest.mark.checkout  # runs sdrdsp from the repository

numpy = pytest.importorskip("numpy")  # sdrdsp's --check needs it

RAW = {
    "devices": {
        "nesdr": {"match": {"driver": "rtlsdr", "serial": "00000002"}},
        "blade": {"match": {"driver": "bladerf"}, "options": {"xb200": "auto"}},
        "hackrf": {"match": {"driver": "hackrf"}},
    },
    "stations": {
        "aprs": {"device": "nesdr", "run": "decoder", "decoder": "direwolf", "freq": "144.8M",
                 "rate": "24k"},
        "uhf": {"device": "blade", "run": "openwebrx", "profiles": ["70cm"]},
        "explore": {"device": "hackrf", "run": "free"},
    },
    "tx_guard": {"guard": "5M", "max_seconds": 600},
    "licence": {"country": "CH", "callsign": "HB9GUS"},
}  # fmt: skip

GOOD = {"device": "hackrf", "mode": "cw", "freq": "432.5M", "gain": 5, "dummy_load": True}


def make(tmp_path, raw=RAW, console=None, **kw):
    conf = cfg.parse(raw)
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path / "data"),
        Supervisor(LeaseManager(), backoff=(0.01,)),
    )
    guard = txguard.TxGuard(m, txguard.parse_section(raw.get("tx_guard"), conf.stations))
    if console is None:
        console = {"audit_log": str(tmp_path / "audit.jsonl")}
    c = txconsole.parse_section(console)
    opts = {"allow_tx": True, "token_set": True, "switch": tmp_path / "tx-enabled", **kw}
    guard.console = txconsole.TxConsole(m, guard, c, **opts)
    return m, guard, guard.console


def audit(tmp_path):
    lines = (tmp_path / "audit.jsonl").read_text().splitlines()
    return [json.loads(x) for x in lines]


@pytest.fixture
def sdrdsp_env(monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)


def test_parse_section():
    c = txconsole.parse_section(None)
    assert c.max_seconds == 120 and c.allow_amp is False and c.max_gain["hackrf"] == 10
    c = txconsole.parse_section({"max_gain": {"bladerf": 0}, "modes": ["cw"], "allow_amp": True})
    assert c.max_gain == {"hackrf": 10.0, "bladerf": 0.0} and c.modes == ("cw",) and c.allow_amp
    for bad, msg in (
        ([], "mapping"),
        ({"x": 1}, "unknown keys"),
        ({"max_gain": {"rtlsdr": 1}}, "cannot transmit"),
        ({"max_gain": {"hackrf": 60}}, "0..47"),
        ({"max_seconds": 0}, "1..900"),
        ({"max_seconds": "x"}, "tx_console"),
        ({"arm_seconds": 1}, "5..600"),
        ({"modes": ["ssb"]}, "unknown modes"),
    ):
        with pytest.raises(cfg.ConfigError, match=msg):
            txconsole.parse_section(bad)


def test_gain_ranges_match_sdrdsp():
    sys.path.insert(0, str(txconsole.Path(__file__).resolve().parents[2]))
    from sdrdsp.devices import DEVICES

    for k, (lo, hi) in txconsole.TX_GAIN.items():
        assert DEVICES[k].tx_gain_range == (lo, hi)
        assert DEVICES[k].tx_default_gain == txconsole.TX_DEFAULT_GAIN[k]


def test_off_until_flag_token_and_callsign(tmp_path):
    raw = {k: v for k, v in RAW.items() if k != "licence"}
    _, _, c = make(tmp_path, raw, allow_tx=False, token_set=False)
    why = c.reasons()
    assert len(why) == 3
    assert any("--allow-tx" in w for w in why) and any("token" in w for w in why)
    assert any("callsign" in w for w in why)
    with pytest.raises(txconsole.ConsoleError) as exc:
        c.arm(GOOD, "1.2.3.4")
    assert exc.value.status == 403
    assert audit(tmp_path)[-1]["event"] == "refused"
    _, _, c = make(tmp_path)
    assert c.reasons() == [] and c.callsign() == "HB9GUS"


def test_devices_are_only_the_transmitters(tmp_path):
    _, _, c = make(tmp_path)
    devs = {d["name"]: d for d in c.devices()}
    assert set(devs) == {"blade", "hackrf"}
    assert devs["hackrf"]["gain_max"] == 10 and devs["hackrf"]["amp"] is False
    assert devs["blade"]["gain_min"] == -35 and devs["blade"]["gain_max"] == -10


@pytest.mark.parametrize(
    "change,status,msg",
    [
        ({"dummy_load": False}, 422, "dummy load"),
        ({"device": "nesdr"}, 422, "not a HackRF or bladeRF"),
        ({"mode": "ssb"}, 422, "mode must be"),
        ({"gain": 11}, 422, "0..10 dB"),
        ({"amp": True}, 422, "amplifier is off"),
        ({"freq": "abc"}, 422, "not a frequency"),
        ({"text": "<script>"}, 422, "beacon text"),
        ({"freq": "98.5M"}, 422, "not inside one allowed band"),
        ({"freq": "430.05M"}, 422, "not inside one allowed band"),  # LO 100 kHz below: 429.95
        ({"mode": "playback"}, 422, "pick one of your recordings"),
    ],
)
def test_arm_refuses(tmp_path, sdrdsp_env, change, status, msg):
    _, _, c = make(tmp_path)
    with pytest.raises(txconsole.ConsoleError, match=msg) as exc:
        c.arm({**GOOD, **change}, "1.2.3.4")
    assert exc.value.status == status
    assert c.armed == {}
    last = audit(tmp_path)[-1]
    assert last["event"] == "refused" and last["client"] == "1.2.3.4"


def test_arm_confirm_transmit_stop(tmp_path, sdrdsp_env):
    m, guard, c = make(tmp_path)
    m.start_station("uhf")  # 70 cm: within the guard of 432.5 MHz
    m.start_station("aprs")  # 2 m: far away, keeps running
    armed = c.arm({**GOOD, "text": "test"}, "10.0.0.5")
    assert armed["confirm"] == "HB9GUS"
    assert armed["plan"]["band"] == "70 cm" and armed["plan"]["lo"] == 432_400_000
    assert set(armed["will_pause"]) == {"uhf"}
    state = c.state()
    assert state["armed"]["arm_id"] == armed["arm_id"] and state["on_air"] is None

    with pytest.raises(txconsole.ConsoleError, match="callsign exactly"):
        c.fire({"arm_id": armed["arm_id"], "confirm": "HB9XXX"}, "10.0.0.5")
    with pytest.raises(txconsole.ConsoleError, match="not armed"):
        c.fire({"arm_id": "nope", "confirm": "HB9GUS"}, "10.0.0.5")
    on = c.fire({"arm_id": armed["arm_id"], "confirm": "hb9gus"}, "10.0.0.5")
    assert on["on_air"] and set(on["paused"]) == {"uhf"}
    assert guard.session is not None and guard.session.device == "hackrf"
    assert m.supervisor.get("aprs").state in txguard.RUNNING
    assert c.summary() == {"enabled": True, "on_air": True, "freq": "432.5 MHz"}
    # One at a time; the arm was used up.
    with pytest.raises(txconsole.ConsoleError, match="not armed"):
        c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "10.0.0.5")
    assert wait_for(lambda: "nothing is transmitted" in "".join(c.current.lines))

    c.stop("10.0.0.5")
    assert wait_for(lambda: c.current is None)
    assert guard.session is None
    assert wait_for(lambda: m.supervisor.get("uhf").state in txguard.RUNNING)
    events = [e["event"] for e in audit(tmp_path)]
    assert events == ["armed", "refused", "refused", "fire", "refused", "stop", "ended"]
    ended = audit(tmp_path)[-1]
    assert ended["stopped"] == "stopped by hand" and ended["resumed"] == ["uhf"]
    assert c.state()["last"]["stop_reason"] == "stopped by hand"


def test_max_seconds_stops_it(tmp_path, sdrdsp_env):
    _, guard, c = make(tmp_path)
    a = c.arm(GOOD, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    tx = c.current
    tx.until = 0  # as if the planned length had passed
    assert wait_for(lambda: c.current is None)
    assert tx.stop_reason == "max_seconds" and guard.session is None
    assert audit(tmp_path)[-1]["stopped"] == "max_seconds"


def test_arm_expires_and_disarm(tmp_path, sdrdsp_env):
    now = [1000.0]
    _, _, c = make(tmp_path, clock=lambda: now[0])
    a = c.arm(GOOD, "x")
    now[0] += 61
    assert c.state()["armed"] is None
    with pytest.raises(txconsole.ConsoleError, match="expired"):
        c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    a = c.arm(GOOD, "x")
    assert c.disarm("x") == {"disarmed": [a["arm_id"]]}
    assert audit(tmp_path)[-1]["event"] == "disarmed"


def test_nothing_is_sent_without_an_audit_log(tmp_path, sdrdsp_env):
    blocked = tmp_path / "file"
    blocked.write_text("")
    _, _, c = make(tmp_path, console={"audit_log": str(blocked / "audit.jsonl")})
    with pytest.raises(txconsole.ConsoleError, match="audit log") as exc:
        c.arm(GOOD, "x")
    assert exc.value.status == 503 and c.armed == {}


def test_refuses_while_the_command_line_holds_the_guard(tmp_path, sdrdsp_env):
    _, guard, c = make(tmp_path)
    a = c.arm(GOOD, "x")
    guard.begin(432_000_000, "hackrf", 30)
    with pytest.raises(txconsole.ConsoleError, match="holds the TX guard"):
        c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    assert c.state()["external"]["freq"] == 432_000_000
    guard.end()


class FakeProc:
    def __init__(self, argv, **kw):
        self.argv, self.kw = argv, kw
        self.code = None
        self.signals = []
        self.pid = None  # no process group: send_signal is used
        self.stdout = iter(["transmitting; Ctrl-C stops\n"])

    def poll(self):
        return self.code

    def send_signal(self, sig):
        self.signals.append(sig)
        self.code = -sig


def test_real_radio_command_line_and_lease(tmp_path, sdrdsp_env):
    procs = []

    def popen(argv, **kw):
        procs.append(FakeProc(argv, **kw))
        return procs[-1]

    m, guard, c = make(tmp_path, simulate=False, popen=popen)
    a = c.arm({**GOOD, "device": "blade", "gain": -12, "mode": "aprs", "packets": 2}, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    argv = procs[0].argv
    assert argv[0] == "env" and argv[1].startswith("PYTHONPATH=")  # the checkout, like jobs
    argv = argv[2:]
    assert argv[1:4] == ["-m", "sdrdsp", "tx-test"]
    assert argv[4].startswith("bladerf:serial=") and argv[5:7] == ["432500000", "aprs"]
    for flag in ("--dummy-load", "--no-guard"):
        assert flag in argv
    assert argv[argv.index("--callsign") + 1] == "HB9GUS"
    assert argv[argv.index("--gain") + 1] == "-12"
    assert argv[argv.index("--packets") + 1] == "2"
    assert argv[argv.index("--setting") + 1] == "xb200=auto"
    assert float(argv[argv.index("--max-seconds") + 1]) == 120
    assert "--allow-amp" not in argv and all(procs[0].kw[k] == v for k, v in oscompat.GROUP.items())
    key = m.resolved["blade"].device.key
    assert m.leases.holder(key) == txconsole.OWNER
    # A station cannot take the radio while it transmits.
    with pytest.raises(Exception, match="TX console"):
        m.supervisor.start("uhf", key, [sys.executable, "-c", "pass"])
    c.stop("x")
    assert wait_for(lambda: c.current is None)
    assert m.leases.holder(key) is None and guard.session is None
    assert audit(tmp_path)[-1]["exit_code"] == -2


def test_amp_only_when_allowed(tmp_path, sdrdsp_env):
    procs = []
    _, _, c = make(
        tmp_path,
        console={"audit_log": str(tmp_path / "audit.jsonl"), "allow_amp": True},
        simulate=False,
        popen=lambda argv, **kw: procs.append(FakeProc(argv, **kw)) or procs[-1],
    )
    a = c.arm({**GOOD, "amp": True}, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    assert "--allow-amp" in procs[0].argv
    c.stop("x")
    assert wait_for(lambda: c.current is None)


def test_playback_of_own_recording(tmp_path, sdrdsp_env):
    sys.path.insert(0, str(txconsole.Path(__file__).resolve().parents[2]))
    from sdrdsp import sigmf_io

    rec = tmp_path / "data" / "recordings"
    iq = numpy.zeros(20_000, numpy.complex64)
    sigmf_io.write_samples(rec / "ok", iq, 2_000_000, 433e6, "ci16_le")
    sigmf_io.write_samples(rec / "slow", iq, 250_000, 433e6, "ci16_le")
    _, _, c = make(tmp_path)
    recs = {r["name"]: r for r in c.state()["recordings"]}
    assert set(recs) == {"ok", "slow"}
    body = {**GOOD, "mode": "playback", "freq": "433M", "recording": recs["ok"]["id"]}
    a = c.arm(body, "x")
    assert a["plan"]["occupied_bw"] == 2e6 and a["request"]["recording"] == "ok"
    with pytest.raises(txconsole.ConsoleError, match="sends 2-20 MS/s"):
        c.arm({**body, "recording": recs["slow"]["id"]}, "x")
    with pytest.raises(txconsole.ConsoleError, match="not inside one allowed band"):
        c.arm({**body, "freq": "439.5M"}, "x")  # 2 MHz wide: 440.5 MHz is outside 70 cm


def test_api_needs_login_and_header(tmp_path, sdrdsp_env):
    m, guard, _ = make(tmp_path)
    app = create_app(m, autostart=False, extensions=[guard], token="secret-token-1")
    with TestClient(app) as client:
        assert client.get("/tx").status_code == 200  # the page shows the login form
        assert client.get("/api/tx/console").status_code == 401
        auth = {"Authorization": "Bearer secret-token-1"}
        assert client.post("/api/tx/arm", json=GOOD, headers=auth).status_code == 403  # no X-Sdrbox
        h = {**auth, "X-Sdrbox": "1"}
        st = client.get("/api/tx/console", headers=h).json()
        assert st["enabled"] and st["simulated"] and st["callsign"] == "HB9GUS"
        assert [b["name"] for b in st["bands"]] == ["2 m", "70 cm", "23 cm"]
        r = client.post("/api/tx/arm", json={**GOOD, "gain": 99}, headers=h)
        assert r.status_code == 422 and "dB" in r.json()["detail"]
        a = client.post("/api/tx/arm", json=GOOD, headers=h).json()
        r = client.post(
            "/api/tx/fire", json={"arm_id": a["arm_id"], "confirm": "HB9GUS"}, headers=h
        )
        assert r.status_code == 200 and r.json()["on_air"]
        assert client.get("/api/status", headers=h).json()["tx_guard"]["console"]["on_air"]
        assert client.post("/api/tx/stop", headers=h).status_code == 200
        assert wait_for(lambda: guard.console.current is None)
        assert client.post("/api/tx/disarm", headers=h).json() == {"disarmed": []}
        events = [e["event"] for e in client.get("/api/tx/audit", headers=h).json()]
        assert events[:4] == ["ended", "stop", "fire", "armed"]


def test_shutdown_stops_a_transmission(tmp_path, sdrdsp_env):
    _, guard, c = make(tmp_path)
    a = c.arm(GOOD, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    proc = c.current.proc
    guard.stop()
    assert proc.poll() is not None
    assert wait_for(lambda: c.current is None)


def test_serve_flag_and_token_warning(tmp_path):
    from sdrbox import cli

    stations = tmp_path / "s.yaml"
    stations.write_text(json.dumps(RAW))
    args = cli.build_parser().parse_args(
        ["--config", str(stations), "--simulate", "demo", "serve", "--allow-tx"]
    )
    assert args.allow_tx is True
    ext = txguard.make_extension(args, cfg.load(stations), make(tmp_path)[0])
    assert ext.console.allow_tx and not ext.console.token_set


def test_simulated_stand_in_handles_ctrl_c():
    # The same way the console stops it: its own process group, Ctrl-C there
    # (Ctrl-Break on Windows).
    p = subprocess.Popen(
        [sys.executable, "-c", txconsole.SIMULATED, "30"],
        stdout=subprocess.PIPE,
        text=True,
        **oscompat.GROUP,
    )
    assert p.stdout.readline().startswith("simulated radio")
    threading.Timer(0.2, lambda: oscompat.signal_group(p.pid, oscompat.SIGINT)).start()
    assert p.wait(5) == 0
    assert p.stdout.read().strip() == "stopped"


def test_simulated_audit_log_stays_in_the_data_directory(tmp_path, sdrdsp_env):
    _, _, c = make(tmp_path, console={})
    assert c.audit_path == tmp_path / "data" / "tx-audit.jsonl"
    with pytest.raises(txconsole.ConsoleError):
        c.arm({**GOOD, "freq": "98.5M"}, "x")
    assert c.audit_tail()[0]["freq"] == 98_500_000  # refusals log Hz too
    _, _, real = make(tmp_path, console={}, simulate=False)
    assert real.audit_path == txconsole.DEFAULT_AUDIT


def test_switch_file_turns_it_on_without_a_restart(tmp_path, sdrdsp_env):
    _, _, c = make(tmp_path, allow_tx=False)
    assert c.switched_on() is None and "sdrbox tx on" in c.reasons()[0]
    (tmp_path / "tx-enabled").write_text("on\n")
    assert "tx-enabled" in c.switched_on() and c.reasons() == []
    assert c.state()["switched_on_by"].endswith("(sudo sdrbox tx on)")


def test_plain_numbers_are_mhz():
    assert txconsole.parse_freq("432.5") == 432_500_000
    assert txconsole.parse_freq("144.8M") == 144_800_000
    assert txconsole.parse_freq(" 1296 ") == 1_296_000_000
    assert txconsole.parse_freq("50k") == 50_000  # a suffix is taken as typed
    assert txconsole.parse_freq("432500000") == 432_500_000


def test_will_pause_names_the_radios_own_station(tmp_path, sdrdsp_env):
    m, _, c = make(tmp_path)
    m.start_station("explore")  # free station on the HackRF
    a = c.arm({**GOOD, "freq": "1296"}, "x")  # 23 cm: nothing near it listens
    assert a["will_pause"] == {"explore": "holds the transmitting radio"}


def test_only_tx_options_reach_sdrdsp(tmp_path, sdrdsp_env):
    raw = {**RAW, "devices": {**RAW["devices"],
           "blade": {"match": {"driver": "bladerf"}, "options": {"xb200": "auto", "biastee": "true"}}}}  # fmt: skip
    procs = []
    _, _, c = make(
        tmp_path, raw, simulate=False,
        popen=lambda argv, **kw: procs.append(FakeProc(argv, **kw)) or procs[-1],
    )  # fmt: skip
    a = c.arm({**GOOD, "device": "blade", "gain": -20}, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    settings = [procs[0].argv[i + 1] for i, w in enumerate(procs[0].argv) if w == "--setting"]
    assert settings == ["xb200=auto"]
    c.stop("x")
    assert wait_for(lambda: c.current is None)


def test_bands_failure_is_shown_and_not_retried_every_poll(tmp_path):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        raise FileNotFoundError("python3")

    _, _, c = make(tmp_path, run=run)
    st = c.state()
    assert st["bands"] == [] and "cannot run sdrdsp" in st["bands_error"]
    c.state()
    assert len(calls) == 1


def test_sdrbox_tx_command(tmp_path):
    from io import StringIO

    from sdrbox import cli

    stations = tmp_path / "s.yaml"
    stations.write_text(json.dumps(RAW))
    switch, token = tmp_path / "sw" / "tx-enabled", tmp_path / "token"

    def run(*a):
        out = StringIO()
        argv = ["--config", str(stations), "tx", *a, "--switch", str(switch),
                "--token-file", str(token)]  # fmt: skip
        return cli.main(argv, out), out.getvalue()

    code, text = run()
    assert code == 0 and "NO  switch" in text and "NO  token" in text and "HB9GUS" in text
    token.write_text("t\n")
    code, text = run("on")
    assert switch.is_file() and "can transmit" in text
    code, text = run("off")
    assert not switch.exists() and "is off" in text
