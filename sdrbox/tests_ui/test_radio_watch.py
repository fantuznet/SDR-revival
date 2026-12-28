"""A radio that stands still, on the dashboard: its card, Clock reference, Automation.

A made-up USB bus stands behind it (tests/test_refwatch.py), so the page shows what the
box finds by itself, not what a test wrote into the answer.
"""

import contextlib
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

sys.path.insert(0, str(Path(__file__).parents[1] / "tests"))

from sdrbox.autopilot import AutopilotExtension  # noqa: E402
from sdrbox.clockref import Cache, ClockExtension  # noqa: E402
from sdrbox.gpsdo import GpsdTarget  # noqa: E402
from sdrbox.web import create_app  # noqa: E402
from test_dashboard import expect, free_port  # noqa: E402
from test_refwatch import AIRSPY, HACKRF, Box  # noqa: E402

from sdrbox import bodnar  # noqa: E402


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    cache = tmp_path / "clock.json"
    rows = [("airspy", AIRSPY, "external"), ("hackrf", HACKRF, "present")]
    cache.write_text(
        json.dumps(
            {"radios": [{"kind": k, "serial": s, "state": x, "checked": b.clock.t, "board": k}
                        for k, s, x in rows]}
        )
    )  # fmt: skip
    clock = ClockExtension(
        b.m, GpsdTarget(enabled=False), cache=Cache([cache]), simulated=False, watch=False,
        sysfs=b.bus.sys, pps_root=tmp_path / "pps", now=b.clock, proc=b.bus.proc,
        gpsdo_conf=bodnar.parse_conf({"feeds": {1: ["airspy", "hackrf"]}}), bodnar_reader=list,
        runner=lambda argv, timeout: (1, ""),
    )  # fmt: skip
    clock.attach(b.m)
    b.w.start = lambda: None  # the test moves the time
    pilot = AutopilotExtension(b.pilot)
    pilot.start = lambda: None
    b.pilot.state_file = tmp_path / "autopilot.json"
    app = create_app(b.m, autostart=False, health_interval=3600, extensions=[clock, pilot, b.w])
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        assert thread.is_alive()
        time.sleep(0.05)
    b.url = f"http://127.0.0.1:{port}"
    yield b
    server.should_exit = True
    thread.join(10)
    b.m.shutdown()


@pytest.fixture
def open_page(request):
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        errors, pages = [], []

        def go(url, **options):
            pg = browser.new_page(**options)
            pg.on(
                "console", lambda m: m.type == "error" and errors.append(m.text + str(m.location))
            )
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(url)
            pages.append(pg)
            return pg

        yield go
        with contextlib.suppress(playwright.Error):
            for n, pg in enumerate(pages):
                pg.screenshot(path=f"/tmp/sdrbox-ui-{request.node.name}-{n}.png", full_page=True)
        browser.close()
        assert errors == []


def test_lost_10_mhz_on_the_radio_card_and_in_automation(box, open_page):
    pg = open_page(box.url)
    card = pg.locator("#devices .card").filter(has_text="airspy").first
    expect(card).to_contain_text("band-2m", timeout=15000)
    usb = pg.locator("#ap-usb")
    expect(usb).not_to_be_checked()  # off until it worked on a real radio
    expect(pg.locator("#ap-recovering")).to_contain_text("at most 10 times")
    box.lose_10_mhz()
    box.go(20)
    # The silent Airspy has dropped out of the scan. Its fault and recovery
    # instructions remain in the unavailable group and in Health.
    expect(pg.locator("#health")).to_contain_text("answers")
    expect(card).to_have_count(0)
    pg.get_by_role("button", name="Show unavailable").click()
    expect(card).to_contain_text("no answer since", timeout=15000)
    expect(card).to_contain_text("runs from its 10 MHz input")
    expect(card.locator("button.primary")).to_be_disabled()
    expect(pg.locator("#ap-recovering")).to_contain_text("waits for its radio")
    usb.check()
    expect(pg.locator("#ap-recovering")).to_contain_text("3 USB resets at most")
    assert box.pilot.usb_resets == 3
    # Plugged in again: the station is back without a click.
    box.bus.unplug("airspy")
    box.bus.plug("airspy", AIRSPY, "1-4")
    box.go(20)
    expect(pg.locator("#show-unavailable")).to_be_hidden()
    expect(card).not_to_contain_text("no answer", timeout=15000)
    expect(card).to_contain_text("band-2m")


def test_the_program_that_has_the_radio_is_named(box, open_page):
    box.fail("band-2m", "airspy_open() failed: AIRSPY_ERROR_BUSY")
    box.bus.open("airspy")
    box.go(20)
    pg = open_page(box.url)
    card = pg.locator("#devices .card").filter(has_text="airspy").first
    expect(card).to_contain_text("sdrpp (pid 4242) has the radio open", timeout=15000)


@pytest.mark.parametrize("width", [1280, 390])
def test_reset_button_in_the_clock_panel(box, open_page, width):
    box.lose_10_mhz()
    box.go(20)
    pg = open_page(
        box.url + "/spectrum#p-clock-reference", viewport={"width": width, "height": 900}
    )
    row = pg.locator("#clk-radios tr").filter(has_text="airspy").first
    expect(row).to_contain_text("does not answer", timeout=15000)
    expect(row).to_contain_text("GPS clock is not on this box's USB")
    expect(row).to_contain_text("The box does not do this by itself.")
    button = pg.get_by_role("button", name="Reset USB of airspy")
    button.click()
    expect(pg.locator("#clk-status")).to_contain_text("No answer after the reset")
    expect(row).to_contain_text("1 USB reset did not help")
    box.bus.reset_helps = True
    button.click()
    expect(pg.locator("#clk-status")).to_contain_text("The radio answers")
    expect(row).not_to_contain_text("does not answer")
    expect(button).to_have_count(0)
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
