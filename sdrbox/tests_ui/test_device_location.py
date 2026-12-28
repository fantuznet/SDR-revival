"""Phone position controls use the browser only after a click and keep manual fallbacks."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
from test_dashboard import api, expect, go, log_in, page, server, show  # noqa: F401


def test_fox_explains_insecure_context_and_keeps_manual_input(page):
    log_in(page)
    page.add_init_script("Object.defineProperty(window, 'isSecureContext', {value: false});")
    go(page, "track")
    show(page, "#fx-here")
    page.click("#fx-here")
    expect(page.locator("#fx-location")).to_contain_text("trusted HTTPS")
    expect(page.locator("#fx-location")).to_contain_text("certificate fingerprint")
    expect(page.locator("#fx-location")).to_contain_text("Enter coordinates")
    page.fill("#fx-lat", "46.1")
    page.fill("#fx-lon", "7.2")
    expect(page.locator("#fx-lat")).to_have_attribute("data-where", "typed")
    expect(page.locator("#fx-location")).to_be_empty()


def test_fox_position_cannot_overwrite_manual_edits(page):
    log_in(page)
    page.add_init_script("""
        Object.defineProperty(navigator, "geolocation", {value: {
          getCurrentPosition(ok) { window.locate = () => ok({coords:{latitude:46,longitude:7}}); }
        }});
    """)
    go(page, "track")
    show(page, "#fx-here")
    assert page.evaluate("window.locate === undefined")
    page.click("#fx-here")
    page.fill("#fx-lat", "46.2")
    page.evaluate("window.locate()")
    expect(page.locator("#fx-lat")).to_have_value("46.2")
    page.click("#fx-here")
    page.evaluate("window.locate()")
    expect(page.locator("#fx-lat")).to_have_value("46.000000")
    expect(page.locator("#fx-lat")).to_have_attribute("data-where", "phone")


def test_survey_location_failures_keep_manual_recovery_and_release_the_watch(page, server):
    # Walking surveys require an idle receiver. The demo autostarts all six.
    api(server, "/api/devices/hackrf/free", "POST")
    log_in(page)
    page.add_init_script("""
        window.fixes = 0;
        window.released = [];
        Object.defineProperty(navigator, "geolocation", {value: {
          getCurrentPosition(ok, fail) { fail({code: ++window.fixes}); },
          watchPosition(ok, fail) {
            window.watchError = () => fail({code: 3});
            return 17;
          },
          clearWatch(id) { window.released.push(id); }
        }});
    """)
    go(page, "spectrum")
    show(page, "#rm-card")
    # The initial DSP result changes the layout under a narrow viewport.
    expect(page.locator("#rm-summary")).not_to_be_empty(timeout=20000)
    assert page.evaluate("window.fixes") == 0
    page.click("#rm-m-go")
    expect(page.locator("#rm-m-err")).to_contain_text("Location permission denied")
    expect(page.locator("#rm-m-err")).to_contain_text("where I click on the map")
    page.click("#rm-locate")
    page.click("#rm-here")
    expect(page.locator("#rm-pick-err")).to_contain_text("Position unavailable")
    page.click("#rm-pick-cancel")
    page.click("#rm-m-walk")
    page.evaluate("window.watchError()")
    expect(page.locator("#rm-m-status")).to_have_text("Walking survey stopped.")
    expect(page.locator("#rm-m-walk")).to_have_text("Start walking")
    expect(page.locator("#rm-m-err")).to_contain_text("Position timed out")
    expect(page.locator("#rm-m-err")).not_to_contain_text("HTTPS")
    assert page.evaluate("window.released") == [17]


def test_ham_location_timeout_preserves_typed_position(page):
    log_in(page)
    page.add_init_script("""
        Object.defineProperty(navigator, 'geolocation', {value: {
            getCurrentPosition(ok, fail) { fail({code: 3}); }
        }});
    """)
    go(page, "ham")
    page.click("#hw-move summary")
    page.fill("#hw-lat", "46.1")
    page.click("#hw-gps")
    expect(page.locator("#hw-where-msg")).to_contain_text("Position timed out")
    expect(page.locator("#hw-where-msg")).to_contain_text("grid locator")
    expect(page.locator("#hw-lat")).to_have_value("46.1")
    expect(page.locator("#hw-gps")).to_be_enabled()
