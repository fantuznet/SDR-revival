"""Tests that need no GNU Radio: units, band guard, Morse, SigMF, decimation plans."""

import json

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
