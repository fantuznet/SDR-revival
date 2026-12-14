"""Weak-signal methods: every demo finds its hidden signal, and noise alone stays quiet."""

import json
import math

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp.weak import cli, detect
from sdrdsp.weak.scene import DEMOS, bpsk, pn


@pytest.mark.parametrize("name", list(DEMOS))
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_demo_finds_the_signal(name, seed):
    res = DEMOS[name](seed)
    assert res["ok"], res


def noise(n, seed=0, power=1.0):
    r = np.random.default_rng(seed)
    s = math.sqrt(power / 2)
    return r.normal(0, s, n) + 1j * r.normal(0, s, n)


def test_pfa_threshold_matches_exponential_and_gamma():
    # One exponential cell: P(x > T) = exp(-T).
    assert detect.pfa_threshold(1e-3) == pytest.approx(math.log(1e3))
    # Many cells: the per-cell probability shrinks.
    assert detect.pfa_threshold(1e-3, 1000) > detect.pfa_threshold(1e-3)
    # Averaging narrows the noise: lower threshold, still above 1.
    t = detect.pfa_threshold(1e-3, 1000, 64)
    assert 1.0 < t < detect.pfa_threshold(1e-3, 1000)
    # Empirical check of the Gamma approximation.
    r = np.random.default_rng(1)
    x = r.exponential(size=(200_000, 32)).mean(1)
    assert np.mean(x > detect.pfa_threshold(0.01, 1, 32)) == pytest.approx(0.01, rel=0.25)


def test_normal_quantile_tails():
    assert detect._z(0.5) == pytest.approx(0.0, abs=1e-6)
    assert detect._z(0.025) == pytest.approx(1.95996, abs=1e-3)
    assert detect._z(0.975) == pytest.approx(-1.95996, abs=1e-3)
    assert detect._z(1e-9) == pytest.approx(5.9978, abs=1e-2)


def test_poisson_sf():
    assert detect.poisson_sf(0, 3.0) == 1.0
    assert detect.poisson_sf(1, 0.0) == 0.0
    assert detect.poisson_sf(1, 2.0) == pytest.approx(1 - math.exp(-2))
    assert detect.poisson_sf(5, 1.0) == pytest.approx(0.00366, rel=1e-2)


def test_noise_power_is_robust_to_clicks():
    x = noise(100_000, 3, 2.0)
    x[::1000] = 1000
    assert detect.noise_power(x) == pytest.approx(2.0, rel=0.05)
    assert detect.noise_power(np.zeros(0)) == 0.0


def test_matched_filter_edge_cases():
    stat, dets = detect.matched_filter(noise(10), np.ones(20))
    assert len(stat) == 0 and dets == []


def test_ca_cfar_finds_peaks_on_a_sloping_floor():
    r = np.random.default_rng(2)
    floor = np.linspace(1, 20, 2000)
    p = floor * r.exponential(size=2000)
    p[[300, 1500]] = floor[[300, 1500]] * 60
    hits = detect.ca_cfar(p, pfa=1e-4)
    assert {300, 1500} <= set(hits.tolist())
    assert len(hits) <= 4
    assert len(detect.ca_cfar(np.zeros(0))) == 0


def test_fold_fractional_and_incoherent():
    period = 100.5
    x = np.zeros(int(period * 50))
    for k in range(50):
        x[round(k * period) + 10] = 1.0
    prof, n = detect.fold(x, period)
    assert n >= 49 and int(np.argmax(np.abs(prof))) == 10
    inc, _ = detect.fold(x + 0j, period, coherent=False)
    assert int(np.argmax(inc)) == 10
    assert detect.fold(np.zeros(5), 10)[1] == 0


def test_welch_short_input_and_carrier_none():
    f, psd, frames = detect.welch(noise(100), 1000.0, 4096)
    assert len(f) == len(psd) and frames >= 1
    c = detect.carrier_search(noise(1 << 16, 5), 48000.0, 4096)
    assert not c.detected


def test_cyclic_spectrum_short_and_empty():
    alpha, _stat, peaks = detect.cyclic_spectrum(noise(4), 1000.0, lags=(10,))
    assert len(alpha) == 0 and peaks == []
    r = np.random.default_rng(4)
    x = 0.5 * bpsk(r, 1 << 15, 4) + noise(1 << 15, 6)
    _, _, peaks = detect.cyclic_spectrum(x, 4000.0, (1, 2))
    assert any(abs(abs(p.alpha_hz) - 1000.0) < 1 for p in peaks)


def test_spectral_kurtosis_needs_frames_and_excise_keeps_short_input():
    with pytest.raises(ValueError):
        detect.spectral_kurtosis(noise(100), 1.0, 256)
    y, frac = detect.excise(noise(100), 256)
    assert frac == 0.0 and len(y) == 100


def test_blank_clip_mode_and_real_input():
    x = noise(10_000, 7)
    x[5000] = 500
    y, frac = detect.blank_impulses(x, mode="clip", hang=0)
    assert abs(y[5000]) < 10 and 0 < frac < 0.01
    real = np.random.default_rng(1).normal(size=10_000)
    real[100] = 300
    yr, _ = detect.blank_impulses(real)
    assert yr[100] == 0


def test_coherence_needs_frames():
    with pytest.raises(ValueError):
        detect.coherence(noise(100), noise(100), 1.0, 1024)


def test_coincidence_empty_and_pairs():
    assert detect.coincidence([[], []], 0.1).p_value == 1.0
    res = detect.coincidence([[1.0, 5.0], [1.05, 9.0]], 0.1)
    assert len(res.matches) == 1 and res.duration == pytest.approx(8.0)


def test_pn_is_balanced():
    code = pn(np.random.default_rng(1), 4096)
    assert abs(code.real.mean()) < 0.05


# ------------------------------------------------------------------ CLI


class Args:
    def __init__(self, **kw):
        defaults = dict(
            action="demo", inputs=[], seed=1, seconds=None, nfft=8192, pfa=1e-3, blank=False,
            excise=False, template=None, period=None, incoherent=False, max_lag=None, out=None,
            window=0.01, min_channels=2, field="t",
        )  # fmt: skip
        defaults.update(kw)
        self.__dict__.update(defaults)


def write(base, x, rate=48000.0):
    return str(sigmf_io.write_samples(base, x, rate, 145e6))


def test_cli_demo_one_all_and_unknown(capsys):
    assert cli.cmd_weak(Args(inputs=["fold"])) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert cli.cmd_weak(Args(inputs=["all"])) == 0
    assert cli.cmd_weak(Args(inputs=["nope"])) == 2


def test_cli_scan_match_fold(tmp_path, capsys):
    rate = 48000.0
    r = np.random.default_rng(3)
    n = 1 << 17
    code = pn(r, 1023)
    x = noise(n, 9)
    x += 0.03 * np.exp(2j * np.pi * 3000 * np.arange(n) / rate)
    x[20000 : 20000 + 1023] += 0.3 * code
    rec = write(tmp_path / "rec", x)
    tpl = write(tmp_path / "tpl", code)
    assert cli.cmd_weak(Args(action="scan", inputs=[rec], blank=True, excise=True)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["carrier"]["detected"] and abs(out["carrier"]["offset_hz"] - 3000) < 20
    assert cli.cmd_weak(Args(action="scan", inputs=[rec], seconds=1.0)) == 0
    assert "impulse_fraction" in json.loads(capsys.readouterr().out)
    assert cli.cmd_weak(Args(action="match", inputs=[rec], template=tpl)) == 0
    dets = json.loads(capsys.readouterr().out)["detections"]
    assert dets and dets[0]["sample"] == 20000
    assert cli.cmd_weak(Args(action="match", inputs=[rec])) == 2
    assert cli.cmd_weak(Args(action="fold", inputs=[rec], period=0.1)) == 0
    assert json.loads(capsys.readouterr().out)["repeats"] >= 20
    assert cli.cmd_weak(Args(action="fold", inputs=[rec], period=0.1, incoherent=True)) == 0
    capsys.readouterr()
    assert cli.cmd_weak(Args(action="fold", inputs=[rec])) == 2
    assert cli.cmd_weak(Args(action="scan", inputs=[])) == 2


def test_cli_coherence_combine_coincide(tmp_path, capsys):
    rate = 1e6
    n = 1 << 16
    r = np.random.default_rng(5)
    s = 0.7 * (r.normal(size=n) + 1j * r.normal(size=n))
    a = write(tmp_path / "a", s + noise(n, 1), rate)
    b = write(tmp_path / "b", np.roll(s, 2) + noise(n, 2), rate)
    assert cli.cmd_weak(Args(action="coherence", inputs=[a, b], nfft=512)) == 0
    assert json.loads(capsys.readouterr().out)["max_coherence"] > 0.2
    out_base = tmp_path / "sum"
    assert cli.cmd_weak(Args(action="combine", inputs=[a, b], out=str(out_base), max_lag=1e-5)) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["delays_us"][1] == pytest.approx(2.0, abs=0.05)
    assert sigmf_io.read_meta(res["written"])["sample_rate"] == rate
    ev1 = tmp_path / "box.jsonl"
    ev2 = tmp_path / "pi.jsonl"
    ev1.write_text('{"t": 1.0}\n{"t": 50.0}\n{"ts": "2026-01-01T00:00:10Z"}\nnot json\n')
    ev2.write_text('{"t": 1.004}\n{"t": 70.0}\n{"time": "bad"}\n{"x": 1}\n')
    assert cli.cmd_weak(Args(action="coincide", inputs=[str(ev1), str(ev2)])) == 0
    assert json.loads(capsys.readouterr().out)["matches"] == 1
