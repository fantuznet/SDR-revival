"""Tests that need no GNU Radio: units, band guard, Morse, SigMF, decimation plans."""

import json

import numpy as np
import pytest

from sdrdsp import bands, morse, sigmf_io
from sdrdsp.devices import DEVICES, parse_spec
from sdrdsp.units import fmt_hz, parse_hz


@pytest.mark.parametrize(
    "text,hz",
    [
        ("145.5M", 145.5e6),
        ("7.074m", 7.074e6),
        ("2.4G", 2.4e9),
        ("48k", 48e3),
        ("1e6", 1e6),
        (433920000, 433.92e6),
        ("1_090M", 1090e6),
        ("100MHz", 100e6),
    ],
)
def test_parse_hz(text, hz):
    assert parse_hz(text) == pytest.approx(hz)


def test_parse_hz_rejects_junk():
    with pytest.raises(ValueError):
        parse_hz("abc")


def test_fmt_hz():
    assert fmt_hz(145.5e6) == "145.500 MHz"


def test_device_specs():
    assert parse_spec("rtlsdr:serial=00000001").soapy_args() == "driver=rtlsdr,serial=00000001"
    assert parse_spec("bladerf").soapy_args() == "driver=bladerf"
    # A radio on a Raspberry Pi edge node goes through SoapyRemote.
    assert parse_spec("airspy:serial=a7,remote=tcp://pi:55132").soapy_args() == (
        "driver=remote,remote:driver=airspy,serial=a7,remote=tcp://pi:55132"
    )
    assert parse_spec("file:x.sigmf-meta").args == "x.sigmf-meta"
    with pytest.raises(ValueError):
        parse_spec("usrp")
    assert {k for k, d in DEVICES.items() if d.tx} == {"hackrf", "bladerf"}


class TestTxGuard:
    B = bands.DEFAULT_TX_BANDS

    def test_inside_2m(self):
        assert bands.check_tx(145.3e6, 145.2e6, 10e3, self.B).name == "2 m"

    def test_outside_all_bands(self):
        with pytest.raises(bands.TxNotAllowed):
            bands.check_tx(433.92e6 + 10e6, 443.82e6, 10e3, self.B)

    def test_signal_spills_over_band_edge(self):
        with pytest.raises(bands.TxNotAllowed):
            bands.check_tx(145.998e6, 145.9e6, 10e3, self.B)

    def test_lo_leak_outside_band(self):
        # Signal in band, but the LO 100 kHz below would sit at 143.95 MHz.
        with pytest.raises(bands.TxNotAllowed):
            bands.check_tx(144.05e6, 143.95e6, 500, self.B)

    def test_broadcast_fm_refused(self):
        with pytest.raises(bands.TxNotAllowed):
            bands.check_tx(98.5e6, 98.4e6, 200e3, self.B)

    def test_bands_file(self, tmp_path):
        f = tmp_path / "b.toml"
        f.write_text('[[band]]\nname="6 m"\nlow="50M"\nhigh="52M"\n')
        loaded = bands.load_tx_bands(f)
        assert [b.name for b in loaded] == ["6 m"]
        assert bands.check_tx(50.3e6, 50.2e6, 500, loaded).name == "6 m"

    def test_example_file_matches_defaults(self):
        ex = bands.REPO_BANDS_FILE.with_name("tx-bands.example.toml")
        assert bands.load_tx_bands(ex) == bands.DEFAULT_TX_BANDS


def test_morse_paris_is_50_units():
    # "PARIS " is the standard word: 50 dot units including the word gap.
    assert sum(n for _, n in morse.units("PARIS")) + 7 == 50


def test_morse_envelope_length():
    env = morse.envelope("E", wpm=20, rate=1000)
    assert len(env) == 60 and env.max() == pytest.approx(1.0)


def test_morse_rejects_unknown():
    with pytest.raises(ValueError):
        morse.units("HB9#")


def test_sigmf_roundtrip(tmp_path):
    base = tmp_path / "rec"
    meta_path = sigmf_io.write_meta(base, "ci16_le", 2.5e6, 145e6, hw="Airspy R2")
    raw = json.loads(meta_path.read_text())
    assert raw["global"]["core:version"] == "1.0.0"
    assert raw["captures"][0]["core:frequency"] == 145e6
    m = sigmf_io.read_meta(str(base) + ".sigmf-data")
    assert (m["datatype"], m["sample_rate"]) == ("ci16_le", 2.5e6)
    with pytest.raises(ValueError):
        sigmf_io.write_meta(base, "cf64_le", 1, 1)


def test_example_receivers_config_is_consistent():
    import tomllib
    from pathlib import Path

    cfg = tomllib.loads(
        (Path(__file__).resolve().parent.parent / "config" / "receivers.example.toml").read_text()
    )
    for r in cfg["receiver"]:
        spec = parse_spec(r["device"])
        rate = parse_hz(r.get("rate", spec.device.default_rate))
        center = parse_hz(r["center"])
        for ch in r["channel"]:
            assert ch["mode"] in ("wbfm", "nbfm", "am")
            assert abs(parse_hz(ch["freq"]) - center) < rate / 2 - 100e3, ch


# ------------------------------------------------------------------ events and Morse decoding


def _marks(text, wpm, start=0.5):
    """Key-down (start, end) times of perfectly keyed text."""
    dot = 1.2 / wpm
    t, out = start, []
    for on, n in morse.units(text):
        if on:
            out.append((t, t + n * dot))
        t += n * dot
    return out


@pytest.mark.parametrize("text", ["CQ DE HB9GUS", "PARIS PARIS", "TO", "E", "73 ES GL"])
def test_morse_decode_perfect_keying(text):
    got, wpm = morse.decode_marks(_marks(text, 18))
    assert got == text
    assert wpm == pytest.approx(18, rel=0.05)


def test_morse_decode_tolerates_jitter():
    import random

    rnd = random.Random(3)
    marks = [
        (s + rnd.uniform(-0.006, 0.006), e + rnd.uniform(-0.006, 0.006))
        for s, e in _marks("SOS DE HB9GUS", 20)
    ]
    assert morse.decode_marks(marks)[0] == "SOS DE HB9GUS"


def test_morse_decode_empty_and_unknown():
    assert morse.decode_marks([]) == ("", 0.0)
    assert morse.timing_unit([(1.0, 1.0)]) == 0.0
    # eight dots is no character
    dot = 0.06
    marks = [(i * 2 * dot, i * 2 * dot + dot) for i in range(8)]
    assert morse.decode_marks(marks)[0] == "*"


def _keyed_iq(rate, segments, level=0.3, noise=1e-4, seed=0):
    rng = np.random.default_rng(seed)
    parts = []
    for on, secs in segments:
        n = int(secs * rate)
        x = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * noise
        if on:
            x = x + level
        parts.append(x)
    return np.concatenate(parts).astype(np.complex64)


def test_level_tracker_open_close_with_times():
    from sdrdsp.events import LevelTracker

    rate = 48000
    iq = _keyed_iq(rate, [(False, 0.2), (True, 0.1), (False, 0.3), (True, 0.05), (False, 0.1)])
    tr = LevelTracker(rate, threshold_db=-40)
    got = []
    for chunk in range(0, len(iq), 1000):  # arbitrary block sizes, as GNU Radio gives them
        got += tr.feed(iq[chunk : chunk + 1000])
    got += tr.finish()
    states = [g[0] for g in got]
    assert states == ["open", "close", "open", "close"]
    assert got[0][1] == pytest.approx(0.2, abs=0.006)
    assert got[1][1] - got[0][1] == pytest.approx(0.1, abs=0.006)
    assert got[3][1] - got[2][1] == pytest.approx(0.05, abs=0.006)
    assert got[1][2] == pytest.approx(10 * np.log10(0.09), abs=0.5)


def test_level_tracker_closes_at_end_of_stream():
    from sdrdsp.events import LevelTracker

    tr = LevelTracker(48000, threshold_db=-40)
    assert tr.finish() == []
    tr.feed(_keyed_iq(48000, [(True, 0.1)]))
    ((state, t, _),) = tr.finish()
    assert state == "close" and t == pytest.approx(0.1, abs=0.006)


def test_event_decoder_signal_json(capsys):
    from sdrdsp.events import EventDecoder, emit

    dec = EventDecoder("signal", 48000, -40, freq=145.5e6, name="ch1")
    evs = dec.feed(_keyed_iq(48000, [(False, 0.1), (True, 0.2), (False, 0.1)])) + dec.finish()
    assert [e["state"] for e in evs] == ["open", "close"]
    assert evs[1]["duration_s"] == pytest.approx(0.2, abs=0.006)
    assert evs[0]["freq"] == 145500000 and evs[0]["channel"] == "ch1"
    emit(evs[0])
    line = capsys.readouterr().out
    assert line.endswith("\n") and json.loads(line) == evs[0]


def test_event_decoder_morse_flushes_after_silence():
    from sdrdsp.events import EventDecoder

    rate = 24000
    dot = 1.2 / 20
    segs = [(False, 0.2)]
    for on, n in morse.units("HI HI"):
        segs.append((on, n * dot))
    segs.append((False, 2.0))  # long silence: the decoder reports without waiting for the end
    dec = EventDecoder("morse", rate, -40, flush_s=1.0)
    iq = _keyed_iq(rate, segs)
    evs = []
    for chunk in np.array_split(iq, 50):
        evs += dec.feed(chunk)
    assert [e["text"] for e in evs] == ["HI HI"]
    assert dec.finish() == []


def test_event_decoder_rejects_unknown_kind():
    from sdrdsp.events import EventDecoder

    with pytest.raises(ValueError, match="unknown event kind"):
        EventDecoder("ft8", 48000)


def test_testsignal_morse_keying_lengthens_recording():
    from sdrdsp.testsignal import MORSE_LEAD, make_iq

    rate = 48000.0
    iq = make_iq("nbfm", 0.5, rate, 0.0, morse="E E", wpm=20, snr_db=60)
    expect = MORSE_LEAD + morse.duration("E E", 20) + 0.5
    assert len(iq) == pytest.approx(expect * rate, rel=0.01)
    power = np.abs(iq) ** 2
    assert power[: int(0.25 * rate)].max() < 1e-3  # key up before the first element
    assert power[int((MORSE_LEAD + 0.03) * rate)] > 0.05  # key down in the first dot


# ------------------------------------------------------------------ TX plans (sdrbox TX page)


def test_tx_plan_modes():
    from sdrdsp import txplan

    cw = txplan.summary("hackrf", 432.5e6, "cw", "hb9gus", text="test")
    assert cw["band"] == "70 cm" and cw["lo"] == 432.4e6 and cw["callsign"] == "HB9GUS"
    aprs = txplan.summary("bladerf", 144.8e6, "aprs", "HB9GUS-7", packets=3)
    assert aprs["occupied_bw"] > 12e3 and "HB9GUS-7>APZSDR" in aprs["what"]
    with pytest.raises(bands.TxNotAllowed):
        txplan.summary("hackrf", 98.5e6, "nbfm", "HB9GUS")
    with pytest.raises(txplan.PlanError, match="limit"):
        txplan.summary("hackrf", 432.5e6, "cw", "HB9GUS", carrier_s=60, max_seconds=30)
    for bad in ("", "HELLO", "HB9GUS-16", "HB9 GUS"):
        with pytest.raises(txplan.PlanError, match="callsign"):
            txplan.callsign(bad)
    with pytest.raises(txplan.PlanError, match="Morse"):
        txplan.morse_text("hi #")
    with pytest.raises(txplan.PlanError, match="packets"):
        txplan.aprs_message("HB9GUS", "", packets=9)


def test_tx_plan_lo_side_and_offset_limits():
    from sdrdsp import txplan

    # 144.050 MHz CW (2 m CW segment): 100 kHz below leaves the band, so above.
    cw = txplan.summary("hackrf", 144.05e6, "cw", "HB9GUS")
    assert cw["lo"] == 144.15e6 and cw["band"] == "2 m"
    assert (cw["span_low"], cw["span_high"]) == (144.05e6 - 250, 144.15e6)
    assert txplan.summary("hackrf", 145.5e6, "cw", "HB9GUS")["lo"] == 145.4e6  # below first
    with pytest.raises(bands.TxNotAllowed):  # the signal itself crosses 144.000 MHz
        txplan.summary("hackrf", 144.0002e6, "cw", "HB9GUS")
    # Past Nyquist the offset wraps: LO 144.4 MHz + 1.5 MHz at 2 MS/s goes out
    # at 143.9 MHz, which the band check (signal 145.9, LO 144.4) never saw.
    with pytest.raises(txplan.PlanError, match="from the LO"):
        txplan.summary("hackrf", 145.9e6, "cw", "HB9GUS", lo_offset=1.5e6)
    ok = txplan.summary("hackrf", 145.9e6, "cw", "HB9GUS", lo_offset=1.5e6, tx_rate=4e6)
    assert ok["lo"] == 144.4e6 and ok["tx_rate"] == 4e6
    with pytest.raises(txplan.PlanError, match="sends 2-20 MS/s"):
        txplan.summary("hackrf", 145.5e6, "nbfm", "HB9GUS", tx_rate=1e6)
    with pytest.raises(txplan.PlanError, match="sends 2-20 MS/s"):
        txplan.summary("hackrf", 145.5e6, "nbfm", "HB9GUS", tx_rate=40e6)
    assert txplan.summary("bladerf", 145.5e6, "nbfm", "HB9GUS", tx_rate=0.5e6)


def test_tx_plan_playback(tmp_path):
    from sdrdsp import txplan

    iq = np.zeros(4000, np.complex64)
    sigmf_io.write_samples(tmp_path / "r", iq, 2e6, 433e6, "ci16_le")
    p = txplan.summary("hackrf", 433e6, "playback", "HB9GUS", recording=tmp_path / "r")
    assert p["lo"] == 433e6 and p["occupied_bw"] == 2e6
    assert p["recording"]["seconds"] == pytest.approx(0.002)
    with pytest.raises(bands.TxNotAllowed):  # 2 MHz wide at 439.5 MHz spills out of 70 cm
        txplan.summary("hackrf", 439.5e6, "playback", "HB9GUS", recording=tmp_path / "r")
    sigmf_io.write_samples(tmp_path / "slow", iq, 1e6, 433e6, "ci16_le")
    with pytest.raises(txplan.PlanError, match="2-20 MS/s"):
        txplan.summary("hackrf", 433e6, "playback", "HB9GUS", recording=tmp_path / "slow")
    assert txplan.summary("bladerf", 433e6, "playback", "HB9GUS", recording=tmp_path / "slow")
    with pytest.raises(txplan.PlanError, match="needs --file"):
        txplan.summary("hackrf", 433e6, "playback", "HB9GUS")


def test_tx_check_command_needs_no_radio():
    import subprocess
    import sys
    from pathlib import Path

    def run(*a):
        return subprocess.run(
            [sys.executable, "-m", "sdrdsp", *a],
            cwd=Path(__file__).resolve().parent.parent,
            capture_output=True,
            text=True,
            timeout=60,
        )

    r = run("tx-test", "hackrf:serial=abc", "144.8M", "aprs", "--callsign", "HB9GUS", "--check")
    assert r.returncode == 0 and json.loads(r.stdout)["band"] == "2 m"
    r = run("tx-test", "hackrf", "98.5M", "cw", "--callsign", "HB9GUS", "--check")
    assert r.returncode == 3 and not json.loads(r.stdout)["ok"]
    r = run("tx-test", "hackrf", "145.9M", "cw", "--callsign", "HB9GUS", "--check",
            "--lo-offset", "1.5M")  # fmt: skip
    assert r.returncode == 3 and "from the LO" in json.loads(r.stdout)["refused"]
    r = run("tx-test", "hackrf", "144.8M", "cw", "--callsign", "HB9GUS", "--check",
            "--rate", "fast")  # fmt: skip
    assert r.returncode == 3 and "--rate" in json.loads(r.stdout)["refused"]
    for bad in (("--wpm", "0"), ("--wpm", "-5"), ("--carrier-seconds", "-1")):
        r = run("tx-test", "hackrf", "144.8M", "cw", "--callsign", "HB9GUS", "--check", *bad)
        assert r.returncode == 3 and bad[0] in json.loads(r.stdout)["refused"], r.stderr
    r = run("tx-test", "rtlsdr", "144.8M", "cw", "--callsign", "HB9GUS", "--check")
    assert r.returncode != 0 and "only hackrf and bladerf" in r.stderr
    r = run("tx-bands")
    assert [b["name"] for b in json.loads(r.stdout)["bands"]] == ["2 m", "70 cm", "23 cm"]


def test_tx_bands_file_order(tmp_path, monkeypatch):
    sysfile = tmp_path / "etc.toml"
    sysfile.write_text('[[band]]\nname="6 m"\nlow="50M"\nhigh="52M"\n')
    monkeypatch.delenv("SDRDSP_TX_BANDS", raising=False)
    monkeypatch.setattr(bands, "SYSTEM_BANDS_FILE", tmp_path / "none.toml")
    assert bands.bands_file() == bands.REPO_BANDS_FILE
    monkeypatch.setattr(bands, "SYSTEM_BANDS_FILE", sysfile)  # the box's own list wins
    assert bands.bands_file() == sysfile
    assert [b.name for b in bands.load_tx_bands()] == ["6 m"]
    monkeypatch.setenv("SDRDSP_TX_BANDS", str(tmp_path / "env.toml"))
    assert bands.bands_file() == tmp_path / "env.toml"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "band=[]",
        "[band]",
        "[[band]]",
        "band=[1]",
        "invalid syntax",
        '[[band]]\nname=" "\nlow=144\nhigh=146',
        '[[band]]\nname="bad"\nlow=true\nhigh=146',
        '[[band]]\nname="bad"\nlow=-1\nhigh=146',
        '[[band]]\nname="bad"\nlow=0\nhigh=146',
        '[[band]]\nname="bad"\nlow=146\nhigh=146',
        '[[band]]\nname="bad"\nlow=146\nhigh=144',
        '[[band]]\nname="bad"\nlow=nan\nhigh=146',
        '[[band]]\nname="bad"\nlow=144\nhigh=inf',
        '[[band]]\nname="good"\nlow=144\nhigh=146\n[[band]]\nname="bad"\nlow=146\nhigh=144',
    ],
)
def test_invalid_allowlist_refuses_whole_file(tmp_path, monkeypatch, bad):
    cfg = tmp_path / "invalid.toml"
    cfg.write_text(bad)
    monkeypatch.setenv("SDRDSP_TX_BANDS", str(cfg))
    with pytest.raises(bands.TxNotAllowed, match=r"invalid\.toml"):
        bands.load_tx_bands()


def test_missing_configured_allowlist_does_not_restore_defaults(tmp_path, monkeypatch, capsys):
    from sdrdsp.__main__ import main

    monkeypatch.setenv("SDRDSP_TX_BANDS", str(tmp_path / "missing.toml"))
    with pytest.raises(SystemExit) as stop:
        main(["tx-test", "hackrf", "145.5M", "cw", "--callsign", "HB9GUS", "--check"])
    assert stop.value.code == 3
    assert "missing.toml" in json.loads(capsys.readouterr().out)["refused"]
    with pytest.raises(SystemExit, match=r"missing\.toml"):
        main(["tx-bands"])


def test_explicit_empty_allowlist_and_invalid_spans_refused():
    with pytest.raises(bands.TxNotAllowed):
        bands.check_tx(145e6, 144.9e6, 10e3, bands=())
    for lo, width in [(float("nan"), 10e3), (144.9e6, -5), (144.9e6, float("inf"))]:
        with pytest.raises(bands.TxNotAllowed):
            bands.check_tx(145e6, lo, width)


def test_tx_band_boundaries(tmp_path):
    cfg = tmp_path / "bands.toml"
    name = "A" * bands.MAX_NAME_CHARS
    entry = f'[[band]]\nname="{name}"\nlow="144M"\nhigh="146M"\n'
    cfg.write_bytes((entry * bands.MAX_BANDS).encode().ljust(bands.MAX_BAND_BYTES))
    assert len(bands.load_tx_bands(cfg)) == bands.MAX_BANDS
    for raw in (
        cfg.read_bytes() + b" ",
        (entry * (bands.MAX_BANDS + 1)).encode(),
        entry.replace(name, name + "A").encode(),
    ):
        cfg.write_bytes(raw)
        with pytest.raises(bands.TxNotAllowed):
            bands.load_tx_bands(cfg)
