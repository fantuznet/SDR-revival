"""The panel "Station check-up" on the System page, with the demo's made-up radios."""

import json
import re

import pytest

playwright = pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")

from test_dashboard import expect, go, log_in, page, server, show  # noqa: E402, F401


def test_a_check_from_the_choice_to_the_advice(page):  # noqa: F811
    log_in(page)
    go(page, "system")
    box = page.locator("#p-station-check-up")
    show(page, "#p-station-check-up")
    expect(box.locator("#cu-radio option").first).to_be_attached()
    expect(box.locator("#cu-results")).to_contain_text("No check so far")
    expect(box.locator("#cu-coverage a")).to_have_attribute("href", "/spectrum#p-antenna-survey")
    # A free radio is chosen when there is one. Another needs a yes to pause its station.
    assert box.locator("#cu-radio").input_value()
    if box.locator("#cu-pause").is_visible():
        expect(box.locator("#cu-go")).to_be_disabled()
        expect(box.locator("#cu-status")).to_contain_text("Allow the pause")
        box.locator("#cu-pause").check()
    box.locator("#cu-freq").select_option("own")
    box.locator("#cu-own").fill("145")
    box.locator("#cu-go").click()
    expect(box.locator("#cu-status")).to_contain_text("Listening with")
    expect(box.locator("#cu-cancel")).to_be_visible()
    result = box.locator("#cu-results [data-result]").first
    expect(result).to_contain_text("around 145 MHz", timeout=60000)
    expect(result).to_contain_text("Carriers sit on the multiples of 10 MHz")
    expect(result).to_contain_text("simulated")
    expect(box.locator("#cu-status")).to_have_text("Done.")
    expect(box.locator("#cu-cancel")).to_be_hidden()
    # The choice is still there, and the list of carriers stays open while the page goes on.
    assert box.locator("#cu-own").input_value() == "145"
    result.locator("summary").click()
    expect(result.locator("table")).to_contain_text("the radio itself")
    expect(box.locator("#cu-go")).to_be_enabled(timeout=20000)
    box.locator("#cu-go").click()
    expect(result).to_contain_text("The noise is as on", timeout=60000)
    expect(result.locator("table")).to_be_visible()


def test_what_the_box_answers_is_only_text(page):  # noqa: F811
    log_in(page)
    bad = "<img src=x onerror=alert(1)>"

    def answer(route):
        r = {
            "device": bad, "freq": 145e6, "rate": 2.4e6, "gain": 15, "time": 1.7e9,
            "floor_dbfs_hz": -110, "span": [144e6, 146e6], "comb": {"reference": 10e6},
            "carriers": [{"freq": 140e6, "from": "outside", "channel_db": -1.0, "noise_pct": 0.5,
                          "multiple": 14}],
            "findings": [{"level": "warn", "text": bad}],
        }  # fmt: skip
        radio = {"device": bad, "ok": False, "take_over": True, "busy": bad, "bias": True,
                 "why": "", "receiver_id": "1", "frequencies": [{"label": bad, "freq": 145e6}]}  # fmt: skip
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {"now": 1, "radios": [radio], "running": None, "problem": bad, "results": [r],
                 "coverage": [{"source": "survey", "device": bad, "gaps": 1, "time": 5,
                               "text": bad, "advice": [bad]}]}
            ),
        )  # fmt: skip

    page.route("**/api/checkup", answer)
    go(page, "system")
    box = page.locator("#p-station-check-up")
    show(page, "#p-station-check-up")
    expect(box.locator("#cu-results")).to_contain_text(bad, timeout=15000)
    expect(box.locator("#cu-coverage")).to_contain_text(bad)
    expect(box.locator("#cu-status")).to_contain_text(bad)
    assert box.locator("img").count() == 0
    expect(box.locator("#cu-pause-label")).to_be_visible()
    expect(box.locator("#cu-dc-label")).to_be_visible()
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_a_panel_pushed_away_while_it_is_scrolled_to(page):  # noqa: F811
    """On a slow computer the panels above fill up before the page has noticed this one."""
    log_in(page)
    go(page, "system")
    page.wait_for_selector("#p-station-check-up")
    page.evaluate("""() => addEventListener("scroll", () => {
      const more = document.createElement("div");
      more.style.height = "2500px";
      document.querySelector("#p-sys-host").append(more);
    }, {once: true})""")
    show(page, "#p-station-check-up")
    # Drawn, whatever it says: the tests above may have made a check in the same dashboard.
    drawn = re.compile("No check so far|around 145 MHz")
    expect(page.locator("#cu-results")).to_contain_text(drawn)
