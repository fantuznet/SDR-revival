"""The panel "Who gets which radio" and the question before a start, in a real browser."""

import datetime as dt
import itertools
import os
import re
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml
from test_dashboard import EXAMPLE, TOKEN, expect, free_port, log_in, playwright


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """A demo box with two schedules that want the same radio at the same time."""
    tmp = tmp_path_factory.mktemp("plan")
    data = yaml.safe_load(EXAMPLE.read_text())
    data["satellites"] = {"tle_file": str(EXAMPLE.parents[1] / "tests" / "data" / "sats.tle")}
    for schedule in data["schedules"].values():
        schedule["enabled"] = False

    def at(minutes):
        return (dt.datetime.now() + dt.timedelta(minutes=minutes)).strftime("%H:%M")

    data["schedules"] |= {
        "evening-aprs": {"station": "aprs-airspy", "at": at(150), "duration": "50m"},
        "club-net": {"station": "ships", "at": at(170), "duration": "45m", "priority": -5},
    }
    (tmp / "stations.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    (tmp / "token").write_text(TOKEN + "\n")
    port = free_port()
    options = {
        "--host": "127.0.0.1",
        "--port": port,
        "--token-file": tmp / "token",
        "--health-log": tmp / "health.log",
        "--data-dir": tmp / "data",
        "--db": tmp / "messages.db",
    }
    command = [sys.executable, "-m", "sdrbox.cli", "--config", str(tmp / "stations.yaml")]
    command += ["--simulate", "demo", "serve", *(str(x) for kv in options.items() for x in kv)]
    with (tmp / "server.log").open("w") as log:
        proc = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(150):
            try:
                urllib.request.urlopen(url + "/api/auth", timeout=1).close()
                break
            except OSError:
                assert proc.poll() is None, (tmp / "server.log").read_text()[-3000:]
                time.sleep(0.1)
        yield {"url": url}
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)


@pytest.fixture
def page(server):
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        pg = browser.new_page()
        errors = []
        pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(server["url"])
        log_in(pg)
        expect(pg.locator("#live")).to_have_text("live", timeout=15000)
        pg.locator("#rp-card").scroll_into_view_if_needed()
        expect(lane(pg, "hackrf")).to_be_visible(timeout=15000)
        yield pg
        browser.close()
        # A question comes as a 409, a wrong token as a 401. Everything else is a bug.
        assert [e for e in errors if not re.search("status of 40[19]", e)] == []


def lane(page, radio):
    return page.locator(f'.rp-radio[data-radio="{radio}"]')


def start(page, station):
    page.locator(f'#stations button[data-station="{station}"][data-action="start"]').click()


def test_each_radio_says_who_has_it_and_what_is_left_out(page):
    assert page.locator(".rp-radio").count() == page.evaluate("lastStatus.devices.length")
    expect(lane(page, "hackrf")).to_contain_text("runs explore")
    expect(lane(page, "airspy")).to_contain_text("the schedule evening-aprs")
    expect(page.locator("#rp-warn")).to_contain_text("The schedule club-net")
    expect(page.locator("#rp-warn")).to_contain_text("is left out: the schedule evening-aprs")
    page.locator("#rp-more summary").click()
    row = page.locator("#rp-table tr", has_text="evening-aprs")
    expect(row.first).to_contain_text("borrows it from wide")
    # A block says what it is, also on a phone, where nothing hovers.
    lane(page, "airspy").locator(".rp-planned").first.dispatch_event("click")
    expect(page.locator("#rp-read")).to_contain_text("The schedule evening-aprs (aprs-airspy)")
    # In which order radios are given out stands in the panel.
    assert page.locator("#rp-rules li").count() >= 5


def test_book_a_radio_and_a_start_asks_first(page):
    lane(page, "hackrf").get_by_role("button", name="Book").click()
    expect(page.locator("#rp-check")).to_contain_text("explore stops now and gets the radio back")
    page.fill("#rp-note", "SDR++ on <b>my</b> laptop")
    page.select_option("#rp-long", "60")
    page.get_by_role("button", name="Book it").click()
    expect(lane(page, "hackrf")).to_contain_text("booked: SDR++ on <b>my</b> laptop until")
    expect(lane(page, "hackrf")).to_contain_text("then back to explore")

    # A start of a station there asks first. "Leave it" changes nothing.
    ask = page.locator("#radio-ask")
    start(page, "explore")
    expect(ask).to_contain_text("hackrf is in use")
    expect(ask).to_contain_text("SDR++ on <b>my</b> laptop")
    expect(ask.get_by_role("button", name="Leave it")).to_be_focused()
    ask.get_by_role("button", name="Leave it").click()
    expect(ask).to_have_count(0)
    expect(lane(page, "hackrf")).to_contain_text("booked:")

    # Half an hour more, then the radio is taken after all.
    end = lane(page, "hackrf").locator("[data-more]").get_attribute("data-end")
    lane(page, "hackrf").locator("[data-more]").click()
    expect(lane(page, "hackrf").locator("[data-more]")).not_to_have_attribute("data-end", end)
    start(page, "explore")
    ask.get_by_role("button", name="Take the radio now").click()
    page.locator("#rp-card").scroll_into_view_if_needed()  # a panel out of sight is not drawn
    expect(lane(page, "hackrf")).to_contain_text("runs explore", timeout=15000)
    expect(lane(page, "hackrf").get_by_role("button", name="Book")).to_be_visible()


def test_a_start_can_wait_for_the_end_of_a_booking(page):
    lane(page, "bladerf").get_by_role("button", name="Book").click()
    page.select_option("#rp-long", "10")
    page.get_by_role("button", name="Book it").click()
    expect(lane(page, "bladerf")).to_contain_text("booked:")
    start(page, "vhf-uhf")
    page.locator("#radio-ask").get_by_role("button", name=re.compile("^Start it at")).click()
    expect(lane(page, "bladerf")).to_contain_text("then back to vhf-uhf")
    lane(page, "bladerf").get_by_role("button", name="End booking").click()
    expect(lane(page, "bladerf")).to_contain_text("runs vhf-uhf", timeout=15000)


def test_a_booking_for_later_and_calling_it_off(page):
    lane(page, "airspy").get_by_role("button", name="Book").click()
    later = dt.datetime.now() + dt.timedelta(minutes=140)
    page.fill("#rp-at", later.strftime("%H:%M"))
    page.select_option("#rp-long", "120")
    page.locator("#rp-at").dispatch_event("change")
    expect(page.locator("#rp-check")).to_contain_text("Left out for it: the schedule evening-aprs")
    page.fill("#rp-note", "antenna test")
    page.get_by_role("button", name="Book it").click()
    expect(lane(page, "airspy").locator(".rp-booked")).to_have_count(1)
    expect(page.locator("#rp-warn")).to_contain_text("The schedule evening-aprs")
    page.locator("#rp-more summary").click()
    page.locator("#rp-table tr", has_text="ntenna test").get_by_role(
        "button", name="Call off"
    ).click()
    expect(lane(page, "airspy").locator(".rp-booked")).to_have_count(0)


def test_the_panel_fits_a_phone(page):
    page.set_viewport_size({"width": 360, "height": 740})
    page.locator("#rp-card").scroll_into_view_if_needed()
    lane(page, "airspy").get_by_role("button", name="Book").click()
    expect(page.locator("#rp-form")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.evaluate(
        "() => { const c = document.getElementById('rp-card'); return c.scrollWidth <= c.clientWidth; }"
    )
    # The hours under the lanes do not run into each other or over the edge, at any time of day.
    minutes = 0

    def later(route):
        plan = route.fetch().json()
        plan["now"] = (dt.datetime.now(dt.UTC) + dt.timedelta(minutes=minutes)).isoformat()
        route.fulfill(json=plan)

    page.route("**/api/radioplan?*", later)
    edge = page.locator("#rp-lanes").evaluate("(e) => e.getBoundingClientRect().right")
    for minutes, hours in itertools.product(range(0, 240, 24), ("72", "24")):
        with page.expect_response("**/api/radioplan?*"):
            page.select_option("#rp-hours", hours)
        page.wait_for_timeout(60)
        boxes = page.locator(".rp-ticks span").evaluate_all(
            "(all) => all.map((e) => e.getBoundingClientRect()).filter((r) => r.width)"
            ".map((r) => [r.left, r.right])"
        )
        assert len(boxes) >= 3
        assert all(a[1] < b[0] for a, b in itertools.pairwise(boxes)), (minutes, hours)
        assert boxes[-1][1] <= edge, (minutes, hours)
