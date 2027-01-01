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
                    "ppm_carrier": 1.236,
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
    expect(page.locator("#cal-status")).to_contain_text(
        "timing +1.233 ± 0.010 ppm · carrier +1.236 ppm"
    )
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


def test_probe_only_selected_receiver_and_save_policy(page):  # noqa: F811
    observations, changes = [], []
    serial = "1234567890abcdef"

    def fixture(route):
        url = route.request.url
        probe = "/probe" in url and "stale" not in url  # not the panel's own question
        if probe:
            observations.append(url)
        if "/expectation" in url:
            changes.append(route.request.post_data_json)
        ok = probe and len(observations) == 1
        row = {
            "name": "r2",
            "driver": "airspy",
            "clock": "external" if changes else "internal",
            "reading": {
                "serial": serial,
                "live": ok,
                "why_old": "" if ok else "Check USB",
                "state_text": "external" if ok else "unknown",
            },
            "editable": ok,
        }
        route.fulfill(
            json={"devices": [row], "editing": True, "observed": int(ok), "limits": {"gpsd": ""}}
        )

    page.route("**/api/clock**", fixture)
    log_in(page)
    go(page, "spectrum")
    show(page, "#clk-probe")
    button = page.get_by_role("button", name="Probe r2")
    button.click(timeout=15000)
    expect(page.locator("#clk-status")).to_contain_text("Read 1 of 1")
    assert observations[0].endswith("/api/clock/probe?device=r2")
    save = page.get_by_role("button", name="Save expectation")
    expect(save).to_be_disabled()
    page.get_by_label("Expected clock for r2").select_option("external")
    save.click()
    expect(page.locator("#clk-status")).to_contain_text("Hardware settings are unchanged")
    assert changes == [dict(device="r2", serial=serial, previous="internal", clock="external")]
    button.click()
    expect(page.locator("#clk-status")).to_contain_text("No new reading")
    expect(page.locator("#clk-radios")).to_contain_text("Check USB")
    expect(save).to_have_count(0)


def test_clock_table_and_page_order_on_a_phone(page):  # noqa: F811
    log_in(page)
    go(page, "spectrum")
    names = [
        "Live spectrum", "Side by side", "Band occupancy", "RF map", "Antenna survey",
        "Direction finding", "3D reception map", "FM stations",
        "Gain", "Calibration", "Clock reference",
    ]  # fmt: skip
    expect(page.locator("#jump a")).to_have_count(len(names))
    for link, name in zip(page.locator("#jump a").all(), names, strict=True):
        expect(link).to_contain_text(name)
    page.set_viewport_size({"width": 390, "height": 840})
    show(page, "#clk-radios")
    rows = page.locator("#clk-radios tr:has(td)")
    expect(rows.first).to_be_visible(timeout=15000)
    # One block a radio: nothing cut off, nothing to scroll sideways.
    table = page.locator("#clk-radios")
    assert table.evaluate("t => t.scrollWidth <= t.parentElement.clientWidth + 1")
    cells = rows.first.locator("td")
    assert cells.nth(5).evaluate("e => e.clientWidth") > 250
    assert "Comparison" in cells.nth(4).evaluate("e => getComputedStyle(e, '::before').content")


def test_opening_the_panel_reads_what_is_old_once(page):  # noqa: F811
    asked = []

    def fixture(route):
        if route.request.method == "POST":
            asked.append(route.request.url)
        row = {
            "name": "r2",
            "driver": "airspy",
            "clock": "external",
            "agrees": True if asked else None,
            "reading": {
                "serial": "1",
                "live": bool(asked),
                "why_old": "",
                "state_text": "external",
            },
        }
        route.fulfill(json={"devices": [row], "observed": len(asked), "limits": {"gpsd": ""}})

    page.route("**/api/clock**", fixture)
    log_in(page)
    go(page, "spectrum")
    page.wait_for_timeout(1500)
    assert asked == []  # the panel is further down: nobody looks at it yet
    show(page, "#clk-probe")
    expect(page.locator("#clk-status")).to_contain_text("Read 1 idle just now", timeout=20000)
    show(page, "#p-rf-map")
    show(page, "#clk-probe")
    page.wait_for_timeout(1500)
    assert len(asked) == 1 and asked[0].endswith("/api/clock/probe?stale=true")


def test_old_comparison_carries_its_time(page):  # noqa: F811
    def fixture(route):
        live = "/probe?device" in route.request.url  # not the panel's own question
        reading = {
            "serial": "1",
            "state": "crystal",
            "state_text": "on its own crystal",
            "checked": 1.0,
            "checked_text": "01:19:47",
            "live": live,
        }
        row = {
            "name": "hackrf",
            "driver": "hackrf",
            "clock": "external",
            "agrees": False,
            "note": "is set to `clock: external`, but it is on its own crystal",
            "reading": reading,
        }
        route.fulfill(json={"devices": [row], "observed": int(live), "limits": {"gpsd": ""}})

    page.route("**/api/clock**", fixture)
    log_in(page)
    go(page, "spectrum")
    show(page, "#clk-radios")
    cells = page.locator("#clk-radios tr:has(td)").first.locator("td")
    expect(cells.nth(4)).to_have_text("did not match at 01:19:47", timeout=15000)
    expect(cells.nth(4).locator(".fail")).to_have_count(0)
    expect(cells.nth(5)).to_contain_text("At 01:19:47: is set to")
    page.get_by_role("button", name="Probe hackrf").click()
    expect(cells.nth(4)).to_have_text("does not match")
    expect(cells.nth(4).locator(".fail")).to_have_count(1)
    expect(cells.nth(5)).not_to_contain_text("At 01:19:47")
