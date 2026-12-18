"""Dashboard-only calibration with the deterministic simulated receiver."""

from test_dashboard import (
    expect,
    go,
    log_in,
    page,  # noqa: F401
    server,  # noqa: F401
    show,
)


def test_dab_and_known_carrier_on_a_small_screen(page):  # noqa: F811
    log_in(page)
    go(page, "spectrum")
    page.set_viewport_size({"width": 390, "height": 840})
    show(page, "#p-calibration")
    expect(page.locator("#cal-radio")).to_be_visible(timeout=10000)
    page.select_option("#cal-radio", "nesdr")
    page.select_option("#cal-method", "dab")
    page.select_option("#cal-channel", "12C")
    page.select_option("#cal-duration", "5")
    page.click("#cal-start")
    status = page.locator("#cal-status")
    expect(status).to_contain_text("DAB+ 12C")
    expect(status).to_contain_text("Simulation only")
    expect(page.locator("#cal-save")).to_be_hidden()
    page.select_option("#cal-radio", "airspy")
    expect(page.locator("#cal-method")).to_have_value("dab")
    page.click("#cal-start")
    expect(status).to_contain_text("airspy")
    expect(status).to_contain_text("DAB+ 12C")
    page.select_option("#cal-method", "carrier")
    expect(page.locator("#cal-channel")).to_be_hidden()
    page.select_option("#cal-radio", "hackrf")
    page.fill("#cal-carrier", "7.85M")
    page.click("#cal-start")
    expect(status).to_contain_text("7.85 MHz")
    expect(status).to_contain_text("carrier SNR")
    expect(page.locator("#cal-save")).to_be_hidden()
    assert page.locator("#cal-controls").evaluate("el => el.scrollWidth <= el.clientWidth + 1")


def test_save_requires_explicit_action_for_the_measured_radio(page):  # noqa: F811
    """Stand in for a physical reading without enabling writes in simulation."""
    requests = []

    def record_save(route):
        requests.append(route.request.post_data_json)
        route.fulfill(json={"device": "nesdr", "ppm": 1.234})

    page.route(
        "**/api/calibration/measure",
        lambda route: route.fulfill(
            json={
                "device": "nesdr",
                "method": "dab",
                "reference": "12C",
                "ppm": 1.234,
                "receipt": "measured",
                "detail": {
                    "frames": 20,
                    "quality": 0.9,
                    "ppm_timing": 1.233,
                    "ppm_timing_err": 0.01,
                },
            }
        ),
    )
    page.route("**/api/calibration/apply", record_save)
    log_in(page)
    go(page, "spectrum")
    show(page, "#p-calibration")
    page.select_option("#cal-radio", "nesdr")
    page.click("#cal-start")
    save = page.locator("#cal-save")
    expect(save).to_contain_text("Save +1.234 ppm for nesdr")
    page.select_option("#cal-radio", "airspy")
    expect(save).to_be_hidden()
    assert not requests
    page.select_option("#cal-radio", "nesdr")
    page.select_option("#cal-method", "dab")
    page.click("#cal-start")
    save.click()
    expect(page.locator("#cal-status")).to_contain_text("backed up and reloaded")
    assert requests == [{"device": "nesdr", "receipt": "measured"}]
    expect(save).to_be_hidden()


def test_power_consent_resets_between_captures_and_radios(page):  # noqa: F811
    log_in(page)
    go(page, "spectrum")
    show(page, "#p-calibration")
    page.select_option("#cal-radio", "airspy")
    expect(page.locator("#cal-hint")).to_contain_text("Airspy")
    page.select_option("#cal-bias", "on")
    expect(page.locator("#cal-warning")).to_contain_text("4.5 V")
    expect(page.locator("#cal-start")).to_be_disabled()
    page.check("#cal-confirm")
    page.click("#cal-start")
    expect(page.locator("#cal-status")).to_contain_text("Simulation only")
    expect(page.locator("#cal-start")).to_be_disabled()
    page.check("#cal-confirm")
    page.select_option("#cal-radio", "hackrf")
    expect(page.locator("#cal-bias")).to_have_value("")
    expect(page.locator("#cal-confirm")).not_to_be_checked()
    page.select_option("#cal-radio", "nesdr")
    expect(page.locator("#cal-power")).to_be_hidden()
