"""The rules of the country the box stands in: the Ham radio page and the TX page."""

import contextlib
import time

import pytest
import yaml
from test_dashboard import expect, go, log_in, page, server  # noqa: F401
from test_dashboard_polish import PHONE, browser_page, no_sideways_scroll

from sdrbox import gpsplace

GENEVA = {"lat": 46.204, "lon": 6.143}
COMO = {"lat": 45.8081, "lon": 9.0852, "alt": 200.0}
ANNEMASSE = {"lat": 46.194, "lon": 6.235}  # France, a kilometre from Geneva


@contextlib.contextmanager
def standing(server, where):  # noqa: F811
    """The box in another place, as after an edit of its stations file."""
    before = server["stations"].read_text()
    try:
        data = yaml.safe_load(before)
        server["stations"].write_text(yaml.safe_dump({**data, "location": where}, sort_keys=False))
        yield
    finally:
        server["stations"].write_text(before)


def test_the_rules_here_and_across_the_border(page, server):  # noqa: F811
    log_in(page)
    with standing(server, {"lat": 46.204, "lon": 6.143}):
        page.goto(server["url"] + "/ham")
        here = page.locator("#cr-here")
        expect(here).to_contain_text("Switzerland, JN36be · licence CH-HB9", timeout=20000)
        expect(here).to_contain_text("on the air as HB9GUS")
        expect(page.locator("#cr-there")).to_contain_text("France starts")
        expect(page.locator("#cr-there")).to_contain_text("There you are F/HB9GUS")
        rows = page.locator("#cr-table tr")
        for only_here in ("1850–2000 kHz", "70–70.0375 MHz"):
            expect(rows.filter(has_text=only_here)).to_contain_text("not allowed")
        page.select_option("#cr-to", "GB")
        expect(page.locator("#cr-there")).to_contain_text("M/HB9GUS", timeout=20000)
        few = rows.count()
        page.uncheck("#cr-diff")  # 30 m and others are the same in both
        assert rows.count() > few
        page.select_option("#cr-to", "US")
        expect(page.locator("#cr-there")).to_contain_text("W?/HB9GUS", timeout=20000)
        expect(rows.filter(has_text="144.1–146 MHz")).to_contain_text("digital up to 20 kHz wide")
        expect(page.locator("#cr-table")).to_contain_text("United States")
        page.get_by_text("Unattended stations, sources").click()
        expect(page.locator("#cr-unattended")).to_contain_text("OFCOM")
        assert page.locator("#cr-sources a[href^=https]").count() > 2


def test_a_change_on_a_date_is_listed(page, server):  # noqa: F811
    """With made-up answers, so that the test does not depend on the day."""

    def answer(route):
        got = route.fetch()
        data = got.json()
        row = {"name": "23 cm", "low": 1258e6, "high": 1296e6, "power": "0.0199 W EIRP"}
        data["rules"]["coming"] = [{**row, "from": "2028-06-27", "country": "FR"}]
        data["rules"]["clock"] = "The clock <b>is not set</b>."
        route.fulfill(response=got, json=data)

    log_in(page)
    page.route("**/api/rules*", answer)
    page.goto(server["url"] + "/ham")
    coming = page.locator("#cr-coming li")
    expect(coming).to_have_count(1, timeout=20000)
    expect(coming).to_have_text("From 2028-06-27: 1258–1296 MHz (23 cm), 0.0199 W EIRP")
    expect(page.locator("#cr-warn")).to_contain_text("The clock <b>is not set</b>.")


def test_calling_and_emergency_frequencies(page, server):  # noqa: F811
    log_in(page)
    with standing(server, {"lat": 46.204, "lon": 6.143}):
        page.goto(server["url"] + "/ham")
        table = page.locator("#cr-ch-table")
        expect(page.locator("#cr-ch-where")).to_contain_text("in Switzerland", timeout=20000)
        rows = table.locator("tr")
        expect(rows.filter(has_text="29.600")).to_contain_text("145.500 · 433.500")
        expect(rows.filter(has_text="National emergency traffic FM")).to_have_count(2)  # FR too
        expect(table).to_contain_text("Other services: listen only, never transmit")
        expect(rows.filter(has_text="rescue services")).to_contain_text("161.300")
        expect(page.locator("#cr-ch-listen")).to_contain_text("Aeronautical radio")
        # It follows the country that is compared: France first, then the USA.
        expect(table).to_contain_text("in France only")
        expect(table).to_contain_text("145.4625")
        page.select_option("#cr-to", "US")
        expect(table).to_contain_text("in United States only", timeout=20000)
        expect(table).to_contain_text("146.520")
        expect(table).not_to_contain_text("145.4625")
        page.get_by_text("Unattended stations, sources").click()
        assert page.locator("#cr-sources a[href*='iaru-r1.org']").count()
        # A click opens the RF map there; it tunes nothing.
        table.get_by_role("link", name="161.300", exact=True).click()
        page.wait_for_url("**/spectrum?rx_hz=161300000#p-rf-map")
        expect(page.locator("#rm-freq")).to_have_value("161.3M", timeout=20000)


def test_frequencies_on_a_phone(server):  # noqa: F811
    with standing(server, ANNEMASSE), browser_page(server, PHONE) as pg:
        log_in(pg)
        go(pg, "ham")
        expect(pg.locator("#cr-ch-where")).to_contain_text("in France", timeout=20000)
        expect(pg.locator("#cr-ch-listen")).to_contain_text("ask the regulator")
        pg.locator("#cr-channels").scroll_into_view_if_needed()
        no_sideways_scroll(pg)


def test_abroad_on_a_phone_and_on_the_transmit_page(server):  # noqa: F811
    with standing(server, ANNEMASSE), browser_page(server, PHONE) as pg:
        log_in(pg)
        go(pg, "ham")
        expect(pg.locator("#cr-here")).to_contain_text("on the air as F/HB9GUS", timeout=20000)
        expect(pg.locator("#cr-warn")).to_contain_text("both allow")
        pg.locator("#cr-card").scroll_into_view_if_needed()
        no_sideways_scroll(pg)
        pg.goto(server["url"] + "/tx")
        pg.select_option("#t-mode", "cw")
        pg.fill("#t-freq", "432.5")
        pg.check("#t-dummy")
        pg.click("#arm")
        expect(pg.locator("#plan")).to_contain_text("F/HB9GUS", timeout=30000)
        expect(pg.locator("#plan")).to_contain_text("France")
        expect(pg.locator("body")).to_contain_text("not unattended abroad")
        no_sideways_scroll(pg)
        pg.fill("#t-confirm", "I/HB9GUS")
        expect(pg.locator("#fire")).to_be_disabled()
        pg.fill("#t-confirm", "f/hb9gus")
        expect(pg.locator("#fire")).to_be_enabled()


@pytest.fixture
def gps_says_como(server, monkeypatch):  # noqa: F811
    """A made-up GPS fix in Italy for a box whose position is in Geneva."""
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(server["stations"].with_name("location.yaml")))
    with standing(server, GENEVA):
        gpsplace.record({**COMO, "time": time.time()})
        yield
    gpsplace.fix_file().unlink()
    gpsplace.dismissed_file().unlink(missing_ok=True)


def test_a_dismissed_gps_position(server, gps_says_como):  # noqa: F811
    with browser_page(server, PHONE) as pg:
        log_in(pg)
        go(pg, "ham")
        expect(pg.locator("#cr-warn")).to_contain_text(
            "No transmitting now: the GPS puts the box in Italy", timeout=20000
        )
        pg.goto(server["url"] + "/tx")
        expect(pg.locator("#gps-why")).to_contain_text("in Italy", timeout=20000)
        expect(pg.locator("#gps-why")).to_contain_text("saved position is in Switzerland")
        expect(pg.locator("#gps-save")).to_have_text("Save the GPS position (Italy)")
        expect(pg.locator("#off")).to_be_hidden()  # nothing else is missing
        expect(pg.locator("#arm")).to_be_disabled()
        no_sideways_scroll(pg)
        pg.click("#gps-dismiss")
        expect(pg.locator("#gps-card")).to_be_hidden(timeout=20000)
        expect(pg.locator("#arm")).to_be_enabled()
        expect(pg.locator("#limits")).to_contain_text("says Italy, dismissed on")
        expect(pg.locator("#limits")).to_contain_text("(dashboard, 127.0.0.1)")
        expect(pg.locator("#audit")).to_contain_text("gps-dismissed")


def test_a_saved_gps_position(page, server, gps_says_como):  # noqa: F811
    log_in(page)
    page.goto(server["url"] + "/tx")
    page.click("#gps-save", timeout=20000)
    expect(page.locator("#gps-card")).to_be_hidden(timeout=20000)
    expect(page.locator("#limits")).to_contain_text("Italy")
    expect(page.locator("#limits")).to_contain_text("agrees with the saved position")
    expect(page.locator("#arm")).to_be_enabled()
    saved = yaml.safe_load(server["stations"].read_text())["location"]
    assert (saved["lat"], saved["lon"]) == (COMO["lat"], COMO["lon"])
