"""Ham directory links and opt-in satellite catalogue using offline fixtures."""

# ruff: noqa: F811
from urllib.parse import urlsplit

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def test_nearby_repeater_links_and_satellite_downlinks(page):
    log_in(page)
    lookups = []
    requested = []
    page.on("request", lambda r: requested.append(urlsplit(r.url)))

    def snapshot(route):
        route.fulfill(
            json={
                "now": 1800000000,
                "nearby": {
                    "sites": [
                        {
                            "name": "HB9ABC",
                            "mode": "FM",
                            "freq": 145625000,
                            "km": 2.3,
                            "bearing": 321,
                            "heard": ["APRS"],
                            "survey": {"floor_db": -78.1, "time": 1799996400},
                        },
                        {
                            "name": "TEST <A>",
                            "source": "hearham",
                            "mode": "DMR",
                            "freq": 439500000,
                            "km": 8.4,
                            "bearing": 110,
                            "heard": [],
                        },
                    ],
                    "total": 2,
                    "note": "",
                },
                "can_lookup_downlinks": True,
                "passes": [
                    {
                        "satellite": "ISS",
                        "norad": 25544,
                        "aos": "2026-12-22T12:30:00Z",
                        "max_elevation": 55,
                        "minutes": 7,
                    }
                ],
            }
        )

    def downlinks(route):
        lookups.append(route.request)
        route.fulfill(
            json={
                "norad": 25544,
                "fetched": 1799999500,
                "downlinks": [
                    {"freq": 145800000, "mode": "SSTV", "description": "Imaging <A>"},
                    {"freq": 435000000, "high": 435200000, "mode": "USB", "description": "Example"},
                ],
                "note": "Reception is unverified.",
            }
        )

    page.route("**/api/hamwx", snapshot)
    page.route("**/api/hamwx/downlinks/*", downlinks)
    go(page, "ham")
    page.click("#hw-local summary")
    sites = page.locator("#hw-sites")
    expect(sites).to_contain_text("HB9ABC")
    expect(sites).to_contain_text("TEST <A>")
    expect(sites).to_contain_text("HearHam")
    expect(sites).to_contain_text("CSV")
    expect(page.locator("#hw-local")).to_contain_text("approximate")
    expect(sites).to_contain_text("APRS")
    expect(sites).to_contain_text("-78.1 dBFS")
    expect(sites).to_contain_text("321°")
    page.fill("#hw-filter", "145.625")
    expect(sites).not_to_contain_text("TEST")
    assert not lookups
    page.get_by_role("button", name="Downlinks · ISS").click()
    result = page.locator("#hw-downlinks")
    expect(result).to_contain_text("Imaging <A>")
    expect(result).to_contain_text("145.8 MHz")
    expect(result).to_contain_text("435–435.2 MHz")
    expect(result).to_contain_text("CC BY-SA 4.0")
    assert len(lookups) == 1 and lookups[0].method == "POST"
    assert lookups[0].url.endswith("/api/hamwx/downlinks/25544")
    assert not lookups[0].post_data and lookups[0].headers["x-sdrbox"] == "1"
    page.set_viewport_size({"width": 375, "height": 740})
    assert page.locator("#hw-local").evaluate("e => e.scrollWidth <= e.clientWidth+1")
    sites.get_by_role("link", name="145.625 MHz").click()
    expect(page.locator("#rm-freq")).to_have_value("145.625M")
    expect(page.locator("#rm-card")).to_be_in_viewport()
    assert "/spectrum?rx_hz=145625000#p-rf-map" in page.url
    assert not any(
        url.hostname in {"db.satnogs.org", "hearham.com"} or url.path == "/api/rfmap/measure"
        for url in requested
    )


def test_ham_directory_shortcut_opens_import_and_ignores_invalid_frequency(page):
    log_in(page)
    go(page, "ham")
    page.click("#hw-local summary")
    page.click("#hw-directory")
    expect(page.locator("#rm-ham-import")).to_be_visible()
    expect(page.locator("#rm-ham")).to_be_in_viewport()
    page.goto(page.url.partition("/spectrum")[0] + "/spectrum?rx_hz=6000000001#p-rf-map")
    expect(page.locator("#rm-freq")).to_have_value("145M")
