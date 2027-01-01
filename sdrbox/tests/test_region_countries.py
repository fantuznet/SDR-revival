"""What one country of an ITU region has different: FM broadcasting, handhelds."""

import pytest

from sdrbox import capabilities, gain, gainmodel, hamwx, openwebrx, regions, survey
from sdrbox import config as cfg


def conf(**sections):
    return cfg.Config({}, {}, sections=sections)


def there(country):
    return conf(licence={"country": country})


@pytest.mark.parametrize(
    "country, low, high",
    [("CH", 87.5, 108), ("US", 87.5, 108), ("BR", 76, 108), ("JP", 76, 99), ("AU", 87, 108)],
)
def test_fm_broadcast_has_the_edges_of_the_country_everywhere(country, low, high):
    c = there(country)
    edges = (low * 1e6, high * 1e6)
    assert regions.fm_band(c) == edges
    prof = openwebrx.section_for(c).profiles["fm"]
    assert (prof.low, prof.high) == edges and low * 1e6 <= prof.start_freq <= high * 1e6
    group, name, *band = survey.local_bands(c)["fm"]
    assert (group, name) == ("Broadcast", f"FM broadcast {low:g}-{high:g} MHz")
    assert tuple(band) == edges
    table = hamwx.bands_for(c)
    assert next(b[:2] for b in table if b[2] == "FM broadcast") == edges
    for mhz in (77, 87.2, 98, 104):
        inside = low <= mhz < high
        assert (hamwx.band_of(mhz * 1e6, table) == "FM broadcast") is inside, mhz
        assert (gainmodel.band_of(mhz * 1e6, regions.fm_band(c)) == "fm") is inside, mhz
    assert gainmodel.band_range("fm", regions.fm_band(c)) == edges


@pytest.mark.parametrize("country", ["CH", "JP", "BR", "AU"])
@pytest.mark.parametrize("driver", ["airspy", "hackrf", "bladerf"])
def test_the_fm_windows_together_show_the_whole_band(country, driver):
    """A window is 10 MHz at most, of which 90 % can be used."""
    c = there(country)
    low, high = regions.fm_band(c)
    windows = []
    for pid, prof in openwebrx.section_for(c).profiles.items():
        assert prof.low <= prof.start_freq <= prof.high, pid
        if pid.startswith("fm"):
            center, rate = openwebrx.fit(prof, openwebrx.DEVICE_TYPES[driver])
            windows.append((center - rate * 0.45, center + rate * 0.45))
            assert abs(center - prof.start_freq) < rate / 2
    reached = low
    for start, end in sorted(windows):
        assert start <= reached, windows
        reached = max(reached, end)
    assert reached >= high


def test_a_gain_is_kept_for_the_fm_band_of_the_country():
    raw = {"devices": {"d": {"match": {"driver": "rtlsdr"}}},
           "stations": {"s": {"device": "d", "run": "sdrdsp", "command": "rx", "mode": "wbfm",
                              "freq": "80M"}}}  # fmt: skip
    for sections, band in (({}, "~80M"), ({"licence": {"country": "JP"}}, "fm")):
        c = cfg.parse({**raw, **sections})
        assert gain.where(c.stations["s"], c.devices["d"], c)[0] == band
    # The Brazilian part of the band is no noise band of its own.
    assert "fm-ext" not in survey.local_bands(there("BR"))


@pytest.mark.parametrize("country", ["JP", "AU", "NZ", "CN", "US"])
def test_no_pmr446_where_there_is_none(country):
    c = there(country)
    assert "pmr446" not in openwebrx.section_for(c).profiles
    assert "pmr446" not in survey.local_bands(c)
    assert "PMR446" not in [b[2] for b in hamwx.bands_for(c)]


@pytest.mark.parametrize("country", ["CH", "IN", "VN", "TH"])
def test_pmr446_where_it_exists_or_nobody_knows(country):
    c = there(country)
    assert "pmr446" in openwebrx.section_for(c).profiles and "pmr446" in survey.local_bands(c)


def test_a_region_named_without_a_country_keeps_what_is_common():
    c = conf(regions=["ITU3"])
    p = openwebrx.section_for(c).profiles
    assert "pmr446" in p and p["fm"].low == 87_000_000


def test_a_local_file_can_do_it_for_one_country(tmp_path, monkeypatch):
    text = "code: ITU3\nname: x\nitu_region: 3\nwithout: [lw]\ncountries:\n"
    (tmp_path / "itu3.yaml").write_text(
        text + "  TH: {without: [cb], profiles: {2m: {high: 146.5M}}, aprs: {freq: 144.4M}}\n"
    )
    monkeypatch.setenv("SDRBOX_REGIONS_DIR", str(tmp_path))
    thai, other = (openwebrx.section_for(there(c)).profiles for c in ("TH", "KR"))
    assert "cb" not in thai and "cb" in other and "lw" not in thai
    assert (thai["2m"].high, other["2m"].high) == (146_500_000, 146_000_000)
    assert regions.features(there("TH")) == {"aprs": {"freq": 144_400_000}}
    said = regions.describe(regions.known()["ITU3"])
    assert "Left out in TH: cb" in said and "Other profiles in TH: 2m" in said
    for bad in ("TH: {without: cb}", "TH: {profiles: [2m]}", "TH: [cb]"):
        (tmp_path / "itu3.yaml").write_text(text + f"  {bad}\n")
        with pytest.raises(regions.ConfigError, match="malformed region"):
            regions.known()


@pytest.mark.parametrize("country, mode", [("CH", "nbfm"), ("US", "am"), ("JP", None)])
def test_cb_quick_starts_by_country(country, mode):
    offered = {f.id: f for f in capabilities.features_for(there(country))}
    watch = offered.get("watch-cb")
    assert (watch and watch.fields["mode"]) == mode
    assert ("cb-packet" in offered) is (country == "CH")


def test_cb_data_channels_in_switzerland():
    swiss = conf(regions=["CH"])
    prof = openwebrx.section_for(swiss).profiles["cb-data"]
    assert (prof.low, prof.start_freq, prof.high) == (27_205_000, 27_235_000, 27_255_000)
    assert prof.start_mod == "packet" and prof.group == "pmr"
    assert "cb" in survey.local_bands(swiss)
    assert "cb-data" not in openwebrx.section_for(conf(regions=["US"])).profiles
