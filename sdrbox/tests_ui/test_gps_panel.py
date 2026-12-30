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
            response["radios"][0].update(
                radio_bias_tee=False, bias_warning="Check <power> conflict"
            )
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
    expect(fix.locator("abbr", has_text="GF05sg").first).to_have_attribute("title", "GF05sg00")
    expect(fix).to_contain_text("HDOP 1.3")
    expect(fix).to_contain_text("Clock reference only")
    expect(page.locator("#gps-radios")).to_contain_text("lock unknown")
    expect(page.locator("#gps-radios")).to_contain_text("Check antenna power")
    if mode == "failed":
        expect(page.locator("#gps-radios")).to_contain_text("Check <power> conflict")
        expect(page.locator("#gps-radios power")).to_have_count(0)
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


def test_fix_offset_is_read_only_and_checks_age(dashboard_page):  # noqa: F811
    page = dashboard_page
    saved = []
    fix = {"lat": 10, "lon": -179.999, "alt": 0, "sats": 7, "time": time.time(), "device": "rtl"}
    view = {"fix": fix, "location": {"lat": 10, "lon": 179.999}}

    def location(route):
        if route.request.method != "GET":
            saved.append(route.request.method)
        route.fulfill(json={"editable": True})

    page.route("**/api/gps", lambda route: route.fulfill(json=view))
    page.route("**/api/location", location)
    log_in(page)
    go(page, "track")
    show(page, "#gps-radios")
    note = page.locator("#gps-offset")
    expect(note).to_contain_text("GPS offset 219 m")
    expect(note).to_contain_text("stays at its saved location")
    for changes, expected in (
        ({"lon": -179.9999}, "GPS offset 120 m"),
        ({"lon": 179.9995}, "GPS within 100 m"),
        ({"time": time.time() - 3600}, "get a fresh position"),
        ({"time": time.time() + 3600}, "check the fix time"),
    ):
        fix.update(changes)
        page.reload()
        show(page, "#gps-radios")
        expect(note).to_contain_text(expected, ignore_case=True)
    assert not saved


def test_gps_apply_only_for_current_candidate(dashboard_page):  # noqa: F811
    page = dashboard_page
    writes = []

    def gps(route):
        measured = {
            "driver": "hackrf",
            "idle": True,
            "method": "ephemeris",
            "measured_ppm": -3.2,
            "last": {"time": time.time(), "heard": 5},
        }
        current = {**measured, "name": "live"}
        if not writes:
            current["apply_receipt"] = "first"
        else:
            current["ppm"] = measured["measured_ppm"]
        route.fulfill(json={"editable": True, "radios": [current, {**measured, "name": "history"}]})

    def apply(route):
        writes.append(route.request.post_data_json)
        route.fulfill(json={"device": "live", "ppm": -3.2})

    page.route("**/api/gps", gps)
    page.route("**/api/gps/apply-ppm", apply)
    log_in(page)
    go(page, "track")
    show(page, "#gps-radios")
    buttons = page.locator("[data-gps-apply]")
    expect(buttons).to_have_count(1)
    expect(buttons).to_have_attribute("data-gps-apply", "live")
    buttons.click()
    expect(page.locator("#gps-msg")).to_contain_text("written to the stations file")
    expect(buttons).to_have_count(0)
    assert writes == [{"device": "live", "receipt": "first"}]


def test_a_station_that_moves(dashboard_page):  # noqa: F811
    page = dashboard_page
    state = {"on": False, "gpsd": "localhost:2947", "why": "", "editable": True, "reason": None}
    asked = []

    def moving(route):
        if route.request.method == "PUT":
            asked.append(route.request.post_data_json)
            if len(asked) == 1:
                route.fulfill(status=422, json={"detail": "folder <x> is read-only"})
                return
            state.update(on=True, lat=10.1234, lon=20.5, moving=True, sure_m=6, age_s=2,
                         fresh=True, source="gpsd")  # fmt: skip
        route.fulfill(json=state)

    page.route("**/api/moving", moving)
    log_in(page)
    go(page, "track")
    show(page, "#gps-radios")
    row = page.locator("#gps-moving")
    expect(row).to_contain_text("no track is kept")
    tick = page.locator("#gps-moves")
    tick.click()  # refused: the tick goes away again, and the reason is said
    expect(page.locator("#gps-msg")).to_have_text("folder <x> is read-only")
    expect(tick).not_to_be_checked()
    tick.click()
    expect(row).to_contain_text("Under way at 10.1234, 20.5000, by GPS, within 6 m.")
    expect(tick).to_be_checked()
    assert asked == [{"on": True}, {"on": True}]
    state.update(moving=False, fresh=False, age_s=600, why="no gpsd on localhost:2947")
    expect(row).to_contain_text("Standing at", timeout=15_000)
    expect(row).to_contain_text("last fix 10 min ago")
    expect(row).to_contain_text("no gpsd on localhost:2947")
