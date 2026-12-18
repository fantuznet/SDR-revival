"""GPS quality, location permissions and map navigation with simulated API results."""

import time

import pytest
from test_dashboard import go, log_in, server, show  # noqa: F401
from test_dashboard import page as dashboard_page  # noqa: F401

expect = pytest.importorskip("playwright.sync_api").expect


@pytest.mark.parametrize("mode", ["dashboard", "locked", "failed"])
def test_location_permission_and_fix_quality(dashboard_page, mode):  # noqa: F811
    page = dashboard_page
    saved = []
    point = {"lat": -34.75, "lon": -58.5, "alt": 7.7}
    now = time.time()

    def gps(route):
        response = {
            "fix": {
                **point,
                "device": "rtl",
                "sats": 5,
                "spread_m": 1.2,
                "fixes": 3,
                "time": now - 300,
                "source": "nmea-gga",
                "hdop": 1.3,
            },
            "location": point,
            "location_from_fix": not saved,
            "settings": {"enabled": False, "fix_seconds": 75, "every_s": 1800},
            "editable": False,
            "gnss_sdr": True,
            "radios": [
                {
                    "name": "rtl",
                    "idle": True,
                    "bias_tee": False,
                    "radio_bias_tee": True,
                    "method": "doppler-median",
                    "clock": "external",
                    "measured_ppm": 0.04,
                    "last": {
                        "fix": {
                            "satellites": [
                                {"prn": 3, "elevation": 24, "azimuth": 93, "cn0_dbhz": 42}
                            ]
                        }
                    },
                }
            ],
        }
        if mode == "failed":
            response["fix_failure"] = {"device": "rtl", "time": now, "why": "No fix <signal>"}
        route.fulfill(json=response)

    def location(route):
        if route.request.method == "PUT":
            saved.append(route.request.post_data_json)
        route.fulfill(json={"editable": mode == "dashboard", "reason": "Location locked"})

    page.route("**/api/gps", gps)
    page.route("**/api/location", location)
    log_in(page)
    go(page, "track")
    show(page, "#gps-radios")
    fix = page.locator("#gps-fix")
    expect(fix).to_contain_text("NMEA GGA")
    expect(fix).to_contain_text("HDOP 1.3")
    expect(fix).to_contain_text("Clock reference only")
    expect(page.locator("#gps-radios")).to_contain_text("lock unknown")
    expect(page.locator("#gps-radios")).to_contain_text("Check antenna power")
    expect(page.locator("#gps-note")).to_contain_text("only on demand")
    expect(page.locator("[data-gps-fix]")).to_have_attribute("title", "75 s of L1, then GNSS-SDR")
    use = fix.get_by_role("button", name="Use as station location")
    if mode == "dashboard":
        expect(page.locator("#gps-sky")).to_contain_text("NMEA GSV")
        expect(page.locator("#gps-sky g title")).to_contain_text("42.0 dB-Hz")
        use.click()
        expect(page.locator("#gps-msg")).to_contain_text("Station location set")
        assert saved == [point]
        expect(fix.get_by_role("link", name="Open RF map")).to_have_attribute(
            "href", "/spectrum#p-rf-map"
        )
    else:
        expect(use).to_have_count(0)
        expect(fix).to_contain_text("Location locked" if mode == "locked" else "No fix <signal>")
        assert not saved
