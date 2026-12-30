"""The panel "Weather satellites" of the Decoders page (static/weathersats.js) and the Point
page with a dish, against `sdrbox serve --simulate demo`. Orbits and places are made up."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import json
import re

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401
from test_dashboard_polish import no_sideways_scroll
from test_point_page import point  # noqa: F401


def scheduled(page):
    """The box's own answer, with a schedule for Elektro-L3 as docs/weather-satellites.md
    has it: only chosen broadcasts are recorded."""
    asked, on = [], set()

    def rows(route):
        got = route.fetch().json()
        for s in got["satellites"]:
            if s["name"] == "ELEKTRO-L3":
                s["schedule"] = "elektro"
                for i, p in enumerate(s["passes"]):
                    p.update(record=i in on, status="planned" if i in on else None)
        page.seen = got
        route.fulfill(json=got)

    def choose(route):
        body = json.loads(route.request.post_data)
        asked.append(body)
        sat = next(s for s in page.seen["satellites"] if s["name"] == body["satellite"])
        i = [p["start"] for p in sat["passes"]].index(body["start"])
        (on.add if body["record"] else on.discard)(i)
        route.fulfill(json={"ok": True})

    page.route("**/api/weathersats", rows)
    page.route("**/api/weathersats/choose", choose)
    return asked


def test_the_panel_says_what_is_sent_and_records_what_is_chosen(page):
    asked = scheduled(page)
    log_in(page)
    go(page, "decode")
    show(page, "#ws-card")
    metop = page.locator("#ws-list section").filter(
        has=page.get_by_role("heading", name="METOP-B", exact=True)
    )
    expect(metop).to_contain_text("1701.3 MHz", timeout=15000)
    expect(metop).to_contain_text("Dish of 70 cm")
    expect(metop).to_contain_text("No schedule records it yet")
    expect(metop.get_by_role("button", name=re.compile("^Record"))).to_have_count(0)
    expect(metop.get_by_role("link", name="Point at METOP-B")).to_have_attribute(
        "href", "/point?sat=METOP-B&freq=1701300000&width=3500000"
    )
    geo = page.locator("#ws-list section").filter(
        has=page.get_by_role("heading", name="ELEKTRO-L3")
    )
    expect(geo).to_contain_text(re.compile(r"It stands still: aim at \d+° from true north"))
    record = geo.get_by_role("button", name=re.compile("^Record ELEKTRO-L3"))
    expect(record).to_have_count(3)
    record.nth(1).click()
    expect(geo.get_by_role("button", name=re.compile("^Leave out ELEKTRO-L3"))).to_have_count(1)
    expect(geo).to_contain_text("will be recorded")
    geo.get_by_role("button", name=re.compile("^All 1[12]")).click()
    expect(geo.get_by_role("list").nth(1).get_by_role("listitem")).to_have_count(12)
    geo.get_by_role("button", name=re.compile("^Leave out")).click()
    expect(geo.get_by_role("button", name=re.compile("^Leave out"))).to_have_count(0)
    assert [a["record"] for a in asked] == [True, False] and asked[0]["start"] == asked[1]["start"]
    page.locator("#ws-others summary").click()
    expect(page.locator("#ws-off")).to_contain_text("NOAA-19 switched off on")
    expect(page.locator("#ws-error")).to_be_hidden()
    page.set_viewport_size({"width": 390, "height": 844})
    no_sideways_scroll(page)


def test_the_point_page_aims_a_dish_at_a_satellite_that_stands_still(point):
    page = point("?sat=ELEKTRO-L3&freq=1691000000&width=441000")
    now = page.locator("#p-now")
    expect(now).to_contain_text("Listen to")
    page.fill("#p-dish", "80")
    page.press("#p-dish", "Enter")
    expect(now).to_contain_text("A dish of 80 cm has a beam of 16°")
    expect(page.locator("circle", has_text="The beam of the dish")).to_have_count(1)
    lrit = now.get_by_role("button", name=re.compile("^LRIT"))
    expect(lrit).to_have_attribute("aria-pressed", "true")
    # The carrier that is always there, to aim with.
    now.get_by_role("button", name=re.compile("1693 MHz")).click()
    expect(page.locator("#m-freq")).to_have_value("1693")
    lrit.click()
    expect(page.locator("#m-freq")).to_have_value("1691")
    page.click("#m-go")
    page.wait_for_function("() => window.meter && meter.readyState === 1")
    near = page.evaluate("new URLSearchParams(meter.url.split('?')[1]).get('near')")
    assert near.split(":")[0] == "1691000000" and 441e3 < float(near.split(":")[1]) < 560e3
    # The phone sits at the back of the dish, whose beam is 25° higher.
    page.fill("#p-lift", "25")
    page.press("#p-lift", "Enter")
    page.click("#c-go")
    expect(page.locator("#c-more")).to_be_visible()
    page.evaluate("held(0, 5, 0)")
    page.wait_for_function("() => Math.abs(sdrpoint.state().tilt - 30) < 0.6")
    no_sideways_scroll(page)


def test_a_link_to_a_satellite_does_not_wait_for_the_reception_map(point):
    """The box reads its whole reception for the other directions, on a slow one for long."""
    held = []
    point().route("**/api/point/aims", held.append)
    page = point("?sat=ELEKTRO-L3&freq=1691000000&width=441000")
    expect(page.locator("#p-now")).to_contain_text("Listen to")
    page.get_by_role("button", name="Hunt", exact=True).click()
    aims = page.locator("#a-what")
    aims.select_option("typed")
    known = aims.locator("optgroup option")
    expect(known).to_have_count(0)
    assert len(held) == 1
    near = {"name": "Made-up beacon", "freq": 144.4e6, "mode": "CW", "km": 12, "bearing": 80}
    held[0].fulfill(json={"stations": [near], "weak": None, "skyline": None})
    expect(known).to_have_count(1)  # they come later, and what was chosen stays
    expect(aims).to_have_value("typed")


def test_the_meter_reads_along_while_a_station_records(point):
    page = point()
    page.evaluate("window.source = 'growing'")
    page.route("**/api/spectrum/sources", lambda r: r.fulfill(json={"devices": [
        {"name": "dish", "driver": "airspy", "ok": False, "why": "elektro uses it",
         "recording": {"station": "elektro", "freq": 1691e6, "rate": 2.5e6}},
        {"name": "stick", "driver": "rtlsdr", "ok": False, "why": "adsb uses it", "recording": None},
    ]}))  # fmt: skip
    page.goto(page.url.split("?")[0] + "?sat=ELEKTRO-L3&freq=1691000000&width=441000")
    radio = page.locator("#m-radio")
    expect(radio).to_have_value("dish")
    expect(radio.locator("option:not([disabled])")).to_have_count(1)
    expect(radio).to_contain_text("records 1691 MHz, the meter reads along")
    page.evaluate("window.source = 'growing'")
    page.click("#m-go")
    page.wait_for_function("() => window.meter && meter.readyState === 1")
    expect(page.locator("#m-info")).to_contain_text("The radio records")
    # A signal wider than what is received: its middle counts.
    level = page.evaluate("""() => sdrboxMeter.measure({}, {near: {hz: -8e5, step: 1e3,
      mean: Array(1601).fill(-5000), peak: Array(1601).fill(-5000)}, noise: -70}, 0, 2.6e6).level""")
    assert abs(level + 50) < 0.01
    # Too strong: the gain belongs to the station, so the page does not touch it.
    for _ in range(8):
        page.evaluate("meter.near({level: -40, full: 0.01})")
    expect(page.locator("#m-info")).to_contain_text("lower the gain of the station")
