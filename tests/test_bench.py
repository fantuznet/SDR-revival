"""sdrdsp bench and the TX guard client: numpy and the standard library only."""

import io
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import bench, txguard

ROOT = Path(__file__).resolve().parent.parent


def tone(rate, n, off, amp=0.1, noise=-60.0, seed=3):
    rng = np.random.default_rng(seed)
    sigma = 10 ** (noise / 20) / np.sqrt(2)
    x = rng.normal(0, sigma, n) + 1j * rng.normal(0, sigma, n)
    return (x + amp * np.exp(2j * np.pi * off * np.arange(n) / rate)).astype(np.complex64)


def test_levels():
    assert bench.noise_dbfs(np.ones(100, np.complex64)) == 0.0
    assert bench.noise_dbfs(np.zeros(10, np.complex64)) == -200.0
    assert bench.noise_dbfs(np.zeros(0, np.complex64)) == -200.0
    assert bench.dc_dbfs(np.full(10, 0.1, np.complex64)) == pytest.approx(-20.0, abs=0.01)
    assert bench.dc_dbfs(np.zeros(0, np.complex64)) == -200.0


@pytest.mark.parametrize("off", [100_000.0, -37_123.4, 250_001.7])
def test_find_carrier_is_finer_than_a_bin(off):
    rate = 2.4e6
    x = tone(rate, 1 << 20, off)
    got, snr = bench.find_carrier(x, rate, off + 500, 5_000)
    assert got == pytest.approx(off, abs=0.5)  # one bin is 2.3 Hz
    assert snr > 40


def test_find_carrier_outside_the_spectrum():
    x = tone(1e6, 4096, 1000)
    assert bench.find_carrier(x, 1e6, 10e6, 100) is None


def test_ppm_sign_convention():
    # The synthesizer and sample clock both run fast for a positive ppm.
    assert bench.ppm_error(99_800.0, 100_000.0, 100e6) == pytest.approx(200e6 / 100_099_800)
    assert bench.ppm_error(100_100.0, 100_000.0, 100e6) == pytest.approx(-100e6 / 100_100_100)


@pytest.mark.parametrize("carrier", [2.5e6, 600e3])
def test_shared_clock_at_low_rf(carrier):
    tuned = carrier - 100e3
    actual = (carrier - tuned * 1.000020) / 1.000020
    assert bench.ppm_error(actual, 100e3, tuned) == pytest.approx(20.0)
    st, x = bench.stream_simulated(tuned, 1e6, 2, carrier=carrier, clock_ppm=20)
    out = bench.summarize("s", "s", tuned, 1e6, None, st, x, carrier)
    assert out["ppm"] == pytest.approx(20.0, abs=0.1)


def test_carrier_search_rejects_dc_and_unconfirmed_rates():
    # At 2.4 GHz the 50 ppm search reaches the zero-IF spike, 100 kHz away.
    n, rate = 65_536, 8e6
    carrier, tuned = 2.4e9, 2.4e9 - 100_000
    st = bench.StreamStats(samples=n, elapsed=n / rate, rate_configured=rate)

    def measured(x):
        return bench.summarize("d", "hackrf", tuned, rate, None, st, x, carrier)["ppm"]

    assert measured(np.ones(n, np.complex64)) is None
    assert measured(tone(rate, n, 500)) is None
    x = tone(rate, n, carrier / 1.000002 - tuned) + 1
    assert measured(x) == pytest.approx(2, abs=0.05)
    st.rate_configured = None
    assert measured(x) is None
    st.rate_configured = 10e6
    assert measured(x) is None
    st.rate_configured = rate
    st.elapsed *= 1.01
    assert measured(x) is None


@pytest.mark.parametrize("off", [95_000, 105_000])
def test_carrier_search_rejects_edge_maxima(off):
    x = tone(1_024_000, 65_536, off)
    assert bench.find_carrier(x, 1_024_000, 100_000, 5_000) is None


def test_simulated_stream_round_trip():
    st, x = bench.stream_simulated(433.82e6, 2e6, 1.0, carrier=433.92e6, clock_ppm=-3.3)
    out = bench.summarize("simulate", "simulate", 433.82e6, 2e6, None, st, x, 433.92e6)
    assert out["ppm"] == pytest.approx(-3.3, abs=0.02)
    assert out["rate_error_pct"] == 0.0 and out["overflows"] == 0
    assert out["carrier_snr_db"] > 40


def test_summary_without_carrier_or_samples():
    st = bench.StreamStats()
    out = bench.summarize("d", "rtlsdr", 1e8, 2.4e6, 30, st, np.zeros(0, np.complex64), 1e8)
    assert out["rate_measured"] == 0.0 and out["rate_error_pct"] is None
    assert out["ppm"] is None and out["carrier_offset_hz"] is None


def test_weak_carrier_gives_no_ppm():
    st, x = bench.stream_simulated(100e6, 1e6, 0.5)
    out = bench.summarize("s", "s", 100e6, 1e6, None, st, x, 100.1e6)
    assert out["carrier_snr_db"] < 10 and out["ppm"] is None


class FakeSoapy:
    """Just enough of SoapySDR's Python API for stream_soapy."""

    SOAPY_SDR_RX = 1
    SOAPY_SDR_CF32 = "CF32"
    SOAPY_SDR_TIMEOUT = -1
    SOAPY_SDR_OVERFLOW = -4

    def __init__(self, script, rate):
        self.script = list(script)
        self.rate = rate
        self.calls = []
        self.dev = None

    def Device(self, args):
        self.calls.append(("open", args))
        self.dev = self
        return self

    def writeSetting(self, k, v):
        self.calls.append(("setting", k, v))

    def setSampleRate(self, d, ch, r):
        self.calls.append(("rate", r))

    def getSampleRate(self, d, ch):
        return self.rate

    def setFrequency(self, d, ch, f):
        self.calls.append(("freq", f))

    def hasGainMode(self, d, ch):
        return True

    def setGainMode(self, d, ch, on):
        self.calls.append(("agc", on))

    def setGain(self, d, ch, g):
        self.calls.append(("gain", g))

    def setupStream(self, d, fmt):
        return "stream"

    def getStreamMTU(self, s):
        return 1024

    def activateStream(self, s):
        self.calls.append(("activate",))

    def deactivateStream(self, s):
        self.calls.append(("deactivate",))

    def closeStream(self, s):
        self.calls.append(("close",))

    def readStream(self, s, bufs, n, timeoutUs=0):
        import time

        ret = self.script.pop(0) if self.script else n
        if ret > 0:
            bufs[0][:ret] = 0.01
            time.sleep(ret / self.rate)
        return SimpleNamespace(ret=ret)


def test_stream_soapy_counts_problems(monkeypatch):
    monkeypatch.setattr(bench, "WARMUP_S", 0.0)
    script = [1024, 1024, -4, -1, -7, -4]  # warm-up block, timing block, then trouble
    fake = FakeSoapy(script, rate=1_024_000)
    st, data = bench.stream_soapy(
        "driver=rtlsdr", 100e6, 1_024_000, 20.0, {"biastee": "true"}, 0.05, keep=5000, soapy=fake
    )
    assert (st.overflows, st.timeouts, st.errors) == (2, 1, 1)
    assert st.rate_configured == fake.rate
    assert st.samples > 0 and st.elapsed >= 0.05
    assert len(data) == 5000
    names = [c[0] for c in fake.calls]
    assert names[:2] == ["open", "setting"] and ("agc", False) in fake.calls
    assert names[-2:] == ["deactivate", "close"]


def test_stream_soapy_gives_up_when_nothing_arrives(monkeypatch):
    monkeypatch.setattr(bench.time, "monotonic", iter(range(0, 1000, 5)).__next__)
    fake = FakeSoapy([-1] * 100, rate=1e6)
    st, data = bench.stream_soapy("driver=x", 1e8, 1e6, None, {}, 1.0, soapy=fake)
    assert st.samples == 0 and st.elapsed == 0.0 and st.timeouts > 0 and len(data) == 0


def run_sdrdsp(*args):
    return subprocess.run(
        [sys.executable, "-m", "sdrdsp", "bench", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_cli_simulate():
    r = run_sdrdsp(
        "simulate", "145.4M", "--carrier", "145.5M", "--seconds", "1",
        "--simulate-ppm", "0.8", "--simulate-overflows", "2", "--setting", "a=b",
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["event"] == "bench" and out["overflows"] == 2
    assert out["ppm"] == pytest.approx(0.8, abs=0.02)


def test_cli_refuses_files_and_bad_settings():
    r = run_sdrdsp("file:x.sigmf-meta", "100M")
    assert r.returncode != 0 and "needs a radio" in r.stderr
    r = run_sdrdsp("simulate", "100M", "--setting", "nokey")
    assert r.returncode != 0 and "key=value" in r.stderr


def test_cmd_bench_with_a_fake_radio(monkeypatch, capsys):
    calls = {}

    def fake_stream(args, freq, rate, gain, settings, seconds):
        calls.update(args=args, freq=freq, rate=rate, gain=gain, settings=settings)
        return bench.stream_simulated(freq, rate, 0.2, carrier=freq + 1e5)

    monkeypatch.setattr(bench, "stream_soapy", fake_stream)
    a = SimpleNamespace(
        device="bladerf", freq="433.82M", carrier="433.92M", search=None, setting=["xb200=auto"],
        rate=None, gain=None, seconds=0.2, simulate_ppm=0, simulate_overflows=0,
    )  # fmt: skip
    assert bench.cmd_bench(a) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["driver"] == "bladerf" and abs(out["ppm"]) < 0.05
    assert calls["args"] == "driver=bladerf" and calls["settings"]["xb200"] == "auto"
    a.device, a.freq, a.setting = "rtlsdr", "5M", None
    with pytest.raises(SystemExit, match="tunes"):
        bench.cmd_bench(a)


def test_sdrbox_bench_runs_real_sdrdsp_simulated(tmp_path):
    """sdrbox bench -> python -m sdrdsp bench simulate, for every demo radio."""
    pytest.importorskip("yaml")
    sys.path.insert(0, str(ROOT / "sdrbox" / "src"))
    from sdrbox.cli import main

    out = io.StringIO()
    code = main(
        [
            "--config", str(ROOT / "sdrbox" / "examples" / "stations.yaml"),
            "--simulate", "demo", "bench", "--seconds", "0.5", "--together",
            "--carrier", "433.92M", "--report-dir", str(tmp_path),
        ],
        out,
    )  # fmt: skip
    text = out.getvalue()
    assert code == 0, text
    assert "Overall: **PASS**" in text and text.count("| clock | PASS |") == 6
    assert text.count("reference lock unverified") == 2  # hackrf and airspy: clock: external
    assert list(tmp_path.glob("bench-*.json"))


# ------------------------------------------------------------------ TX guard


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_guard_client_posts_with_token(monkeypatch, tmp_path):
    seen = []

    def opener(req, timeout):
        seen.append(req)
        return Resp(json.dumps({"paused": {"aprs": "near"}}).encode())

    monkeypatch.setenv("SDRBOX_TOKEN", "tok ")
    got = txguard.begin("http://box:8080/", 145.5e6, "hackrf", 40, opener=opener)
    assert got["paused"] == {"aprs": "near"}
    req = seen[0]
    assert req.full_url == "http://box:8080/api/tx/begin"
    assert req.get_header("X-sdrbox") == "1" and req.get_header("Authorization") == "Bearer tok"
    assert json.loads(req.data) == {"freq": 145500000, "device": "hackrf", "seconds": 40}
    txguard.begin(
        "http://box:8080", 145.5e6, "hackrf", 40, opener=opener, span=(145400000.5, 145505000.5)
    )
    body = json.loads(seen[-1].data)
    assert (body["low"], body["high"]) == (145400000, 145505001)
    txguard.end("http://box:8080", opener=opener)
    assert seen[-1].full_url.endswith("/api/tx/end")


def test_guard_client_token_file_and_errors(monkeypatch, tmp_path):
    monkeypatch.delenv("SDRBOX_TOKEN", raising=False)
    f = tmp_path / "token"
    f.write_text("abc\n")
    assert txguard._token(f) == "abc"
    assert txguard._token(tmp_path / "none") is None

    def http_error(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "no", {}, None)

    def refused(req, timeout):
        raise urllib.error.URLError("refused")

    with pytest.raises(txguard.GuardUnavailable, match="answered 401"):
        txguard.end("http://x", opener=http_error)
    with pytest.raises(txguard.GuardUnavailable, match="not reachable"):
        txguard.end("http://x", opener=refused)
    assert txguard.end("http://x", opener=lambda r, timeout: Resp(b"")) == {}


def test_guard_says_who_came_back_and_who_did_not():
    assert txguard.told({"resumed": [], "errors": {}}) == ["resumed none"]
    back = {
        "resumed": ["adsb", "vhf"],
        "left": {"aprs": "mine"},
        "errors": {"uhf": "device 'blade': not plugged in"},
    }
    assert txguard.told(back) == [
        "resumed adsb, vhf",
        "aprs stays stopped, mine uses its radio now",
        "uhf did not start again: device 'blade': not plugged in",
    ]


def test_guard_https_uses_an_explicit_ca_file(monkeypatch, tmp_path):
    ca = tmp_path / "box.crt"
    ca.write_text("test certificate")
    seen = {}
    context = object()
    monkeypatch.setenv("SDRBOX_CA_CERT", str(ca))
    monkeypatch.setattr(
        txguard.ssl,
        "create_default_context",
        lambda *, cafile: seen.update(cafile=cafile) or context,
    )
    monkeypatch.setattr(
        txguard.urllib.request,
        "urlopen",
        lambda request, *, timeout, context: (
            seen.update(url=request.full_url, timeout=timeout, context=context) or Resp()
        ),
    )
    txguard._urlopen(urllib.request.Request("https://127.0.0.1:8080/api/auth"), 2)
    assert seen == {
        "cafile": str(ca),
        "url": "https://127.0.0.1:8080/api/auth",
        "timeout": 2,
        "context": context,
    }

    monkeypatch.setenv("SDRBOX_CA_CERT", str(tmp_path / "missing"))
    with pytest.raises(OSError, match="not a readable file"):
        txguard._urlopen(urllib.request.Request("https://127.0.0.1:8080"), 2)


@pytest.mark.parametrize("rate", [2.5e6, 3e6])
def test_airspy_carrier_uses_advertised_rate_and_checks_tuning(monkeypatch, capsys, rate):
    from sdrdsp import devices
    from sdrdsp.__main__ import main

    calls = []

    def stream(args, freq, actual, gain, settings, seconds):
        assert actual == rate and args == "driver=airspy,serial=42"
        calls.append(settings)
        return bench.stream_simulated(freq, actual, 0.1, carrier=freq + 100e3, clock_ppm=1.25)

    monkeypatch.setattr(bench, "stream_soapy", stream)
    monkeypatch.setattr(devices, "airspy_rate", lambda _: rate)
    argv = [
        "bench",
        "airspy:serial=42",
        "144.9M",
        "--carrier",
        "145M",
        "--setting",
        "biastee=false",
    ]
    main(argv)
    out = json.loads(capsys.readouterr().out)
    assert out["rate"] == rate and out["ppm"] == pytest.approx(1.25, abs=0.05)
    argv[2] = "9.9M"
    with pytest.raises(SystemExit, match="tunes"):
        main(argv)
    assert calls == [{"biastee": "false"}]


def test_airspy_discrete_ranges_do_not_guess_unsupported_rates(monkeypatch):
    from sdrdsp import devices

    spans = [SimpleNamespace(minimum=lambda: 2.4e6, maximum=lambda: 10e6)]
    radio = SimpleNamespace(getSampleRateRange=lambda rx, ch: spans)
    monkeypatch.setitem(
        sys.modules, "SoapySDR", SimpleNamespace(SOAPY_SDR_RX=0, Device=lambda _: radio)
    )
    with pytest.raises(ValueError, match="did not advertise"):
        devices.airspy_rate("driver=airspy")
    spans.append(SimpleNamespace(minimum=lambda: 3e6, maximum=lambda: 3e6))
    assert devices.airspy_rate("driver=airspy") == 3e6


@pytest.mark.parametrize(
    "value",
    [None, "disabled", "bypass", "50M", "144M", "222M", "auto1db", "auto3db", "auto", "custom"],
)
def test_bladerf_filters_and_upconverter(value):
    from sdrdsp.devices import check_tuning, driver_settings, rx_ranges
    from sdrdsp.inventions.live import radio_ranges

    settings = {} if value is None else {"xb200": value}
    enabled = value not in (None, "disabled", "bypass")
    ranges = rx_ranges("bladerf", settings)
    assert ranges == [(60e3 if enabled else 300e6, 3800e6)]
    assert radio_ranges("bladerf", settings=settings) == ranges
    expected = {"xb200": "disabled"} if value == "bypass" else settings
    assert driver_settings(settings) == expected
    if enabled:
        check_tuning("bladerf", 98.5e6, 2e6, settings)
    else:
        with pytest.raises(ValueError, match="outside"):
            check_tuning("bladerf", 98.5e6, 2e6, settings)
    check_tuning("bladerf", 433.92e6, 2e6, settings)
    check_tuning("bladerf", 98.5e6 + 250e6, 2e6, settings)
    assert (50e6, 3550e6) in radio_ranges("bladerf", 250e6, settings)


def test_invalid_xb200_never_reaches_driver():
    from sdrdsp.devices import check_tuning

    for freq in (98.5e6, 433.92e6):
        with pytest.raises(ValueError, match=r"xb200.*atuo.*auto"):
            check_tuning("bladerf", freq, 2e6, {"xb200": "atuo"})
    with pytest.raises(ValueError, match="xb200"):
        bench.stream_soapy("driver=bladerf", 433.92e6, 2e6, 0, {"xb200": "atuo"}, 1, soapy=object())
