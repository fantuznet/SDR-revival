"""The clock panel's check against DAB+, using simulated dashboard responses."""

import re

import pytest
from test_dashboard import go, log_in, server, show  # noqa: F401
from test_dashboard import page as dashboard_page  # noqa: F401

expect = pytest.importorskip("playwright.sync_api").expect


def proof(verdict="match", ppm=0.001, **over):
    return {
        "ppm": ppm,
        "err": 0.002,
        "carrier_ppm": 0.01,
        "method": "dab",
        "channel": "10B",
        "reference": "DAB+ 10B",
        "time": 1_800_000_000,
        "time_text": "02:31",
        "age_s": 60,
        "verdict": verdict,
        "verdict_text": {"match": "follows the reference", "mismatch": "off"}[verdict],
        "text": "Because <b>of this</b>.",
        "runs": 3,
        "low": -0.002,
        "high": 0.001,
    } | over


def row(name, measure="", result=None, driver=None):
    return {
        "name": name,
        "driver": driver or name,
        "clock": "external",
        "agrees": None,
        "note": "",
        "reading": {"state": "external", "serial": name},
        "proof": result,
        "measure": measure,
    }


def open_panel(page, response):
    page.route("**/api/clock", lambda route: route.fulfill(json=response))
    log_in(page)
    go(page, "spectrum")
    show(page, "#clk-proof")
    return page.locator("#clk-proof")


def answer(**rows):
    return {
        "match_ppm": 0.05,
        "devices": list(rows.values()),
        "limits": {},
        "dab_channels": ["10B", "12A"],
    }


def test_shows_each_result_with_its_verdict(dashboard_page):  # noqa: F811
    page = dashboard_page
    box = open_panel(
        page,
        answer(
            a=row("airspy", result=proof()),
            h=row("hackrf", result=proof("mismatch", 5.4)),
            b=row("bladerf", "in use by station x"),
        ),
    )
    airspy = box.locator("tr", has_text="airspy")
    expect(airspy).to_contain_text("+0.001 ± 0.002 ppm")
    expect(airspy).to_contain_text("DAB+ 10B at 02:31")
    expect(airspy).to_contain_text("last 3: -0.002 to +0.001 ppm")
    expect(airspy.locator(".tag.ok")).to_have_text("follows the reference")
    expect(airspy).to_contain_text("Because <b>of this</b>.")  # data is text, never HTML
    expect(box.locator("tr", has_text="hackrf").locator(".tag.fail")).to_have_text("off")
    expect(page.locator("#clk-gnss")).to_contain_text(
        "10 MHz checked against DAB+: airspy follows it within ±0.05 ppm."
    )
    blade = box.locator("tr", has_text="bladerf")
    expect(blade).to_contain_text("not measured yet")
    expect(blade).to_contain_text("in use by station x")
    expect(blade.get_by_role("button")).to_be_disabled()
    # The channel that worked last is offered first.
    expect(page.get_by_label("DAB+ channel")).to_have_value("10B")
    page.set_viewport_size({"width": 390, "height": 840})
    assert box.evaluate("el => el.scrollWidth <= el.clientWidth + 1")


def test_measures_the_chosen_radio_and_channel(dashboard_page):  # noqa: F811
    page = dashboard_page
    state = answer(a=row("airspy"), h=row("hackrf"))
    sent = []

    def measure(route):
        sent.append(route.request.post_data_json)
        if len(sent) == 1:
            route.fulfill(status=422, json={"detail": "No reliable DAB signal."})
            return
        state["devices"][1]["proof"] = proof()
        route.fulfill(json={"device": "hackrf", "ppm": 0.001})

    page.route("**/api/calibration/measure", measure)
    box = open_panel(page, state)
    channel = page.get_by_label("DAB+ channel")
    expect(channel).to_have_value("scan")  # nothing measured yet
    button = box.get_by_role("button", name="Measure hackrf against DAB+")
    button.click()
    status = page.locator("#clk-proof-status")
    expect(status).to_contain_text("hackrf: No reliable DAB signal.")
    channel.select_option("12A")
    button.click()
    expect(box.locator("tr", has_text="hackrf")).to_contain_text("follows the reference")
    expect(status).to_contain_text("hackrf measured")
    want = {"device": "hackrf", "method": "dab", "seconds": 5}
    assert sent == [want | {"channel": "scan"}, want | {"channel": "12A"}]


def test_a_running_measurement_shows_its_time_and_can_be_cancelled(dashboard_page):  # noqa: F811
    page = dashboard_page
    page.route("**/api/calibration/measure", lambda route: None)  # never answers
    box = open_panel(page, answer(a=row("airspy")))
    box.get_by_role("button", name="Measure airspy against DAB+").click()
    status = page.locator("#clk-proof-status")
    # A slow computer skips a second: the one after 1 is not always 2.
    expect(status).to_have_text(re.compile(r" ([2-9]|\d\d) s$"))
    page.get_by_role("button", name="Cancel measurement").click()
    expect(status).to_contain_text("cancelled")
    expect(box.get_by_role("button", name="Measure airspy against DAB+")).to_be_enabled()
