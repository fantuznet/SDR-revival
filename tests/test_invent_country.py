"""The experiments in another country (sdrdsp/inventions/local.py). No radio: what
they would tune is read from the plan and from the command they start."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from sdrdsp import localbands, site
from sdrdsp.inventions import feeds, guide, live, local, registry
from sdrdsp.inventions.cli import cmd_invent

REG = registry()


def args(**kw):
    d = dict(
        action="live", name="aprs", input=None, set=None, seed=1, verbose=False, json=False,
        freq=None, rate=None, seconds=None, blocks=1, every=30.0, updates=1, gain=None,
        setting=None, upconverter=None, span=None, ppm=0.0, realtime=False, sdrbox=None,
        leased=True, country=None,
    )  # fmt: skip
    return SimpleNamespace(**{**d, **kw})


@pytest.fixture
def tuned(monkeypatch):
    """What a run would start, without starting it."""
    got = []

    class Pipe:
        def __init__(self, cmd):
            got.append(cmd)
            self.proc = SimpleNamespace(returncode=0)

        def lines(self):
            return iter(())

        def stop(self):
            pass

    monkeypatch.setattr(feeds, "Pipe", Pipe)
    monkeypatch.setattr(
        feeds, "pipe_command", lambda feed, spec, kind, freq, hw, work: (feed, freq)
    )
    monkeypatch.setattr(feeds, "sweep_lines", lambda spec, lo, hi, *a: got.append((lo, hi)) or ([], Pipe("")))  # fmt: skip
    monkeypatch.setattr(live, "run_lines", lambda *a, **kw: 0)
    monkeypatch.setattr(
        live, "radio_blocks", lambda spec, freq, *a: got.append(("iq", freq)) or iter(())
    )
    return got


@pytest.mark.parametrize("name", sorted(REG))
def test_nothing_changes_without_a_country(name):
    """Also in Region 1, but for a line more in the list of time signals."""
    for country in (None, "CH", "FR", "ITU1", "ZA"):
        assert live.plan(name, country) == live.LIVE[name]
        assert local.absent(name, country) is None and local.doubt(name, country) is None
        now = guide.guide(name, REG[name], country)
        old = guide.guide(name, REG[name])
        if name == "clocks":
            assert now["freqs"][0] == old["freqs"][0]
            now["freqs"] = old["freqs"]
        assert now == old


@pytest.mark.parametrize(
    "country, name, mhz",
    [
        ("US", "aprs", 144.39), ("AU", "aprs", 145.175), ("IN", "aprs", 144.8),
        ("US", "ism-census", 433.92), ("JP", "ism-census", 922.0), ("AU", "ism-census", 433.92),
        ("US", "trunk-id", 462.5625), ("BR", "tetra", 460.0), ("US", "dmr", 443.0),
        ("AU", "dmr", 438.8), ("ITU2", "sid", 0.024), ("NZ", "sid", 0.0198),
        ("US", "talk-o-meter", 98.1), ("JP", "talk-o-meter", 80.0), ("JP", "fm-stations", 82.0), ("BR", "fm-stations", 98.0),
        ("US", "clocks", 10.0),
    ],
)  # fmt: skip
def test_where_an_experiment_listens(tuned, country, name, mhz):
    up = "120M" if mhz < 1 else None  # VLF needs a converter
    assert cmd_invent(args(name=name, input="hackrf", country=country, upconverter=up)) < 2
    ((_, freq),) = [t for t in tuned if t]
    assert freq == pytest.approx(mhz * 1e6)
    assert guide.freqs(name, country)[0][0] == freq  # and the help says the same
    tuned.clear()  # what somebody asks for wins
    cmd_invent(args(name=name, input="hackrf", country=country, freq="100M"))
    assert tuned[0][1] == 100e6


def test_it_reads_the_country_of_the_box(tuned, monkeypatch, capsys):
    monkeypatch.setattr(site, "listening", lambda: "US")
    assert cmd_invent(args(input="hackrf")) == 0
    assert tuned == [("direwolf", 144.39e6)]
    assert "144.39 MHz in the USA (Europe: 144.8 MHz)" in capsys.readouterr().err
    assert cmd_invent(args(input="hackrf", country="ch")) == 0
    assert tuned[-1] == ("direwolf", 144.8e6) and "Europe" not in capsys.readouterr().err
    assert cmd_invent(args(input="hackrf", country="Swiss")) == 2
    assert "ISO code" in capsys.readouterr().err


@pytest.mark.parametrize(
    "country, words",
    [
        ("US", "FRS and GMRS, 462.55-467.725 MHz"),
        ("AU", "UHF CB, 476.4125-477.4125 MHz"),
        ("NZ", "PRS"),
        ("CN", "409.75-409.9875 MHz"),
        ("JP", "none in Japan"),
        ("BR", "none in Brazil"),
        ("ITU2", "none in the Americas"),
    ],
)
def test_no_pmr446_there(tuned, capsys, country, words):
    assert cmd_invent(args(name="pmr446", input="hackrf", country=country)) == 2
    assert words in capsys.readouterr().err and not tuned  # says so instead of listening
    assert cmd_invent(args(name="pmr446", input="hackrf", country=country, span="446M:447M")) == 0
    assert tuned[0] == (446e6, 447e6)  # unless somebody insists
    shown = guide.describe("pmr446", REG["pmr446"], country)
    assert words in shown and "invent live pmr446" not in shown


def test_the_command_it_names_works(tuned):
    """The other band is given as a command: its span must be one the sweep takes."""
    for country in localbands.HANDHELDS:
        span = local.absent("pmr446", country).partition("--span ")[2].split()[0]
        assert cmd_invent(args(name="spectrum-watch", input="hackrf", span=span)) == 0
        band = localbands.HANDHELDS[country]
        lo, hi = tuned.pop(0)
        tuned.clear()
        assert lo < band.low < band.high < hi < lo + 6e6


def test_pmr446_where_it_exists_and_where_nobody_knows(tuned, capsys):
    for country in ("IN", "VN", "GB"):
        assert cmd_invent(args(name="pmr446", input="hackrf", country=country)) == 0
        assert "no source" not in capsys.readouterr().err
    assert cmd_invent(args(name="pmr446", input="hackrf", country="TH")) == 0
    assert "no source here says whether PMR446 exists in Thailand" in capsys.readouterr().err
    assert {t for t in tuned if t} == {(446.0e6, 446.2e6)}


@pytest.mark.parametrize(
    "name, country", [("meteors", "US"), ("meteors", "JP"), ("echo-tof", "BR")]
)
def test_european_transmitters(tuned, capsys, name, country):
    assert cmd_invent(args(name=name, input="hackrf", country=country)) == 2
    assert "Give --freq" in capsys.readouterr().err and not tuned
    cmd_invent(args(name=name, input="hackrf", country=country, freq="100M"))
    assert tuned == [("iq", 100e6)]


def test_a_recording_is_read_everywhere(tmp_path, capsys):
    """Only a radio has a country: a log from Europe can be read in the USA."""
    log = tmp_path / "pmr.csv"
    row = "2026-12-26, 12:00:{:02d}, 446000000, 446200000, 12500, 100, " + ", ".join(["-70"] * 16)
    log.write_text("\n".join(row.format(s) for s in range(20)), encoding="utf-8")
    run = args(action="run", name="pmr446", input=str(log), country="US")
    assert cmd_invent(run) == 0
    assert json.loads(capsys.readouterr().out)


def test_lists_and_help(capsys):
    assert cmd_invent(args(action="live-list", country="US")) == 0
    out = capsys.readouterr().out
    assert "radio via direwolf at 144.390 MHz" in out
    assert "not in the USA: sdrdsp invent show pmr446" in out
    assert cmd_invent(args(action="list", country="JP")) == 0
    out = capsys.readouterr().out
    assert "(not there)" in out and "922 MHz" in out
    census = guide.describe("ism-census", REG["ism-census"], "NZ")
    assert "915-928 MHz: sensors and meters" in census and "868.3 MHz" not in census
    assert "868" not in str(guide.freqs("ism-census", "TH"))  # no source: nothing said
    assert "--span 902M:928M" in guide.guide("spectrum-watch", country="US")["tip"]
    assert "record rtlsdr 443M " in guide.guide("dmr", country="US")["get_input"]
    assert [f for f, _ in guide.freqs("clocks", "GB")] == [10e6, 60e3]


def test_catalogue_of_the_dashboard():
    from sdrdsp.panel import catalogue

    us = {i["name"]: i for i in catalogue("US")["inventions"]}
    assert us["aprs"]["live"]["freq"] == 144.39e6 and us["pmr446"]["live"]["absent"]
    assert not any(why is None for why in us["pmr446"]["guide"]["radios"].values())
    here = {i["name"]: i for i in catalogue()["inventions"]}
    assert here["pmr446"]["live"]["absent"] == "" and here["aprs"]["live"]["freq"] == 144.8e6


def test_sdrbox_has_the_same_table():
    """The dashboard tunes, guards and explains what sdrdsp then does."""
    folder = Path(__file__).resolve().parents[1] / "sdrbox" / "src" / "sdrbox" / "regions"
    tables = {n: yaml.safe_load((folder / f"itu{n}.yaml").read_text("utf-8")) for n in (2, 3)}
    sensors = {
        code: tuple(float(x[key].rstrip("M")) * 1e6 for key in ("low", "high", "freq"))
        for code, x in tables[3]["sensors"].items()
    }
    assert sensors == {c: (s.low, s.high, s.freq) for c, s in localbands.SENSORS.items()}
    unit = {"M": 1e6, "k": 1e3}
    for code in ("US", "CA", "BR", "JP", "AU", "NZ", "CN", "IN", "KR", "TH"):
        t = tables[localbands.region(code)]
        there = {**t["features"], **t["countries"].get(code, {})}
        there = {k[7:]: v for k, v in there.items() if k.startswith("invent-")}
        assert {n for n, v in there.items() if "never" in v} == {
            n for n in live.LIVE if local.absent(n, code)
        }
        for name in set(live.LIVE) - {"aprs"}:  # sdrbox has the `aprs:` table for that
            hz = there.get(name, {}).get("freq")
            want = float(hz[:-1]) * unit[hz[-1]] if hz else live.LIVE[name].freq
            assert live.plan(name, code).freq == pytest.approx(want), (code, name)
