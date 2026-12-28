"""HF planning uses RF for the path and wire, translated Hz for the receiver."""

from test_dashboard import expect, go, log_in, server, show  # noqa: F401
from test_dashboard_polish import PHONE, browser_page, no_sideways_scroll


def test_hf_path_dials_and_offline_planning_on_a_phone(server):  # noqa: F811
    with browser_page(server, viewport=PHONE) as pg:
        log_in(pg)
        pg.route("**/api/hamwx", lambda route: route.fulfill(json={"now": 1800000000}))
        go(pg, "ham")
        pg.locator('#jump a[href="#p-hf-listening"]').click()
        show(pg, "#hf-plan")
        result, hint = pg.locator("#hf-result"), pg.locator("#hf-hint")
        mode, path = pg.locator("#hf-mode"), pg.locator("#hf-path")
        expect(result).to_have_text("Receiver dial 14.074 MHz")
        expect(hint).to_contain_text("15 s")
        mode.select_option("WSPR")
        expect(result).to_have_text("Receiver dial 14.0956 MHz")
        expect(hint).to_contain_text("even UTC minute")
        pg.locator("#hf-band").select_option("7038600")
        wire = pg.locator("#hf-wire")
        expect(wire).to_contain_text("20.23 m total")
        path.select_option("up")
        expect(result).to_have_text("Receiver dial 132.0386 MHz")
        expect(wire).to_contain_text("20.23 m total")
        path.select_option("high")
        expect(result).to_have_text("Receiver dial 117.9614 MHz · spectrum inverted")
        expect(hint).to_contain_text("LSB")
        expect(pg.locator("#hf-map a")).to_have_attribute(
            "href", "/spectrum?rx_hz=7038600#p-rf-map"
        )
        path.select_option("low")
        expect(result).to_contain_text("negative")
        expect(hint).to_be_empty()
        expect(pg.locator("#hf-map")).to_be_empty()
        pg.locator("#hf-lo").fill("5")
        expect(result).to_have_text("Receiver dial 2.0386 MHz")
        mode.select_option("FT8")
        expect(result).to_have_text("Receiver dial 2.074 MHz")
        pg.locator("#hf-rf").fill("30.000001")
        expect(result).to_contain_text("Enter 3 to 30")
        expect(wire).to_be_empty()
        pg.locator("#hf-plan button").click()
        expect(result).to_have_text("Receiver dial 14.074 MHz")
        expect(pg.locator("#hf-lo")).to_be_hidden()
        mode.select_option("Time signals")
        expect(hint).to_contain_text("AM")
        mode.select_option("Shortwave broadcast")
        expect(hint).to_contain_text("5 kHz")
        pg.locator("#hf-conditions summary").click()
        expect(pg.locator("#hf-windows")).to_contain_text("station position")
        no_sideways_scroll(pg)


def test_hf_model_uses_the_rf_frequency(server):  # noqa: F811
    with browser_page(server) as pg:
        log_in(pg)
        paths = [
            {"km": 500, "luf_mhz": 3, "muf_mhz": 7},
            {"km": 1500, "luf_mhz": 5, "muf_mhz": 19},
            {"km": 3000, "luf_mhz": 15, "muf_mhz": 22},
        ]
        snapshot = {
            "now": 1800000000,
            "has_location": True,
            "spacewx_at": 1800000000,
            "spacewx": {"sources": {}, "bands": {"muf": paths}},
        }
        pg.route("**/api/hamwx", lambda route: route.fulfill(json=snapshot))
        go(pg, "ham")
        show(pg, "#hf-plan")
        pg.locator("#hf-path").select_option("up")
        pg.locator("#hf-conditions summary").click()
        out = pg.locator("#hf-windows")
        expect(out).to_contain_text("RF 14.074 MHz")
        expect(out).to_contain_text("3–7 MHz · above window")
        expect(out).to_contain_text("5–19 MHz · in window")
        expect(out).to_contain_text("15–22 MHz · below window")
        pg.locator("#hf-rf").fill("5")
        expect(out).to_contain_text("3–7 MHz · in window")
        expect(out).to_contain_text("5–19 MHz · in window")
