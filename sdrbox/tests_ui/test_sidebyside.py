"""The Side by side panel with two simulated radios."""

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def test_two_simulated_radios(page, server):  # noqa: F811
    """Start, a result in words, Stop, and both radios go back when the panel is hidden."""
    log_in(page)
    go(page, "spectrum")
    show(page, "#sb-card")
    go_button = page.locator("#sb-go")
    expect(go_button).to_be_enabled()
    assert page.input_value("#sb-a") != page.input_value("#sb-b")
    page.select_option("#sb-b", page.input_value("#sb-a"))
    expect(page.locator("#sb-info")).to_contain_text("two different radios")
    expect(go_button).to_be_disabled()
    page.select_option("#sb-a", "nesdr")
    page.select_option("#sb-b", "rtl-3")
    page.select_option("#sb-time", "5")
    page.fill("#sb-freq", "433.92")
    page.press("#sb-freq", "Enter")
    expect(page.locator("#sb-verdict")).to_contain_text("dB", timeout=30000)
    expect(page.locator("#sb-table")).to_contain_text("433.")
    feeds = "async () => (await (await sdrbox.api('/api/spectrum')).json()).feeds.map((f) => [f.source, f.viewers])"
    assert sorted(page.evaluate(feeds)) == [["device:nesdr", 1], ["device:rtl-3", 1]]
    page.click("#sb-keep")
    expect(page.locator("#sb-kept")).to_contain_text("change the two cables over")
    page.click("#sb-stop")
    expect(page.locator("#sb-info")).to_contain_text("Stopped")
    page.click("#sb-go")
    expect(page.locator("#sb-kept")).to_contain_text("With the cables changed over", timeout=30000)
    page.locator("#p-side-by-side button.fold").click()
    page.wait_for_function(f"async () => (await ({feeds})()).every(([, viewers]) => !viewers)")
    page.locator("#p-side-by-side button.fold").click()
    expect(page.locator("#sb-info")).to_contain_text("panel was hidden")


def test_one_side_that_ends_lets_the_other_go(page):  # noqa: F811
    """A retune elsewhere ends the view of one radio here: say which, and free both."""
    log_in(page)
    go(page, "spectrum")
    show(page, "#sb-card")
    expect(page.locator("#sb-go")).to_be_enabled()
    page.select_option("#sb-a", "nesdr")
    page.select_option("#sb-b", "rtl-3")
    page.click("#sb-go")
    expect(page.locator("#sb-verdict")).to_contain_text("dB", timeout=30000)
    page.evaluate(
        "() => sdrbox.api('/api/spectrum/stream?source=device:rtl-3&freq=100M&rate=2.4M&once=1')"
    )
    expect(page.locator("#sb-info")).to_contain_text("rtl-3 stopped: retuned. nesdr was let go")
    expect(page.locator("#sb-stop")).to_be_disabled()


def test_with_one_free_radio_it_says_what_is_missing(page):  # noqa: F811
    page.route(
        "**/api/spectrum/sources",
        lambda route: route.fulfill(
            json={
                "simulated": False,
                "bins": [1024, 2048],
                "bands": [],
                "captures": [],
                "devices": [
                    {
                        "name": "airspy",
                        "driver": "airspy",
                        "ok": True,
                        "freq": 145e6,
                        "rate": 2.5e6,
                        "rates": [2.5e6],
                        "min_freq": 24e6,
                        "max_freq": 18e8,
                        "stations": [],
                    },
                    {
                        "name": "stick",
                        "driver": "rtlsdr",
                        "ok": False,
                        "stations": [],
                        "why": "in use by station adsb; stop it, or use OpenWebRX+",
                    },
                ],
            }
        ),
    )
    log_in(page)
    go(page, "spectrum")
    show(page, "#sb-card")
    note = page.locator("#sb-info")
    expect(note).to_contain_text("only airspy is free")
    expect(note).to_contain_text("stick: in use by station adsb")
    expect(page.locator("#sb-go")).to_be_disabled()
