"""The panel "Radio history" on the System page, with the demo's made-up past."""

import json

import pytest

playwright = pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")

from test_dashboard import expect, go, log_in, page, server, show  # noqa: E402, F401

PANEL = "#p-radio-history"


def test_one_moment_in_every_radio(page):  # noqa: F811
    log_in(page)
    go(page, "system")
    show(page, PANEL)
    box = page.locator(PANEL)
    expect(box.locator("#rhi-sim")).to_be_visible()
    nesdr, airspy = (box.locator(f'[data-radio="{n}"]') for n in ("nesdr", "airspy"))
    expect(nesdr.locator(".rhi-said")).to_contain_text("overflows")
    expect(nesdr.locator(".rhi-said")).to_contain_text("away for")
    expect(airspy.locator(".rhi-said")).to_contain_text("Nothing went wrong")
    # The keyboard walks through the time, and says what was in each radio.
    chart = box.locator("#rhi-chart")
    chart.focus()
    page.keyboard.press("End")
    expect(chart).to_have_attribute("aria-valuenow", "167")
    page.keyboard.press("ArrowLeft")
    expect(chart).to_have_attribute("aria-valuenow", "166")
    assert "nesdr: " in chart.get_attribute("aria-valuetext")
    expect(airspy.locator(".rhi-said")).to_contain_text("min")
    assert chart.locator(".rhi-mark:not([hidden])").count() == chart.locator("[data-radio]").count()
    page.keyboard.press("Escape")
    expect(airspy.locator(".rhi-said")).to_contain_text("Nothing went wrong")
    # A click keeps the moment while the mouse goes on.
    airspy.locator("svg").click(position={"x": 300, "y": 10})
    expect(box.locator("#rhi-at")).to_contain_text(" to ")
    page.mouse.move(5, 5)
    expect(box.locator("#rhi-at")).to_contain_text(" to ")
    box.locator("#rhi-list summary").click()
    expect(box.locator("#rhi-table")).to_contain_text("USB disconnect")
    box.locator("#rhi-days").select_option("90")
    expect(chart).to_have_attribute("aria-valuemax", "179")


def answer(**change):
    radio = {"name": "<img src=x onerror=alert(1)>", "driver": "airspy", "clock_from": "internal",
             "ppm": 0, "columns": [None] * 168, "known_s": 0, "away_s": 0, "failed_s": 0,
             "counts": {}, "clock": []}  # fmt: skip
    return {"days": 7, "step_s": 3600, "start": 1.7e9, "columns": 168, "now": 1.7e9 + 604000,
            "began": None, "radios": [{**radio, **change}], "more": 0, "other_usb": {}, "events": [],
            "simulated": False, "kept": True, "counts_lost": True, "counts_usb": False}  # fmt: skip


def test_nothing_known_is_not_nothing_wrong(page):  # noqa: F811
    log_in(page)
    say = {"now": answer()}
    page.route(
        "**/api/radiohistory?**", lambda r: r.fulfill(json=json.loads(json.dumps(say["now"])))
    )
    go(page, "system")
    show(page, PANEL)
    note = page.locator("#rhi-note")
    expect(note).to_contain_text("Nothing recorded yet")
    expect(page.locator("#rhi-chart")).to_be_hidden()
    quiet = [[["run", "<b>x</b>", 3600]]] * 167 + [None]
    say["now"] = answer(known_s=601200, columns=quiet, clock=[[1.7e9 + 9000, 0.4, "dab", True]])
    page.locator("#rhi-days").select_option("30")
    said = page.locator(f"{PANEL} .rhi-said")
    expect(said).to_contain_text("Nothing went wrong")
    # The kernel log could not be read: it must not claim that there were no USB errors.
    expect(said).not_to_contain_text("no USB errors")
    expect(note).to_contain_text("USB errors are not counted")
    expect(page.locator("#rhi-key")).to_contain_text("did not follow its reference")
    assert page.locator(f"{PANEL} [data-radio] img, {PANEL} [data-radio] svg b").count() == 0
    page.locator("#rhi-chart").focus()
    page.keyboard.press("End")
    expect(said).to_contain_text("sdrbox did not run")


def test_it_fits_a_phone(page):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 800})
    log_in(page)
    go(page, "system")
    show(page, PANEL)
    svg = page.locator(f"{PANEL} [data-radio] svg").first
    expect(svg).to_be_visible()
    assert svg.evaluate("(e) => e.getBoundingClientRect().right <= innerWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
