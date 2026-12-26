"""Ham directory links and opt-in satellite catalogue using offline fixtures."""

# ruff: noqa: F811
import json
from pathlib import Path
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


def test_shift_tone_scan_list_and_beacons(page, server, monkeypatch):
    # The server under test runs without sdrdsp on its own path.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from sdrdsp import beacons

    folder = server["stations"].parent / "rfmap"
    folder.mkdir(exist_ok=True)
    site = dict(name="TEST-A", lat=47.4, lon=8.5, mode="FM/DMR", freq=145625000)
    details = dict(input=145025000, tone="D023I", tone_out="88.5", cc=1)
    beacon = dict(site, name="TEST/B", mode="CW", freq=10368900000, kind="beacon", lat=48.4)
    (folder / "oevsv.json").write_text(json.dumps([{**site, **details}, beacon]))
    (folder / "repeaters.json").write_text(json.dumps([dict(site, name="TEST-C", mode="FM")]))
    start = 1798286400  # 2026-12-26 12:00:00 UTC, when a round of the HF beacons starts

    def snapshot(route):
        # The real reply, at a fixed moment.
        hf = beacons.view((47.37, 8.54), start + 6)
        route.fulfill(json={**route.fetch().json(), "now": start + 6, "beacons": hf})

    page.route("**/api/hamwx", snapshot)
    log_in(page)
    go(page, "ham")
    page.click("#hw-local summary")
    sites = page.locator("#hw-sites")
    expect(sites).to_contain_text("TEST-A", timeout=90000)
    row = sites.locator("tr", has_text="TEST-A")
    expect(row).to_contain_text("ÖVSV")
    expect(row).to_contain_text("−0.6 MHz")
    expect(row).to_contain_text("DCS 023 inverted · CC1")
    expect(row).to_contain_text("sends 88.5 Hz")
    expect(row.locator("[title='Input 145.025 MHz']")).to_be_visible()
    expect(sites.locator("tr", has_text="TEST-C").locator("td").nth(2)).to_have_text("—")
    page.fill("#hw-filter", "d023")
    expect(sites).not_to_contain_text("TEST-C")
    with page.expect_download() as download:
        page.click("#hw-csv")
    assert download.value.suggested_filename == "repeaters-chirp.csv"
    text = Path(download.value.path()).read_text()
    assert text.startswith("Location,Name,") and "TEST-A,145.625000,-,0.600000,Cross," in text

    page.click("#hw-beacons > summary")
    hf = page.locator("#hw-hf")
    expect(hf.locator("tr", has_text="14.100 MHz")).to_contain_text("4U1UN")
    expect(hf.locator("tr", has_text="28.200 MHz")).to_contain_text("CS3B")
    expect(hf).to_contain_text("reported off the air")
    # The next one starts by itself, without asking the box again.
    expect(hf.locator("tr", has_text="14.100 MHz")).to_contain_text("VE8AT", timeout=8000)
    expect(page.locator("#hw-vhf")).to_contain_text("TEST/B")
    expect(page.locator("#hw-vhf")).to_contain_text("10368.9 MHz")
    assert not page.locator("#hw-vhf a").count()  # above the map's range
    page.click("#hw-beacons details summary")
    expect(page.locator("#hw-hf-all tr")).to_have_count(19)
    page.set_viewport_size({"width": 375, "height": 740})
    for part in ("#hw-local", "#hw-beacons"):
        assert page.locator(part).evaluate("e => e.scrollWidth <= e.clientWidth+1"), part
