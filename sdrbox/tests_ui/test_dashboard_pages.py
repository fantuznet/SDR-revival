"""Tracking, Spectrum & RF, Lab, Map and Transmit pages: layout and state fixes."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import re

from test_dashboard import TOKEN, api, expect, go, log_in, page, server, show  # noqa: F401


def test_lab_live_runs_are_running_filtered_and_compared(page, server):
    log_in(page)
    go(page, "lab")
    show(page, "#wb-runs")
    live = page.locator("#wb-runs tr", has=page.locator("span.tag", has_text="live"))
    expect(live.first).to_be_visible(timeout=15000)
    # The stations autostarted before the workbench: their runs stay open.
    expect(live.first.locator("td").last).to_contain_text("running")
    assert all(r["state"] == "running" for r in api(server, "/api/runs?kind=live")["items"][:3])
    expect(live.first.locator("input[data-run]")).to_have_attribute(
        "aria-label", re.compile(r"Pick run \d+ to compare")
    )
    # One station only.
    expect(page.locator("#wb-filter option[value='aprs']")).to_be_attached(timeout=15000)
    page.select_option("#wb-filter", "aprs")
    rows = page.locator("#wb-runs tr:has(input[data-run])")
    expect(rows.first).to_contain_text("aprs")
    for i in range(rows.count()):
        expect(rows.nth(i).locator("td").nth(3)).to_have_text("aprs")
    page.select_option("#wb-filter", "")
    # Two live runs: no replay speed, decodes counted while both ran.
    boxes = live.locator("input[data-run]")
    boxes.nth(0).check()
    boxes.nth(1).check()
    page.click("#wb-compare")
    expect(page.locator("#wb-out")).to_contain_text("Decodes while both ran")
    expect(page.locator("#wb-out")).not_to_contain_text("Replay speed")
    expect(page.locator("#wb-out")).not_to_contain_text("Median level")
    # A run with no decodes says so instead of a bare header row.
    page.locator("#wb-runs a[data-show]").first.click()
    expect(page.locator("#wb-out")).to_contain_text("Run ")


def test_fox_mark_needs_something_to_keep(page):
    log_in(page)
    go(page, "track")
    show(page, "#fx-mark")
    expect(page.locator("#fx-mark")).to_be_disabled()
    expect(page.locator("#fx-mark-why")).to_contain_text("Start the meter")
    expect(page.locator("#fx-plot")).to_be_hidden()  # no empty map box before a placed reading
    page.fill("#fx-note", "by the oak")
    expect(page.locator("#fx-mark")).to_be_enabled()
    expect(page.locator("#fx-mark-why")).to_have_text("")
    page.fill("#fx-note", "")
    expect(page.locator("#fx-mark")).to_be_disabled()
    expect(page.locator("#fx-note")).to_have_attribute("aria-label", "Note for this reading")


def test_adsb_reset_keeps_the_running_receivers(page):
    log_in(page)
    go(page, "track")
    show(page, "#ab-reset")
    expect(page.locator("#ab-table tr")).not_to_have_count(0, timeout=15000)
    page.click("#ab-reset")
    page.wait_for_timeout(300)
    expect(page.locator("#ab-notes")).not_to_contain_text("No ADS-B station is running")
    expect(page.locator("#ab-polar circle").first).to_be_attached()


def test_adsb_high_noise_hint_clears_with_the_reading(page):
    high = True

    def compare(route):
        body = route.fetch().json()
        if high and body["receivers"]:
            body["receivers"][0].update(name="roof <b>RTL</b>", high_noise_dbfs=-14.2)
        route.fulfill(json=body)

    page.route("**/api/adsb/compare", compare)
    log_in(page)
    go(page, "track")
    show(page, "#ab-reset")
    notes = page.locator("#ab-notes")
    expect(notes).to_contain_text("roof <b>RTL</b> has high noise at 1090 MHz (-14.2 dBFS)")
    expect(notes).to_contain_text("Try lower RTL-SDR gain")
    high = False
    expect(notes).not_to_contain_text("Try lower RTL-SDR gain", timeout=15000)


def test_adsb_panel_says_when_the_map_is_missing_or_empty(page):
    answer = {}

    def compare(route):
        body = route.fetch().json()
        route.fulfill(json={**body, "map": answer or body["map"]})

    page.route("**/api/adsb/compare", compare)
    log_in(page)
    go(page, "track")
    show(page, "#ab-reset")
    notes = page.locator("#ab-notes")
    expect(notes.get_by_role("link", name="open the map")).to_be_visible(timeout=15000)
    answer.update(state="off", port=8078, aircraft=None, problem=None)
    expect(notes).to_contain_text("no map on port 8078", timeout=15000)
    expect(notes.get_by_role("link", name="open the map")).to_have_count(0)
    answer.update(state="no data", problem="the map runs but gets <b>none</b>")
    expect(notes).to_contain_text("Map: the map runs but gets <b>none</b>", timeout=15000)
    expect(notes.get_by_role("link", name="open the map")).to_be_visible()


def test_spectrum_placeholder_gain_folds_and_survey_direction(page):
    log_in(page)
    go(page, "spectrum")
    show(page, "#sp-trace")
    expect(page.locator("#sp-wf")).to_be_hidden()
    # The hint is drawn on the trace: some pixels are lighter than the background.
    page.wait_for_function(
        """() => { const c = document.getElementById("sp-trace").getContext("2d");
                  return c.getImageData(0, 0, c.canvas.width, c.canvas.height).data.some((v, i) => i % 4 === 0 && v > 100); }"""
    )
    show(page, "#gn-radios")
    folds = page.locator("#gn-radios > details")
    expect(folds.first).to_be_attached(timeout=15000)
    expect(page.locator("#gn-radios > details[open]").first).to_be_attached()
    expect(page.locator("#gn-radios > details:not([open])").first).to_be_attached()
    expect(folds.first.locator("[data-sum]")).to_contain_text("pinned")
    show(page, "#sv-radios")
    expect(page.locator("#sv-radios tr[data-dev]").first).to_be_visible(timeout=15000)
    expect(page.locator("#sv-radios th.sv-dir-h")).to_be_hidden()
    hack = page.locator('#sv-radios tr[data-dev="hackrf"]')
    hack.locator(".sv-type").select_option("yagi")
    expect(page.locator("#sv-radios th.sv-dir-h")).to_be_visible()
    expect(hack.locator(".sv-type")).to_have_attribute("title", re.compile("Yagi", re.I))


def test_the_hackrf_card_checks_its_amplifier(page, server):
    log_in(page)
    api(server, "/api/devices/hackrf/free", "POST")  # OpenWebRX+ holds it in the demo
    go(page, "spectrum")
    show(page, "#gn-radios")
    card = page.locator("#gn-radios > details", has=page.locator("summary b", has_text="hackrf"))
    card.evaluate("el => (el.open = true)")
    button = card.locator("[data-ampcheck]")
    expect(button).to_be_visible(timeout=15000)
    expect(page.locator("[data-ampcheck]")).to_have_count(1)  # no other radio has one
    button.click()
    expect(page.locator("#gn-err")).to_be_empty()
    said = card.locator("[data-amp]")
    expect(said).to_contain_text("The receive amplifier works", timeout=30000)
    expect(said).to_contain_text("Checked")
    page.reload()  # the box keeps it
    show(page, "#gn-radios")
    expect(page.locator("#gn-radios [data-amp]", has_text="works")).to_be_attached(timeout=15000)


def test_map_has_live_state_and_log_out(page, server):
    log_in(page)
    page.goto(server["url"] + "/map")
    expect(page.locator("#map-live")).to_contain_text("live", timeout=15000)
    expect(page.locator("#logout")).to_be_visible()
    page.click("#logout")
    expect(page.locator("#login")).to_be_visible()
    page.fill("#login-token", TOKEN)
    page.click("#login button[type=submit]")
    expect(page.locator("#login")).to_be_hidden()


def test_transmit_on_a_phone_stacks_and_explains_the_empty_log(page, server):
    log_in(page)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(server["url"] + "/tx")
    expect(page.locator("#t-device option").first).to_be_attached(timeout=15000)
    label = page.locator("label[for='t-device']").bounding_box()
    field = page.locator("#t-device").bounding_box()
    assert field["y"] > label["y"] + label["height"] - 2  # under its label
    assert field["width"] > 300  # the whole width, not squeezed beside a 170 px label
    expect(page.locator("#t-freq-hint")).to_be_hidden()
    page.fill("#t-freq", "432.5")
    expect(page.locator("#t-freq-hint")).to_contain_text("70 cm")
    if not api(server, "/api/tx/audit?limit=1"):
        expect(page.locator("#audit")).to_contain_text("Nothing transmitted or armed yet")


def test_antenna_survey_form_fits_a_phone(page):
    """One block a radio, every question in reach without scrolling sideways."""
    page.set_viewport_size({"width": 390, "height": 840})
    log_in(page)
    go(page, "spectrum")
    show(page, "#sv-wizard")
    row = page.locator("#sv-radios tr[data-dev]").first
    expect(row).to_be_attached(timeout=15000)
    expect(row).to_be_hidden()  # the way to the results is short until the questions are asked for
    page.click("#sv-wizard > summary")
    expect(row).to_be_visible()
    table = page.locator("#sv-radios")
    assert table.evaluate("t => t.scrollWidth <= t.parentElement.clientWidth + 1")
    assert row.bounding_box()["height"] < 330
    for name in (".sv-job", ".sv-type", ".sv-place"):
        assert row.locator(name).bounding_box()["width"] > 200
    row.locator(".sv-path summary").click()
    expect(row.locator(".sv-path-calibration")).to_be_visible()
    assert table.evaluate("t => t.scrollWidth <= t.parentElement.clientWidth + 1")
    # The direction appears for a directional antenna only.
    expect(row.locator(".sv-heading")).to_be_hidden()
    row.locator(".sv-type").select_option("yagi")
    expect(row.locator(".sv-heading")).to_be_visible()
    second = page.locator("#sv-radios tr[data-dev]").nth(1)
    expect(second.locator(".sv-heading")).to_be_hidden()


def test_a_press_on_a_tab_counts_when_the_row_changes_size(page):
    """The row of tabs went back to the open page with each change of size: a press that had
    begun on another tab ended beside it, and nothing opened (issue 592)."""
    page.set_viewport_size({"width": 390, "height": 840})
    log_in(page)
    tab = page.locator('#pages a[data-page="spectrum"]')
    tab.scroll_into_view_if_needed()
    page.wait_for_function("document.getElementById('pages').scrollLeft > 0")
    box = tab.bounding_box()
    page.mouse.move(box["x"] + 12, box["y"] + box["height"] / 2)
    page.mouse.down()
    # A scroll bar that appears beside the page takes this much. (A change of the window
    # itself ends the press in Chromium.)
    page.evaluate(
        """async () => {
          document.getElementById("pages").style.marginRight = "15px";
          for (let i = 0; i < 4; i++) await new Promise(requestAnimationFrame);
        }"""
    )
    page.mouse.up()
    expect(page.locator('#pages a[data-page="spectrum"]')).to_have_attribute("aria-current", "page")


def test_the_open_page_stays_in_the_row_when_the_window_gets_narrow(page):
    log_in(page)
    go(page, "system")
    page.set_viewport_size({"width": 390, "height": 840})
    expect(page.locator('#pages a[data-page="system"]')).to_be_in_viewport(ratio=1)
