"""TDOA, ADS-B clock sync, DAB+ clock measurement and noise maps."""

import json
import math
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import dabcal, geo, mlat, modes, noisemap, sigmf_io, tdoa
from sdrdsp.__main__ import main

# Made-up positions (not anyone's home): four nodes a few km apart, a DAB
# transmitter on a hill as the reference, and a target inside the nodes.
NODES = """
[nodes.pc]
lat = 47.0
lon = 8.0
alt = 450
device = "rtlsdr:serial=00000001"
beast = "127.0.0.1:30005"
[nodes.pi-north]
lat = 47.03
lon = 8.01
alt = 460
device = "driver=remote,remote=tcp://10.0.0.2:55132"
beast = "127.0.0.1:30006"
[nodes.pi-east]
lat = 47.005
lon = 8.05
alt = 455
device = "hackrf"
beast = "127.0.0.1:30007"
[nodes.pi-west]
lat = 46.99
lon = 7.96
device = "bladerf"
beast = "127.0.0.1:30008"
[references.dab]
lat = 47.06
lon = 8.08
alt = 900
offset = "-600k"
bandwidth = "1.5M"
[target]
lat = 47.012
lon = 8.021
alt = 450
offset = "+700k"
bandwidth = "200k"
[simulate]
seconds = 0.2
offset_us = {pi-north = 12.5, pi-east = -30, pi-west = 4}
"""


@pytest.fixture
def nodes_file(tmp_path):
    p = tmp_path / "nodes.toml"
    p.write_text(NODES)
    return p


@pytest.fixture
def setup(nodes_file):
    return tdoa.load_setup(nodes_file)


def last_json(capsys):
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


# ------------------------------------------------------------------- geometry


def test_geodetic_round_trip():
    f = geo.Frame(47.0, 8.0, 400)
    p = f.enu(47.01, 8.02, 1200)
    assert p[0] == pytest.approx(1520, rel=0.01)  # 0.02 deg east at 47 N
    assert p[1] == pytest.approx(1112, rel=0.01)
    lat, lon, alt = f.geodetic(p)
    assert (lat, lon, alt) == pytest.approx((47.01, 8.02, 1200), abs=1e-6)
    assert geo.from_ecef(geo.to_ecef(89.5, 10, 5))[2] == pytest.approx(5, abs=1e-3)
    assert geo.centre([(1, 2), (3, 4, 10)]) == (2, 3, 5)


def test_solver_exact_and_errors():
    nodes = np.array([[0, 0, 0], [3000, 0, 0], [0, 3000, 0], [3000, 3000, 0.0]])
    truth = np.array([1200.0, 700.0, 0.0])
    rd = tdoa.range_differences(truth, nodes)
    fix = tdoa.solve(nodes, rd, z=0.0, sigma_m=10)
    assert np.linalg.norm(fix.position - truth) < 0.5
    assert fix.residual_m < 0.1 and fix.ellipse and not fix.ambiguous
    # 3D needs a fourth difference
    fix3 = tdoa.solve(
        np.vstack([nodes, [1500, 1500, 800]]),
        tdoa.range_differences(truth, np.vstack([nodes, [1500, 1500, 800]])),
        z=None,
    )
    assert np.linalg.norm(fix3.position - truth) < 5
    with pytest.raises(ValueError, match="one range difference"):
        tdoa.solve(nodes, rd[:1])
    with pytest.raises(ValueError, match="at least 4 nodes"):
        tdoa.solve(nodes[:3], rd[:2], z=None)


def test_three_nodes_far_target_can_be_ambiguous():
    nodes = np.array([[0, 0, 0], [1000, 0, 0], [500, 800, 0.0]])
    truth = np.array([6000.0, -4000.0, 0.0])
    fix = tdoa.solve(nodes, tdoa.range_differences(truth, nodes), z=0.0, extent=8000)
    found = [fix.position, *fix.alternatives]
    assert min(np.linalg.norm(p[:2] - truth[:2]) for p in found) < 50


def test_hyperbola_points_satisfy_the_difference():
    nodes = np.array([[0, 0, 0], [2000, 0, 0.0]])
    pts = [p for p in tdoa.hyperbola(nodes, 1, -500.0, reach=10_000) if p]
    assert len(pts) > 50
    for x, y in pts[::20]:
        p = np.array([x, y, 0])
        assert np.linalg.norm(p - nodes[1]) - np.linalg.norm(p - nodes[0]) == pytest.approx(-500)


def test_xcorr_finds_a_fractional_delay():
    rng = np.random.default_rng(1)
    rate = 1e6
    spec = tdoa.band_noise_spectrum(1 << 15, rate, 1e5, 4e5, rng)
    a = np.fft.ifft(spec)
    b = np.fft.ifft(tdoa.fractional_delay_spectrum(spec, rate, 12.3e-6))
    d, q = tdoa.xcorr_delay(a, b, rate)
    assert d == pytest.approx(12.3e-6, abs=0.03e-6) and q > 10
    d2, _ = tdoa.xcorr_delay(a, b, rate, max_lag=50e-6, phat=True)
    assert d2 == pytest.approx(12.3e-6, abs=0.05e-6)
    assert tdoa.segment_delays(a, b * 0, rate, segment=0.004) is None


def test_bandpass_moves_the_band_to_zero():
    rate = 1e6
    t = np.arange(5000) / rate  # both tones on FFT bins
    x = np.exp(2j * np.pi * 2e5 * t) + np.exp(-2j * np.pi * 3e5 * t)
    y = tdoa.bandpass(x, rate, 2e5, 5e4)
    assert np.allclose(np.abs(y), 1, atol=0.05)
    assert abs(np.angle(np.mean(y[1:] * np.conj(y[:-1])))) < 1e-3


# --------------------------------------------------------------------- TDOA


def test_simulated_tdoa_finds_the_target_and_node_offsets(setup):
    offsets = {"pi-north": 12.5e-6, "pi-east": -30e-6, "pi-west": 4e-6}
    caps = tdoa.simulate(setup, seconds=0.2, snr_db=0, offsets_s=offsets)
    res = tdoa.locate(setup, caps, 2.4e6)
    names = [n.name for n in setup.nodes]
    out = res.to_dict(names, (47.012, 8.021, 450))
    assert out["error_m"] < 15
    # The recording that starts late sees the signal early: offset = -start.
    for name, start in offsets.items():
        assert out["delays"][name]["offset"] == pytest.approx(-start, abs=0.1e-6)
    svg = tdoa.svg(res, names, setup, (47.012, 8.021, 450))
    assert svg.startswith("<svg") and "dab (reference)" in svg and "polyline" in svg
    gj = tdoa.geojson(res, names)
    kinds = [f["properties"]["kind"] for f in gj["features"]]
    assert kinds.count("node") == 4 and kinds.count("hyperbola") == 3 and "fix" in kinds


def test_locate_needs_target_nodes_and_signal(setup):
    caps = tdoa.simulate(setup, seconds=0.1)
    with pytest.raises(ValueError, match="recordings found for 2"):
        tdoa.locate(setup, {k: caps[k] for k in list(caps)[:2]}, 2.4e6)
    quiet = dict(caps)
    quiet["pi-east"] = np.zeros_like(caps["pi-east"])
    with pytest.raises(ValueError, match="not found in the recording of pi-east"):
        tdoa.locate(setup, quiet, 2.4e6)
    with pytest.raises(ValueError, match="no reference named"):
        tdoa.locate(setup, caps, 2.4e6, reference="nope")
    setup.target = None
    with pytest.raises(ValueError, match="no \\[target\\]"):
        tdoa.locate(setup, caps, 2.4e6)
    with pytest.raises(ValueError, match="simulation needs"):
        tdoa.simulate(setup)


def test_setup_file_errors(tmp_path):
    p = tmp_path / "n.toml"
    p.write_text("[nodes.a]\nlat = 1\nlon = 2\n")
    with pytest.raises(ValueError, match="at least 3 nodes"):
        tdoa.load_setup(p)
    p.write_text("[nodes.a]\nlat = 1\n[nodes.b]\nlat=1\nlon=1\n[nodes.c]\nlat=1\nlon=1\n")
    with pytest.raises(ValueError, match="a: missing lon"):
        tdoa.load_setup(p)


def test_tdoa_command_line(nodes_file, tmp_path, capsys):
    folder = tmp_path / "run"
    main(["tdoa", "simulate", str(nodes_file), str(folder), "--snr", "5"])
    assert last_json(capsys)["nodes"] == ["pc", "pi-north", "pi-east", "pi-west"]
    meta = json.loads((folder / "pc.sigmf-meta").read_text())
    assert meta["global"]["sdrbox:node"] == "pc"
    main(["tdoa", "locate", str(nodes_file), str(folder)])
    out = last_json(capsys)
    assert out["error_m"] < 20 and (folder / "tdoa.svg").exists()
    assert json.loads((folder / "tdoa.geojson").read_text())["type"] == "FeatureCollection"
    with pytest.raises(SystemExit, match=r"no <node>\.sigmf-meta"):
        main(["tdoa", "locate", str(nodes_file), str(tmp_path)])


class FakeSoapy:
    SOAPY_SDR_RX = 1
    SOAPY_SDR_CF32 = "CF32"
    SOAPY_SDR_TIMEOUT = -1
    SOAPY_SDR_OVERFLOW = -4

    def __init__(self, fail=None):
        self.opened = []
        self.fail = fail

    def Device(self, spec):
        self.opened.append(spec)
        dev = SimpleNamespace(spec=spec, reads=0)
        dev.setSampleRate = dev.setFrequency = dev.setGain = dev.setGainMode = lambda *a: None
        dev.hasGainMode = lambda *a: True
        dev.listGains = lambda *a: ["LNA", "AMP", "VGA"]
        dev.setupStream = lambda *a: "s"
        dev.activateStream = dev.deactivateStream = dev.closeStream = lambda *a: None

        def read(st, bufs, n, timeoutUs=0):
            dev.reads += 1
            if self.fail and self.fail in spec:
                return SimpleNamespace(ret=self.SOAPY_SDR_OVERFLOW)
            if dev.reads == 1:
                return SimpleNamespace(ret=self.SOAPY_SDR_TIMEOUT)
            k = min(n, 1000)
            bufs[0][:k] = 0.5
            return SimpleNamespace(ret=k)

        dev.readStream = read
        return dev


def test_capture_all_records_every_radio():
    fake = FakeSoapy()
    out, start = tdoa.capture_all(
        {"a": "driver=x", "b": "driver=y"}, 1e8, 1e4, 0.5, gain=10, soapy=fake
    )
    assert start > 1e9
    assert set(out) == {"a", "b"} and len(out["a"]) == 5000 and np.all(out["b"] == 0.5)
    with pytest.raises(RuntimeError, match="b: dropped samples"):
        tdoa.capture_all({"a": "driver=x", "b": "driver=y"}, 1e8, 1e4, 0.1, soapy=FakeSoapy("y"))


@pytest.mark.parametrize(
    "failure", ["setup", "activate", "read", "exit", "oversized", "zero", "stop", "stop-code"]
)
def test_a_failed_radio_cannot_contribute_zero_padding_to_a_fix(failure):
    closed, stopped = [], []

    class Failed(FakeSoapy):
        def Device(self, spec):
            dev = super().Device(spec)
            dev.closeStream = lambda _: closed.append(spec)

            def stop(_):
                stopped.append(spec)
                if spec == "driver=y" and failure == "stop":
                    raise RuntimeError("stop failed")
                return -2 if spec == "driver=y" and failure == "stop-code" else 0

            dev.deactivateStream = stop
            if spec == "driver=y":
                if failure == "setup":
                    raise RuntimeError("setup failed")
                if failure == "activate":
                    dev.activateStream = lambda _: -2
                original = dev.readStream

                def read(st, bufs, n, timeoutUs):
                    if failure == "exit":
                        raise SystemExit
                    if failure == "zero" and dev.reads < tdoa.MAX_SILENT:
                        dev.reads += 1
                        return SimpleNamespace(ret=0)
                    if failure == "oversized":
                        return SimpleNamespace(ret=n + 1)
                    if failure == "read" and dev.reads == 2:
                        raise RuntimeError("USB disconnected")
                    return original(st, bufs, n, timeoutUs)

                dev.readStream = read
            return dev

    with pytest.raises(RuntimeError, match="setup failed" if failure == "setup" else "b: "):
        tdoa.capture_all({"a": "driver=x", "b": "driver=y"}, 1e8, 1e4, 0.3, soapy=Failed())
    assert sorted(closed) == (["driver=x"] if failure == "setup" else ["driver=x", "driver=y"])
    expected = {"setup": [], "activate": ["driver=x"]}
    assert sorted(stopped) == expected.get(failure, ["driver=x", "driver=y"])


def test_capture_command_writes_one_recording_per_node(nodes_file, tmp_path, monkeypatch, capsys):
    fake = FakeSoapy()
    real = tdoa.capture_all
    monkeypatch.setattr(
        tdoa,
        "capture_all",
        lambda specs, f, r, s, g=None, start_at=None: real(
            specs, f, r, s, g, soapy=fake, start_at=start_at
        ),
    )
    main(["tdoa", "capture", str(nodes_file), str(tmp_path / "c"), "194.064M", "--rate", "10k"])
    assert last_json(capsys)["event"] == "tdoa_capture"
    assert "driver=remote,remote=tcp://10.0.0.2:55132" in fake.opened
    assert "driver=rtlsdr,serial=00000001" in fake.opened
    assert len(sigmf_io.read_samples(tmp_path / "c" / "pi-west.sigmf-meta")) == 10_000


def test_capture_only_some_nodes_in_ci8(nodes_file, tmp_path, monkeypatch, capsys):
    fake = FakeSoapy()
    real = tdoa.capture_all
    monkeypatch.setattr(
        tdoa,
        "capture_all",
        lambda specs, f, r, s, g=None, start_at=None: real(
            specs, f, r, s, g, soapy=fake, start_at=start_at
        ),
    )
    folder = tmp_path / "c"
    main(
        [
            "tdoa",
            "capture",
            str(nodes_file),
            str(folder),
            "194.064M",
            "--rate",
            "10k",
            "--only",
            "pc",
            "--format",
            "ci8",
            "--start-at",
            "1",
        ]
    )
    assert last_json(capsys)["nodes"] == ["pc"]
    assert (folder / "pc.sigmf-data").stat().st_size == 20_000  # 2 bytes a sample
    assert sigmf_io.read_samples(folder / "pc.sigmf-meta")[5] == pytest.approx(0.5, abs=0.01)
    with pytest.raises(SystemExit, match="no node named nowhere"):
        main(["tdoa", "capture", str(nodes_file), str(folder), "1M", "--only", "nowhere"])


def test_record_one_radio_at_an_agreed_time(tmp_path, monkeypatch, capsys):
    fake = FakeSoapy()
    real = tdoa.capture_all
    seen = {}

    def capture(specs, f, r, s, g=None, start_at=None):
        seen["start_at"] = start_at
        return real(specs, f, r, s, g, soapy=fake, start_at=start_at)

    monkeypatch.setattr(tdoa, "capture_all", capture)
    import time as _time

    at = _time.time() + 0.05
    main(
        [
            "tdoa",
            "record",
            "rtlsdr:serial=00000002",
            str(tmp_path),
            "194.064M",
            "--node",
            "pi-north",
            "--rate",
            "10k",
            "--seconds",
            "0.2",
            "--start-at",
            str(at),
        ]
    )
    out = last_json(capsys)
    assert out["event"] == "tdoa_record" and out["node"] == "pi-north"
    assert 0 <= out["late_s"] < 0.5 and seen["start_at"] == at
    meta = json.loads((tmp_path / "pi-north.sigmf-meta").read_text())
    assert meta["global"]["core:datatype"] == "ci16_le"
    assert meta["global"]["sdrbox:start_epoch"] >= at
    assert fake.opened == ["driver=rtlsdr,serial=00000002"]
    with pytest.raises(SystemExit, match="in the past"):
        main(["tdoa", "record", "driver=x", str(tmp_path), "1M", "--node", "a", "--start-at", "5"])


def test_wait_until_sleeps_to_the_agreed_time():
    now = [100.0]
    naps = []

    def sleep(dt):
        naps.append(dt)
        now[0] += dt

    tdoa.wait_until(101.0, clock=lambda: now[0], sleep=sleep)
    assert now[0] >= 101.0 and naps[0] == pytest.approx(0.98)
    tdoa.wait_until(None, clock=lambda: 1 / 0)  # no start time: returns at once


def test_write_samples_integer_formats(tmp_path):
    x = (np.array([0.5, -1.2, 0.0]) + 1j * np.array([-0.25, 0.1, 1.0])).astype(np.complex64)
    sigmf_io.write_samples(tmp_path / "a", x, 1e6, 1e8, datatype="ci16_le")
    back = sigmf_io.read_samples(tmp_path / "a")
    assert back[0] == pytest.approx(0.5 - 0.25j, abs=1e-4) and back[1].real == pytest.approx(
        -1, abs=1e-4
    )
    with pytest.raises(ValueError, match="cannot write"):
        sigmf_io.write_samples(tmp_path / "b", x, 1e6, 1e8, datatype="cu8")


def test_locate_lines_up_nodes_that_started_tens_of_ms_apart(nodes_file, tmp_path, capsys):
    setup = tdoa.load_setup(nodes_file)
    offsets = {"pi-north": 0.031, "pi-east": -0.022, "pi-west": 0.012}
    caps = tdoa.simulate(setup, seconds=0.4, snr_db=0, offsets_s=offsets)
    with pytest.raises(ValueError, match="target not found"):
        tdoa.locate(setup, caps, 2.4e6)
    result = tdoa.locate(setup, caps, 2.4e6, max_offset=0.05)
    truth = (setup.target.lat, setup.target.lon, setup.target.alt)
    assert result.to_dict([n.name for n in setup.nodes], truth)["error_m"] < 20
    assert result.delays["pi-north"]["coarse_shift"] == pytest.approx(
        -0.031 * 2.4e6, abs=100
    )  # + path difference
    folder = tmp_path / "s"
    for name, x in caps.items():
        sigmf_io.write_samples(folder / name, x, 2.4e6, 194.064e6, extra={"sdrbox:truth": truth})
    main(["tdoa", "locate", str(nodes_file), str(folder), "--max-offset", "0.05"])
    assert last_json(capsys)["error_m"] < 20


def test_coarse_shift_refuses_recordings_that_do_not_overlap():
    rng = np.random.default_rng(1)
    a = (rng.normal(size=20000) + 1j * rng.normal(size=20000)).astype(np.complex64)
    b = (rng.normal(size=20000) + 1j * rng.normal(size=20000)).astype(np.complex64)
    with pytest.raises(ValueError, match="do not overlap"):
        tdoa.coarse_shift(a, b, 1e5, 0.05)
    x, y = tdoa._overlap(a, a, -5)
    assert len(x) == len(y) == 19995


# --------------------------------------------------------------------- Mode S


def test_mode_s_reference_frames():
    even = bytes.fromhex("8D40621D58C382D690C8AC2863A7")
    odd = bytes.fromhex("8D40621D58C386435CC412692AD6")
    assert modes.crc_ok(even) and modes.crc_ok(odd)
    assert not modes.crc_ok(even[:-1] + b"\x00")
    assert modes.icao(even) == "40621D" and modes.typecode(even) == 11
    assert modes.altitude_ft(even) == 38000
    assert modes.cpr_global(modes.cpr(even), modes.cpr(odd), False) == pytest.approx(
        (52.2572, 3.91937), abs=1e-4
    )
    assert modes.cpr_global(modes.cpr(even), modes.cpr(odd), True)[0] == pytest.approx(
        52.26578, abs=1e-4
    )
    assert modes.encode_position(0x40621D, 52.2572, 3.91937, 38000, 0) == even
    assert modes.nl(0) == 59 and modes.nl(87) == 2 and modes.nl(88) == 1


def test_gillham_altitude_is_not_decoded():
    msg = bytearray(modes.encode_position(0xABCDEF, 47, 8, 10000, 0))
    msg[5] &= ~0x01  # clear the Q bit (bit 48 of the frame)
    assert modes.altitude_ft(bytes(msg)) is None


def test_tracker_global_then_local_and_bad_reference():
    tr = modes.Tracker()
    a = modes.encode_position(0x123456, 47.10, 8.10, 5000, 0)
    b = modes.encode_position(0x123456, 47.11, 8.11, 5000, 1)
    assert tr.update(a, 0.0) is None
    assert tr.update(b, 0.5) == pytest.approx((47.11, 8.11), abs=1e-4)
    c = modes.encode_position(0x123456, 47.12, 8.12, 5000, 0)
    assert tr.update(c, 1.0) == pytest.approx((47.12, 8.12), abs=1e-4)


def test_beast_round_trip_with_escapes_and_junk():
    frames = [
        modes.BeastFrame(0x1A1A00001A1A, 0x1A, bytes.fromhex("8D40621D58C382D690C8AC2863A7")),
        modes.BeastFrame(123, 50, bytes.fromhex("5D4CA2D4A8A9DE")),
        modes.BeastFrame(9, 1, b"\x1a\x01"),
    ]
    stream = b"\x1a\x99junk" + b"".join(modes.beast_encode(f) for f in frames)
    dec = modes.BeastDecoder()
    got = []
    for i in range(0, len(stream), 5):
        got += dec.feed(stream[i : i + 5])
    assert got == frames
    assert frames[0].seconds == pytest.approx(0x1A1A00001A1A / 12e6)
    # A frame cut by the start of another (unescaped 0x1a) is dropped.
    cut = modes.beast_encode(frames[1])[:6] + modes.beast_encode(frames[0])
    assert modes.BeastDecoder().feed(cut) == [frames[0]]


# ------------------------------------------------------------- ADS-B clock sync


def test_adsb_sync_recovers_clocks_and_validates(setup):
    heard, truth = mlat.simulate(setup, seconds=30, aircraft=8, radius_km=(0, 15))
    rep = mlat.analyse(heard, setup)
    for name, (offset, drift) in truth.items():
        c = rep.clocks[name]
        assert c.offset_s == pytest.approx(offset, abs=200e-9)  # 12 MHz ticks: 83 ns
        assert c.drift_ppm == pytest.approx(drift, abs=0.02)
        if name != "pc":
            assert 60 < c.rms_ns < 200  # 80 ns jitter on both ends
    d = rep.to_dict()
    assert d["validation"]["fixes"] > 50 and d["validation"]["median_m"] < 400
    assert d["validation"]["by_range"][0]["from_km"] == 0
    md = rep.markdown()
    assert "| pi-east |" in md and "Held-out aircraft" in md and "Aircraft distance" in md


def test_adsb_sync_errors_and_files(setup, tmp_path):
    with pytest.raises(ValueError, match="no position frame"):
        mlat.analyse([], setup)
    heard, _ = mlat.simulate(setup, seconds=4, aircraft=2)
    with pytest.raises(ValueError, match="no node named"):
        mlat.analyse(heard, setup, reference="nope")
    path = tmp_path / "f.jsonl"
    mlat.save(heard, path)
    back = mlat.load(path)
    assert [(h.node, h.ticks, h.msg) for h in back] == [(h.node, h.ticks, h.msg) for h in heard]
    assert back[0].host_time == pytest.approx(heard[0].host_time, abs=1e-6)
    two = [h for h in heard if h.node in ("pc", "pi-east")]
    rep = mlat.analyse(two, setup)
    assert rep.to_dict()["validation"]["fixes"] == 0
    assert "needs frames heard by 3 nodes" in rep.markdown()


def test_adsb_record_reads_beast_sockets():
    frame = modes.encode_position(0xABCDEF, 47.0, 8.0, 9000, 0)
    other = bytes.fromhex("5D4CA2D4A8A9DE")
    payload = modes.beast_encode(modes.BeastFrame(1200, 9, frame)) + modes.beast_encode(
        modes.BeastFrame(5, 1, other)
    )

    class Sock:
        def __init__(self, data):
            self.chunks = [data]

        def setblocking(self, flag):
            pass

        def fileno(self):
            import socket

            # A socket pair, not os.pipe(): select() on Windows takes sockets only.
            if not hasattr(self, "_r"):
                self._r, self._w = socket.socketpair()
                self._w.send(b"x")
            return self._r.fileno()

        def recv(self, n):
            return self.chunks.pop(0) if self.chunks else b"x" * 0

        def close(self):
            self._r.close()
            self._w.close()

    socks = {}

    def connect(addr, timeout):
        socks[addr] = Sock(payload)
        return socks[addr]

    with pytest.raises(ConnectionError, match="closed"):
        mlat.record({"a": "h:1", "b": "h:2"}, 2.0, connect=connect)
    assert set(socks) == {("h", 1), ("h", 2)}


def test_adsb_command_line(nodes_file, tmp_path, capsys):
    f = tmp_path / "frames.jsonl"
    main(["adsb-sync", "simulate", str(nodes_file), str(f), "--seconds", "20", "--aircraft", "6"])
    assert last_json(capsys)["frames"] > 500
    main(["adsb-sync", "analyse", str(nodes_file), str(f)])
    assert last_json(capsys)["clocks"]["pi-west"]["count"] > 50
    main(["adsb-sync", "analyse", str(nodes_file), str(f), "--markdown"])
    assert "ADS-B clock sync against pc" in capsys.readouterr().out
    bad = tmp_path / "nobeast.toml"
    bad.write_text(NODES.replace('beast = "127.0.0.1:30008"\n', ""))
    with pytest.raises(SystemExit, match="pi-west has no beast"):
        main(["adsb-sync", "record", str(bad), str(f), "--seconds", "1"])


# ------------------------------------------------------------------- DAB+ ppm


@pytest.mark.parametrize("ppm,snr", [(0.0, 10), (2.5, 3), (-31.7, 10), (80.0, 5)])
def test_dab_finds_the_clock_error_twice(ppm, snr):
    x = dabcal.synthesize(0.5, 227.36e6, ppm, snr_db=snr)
    r = dabcal.measure(x, 227.36e6)
    assert r.ppm == pytest.approx(ppm, abs=0.05)
    assert r.ppm_timing == pytest.approx(ppm, abs=0.3)
    assert r.agree and r.frames >= 4 and r.quality > 0.4


def test_dab_needs_dab():
    noise = (np.random.default_rng(2).normal(size=500_000) * (1 + 0j)).astype(np.complex64)
    r = dabcal.measure(noise, 227.36e6)
    assert r.ppm is None and r.quality < 0.15
    assert r.to_dict()["ppm"] is None
    assert dabcal.scan_score(noise) < 0.15 < dabcal.scan_score(dabcal.synthesize(0.15, 2e8))
    assert dabcal.scan_score(noise[:100]) == 0.0
    with pytest.raises(ValueError, match=r"2\.048 MS/s"):
        dabcal.measure(noise, 227.36e6, rate=2.4e6)
    assert dabcal.channel_hz("12c") == 227.36e6 and dabcal.channel_hz("200M") == 200e6


def test_dab_scan_rejects_a_strong_tone_and_bounds_correlation(monkeypatch):
    # A CW signal can give almost perfect prefix correlation at every offset.
    tone = np.exp(2j * np.pi * np.arange(500_000) / 16).astype(np.complex64)
    assert dabcal.scan_score(tone) == 0
    assert dabcal.measure(tone, 227.36e6).ppm is None
    sizes = []
    original = dabcal.cp_metric

    def tracked(x):
        sizes.append(len(x))
        return original(x)

    monkeypatch.setattr(dabcal, "cp_metric", tracked)
    x = dabcal.synthesize(0.5, 227.36e6, 5.2)
    assert dabcal.measure(x, 227.36e6).ppm == pytest.approx(5.2, abs=0.05)
    assert len(sizes) >= 4 and max(sizes) <= dabcal.FRAME + 40


@pytest.mark.parametrize("ppm", [0.0, -12.7])
def test_dab_measures_through_a_dc_spike(ppm):
    # A zero-IF radio adds DC at the centre, where DAB has no carrier. On a
    # HackRF it was 2.5 times the ensemble and drifted a little.
    x = dabcal.synthesize(0.5, 211.648e6, ppm)
    rms = np.sqrt(np.mean(np.abs(x) ** 2))
    spike = rms * (0.75 - 2.4j) * np.linspace(1, 1.1, len(x))
    x = (x + spike).astype(np.complex64)
    assert dabcal.scan_score(x[: int(0.15 * dabcal.RATE)]) > 0.5
    r = dabcal.measure(x, 211.648e6)
    assert r.ppm == pytest.approx(ppm, abs=0.05)
    assert r.ppm_timing == pytest.approx(ppm, abs=0.3)
    assert r.agree and r.frames >= 4 and r.quality > 0.8 and not r.tone


def _two_transmitters(seconds, ppm, switch, delay=150):
    """The stronger of two network transmitters changes `switch` of the way in."""
    x = dabcal.synthesize(seconds, 223.936e6, ppm, snr_db=25)
    late = np.concatenate([np.zeros(delay, x.dtype), x[:-delay]])
    cut = int(switch * len(x))
    first, then = x + 0.5 * late, 0.5 * x + late
    return np.concatenate([first[:cut], then[cut:]]).astype(np.complex64)


@pytest.mark.parametrize("ppm,switch", [(0.0, 0.7), (0.0, 0.3), (-12.7, 0.7), (30.0, 0.6)])
def test_dab_timing_survives_a_jump_between_two_transmitters(ppm, switch):
    r = dabcal.measure(_two_transmitters(3.0, ppm, switch), 223.936e6)
    assert r.ppm == pytest.approx(ppm, abs=0.05)
    assert r.ppm_timing == pytest.approx(ppm, abs=0.05)
    assert r.agree and 0 < r.jumped < r.frames / 2


def test_dab_without_a_main_transmitter_gives_no_value():
    x = dabcal.synthesize(3.0, 223.936e6, 0.0, snr_db=25)
    parts = []
    # Five paths take turns, so no arrival time covers enough of the frames.
    for i in range(30):
        delay = 40 * (i % 5)
        late = np.concatenate([np.zeros(delay, x.dtype), x[: len(x) - delay]])
        parts.append(late[i * len(x) // 30 : (i + 1) * len(x) // 30])
    r = dabcal.measure(np.concatenate(parts), 223.936e6)
    assert r.ppm is None and r.agree is None and r.jumped > 0
    assert r.to_dict()["jumped"] == r.jumped


def test_dab_uncertain_timing_never_agrees():
    # The limit once widened with the uncertainty, so several ppm "agreed".
    assert dabcal.agreement(0.117, 0.002, 0.002)
    assert not dabcal.agreement(0.3, 0.0, 0.002)
    assert not dabcal.agreement(-4.445, -5.534, 0.555)


def test_dab_prefers_precise_timing_over_the_tuner_offset():
    """A tuner that cannot set the channel exactly shifts the carrier only (#210)."""
    x = dabcal.synthesize(3.0, 223.936e6, 1.0, snr_db=25)
    shifted = x * np.exp(-2j * np.pi * 26 * np.arange(len(x)) / dabcal.RATE)
    r = dabcal.measure(shifted.astype(np.complex64), 223.936e6)
    assert r.ppm_carrier == pytest.approx(1.0 + 26 / 223.936, abs=0.02)
    assert r.ppm == r.ppm_timing == pytest.approx(1.0, abs=0.02)
    # A short recording has too few frames to rely on the timing.
    short = dabcal.measure(shifted[: int(0.5 * dabcal.RATE)].astype(np.complex64), 223.936e6)
    assert short.ppm == short.ppm_carrier


def test_dab_tells_a_tone_from_an_empty_channel():
    noise = np.random.default_rng(3).normal(0, 0.05, (2, 500_000))
    noise = (noise[0] + 1j * noise[1]).astype(np.complex64)
    tone = np.exp(2j * np.pi * np.arange(len(noise)) / 16).astype(np.complex64)
    # An ensemble under a strong tone is not measured either.
    covered = dabcal.synthesize(0.5, 211.648e6)[: len(tone)] + tone
    for x, is_tone in ((noise, False), (noise + (0.3 - 1j), False), (noise + tone, True)):
        assert dabcal.scan_score(x) < 0.15
        r = dabcal.measure(x, 211.648e6)
        assert r.ppm is None and r.to_dict()["tone"] is is_tone
    assert dabcal.measure(covered, 211.648e6).to_dict()["tone"] is True


def _tone(count, hz, level):
    return (level * np.exp(2j * np.pi * hz * np.arange(count) / dabcal.RATE)).astype(np.complex64)


def test_a_weak_tone_in_noise_is_no_ensemble():
    """Harmonics of a 10 MHz clock scored up to 0.39 on empty channels (#301)."""
    noise = np.random.default_rng(3).normal(0, 0.5**0.5, (2, 500_000))
    noise = (noise[0] + 1j * noise[1]).astype(np.complex64)
    for level in (0.3, 0.5, 0.8):
        x = noise + _tone(len(noise), 64_012, level)
        assert dabcal.scan_score(x) < 0.12
        r = dabcal.measure(x, 209.936e6)
        assert r.ppm is None and not r.usable and not r.tone
        assert r.to_dict()["tone_hz"] == pytest.approx(210.000012e6, abs=10)
    assert dabcal.measure(noise, 209.936e6).tone_hz is None
    # A weak ensemble keeps its score.
    assert dabcal.scan_score(dabcal.synthesize(0.15, 209.936e6, snr_db=-3)) > 0.25


def test_a_tone_inside_an_ensemble_does_not_pull_the_carrier():
    x = dabcal.synthesize(1.0, 209.936e6, 1.0, snr_db=15)
    r = dabcal.measure(x + _tone(len(x), 64_012, 0.15), 209.936e6)
    assert r.ppm_carrier == pytest.approx(1.0, abs=0.01)  # it read 0.64
    assert r.agree and r.quality > 0.5 and r.tone_hz is None


@pytest.mark.parametrize("good", ["10B", None])
def test_dab_scan_measures_the_next_channel(monkeypatch, capsys, good):
    """The best score is not always a channel with a usable timing (#301)."""
    asked = []
    scores = {"5C": 0.1, "7B": 0.39, "13A": 0.26, "10B": 0.2, "8C": 0.16}
    monkeypatch.setattr(dabcal, "scan_score", lambda x: scores[x])
    names = {dabcal.channel_hz(ch): ch for ch in scores}
    monkeypatch.setattr(dabcal, "synthesize", lambda secs, freq, *a, **k: names[freq])

    def measure(channel, freq):
        asked.append(channel)
        err = 0.01 if channel == good else 100.0
        return dabcal.DabResult(freq, 1.0, 1.0, 1.0, 0.0, 9, 9, 0.1, err, scores[channel], True)

    monkeypatch.setattr(dabcal, "measure", measure)
    main(["calibrate", "dab", "simulate", "--scan", "--only", ",".join(scores)])
    out = last_json(capsys)
    assert asked == ["7B", "13A", "10B"]  # by score, at most three, never below the limit
    assert out["channel"] == (good or "7B")
    assert out["passed_over"] == (["7B", "13A"] if good else ["13A", "10B"])
    asked.clear()
    monkeypatch.setattr(dabcal, "SCAN_BUDGET", -1)
    main(["calibrate", "dab", "simulate", "--scan", "--only", ",".join(scores)])
    assert asked == ["7B"]


@pytest.mark.parametrize(
    ("stats", "reason"),
    [({"overflows": 1}, "discontinuous"), ({"rate_configured": 2.4e6}, "sample rate")],
)
def test_dab_radio_settings_and_dropped_samples(monkeypatch, stats, reason):
    from sdrdsp import bench

    def stream(driver, freq, rate, gain, settings, secs, keep):
        assert settings["biastee"] == "true"
        assert keep == int(2 * dabcal.RATE)
        return bench.StreamStats(**stats), np.zeros(0, np.complex64)

    monkeypatch.setattr(bench, "stream_soapy", stream)
    with pytest.raises(SystemExit, match=reason):
        main(
            [
                "calibrate",
                "dab",
                "rtlsdr:serial=123",
                "12C",
                "--seconds",
                "2",
                "--setting",
                "biastee=true",
            ]
        )


@pytest.mark.parametrize("at", [0.3, 0.8, 1.2, 1.5, 1.9, 2.6])
@pytest.mark.parametrize("missing", [0.002, 0.0065])
def test_a_gap_in_a_dab_capture_never_passes_for_a_clock_error(at, missing):
    x = dabcal.synthesize(3.0, 227.36e6, 3.0, seed=1)
    cut = int(at * dabcal.RATE)
    r = dabcal.measure(np.concatenate([x[:cut], x[cut + int(missing * dabcal.RATE) :]]), 227.36e6)
    assert not r.usable or (r.ppm == pytest.approx(3.0, abs=0.02) and r.jumped)


@pytest.mark.parametrize("bad", [0, 1, 2])
def test_a_dab_capture_that_a_quiet_gap_spoiled_is_taken_again(monkeypatch, capsys, bad):
    from sdrdsp import bench

    iq = dabcal.synthesize(3.0, 227.36e6, 1.3)
    taken = []

    def stream(driver, freq, rate, gain, settings, secs, keep):
        taken.append(freq)
        x, gone = iq[:keep], 0.0
        if len(taken) <= bad:
            cut, gone = keep // 2, 0.0065
            x = np.concatenate([x[:cut], x[cut + int(gone * rate) :]])
        stats = bench.StreamStats(samples=len(x), elapsed=secs, rate_configured=rate, lost_s=gone)
        return stats, x

    monkeypatch.setattr(bench, "stream_soapy", stream)
    monkeypatch.setattr(dabcal.DabResult, "usable", property(lambda r: r.jumped == 0))
    main(["calibrate", "dab", "rtlsdr", "12C", "--seconds", "3"])
    err, out = (got := capsys.readouterr()).err, json.loads(got.out.splitlines()[-1])
    assert len(taken) == min(bad, 1) + 1
    assert out.get("lost_s") == (0.0065 if bad == 2 else None)
    assert err.count("6.5 ms of signal missing") == bad and ("measuring again" in err) == (bad > 0)
    if bad < 2:
        assert out["ppm"] == pytest.approx(1.3, abs=0.02)


@pytest.mark.parametrize(("level", "best"), [(0.0006, 68), (0.01, 48), (0.4, 30)])
@pytest.mark.parametrize("scan", [False, True])
def test_hackrf_dab_finds_a_usable_gain(monkeypatch, capsys, level, best, scan):
    # 8-bit samples with DC: a weak ensemble vanishes below one step at low
    # gain, a strong one clips at high gain. All three leave the amplifier off.
    from sdrdsp import bench

    iq = dabcal.synthesize(0.5, 211.648e6, 1.3) * 5  # unit power
    used = []

    def stream(driver, freq, rate, gain, settings, secs, keep):
        used.append(gain)
        x = iq[:keep] * level * 10 ** ((gain - 30) / 20) * (freq == 211.648e6) + (0.012 - 0.036j)
        x = np.clip(np.round(x.real * 128), -128, 127) + 1j * np.clip(
            np.round(x.imag * 128), -128, 127
        )
        stats = bench.StreamStats(samples=keep, elapsed=secs, rate_configured=rate)
        return stats, (x / 128).astype(np.complex64)

    monkeypatch.setattr(bench, "stream_soapy", stream)
    pick = ["--scan", "--only", "5C,10B"] if scan else ["10B"]
    main(["calibrate", "dab", "hackrf:serial=123", *pick, "--seconds", "0.5"])
    out = last_json(capsys)
    assert out["channel"] == "10B" and out["gain"] == used[-1] == best
    assert out["agree"] and out["ppm"] == pytest.approx(1.3, abs=0.05)
    main(["calibrate", "dab", "hackrf:serial=123", "10B", "--seconds", "0.5", "--gain", str(best)])
    assert last_json(capsys)["gain"] == used[-1] == best
    used.clear()
    with pytest.raises(SystemExit, match="no DAB ensemble"):
        main(["calibrate", "dab", "hackrf:serial=123", "--scan", "--only", "5C,5D"])
    assert used == [68, 68, 30, 30]


@pytest.mark.parametrize("cured", [True, False])
def test_a_hackrf_that_tunes_beside_its_frequency_is_put_right(monkeypatch, capsys, cured):
    """Issue 508: clock right, every frequency 850 Hz off, until its mixer is written again."""
    from sdrdsp import bench, hackrf

    beside, serials = {"hz": 850.0}, []

    def stream(args, freq, rate, gain, settings, seconds, keep=0):
        x = dabcal.synthesize(seconds, freq, 0.0, snr_db=20)
        x = x * np.exp(-2j * np.pi * beside["hz"] / rate * np.arange(len(x)))
        return SimpleNamespace(
            errors=0, overflows=0, timeouts=0, lost_s=0.0, rate_configured=rate, gain_stages=""
        ), x.astype(np.complex64)

    def restore(serial=None):
        serials.append(serial)
        if cured:
            beside["hz"] = 0.0
        return True

    monkeypatch.setattr(bench, "stream_soapy", stream)
    monkeypatch.setattr(hackrf, "restore_mixer", restore)
    args = ["calibrate", "dab", "hackrf:serial=abc", "12A", "--gain", "40", "--seconds", "2.2"]
    main(args)
    said = capsys.readouterr()
    out = json.loads(said.out)
    assert serials == ["abc"]  # once, whether it helps or not
    assert out["agree"] is cured and abs(out["ppm_timing"]) < 0.02
    assert out.get("mixer_restored", False) is cured
    assert ("written again" in said.err) is cured


def test_only_a_hackrf_beside_us_gets_its_mixer_written(monkeypatch, capsys):
    from sdrdsp import bench, hackrf

    def stream(args, freq, rate, gain, settings, seconds, keep=0):
        x = dabcal.synthesize(seconds, freq, 0.0, snr_db=20)
        x = x * np.exp(-2j * np.pi * 850 / rate * np.arange(len(x)))
        return SimpleNamespace(
            errors=0, overflows=0, timeouts=0, lost_s=0.0, rate_configured=rate, gain_stages=""
        ), x.astype(np.complex64)

    monkeypatch.setattr(bench, "stream_soapy", stream)
    monkeypatch.setattr(hackrf, "restore_mixer", lambda *a: pytest.fail("not this radio"))
    for radio in ("rtlsdr:serial=1", "hackrf:remote=tcp://edge:55132,serial=abc"):
        args = ["calibrate", "dab", radio, "12A", "--gain", "40", "--seconds", "2.2"]
        main(args)
        assert json.loads(capsys.readouterr().out)["agree"] is False


@pytest.mark.parametrize(("native", "ppm"), [(2.5e6, -12.7), (3e6, 4.8)])
def test_airspy_dab_scan_and_measure_preserve_clock(monkeypatch, capsys, native, ppm):
    from sdrdsp import bench, devices

    signal = pytest.importorskip("scipy.signal")
    # Build the native IQ by Fourier interpolation, independent of the
    # polyphase conversion used by the capture path.
    iq = signal.resample(dabcal.synthesize(0.5, 227.36e6, ppm), int(native * 0.5))
    probes, captures = [], []

    def probe(driver):
        probes.append(driver)
        return native

    def stream(driver, freq, rate, gain, settings, secs, keep):
        assert driver == "driver=airspy,serial=123"
        assert rate == native and keep == int(native * secs)
        assert settings["biastee"] == "false"
        captures.append(freq)
        data = iq[:keep] if freq == 227.36e6 else np.zeros(keep, np.complex64)
        return bench.StreamStats(samples=keep, elapsed=secs, rate_configured=native), data

    monkeypatch.setattr(devices, "airspy_rate", probe)
    monkeypatch.setattr(bench, "stream_soapy", stream)
    main(
        [
            "calibrate", "dab", "airspy:serial=123", "--scan", "--only", "5C,12C",
            "--seconds", "0.5", "--setting", "biastee=false",
        ]
    )  # fmt: skip
    output = last_json(capsys)
    assert probes == ["driver=airspy,serial=123"]
    # The scan, the three gains on the channel it chose, the measurement.
    assert captures == [178.352e6, *[227.36e6] * 5]
    assert output["channel"] == "12C" and output["capture_rate"] == native
    assert output["agree"] and output["ppm"] == pytest.approx(ppm, abs=0.05)
    assert output["ppm_timing"] == pytest.approx(ppm, abs=0.3)


@pytest.mark.parametrize(("level", "best"), [(0.0005, 45), (1.0, 9)])
@pytest.mark.parametrize("scan", [False, True])
def test_airspy_dab_finds_a_usable_gain(monkeypatch, capsys, level, best, scan):
    # A real R2 received only noise on 10B at its default 15 dB, and the
    # ensemble with a quality of 0.89 at 45 dB. A strong one clips there.
    from sdrdsp import bench, devices, gainenv

    signal = pytest.importorskip("scipy.signal")
    iq = signal.resample(dabcal.synthesize(0.5, 211.648e6, 1.3) * 5, int(2.5e6 * 0.5))
    used = []

    def stream(driver, freq, rate, gain, settings, secs, keep):
        used.append(gain)
        total = gain if gain > 21 else sum(gainenv.airspy_stages(gain).values())
        x = iq[:keep] * level * 10 ** ((total - 30) / 20) * (freq == 211.648e6)
        x = np.clip(np.round(x.real * 2048), -2048, 2047) + 1j * np.clip(
            np.round(x.imag * 2048), -2048, 2047
        )
        stats = bench.StreamStats(samples=keep, elapsed=secs, rate_configured=rate)
        return stats, (x / 2048).astype(np.complex64)

    monkeypatch.setattr(devices, "airspy_rate", lambda _: 2.5e6)
    monkeypatch.setattr(bench, "stream_soapy", stream)
    pick = ["--scan", "--only", "5C,10B"] if scan else ["10B"]
    main(["calibrate", "dab", "airspy:serial=123", *pick, "--seconds", "0.5"])
    out = last_json(capsys)
    assert out["channel"] == "10B" and out["gain"] == used[-1] == best
    assert out["agree"] and out["ppm"] == pytest.approx(1.3, abs=0.05)


def test_airspy_dab_bounds_before_capture(monkeypatch):
    from sdrdsp import bench, devices

    args = ["calibrate", "dab", "airspy", "5C"]
    monkeypatch.setattr(devices, "airspy_rate", lambda _: pytest.fail("unexpected probe"))
    with pytest.raises(SystemExit, match="--seconds 10"):
        main([*args, "--seconds", "11"])
    for duration in ("nan", "0", "21"):
        with pytest.raises(SystemExit, match="positive duration"):
            main([*args, "--seconds", duration])
    with pytest.raises(SystemExit, match="number of channels"):
        main([*args, "--scan", "--only", "5C," * len(dabcal.CHANNELS) + "5C"])
    pytest.importorskip("scipy.signal")
    monkeypatch.setattr(devices, "airspy_rate", lambda _: 10e6)
    monkeypatch.setattr(bench, "stream_soapy", lambda *a, **kw: pytest.fail("unexpected capture"))
    with pytest.raises(SystemExit, match="advertised"):
        main(args)


def test_airspy_dab_missing_scipy_is_actionable(monkeypatch):
    import sys

    from sdrdsp import devices

    monkeypatch.setitem(sys.modules, "scipy.signal", None)
    monkeypatch.setattr(devices, "airspy_rate", lambda _: pytest.fail("unexpected probe"))
    with pytest.raises(SystemExit, match="Airspy DAB requires SciPy"):
        main(["calibrate", "dab", "airspy", "5C"])


@pytest.mark.parametrize(
    ("configured", "reason"),
    [(None, "sample rate"), (6e6, "sample rate"), (3e6, "too few")],
)
def test_airspy_dab_rejects_unverified_or_short_capture(monkeypatch, configured, reason):
    from sdrdsp import bench, devices

    pytest.importorskip("scipy.signal")
    monkeypatch.setattr(devices, "airspy_rate", lambda _: 3e6)

    def stream(*args, **kwargs):
        return bench.StreamStats(rate_configured=configured), np.zeros(0, np.complex64)

    monkeypatch.setattr(bench, "stream_soapy", stream)
    with pytest.raises(SystemExit, match=reason):
        main(["calibrate", "dab", "airspy", "5C"])


def test_dab_command_line(tmp_path, capsys):
    main(["calibrate", "dab", "simulate", "--only", "7D,12C", "--simulate-ppm", "1.7"])
    out = last_json(capsys)
    assert out["ppm"] == pytest.approx(1.7, abs=0.02) and set(out["scan"]) == {"7D", "12C"}
    x = dabcal.synthesize(0.4, 194.064e6, -3.0)
    sigmf_io.write_samples(tmp_path / "dab", x, dabcal.RATE, 194.064e6)
    main(["calibrate", "dab", f"file:{tmp_path / 'dab.sigmf-meta'}"])
    assert last_json(capsys)["ppm"] == pytest.approx(-3.0, abs=0.05)


def test_sigmf_samples_all_datatypes(tmp_path):
    raw = np.array([0, 255, 128, 127], np.uint8)
    raw.tofile(tmp_path / "u.sigmf-data")
    sigmf_io.write_meta(tmp_path / "u", "cu8", 1e6, 1e8)
    x = sigmf_io.read_samples(tmp_path / "u")
    assert x[0] == pytest.approx(-1 + 1j) and abs(x[1]) < 0.01
    np.array([-128, 64], np.int8).tofile(tmp_path / "i.sigmf-data")
    sigmf_io.write_meta(tmp_path / "i", "ci8", 1e6, 1e8)
    assert sigmf_io.read_samples(tmp_path / "i")[0] == pytest.approx(-1 + 0.5j)
    np.array([16384, -32768], "<i2").tofile(tmp_path / "s.sigmf-data")
    sigmf_io.write_meta(tmp_path / "s", "ci16_le", 1e6, 1e8)
    assert sigmf_io.read_samples(tmp_path / "s", 0, 1)[0] == pytest.approx(0.5 - 1j)


# ------------------------------------------------------------------ noise map


def test_noisemap_sweep_and_suggested_gain():
    bands = noisemap.parse_bands("430M:440M")
    rows = noisemap.sweep(
        lambda f, g, s: noisemap.simulated(f, 2.4e6, g, s, 1), bands, [0, 20, 50], 2.4e6, 0.02
    )
    assert [r["gain"] for r in rows] == [0, 20, 50]
    assert rows[0]["floor_db"] < rows[1]["floor_db"] < rows[2]["floor_db"]
    assert rows[2]["clip_pct"] > 1 and rows[0]["suggested_gain"] == 20
    assert len(noisemap.centres(430e6, 440e6, 2.4e6)) == 6
    for bad in ("144M", "146M:144M"):
        with pytest.raises(ValueError):
            noisemap.parse_bands(bad)
    assert noisemap.suggest_gain([{"gain": 0, "clip_pct": 5, "top_dbfs": 0}]) is None


def test_noisemap_analyse_counts_signals():
    rate = 1e6
    t = np.arange(65536) / rate
    rng = np.random.default_rng(0)
    x = 0.001 * (rng.normal(size=t.size) + 1j * rng.normal(size=t.size))
    x += 0.1 * np.exp(2j * np.pi * 1e5 * t) + 0.1 * np.exp(-2j * np.pi * 2e5 * t)
    a = noisemap.analyse(x.astype(np.complex64))
    assert a["signals"] == 2 and a["clip_pct"] == 0 and a["peak_db"] > a["floor_db"] + 30
    assert math.isfinite(a["top_dbfs"])


def test_noisemap_command_line(capsys):
    main(["noisemap", "simulate", "--bands", "144M:146M", "--gains", "0,30", "--antenna", "roof"])
    lines = [json.loads(ln) for ln in capsys.readouterr().out.splitlines()]
    assert len(lines) == 2 and lines[0]["antenna"] == "roof" and lines[0]["device"] == "simulate"


# ------------------------------------------------------------------ planning


def test_plan_spread_out_nodes_beat_one_site(nodes_file, tmp_path, capsys):
    main(
        [
            "tdoa",
            "plan",
            str(nodes_file),
            "--single-site",
            "30",
            "--out",
            str(tmp_path),
            "--cells",
            "41",
        ]
    )
    out = last_json(capsys)
    assert out["event"] == "tdoa_plan" and out["inside_1km"]["median_m"] < 30
    one = out["single_site"]
    assert one["antennas"] == 3 and one["baseline_m"]["min"] == pytest.approx(30, abs=0.1)
    assert one["inside_1km"]["median_m"] > 100 * out["inside_1km"]["median_m"]
    assert 5 < one["bearing_sigma_deg"] < 90  # a bearing, not a position
    assert (tmp_path / "plan-nodes.svg").read_text().startswith("<svg")
    assert "3 antennas 30 m apart" in (tmp_path / "plan-single-site.svg").read_text()
    assert [r["km"] for r in out["by_distance"]][:3] == [0.5, 1, 2]


def test_expected_error_scales_with_timing_noise():
    nodes = np.array([[0, 0, 0], [3000, 0, 0], [0, 3000, 0], [3000, 3000, 0]], float)
    p = np.array([[1500.0, 1500.0, 0.0]])
    e1 = tdoa.expected_error(nodes, p, 7.5)[0]
    assert tdoa.expected_error(nodes, p, 15.0)[0] == pytest.approx(2 * e1)
    line = np.array([[0, 0, 0], [1000, 0, 0], [2000, 0, 0]], float)
    assert tdoa.expected_error(line, np.array([[5000.0, 0, 0]]), 7.5)[0] > 1e4
    site = tdoa.single_site(np.zeros(3), 30.0)
    assert np.linalg.norm(site[0] - site[1]) == pytest.approx(30.0)
    assert tdoa.bearing_sigma_deg(site, 0.6) < tdoa.bearing_sigma_deg(site, 7.5)


def test_capture_all_refuses_a_rate_one_radio_would_ignore():
    # libairspy keeps 10 MS/s when asked for 2.4: that node's timing would be 4x off.
    specs = {"rtl": "driver=rtlsdr,serial=1", "spy": "driver=remote,remote:driver=airspy"}
    with pytest.raises(ValueError, match=r"spy: an Airspy.*2\.5M suits"):
        tdoa.capture_all(specs, 1e8, 2.4e6, 0.1)  # refused before Soapy is imported


@pytest.mark.parametrize("missing", [360, 2400])
def test_short_unreported_gap_in_the_common_signal_is_not_a_fix(setup, missing):
    # The missing samples are below the timestamp-free wall clock detector's 5 ms.
    rate = 2.4e6
    caps = tdoa.simulate(setup, seconds=0.2, snr_db=10)
    receiver = caps["pi-north"]
    cut = len(receiver) // 2 + 1200
    caps["pi-north"] = np.concatenate((receiver[:cut], receiver[cut + missing :]))
    with pytest.raises(ValueError, match="pc and pi-north: delay jumped"):
        tdoa.locate(setup, caps, rate, segment=0.02)


def test_a_single_bad_peak_or_smooth_relative_clock_drift_is_not_a_step():
    delays = [(k * 20e-6, 35) for k in range(7)]
    assert tdoa._delay_step(delays, 2.4e6, 0.05) == 0
    delays[4] = (0.001, 35)
    assert tdoa._delay_step(delays, 2.4e6, 0.05) == 0
    # A quiet interval between signals is not evidence for a step either.
    assert tdoa._delay_step([(0, 20)] * 2 + [(0, 0)] * 2 + [(0.001, 20)] * 3, 2.4e6, 0.05) == 0


@pytest.mark.parametrize("key", ["sdrbox:lost_s", "sdrbox:overflows"])
def test_reported_loss_prevents_using_file_for_a_fix(tmp_path, setup, key):
    sigmf_io.write_samples(tmp_path / "pc", np.zeros(32), 2.4e6, 145e6, extra={key: 1})
    with pytest.raises(ValueError, match=r"pc\.sigmf-meta: recording reports dropped samples"):
        tdoa._captures_in(tmp_path, setup)


def test_plan_cannot_locate_with_one_pair(nodes_file, capsys):
    pair = tdoa.single_site(np.zeros(3), 3.0, 2)
    points = np.array([[500, 300, 0], [-123, 456, 0]], float)
    assert np.isinf(tdoa.expected_error(pair, points, 7.5)).all()
    assert np.isinf(tdoa.bearing_sigma_deg(pair, 7.5))
    args = ["tdoa", "plan", str(nodes_file), "--single-site", "3"]
    with pytest.raises(SystemExit, match="bearing plan"):
        main([*args, "--antennas", "2"])
    main([*args, "--cells", "21"])
    assert "timing uncertainty" in last_json(capsys)["single_site"]["warning"]


@pytest.mark.parametrize(
    "option,value",
    [
        ("--cells", "1"),
        ("--cells", "402"),
        ("--sigma-ns", "0"),
        ("--single-site", "nan"),
        ("--radius-km", "inf"),
    ],
)
def test_plan_rejects_bad_geometry_before_writing(nodes_file, tmp_path, option, value):
    out = tmp_path / "plan"
    with pytest.raises(SystemExit, match="error"):
        main(["tdoa", "plan", str(nodes_file), option, value, "--out", str(out)])
    assert not out.exists()
