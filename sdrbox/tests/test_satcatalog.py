"""The list of amateur satellites, and where the radio is tuned for a pass."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sdrbox.satcatalog import CatalogError, Downlink, Satellite, tuning

from sdrbox import satcatalog

EVENT = datetime(2027, 1, 2, 12, tzinfo=UTC)
AFTER = datetime(2027, 1, 20, tzinfo=UTC)
GUIDE = Path(__file__).parents[2] / "docs/amateur-satellites.md"


def config(**satellites):
    return SimpleNamespace(sections={"satellites": satellites})


def test_the_built_in_list_is_sound():
    catalog = satcatalog.builtin()
    assert len(catalog.satellites) > 25 and catalog.checked
    numbers = [s.norad for s in catalog.satellites]
    names = [satcatalog.satpass._norm(n) for s in catalog.satellites for n in s.names]
    assert len(set(numbers)) == len(numbers) and len(set(names)) == len(names)
    for sat in catalog.satellites:
        assert catalog.find(sat.name) is catalog.find(sat.norad) is sat
        for d in sat.downlinks:
            # Receivable: the amateur satellite bands of 2 m and 70 cm.
            assert 145.8e6 <= d.freq <= 146e6 or 435e6 <= d.freq <= 438e6, sat.name
        if sat.heard:
            assert 0 <= sat.heard[0] <= sat.heard[1]
        got = tuning(sat, AFTER)
        if got is None:
            assert all(d.event for d in sat.downlinks), sat.name


def test_each_transmitter_fits_its_recording():
    for sat in satcatalog.builtin().satellites:
        for when in (EVENT, AFTER):
            if (t := tuning(sat, when)) is None:
                continue
            assert t.channel in satcatalog.CHANNELS
            assert t.bytes_per_second <= 2e6
            for d in t.downlinks:
                away = abs(d.freq - t.freq)
                assert away >= satcatalog.BESIDE_HZ - 1, f"{sat.name}: on the middle"
                assert away + d.freq * satcatalog.DOPPLER + 4e3 < 0.35 * t.channel, sat.name


def test_morse_beside_the_packets_is_looked_for_too():
    """Many send their name in Morse on the channel of their packets. Two did on 27 December
    2026, and the box read nothing, as its list had only the packets."""
    for name in ("ORIGAMISAT-2", "MARINA", "KOSEN-1", "KOSTKA", "GRBBETA", "LASARSAT", "CROCUBE"):
        (link,) = satcatalog.builtin().find(name).downlinks
        assert "cw" in link.modes and len(link.modes) > 1, name


def test_the_guide_says_who_sends_morse():
    rows = {}
    for line in GUIDE.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) == 4 and cells[1].isdigit():
            rows[int(cells[1])] = cells[3]
    catalog = satcatalog.builtin().satellites
    assert set(rows) == {s.norad for s in catalog}
    for sat in catalog:
        assert ("Morse" in rows[sat.norad]) == any("cw" in d.modes for d in sat.downlinks), sat.name


def test_the_iss_during_its_picture_event_and_after():
    iss = satcatalog.builtin().find("iss")
    during, after = tuning(iss, EVENT), tuning(iss, AFTER)
    assert [d.modes for d in during.downlinks] == [("sstv",), ("afsk",)]  # both fit
    assert [d.freq for d in after.downlinks] == [437.825e6] and after.channel < during.channel
    only_2m = tuning(iss, EVENT, (144e6, 146e6))
    assert only_2m is None
    # Only one of them where the recording may not be that wide: the event.
    (one,) = tuning(iss, EVENT, widest=125e3).downlinks
    assert one.event and one.on(EVENT) and not one.on(AFTER)


def test_what_sdrdsp_is_told():
    link = Downlink(437.1e6, ("fsk", "gr"), 4800, 1200)
    assert link.to_plan() == {"freq": 437.1e6, "modes": ["fsk"], "baud": 4800, "deviation": 1200}
    assert Downlink(437.1e6, ("gr",)).to_plan() == {"freq": 437.1e6, "modes": []}


def test_the_stations_file_adds_and_leaves_out():
    mine = {"name": "MYSAT", "norad": 99999, "downlinks": [{"freq": "437.1M", "modes": ["fsk"]}]}
    catalog = satcatalog.load(config(add=[mine], skip=["ISS"]))
    assert catalog.find("mysat").downlinks[0].freq == 437.1e6
    assert catalog.find("ISS") is None and catalog.find("RS40S")
    assert "MYSAT" in satcatalog.names(["amateur"], catalog)
    assert satcatalog.names(["METEOR-M2-3", "MYSAT", "MYSAT"], catalog) == ("METEOR-M2-3", "MYSAT")
    # One of the list with its own frequency instead.
    moved = {"name": "ISS", "norad": 25544, "downlinks": [{"freq": "145.8M", "mode": "sstv"}]}
    assert satcatalog.load(config(add=[moved])).find("ISS").downlinks[0].freq == 145.8e6
    assert satcatalog.load(None) is satcatalog.load(config()) is satcatalog.builtin()


@pytest.mark.parametrize(
    "change, why",
    [
        ({"name": "../x"}, "bad satellite name"),
        ({"norad": "soon"}, "catalogue number"),
        ({"downlinks": []}, "one to eight"),
        ({"downlinks": ["437.1M"]}, "freq and modes"),
        ({"downlinks": [{"freq": "437.1M"}]}, "modes are"),
        ({"downlinks": [{"freq": "437.1M", "modes": ["ssb"]}]}, "got ssb"),
        ({"downlinks": [{"freq": "437.1", "modes": ["cw"], "power": 1}]}, "unknown power"),
        ({"downlinks": [{"freq": "437.1M", "modes": ["fsk"], "baud": 56000}]}, "1200 to 9600"),
        ({"downlinks": [{"freq": "437.1M", "modes": ["fsk"], "deviation": 1}]}, "deviation"),
        ({"downlinks": [{"freq": "437.1M", "modes": ["cw"], "from": "noon"}]}, "not a time"),
        (
            {"downlinks": [{"freq": "437.1M", "modes": ["cw"], "from": "2027-01-02",
                            "until": "2027-01-01"}]},
            "until lies before",
        ),
    ],
)  # fmt: skip
def test_mistakes_are_named(change, why):
    good = {"name": "MYSAT", "norad": 99999, "downlinks": [{"freq": "437.1M", "modes": ["cw"]}]}
    satcatalog.load(config(add=[good]))
    with pytest.raises(CatalogError, match=why):
        satcatalog.load(config(add=[{**good, **change}]))


def test_more_mistakes():
    with pytest.raises(CatalogError, match="not in the list"):
        satcatalog.load(config(skip=["NOSUCH"]))
    with pytest.raises(CatalogError, match="add is a list"):
        satcatalog.load(config(add={"name": "x"}))
    with pytest.raises(CatalogError, match="mapping"):
        satcatalog.load(SimpleNamespace(sections={"satellites": ["ISS"]}))


def test_two_transmitters_leave_the_middle_free():
    sat = Satellite("X", 1, (Downlink(437.1e6, ("cw",)), Downlink(437.144e6, ("fsk",))))
    t = tuning(sat, AFTER)
    assert t.freq == 437.122e6 and len(t.downlinks) == 2
    near = Satellite("X", 1, (Downlink(437.1e6, ("cw",)), Downlink(437.11e6, ("fsk",))))
    t = tuning(near, AFTER)
    assert min(abs(d.freq - t.freq) for d in t.downlinks) >= 22e3 - 1
