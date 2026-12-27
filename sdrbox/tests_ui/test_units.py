"""Distances in km or miles, the switch for one browser, locators and power side by side."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import contextlib
import json
import re
import urllib.request

import yaml
from test_dashboard import TOKEN, api, expect, go, log_in, page, server, show  # noqa: F401
from test_dashboard_polish import PHONE, browser_page, no_sideways_scroll

GENEVA = {"lat": 46.204, "lon": 6.143}


def move(server, where):
    """Save a position, which also makes the box read its stations file again."""
    req = urllib.request.Request(
        server["url"] + "/api/location",
        data=json.dumps(where).encode(),
        method="PUT",
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "X-Sdrbox": "1",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        assert r.status == 200


@contextlib.contextmanager
def box_in_miles(server):
    """The box in Geneva with `units: miles` in its stations file."""
    before = server["stations"].read_text()
    data = {**yaml.safe_load(before), "units": "miles"}
    server["stations"].write_text(yaml.safe_dump(data, sort_keys=False))
    try:
        move(server, GENEVA)
        assert api(server, "/api/status")["units"] == "miles"
        yield
    finally:
        server["stations"].write_text(before)
        move(server, yaml.safe_load(before)["location"])
        server["stations"].write_text(before)


def test_miles_from_the_stations_file_and_km_in_this_browser(page, server):
    log_in(page)
    with box_in_miles(server):
        page.goto(server["url"] + "/ham")
        switch = page.locator("#units")
        expect(switch).to_have_value("miles", timeout=15000)
        there = page.locator("#cr-there")
        expect(there).to_contain_text(re.compile(r"France starts \d\.\d mi to the"), timeout=20000)
        expect(page.locator("#cr-here")).to_contain_text("Switzerland, JN36be · licence")
        # The regulator's value first, and its conversion only where one side counts ERP.
        rows = page.locator("#cr-table tr")
        expect(rows.filter(has_text="135.7")).to_contain_text("1 W ERP (1.64 W EIRP)")
        assert "PEP (" not in page.locator("#cr-table").inner_text()
        show(page, "#hw-card")
        expect(page.locator("#hw-pos")).to_contain_text("(JN36be)", timeout=20000)
        expect(page.locator("#hw-card")).to_contain_text(re.compile(r"\d mi away"), timeout=20000)
        expect(page.locator("#hw-beacons")).to_contain_text("within 311 mi")
        assert not re.search(r"\d ?km(?!/s)\b", page.inner_text("main"))
        # The map page follows the box too, then this browser asks for km.
        page.goto(server["url"] + "/map")
        expect(switch).to_have_value("miles", timeout=15000)
        expect(page.locator("#list-body")).to_contain_text(" mi", timeout=15000)
        page.select_option("#units", "km")
        expect(page.locator("#list-body")).to_contain_text(" km", timeout=15000)
        page.goto(server["url"] + "/ham")
        expect(switch).to_have_value("km")
        expect(there).to_contain_text(re.compile(r"France starts \d\.\d km to the"), timeout=20000)
        # Back to what the box says: nothing is kept.
        page.select_option("#units", "miles")
        expect(there).to_contain_text(" mi to the", timeout=20000)
        assert page.evaluate("localStorage.getItem('sdrbox.units')") is None


def test_every_page_in_miles_on_a_phone(server):
    with browser_page(server, PHONE) as pg:
        log_in(pg)
        expect(pg.locator("#units")).to_have_value("km")  # no line in the file, a Swiss licence
        pg.select_option("#units", "miles")
        expect(pg.locator("#live")).to_have_text("live", timeout=15000)
        expect(pg.locator("#units")).to_have_value("miles")
        no_sideways_scroll(pg)
        go(pg, "spectrum")
        show(pg, "#rm-radius")
        assert pg.locator("#rm-radius option[value='40k']").inner_text() == "25 mi around"
        assert pg.input_value("#rm-radius") == "15k"  # the value stays in km
        show(pg, "#r3-compass")
        expect(pg.locator("#r3-compass-key")).to_contain_text("click a direction", timeout=30000)
        rings = [t for t in pg.locator("#r3-compass text").all_text_contents() if t[0].isdigit()]
        assert rings and all(t.endswith(" mi") for t in rings), rings  # the unit at every ring
        no_sideways_scroll(pg)


def test_the_location_form_shows_the_locator(page, server):
    log_in(page)
    go(page, "ham")
    show(page, "#hw-move")
    page.click("#hw-move summary")
    page.fill("#hw-lat", "46,204")
    expect(page.locator("#hw-loc")).to_have_value("")
    page.fill("#hw-lon", "6.143")
    expect(page.locator("#hw-loc")).to_have_value("JN36be")
    page.fill("#hw-lat", "95")
    expect(page.locator("#hw-loc")).to_have_value("")


def test_numbers_and_sentences(page, server):
    """sdrboxUnits itself: round numbers, small distances, sentences of the box."""
    log_in(page)
    said = """() => {
      const u = sdrboxUnits;
      return [u.dist(12.3), u.dist(5, 0), u.dist(500, 0), u.tall(300), u.near(120), u.near(4000),
        u.area(100), u.speed(100), u.speed(100, true), u.bar(5000).text, u.bar(700).text,
        u.words("open to 500/1000-2,000 km, 12 km², gusts 90 km/h, wind 400 km/s, 120 N/km, 2 m band"),
        sdrboxPlace.locator(46.204, 6.143, 8), sdrboxPlace.locator(-90, -180)];
    }"""
    expect(page.locator("#units")).to_have_value("km")
    assert page.evaluate(said) == [
        "12.3 km", "5 km", "500 km", "300 m", "120 m", "4.0 km", "100 km²", "100 km/h",
        "100 km/h", "5 km", "500 m",
        "open to 500/1000-2,000 km, 12 km², gusts 90 km/h, wind 400 km/s, 120 N/km, 2 m band",
        "JN36be78", "AA00aa",
    ]  # fmt: skip
    page.select_option("#units", "miles")
    expect(page.locator("#live")).to_have_text("live", timeout=15000)
    assert page.evaluate(said) == [
        "7.6 mi", "3.1 mi", "311 mi", "984 ft", "394 ft", "2.5 mi", "39 mi²", "62 mph",
        "54 kt", "2 mi", "2000 ft",
        "open to 311/621-1,243 mi, 4.6 mi², gusts 56 mph, wind 400 km/s, 120 N/km, 2 m band",
        "JN36be78", "AA00aa",
    ]  # fmt: skip
