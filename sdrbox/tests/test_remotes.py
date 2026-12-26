import io
import urllib.error
from pathlib import Path

import pytest
from sdrbox.cli import main
from sdrbox.inventory import Device, SimulatedBackend, from_remote
from sdrbox.manager import Manager

from sdrbox import commands, health, remotes, sdrdsp_jobs
from sdrbox import config as cfg
from sdrbox import openwebrx as ow

URL = "tcp://sdrbox-pi.local:55132"
FAR_AIR = Device("airspy", "a7", extra=(("node", "pi4"), ("remote", URL)))
FAR_RTL = Device("rtlsdr", "00000001", extra=(("node", "pi4"), ("remote", URL)))


def test_parse_remotes():
    got = remotes.parse({"pi4": {"host": "sdrbox-pi.local"}, "pi3": "10.0.0.7"})
    assert got == [
        remotes.Remote("pi4", "sdrbox-pi.local"),
        remotes.Remote("pi3", "10.0.0.7"),
    ]
    assert got[0].url == URL
    assert got[0].dashboard_url == "https://sdrbox-pi.local:8080"
    assert remotes.parse(None) == [] and remotes.parse({}) == []
    assert remotes.parse({"x": {"host": "h", "port": 1234, "dashboard": 80}})[0].port == 1234


def test_dashboard_ca_requires_a_native_absolute_path(tmp_path):
    ca = str((tmp_path / "dashboard-ca.pem").resolve())
    got = remotes.parse({"pi": {"host": "h", "dashboard_ca": ca}})
    assert got[0].dashboard_ca == ca


@pytest.mark.parametrize(
    ("raw", "msg"),
    [
        (["pi"], "expected a mapping"),
        ({"pi": {}}, "needs a host"),
        ({"pi": {"host": "a b"}}, "not a host"),
        ({"pi": {"host": "-oProxy"}}, "not a host"),
        ({"pi": {"host": "h", "port": 0}}, "port must be"),
        ({"pi": {"host": "h", "port": True}}, "port must be"),
        ({"pi": {"host": "h", "user": "x"}}, "unknown key"),
        ({"pi": {"host": "h", "dashboard_tls": "yes"}}, "true or false"),
        ({"pi": {"host": "h", "dashboard_ca": "relative.pem"}}, "absolute path"),
        ({"pi": {"host": "h", "key_file": "relative.key"}}, "absolute path"),
        ({"pi": {"host": "h", "radios": "no"}}, "true or false"),
        ({"pi": {"host": "h", "dashboard_pin": "AB" * 32}}, "64 hexadecimal"),
        ({"pi": {"host": "h", "dashboard_pin": "ab" * 32, "dashboard_tls": False}}, "alone"),
    ],
)
def test_parse_rejects(raw, msg):
    with pytest.raises(ValueError, match=msg):
        remotes.parse(raw)


def test_config_validates_remotes():
    with pytest.raises(cfg.ConfigError, match="needs a host"):
        cfg.parse({"devices": {}, "stations": {}, "remotes": {"pi": {}}})
    conf = cfg.parse({"remotes": {"pi4": {"host": "sdrbox-pi.local"}}})
    assert remotes.of(conf)[0].name == "pi4"


def test_from_remote_maps_soapyremote_result():
    dev = from_remote(
        {
            "driver": "remote",
            "remote:driver": "airspy",
            "remote": URL,
            "serial": "a7",
            "label": "AirSpy",
        },
        "pi4",
    )
    assert dev.driver == "airspy" and dev.serial == "a7" and dev.label == "AirSpy"
    assert dev.get("node") == "pi4" and dev.remote == URL
    assert dev.key == "airspy:a7@pi4"
    assert from_remote({"driver": "remote", "remote:driver": "audio", "remote": URL}, "pi4") is None
    assert from_remote({"driver": "remote", "serial": "x"}, "pi4") is None


def test_soapy_args_local_and_remote():
    assert Device("airspy", "a7").soapy_args() == "driver=airspy,serial=a7"
    assert FAR_AIR.soapy_args() == (f"driver=remote,remote={URL},remote:driver=airspy,serial=a7")
    assert Device("airspy", "a7").key == "airspy:a7"


def test_same_serial_on_two_machines_is_two_devices():
    conf = cfg.parse(
        {
            "devices": {
                "here": {"match": {"driver": "rtlsdr", "node": "local"}},
                "there": {"match": {"driver": "rtlsdr", "node": "pi4"}},
            }
        }
    )
    local = Device("rtlsdr", "00000001", extra=(("node", "local"),))
    res = cfg.resolve(conf, [local, FAR_RTL])
    assert res["there"].device is FAR_RTL
    assert local.key != FAR_RTL.key


def station(**kw):
    conf = cfg.parse(
        {"devices": {"d": {"match": {"driver": "x"}}}, "stations": {"s": {"device": "d", **kw}}}
    )
    return conf.stations["s"], conf.devices["d"]


S = commands.Settings(scripts_dir=Path("/opt/box/scripts"), data_dir=Path("/srv/sdr"))


@pytest.mark.usefixtures("as_linux")
@pytest.mark.parametrize(
    "kw",
    [
        {"run": "decoder", "decoder": "readsb", "freq": "1090M"},
        {"run": "recorder", "freq": "100M"},
    ],
)
def test_usb_tools_refuse_remote_radios(kw):
    st, spec = station(**kw)
    with pytest.raises(commands.CommandError, match="edge node"):
        commands.build(st, FAR_RTL, spec, S)


def test_direwolf_on_a_remote_radio_demodulates_with_sdrdsp():
    st, spec = station(run="decoder", decoder="direwolf", freq="144.8M")
    script = commands.build(st, FAR_RTL, spec, S)[2]
    assert "rtl_fm" not in script
    assert f"rtlsdr:serial={FAR_RTL.serial},remote={URL}" in script


def test_rtl_433_uses_soapyremote_for_remote_rtl():
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M")
    argv = commands.build(st, FAR_RTL, spec, S)
    assert argv[:3] == ["rtl_433", "-d", FAR_RTL.soapy_args()]


def test_sdrdsp_device_spec_carries_remote():
    st, spec = station(run="sdrdsp", command="rx", mode="nbfm", freq="145.5M")
    assert sdrdsp_jobs.device_spec(st, FAR_AIR, spec, S) == f"airspy:serial=a7,remote={URL}"
    assert sdrdsp_jobs.device_spec(st, Device("airspy", "a7"), spec, S) == "airspy:serial=a7"


def test_openwebrx_entry_for_remote_radio():
    conf = cfg.parse(
        {
            "devices": {"far": {"match": {"driver": "rtlsdr", "node": "pi4"}}},
            "stations": {"s": {"device": "far", "run": "openwebrx", "profiles": ["2m"]}},
        }
    )
    entry, _ = ow.render_device(conf.stations["s"], conf.devices["far"], FAR_RTL, ow.BridgeConfig())
    assert entry["type"] == "soapy_remote"
    assert entry["remote"] == URL and entry["remote_driver"] == "rtlsdr"
    assert entry["device"] == "serial=00000001"


def test_health_check_per_node():
    rs = remotes.parse({"up": "10.0.0.1", "down": "10.0.0.2"})
    results = remotes.check(rs, probe=lambda host, port: None if host == "10.0.0.1" else "refused")
    assert [(r.device, r.status) for r in results] == [("node:up", "PASS"), ("node:down", "FAIL")]


def test_a_node_that_does_not_lend_its_radios(tmp_path, monkeypatch):
    rs = remotes.parse({"a": "10.0.0.1", "b": {"host": "10.0.0.2", "radios": False}})
    assert [r.name for r in remotes.lending(rs)] == ["a"]
    assert [r.device for r in remotes.check(rs, probe=lambda h, p: None)] == ["node:a"]
    path = tmp_path / "s.yaml"
    path.write_text("remotes:\n  b: {host: 10.0.0.2, radios: false}\n")
    monkeypatch.setattr(remotes, "dashboard_state", lambda r: "dashboard up (HTTP 200)")
    out = io.StringIO()
    assert main(["--config", str(path), "nodes"], out) == 0
    assert "radios not shared; dashboard up" in out.getvalue()


def test_make_extension_adds_check(monkeypatch):
    conf = cfg.parse({"remotes": {"pi": "10.0.0.9"}})
    m = Manager(conf, SimulatedBackend([]))
    monkeypatch.setattr(remotes, "tcp_open", lambda h, p, timeout=3.0: "timed out")
    remotes.make_extension(None, conf, m)
    assert len(m.health_checks) == 1
    # The check binds the probe at definition time; call through remotes.check directly.
    assert remotes.check(remotes.of(conf), probe=lambda h, p: "timed out")[0].status == "FAIL"
    assert any(r.device == "node:pi" for r in health.check(m))


def test_tcp_open_reports_refusal():
    import socket

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen()
    assert remotes.tcp_open("127.0.0.1", port) is None
    srv.close()
    assert remotes.tcp_open("127.0.0.1", port, timeout=0.5) is not None


def test_dashboard_state():
    r = remotes.Remote("pi", "h")
    seen = []

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    assert (
        remotes.dashboard_state(r, opener=lambda url, timeout: seen.append(url) or Resp())
        == "dashboard up (HTTP 200)"
    )
    assert seen == ["https://h:8080/api/auth"]
    plain = remotes.Remote("pi", "h", dashboard_tls=False)
    seen.clear()
    assert remotes.dashboard_state(
        plain, opener=lambda url, timeout: seen.append(url) or Resp()
    ).startswith("dashboard up")
    assert seen == ["http://h:8080/api/auth"]

    def unauthorized(url, timeout):
        raise urllib.error.HTTPError(url, 401, "no", None, None)

    assert remotes.dashboard_state(r, opener=unauthorized) == "dashboard up (HTTP 401)"

    def down(url, timeout):
        raise urllib.error.URLError("refused")

    assert remotes.dashboard_state(r, opener=down) == "no dashboard (refused)"


def test_cmd_nodes(tmp_path, monkeypatch):
    path = tmp_path / "s.yaml"
    path.write_text("remotes:\n  pi4: {host: 10.0.0.4}\n")
    monkeypatch.setattr(remotes, "tcp_open", lambda h, p, timeout=3.0: None)
    monkeypatch.setattr(remotes, "dashboard_state", lambda r: "dashboard up (HTTP 200)")
    out = io.StringIO()
    assert main(["--config", str(path), "nodes"], out) == 0
    assert "pi4" in out.getvalue() and "SoapyRemote up" in out.getvalue()
    monkeypatch.setattr(remotes, "tcp_open", lambda h, p, timeout=3.0: "refused")
    out = io.StringIO()
    assert main(["--config", str(path), "nodes"], out) == 1
    assert "sdr-soapyremote" in out.getvalue()


def test_cmd_nodes_without_remotes(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text("devices: {}\n")
    out = io.StringIO()
    assert main(["--config", str(path), "nodes"], out) == 0
    assert "No remotes" in out.getvalue()


def test_devices_lists_node_column(tmp_path):
    sim = tmp_path / "sim.yaml"
    sim.write_text(
        f"- {{driver: airspy, serial: a7, node: pi4, remote: '{URL}'}}\n- {{driver: rtlsdr, serial: '1'}}\n"
    )
    out = io.StringIO()
    assert main(["--simulate", str(sim), "devices"], out) == 0
    lines = out.getvalue().splitlines()
    assert lines[0].split() == ["DRIVER", "SERIAL", "NODE", "LABEL"]
    assert lines[1].split()[:3] == ["airspy", "a7", "pi4"]
    assert lines[2].split()[:3] == ["rtlsdr", "1", "local"]


def test_soapy_backend_adds_node_radios(monkeypatch, tmp_path):
    import sys
    import types

    from sdrbox.inventory import SoapyBackend

    calls = []

    def enumerate_(args=None):
        calls.append(args)
        if args["driver"] == "rtlsdr":
            return [{"driver": "rtlsdr", "serial": "1"}, {"driver": "remote", "remote": URL}]
        if args["driver"] != "remote":
            return []
        if args["remote"] == URL:
            return [{"driver": "remote", "remote:driver": "airspy", "remote": URL, "serial": "a7"}]
        raise RuntimeError("node down")

    fake = types.SimpleNamespace(Device=types.SimpleNamespace(enumerate=enumerate_))
    monkeypatch.setitem(sys.modules, "SoapySDR", fake)
    nodes = remotes.parse({"pi4": {"host": "sdrbox-pi.local"}, "gone": "10.9.9.9"})
    backend = SoapyBackend(nodes)
    backend.usb_root = tmp_path  # not the radios plugged into this computer
    found = backend.enumerate()
    assert [d.key for d in found] == ["rtlsdr:1", "airspy:a7@pi4"]
    assert [q for q in calls if q["driver"] == "remote"] == [
        {"driver": "remote", "remote": node.url, "remote:timeout": "2000000"} for node in nodes
    ]
