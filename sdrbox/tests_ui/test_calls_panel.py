"""The clear calls panel: record, the calls that were kept, and test mode."""

import re
import time

import pytest
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def says(page, text, seconds=20):  # noqa: F811
    """Wait until the running recording says this. A panel is drawn only near what is on
    the screen, and the panels above this one may still fill up and push it out of there:
    then look for it again, as somebody who waits for it would."""
    live, end = page.locator("#calls-live"), time.monotonic() + seconds
    while True:
        show(page, "#calls-live")
        try:
            return expect(live).to_contain_text(text, timeout=2000)
        except AssertionError:
            if time.monotonic() > end:
                raise


@pytest.mark.parametrize("width", [390, 1280])
def test_record_and_look_at_the_calls(page, server, width):  # noqa: F811
    page.set_viewport_size({"width": width, "height": 860})
    log_in(page)
    go(page, "decode")
    show(page, "#calls-card")
    calls = page.locator("#calls-list tr")
    expect(calls).to_have_count(8)  # the heading and seven made-up calls
    expect(calls.filter(has_text="TETRA")).to_have_count(1)
    good, poor = calls.nth(1), calls.filter(has_text="missing").first
    expect(good.locator(".dot")).to_have_class("dot ok")
    expect(poor.locator(".dot")).to_have_class("dot warn")
    expect(page.locator("#calls-law")).to_contain_text("Telecommunications Act")
    for system in ("dmr", "tetra"):
        expect(page.locator("#calls-sound")).to_contain_text(f"13-voice-codecs.sh {system}")
    expect(good.get_by_text("Play")).to_be_disabled()  # nothing makes sound of it here
    texts = page.locator("#calls-texts li")
    expect(texts).to_have_count(3)
    expect(texts.first).to_contain_text("Radio check at 19:00 on the repeater")
    expect(texts.filter(has_text="test mode")).to_contain_text("DMR 451.21250 MHz, slot 1")
    page.click("#calls-start")
    expect(page.locator("#calls-error")).to_contain_text("channel")  # none was named
    page.fill("#calls-channels", "438.5125M, 438.7M")
    page.click("#calls-start")
    says(page, re.compile(r"calls@\S+ · 2 channels · running"))
    expect(page.locator("#calls-error")).to_be_hidden()
    says(page, "DMR 438.51250 MHz")
    says(page, "2 data messages not opened")
    page.click("#calls-stop")
    says(page, "2 channels · stopped")
    page.select_option("#calls-system", "tetra")
    page.fill("#calls-channels", "420.1125M, dmr:420.6M")
    page.click("#calls-start")
    says(page, "TETRA 420.11250 MHz")
    says(page, "DMR 420.60000 MHz")
    page.click("#calls-stop")
    says(page, "2 channels · stopped")
    expect(page.locator("#calls-stop")).to_be_disabled()
    assert page.locator("#calls-card").evaluate("e => e.scrollWidth <= e.clientWidth + 1")


def test_a_recording_on_a_quiet_box_shows_its_channels(page, server):  # noqa: F811
    """Issue 490: nothing else changes there, so the server pushes nothing after the start."""
    log_in(page)
    go(page, "decode")
    show(page, "#calls-card")
    expect(page.locator("#calls-start")).to_be_enabled()
    page.evaluate("sdrbox.panels.length = 0")  # no push reaches a panel any more
    page.fill("#calls-channels", "438.5125M")
    page.click("#calls-start")
    expect(page.locator("#calls-live")).to_contain_text("DMR 438.51250 MHz", timeout=20000)
    page.click("#calls-stop")
    expect(page.locator("#calls-live")).to_contain_text("stopped")


def test_test_mode_and_deleting(page, server):  # noqa: F811
    log_in(page)
    go(page, "decode")
    show(page, "#calls-card")
    on = page.locator("#calls-test-on")
    expect(on).to_contain_text("Test mode is on until")
    on.get_by_text("End test mode").click()
    expect(on).to_have_count(0)
    page.click("#calls-more summary")
    page.click("#calls-test")
    expect(page.locator("#calls-error")).to_contain_text("why listening is allowed")
    page.fill("#calls-who", "HB9XYZ")
    page.fill("#calls-reason", "our own <b>repeater</b>")
    page.fill("#calls-only", "451.2125M")
    page.click("#calls-test")
    expect(on).to_contain_text("for 451.21250 MHz. HB9XYZ: our own <b>repeater</b>")
    expect(page.locator("#calls-more")).not_to_have_attribute("open", "")
    calls = page.locator("#calls-list tr")
    before = calls.count()
    delete = calls.nth(1).locator("button", has_text=re.compile("Delete|Click again"))
    delete.click()
    expect(delete).to_have_text("Click again")
    expect(calls).to_have_count(before)
    delete.click()
    expect(calls).to_have_count(before - 1)
    text = page.locator("#calls-texts li").first.locator("button")
    text.click()
    text.click()
    expect(page.locator("#calls-texts li")).to_have_count(2)
    expect(calls).to_have_count(before - 1)


def test_the_whole_command_stands_in_the_panel(page, server):  # noqa: F811
    log_in(page)
    go(page, "decode")
    show(page, "#calls-card")
    switch = page.locator("#calls-switch")
    expect(switch).to_contain_text("open a terminal on the box and type this")
    expect(switch.locator("code")).to_have_text(
        re.compile(r"^sudo sdrdsp calls switch on --who \S.* --reason \S")
    )
    expect(page.locator("#calls-by-hand")).to_be_hidden()
    expect(page.locator("#calls-silent")).to_be_hidden()


def test_the_panel_on_windows_that_others_reach(page, server):  # noqa: F811
    """What a dashboard on Windows answers, where other computers reach it without a login."""
    how = {
        "open": 'open "SDR box command prompt" in the Start menu',
        **{
            k: f"sdrdsp calls {v}"
            for k, v in {
                "switch_on": "switch on --who",
                "switch_off": "switch off",
                "test": "test start --who",
            }.items()
        },
    }

    def windows(route):
        reply = route.fetch()
        route.fulfill(
            response=reply,
            json={
                **reply.json(),
                "private": False,
                "voice_command": "sdrdsp calls codecs",
                "terminal": how,
            },
        )

    page.route("**/api/calls", windows)
    log_in(page)
    go(page, "decode")
    show(page, "#calls-card")
    expect(page.locator("#calls-switch")).to_contain_text("Start menu and type this")
    expect(page.locator("#calls-switch code")).to_have_text("sdrdsp calls switch on --who")
    expect(page.locator("#calls-sound")).to_contain_text("type: sdrdsp calls codecs dmr and")
    page.click("#calls-more summary")
    expect(page.locator("#calls-test")).to_be_disabled()
    expect(page.locator("#calls-by-hand")).to_contain_text("sdrdsp calls test start --who")


def test_preview_and_timed_recording_on_a_small_screen(page, server):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 860})
    log_in(page)
    go(page, "decode")
    show(page, "#calls-card")
    page.fill("#calls-channels", "438.5M, tetra:438.7M")
    page.select_option("#calls-duration", "custom")
    page.fill("#calls-seconds", "2")
    page.check("#calls-defer")
    page.click("#calls-options summary")
    page.fill("#calls-rate", "1.024M")
    page.fill("#calls-gain", "12")
    page.click("#calls-check")
    preview = page.locator("#calls-preview")
    expect(preview).to_contain_text("TETRA 438.70000 MHz")
    expect(preview).to_contain_text("1.024 MS/s")
    expect(preview).to_contain_text("2 s · audio deferred")
    expect(page.locator("#calls-stop")).to_be_disabled()
    page.fill("#calls-channels", "438.5M, tetra:438500000")
    expect(preview).to_be_empty()
    page.click("#calls-check")
    expect(page.locator("#calls-error")).to_contain_text("twice")
    page.fill("#calls-channels", "438.5M")
    page.click("#calls-start")
    says(page, "Audio deferred")
    says(page, "Final", seconds=35)
    says(page, "queue 0/8")
    expect(page.locator("#calls-stop")).to_be_disabled()
    assert page.locator("#calls-card").evaluate("e => e.scrollWidth <= e.clientWidth + 1")


def test_handoff_only_copies_a_frequency(page, server):  # noqa: F811
    log_in(page)
    go(page, "decode")
    show(page, "#dmr-card")
    page.click("#dmr-demo")
    link = page.locator("#dmr-channels a[data-call-channel]").first
    expect(link).to_be_visible(timeout=30000)
    dmr = link.get_attribute("data-call-channel")
    link.click()
    expect(page.locator("#calls-channels")).to_have_value(dmr)
    show(page, "#tt-card")
    page.click("#tt-demo")
    link = page.locator("#tt-card a[data-call-channel]").first
    expect(link).to_be_visible(timeout=30000)
    tetra = link.get_attribute("data-call-channel")
    link.click()
    expect(page.locator("#calls-channels")).to_have_value(f"{dmr}, {tetra}")
    expect(page.locator("#calls-stop")).to_be_disabled()
    expect(page.locator("#calls-more")).not_to_have_attribute("open", "")
