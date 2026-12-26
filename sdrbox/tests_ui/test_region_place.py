"""A new position: the page says whose frequencies the receivers stay on until the restart."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401

STAYS = "The receivers stay on the frequencies of <b>Bern</b> until sdrbox restarts."


def test_the_page_says_whose_frequencies_count(page):
    """The server's own words, and those after a move are text, never HTML."""
    moved = []

    def location(route):
        if route.request.method == "PUT":
            moved.append(route.request.post_data_json)
        got = route.fetch(method="GET", post_data=None).json()
        if moved:
            got["receiving"]["after_restart"] = STAYS
        route.fulfill(json=got)

    page.route("**/api/location", location)
    log_in(page)
    go(page, "ham")
    said = page.locator("#hw-country")
    expect(said).to_contain_text("Receiving on the frequencies of Switzerland (CH)", timeout=15000)
    page.locator("#hw-card").scroll_into_view_if_needed()
    page.click("#hw-move summary")
    page.fill("#hw-lat", "35.68")
    page.fill("#hw-lon", "139.69")
    page.click("#hw-save")
    expect(said).to_have_text(STAYS, timeout=10000)
    expect(said.locator("b")).to_have_count(0)
    expect(page.locator("#hw-restart")).to_be_visible()
    # The same from the map of the RF panel.
    go(page, "spectrum")
    show(page, "#rm-card")
    page.click("#rm-locate")
    page.fill("#rm-lat", "35.68")
    page.fill("#rm-lon", "139.69")
    page.locator("#rm-lon").dispatch_event("change")
    page.click("#rm-save")
    expect(page.locator("#rm-note")).to_contain_text(STAYS, timeout=30000)
    expect(page.locator("#rm-note b")).to_have_count(0)
    assert [p["lat"] for p in moved] == [35.68, 35.68]
    page.unroute_all(behavior="ignoreErrors")
