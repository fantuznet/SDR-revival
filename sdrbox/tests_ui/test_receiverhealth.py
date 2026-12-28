"""Guided setup uses the requested snapshot and makes no hardware requests."""

from test_dashboard import expect, log_in, server, show  # noqa: F401
from test_dashboard_polish import PHONE, browser_page, no_sideways_scroll


def test_setup_follows_each_receiver_without_edits(server):  # noqa: F811
    with browser_page(server, viewport=PHONE) as pg:
        log_in(pg)
        show(pg, "#rh-refresh")
        writes = []
        pg.on("request", lambda req: writes.append(req.url) if req.method != "GET" else None)
        read = pg.locator("#rh-refresh")
        read.click()
        airspy = pg.locator("#rh-results .card", has_text="airspy")
        guide = airspy.locator("details")
        clock = guide.get_by_label("Is an external clock connected?")
        path = guide.get_by_label("Which converter is in the antenna path?")
        expect(clock).to_be_hidden()
        guide.locator("summary").click()
        # A configured expectation is not an observation about the cable.
        expect(airspy).to_contain_text("Clock setting external")
        expect(clock).to_have_value("")
        expect(path).to_have_value("")
        clock.select_option("internal")
        expect(guide).to_contain_text("differs from the clock setting")
        expect(guide.get_by_role("link", name="Calibration")).to_have_attribute(
            "href", "/spectrum#p-calibration"
        )
        clock.select_option("shared")
        expect(guide).not_to_contain_text("differs from the clock setting")
        expect(guide).to_contain_text("cannot confirm lock")
        expect(guide).to_contain_text("cannot align sample starts or phase")
        path.select_option("up")
        expect(guide).to_contain_text("7.1 MHz to 127.1 MHz")
        expect(guide.get_by_role("link", name="Plan the dial frequency")).to_have_attribute(
            "href", "/ham#p-hf-listening"
        )
        no_sideways_scroll(pg)

        other = pg.locator("#rh-results .card", has_text="rtl-v3").locator("details")
        other.locator("summary").click()
        other_path = other.get_by_label("Which converter is in the antenna path?")
        expect(other_path).to_have_value("")
        other_path.select_option("direct")
        expect(other).to_contain_text("offset at zero")
        read.click()
        expect(clock).to_be_visible()
        expect(clock).to_have_value("shared")
        expect(path).to_have_value("up")
        guide.get_by_role("button", name="Clear answers").click()
        expect(clock).to_have_value("")
        expect(path).to_have_value("")
        expect(guide).not_to_contain_text("127.1 MHz")
        expect(other_path).to_have_value("direct")
        assert not writes
        other.get_by_role("link", name="Plan the dial frequency").click()
        expect(pg.locator("#hf-plan")).to_be_visible()


def test_lnb_advice_checks_bias_request_and_forgets_absent_radio(server):  # noqa: F811
    with browser_page(server) as pg:
        radio = {"name": "dish", "driver": "rtlsdr", "bias_tee_default": True}
        snapshot = {"generated_utc": "test", "simulated": True, "radios": [radio]}
        pg.route("**/api/system/receivers", lambda route: route.fulfill(json=snapshot))
        log_in(pg)
        show(pg, "#rh-refresh")
        read = pg.locator("#rh-refresh")
        read.click()
        guide = pg.locator("#rh-results details")
        guide.locator("summary").click()
        path = guide.get_by_label("Which converter is in the antenna path?")
        path.select_option("down")
        expect(guide).to_contain_text("defaults to bias power on")
        expect(guide).to_contain_text("DC block toward the receiver")
        expect(guide).to_contain_text("739.75 MHz")
        expect(guide.locator("code")).to_have_text(
            "sdrdsp converter --rf 10489.75M --preset ku-9750"
        )
        radio["bias_tee_default"] = False
        radio["active_job"] = {"station": "dish", "bias_tee_requested": True, "restarts": 0}
        read.click()
        expect(guide).to_contain_text("active station requests bias power")
        radio["active_job"]["bias_tee_requested"] = False
        read.click()
        expect(guide).to_contain_text("DC block toward the receiver")
        expect(guide).not_to_contain_text("requests bias power")

        snapshot["radios"] = []
        read.click()
        expect(pg.locator("#rh-results")).to_contain_text("No receivers configured")
        snapshot["radios"] = [radio]
        read.click()
        guide.locator("summary").click()
        expect(path).to_have_value("")
