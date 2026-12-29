"""Clock reference status (clockref.py) and GPSDO information (gpsdo.py).

All evidence here is simulated: tool output recorded from the vendors' sources
(hackrf_clock.c, bladeRF-cli printset*.c, airspy_si5351c) and a fake gpsd on a
loopback socket. No physical GPSDO or radio is involved.
"""

from __future__ import annotations

import io
import json
import socket
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor

from sdrbox import clockproof, clockref, doctor, extensions, gpsdo
from sdrbox import config as cfg
from sdrbox import firmware as fw
from sdrbox import firmware_bladerf as bladerf

HACKRF = "0000000000000000457863c82f3a2b4f"
AIRSPY = "a74068c82f531693"
BLADE = "b7f3b2c9a1d0e8f6"

# ---------------------------------------------------------------- fake gpsd

VERSION = b'{"class":"VERSION","release":"3.25","rev":"3.25","proto_major":3,"proto_minor":15}\n'
DEVICES = (
    b'{"class":"DEVICES","devices":[{"class":"DEVICE","path":"/dev/ttyACM0",'
    b'"driver":"u-blox","subtype":"SW ROM CORE 3.01","activated":"2026-12-19T00:00:00Z"}]}\n'
)
WATCHED = b'{"class":"WATCH","enable":true,"json":true,"pps":true}\n'
TPV = (
    b'{"class":"TPV","device":"/dev/ttyACM0","mode":3,"status":7,'
    b'"time":"2026-12-19T00:52:01.000Z","lat":45.1,"lon":7.6}\n'
)
SKY = (
    b'{"class":"SKY","device":"/dev/ttyACM0","satellites":['
    b'{"PRN":1,"used":true},{"PRN":3,"used":true},{"PRN":7,"used":false}]}\n'
)
PPS = (
    b'{"class":"PPS","device":"/dev/pps0","real_sec":1766105521,"real_nsec":0,'
    b'"clock_sec":1766105521,"clock_nsec":120000}\n'
)


class FakeGpsd:
    """One connection on 127.0.0.1: reads the WATCH line, then runs `script`."""

    def __init__(self, script):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.watch = b""
        self.client_closed = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(script,), daemon=True)
        self.thread.start()

    def _run(self, script):
        conn, _ = self.sock.accept()
        conn.settimeout(5)
        try:
            while not self.watch.endswith(b"\n"):
                chunk = conn.recv(256)
                if not chunk:
                    break
                self.watch += chunk
            try:
                script(conn)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.client_closed.set()  # the client hung up while we were sending
                return
            # The client must close its end, whatever made it stop reading.
            conn.settimeout(5)
            while True:
                try:
                    if not conn.recv(65536):
                        self.client_closed.set()
                        break
                except (ConnectionResetError, ConnectionAbortedError):
                    self.client_closed.set()
                    break
        except OSError:
            pass
        finally:
            conn.close()
            self.sock.close()

    @property
    def target(self):
        return gpsdo.GpsdTarget("127.0.0.1", self.port)


def send(*parts, pause=0.0):
    def script(conn):
        for part in parts:
            conn.sendall(part)
            if pause:
                time.sleep(pause)

    return script


def test_gpsd_success_reads_fix_satellites_and_pps():
    srv = FakeGpsd(send(VERSION, DEVICES, WATCHED, TPV, SKY, PPS))
    t0 = time.monotonic()
    out = gpsdo.read_gpsd(srv.target, budget=3.0)
    assert time.monotonic() - t0 < 2.0  # everything seen: no wait for the budget
    assert srv.watch == gpsdo.WATCH
    assert out["reachable"] and out["error"] == "" and out["version"] == "3.25"
    assert out["mode"] == 3 and out["fix"] == "3D fix" and out["status"] == "time only (surveyed)"
    assert (out["satellites_used"], out["satellites_seen"]) == (2, 3)
    assert out["pps"] and out["pps_offset_ns"] == 120_000 and out["pps_device"] == "/dev/pps0"
    assert out["devices"] == [
        {"path": "/dev/ttyACM0", "driver": "u-blox", "subtype": "SW ROM CORE 3.01"}
    ]
    assert "lat" not in json.dumps(out) and "45.1" not in json.dumps(out)  # no position
    assert srv.client_closed.wait(5)
    text = gpsdo.summary(out, [], [])
    assert "3D fix (time only (surveyed)), 2 of 3 satellites used; PPS seen" in text[0]


def test_gpsd_uses_usat_nsat_and_waits_out_the_budget_without_pps():
    sky = b'{"class":"SKY","uSat":9,"nSat":14}\n'
    srv = FakeGpsd(send(VERSION, TPV.replace(b'"mode":3', b'"mode":1'), sky))
    t0 = time.monotonic()
    out = gpsdo.read_gpsd(srv.target, budget=0.6)
    assert 0.5 <= time.monotonic() - t0 < 2.0
    assert out["fix"] == "no fix" and (out["satellites_used"], out["satellites_seen"]) == (9, 14)
    assert not out["pps"] and out["truncated"] == "time"
    assert srv.client_closed.wait(5)


def test_gpsd_silent_peer_times_out_and_closes():
    srv = FakeGpsd(lambda conn: time.sleep(1.5))
    t0 = time.monotonic()
    out = gpsdo.read_gpsd(srv.target, budget=0.4)
    assert time.monotonic() - t0 < 1.2
    assert out["reachable"] and "sent nothing" in out["error"] and out["truncated"] == "time"
    assert srv.client_closed.wait(5)


def test_gpsd_garbage_is_ignored_not_trusted():
    srv = FakeGpsd(send(b'SSH-2.0-OpenSSH\n\xff\xfe\x00junk\n[1,2]\n{"class":1}\n'))
    out = gpsdo.read_gpsd(srv.target, budget=0.5)
    assert out["ignored"] == 4 and out["mode"] is None
    assert "not like gpsd" in out["error"]
    assert srv.client_closed.wait(5)


def test_gpsd_oversized_lines_are_dropped_and_later_lines_read():
    huge = b'{"class":"SKY","pad":"' + b"x" * 5000 + b'"}\n'
    endless = b"y" * 3000  # longer than max_line, newline only in the next chunk
    srv = FakeGpsd(send(VERSION, huge, endless, endless, b"\n", TPV, SKY, PPS, pause=0.02))
    out = gpsdo.read_gpsd(srv.target, budget=2.0, max_line=2048)
    assert out["oversized"] == 2
    assert out["version"] == "3.25" and out["fix"] == "3D fix" and out["pps"]
    assert srv.client_closed.wait(5)


def test_gpsd_byte_budget_stops_a_flood():
    flood = (b'{"class":"TOFF","pad":"' + b"z" * 900 + b'"}\n') * 50
    srv = FakeGpsd(send(VERSION, flood))
    out = gpsdo.read_gpsd(srv.target, budget=2.0, max_bytes=8192)
    assert out["truncated"] == "bytes" and out["lines"] <= 10
    assert srv.client_closed.wait(5)


def test_gpsd_line_budget():
    srv = FakeGpsd(send(VERSION + WATCHED * 30))
    out = gpsdo.read_gpsd(srv.target, budget=2.0, max_lines=5)
    assert out["truncated"] == "lines" and out["lines"] == 5
    assert srv.client_closed.wait(5)


def test_gpsd_refused_connection():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens there now
    out = gpsdo.read_gpsd(gpsdo.GpsdTarget("127.0.0.1", port))
    assert not out["reachable"]
    # Windows retries a refused SYN for about 2 s, past the 1 s connect budget.
    words = (
        ("connection refused", "no answer") if sys.platform == "win32" else ("connection refused",)
    )
    assert any(w in out["error"] for w in words), out["error"]


class FakeSocket:
    def __init__(self, recv):
        self._recv = recv
        self.closed = False
        self.timeouts = []

    def settimeout(self, t):
        self.timeouts.append(t)

    def sendall(self, data):
        pass

    def recv(self, n):
        return self._recv(n)

    def close(self):
        self.closed = True


@pytest.mark.parametrize(
    "recv",
    [
        lambda n: (_ for _ in ()).throw(ConnectionResetError(104, "reset")),
        lambda n: (_ for _ in ()).throw(TimeoutError()),
        lambda n: b"",
        lambda n: VERSION + TPV + SKY + PPS,
    ],
    ids=["reset", "timeout", "eof", "complete"],
)
def test_gpsd_socket_closed_on_every_exit(recv):
    fake = FakeSocket(recv)
    out = gpsdo.read_gpsd(gpsdo.GpsdTarget(), connect=lambda addr, timeout: fake, budget=0.5)
    assert fake.closed
    assert all(0 < t <= 0.5 for t in fake.timeouts)
    assert out["reachable"]


def test_gpsd_connect_timeout_and_other_errors():
    def slow(addr, timeout):
        assert timeout <= gpsdo.CONNECT_TIMEOUT
        raise TimeoutError

    out = gpsdo.read_gpsd(gpsdo.GpsdTarget("10.0.0.9"), connect=slow)
    assert "no answer" in out["error"] and not out["reachable"]

    def unreachable(addr, timeout):
        raise OSError(101, "Network is unreachable")

    out = gpsdo.read_gpsd(gpsdo.GpsdTarget("10.0.0.9"), connect=unreachable)
    assert "Network is unreachable" in out["error"]
    off = gpsdo.read_gpsd(
        gpsdo.GpsdTarget(enabled=False), connect=lambda *a, **k: pytest.fail("connected")
    )
    assert off["error"].startswith("off")


def test_gpsd_error_message_from_gpsd():
    fake = FakeSocket(lambda n: VERSION + b'{"class":"ERROR","message":"Unrecognized request"}\n')
    out = gpsdo.read_gpsd(gpsdo.GpsdTarget(), connect=lambda a, timeout: fake, budget=0.2)
    assert out["error"] == "gpsd: Unrecognized request" and fake.closed


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        (None, ("localhost", 2947, True)),
        (False, ("localhost", 2947, False)),
        ("off", ("localhost", 2947, False)),
        ("gps.lan", ("gps.lan", 2947, True)),
        ("192.168.1.5:2948", ("192.168.1.5", 2948, True)),
        ("[::1]:2947", ("::1", 2947, True)),
        ({"host": "127.0.0.1", "port": 3000}, ("127.0.0.1", 3000, True)),
        ({"enabled": False}, ("localhost", 2947, False)),
    ],
)
def test_gpsd_setting(raw, want):
    t = gpsdo.parse(raw)
    assert (t.host, t.port, t.enabled) == want


@pytest.mark.parametrize(
    "raw",
    ["host:99999", "a b", {"port": True}, {"hots": "x"}, {"enabled": "yes"}, 5, "x:y"],
)
def test_gpsd_setting_errors(raw):
    with pytest.raises(ValueError, match="gpsd"):
        gpsdo.parse(raw)


def test_stations_file_checks_the_gpsd_section(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text("devices: {}\nstations: {}\ngpsd: {host: 'bad host'}\n")
    with pytest.raises(cfg.ConfigError, match="gpsd"):
        cfg.load(path)
    path.write_text("devices: {}\nstations: {}\ngpsd: localhost:2947\n")
    assert cfg.load(path).sections["gpsd"] == "localhost:2947"


# ---------------------------------------------------------------- PPS and USB


def test_kernel_pps(tmp_path):
    now = 1_766_105_521.5
    for name, src, stamp in (
        ("pps0", "pps@12.-1", "1766105521.000000123#4711"),
        ("pps1", "ktimer", "1766105521.0#9"),
        ("pps2", "/dev/ttyS0", "0.000000000#0"),
        ("pps3", "old", "1766100000.5#3"),
    ):
        d = tmp_path / name
        d.mkdir()
        (d / "name").write_text(src + "\n")
        (d / "assert").write_text(stamp + "\n")
    got = {p["device"]: p for p in gpsdo.kernel_pps(tmp_path, now=lambda: now)}
    assert got["pps0"]["alive"] and got["pps0"]["pulses"] == 4711
    assert got["pps0"]["last_pulse_age_s"] == pytest.approx(0.5, abs=1e-3)
    assert got["pps1"]["test_source"]
    assert got["pps2"]["last_pulse_age_s"] is None and not got["pps2"]["alive"]
    assert not got["pps3"]["alive"]
    lines = gpsdo.summary(gpsdo.read_gpsd(gpsdo.GpsdTarget(enabled=False)), list(got.values()), [])
    assert any("pps0 (pps@12.-1): pulsing" in x for x in lines)
    assert not any("ktimer" in x for x in lines)
    assert gpsdo.kernel_pps(tmp_path / "missing") == []


def usb(root: Path, name: str, vid: str, pid: str, product: str | None = None) -> None:
    d = root / name
    d.mkdir(parents=True)
    (d / "idVendor").write_text(vid + "\n")
    (d / "idProduct").write_text(pid + "\n")
    if product is not None:
        (d / "product").write_text(product)


@pytest.mark.parametrize("pid", ["2210", "2211", "2443", "2444", "226f"])
def test_usb_clock_support_agrees_with_hid_panel(tmp_path, pid):
    usb(tmp_path, "1-1", "1dd2", pid)
    usb(tmp_path, "1-2", "1546", pid)
    usb(tmp_path, "1-3", "1dd2", "9999")
    clocks = gpsdo.usb_gnss(tmp_path)
    assert [c["lock"].startswith("read over USB HID") for c in clocks] == [True, False, False]


def test_usb_gnss_presence_only(tmp_path):
    usb(tmp_path, "1-1.2", "1dd2", "2211", "Mini GPS Reference Clock\x1b[2J")
    usb(tmp_path, "1-1.3", "1546", "01a8", "u-blox GNSS receiver")
    usb(tmp_path, "1-1.4", "1d50", "6089", "HackRF One")
    if sys.platform != "win32":  # sysfs names an interface 1-1.2:1.0; Windows forbids ':'
        usb(tmp_path, "1-1.2:1.0", "1dd2", "2211")
    got = gpsdo.usb_gnss(tmp_path)
    assert [g["path"] for g in got] == ["1-1.2", "1-1.3"]
    assert got[0]["maker"] == "Leo Bodnar Electronics"
    assert got[0]["product"] == "Mini GPS Reference Clock[2J"  # control characters dropped
    # The Mini (1dd2:2211) is read over USB HID by bodnar.py; u-blox stays presence only.
    assert got[0]["lock"].startswith("read over USB HID")
    assert got[1]["lock"].startswith("not read")
    lines = gpsdo.summary(gpsdo.read_gpsd(gpsdo.GpsdTarget(enabled=False)), [], got)
    assert "see USB HID clock status below" in lines[-2]
    assert "lock state not read" in lines[-1]


# ---------------------------------------------------------------- radio probes


def blade(revision="x40", fpga="0.15.3", firmware="2.4.0"):
    return fw.Radio(kind="bladerf", serial=BLADE, revision=revision, fpga=fpga, firmware=firmware)


@pytest.mark.parametrize("revision", ["x40", "x115"])
@pytest.mark.parametrize("tamer", ["Disabled", "10 MHz", "1 PPS"])
@pytest.mark.parametrize("smb", ["Input", "Output", "Disabled", "Unavailable"])
def test_classic_clock_sources(revision, tamer, smb):
    calls = []

    def run(argv, timeout):
        calls.append(argv)
        text = f"  VCTCXO tamer mode: {tamer}\n\n  SMB Mode:   {smb}\n"
        if smb == "Output":
            text += "  SMB Output: 10000000 + 0/1 Hz\n"
        return 0, text

    detail, state = bladerf.clock_reference(blade(revision), run)
    if smb == "Input":
        assert state == "external" and "J62" in detail and "38.4 MHz" in detail
    elif tamer == "Disabled":
        assert state == "crystal" and "onboard" in detail and "factory" not in detail
    else:
        assert state == "external" and "J71" in detail and tamer in detail
    assert smb.lower() in detail.lower()
    if state == "external":
        assert "unverified" in detail and "lock" in detail
    assert calls == [
        [
            "bladeRF-cli",
            "-d",
            f"*:serial={BLADE}",
            "-e",
            "print vctcxo_tamer",
            "-e",
            "print smb_mode",
        ]
    ]


@pytest.mark.parametrize(
    ("code", "reply"),
    [
        (0, ""),
        (0, "SMB Mode: Unknown"),
        (0, "SMB Mode: Unsupported"),
        (0, "SMB Mode: \nSMB Output: 38.4 MHz (reference clock)"),
        (0, "SMB Mode: Disabled\nSMB Mode: Input"),
        (0, "VCTCXO tamer mode: 10 MHz\nSMB Mode: Disabled"),
        (1, "SMB Mode: Output\nError reading frequency"),
        (1, "SMB Mode: Input"),
        (124, "SMB Mode: Disabled"),
    ],
)
def test_classic_clock_incomplete_or_failed_read(code, reply):
    text = "  VCTCXO tamer mode: Disabled\n" + reply
    detail, state = bladerf.clock_reference(blade(), lambda a, t: (code, text))
    assert state == "unknown" and "onboard" not in detail


def test_classic_clock_needs_serial():
    radio = blade()
    radio.serial = ""
    detail, state = bladerf.clock_reference(radio, lambda *_: pytest.fail("unscoped clock probe"))
    assert state == "unknown" and "serial" in detail


@pytest.mark.parametrize(
    ("revision", "text", "state", "words"),
    [
        ("x40", "  VCTCXO tamer mode: Unknown\n  SMB Mode: Disabled\n", "unknown", "tamer"),
        ("x115", "  SMB Mode: Output\n", "unknown", "tamer"),
        (
            "xA4",
            "  Clock reference: REFIN to ADF4002 (locked)\n  Clock input:     Onboard VCTCXO\n",
            "external",
            "reports lock",
        ),
        (
            "xA9",
            "  Clock reference: REFIN to ADF4002 (unlocked!!)\n  Clock input:     Onboard VCTCXO\n",
            "lost",
            "not locked",
        ),
        (
            "xA5",
            "  Clock reference: none\n  Clock input:     Onboard VCTCXO\n",
            "crystal",
            "onboard",
        ),
        (
            "xA5",
            "  Clock reference: none\n  Clock input:     External via CLKIN\n",
            "external",
            "CLKIN",
        ),
    ],
)
def test_bladerf_reference(revision, text, state, words):
    calls = []

    def run(argv, timeout):
        calls.append(argv)
        return 0, text

    detail, got = bladerf.clock_reference(blade(revision), run)
    assert got == state and words in detail
    cmd = calls[0]
    assert cmd[:3] == ["bladeRF-cli", "-d", f"*:serial={BLADE}"]
    if revision.startswith("xA"):
        assert cmd[3:] == ["-e", "print clock_ref", "-e", "print clock_sel"]
    printed = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-e"]
    assert printed and all(p.startswith("print ") for p in printed)  # never `set`


def test_bladerf_reference_cannot_read():
    never = lambda a, t: pytest.fail("bladeRF-cli was run")  # noqa: E731
    assert bladerf.clock_reference(blade(firmware=""), never) == ("", "")
    detail, state = bladerf.clock_reference(blade(fpga=""), never)
    assert state == "unknown" and "FPGA" in detail
    assert bladerf.clock_reference(blade(revision=""), never)[1] == "unknown"
    assert bladerf.clock_reference(blade(), lambda a, t: (127, "")) == ("", "")
    detail, state = bladerf.clock_reference(
        blade(), lambda a, t: (1, "Error: Operation not supported")
    )
    assert state == "unknown" and "Operation not supported" in detail


def test_probe_clocks_gives_each_radio_a_state():
    def run(argv, timeout):
        if argv[0] == "hackrf_clock":
            return 0, "CLKIN status: clock signal detected\n"
        if argv[0] == "airspy_si5351c":
            reg = argv[argv.index("-n") + 1]
            return 0, f"[{int(reg):3d}] -> 0x{0x0C if reg == '15' else 0x00:02x}\n"
        if argv[0] == "bladeRF-cli":
            return 0, "  VCTCXO tamer mode: Disabled\n  SMB Mode: Disabled\n"
        return 127, ""

    radios = [
        fw.Radio(kind="hackrf", serial=HACKRF),
        fw.Radio(kind="hackrf", serial="beef", mayhem=True),
        fw.Radio(kind="airspy", serial="0x" + AIRSPY, board="Airspy R0/R2", board_id=0),
        blade(),
        fw.Radio(kind="hackrf", serial="busy", users=["sdrdsp (pid 7)"]),
    ]
    fw.probe_clocks(radios, run)
    assert [r.clock_state for r in radios] == ["present", "present", "external", "crystal", ""]
    assert "PPK" in radios[1].clock and "PPK" not in radios[0].clock


# ---------------------------------------------------------------- agreement


@pytest.mark.parametrize(
    ("clock", "kind", "state", "mayhem", "agrees"),
    [
        ("external", "airspy", "external", None, True),
        ("external", "hackrf", "present", False, True),
        ("external", "hackrf", "present", True, None),
        ("external", "airspy", "present", None, False),
        ("external", "airspy", "lost", None, False),
        ("external", "bladerf", "crystal", None, False),
        ("external", "hackrf", "unknown", None, None),
        ("internal", "airspy", "external", None, False),
        ("internal", "hackrf", "present", False, False),
        ("internal", "hackrf", "present", True, None),
        ("internal", "airspy", "present", None, True),
        ("internal", "airspy", "lost", None, False),
        ("internal", "hackrf", "crystal", None, True),
        ("internal", "hackrf", "", None, None),
    ],
)
def test_agreement(clock, kind, state, mayhem, agrees):
    got, why = clockref.agreement(clock, kind, state, mayhem, "radio X")
    assert got is agrees
    # A verdict always says why; so does "cannot tell" for a PortaPack's CLKIN.
    assert bool(why) == (agrees is not None or (bool(mayhem) and state == "present"))


# ---------------------------------------------------------------- cache


def reading(state="external", checked=1000.0, serial=HACKRF, kind="hackrf", detail="d"):
    return clockref.Reading(
        kind=kind, serial=serial, state=state, detail=detail, checked=checked, live=True
    )


def test_cache_discards_legacy_tamer_only_reading(tmp_path):
    cache = clockref.Cache([tmp_path / "clock.json"])
    legacy = "VCTCXO tamer off: on its own VCTCXO (factory trim)"
    cache.save([reading("crystal", serial=BLADE, kind="bladerf", detail=legacy), reading()])
    assert cache.find("bladerf", BLADE) is None
    assert cache.find("hackrf", HACKRF)["state"] == "external"


def test_cache_round_trip_and_newest_wins(tmp_path):
    a, b = tmp_path / "a" / "c.json", tmp_path / "b" / "c.json"
    clockref.Cache([b]).save([reading("crystal", 2000.0)])
    cache = clockref.Cache([a, b])
    assert cache.save([reading("external", 1000.0)]) == a
    assert cache.find("hackrf", HACKRF)["state"] == "crystal"  # b is newer
    assert cache.find("hackrf", "457863c82f3a2b4f")["checked"] == 2000.0  # end of the serial
    assert cache.find("airspy", AIRSPY) is None
    # Not live, or no time: not kept.
    stale = clockref.Reading(kind="hackrf", serial="x", state="external", checked=5.0)
    assert clockref.Cache([tmp_path / "n.json"]).save([stale]) is None


def test_cache_ignores_bad_files_and_entries(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("x" * (clockref.MAX_CACHE_BYTES + 1))
    assert clockref.Cache([p]).load() == {}
    p.write_text("{not json")
    assert clockref.Cache([p]).load() == {}
    good = {"kind": "airspy", "serial": AIRSPY, "state": "lost", "checked": 9.0}
    p.write_text(
        json.dumps(
            {
                "radios": [
                    good,
                    {"kind": "rtlsdr", "serial": "1", "state": "external", "checked": 1},
                    {"kind": "hackrf", "serial": "1", "state": "melted", "checked": 1},
                    {"kind": "hackrf", "serial": "1", "state": "external", "checked": True},
                    "nonsense",
                ]
            }
        )
    )
    assert list(clockref.Cache([p]).load()) == [f"airspy:{AIRSPY}"]


def test_cache_falls_back_to_a_writable_file_and_caps_entries(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("")
    target = tmp_path / "ok" / "c.json"
    cache = clockref.Cache([blocked / "c.json", target])  # parent is a file: not writable
    many = [reading(serial=f"{i:04x}", checked=float(i + 1)) for i in range(80)]
    assert cache.save(many) == target
    kept = json.loads(target.read_text())["radios"]
    assert len(kept) == clockref.MAX_CACHE_ENTRIES and kept[0]["checked"] == 80.0
    assert not list(target.parent.glob(".*.tmp"))


def test_busy_radio_shows_its_last_reading(tmp_path):
    cache = clockref.Cache([tmp_path / "c.json"])
    cache.save([reading("external", 1_000.0, detail="PLLs locked to the external input")])
    busy = fw.Radio(kind="hackrf", serial=HACKRF, board="HackRF One", users=["sdrdsp (pid 42)"])
    never = fw.Radio(kind="airspy", serial=AIRSPY, users=["openwebrx (pid 9)"])
    mini = fw.Radio(kind="airspy", serial="m", board="Airspy Mini")
    got = clockref.readings_from([busy, never, mini], cache, 5_000.0)
    assert len(got) == 2  # the Mini has no clock input
    r = got[0]
    assert not r.live and r.state == "external" and r.checked == 1_000.0
    assert r.why_old == "radio in use by sdrdsp (pid 42)"
    line = r.line(5_000.0)
    assert "last known, read" in line and "now radio in use by sdrdsp (pid 42)" in line
    assert got[1].state == "unknown" and got[1].checked is None
    assert "openwebrx" in got[1].line(5_000.0)


def test_airspy_cache_lookup_does_not_borrow_another_radios_serial_suffix(tmp_path):
    cache = clockref.Cache([tmp_path / "c.json"])
    cache.save([reading("external", 1_000.0, serial=AIRSPY, kind="airspy")])
    other = fw.Radio("airspy", "0x00000000" + AIRSPY[-8:], users=["busy"])
    (last,) = clockref.readings_from([other], cache, 1_001.0)
    assert last.state == "unknown" and last.checked is None


# ---------------------------------------------------------------- sdrbox clock


def clock_args(**kw):
    base = {"json": False, "cached": False, "config": None, "gpsd": None, "no_gpsd": False}
    return SimpleNamespace(**(base | kw))


def fake_tools(clkin="clock signal detected"):
    def run(argv, timeout):
        if argv[0] == "hackrf_info":
            return 0, (
                "hackrf_info version: 2024.02.1\nFound HackRF\nIndex: 0\n"
                f"Serial number: {HACKRF}\nBoard ID Number: 2 (HackRF One)\n"
                "Firmware Version: 2024.02.1 (API:1.08)\n"
            )
        if argv[0] == "hackrf_clock":
            return 0, f"CLKIN status: {clkin}\n"
        return 127, f"{argv[0]}: not installed"

    return run


def stations(tmp_path, clock="external", extra=""):
    p = tmp_path / "stations.yaml"
    p.write_text(
        f"devices:\n  hackrf:\n    match: {{driver: hackrf}}\n    clock: {clock}\n"
        f"stations: {{}}\n{extra}"
    )
    return str(p)


def no_gpsd(target):
    return gpsdo.read_gpsd(gpsdo.GpsdTarget(enabled=False))


def test_sdrbox_clock_text_and_json(tmp_path):
    cache = clockref.Cache([tmp_path / "c.json"])
    out = io.StringIO()
    kw = dict(
        sysfs=tmp_path / "usb",
        proc=tmp_path / "proc",
        pps_root=tmp_path / "pps",
        cache=cache,
        gpsd_reader=no_gpsd,
    )
    code = clockref.cmd_clock(clock_args(config=stations(tmp_path)), out, runner=fake_tools(), **kw)
    text = out.getvalue()
    assert code == 0
    assert "HackRF One 3f3a2b4f" not in text  # the label uses the serial's end
    assert "input signal present, source unconfirmed (read " in text
    assert "stations file: hackrf clock: external -> agrees" in text
    assert "gpsd: off" in text and "docs/clock-reference.md" in text
    out = io.StringIO()
    clockref.cmd_clock(
        clock_args(config=stations(tmp_path, "internal"), json=True),
        out,
        runner=fake_tools("no clock signal detected"),
        **kw,
    )
    rep = json.loads(out.getvalue())
    assert rep["radios"][0]["state"] == "crystal" and rep["radios"][0]["live"]
    assert rep["devices"][0]["agrees"] is True
    assert rep["devices"][0]["reading"]["key"] == rep["radios"][0]["key"]
    assert set(rep["limits"]) >= {"hackrf", "airspy", "bladerf", "gpsd", "usb"}


def measured(device, ppm=0.001, *, ago=5.0, now=None, **over):
    return {
        "kind": "ppm",
        "time": (now or time.time()) - ago,
        "device": device,
        "method": "dab",
        "reference": "10B",
        "ppm": ppm,
        "detail": {"ppm_timing": ppm, "ppm_timing_err": 0.002, "ppm_carrier": ppm},
    } | over


def test_sdrbox_clock_shows_what_a_measurement_proves(tmp_path):
    log = tmp_path / "calibration.jsonl"
    log.write_text(json.dumps(measured("hackrf")) + "\n")
    kw = dict(
        sysfs=tmp_path / "usb",
        proc=tmp_path / "proc",
        pps_root=tmp_path / "pps",
        cache=clockref.Cache([tmp_path / "c.json"]),
        gpsd_reader=no_gpsd,
        calibration_log=log,
    )
    out = io.StringIO()
    clockref.cmd_clock(clock_args(config=stations(tmp_path)), out, runner=fake_tools(), **kw)
    text = out.getvalue()
    assert "Measured against a transmitter\n  hackrf: +0.001 ± 0.002 ppm against DAB+ 10B" in text
    assert "follows the reference" in text
    out = io.StringIO()
    clockref.cmd_clock(
        clock_args(config=stations(tmp_path), json=True), out, runner=fake_tools(), **kw
    )
    assert json.loads(out.getvalue())["devices"][0]["proof"]["verdict"] == "match"


def test_sdrbox_clock_failed_airspy_read_keeps_history_without_a_match(tmp_path):
    config = tmp_path / "stations.yaml"
    config.write_text("devices: {airspy: {match: {driver: airspy}, clock: external}}\n")
    log = tmp_path / "calibration.jsonl"
    log.write_text(json.dumps(measured("airspy")) + "\n")
    cache = clockref.Cache([tmp_path / "c.json"])
    cache.save([reading("external", time.time() - 10, serial=AIRSPY, kind="airspy")])

    def failed_read(argv, timeout):
        if argv[0] == "airspy_info":
            return Tools()(argv, timeout)
        return (1, "read failed") if argv[0] == "airspy_si5351c" else (127, "")

    out = io.StringIO()
    clockref.cmd_clock(
        clock_args(config=str(config), json=True),
        out,
        runner=failed_read,
        sysfs=tmp_path / "usb",
        proc=tmp_path / "proc",
        pps_root=tmp_path / "pps",
        cache=cache,
        gpsd_reader=no_gpsd,
        bodnar_reader=lambda: [],
        calibration_log=log,
    )
    (row,) = json.loads(out.getvalue())["devices"]
    assert row["reading"]["state"] == "external" and not row["reading"]["live"]
    assert row["agrees"] is None
    assert row["proof"]["verdict"] == "weak" and row["proof"]["ppm"] == 0.001


def test_sdrbox_clock_cached_opens_nothing_and_flags_mismatch(tmp_path):
    cache = clockref.Cache([tmp_path / "c.json"])
    cache.save([reading("crystal", time.time() - 60, detail="no reference on CLKIN: own crystal")])
    out = io.StringIO()
    clockref.cmd_clock(
        clock_args(cached=True, config=stations(tmp_path)),
        out,
        runner=lambda a, t: pytest.fail(f"{a[0]} was run"),
        sysfs=tmp_path / "usb",
        pps_root=tmp_path / "pps",
        cache=cache,
        gpsd_reader=no_gpsd,
    )
    text = out.getvalue()
    assert "last known, read" in text and "not probed (--cached)" in text
    assert "DISAGREES: is set to `clock: external`, but hackrf" in text


def plug_in(root: Path, kind: str, serial: str, seconds_ago: float, port="1-1") -> None:
    """A radio in a fake sysfs, connected for `seconds_ago` (kernel: milliseconds)."""
    pid = {"airspy": "60a1", "hackrf": "6089"}[kind]
    usb(root, port, "1d50", pid)
    d = root / port
    text = f"AIRSPY SN:{serial.upper()}" if kind == "airspy" else serial
    (d / "serial").write_text(text + "\n")
    (d / "power").mkdir()
    (d / "power" / "connected_duration").write_text(f"{int(seconds_ago * 1000)}\n")


@pytest.mark.parametrize("cached", [True, False])
def test_sdrbox_clock_drops_a_reading_from_before_a_replug(tmp_path, cached):
    """The Airspy picks its clock at power-up: an older reading says nothing about now."""
    cache = clockref.Cache([tmp_path / "c.json"])
    cache.save([reading("crystal", time.time() - 600, detail="no reference on CLKIN: own crystal")])
    plug_in(tmp_path / "usb", "hackrf", HACKRF, seconds_ago=60)

    def busy(argv, timeout):  # the tool cannot open the radio, so the last reading is used
        return (1, "hackrf_open() failed") if argv[0] == "hackrf_clock" else fake_tools()(argv, 1)

    out = io.StringIO()
    clockref.cmd_clock(
        clock_args(cached=cached, config=stations(tmp_path)),
        out,
        runner=busy,
        sysfs=tmp_path / "usb",
        proc=tmp_path / "proc",
        pps_root=tmp_path / "pps",
        cache=cache,
        gpsd_reader=no_gpsd,
    )
    text = out.getvalue()
    assert "DISAGREES" not in text and "-> cannot tell" in text
    assert "unknown (last known, read " in text
    assert "plugged in again at " in text and "on its own crystal" in text


def test_sdrbox_clock_gpsd_option_and_bad_section(tmp_path):
    seen = []

    def reader(target):
        seen.append(target)
        return no_gpsd(target)

    kw = dict(
        runner=fake_tools(),
        sysfs=tmp_path / "usb",
        proc=tmp_path / "proc",
        pps_root=tmp_path / "pps",
        cache=clockref.Cache([tmp_path / "c.json"]),
        gpsd_reader=reader,
    )
    clockref.cmd_clock(clock_args(gpsd="10.1.2.3:2950"), io.StringIO(), **kw)
    assert (seen[-1].host, seen[-1].port) == ("10.1.2.3", 2950)
    clockref.cmd_clock(clock_args(no_gpsd=True), io.StringIO(), **kw)
    assert not seen[-1].enabled
    out = io.StringIO()
    clockref.cmd_clock(clock_args(gpsd="bad host"), out, **kw)
    assert "note: gpsd:" in out.getvalue() and not seen[-1].enabled


def test_firmware_status_shows_last_known_and_internal_mismatch(tmp_path):
    out = io.StringIO()
    args = SimpleNamespace(offline=True, json=False, config=stations(tmp_path, "internal"))
    fw.cmd_status(args, out, fake_tools(), sysfs=tmp_path / "x", proc=tmp_path / "y")
    text = out.getvalue()
    assert "clock: signal detected on CLKIN" in text
    assert "devices: hackrf says `clock: internal`, but HackRF One" in text
    # The reading was kept: a busy HackRF now shows it with its time.
    found = fw.Radio(kind="hackrf", serial=HACKRF, users=["sdrdsp (pid 3)"])
    fw.remember_clocks([found])
    assert found.clock.startswith("last known ") and "signal detected" in found.clock
    rows = bladerf.status_rows([blade()])
    assert "clock_state" in rows[0] and "clock" in rows[0]


def test_sdrbox_clock_is_a_command_and_in_doctor():
    from sdrbox import cli

    args = cli.build_parser().parse_args(["clock", "--cached", "--json"])
    assert args.cached and args.json
    assert any(p.argv == ["sdrbox", "clock"] for p in doctor.PROBES)
    assert "sdrbox.clockref" in extensions.FEATURES
    static = Path(clockref.__file__).parent / "static" / clockref.ClockExtension.script
    js = static.read_text()
    assert "innerHTML" in js.split("document.getElementById")[0]  # only the fixed template
    assert js.count("innerHTML") == 1 and "textContent" in js


# ---------------------------------------------------------------- dashboard API


class Tools:
    """Fake vendor tools for the API: records what was opened."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        if argv[0] == "hackrf_clock":
            return 0, "CLKIN status: clock signal detected\n"
        if argv[0] == "airspy_info":
            return (
                0,
                "Found AirSpy board 1\nBoard ID Number: 0 (AIRSPY)\n"
                f"Firmware Version: AirSpy R2 v1.0\nSerial Number: 0x{AIRSPY}\n",
            )
        if argv[0] == "bladeRF-cli":
            if "info" in argv:
                return (
                    0,
                    f"Serial #: {BLADE}\nFPGA size: 49 KLE\nFPGA version: 1.0\nFirmware version: 2.1\n",
                )
            return 0, "Clock reference: ADF4002 (locked)\n"
        if argv[0] == "airspy_si5351c":
            reg = argv[argv.index("-n") + 1]
            return 0, f"[{int(reg):3d}] -> 0x{0x0C if reg == '15' else 0x00:02x}\n"
        return 127, ""


@pytest.fixture
def api(tmp_path, example_config_path):
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    m.refresh()
    tools = Tools()
    ext = clockref.ClockExtension(
        m,
        gpsdo.GpsdTarget(enabled=False),
        cache=clockref.Cache([tmp_path / "c.json"]),
        simulated=False,
        runner=tools,
        proc=tmp_path / "proc",
        sysfs=tmp_path / "usb",
        pps_root=tmp_path / "pps",
        bodnar_reader=lambda: [],
    )
    ext.attach(m)
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    c.ext, c.tools, c.manager = ext, tools, m
    return c


def key_of(manager, name):
    return manager.resolved[name].device.key


def test_api_view_opens_nothing_and_probe_reads_idle_radios(api):
    res = api.get("/api/clock").json()
    assert api.tools.calls == []
    names = {d["name"]: d for d in res["devices"]}
    assert set(names) == {"airspy", "bladerf", "hackrf"}
    assert names["hackrf"]["reading"]["why_old"] == "not read yet"
    assert names["hackrf"]["agrees"] is None and res["gpsd"]["error"].startswith("off")

    res = api.post("/api/clock/probe").json()
    names = {d["name"]: d for d in res["devices"]}
    assert names["hackrf"]["state"] == "present" and names["hackrf"]["agrees"] is None
    assert "PortaPack" in names["hackrf"]["note"]
    assert "source unconfirmed" in names["hackrf"]["reading"]["detail"]
    assert names["bladerf"]["state"] == "external"
    assert names["airspy"]["state"] == "external" and names["airspy"]["agrees"] is True
    assert names["hackrf"]["reading"]["checked"] is not None
    opened = {tuple(c[:1]) for c in api.tools.calls}
    assert opened == {("hackrf_clock",), ("airspy_info",), ("airspy_si5351c",), ("bladeRF-cli",)}
    blade_calls = [c for c in api.tools.calls if c[0] == "bladeRF-cli"]
    assert len(blade_calls) == 2 and all(c[1:3] == ["-d", "*:serial=" + BLADE] for c in blade_calls)
    assert not any("ffff" in c for call in api.tools.calls for c in call)  # unconfigured
    assert api.manager.leases.all() == {}  # every lease handed back
    # Later views show the kept reading without opening anything.
    api.tools.calls.clear()
    view = api.get("/api/clock").json()
    assert {d["name"]: d["state"] for d in view["devices"]}["hackrf"] == "present"
    assert api.tools.calls == [] and view["last_probe"]


def test_api_classic_smb_input_then_incomplete_probe(api):
    smb = "  SMB Mode:   Input\n"

    def classic(argv, timeout):
        assert argv[:3] == ["bladeRF-cli", "-d", f"*:serial={BLADE}"]
        if "info" in argv:
            return 0, (
                f"Serial #: {BLADE}\nFPGA size: 115 KLE\n"
                "FPGA version: 0.15.3\nFirmware version: 2.4.0\n"
            )
        assert argv[3:] == ["-e", "print vctcxo_tamer", "-e", "print smb_mode"]
        return 0, "VCTCXO tamer mode: Disabled\n" + smb

    def probe():
        res = api.post("/api/clock/probe?device=bladerf").json()
        assert not api.manager.leases.all()
        return res["observed"], next(d for d in res["devices"] if d["name"] == "bladerf")

    api.ext.runner = classic
    observed, row = probe()
    assert observed == 1 and row["reading"]["live"]
    assert row["clock"] == "internal" and row["agrees"] is False
    assert row["state"] == "external" and "selected" in row["reading"]["state_text"]
    assert "J62" in row["reading"]["detail"] and "unverified" in row["reading"]["detail"]
    assert "selected" in row["note"]

    smb = ""  # a truncated reply cannot supersede or validate the previous observation
    observed, stale = probe()
    assert observed == 0 and not stale["reading"]["live"]
    assert stale["reading"]["checked"] == row["reading"]["checked"]
    assert "SMB" in stale["reading"]["why_old"] and stale["agrees"] is None
    assert not any(r.device == "bladerf" for r in api.ext.health())


def test_api_probe_skips_busy_radios_and_shows_last_known(api):
    api.post("/api/clock/probe")
    hackrf = key_of(api.manager, "hackrf")
    api.manager.leases.acquire(hackrf, "live spectrum")
    api.tools.calls.clear()
    res = api.post("/api/clock/probe").json()
    assert not any(c[0] == "hackrf_clock" for c in api.tools.calls)
    h = {d["name"]: d for d in res["devices"]}["hackrf"]["reading"]
    assert h["why_old"] == "held by live spectrum" and h["checked"] and not h["live"]
    assert api.manager.leases.holder(hackrf) == "live spectrum"  # not ours to release


def test_api_station_start_takes_the_radio_back_mid_probe(api):
    airspy = key_of(api.manager, "airspy")

    def take_over(argv, timeout):
        if argv[0] == "airspy_si5351c":
            assert api.manager.leases.holder(airspy) == clockref.OWNER
            api.manager._preempt(airspy, "station started")
            assert api.manager.leases.holder(airspy) is None
        return api.tools(argv, timeout)

    api.ext.runner = take_over
    api.post("/api/clock/probe")
    assert sum(c[0] == "airspy_si5351c" for c in api.tools.calls) == 1
    assert not api.ext.cache.find("airspy", AIRSPY)
    assert any(c[0] == "hackrf_clock" for c in api.tools.calls)
    assert api.manager.leases.all() == {}


def test_api_probe_errors_release_leases(api):
    def broken(runner, *a, **k):
        raise RuntimeError("usb fell over")

    api.ext.runner = broken
    with pytest.raises(RuntimeError):
        api.post("/api/clock/probe")
    assert api.manager.leases.all() == {}
    # and the lock is free again
    api.ext.runner = api.tools
    assert api.post("/api/clock/probe").status_code == 200


def test_api_one_probe_at_a_time(api):
    gate, entered = threading.Event(), threading.Event()

    def slow(argv, timeout):
        entered.set()
        gate.wait(5)
        return api.tools(argv, timeout)

    api.ext.runner = slow
    first = threading.Thread(target=api.post, args=("/api/clock/probe",))
    first.start()
    assert entered.wait(5)
    r = api.post("/api/clock/probe")
    assert r.status_code == 409 and "already running" in r.json()["detail"]
    assert api.get("/api/clock").json()["probing"] is True
    gate.set()
    first.join(5)
    assert api.manager.leases.all() == {}


def test_api_simulated_radios(api):
    api.ext.simulated = None  # decided by the manager: Settings(demo=True)
    res = api.get("/api/clock").json()
    assert res["simulated"] and all(
        d["reading"]["why_old"].startswith("simulated") for d in res["devices"]
    )
    r = api.post("/api/clock/probe")
    assert r.status_code == 409 and "simulated" in r.json()["detail"]
    assert api.ext.health() == []


def test_api_gpsd_reading_is_reused(api):
    calls = []

    def reader(target):
        calls.append(target)
        return no_gpsd(target)

    api.ext.gpsd_reader = reader
    for _ in range(3):
        api.get("/api/clock")
    assert len(calls) == 1


def test_clock_rollback_expires_cached_lock_without_querying_from_export(api):
    now = time.time()
    api.ext.now = lambda: now
    readings = iter([[{"status": {"sat_lock": True}}], []])
    api.ext.bodnar_reader = lambda: next(readings)
    assert api.ext.gnss()["bodnar"]
    assert api.manager.clock_evidence()[1]
    now -= 60
    assert api.manager.clock_evidence()[1] is None
    assert api.ext.gnss()["bodnar"] == []
    assert api.ext.gnss()["bodnar"] == []


def test_silent_airspy_cannot_supply_cached_evidence_or_a_health_pass(api):
    api.post("/api/clock/probe?device=airspy")
    assert "airspy" in api.manager.clock_evidence()[0]
    assert any(r.device == "airspy" and r.status == "PASS" for r in api.ext.health())
    api.manager.silent["airspy"] = "no answer"
    assert "airspy" not in api.manager.clock_evidence()[0]
    assert all(r.device != "airspy" for r in api.ext.health())
    assert _airspy(api.get("/api/clock").json())["agrees"] is None


def test_health_check_judges_cached_readings(api):
    assert api.ext.health() == []  # nothing read yet
    api.post("/api/clock/probe")
    got = {(r.device, r.status) for r in api.ext.health()}
    assert ("airspy", "PASS") in got and not any(name == "hackrf" for name, _ in got)
    # A reading older than HEALTH_MAX_AGE is not judged.
    api.ext.now = lambda: time.time() + clockref.HEALTH_MAX_AGE + 10
    assert api.ext.health() == []


def proof_of(client, name):
    rows = client.get("/api/clock").json()["devices"]
    return next(d for d in rows if d["name"] == name)["proof"]


def test_api_joins_the_clock_input_and_the_measurement(api):
    assert proof_of(api, "airspy") is None  # no history on this box
    entries = [measured("airspy"), measured("hackrf", 5.4)]
    api.manager.calibration_entries = lambda: entries
    assert proof_of(api, "airspy")["verdict"] == "weak"  # its clock input was not read yet
    api.post("/api/clock/probe")
    assert proof_of(api, "airspy")["verdict"] == "match"

    # Plugged in after the measurement: it proves nothing about this power-up.
    plug_in(api.ext.sysfs, "airspy", AIRSPY, seconds_ago=1)
    got = proof_of(api, "airspy")
    assert got["verdict"] == "old" and got["ppm"] == 0.001


def test_airspy_evidence_stays_with_its_receiver_and_clock_source(api):
    from sdrbox.calibration import airspy_id

    entries = [measured("airspy", airspy_id=airspy_id("ffff" + AIRSPY[4:]))]
    api.manager.calibration_entries = lambda: entries
    api.post("/api/clock/probe?device=airspy")
    assert proof_of(api, "airspy") is None
    entries.append(measured("airspy", airspy_id=airspy_id(AIRSPY), clock_state="present"))
    assert proof_of(api, "airspy")["verdict"] == "old"
    entries[-1]["clock_state"] = "external"
    proof = proof_of(api, "airspy")
    assert proof["verdict"] == "match" and proof["runs"] == 1
    assert "airspy_id" not in proof


def test_airspy_signal_present_on_crystal_is_not_reference_evidence(api):
    def crystal(argv, timeout):
        if argv[0] == "airspy_si5351c" and argv[-2] == "15":
            return 0, "[ 15] -> 0x00"
        return api.tools(argv, timeout)

    api.ext.runner = crystal
    api.manager.calibration_entries = lambda: [measured("airspy")]
    row = _airspy(api.post("/api/clock/probe?device=airspy").json())
    assert row["reading"]["live"] and row["state"] == "present" and row["agrees"] is False
    assert row["proof"]["verdict"] == "weak" and "own crystal" in row["proof"]["text"]
    assert proof_of(api, "airspy")["verdict"] == "weak"


@pytest.mark.parametrize("age", [-1, clockref.AUTO_MAX_AGE + 1])
def test_cached_airspy_probe_from_outside_the_recent_window_is_only_history(api, age):
    now = time.time()
    api.ext.now = lambda: now
    api.manager.calibration_entries = lambda: [measured("airspy", now=now)]
    row = _airspy(api.post("/api/clock/probe?device=airspy").json())
    assert row["proof"]["verdict"] == "match"
    api.ext.now = lambda: now + age
    old = _airspy(api.get("/api/clock").json())
    assert old["reading"]["checked"] == now and old["agrees"] is None
    assert old["proof"]["verdict"] == "weak" and old["proof"]["ppm"] == 0.001


def test_skipped_clock_cannot_back_a_saved_calibration(api):
    api.post("/api/clock/probe")
    assert "airspy" in api.manager.clock_evidence()[0]
    api.ext._skipped[key_of(api.manager, "airspy")] = "USB serial is missing or ambiguous"
    assert "airspy" not in api.manager.clock_evidence()[0]
    assert "hackrf" in api.manager.clock_evidence()[0]


def test_api_says_which_radios_can_be_measured_now(api):
    rep = api.get("/api/clock").json()
    assert "10B" in rep["dab_channels"] and rep["match_ppm"] == clockproof.MATCH_PPM
    rows = {d["name"]: d for d in rep["devices"]}
    assert rows["airspy"]["measure"] == ""
    api.manager.leases.acquire(key_of(api.manager, "airspy"), "someone")
    rows = {d["name"]: d for d in api.get("/api/clock").json()["devices"]}
    assert rows["airspy"]["measure"] == "held by someone"


def test_health_reports_a_radio_that_misses_the_reference(api):
    external = [n for n, r in api.manager.resolved.items() if r.spec.clock == "external"]
    name = external[0]
    api.manager.calibration_entries = lambda: [measured(name, 0.001)]
    assert not [r for r in api.ext.health() if r.check == "measured clock"]
    api.manager.calibration_entries = lambda: [measured(name, 5.4, kind="ppm_miss")]
    (bad,) = [r for r in api.ext.health() if r.check == "measured clock"]
    assert (bad.device, bad.status) == (name, "WARN") and "+5.400" in bad.detail


def test_api_replug_ends_a_reading(api):
    """A clock connected during a replug must not stay hidden behind the old answer."""
    api.post("/api/clock/probe")
    root = api.ext.sysfs
    plug_in(root, "airspy", AIRSPY, seconds_ago=3600)  # connected since before the probe

    def row():
        return next(d for d in api.get("/api/clock").json()["devices"] if d["name"] == "airspy")

    before = row()
    assert before["state"] == "external" and before["agrees"] is True
    assert any(r.device == "airspy" for r in api.ext.health())
    assert "airspy" in api.ext.cached_evidence()[0]

    api.ext.now = lambda: time.time() + 60
    (root / "1-1" / "power" / "connected_duration").write_text("5000\n")  # replugged 5 s ago
    after = row()
    assert after["state"] == "unknown" and after["agrees"] is None
    assert after["reading"]["checked"] == before["reading"]["checked"]
    assert after["reading"]["why_old"] == "idle: Probe reads it now"
    assert "plugged in again at" in after["reading"]["detail"]
    assert "external reference selected" in after["reading"]["detail"]  # what it was
    assert not any(r.device == "airspy" for r in api.ext.health())
    assert "airspy" not in api.ext.cached_evidence()[0]

    # The kernel gives no time (another system, an old kernel): the reading stands.
    (root / "1-1" / "power" / "connected_duration").unlink()
    assert row()["state"] == "external"


def test_an_idle_radio_is_read_by_itself_after_a_replug(api):
    """The panel said `unknown` after a replug until somebody pressed Probe (#292)."""
    root, start = api.ext.sysfs, time.time()
    at = [0.0]
    api.ext.now = lambda: start + at[0]

    def plugged(seconds_ago):
        (root / "1-1/power/connected_duration").write_text(f"{seconds_ago * 1000}\n")

    plug_in(root, "airspy", AIRSPY, 5)
    assert api.ext.watch_once() == [] and api.tools.calls == []  # idle for one look only
    assert api.ext.watch_once() == ["hackrf"]  # never read, the Airspy still settles
    plugged(30)
    assert api.ext.watch_once() == [] and api.ext.watch_once() == ["airspy"]
    assert not any(c[0] == "bladeRF-cli" for c in api.tools.calls)  # stays manual
    assert api.manager.leases.all() == {}
    api.tools.calls.clear()
    assert api.ext.watch_once() == api.ext.watch_once() == [] and not api.tools.calls

    at[0] = 1000.0
    plugged(25)  # replugged
    airspy = key_of(api.manager, "airspy")
    lease = api.manager.leases.acquire(airspy, "live spectrum")
    assert api.ext.watch_once() == api.ext.watch_once() == []  # busy
    api.manager.leases.release(airspy, "live spectrum", lease)
    assert api.ext.watch_once() == [] and api.ext.watch_once() == ["airspy"]
    assert {c[0] for c in api.tools.calls} == {"airspy_info", "airspy_si5351c"}


def test_a_radio_that_cannot_be_read_is_left_alone_after_two_tries(api):
    plug_in(api.ext.sysfs, "airspy", AIRSPY, 60)
    calls = []

    def broken(argv, timeout):
        calls.append(argv[0])
        return 1, ""

    api.ext.runner = broken
    for _ in range(6):
        api.ext.watch_once()
    assert calls.count("airspy_info") == calls.count("hackrf_clock") == clockref.AUTO_TRIES


def test_a_replugged_radio_missing_from_the_list_is_looked_up_once(api, monkeypatch):
    airspy = api.manager.resolved["airspy"]
    looks = []

    def refresh():
        looks.append(1)
        api.manager.resolved["airspy"] = airspy

    monkeypatch.setattr(api.manager, "refresh", refresh)
    api.manager.resolved["airspy"] = replace(airspy, device=None)
    api.ext.watch_once()
    assert not looks  # nothing new on USB
    plug_in(api.ext.sysfs, "airspy", AIRSPY, 60)
    api.ext.watch_once()
    assert looks == [1] and "airspy" in api.ext.watch_once()
    api.ext.watch_once()
    assert looks == [1]


def test_opening_the_panel_reads_only_old_readings(api):
    api.post("/api/clock/probe")
    api.tools.calls.clear()
    res = api.post("/api/clock/probe?stale=true")
    assert res.status_code == 200 and res.json()["observed"] == 0 and not api.tools.calls
    api.ext.now = lambda: time.time() + clockref.AUTO_MAX_AGE + 5
    with api.ext._probe_lock:  # somebody pressed Probe: no error, no second probe
        assert api.post("/api/clock/probe?stale=true").status_code == 200
    assert not api.tools.calls
    assert api.post("/api/clock/probe?stale=true").json()["observed"] == 2
    assert not any(c[0] == "bladeRF-cli" for c in api.tools.calls)
    api.ext.simulated = True
    assert api.post("/api/clock/probe?stale=true").status_code == 200


def test_the_clock_watch_starts_stops_and_can_be_turned_off(api, monkeypatch):
    monkeypatch.setattr(clockref, "AUTO_EVERY", 0.01)
    looked = threading.Event()
    monkeypatch.setattr(api.ext, "watch_once", looked.set)
    api.ext.watch = False
    api.ext.start()
    assert api.ext._watcher is None
    api.ext.watch = True
    api.ext.start()
    assert looked.wait(5)
    api.ext.stop()
    assert not api.ext._watcher.is_alive()
    args = SimpleNamespace(no_clock_watch=True)
    assert clockref.make_extension(args, None, None).watch is False


def test_make_extension_reads_the_gpsd_section(example_config_path):
    conf = cfg.load(example_config_path)
    ext = clockref.make_extension(SimpleNamespace(), conf, None)
    assert ext.target == gpsdo.GpsdTarget() and ext.page == "spectrum"


def test_dashboard_does_not_discover_unconfigured_radios(api):
    """Use production selection, not a pre-filtered list from a test double."""
    calls = []
    other = "aaaabbbbccccdddd"

    def tools(argv, timeout):
        calls.append(argv)
        if argv == ["bladeRF-cli", "-p"]:
            return 0, f"Serial: {other}\n"
        return api.tools(argv, timeout)

    api.ext.runner = tools
    api.manager.leases.acquire(key_of(api.manager, "bladerf"), "other station")
    assert api.post("/api/clock/probe").status_code == 200
    assert not any(other in arg for call in calls for arg in call)
    assert all(call[0] in ("hackrf_clock", "airspy_info", "airspy_si5351c") for call in calls)
    assert ["hackrf_clock", "-i", "-d", HACKRF] in calls
    assert ["airspy_info", "-s", "0x" + AIRSPY] in calls
    assert all(call[1:3] == ["-s", "0x" + AIRSPY] for call in calls if call[0].startswith("airspy"))


@pytest.mark.parametrize(
    "fields",
    [
        {"serial": "abcd"},
        {"serial": "0" * 16},
        {"serial": "not-a-serial"},
        {"serial_fallback": True},
        {"extra": (("remote", "tcp://example.invalid"),)},
        {"extra": (("node", "edge"),)},
        {"extra": (("in_use", "1"),)},
    ],
)
def test_no_vendor_command_for_unsafe_targets(api, fields, monkeypatch):
    m = api.manager
    monkeypatch.setattr(m, "refresh", lambda: None)  # looking again finds the same
    r = m.resolved["airspy"]
    m.resolved = {"airspy": replace(r, device=replace(r.device, **fields))}
    result = api.post("/api/clock/probe").json()
    assert result["devices"][0]["reading"]["why_old"]
    assert not api.tools.calls and not m.leases.all()


@pytest.mark.parametrize("stale", ["in use", "not plugged in"])
def test_probe_looks_again_at_a_radio_that_was_unavailable(api, stale):
    """The list is up to 5 minutes old: the radio may be free or back by now."""
    m = api.manager
    r = m.resolved["hackrf"]
    device = replace(r.device, extra=(("in_use", "1"),)) if stale == "in use" else None
    m.resolved["hackrf"] = replace(r, device=device, problem="not plugged in")
    res = api.post("/api/clock/probe?device=hackrf").json()
    row = {d["name"]: d for d in res["devices"]}["hackrf"]
    assert row["state"] == "present" and row["reading"]["live"]
    assert ["hackrf_clock", "-i", "-d", HACKRF] in api.tools.calls


def test_probe_does_not_list_the_radios_when_the_target_is_free(api, monkeypatch):
    monkeypatch.setattr(api.manager, "refresh", lambda: pytest.fail("opened every radio"))
    assert api.post("/api/clock/probe?device=hackrf").status_code == 200


def test_probe_keeps_the_old_list_when_looking_again_fails(api, monkeypatch):
    m = api.manager
    r = m.resolved["hackrf"]
    m.resolved["hackrf"] = replace(r, device=replace(r.device, extra=(("in_use", "1"),)))

    def broken():
        raise RuntimeError("USB driver failed")

    monkeypatch.setattr(m, "refresh", broken)
    res = api.post("/api/clock/probe").json()
    rows = {d["name"]: d for d in res["devices"]}
    assert "not answering" in rows["hackrf"]["reading"]["why_old"]
    assert rows["airspy"]["state"] == "external"
    assert not any(c[0] == "hackrf_clock" for c in api.tools.calls)


@pytest.mark.parametrize("driver", ["airspy", "bladerf"])
def test_skip_unconfirmed_identity(api, driver):
    m = api.manager
    m.resolved = {driver: m.resolved[driver]}

    def different(argv, timeout):
        code, text = api.tools(argv, timeout)
        return code, text.replace(BLADE, "abcd").replace(AIRSPY, "abcd")

    api.ext.runner = different
    result = api.post("/api/clock/probe").json()
    assert "serial" in result["devices"][0]["reading"]["why_old"]
    assert len(api.tools.calls) == 1 and not m.leases.all()


@pytest.mark.parametrize(
    "field,replacement",
    [
        ("AirSpy R2", "AirSpy MINI"),
        ("AirSpy R2", "Unrecognized"),
        ("Board ID Number: 0 (AIRSPY)", ""),
        ("Board ID Number: 0", "Board ID Number: 1"),
    ],
)
def test_skip_airspy_mini_or_unverified_model_before_register_read(api, field, replacement):
    def other_board(argv, timeout):
        code, text = api.tools(argv, timeout)
        return code, text.replace(field, replacement)

    api.ext.runner = other_board
    assert api.post("/api/clock/probe?device=airspy").json()["observed"] == 0
    assert not any(c[0] == "airspy_si5351c" for c in api.tools.calls)
    assert not api.ext.cache.find("airspy", AIRSPY)


def test_exact_cached_hackrf_identity_is_preserved(api):
    api.ext.cache.save([replace(reading("crystal"), mayhem=False, board="HackRF One")])
    res = api.post("/api/clock/probe").json()
    h = next(d for d in res["devices"] if d["name"] == "hackrf")
    assert h["agrees"] is True and h["reading"]["board"] == "HackRF One"
    assert api.ext.cache.find("hackrf", HACKRF)["mayhem"] is False
    assert any(r.device == "hackrf" and r.status == "PASS" for r in api.ext.health())


def test_check_usb_holders_again_before_next_command(api, monkeypatch):
    api.manager.resolved = {"airspy": api.manager.resolved["airspy"]}
    usb = dict(kind="airspy", serial="AIRSPY SN:" + AIRSPY.upper(), busnum="1", devnum="2")
    monkeypatch.setattr(fw, "usb_devices", lambda root: [usb, usb])
    api.post("/api/clock/probe")
    assert not api.tools.calls
    monkeypatch.setattr(fw, "usb_devices", lambda root: [usb])
    monkeypatch.setattr(fw, "holders", lambda bus, dev, proc: ["other"] if api.tools.calls else [])
    result = api.post("/api/clock/probe").json()
    assert len(api.tools.calls) == 1 and api.tools.calls[0][0] == "airspy_info"
    assert "in use" in result["devices"][0]["reading"]["why_old"]
    assert not api.manager.leases.all()


def test_total_probe_budget_covers_all_radios(api, monkeypatch):
    monkeypatch.setattr(clockref, "PROBE_BUDGET", 0)
    result = api.post("/api/clock/probe").json()
    assert not api.tools.calls and not api.manager.leases.all()
    assert all("time limit" in d["reading"]["why_old"] for d in result["devices"])


def test_probe_preemption_reaps_real_helper_before_releasing_lease(api, monkeypatch):
    # Use a harmless Python sleeper in place of a vendor tool, including on Windows.
    ext, manager = api.ext, api.manager
    manager.resolved = {"hackrf": manager.resolved["hackrf"]}
    key = key_of(manager, "hackrf")
    ext.runner = None
    started = threading.Event()
    real = clockref.subprocess.Popen
    children = []

    def spawn(argv, **kwargs):
        assert argv == ["hackrf_clock", "-i", "-d", HACKRF]
        child = real([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
        children.append(child)
        started.set()
        return child

    # Keep subprocess.run intact for Windows taskkill in oscompat.signal_group.
    monkeypatch.setattr(
        clockref,
        "subprocess",
        SimpleNamespace(Popen=spawn, TimeoutExpired=clockref.subprocess.TimeoutExpired),
    )
    thread = threading.Thread(target=ext.probe)
    thread.start()
    try:
        assert started.wait(5)
        manager._preempt(key, "station starting")
        assert children[0].poll() is not None and not manager.leases.holder(key)
        manager.leases.acquire(key, "station")
        thread.join(5)
        assert not thread.is_alive() and manager.leases.holder(key) == "station"
        assert not ext.cache.find("hackrf", HACKRF)
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
        manager.leases.release(key, "station")
        thread.join(5)


def test_remote_serial_cannot_borrow_local_clock_or_health(api):
    r = api.manager.resolved["hackrf"]
    api.ext.cache.save([replace(reading("crystal", time.time()), mayhem=False)])
    api.manager.resolved = {
        "hackrf": replace(r, device=replace(r.device, extra=(("node", "edge"),)))
    }
    result = api.post("/api/clock/probe").json()
    assert not api.tools.calls and not api.ext.health()
    assert result["devices"][0]["state"] == "unknown"
    assert "remote" in result["devices"][0]["reading"]["why_old"]


def _airspy(res):
    return next(d for d in res["devices"] if d["name"] == "airspy")


def test_local_probe_does_not_mark_same_serial_on_edge_as_live(api):
    local = api.manager.resolved["airspy"]
    edge = replace(
        local,
        spec=replace(local.spec, name="edge"),
        device=replace(local.device, extra=(("node", "remote"),)),
    )
    api.manager.resolved = {"airspy": local, "edge": edge}
    result = api.post("/api/clock/probe?device=airspy").json()
    assert result["observed"] == 1
    for response in (result, api.get("/api/clock").json()):
        local_row, remote_row = response["devices"]
        assert local_row["reading"]["live"] == bool(response["observed"])
        assert local_row["reading"]["state"] == "external"
        assert remote_row["state"] == remote_row["reading"]["state"] == "unknown"
        assert not remote_row["reading"]["live"] and remote_row["agrees"] is None
    assert [check.device for check in api.ext.health()] == ["airspy"]


def test_receiver_replaced_before_probe_response_cannot_borrow_reading(api, monkeypatch):
    local = api.manager.resolved["airspy"]

    def replace_receiver(readings):
        api.manager.resolved["airspy"] = replace(
            local, device=replace(local.device, extra=(("node", "remote"),))
        )

    monkeypatch.setattr(api.ext.cache, "save", replace_receiver)
    result = api.post("/api/clock/probe?device=airspy").json()
    assert result["observed"] == 0
    assert _airspy(result)["reading"]["state"] == "unknown"
    assert not api.manager.leases.all()


def test_exception_revokes_only_targeted_clock_edits(api):
    api.ext.stations_file = SimpleNamespace(writable=lambda: None)
    result = api.post("/api/clock/probe").json()
    assert _airspy(result)["editable"]

    def broken(*args):
        raise RuntimeError("USB failure")

    api.ext.runner = broken
    with pytest.raises(RuntimeError, match="USB failure"):
        api.post("/api/clock/probe?device=airspy")
    result = api.get("/api/clock").json()
    assert not _airspy(result)["editable"]
    assert next(d for d in result["devices"] if d["name"] == "hackrf")["editable"]
    body = dict(device="airspy", serial=AIRSPY, previous="external", clock="internal")
    assert api.post("/api/clock/expectation", json=body).status_code == 409
    assert not api.manager.leases.all()


def test_selective_probe_and_failure_never_revalidate_stale_results(api):
    url = "/api/clock/probe?device=airspy"
    api.manager.calibration_entries = lambda: [measured("airspy")]
    assert api.post("/api/clock/probe?device=missing").status_code == 404
    assert api.tools.calls == []
    res = api.post(url).json()
    assert res["observed"] == 1
    assert _airspy(res)["reading"]["live"]
    assert _airspy(res)["proof"]["verdict"] == "match"
    assert {argv[0] for argv in api.tools.calls} == {"airspy_info", "airspy_si5351c"}
    assert not _airspy(api.get("/api/clock").json())["reading"]["live"]

    def unstable(argv, timeout):
        if argv[0] == "airspy_si5351c" and argv[-2] == "0":
            return 0, "[  0] -> 0x20"
        return api.tools(argv, timeout)

    api.ext.runner = unstable
    failed = api.post(url).json()
    air = _airspy(failed)
    assert not failed["observed"] and not air["reading"]["live"]
    assert "loss of lock" in air["reading"]["why_old"]
    assert air["proof"]["verdict"] == "weak" and air["proof"]["ppm"] == 0.001
    assert air["agrees"] is None and not any(row.device == "airspy" for row in api.ext.health())
    assert api.post("/api/clock/probe?device=hackrf").json()["observed"] == 1
    assert _airspy(api.get("/api/clock").json())["agrees"] is None
    assert proof_of(api, "airspy")["verdict"] == "weak"
    api.ext.runner = api.tools
    assert _airspy(api.post(url).json())["agrees"] is True
    assert proof_of(api, "airspy")["verdict"] == "match"
    assert not api.manager.leases.all()


def test_soapy_airspy_dropped_zeros_need_exact_usb_evidence(api, monkeypatch):
    radio = api.manager.resolved["airspy"]
    short = AIRSPY[1:]
    full = "0" + short
    api.manager.resolved["airspy"] = replace(radio, device=replace(radio.device, serial=short))
    url = "/api/clock/probe?device=airspy"
    assert not api.post(url).json()["observed"] and not api.tools.calls
    usb = dict(kind="airspy", serial="AIRSPY SN:" + full, busnum="1", devnum="3")
    monkeypatch.setattr(fw, "usb_devices", lambda root: [usb])

    def unpadded(argv, timeout):
        code, output = api.tools(argv, timeout)
        return code, output.replace(AIRSPY, full)

    api.ext.runner = unpadded
    assert api.post(url).json()["observed"] == 1
    assert all(call[1:3] == ["-s", "0x" + full] for call in api.tools.calls)


def test_clock_expectation_requires_recent_exact_idle_probe_and_editor(
    api, example_config_path, tmp_path
):
    from sdrbox.editor import StationsFile

    url = "/api/clock/expectation"
    change = dict(device="airspy", serial=AIRSPY, previous="external", clock="internal")
    assert api.post(url, json=change).status_code == 403
    path = tmp_path / "stations.yaml"
    path.write_bytes(Path(example_config_path).read_bytes())
    before = cfg.load(path)
    api.ext.stations_file = StationsFile(path)
    assert api.post(url, json=change).status_code == 409
    assert _airspy(api.post("/api/clock/probe?device=airspy").json())["editable"]
    api.tools.calls.clear()
    key = key_of(api.manager, "airspy")
    lease = api.manager.leases.acquire(key, "spectrum")
    assert api.post(url, json=change).status_code == 409
    api.manager.leases.release(key, "spectrum", lease)
    assert api.post(url, json=dict(change, serial="abcd")).status_code == 409
    assert api.post(url, json=dict(change, clock="tcxo")).status_code == 422
    assert api.post(url, json=dict(change, device="hackrf")).status_code == 409
    assert cfg.load(path) == before
    result = api.post(url, json=change)
    assert result.status_code == 200, result.text
    assert _airspy(result.json())["clock"] == "internal"
    assert not _airspy(result.json())["editable"]
    assert api.post(url, json=change).status_code == 409
    assert not api.manager.leases.all() and not api.tools.calls
    after = cfg.load(path)
    changed = replace(before.devices["airspy"], clock="internal")
    assert after == replace(before, devices={**before.devices, "airspy": changed})
    assert api.manager.config.devices["airspy"] == changed
    assert cfg.load(next(tmp_path.glob("*.bak"))) == before


def test_clock_edit_does_not_discard_ppm_or_newer_file(api, tmp_path):
    from sdrbox.editor import StationsFile

    spec = api.manager.config.devices["airspy"]
    path = tmp_path / "stations.yaml"
    path.write_text("devices:\n  airspy: {match: {driver: airspy}, ppm: 2}\n")
    api.ext.stations_file = StationsFile(path)
    api.post("/api/clock/probe?device=airspy")
    url = "/api/clock/expectation"
    change = dict(device="airspy", serial=AIRSPY, previous="external", clock="internal")
    assert api.post(url, json=change).status_code == 422
    assert not api.manager.leases.all()
    assert api.manager.config.devices["airspy"] == spec
    api.manager.reload(cfg.load(path))
    api.post("/api/clock/probe?device=airspy")
    change.update(previous="internal", clock="external")
    res = api.post(url, json=change)
    assert res.status_code == 422 and "ppm" in res.json()["detail"]
    assert not api.manager.leases.all()
    assert not list(tmp_path.glob("*.bak"))
    assert cfg.load(path).devices["airspy"].ppm == 2
