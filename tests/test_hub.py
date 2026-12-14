"""Data hub: sources parse the platforms' JSON, sinks stay off unless enabled and asked."""

import json
import socket
import socketserver
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

import pytest

from sdrdsp.hub import cli as hubcli
from sdrdsp.hub import config, records, sinks, sources
from sdrdsp.inventions import aprs, wspr

PAYLOADS = {
    "/json/goes/primary/xrays-1-day.json": [
        {
            "time_tag": "2026-12-14T00:00:00Z",
            "satellite": 18,
            "flux": 2.5e-5,
            "energy": "0.1-0.8nm",
        },
        {"time_tag": "2026-12-14T00:00:00Z", "satellite": 18, "flux": 1e-7, "energy": "0.05-0.4nm"},
    ],
    "/products/noaa-planetary-k-index.json": [
        ["time_tag", "Kp", "a_running", "station_count"],
        ["2026-12-13 21:00:00.000", "4.33", "32", "8"],
    ],
    "/api/states/all": {
        "time": 1765674000,
        "states": [
            [
                "4b1234",
                "SWR123  ",
                "Switzerland",
                1765673990,
                1765673995,
                7.1,
                46.6,
                10668.0,
                False,
                230.5,
                270.0,
                0.0,
                None,
                10900.0,
                "1000",
                False,
                0,
            ],
            [
                "4b9999",
                None,
                "X",
                None,
                1765673995,
                None,
                None,
                None,
                True,
                0,
                0,
                0,
                None,
                None,
                None,
                False,
                0,
            ],
        ],
    },
    "/api/transmitters/": [
        {
            "norad_cat_id": 25544,
            "downlink_low": 145800000,
            "description": "FM voice",
            "mode": "FM",
            "alive": True,
            "status": "active",
        }
    ],
    "/sondes": {
        "S1234567": {
            "datetime": "2026-12-14T00:10:00.000Z",
            "lat": 46.8,
            "lon": 6.9,
            "alt": 25000,
            "temp": -55.2,
            "humidity": 3.1,
            "frequency": 403.5,
            "type": "RS41",
        }
    },
    "/api/get": {
        "result": "ok",
        "entries": [
            {"name": "N0CALL-9", "lat": "46.5", "lng": "7.0", "time": "1765674000", "comment": "hi"}
        ],
    },
}


class Handler(BaseHTTPRequestHandler):
    seen: ClassVar[list] = []

    def do_GET(self):
        path = urllib.parse.urlparse(self.path)
        Handler.seen.append(self.path)
        if path.path == "/":  # wspr.live
            body = "\n".join(
                json.dumps(r)
                for r in [
                    {
                        "time": "2026-12-14 01:02:00",
                        "band": 14,
                        "rx_sign": "N0CALL",
                        "rx_loc": "JN18",
                        "tx_sign": "K1ABC",
                        "tx_loc": "FN42",
                        "distance": 5600,
                        "frequency": 14097104,
                        "power": 37,
                        "snr": -12,
                    }
                ]
            )
        elif path.path == "/post/":
            body = "OK"
        elif path.path in PAYLOADS:
            body = json.dumps(PAYLOADS[path.path])
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def http():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _fetch(name, base, **p):
    src = sources.SOURCES[name]
    return src.parse(sources.get(src.url(base=base, **p)))


def test_every_source_parses_its_platform(http):
    x = _fetch("swpc-xray", http)
    assert len(x) == 1 and x[0]["flare_class"] == "M2.5"
    assert _fetch("swpc-kp", http)[0]["kp"] == 4.33
    w = _fetch("wspr", http, call="n0call", hours=6)
    assert w[0]["id"] == "K1ABC" and w[0]["freq_hz"] == pytest.approx(14097104)
    o = _fetch("opensky", http, box="45,5,48,9")
    assert len(o) == 1 and o[0]["callsign"] == "SWR123" and o[0]["alt_m"] == 10668.0
    assert _fetch("satnogs", http, norad=25544)[0]["freq_hz"] == 145800000
    sh = _fetch("sondehub", http, near="46.5:7.0", km=200)
    assert sh[0]["temp_c"] == -55.2 and sh[0]["freq_hz"] == pytest.approx(403.5e6)
    a = _fetch("aprs-fi", http, calls="N0CALL-9", key="secret")
    assert a[0]["lat"] == 46.5
    assert any("subtractHours" in urllib.parse.unquote_plus(u) for u in Handler.seen)


def test_source_input_checks():
    with pytest.raises(ValueError):
        sources.SOURCES["wspr"].url(call="x'; DROP TABLE")
    with pytest.raises(RuntimeError):
        sources.SOURCES["aprs-fi"].parse(json.dumps({"result": "fail", "description": "bad key"}))
    assert sources.flare_class(None) is None and sources.flare_class(2e-9) == "A0"
    assert sources.flare_class(3e-4) == "X3.0"
    assert sources.SOURCES["sondehub"].parse("[]") == []
    assert sources._ts(None) is None and sources._ts("12") == 12.0 and sources._num("x") is None


def test_fetch_uses_the_network_helper(monkeypatch):
    monkeypatch.setattr(
        sources, "get", lambda url, timeout=20.0: json.dumps(PAYLOADS["/api/transmitters/"])
    )
    assert sources.fetch("satnogs", norad=1)[0]["mode"] == "FM"


def test_records_exports():
    recs = [
        {
            "source": "t",
            "kind": "position",
            "id": "=cmd",
            "lat": 46.5,
            "lon": 7.0,
            "alt_m": 100.0,
            "temp_c": float("nan"),
        },
        {"source": "t", "kind": "space-weather", "id": "Kp", "kp": 3.0, "note": None},
    ]
    lines = records.to_jsonl(recs).splitlines()
    assert "temp_c" not in lines[0] and "note" not in lines[1]
    gj = json.loads(records.to_geojson(recs))
    assert len(gj["features"]) == 1 and gj["features"][0]["geometry"]["coordinates"] == [
        7.0,
        46.5,
        100.0,
    ]
    csv = records.to_csv(recs)
    assert csv.splitlines()[0].startswith("source,kind,time,id,lat,lon,alt_m")
    assert "'=cmd" in csv and ",-" not in csv.replace(",-1", "")


def _cfg(tmp, enabled=True, call="N0CALL", loc="JN18du"):
    p = tmp / "sharing.toml"
    p.write_text(
        f'[station]\ncallsign = "{call}"\nlocator = "{loc}"\nshare_precision = 4\n'
        f"[enabled]\nwsprnet = {str(enabled).lower()}\naprs_is = {str(enabled).lower()}\nother = true\n"
        '[aprs_is]\nserver = "127.0.0.1:1"\n[aprs_fi]\napi_key = "k"\n'
    )
    return config.load(p)


def test_config_defaults_and_checks(tmp, monkeypatch):
    monkeypatch.setenv("SDRBOX_SHARING", str(tmp / "none.toml"))
    c = config.load()
    assert c.enabled == {"wsprnet": False, "aprs_is": False}
    assert not c.can_share("wsprnet")[0]
    c = _cfg(tmp)
    assert c.shared_locator() == "JN18" and c.aprsfi_key == "k" and "other" not in c.enabled
    assert c.can_share("wsprnet") == (True, "")
    assert "callsign" in _cfg(tmp, call="nope!").can_share("aprs_is")[1]
    assert "locator" in _cfg(tmp, loc="").can_share("wsprnet")[1]


def test_passcode_is_the_public_algorithm():
    assert sinks.aprs_passcode("N0CALL") == sinks.aprs_passcode("n0call-9") == 13023


def _spots():
    lines, _ = wspr.simulate(3, hours=1)
    return [wspr.parse_all_wspr(ln, "N0CALL", "JN18du") for ln in lines[:3]]


def test_wsprnet_dry_run_then_send(tmp):
    off = _cfg(tmp, enabled=False)
    res = sinks.share("wsprnet", _spots(), off, send=True)
    assert res["dry_run"] and res["sent"] == 0 and "off" in res["why"]
    on = _cfg(tmp)
    res = sinks.share("wsprnet", _spots(), on, send=False)
    assert res["dry_run"] and "rgrid=JN18&" in res["preview"][0]  # locator cut to 4 characters
    got = []
    res = sinks.share("wsprnet", _spots(), on, send=True, http_get=got.append)
    assert not res["dry_run"] and res["sent"] == 3 == len(got)
    with pytest.raises(ValueError):
        sinks.share("nowhere", [], on)


def test_aprs_igate_rules_and_send(tmp):
    lines, _ = aprs.simulate()
    lines += [
        "N0GATE>APRS,NOGATE:!4630.00N/00700.00E-",
        "N0TP>APRS,TCPIP*:!4630.00N/00700.00E-",
        "N0TH>APRS:}third party",
    ]
    cfg = _cfg(tmp)
    gated = sinks.igate_lines(lines, cfg)
    assert all(",qAR,N0CALL:" in g for g in gated)
    assert not any(g.startswith(("N0GATE", "N0TP", "N0TH")) for g in gated)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    received = []

    def accept():
        conn, _ = srv.accept()
        with conn:
            data = b""
            while chunk := conn.recv(4096):
                data += chunk
            received.append(data.decode())

    th = threading.Thread(target=accept)
    th.start()
    cfg.aprs_server = f"127.0.0.1:{srv.getsockname()[1]}"
    res = sinks.share("aprs_is", lines, cfg, send=True)
    th.join(5)
    srv.close()
    assert res["sent"] == len(gated)
    assert received[0].startswith("user N0CALL pass 13023 vers sdrbox")


def test_aprs_is_listen_only(tmp):
    class H(socketserver.StreamRequestHandler):
        def handle(self):
            login = self.rfile.readline().decode()
            H.login = login
            self.wfile.write(b"# aprsc 2.1\r\n")
            for line in aprs.simulate()[0][:3]:
                self.wfile.write(line.encode() + b"\r\n")

    srv = socketserver.TCPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    lines = sources.aprs_is_lines(f"127.0.0.1:{srv.server_address[1]}", "46.5:7.0", km=30, count=2)
    srv.server_close()
    assert len(lines) == 2 and " pass -1 " in H.login and "filter r/46.50/7.00/30" in H.login


class A:
    def __init__(
        self, action, name="", input=None, set=None, fmt="jsonl", out=None, config=None, send=False
    ):
        self.action, self.name, self.input, self.set = action, name, input, set
        self.format, self.out, self.config, self.send = fmt, out, config, send


def test_cli(tmp, capsys, monkeypatch, http):
    cfgp = tmp / "sharing.toml"
    _cfg(tmp, enabled=False)
    assert hubcli.cmd_hub(A("sources", config=str(cfgp))) == 0
    assert "sondehub" in capsys.readouterr().out
    real = sources.SOURCES["satnogs"].url
    monkeypatch.setattr(sources.SOURCES["satnogs"], "url", lambda **p: real(base=http, **p))
    out = tmp / "s.csv"
    assert (
        hubcli.cmd_hub(
            A("fetch", "satnogs", set=["norad=25544"], fmt="csv", out=str(out), config=str(cfgp))
        )
        == 0
    )
    assert "FM voice" in out.read_text()
    assert hubcli.cmd_hub(A("fetch", "nope", config=str(cfgp))) == 2
    monkeypatch.setattr(sources, "aprs_is_lines", lambda *a, **k: aprs.simulate()[0])
    capsys.readouterr()
    assert (
        hubcli.cmd_hub(
            A("fetch", "aprs-is", set=["near=46.5:7.0"], fmt="geojson", config=str(cfgp))
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["features"]
    empty = tmp / "empty.toml"
    empty.write_text("")
    assert hubcli.cmd_hub(A("fetch", "aprs-fi", set=["calls=N0CALL"], config=str(empty))) == 2
    log = tmp / "dw.log"
    log.write_text("\n".join(aprs.simulate()[0]))
    assert hubcli.cmd_hub(A("export", "aprs", str(log), config=str(cfgp))) == 0
    assert '"kind": "weather"' in capsys.readouterr().out
    wl = tmp / "ALL_WSPR.TXT"
    wl.write_text("\n".join(wspr.simulate(1, hours=1)[0]))
    assert hubcli.cmd_hub(A("export", "wspr", str(wl), config=str(cfgp))) == 0
    assert hubcli.cmd_hub(A("export", "ism", str(wl), config=str(cfgp))) == 2
    assert hubcli.cmd_hub(A("export", "wspr", config=str(cfgp))) == 2
    capsys.readouterr()
    assert hubcli.cmd_hub(A("share", "wsprnet", str(wl), config=str(cfgp), send=True)) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    assert hubcli.cmd_hub(A("share", "pskreporter", str(wl), config=str(cfgp))) == 2
    with pytest.raises(SystemExit):
        hubcli._opts(["bad"])


def test_cli_network_error_is_a_clean_exit(monkeypatch, capsys):
    from sdrdsp.__main__ import main

    def boom(*a, **k):
        raise OSError("no route")

    monkeypatch.setattr(sources, "fetch", boom)
    with pytest.raises(SystemExit) as exc:
        main(["hub", "fetch", "swpc-kp", "--config", "/nonexistent.toml"])
    assert exc.value.code == 1 and "network error" in capsys.readouterr().err
