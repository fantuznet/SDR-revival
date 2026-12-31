"""The Tracks panel over the whole message log: find a sender, read its visits."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import os
import random
import time

import pytest

playwright = pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")

from sdrbox.store import Store  # noqa: E402
from test_dashboard import expect, go, log_in, page, server, show  # noqa: E402, F401
from test_dashboard_polish import browser_page  # noqa: E402


@pytest.fixture(scope="module")
def past(server):
    """Three weeks of a made-up aircraft that comes most mornings, put into the box's log."""
    store = Store(server["data"].parent / "messages.db")
    now, rnd, rows = time.time(), random.Random(4), []
    for day in range(1, 22):
        if day % 5 == 0:
            continue
        begin = now - day * 86400 - 3600 - rnd.randrange(3000)
        for minute in range(rnd.randrange(12, 50)):
            plane = {"hex": "3c6444", "flight": "TST77", "lat": 47.0 + minute / 60, "lon": 8.5}
            plane["rssi"] = round(-22 - rnd.random() * 6 + 8 * (day % 3 == 0), 1)
            rows.append(("rtl-past", plane, begin + minute * 60, "readsb"))
        rows += [("rtl-past", {"hex": "3c0000"}, begin + h * 3600, "readsb") for h in range(-9, 9)]
    store.add_many(rows, patience=20)
    store.close()


def test_a_sender_is_found_in_the_whole_log(page, past):
    log_in(page)
    go(page, "track")
    show(page, "#tk-table")
    page.select_option("#tk-window", "log")
    expect(page.locator("#tk-note")).to_contain_text("Type the start of a call")
    page.fill("#tk-q", "TST77")
    row = page.locator("#tk-table tr[data-track='adsb:3c6444']")
    expect(row).to_be_visible(timeout=30000)
    row.locator("button").click()
    box = page.locator("#tk-past")
    expect(box.locator("#tk-sum")).to_contain_text("in 17 visits")
    expect(box.locator("#tk-sum")).to_contain_text("Strongest: -1")
    assert box.locator("#tk-visits tr").count() == 18
    # A day and hour with it, one with others of its kind only, and nothing at all.
    assert box.locator("svg rect").count() >= 17
    assert box.locator("svg circle").count() > 100
    if shots := os.environ.get("SHOTS"):
        for look in ("light", "night"):
            page.evaluate("(l) => { document.documentElement.dataset.theme = l; }", look)
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 1600})
                box.scroll_into_view_if_needed()
                page.screenshot(path=f"{shots}/sender-{width}-{look}.png")
        page.set_viewport_size({"width": 1280, "height": 720})
    page.fill("#tk-q", "nobody77")
    expect(page.locator("#tk-note")).to_contain_text("Nobody called nobody77")
    page.click("#tk-close")
    expect(page.locator("#tk-detail")).to_be_hidden()


def test_a_sender_of_today_opens_its_visits_and_keeps_them(page, past):
    log_in(page)
    go(page, "track")
    show(page, "#tk-table")
    row = page.locator("#tk-table tr[data-track='adsb:4b1805']")
    expect(row).to_be_visible(timeout=30000)
    row.click()
    page.click("#tk-all")
    expect(page.locator("#tk-visits")).to_contain_text("adsb", timeout=30000)
    # Another window draws the sender again. Its visits stay on the screen.
    page.select_option("#tk-window", "1h")
    expect(page.locator("#tk-detail")).to_contain_text("Signal level per station")
    expect(page.locator("#tk-visits")).to_be_visible()


def test_a_link_to_a_sender_of_last_week_shows_what_the_log_has(server, past):
    # The question about the last 24 hours is answered with "not found".
    with browser_page(server, allowed=("status of 404",)) as page:
        log_in(page)
        page.goto(server["url"] + "/track?focus=adsb%3A3c6444#p-tracks")
        expect(page.locator("#tk-visits")).to_be_visible(timeout=30000)
        expect(page.locator("#tk-detail")).to_contain_text("Not heard in the last 24 hours")
