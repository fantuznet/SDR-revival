"""The wall view (/kiosk?mode=wall): everything on one screen, and nothing to press."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import os

import pytest

playwright = pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")

from test_dashboard import expect, open_kiosk, page, server  # noqa: E402, F401


def test_everything_at_once_and_no_controls(page, server):
    asked = []
    page.on("request", lambda r: asked.append((r.method, r.url.split("/", 3)[3])))
    open_kiosk(page, server, "mode=wall", cards=False)
    page.set_viewport_size({"width": 1920, "height": 1080})
    wall = page.locator("#wall")
    expect(wall.locator("#wall-radios .st")).to_have_count(6, timeout=15000)
    expect(wall.locator("#wall-radios")).to_contain_text("running")
    expect(wall.locator("#wall-feed .msg").first).to_be_visible(timeout=15000)
    expect(wall.locator("#wall-map [data-id^='adsb:']").first).to_be_attached(timeout=20000)
    expect(wall.locator("#wall-counts")).to_contain_text("6/6 radios")
    # The count goes on between two readings of the log.
    more = "() => { const n = /(\\d+)\\+? decodes/.exec(document.querySelector('#wall-counts').textContent);"
    page.wait_for_function(more + " return n && Number(n[1]) >= S.feed.length; }", timeout=15000)
    # Nothing to press, neither here nor behind it, and it fits on the screen.
    assert page.locator("button:visible, a:visible, input:visible, select:visible").count() == 0
    page.mouse.click(300, 500)
    page.keyboard.press("Enter")
    for width, height in ((1920, 1080), (1080, 1920), (1024, 600)):
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_timeout(200)
        cut = page.evaluate(
            "() => [...document.querySelectorAll('#wall > :not([hidden]), #wall .box:not([hidden])')]"
            ".filter((e) => { const r = e.getBoundingClientRect(); return r.height < 20 ||"
            " r.right > innerWidth + 1 || r.bottom > innerHeight + 1; }).map((e) => e.className)"
        )
        assert cut == [], (width, height)
        if shots := os.environ.get("SHOTS"):
            page.screenshot(path=f"{shots}/wall-{width}.png")
    # It logs in, and only reads after that. No radio is opened and no recording is read.
    assert [a for a in asked if a[0] != "GET"] == [("POST", "api/login")]
    assert not [a for a in asked if "spectrum" in a[1] or "captures" in a[1]]


def test_it_says_when_the_box_no_longer_answers(page, server):
    page.clock.install()
    open_kiosk(page, server, "mode=wall", cards=False)
    expect(page.locator("#wall-radios .st")).to_have_count(6, timeout=15000)
    expect(page.locator("#wall-gone")).to_be_hidden()
    page.evaluate("() => setLive('reconnecting', false)")
    expect(page.locator("#wall-gone")).to_be_hidden()  # a moment is no reason to shout
    page.evaluate(
        "() => { goneSince = Date.now() - 60000; renderWall = () => {}; wallGone(false); }"
    )
    expect(page.locator("#wall-gone")).to_contain_text("No connection to the box since")
    page.evaluate("() => setLive('live', true)")
    expect(page.locator("#wall-gone")).to_be_hidden()


def test_what_people_wrote_stays_off_the_wall(page, server):
    open_kiosk(page, server, "mode=wall", cards=False)
    expect(page.locator("#wall-radios .st")).to_have_count(6, timeout=15000)
    shown = page.evaluate(
        """() => [{address: 1234, protocol: "POCSAG1200", message: "secret"},
                  {flight: "LX1", text: "secret"}, {error: "disk full", text: "why"}]
            .map((data, i) => msgRow(unread({received: 1, station: "x", data,
              kind: ["pager", "acars", ""][i]})))"""
    )
    assert "secret" not in "".join(shown)
    assert "1234" in shown[0] and "LX1" in shown[1] and "disk full" in shown[2]
