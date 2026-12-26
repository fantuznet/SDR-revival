"""The Transmit page repeats an armed signal as a beacon, on simulated radios."""

import pytest
from test_dashboard import expect, log_in, page, server  # noqa: F401


@pytest.fixture
def tx(page, server):  # noqa: F811
    log_in(page)
    page.goto(server["url"] + "/tx")
    page.select_option("#t-mode", "cw")
    page.fill("#t-freq", "432.5")
    page.check("#t-dummy")
    yield page
    page.evaluate("fetch('/api/tx/stop', {method: 'POST', headers: {'X-Sdrbox': '1'}})")


def test_a_beacon_from_arm_to_stop(tx):
    expect(tx.locator("#b-hours")).to_be_hidden()
    tx.select_option("#b-every", "10")
    tx.fill("#b-minute", "3")
    tx.fill("#b-hours", "1.5")
    tx.click("#arm")
    expect(tx.locator("#arm-err")).to_contain_text("stay at the station")
    tx.check("#b-present")
    expect(tx.locator("#b-listen option").first).to_have_text("no, send without listening")
    expect(tx.locator("#b-listen")).to_contain_text("with hackrf (busy with explore)")
    tx.select_option("#t-device", "hackrf")  # its own station pauses anyway
    tx.select_option("#b-listen", "hackrf")
    tx.click("#arm")
    expect(tx.locator("#armed")).to_be_visible(timeout=30000)
    expect(tx.locator("#plan")).to_contain_text("listens with hackrf first")
    expect(tx.locator("#plan")).to_contain_text("every 10 minutes")
    expect(tx.locator("#plan")).to_contain_text("1.5 h")
    expect(tx.locator("#fire")).to_have_text("Start beacon")
    tx.fill("#t-confirm", "HB9GUS")
    tx.click("#fire")
    line = tx.locator("#beacon-line")
    expect(line).to_contain_text("Beacon on")
    for words in ("432.5 MHz", "every 10 minutes", "next at", "sent 0"):
        expect(line).to_contain_text(words)
    expect(tx.locator("#tx-link")).to_have_text("Transmit · beacon on", timeout=15000)
    # Between two transmissions STOP is live too.
    expect(tx.locator("#stop")).to_be_enabled()
    tx.click("#stop")
    expect(line).to_contain_text("Beacon ended: stopped by hand")
    expect(tx.locator("#stop")).to_be_disabled()
    expect(tx.locator("#audit")).to_contain_text("beacon-ended")


def test_the_form_offers_what_the_mode_and_the_box_allow(tx):
    choices = "() => [...document.querySelectorAll('#b-every option')].map(o => +o.value)"
    assert tx.evaluate(choices)[:3] == [0, 2, 5]
    tx.select_option("#t-mode", "aprs")
    assert tx.evaluate(choices)[:3] == [0, 10, 15]
    tx.select_option("#t-mode", "nbfm")
    expect(tx.locator("#b-every")).to_be_hidden()
    tx.select_option("#t-mode", "cw")
    tx.select_option("#b-every", "30")
    tx.select_option("#b-who", "unattended")
    expect(tx.locator("#b-present")).to_be_hidden()
    expect(tx.locator("#b-hours")).to_be_hidden()
    tx.fill("#b-days", "2")
    tx.fill("#b-from", "08:00")
    tx.fill("#b-to", "20:00")
    tx.click("#arm")
    expect(tx.locator("#plan")).to_contain_text("08:00", timeout=30000)
    expect(tx.locator("#plan")).to_contain_text("unattended")
    # Changing the repeat drops what was armed.
    tx.select_option("#b-every", "0")
    expect(tx.locator("#armed")).to_be_hidden()
    tx.click("#arm")
    expect(tx.locator("#fire")).to_have_text("Transmit", timeout=30000)
    expect(tx.locator("#plan")).not_to_contain_text("Repeat")


def test_calling_and_emergency_frequencies(tx):
    """A beacon is refused on them; once, by hand, an emergency one is a warning."""
    tx.fill("#t-freq", "433.5")
    tx.select_option("#b-every", "10")
    tx.check("#b-present")
    tx.click("#arm")
    expect(tx.locator("#arm-err")).to_contain_text("433.5 MHz is an emergency", timeout=30000)
    expect(tx.locator("#arm-err")).to_contain_text("choose another")
    expect(tx.locator("#armed")).to_be_hidden()
    tx.select_option("#b-every", "0")
    tx.click("#arm")
    expect(tx.locator("#plan-warning")).to_contain_text(
        "433.5 MHz is an emergency frequency in Switzerland", timeout=30000
    )
    expect(tx.locator("#fire")).to_have_text("Transmit")
    tx.fill("#t-freq", "432.2")  # calling only: that is what it is for
    tx.click("#arm")
    expect(tx.locator("#plan")).to_contain_text("432.2 MHz", timeout=30000)
    expect(tx.locator("#plan-warning")).to_have_count(0)


def test_escape_ends_a_waiting_beacon(tx):
    tx.select_option("#b-every", "60")
    tx.check("#b-present")
    tx.click("#arm")
    expect(tx.locator("#armed")).to_be_visible(timeout=30000)
    tx.fill("#t-confirm", "HB9GUS")
    tx.click("#fire")
    expect(tx.locator("#beacon-line")).to_contain_text("Beacon on")
    tx.keyboard.press("Escape")
    expect(tx.locator("#beacon-line")).to_contain_text("Beacon ended")
