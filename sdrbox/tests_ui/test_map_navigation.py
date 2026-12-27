"""Dashboard navigation, RF map sizing and traffic map controls in a simulated session."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import re

from test_dashboard import expect, go, log_in, page, server  # noqa: F401


def test_mobile_navigation_and_panel_history(page):
    page.set_viewport_size({"width": 375, "height": 667})
    page.emulate_media(reduced_motion="reduce")
    log_in(page)
    # On a phone the header row is hidden and each station is a block.
    expect(page.locator("#stations tr").nth(1)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= 375
    page.locator("#add-station").click()
    expect(page.locator("#edit-dlg")).to_be_visible()
    assert page.locator("#f-device").bounding_box()["width"] >= 275
    page.keyboard.press("Escape")
    page.locator('#jump a[href="#top-stations"]').click()
    expect(page.locator("#top-stations")).to_be_focused()
    # Whole pixels: Chromium 160 rounds where the row of tabs sticks, and cut a sliver off it.
    assert page.locator("header").bounding_box()["height"] % 1 == 0
    tabs = page.locator("#pages a:not([hidden])")
    tabs.first.press("End")
    expect(tabs.last).to_be_focused()
    expect(tabs.last).to_be_in_viewport(ratio=1)
    tabs.last.press("ArrowRight")
    expect(tabs.first).to_be_focused()
    expect(tabs.first).to_be_in_viewport(ratio=1)
    go(page, "spectrum")
    rf = page.locator('#jump a[href="#p-rf-map"]')
    fold = page.locator("#p-rf-map button.fold")
    rf.click()
    expect(page).to_have_url(re.compile("/spectrum#p-rf-map$"))
    expect(rf).to_have_attribute("aria-current", "location")
    expect(page.locator("#pages")).to_be_in_viewport(ratio=1)
    expect(page.locator("#p-rf-map h2").first).to_be_focused()
    fold.click()
    expect(page.locator("#rm-card")).to_be_hidden()
    # Re-selecting a fragment with no hashchange still opens a folded panel.
    rf.click()
    expect(page.locator("#rm-card")).to_be_visible()
    fold.click()
    page.locator('#jump a[href="#p-live-spectrum"]').click()
    expect(page).to_have_url(re.compile("#p-live-spectrum$"))
    page.go_back()
    expect(rf).to_have_attribute("aria-current", "location")
    expect(page.locator("#rm-card")).to_be_visible()
    page.wait_for_function(
        """() => {
          const heading = document.querySelector("#p-rf-map h2").getBoundingClientRect();
          return heading.top >= document.querySelector("#jump").getBoundingClientRect().bottom
            && heading.bottom <= innerHeight;
        }"""
    )
    assert page.evaluate("document.documentElement.scrollWidth") <= 375
    assert page.locator("#rm-canvas").bounding_box()["width"] > 300


def test_spectrum_menu_preselects_without_tuning(page, server):
    log_in(page)
    streams = []
    page.on(
        "request", lambda req: streams.append(req.url) if "/spectrum/stream" in req.url else None
    )
    page.select_option('.device-choice[data-device="rtl-3"]', "feature:spectrum")
    page.locator('button[data-action="start"][data-device="rtl-3"]').click()
    expect(page).to_have_url(server["url"] + "/spectrum#p-live-spectrum")
    expect(page.locator("#sp-source")).to_have_value("device:rtl-3")
    expect(page.locator("#sp-freq")).to_have_value("144.800")
    expect(page.locator("#sp-go")).to_be_enabled()
    # An unavailable device must never implicitly select a different receiver.
    page.goto(server["url"] + "/spectrum#p-live-spectrum?radio=missing")
    page.reload()
    expect(page.locator("#sp-info")).to_contain_text("unavailable")
    expect(page.locator("#sp-source")).to_have_value("")
    expect(page.locator("#sp-go")).to_be_disabled()
    page.select_option("#sp-source", "device:rtl-3")
    expect(page.locator("#sp-go")).to_be_enabled()
    assert streams == []


def test_terrain_link_opens_folded_map_and_focuses_tools(page, server):
    page.set_viewport_size({"width": 375, "height": 667})
    log_in(page)
    page.evaluate("localStorage.setItem('sdrbox.folded', JSON.stringify(['p-rf-map']))")
    # A real control ID outside the navigation allowlist cannot unfold a panel.
    page.goto(server["url"] + "/spectrum#rm-locate")
    expect(page.locator("#sv-wizard")).to_be_attached()
    expect(page.locator("#p-rf-map button.fold")).to_have_attribute("aria-expanded", "false")
    page.goto(server["url"])
    page.goto(server["url"] + "/spectrum#rm-terrain-tools")
    summary = page.locator("#rm-terrain-tools summary")
    expect(summary).to_be_focused()
    expect(summary).to_be_in_viewport(ratio=1)
    expect(page.locator("#rm-terrain-check")).to_be_visible()
    expect(page.locator('#jump a[href="#p-rf-map"]')).to_have_attribute("aria-current", "location")
    summary.press("Enter")
    expect(page.locator("#rm-terrain-check")).to_be_hidden()
    page.locator('#jump a[href="#p-live-spectrum"]').click()
    expect(page).to_have_url(re.compile("#p-live-spectrum$"))
    page.go_back()
    expect(summary).to_be_focused()
    expect(page.locator("#rm-terrain-check")).to_be_visible()
    # The survey shortcut may point to the current fragment after folding.
    expect(page.locator("#rm-terrain-area")).to_be_enabled()
    page.locator("#p-rf-map button.fold").click()
    page.locator("#sv-wizard > summary").click()  # on a phone the questions wait to be opened
    page.locator("#sv-tiles").click()
    expect(summary).to_be_focused()
    expect(page.locator("#rm-terrain-area")).to_have_value("50k")


def test_large_rf_map_and_controls_fit_together(page, server):
    page.set_viewport_size({"width": 1440, "height": 900})
    log_in(page)
    page.goto(server["url"] + "/spectrum#p-rf-map")
    expect(page.locator("#rm-canvas")).to_be_in_viewport(ratio=1)
    # Read both boxes in one frame as the panels above them populate.
    canvas, controls = page.evaluate(
        """() => ["rm-canvas", "rm-tools"].map(id =>
           document.getElementById(id).getBoundingClientRect().toJSON())"""
    )
    assert 650 <= canvas["width"] == canvas["height"] <= 840
    assert controls["x"] + controls["width"] <= canvas["x"]
    assert controls["y"] == canvas["y"]
    page.locator("#rm-locate").click()
    expect(page.locator("#rm-canvas")).to_have_css("touch-action", "none")
    page.locator("#rm-pick-cancel").click()
    expect(page.locator("#rm-canvas")).to_have_css("touch-action", "auto")


def test_expand_traffic_map_and_keyboard_navigation(page, server):
    log_in(page)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(server["url"] + "/map#47.37,8.54,9")
    expect(page.locator("#demo-tag")).to_be_visible()
    canvas = page.locator("#map")
    expand = page.locator("#map-expand")
    before = canvas.bounding_box()
    view = page.evaluate("sdrmap.state().view")
    expand.click()
    expect(expand).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#side")).to_be_hidden()
    page.wait_for_function("() => document.querySelector('#map').width === innerWidth")
    assert canvas.bounding_box()["width"] > before["width"]
    assert page.evaluate("sdrmap.state().view") == view
    canvas.press("ArrowRight")
    assert page.evaluate("sdrmap.state().view.lon") > view["lon"]
    canvas.press("+")
    assert page.evaluate("sdrmap.state().view.z") == view["z"] + 1
    canvas.press("Escape")
    expect(expand).to_be_focused()
    expect(page.locator("#side")).to_be_visible()
    page.set_viewport_size({"width": 375, "height": 667})
    expect(page.locator("#map-link")).to_be_in_viewport(ratio=1)
    before = canvas.bounding_box()
    expand.click()
    assert canvas.bounding_box()["height"] > before["height"]
    expand.click()
    expect(page.locator("#side")).to_be_visible()
    layer = page.locator("input[data-layer=ais]")
    layer.press("Space")
    expect(layer).to_be_focused()
    expect(layer).not_to_be_checked()


def test_traffic_map_limits_high_dpi_canvas_and_pending_tiles(page, server):
    log_in(page)
    # Emulate a high-DPI monitor without capturing a multi-megapixel screenshot.
    page.add_init_script("Object.defineProperty(window, 'devicePixelRatio', {value: 4})")
    page.add_init_script(
        """(() => {
          localStorage.setItem("sdrbox.map", JSON.stringify({window: "obsolete"}));
          window.pending = [];
          const original = window.fetch;
          window.fetch = (url, opts) => String(url).startsWith("/api/basemap/")
            ? new Promise(resolve => pending.push(() => resolve(new Response(null, {status: 204}))))
            : original(url, opts);
        })()"""
    )
    page.goto(server["url"] + "/map#47.37,8.54,9")
    expect(page.locator("#demo-tag")).to_be_visible()
    expect(page.locator("#window")).to_have_value("3600")
    page.wait_for_function("() => pending.length === 8")
    page.locator("#map-expand").click()
    page.locator("#zin").click()
    page.wait_for_function("() => sdrmap.state().view.z === 10")
    assert page.evaluate("pending.length") == 8
    assert (
        page.evaluate(
            "document.querySelector('#map').width * document.querySelector('#map').height"
        )
        <= 3840 * 2160
    )
    # One freed slot lets a tile for the current view start.
    page.evaluate("pending.shift()()")
    page.wait_for_function("() => pending.length === 8")
    page.locator("#map-expand").click()
    page.select_option("#basemap", "off")
    page.evaluate("pending.splice(0).forEach(done => done())")
    expect(page.locator("#mapnote")).to_be_hidden()


def test_an_answer_that_breaks_off_costs_its_own_layer_only(page, server):
    """The line went down in the middle of an answer: the rest of the map goes on."""
    broken = []
    for part in ("survey/layer", "adsb/compare"):
        page.route(
            f"**/api/{part}*",
            lambda route: (
                broken.append(route.request.url),
                route.fulfill(content_type="application/json", body='{"receivers": ['),
            ),
        )
    log_in(page)
    page.goto(server["url"] + "/map")
    page.wait_for_function("() => window.sdrmap?.state().sats != null")  # asked for with them
    assert broken
