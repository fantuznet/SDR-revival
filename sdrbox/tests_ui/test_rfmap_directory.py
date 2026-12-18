"""End-to-end directory import, band selection and antenna-specific surveys."""

# The dashboard fixtures run sdrdsp in a child process and simulate the receivers.
# ruff: noqa: F811
from test_dashboard import api, expect, go, log_in, page, server, show  # noqa: F401


def test_repeaters_and_survey_profile_from_the_dashboard(page, server):
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    expect(page.locator("#rm-summary")).to_contain_text("no map yet", timeout=20000)
    page.click("#rm-ham summary")
    page.click("#rm-ham-import")
    expect(page.locator("#rm-import-kind")).to_have_value("repeaters")
    page.set_input_files(
        "#rm-import-file",
        {
            "name": "sites.csv",
            "mimeType": "text/csv",
            "buffer": b"callsign,lat,lon,freq_mhz,mode\nTEST-1,47.38,8.5,145.625,FM\nTEST-2,47.39,8.5,439.5,DMR\n",
        },
    )
    page.click("#rm-import-go")
    table = page.locator("#rm-ham-table")
    expect(table).to_contain_text("TEST-1", timeout=20000)
    expect(table).to_contain_text("TEST-2")
    page.select_option("#rm-ham-band", "band")
    expect(table).not_to_contain_text("TEST-2")
    table.get_by_role("button", name="145.625 MHz").click()
    expect(page.locator("#rm-freq")).to_have_value("145.625M")
    page.select_option("#rm-ham-band", "exact")
    expect(table).to_contain_text("TEST-1", timeout=20000)
    expect(page.locator("#rm-profile-count")).to_contain_text("no readings")
    page.select_option("#rm-m-radio", "hackrf")
    expect(page.locator("#rm-m-go")).to_be_disabled()
    expect(page.locator("#rm-pause")).to_be_visible()
    page.check("#rm-pause-ok")
    expect(page.locator("#rm-m-go")).to_be_enabled()
    expect(page.locator("#rm-m-walk")).to_be_disabled()
    page.select_option("#rm-m-where", "box")
    page.select_option("#rm-bias-mode", "off")
    page.fill("#rm-antenna", "Whip <A>")
    with page.expect_request("**/api/rfmap/measure") as request:
        page.click("#rm-m-go")
    body = request.value.post_data_json
    assert body["bias_tee"] is False and body["take_over"] is True
    assert body["receiver_id"] and body["freq"] == "145.625M"
    expect(page.locator("#rm-pause-ok")).not_to_be_checked()
    page.click("#rm-profile summary")
    profile = page.locator("#rm-profile-table")
    expect(profile).to_contain_text("Whip <A>", timeout=30000)
    expect(profile).to_contain_text("DC off")
    expect(profile).to_contain_text("simulated")
    expect(profile).to_contain_text("145.625 MHz")
    assert not profile.locator("a").count()
    page.set_viewport_size({"width": 375, "height": 700})
    assert page.locator("#rm-card").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    assert api(server, "/api/rfmap/data")["imports"]["repeaters"] == 2


def test_first_mobile_reading_centres_view_without_saving_and_reports_resume_failure(page, server):
    # The fixture includes a fixed box position. Simulate a first visit
    # without one, and a station failing to resume after a successful capture.
    # The survey, point storage and reload use the real controller and DSP.
    def unplaced(route):
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "has_location": False})

    def failed_restart(route):
        response = route.fetch()
        result = response.json()
        result["point"]["restart_errors"] = ["explore: receiver unavailable"]
        route.fulfill(response=response, json=result)

    before = api(server, "/api/location")["location"]
    log_in(page)
    page.route("**/api/rfmap?*", unplaced)
    page.route("**/api/rfmap/measure", failed_restart)
    page.add_init_script("""
        Object.defineProperty(navigator, "geolocation", {value: {
          getCurrentPosition(ok) { ok({coords:{latitude:46.21,longitude:6.1,accuracy:5}}); }
        }});
    """)
    go(page, "spectrum")
    show(page, "#rm-card")
    expect(page.locator("#rm-summary")).not_to_be_empty(timeout=20000)
    page.select_option("#rm-m-radio", "hackrf")
    page.check("#rm-pause-ok")
    page.click("#rm-m-go")
    expect(page.locator("#rm-m-err")).to_contain_text("receiver unavailable", timeout=20000)
    expect(page.locator("#rm-m-status")).to_contain_text("paused")
    expect(page.locator("#rm-m-status")).not_to_contain_text("restarted")
    expect(page.locator("#rm-spot-text")).to_contain_text("46.21000, 6.10000")
    expect(page.locator("#rm-summary")).to_contain_text("1 measured point", timeout=20000)
    assert api(server, "/api/location")["location"] == before
