"""The Guide page (static/guide.js) and the strip that goes along (static/guidebar.js)."""

import re

import pytest
from test_dashboard import TOKEN, expect, log_in, page, server, show  # noqa: F401
from test_dashboard_polish import PHONE, no_sideways_scroll

# Wider than the fonts of most phones and of CI: what fits with this one fits anywhere.
WIDE = "* { font-family: 'DejaVu Sans', sans-serif !important; letter-spacing: 1px !important; }"


@pytest.fixture
def guide(page, server):  # noqa: F811
    log_in(page)
    yield page
    # The module's tests share one box: take back what a test ticked.
    page.request.post(
        server["url"] + "/api/guide/done",
        headers={"X-Sdrbox": "1", "Authorization": f"Bearer {TOKEN}"},
        data={"step": "listen", "done": False},
    )


def test_goals_steps_and_a_tick_by_hand(guide, server):  # noqa: F811
    guide.goto(server["url"] + "/guide")
    expect(guide.locator("#gu-goals .gu-goal")).to_have_count(9, timeout=15000)
    expect(guide.locator("#gu-sim")).to_be_visible()
    # The box knows its radios without anybody ticking that.
    first = guide.locator('details[data-step="radios"]')
    expect(first).to_contain_text("6 radios connected")
    expect(first.locator(".tag.ok")).to_have_text("done")
    # The next step to do stands open, with its button.
    now = guide.locator('li[aria-current="step"]')
    expect(now).to_contain_text("Look at the air yourself")
    expect(now.locator("a.primary")).to_have_attribute(
        "href", "/spectrum?guide=first.listen#p-live-spectrum"
    )
    now.get_by_role("button", name="I did this").click()
    listen = guide.locator('details[data-step="listen"]')
    expect(listen).to_contain_text("You ticked this on")
    # Opened by hand, it stays open through the updates.
    listen.locator("summary").click()
    guide.wait_for_timeout(7000)
    listen.get_by_role("button", name="Not done yet").click()
    expect(guide.locator('li[aria-current="step"]')).to_contain_text("Look at the air yourself")


def test_choosing_a_goal_is_in_the_address(guide, server):  # noqa: F811
    guide.goto(server["url"] + "/guide")
    guide.locator('.gu-goal[href*="path=clock"]').click()
    expect(guide).to_have_url(re.compile(r"/guide\?path=clock#p-steps$"))
    expect(guide.locator("#gu-title")).to_have_text("Calibrate the radios with a GPS clock")
    expect(guide.locator("#gu-steps li")).to_have_count(7)
    # No GPS clock in the demo, and no SatDump: said, with what it takes.
    expect(guide.locator('details[data-step="lock"]')).to_contain_text("No GPS clock found on USB")
    guide.locator('.gu-goal[href*="path=networks"]').click()
    expect(guide.locator("#gu-note")).to_contain_text("no voice")
    guide.go_back()
    expect(guide.locator("#gu-title")).to_have_text("Calibrate the radios with a GPS clock")


def test_the_strip_goes_along_and_sees_the_step_done(guide, server):  # noqa: F811
    guide.goto(server["url"] + "/guide?path=hunt")
    guide.locator('details[data-step="bearing"] summary').click(timeout=15000)
    guide.locator('details[data-step="bearing"] a.button').click()
    expect(guide).to_have_url(re.compile(r"/point\?guide=hunt\.bearing&mode=hunt$"))
    bar = guide.locator("#guidebar")
    expect(bar).to_contain_text("Find a transmitter with a Yagi · step 4 of 6", timeout=15000)
    expect(bar).to_contain_text("No bearing yet.")
    expect(guide.locator("#gb-done")).to_be_hidden()
    # Do the step as its text says: no tick by hand.
    guide.locator("#w-box").click()
    expect(guide.locator("#act")).to_be_enabled(timeout=15000)
    guide.locator("#act").click()
    expect(guide.locator("#gb-done")).to_have_text("done", timeout=15000)
    expect(bar).to_contain_text("1 bearing")
    # The next step is on the same page and tab: a running meter goes on.
    guide.evaluate("window.stillHere = true")
    guide.click("#gb-next")
    expect(guide).to_have_url(re.compile(r"/point\?guide=hunt\.crossing&mode=hunt$"))
    expect(bar).to_contain_text("step 5 of 6")
    assert guide.evaluate("window.stillHere") is True
    guide.go_back()
    expect(bar).to_contain_text("step 4 of 6")
    # The step before is on another tab of the page.
    guide.click("#gb-back")
    expect(guide).to_have_url(re.compile(r"/point\?guide=hunt\.check&mode=check$"))
    expect(guide.locator('.tabs [data-mode="check"]')).to_have_attribute(
        "aria-pressed", "true", timeout=15000
    )
    # The strip's title leads back, and the page remembers where this browser was.
    guide.click("#gb-path", timeout=15000)
    expect(guide).to_have_url(re.compile(r"/guide\?path=hunt#p-steps$"))
    guide.goto(server["url"] + "/guide")
    expect(guide.locator('.gu-goal[href*="path=hunt"]')).to_contain_text("you were here")
    expect(guide.locator("#gu-title")).to_have_text("Find a transmitter with a Yagi")


def test_a_link_lands_on_its_panel(guide, server):  # noqa: F811
    """The panels above fill in later, and must not push it away."""
    for path, panel in (
        ("/spectrum?guide=clock.cable", "p-clock-reference"),
        ("/decode?guide=networks.networks-read", "p-networks-across-radios"),
        ("/track", "p-fox-hunt"),
    ):
        guide.goto(f"{server['url']}{path}#{panel}")
        expect(guide.locator(f"#{panel} h2")).to_be_visible(timeout=15000)
        guide.wait_for_timeout(3500)
        top = guide.locator(f"#{panel} h2").bounding_box()["y"]
        assert 0 <= top < 400, f"{path}: {top}"


def test_the_strip_folds_and_closes(guide, server):  # noqa: F811
    guide.set_viewport_size(PHONE)
    guide.goto(server["url"] + "/system?guide=unattended.backup#p-sys-backups")
    expect(guide.locator("#gb-do")).to_be_visible(timeout=15000)
    expect(guide.locator("#pages a[aria-current]")).to_be_in_viewport()
    padded = """() => parseFloat(document.documentElement.style.scrollPaddingBottom) ===
                      document.querySelector("#guidebar").offsetHeight + 8"""
    guide.wait_for_function(padded)
    guide.click("#gb-fold")
    expect(guide.locator("#gb-do")).to_be_hidden()
    guide.wait_for_function(padded)
    expect(guide.locator("#gb-next")).to_have_text("Back to the goals")
    guide.reload()  # still folded
    expect(guide.locator("#gb-title")).to_be_visible(timeout=15000)
    expect(guide.locator("#gb-do")).to_be_hidden()
    guide.click("#gb-close")
    expect(guide.locator("#guidebar")).to_be_hidden()
    guide.wait_for_function("() => !document.documentElement.style.scrollPaddingBottom")
    expect(guide).to_have_url(re.compile(r"/system#p-sys-backups$"))
    # Without a step in the address, or with one that does not exist, there is no strip.
    guide.goto(server["url"] + "/system?guide=unattended.nothing")
    expect(guide.locator("#live")).to_have_text("live", timeout=15000)
    guide.wait_for_timeout(500)
    expect(guide.locator("#guidebar")).to_be_hidden()


def test_the_strip_is_at_the_bottom_of_a_short_page(guide, server):  # noqa: F811
    """While the panels still load the page is shorter than the screen."""
    panels = re.compile(r"/static/(?!(dom|nav|login|guidebar)\.js)[\w-]+\.js")
    guide.route(panels, lambda route: route.fulfill(content_type="text/javascript", body=""))
    for size in (PHONE, {"width": 1280, "height": 2400}):
        guide.set_viewport_size(size)
        guide.goto(server["url"] + "/spectrum?guide=clock.cable")
        bar = guide.locator("#guidebar")
        expect(bar).to_be_visible(timeout=15000)
        assert guide.evaluate("() => document.querySelector('main').offsetHeight") < size["height"]
        box = bar.bounding_box()
        assert abs(box["y"] + box["height"] - size["height"]) <= 1, "the strip is at the bottom"


def test_on_a_phone(guide, server):  # noqa: F811
    guide.add_init_script(
        f"addEventListener('DOMContentLoaded', () => document.head.appendChild("
        f"Object.assign(document.createElement('style'), {{textContent: {WIDE!r}}})))"
    )
    guide.set_viewport_size(PHONE)
    guide.goto(server["url"] + "/guide?path=clock")
    expect(guide.locator(".gu-goal")).to_have_count(9, timeout=15000)
    no_sideways_scroll(guide)
    # What a goal is about stands only at the chosen one.
    expect(guide.locator(".gu-about:visible")).to_have_count(1)
    show(guide, "#p-steps")
    expect(guide.locator("#gu-steps li")).to_have_count(7)
    no_sideways_scroll(guide)
    for path in (
        "/spectrum?guide=clock.cable#p-clock-reference",
        "/map?guide=first.map",
        "/point?guide=hunt.bearing&mode=hunt",
    ):
        guide.goto(server["url"] + path)
        bar = guide.locator("#guidebar")
        expect(bar).to_be_visible(timeout=15000)
        box = bar.bounding_box()
        assert box["width"] <= PHONE["width"] and box["height"] <= PHONE["height"] * 0.56
        assert abs(box["y"] + box["height"] - PHONE["height"]) <= 1, "the strip is at the bottom"
        expect(guide.locator("#gb-next")).to_be_in_viewport()
