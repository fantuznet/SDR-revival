"""The FM stations panel and the GPS interference panel, on a narrow screen."""

import re
import time

from sdrbox.store import Store
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401

NARROW = {"width": 390, "height": 840}


def _fits(page, card):  # noqa: F811
    assert page.locator(card).evaluate("e => e.scrollWidth <= e.clientWidth + 1")


def test_fm_stations_on_a_simulated_radio(page, server):  # noqa: F811
    page.set_viewport_size(NARROW)
    log_in(page)
    go(page, "spectrum")
    show(page, "#fm-card")
    expect(page.locator("#fm-centre")).to_have_value("98M")
    expect(page.locator("#fm-empty")).to_contain_text("Nothing scanned")
    page.select_option("#fm-radio", "hackrf")
    page.fill("#fm-centre", "145M")
    page.click("#fm-start")
    expect(page.locator("#fm-error")).to_contain_text("87.5 to 108 MHz")
    page.fill("#fm-centre", "98M")
    page.click("#fm-start")
    live = page.locator("#fm-live")
    expect(live).to_contain_text("invent-fm-stations@hackrf · 98 MHz", timeout=15000)
    expect(page.locator("#fm-error")).to_be_hidden()

    # What the experiment stores for one block of a real radio.
    near = {
        "frequency_hz": 97_700_000, "level_db": 30.0, "stereo": True, "pi": "4001",
        "name": "SWISS A", "type": "Pop music", "blocks_good": 1.0, "countries": ["CH"],
        "transmitter": "Hill", "km": 12, "bearing_deg": 90, "at_least": False, "distant": False,
        "credit": "Transmitters: somebody, CC BY",
    }  # fmt: skip
    far = {**near, "frequency_hz": 98_300_000, "pi": "E201", "name": "<b>RNE</b>",
           "countries": ["ES"], "transmitter": None, "km": 650, "bearing_deg": None,
           "at_least": True, "distant": True}  # fmt: skip
    event = {"event": "invent", "name": "fm-stations", "freq": 98e6, "rate": 2.4e6}
    store = Store(server["data"].parent / "messages.db")
    store.add(
        "invent-fm-stations@hackrf", {**event, "result": {"stations": [near, far]}}, time.time()
    )
    store.close()
    page.select_option("#fm-hours", "1")
    rows = page.locator("#fm-list tr")
    expect(rows).to_have_count(3)
    expect(rows.nth(1)).to_contain_text("<b>RNE</b> distant")  # a name off the air is text
    expect(rows.nth(1)).to_contain_text("at least 650 km")
    expect(rows.nth(2)).to_contain_text("12 km E")
    expect(page.locator("#fm-credits")).to_have_text("Transmitters: somebody, CC BY")
    expect(page.locator("#fm-count")).to_contain_text("2, 1 distant")
    expect(live).to_contain_text("hears 96.80-99.20 MHz")
    expect(live).not_to_contain_text("lost")
    store = Store(server["data"].parent / "messages.db")
    gaps = {"overflows": 3, "lost_s": 0.82, "blocks_left_out": 1}
    store.add(
        "invent-fm-stations@hackrf", {**event, **gaps, "result": {"stations": [near]}}, time.time()
    )
    store.close()
    page.select_option("#fm-hours", "24")
    expect(live).to_contain_text(
        "1 block left out: the analysis is slower than the radio. "
        "The radio lost samples 3 times, about 0.8 s of signal is missing."
    )
    _fits(page, "#fm-card")
    page.click("#fm-stop")
    expect(live).not_to_contain_text(re.compile("running|starting"), timeout=15000)


def test_gps_interference_from_stored_aircraft(page, server):  # noqa: F811
    now = time.time()
    store = Store(server["data"].parent / "messages.db")
    for m in range(40):
        jammed = m >= 20
        store.add_many(
            [
                ("adsb", {"hex": f"4b{n:04x}", "flight": f"TST{n}", "type": "adsb_icao",
                          "version": 2, "alt_baro": 30000 + 100 * n, "nac_p": 0 if jammed else 9,
                          "nic": 0 if jammed else 8, "lat": 46.6, "lon": 6.0 + 0.1 * m},
                 now - 60 * (41 - m), "readsb")
                for n in range(8)
            ]
        )  # fmt: skip
    store.close()
    page.set_viewport_size(NARROW)
    log_in(page)
    go(page, "track")
    show(page, "#gw-card")
    expect(page.locator("#gw-verdict")).to_contain_text("GPS interference is likely", timeout=30000)
    areas = page.locator("#gw-areas")
    expect(areas).to_contain_text("interference likely")
    expect(areas).to_contain_text("30000 ft")
    expect(page.locator("#gw-card")).not_to_contain_text("TST")
    page.click("#gw-more summary")
    expect(page.locator("#gw-times tr").nth(1)).to_be_visible()
    _fits(page, "#gw-card")
