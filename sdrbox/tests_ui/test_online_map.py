"""The map's layer of missed aircraft: nothing is asked before the button is pressed."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import os

from test_dashboard import expect, log_in, page, server  # noqa: F401


def test_missed_aircraft_on_the_map(page, server):
    log_in(page)
    asked = []
    page.on(
        "request", lambda r: asked.append((r.method, r.url)) if "adsb/online" in r.url else None
    )
    page.goto(server["url"] + "/map")
    expect(page.locator("#map-live")).to_contain_text("live", timeout=15000)
    box = page.locator('[data-layer="online"]')
    expect(box).not_to_be_checked()
    assert not asked
    box.check()
    key = page.locator("#online-key")
    expect(key).to_contain_text("given to 0.1°")
    expect(key.locator("a")).to_have_attribute("href", "https://adsb.fi/")
    assert {method for method, _ in asked} == {"GET"}
    key.get_by_text("Compare 10 min").click()
    expect(key).to_contain_text("aircraft in sight heard", timeout=60_000)
    if folder := os.environ.get("SHOTS"):
        page.wait_for_timeout(40_000)
        page.screenshot(path=f"{folder}/online.png")
    key.get_by_text("Stop").click()
    expect(key.get_by_text("Compare 10 min")).to_be_visible()
