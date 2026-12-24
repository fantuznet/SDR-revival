"""3D reception map on Spectrum & RF, its layer on the map, simulated traffic."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import re

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def opened(page):
    log_in(page)
    go(page, "spectrum")
    show(page, "#r3-card")
    expect(page.locator("#r3-compass svg")).to_be_visible(timeout=30000)


def drawn(page):
    """Different colours in the middle of the 3D picture, read from a screenshot
    made by the page itself (the drawing buffer is empty after each frame). A
    drawing that was already due takes the click's place and is gone by the
    next frame: then look again."""
    return page.evaluate(
        """() => new Promise((done) => {
          const gl = document.querySelector("#r3-gl"), c = document.createElement("canvas");
          c.width = 80; c.height = 50;
          const ctx = c.getContext("2d", {willReadFrequently: true});
          const look = (left) => {
            document.querySelector('[data-look="tilt"]').click();
            requestAnimationFrame(() => {
              ctx.clearRect(0, 0, 80, 50);
              ctx.drawImage(gl, 0, 0, 80, 50);
              const d = ctx.getImageData(0, 0, 80, 50).data, seen = new Set();
              for (let i = 0; i < d.length; i += 4) seen.add(`${d[i] >> 4},${d[i + 1] >> 4},${d[i + 2] >> 4}`);
              if (seen.size > 1 || !left) done(seen.size); else look(left - 1);
            });
          };
          requestAnimationFrame(() => look(20));
        })"""
    )


def test_space_dome_and_the_way_of_one_signal(page):
    opened(page)
    expect(page.locator("#r3-card")).to_contain_text("Demo mode: made-up receptions")
    expect(page.locator("#r3-legend")).to_contain_text("beyond the terrain")
    expect(page.locator("#r3-even")).to_contain_text(re.compile(r"\d+\s*%"))
    expect(page.locator("#r3-helper")).to_contain_text("the terrain is not the reason")
    expect(page.locator("#r3-change")).to_contain_text("Behind the chimney")
    assert drawn(page) > 6

    # A reflected signal: the terrain on its way, and what each way would cost.
    page.click("#r3-best")
    expect(page.locator("#r3-profile")).to_be_visible(timeout=15000)
    expect(page.locator("#r3-verdict")).to_contain_text("Not in direct sight")
    expect(page.locator("#r3-point")).to_contain_text("measured")
    expect(page.locator("#r3-point")).to_contain_text("bent over the terrain")

    # Every value of the picture is in the table too.
    page.locator("summary", has_text="Every direction").click()
    expect(page.locator("#r3-table tr")).to_have_count(37)

    page.click("#r3-dome")
    expect(page.locator("#r3-dome")).to_have_attribute("aria-pressed", "true")
    page.click("#r3-space")
    page.select_option("#r3-kind", "aprs")
    expect(page.locator("#r3-card")).to_contain_text("APRS")
    expect(page.locator("#r3-err")).to_be_hidden()


def test_turning_with_mouse_and_keyboard_and_a_phone(page):
    page.set_viewport_size({"width": 375, "height": 800})
    opened(page)
    stage = page.locator("#r3-stage")
    stage.scroll_into_view_if_needed()
    assert page.evaluate("document.documentElement.scrollWidth") <= 375
    before = page.evaluate("document.querySelector('#r3-over').toDataURL()")
    page.locator("#r3-gl").focus()
    page.keyboard.press("ArrowRight")
    page.wait_for_function(
        "(old) => document.querySelector('#r3-over').toDataURL() !== old", arg=before
    )


def test_a_survey_opens_in_3d(page):
    log_in(page)
    go(page, "spectrum")
    show(page, "#sv-card")
    expect(page.locator("#sv-radios tr[data-dev]")).to_have_count(6, timeout=15000)
    page.uncheck("#sv-noise")
    page.fill("#sv-name", "Roof survey")
    page.click("#sv-start")
    expect(page.locator("#sv-finish")).to_be_visible(timeout=15000)
    page.click("#sv-finish")
    row = page.locator("#sv-list tr", has_text="Roof survey")
    row.locator("[data-space]").click(timeout=20000)
    expect(page.locator("#r3-setup")).to_contain_text("Roof survey", timeout=20000)
    expect(page.locator("#r3-compass svg")).to_be_visible(timeout=20000)


def test_received_points_on_the_traffic_map(page):
    log_in(page)
    page.click("#map-link")
    layer = page.locator('[data-layer="reception"]')
    expect(layer).not_to_be_checked(timeout=15000)  # live traffic first
    with page.expect_response("**/api/reception/layer?days=30") as got:
        layer.check()
    points = got.value.json()["points"]
    assert points["rows"] and points["paths"] == ["direct", "edge", "beyond", "unknown"]
    expect(page.locator("#heard-key")).to_contain_text("beyond the terrain")
    expect(page.locator("#heard-key a")).to_have_attribute("href", "/spectrum#p-3d-reception-map")
    page.reload()
    expect(page.locator('[data-layer="reception"]')).to_be_checked(timeout=15000)


def test_a_new_antenna_setup_starts_empty_and_keeps_the_old_one(page):
    opened(page)
    page.locator("summary", has_text="I moved or changed the antenna").click()
    page.fill("#r3-label", "On the mast")
    page.click("#r3-new")
    expect(page.locator("#r3-setup")).to_contain_text("On the mast", timeout=15000)
    expect(page.locator("#r3-setup")).to_contain_text("Behind the chimney")

    # The map shows the antenna as it stands now: nothing yet, and it says so.
    page.click("#map-link")
    page.locator('[data-layer="reception"]').check(timeout=15000)
    expect(page.locator("#heard-key")).to_contain_text("nothing yet", timeout=15000)
