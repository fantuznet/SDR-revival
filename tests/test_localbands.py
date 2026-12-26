"""What differs by country in receiving (sdrdsp/localbands.py), on made-up signals."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sdrdsp import localbands, site
from sdrdsp.countries.where import locate

REGIONS = ROOT / "sdrbox" / "src" / "sdrbox" / "regions"


def plan(name):
    return yaml.safe_load((REGIONS / f"{name}.yaml").read_text(encoding="utf-8"))


def by_country(table, code):
    return table.get(code, table["default"])


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A stations file of our own, with no position from anywhere else."""
    for name in ("SDRBOX_LAT", "SDRBOX_LON"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "location.yaml"))
    path = tmp_path / "stations.yaml"

    def write(text=""):
        path.write_text(text, encoding="utf-8")
        return path

    return write


RULE = yaml.safe_load((ROOT / "tests" / "listening.yaml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", RULE, ids=lambda c: c["file"] or "nothing")
def test_whose_frequencies_count(box, case):
    assert site.listening(box(case["file"])) == case["want"]
    if place := site.from_stations(box(case["file"])):
        assert site.country_there(locate(*place)) == case["there"]


@pytest.mark.parametrize(
    "text, want",
    [
        ("regions: [NO]", "NO"),
        ("regions: us", "US"),
        ("regions: [my-own]\nlicence: {country: FR}", "FR"),
        ("regions: [", None),
    ],
)
def test_settings_that_sdrbox_refuses(box, text, want):
    """Without a region file of that name, and a broken file."""
    assert site.listening(box(text)) == want


@pytest.mark.parametrize(
    "place, said, counts",
    [((46.95, 7.45), "CH", "CH"), ((43.9, 8.9), None, "IT"), ((28.47, -16.25), "IC", "ES"),
     ((30.0, -40.0), None, None), ((-77.85, 166.67), "AQ", None)],
)  # fmt: skip
def test_the_dashboard_is_told_the_same_country(place, said, counts, tmp_path, monkeypatch, capsys):
    """sdrbox asks for it, and a mistake in the band file for transmitting is no hindrance."""
    from sdrdsp.panel import main

    band_file = tmp_path / "bands.toml"
    band_file.write_text("licence = 'nobody'")
    monkeypatch.setenv("SDRDSP_TX_BANDS", str(band_file))
    lat, lon = place
    assert main(["country", "--where", f"--lat={lat}", f"--lon={lon}"]) == 0
    where = json.loads(capsys.readouterr().out)["where"]
    assert (where["country"], where["listening"]) == (said, counts)


def test_no_stations_file_and_a_code_by_hand(box, tmp_path, monkeypatch):
    assert site.listening(tmp_path / "none.yaml") is None
    monkeypatch.setattr(site, "listening", lambda: "FR")
    assert localbands.here() == "FR" and localbands.here("us") == "US"
    for bad in ("USA", "1", "C-", "CH,FR", "ITU4"):
        with pytest.raises(ValueError, match="ISO code"):
            localbands.here(bad)


@pytest.mark.parametrize(
    "country, us",
    [
        *((c, 50) for c in (None, "CH", "ITU1", "JP", "AU", "BR", "ITU3")),
        *((c, 75) for c in ("US", "CA", "MX", "UY", "KR", "PH", "ITU2")),
    ],
)
def test_deemphasis_by_country(country, us):
    assert localbands.deemphasis_us(country) == us


def test_deemphasis_as_written(monkeypatch):
    monkeypatch.setattr(site, "listening", lambda: "US")
    assert localbands.deemphasis("auto") == localbands.deemphasis(None) == 75e-6
    assert localbands.deemphasis("50") == localbands.deemphasis(50) == 50e-6
    assert localbands.deemphasis("auto", "CH") == 50e-6
    for bad in ("60", 0, "75e-6", "off"):
        with pytest.raises(ValueError, match="50, 75 or auto"):
            localbands.deemphasis(bad)


@pytest.mark.skipif(not REGIONS.is_dir(), reason="sdrbox is not beside sdrdsp")
def test_sdrbox_has_the_same_deemphasis():
    from sdrdsp.countries import REGION_2, REGION_3

    for codes, name in ((REGION_2, "itu2"), (REGION_3, "itu3")):
        table = plan(name)["deemphasis"]
        for code in (*codes, name.upper()):
            assert localbands.deemphasis_us(code) == by_country(table, code), code


@pytest.mark.skipif(not REGIONS.is_dir(), reason="sdrbox is not beside sdrdsp")
def test_openwebrx_and_the_fm_finder_read_american_rds_in_the_same_countries():
    from sdrdsp.broadcastbands import AMERICAN_CODES

    assert set(plan("itu2")["rbds"]) == AMERICAN_CODES and "rbds" not in plan("itu3")


@pytest.mark.skipif(not REGIONS.is_dir(), reason="sdrbox is not beside sdrdsp")
def test_sdrbox_takes_pmr446_away_in_the_same_countries():
    from sdrdsp.countries import REGION_2, REGION_3

    america, asia = plan("itu2"), plan("itu3")
    assert "pmr446" in america["without"] and "pmr446" not in asia["without"]
    gone = {c for c, row in asia["countries"].items() if "pmr446" in row.get("without", ())}
    assert (
        gone == {c for c in REGION_3 if localbands.pmr446(c) is False} == {"JP", "AU", "NZ", "CN"}
    )
    assert not any(localbands.pmr446(c) for c in REGION_2)
    for code in gone:  # and the experiment says why
        assert "PMR446" in asia["countries"][code]["invent-pmr446"]["never"]


# ------------------------------------------------------------ the sound itself

TONES = (400, 1000, 5000, 10000)


def broadcast(pre_us, rate=240_000, seconds=0.5):
    """A made-up mono station: tones of one level, the treble lifted as on air."""
    t = np.arange(int(rate * seconds)) / rate
    audio = np.zeros(t.size)
    for f in TONES:
        lift = 1 + 2j * np.pi * f * pre_us * 1e-6
        audio += 0.05 * np.abs(lift) * np.cos(2 * np.pi * f * t + np.angle(lift))
    return np.exp(2j * np.pi * 75e3 * np.cumsum(audio) / rate).astype(np.complex64)


def levels(iq, *chain):
    """The tones after a receiver, in dB against the one at 400 Hz."""
    from gnuradio import blocks, gr

    tb, sink = gr.top_block(), blocks.vector_sink_f()
    tb.connect(blocks.vector_source_c(iq.tolist()), *chain, sink)
    tb.run()
    audio = np.array(sink.data())[4800:]
    audio = audio[: audio.size // 4800 * 4800]
    spectrum = np.abs(np.fft.rfft(audio * np.hanning(audio.size)))
    tone = [spectrum[round(f * audio.size / 48000)] for f in TONES]
    return dict(zip(TONES, 20 * np.log10(np.array(tone) / tone[0]), strict=True))


def test_treble_of_a_broadcast_station():
    """A 50 us station lost over 4 dB at 10 kHz with GNU Radio's fixed 75 us."""
    pytest.importorskip("gnuradio")
    from gnuradio import analog
    from sdrdsp.chains import Receiver

    european, american = broadcast(50), broadcast(75)
    before = levels(european, analog.wfm_rcv(quad_rate=240_000, audio_decimation=5))
    assert before[10000] == pytest.approx(-4.5, abs=0.2)
    assert before[5000] == pytest.approx(-2.9, abs=0.2)
    for iq, tau in ((european, 50e-6), (american, 75e-6)):
        after = levels(iq, Receiver(240_000, 0, "wbfm", deemphasis=tau))
        # What is left is GNU Radio's filter, which falls a little early at 48 kHz.
        assert after[1000] == pytest.approx(0, abs=0.1)
        assert after[5000] == pytest.approx(-0.2, abs=0.15)
        assert after[10000] == pytest.approx(-1.2, abs=0.2)
    assert levels(european, Receiver(240_000, 0, "wbfm")) == pytest.approx(
        levels(european, Receiver(240_000, 0, "wbfm", deemphasis=50e-6))
    )
    assert levels(american, Receiver(240_000, 0, "wbfm"))[10000] > 1.5  # shrill: wrong country


def test_same_sound_as_gnu_radios_own_receiver():
    pytest.importorskip("gnuradio")
    from gnuradio import analog
    from sdrdsp.chains import wfm_chain

    iq = broadcast(75, seconds=0.2)
    want = levels(iq, analog.wfm_rcv(quad_rate=240_000, audio_decimation=5))
    assert levels(iq, *wfm_chain(240_000, 75e-6)) == pytest.approx(want, abs=1e-3)


def test_multi_channels_follow_the_country(monkeypatch):
    pytest.importorskip("gnuradio")
    from sdrdsp.multi import _deemphasis

    monkeypatch.setattr(site, "listening", lambda: "US")
    assert _deemphasis({}, {"mode": "wbfm"}) == 75e-6
    assert _deemphasis({"deemphasis": 50}, {"mode": "wbfm"}) == 50e-6
    assert _deemphasis({"deemphasis": 50}, {"mode": "wbfm", "deemphasis": 75}) == 75e-6
    with pytest.raises(ValueError, match="deemphasis"):
        _deemphasis({}, {"mode": "wbfm", "deemphasis": 60})
