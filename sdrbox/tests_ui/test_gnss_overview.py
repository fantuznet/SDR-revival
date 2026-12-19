"""GNSS-SDR controls on Overview, using the demo server and local API fixtures."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import time

from test_dashboard import expect, log_in, page, server  # noqa: F401


def _open_gnss(page):
    log_in(page)
    expect(page.locator("#live")).to_have_text("live", timeout=15000)
    page.locator('#jump a[href="#p-gnss-sdr"]').click()
    expect(page.locator("#p-gnss-sdr h2").first).to_be_focused()
    expect(page.locator("#p-gps")).to_have_count(0)


def test_simulated_fix_and_tracking_link_on_phone(page, server):
    page.set_viewport_size({"width": 375, "height": 667})
    _open_gnss(page)
    page.select_option("#gnss-radio", "bladerf")
    page.select_option("#gnss-mode", "fix")
    expect(page.locator("#gnss-duration")).to_have_value("default")
    # The demo configuration allows up to 60 seconds.
    expect(page.locator('#gnss-duration option[value="90"]:enabled')).to_have_count(0)
    page.select_option("#gnss-duration", "45")
    page.locator("#p-gnss-sdr details", has=page.locator("#gnss-command")).locator(
        "summary"
    ).click()
    expect(page.locator("#gnss-command")).to_contain_text("sdrdsp gps snap")
    expect(page.locator("#gnss-command")).to_contain_text("--fix-seconds 45")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    with page.expect_response("**/api/gps/capture") as capture:
        page.click("#gnss-start")
    assert capture.value.ok
    assert capture.value.request.post_data_json == {
        "device": "bladerf",
        "fix": True,
        "fix_seconds": 45,
        "immediate": True,
    }
    run = capture.value.json()["running"]
    assert run["id"] and run["fix_seconds"] == 45
    result = page.locator("#gnss-result")
    expect(result).to_contain_text("satellites", timeout=60000)
    expect(result).to_contain_text("Simulated")
    expect(result).to_contain_text("ppm")
    status = page.request.get(server["url"] + "/api/gps").json()
    radio = next(r for r in status["radios"] if r["name"] == "bladerf")
    assert radio["last"]["run_id"] == run["id"]
    assert radio["last"]["simulated"] is True

    page.click("#gnss-tracking")
    expect(page).to_have_url(server["url"] + "/track#p-gps")
    expect(page.locator("#gps-fix")).to_contain_text("simulated", timeout=15000)
    expect(page.locator("#p-gnss-sdr")).to_have_count(0)


def _status():
    return {
        "settings": {"enabled": True, "fix_seconds": 60},
        "gnss_sdr": True,
        "running": None,
        "radios": [{"name": "rtl", "driver": "rtlsdr", "idle": True, "present": True}],
    }


def test_missing_decoder_offers_snapshot_and_reports_capture_error(page):
    status = _status()
    status["gnss_sdr"] = False
    status["radios"][0].update(
        bias_tee=False, bias_setting="biastee=false", bias_warning="Check <power> conflict"
    )
    page.route("**/api/gps", lambda route: route.fulfill(json=status))
    page.route(
        "**/api/gps/capture",
        lambda route: route.fulfill(status=422, json={"detail": "Check <antenna> power"}),
    )
    _open_gnss(page)
    expect(page.locator("#gnss-mode")).to_have_value("snap")
    expect(page.locator("#gnss-hint")).to_contain_text("GNSS-SDR")
    expect(page.locator("#gnss-hint")).to_contain_text("more-decoders")
    expect(page.locator("#gnss-hint")).to_contain_text("Check <power> conflict")
    expect(page.locator("#gnss-hint power")).to_have_count(0)
    expect(page.locator("#gnss-command")).to_contain_text("rtlsdr:serial=…")
    expect(page.locator("#gnss-command")).to_contain_text("--no-bias-tee --setting biastee=false")
    expect(page.locator("#gnss-stop")).to_be_hidden()
    with page.expect_request("**/api/gps/capture") as capture:
        page.click("#gnss-start")
    assert capture.value.post_data_json == {"device": "rtl", "fix": False, "immediate": True}
    expect(page.locator("#gnss-error")).to_contain_text("Check <antenna> power")
    expect(page.locator("#gnss-error antenna")).to_have_count(0)
    expect(page.locator("#gnss-start")).to_be_enabled()


def test_stop_targets_displayed_run_and_never_reports_old_position_as_new(page):
    now = time.time()
    status = _status()
    run = {
        "id": "a7" * 16,
        "device": "rtl",
        "fix": True,
        "fix_seconds": 60,
        "seconds": 7,
        "since": now - 7,
    }
    status["running"] = run
    # The server retains the last good position even after a later failure.
    status["fix"] = {
        "device": "rtl",
        "time": now - 300,
        "lat": 55.4321,
        "lon": 8.7654,
        "alt": 45,
        "sats": 6,
    }
    radio = status["radios"][0]
    radio["last"] = {
        "run_id": "b3" * 16,
        "device": "rtl",
        "time": now - 300,
        "fix": {"ok": True, "position": status["fix"]},
    }

    def stop(route):
        status["running"] = None
        route.fulfill(json={"cancelled": True})

    page.route("**/api/gps", lambda route: route.fulfill(json=status))
    page.route("**/api/gps/cancel", stop)
    _open_gnss(page)
    expect(page.locator("#gnss-state")).to_contain_text("Running")
    expect(page.locator("#gnss-start")).to_be_disabled()
    with page.expect_request("**/api/gps/cancel") as cancel:
        page.click("#gnss-stop")
    assert cancel.value.post_data_json == {"id": run["id"]}
    expect(page.locator("#gnss-stop")).to_be_hidden()
    expect(page.locator("#gnss-start")).to_be_enabled()
    result = page.locator("#gnss-result")
    expect(result).to_contain_text("No matching result")
    expect(result).not_to_contain_text("55.4321")

    # Once the matching report arrives, show the reason for this run.
    failure = {"device": "rtl", "time": now, "why": "stopped: cancelled"}
    status["fix_failure"] = failure
    radio["last"] = {
        "run_id": run["id"],
        "device": "rtl",
        "time": now,
        "fix": {"ok": False, "why": failure["why"]},
    }
    page.click("#gnss-refresh")
    expect(result).to_contain_text("No fix")
    expect(result).to_contain_text("cancelled")
    expect(result).not_to_contain_text("55.4321")
