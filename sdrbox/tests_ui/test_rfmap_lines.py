"""RF map: the page says what the noise of lines and plants rests on, and how sure it is."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import json
import re

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def demo(page):
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    page.select_option("#rm-band", "7.1M")
    page.check("#rm-demo")
    expect(page.locator("#rm-summary")).to_contain_text("7.1 MHz", timeout=30000)


def test_each_source_shows_its_range_and_origin(page):
    demo(page)
    table = page.locator("#rm-lines-table")
    expect(table).to_be_visible()
    expect(page.locator("#rm-lines-about")).to_contain_text("at 30 m")
    rail = table.locator("tr", has_text="Railways, trams")
    expect(rail).to_contain_text(re.compile(r"\d+ to \d+ dB"))
    expect(rail).to_contain_text("in short peaks")
    expect(rail).to_contain_text("measured")
    station = table.locator("tr", has_text="Substations")
    expect(station).to_contain_text("at most")
    expect(station).to_contain_text("limit only")
    # The map itself: the value of a cell comes with its upper end.
    page.locator("#rm-layer").select_option("lines_db")
    expect(page.locator("#rm-legend")).to_contain_text("Each cell shows its average")
    page.locator("#rm-layer").select_option("lines_high_db")
    expect(page.locator("#rm-legend")).to_contain_text("The loudest spot of each cell")
    page.evaluate("() => document.getElementById('rm-overlay').click()")
    box = page.locator("#rm-canvas")
    box.scroll_into_view_if_needed()
    size = box.bounding_box()["width"]
    texts = []
    for part in range(1, 40):
        box.hover(position={"x": size * part / 40, "y": size / 2})
        texts.append(page.locator("#rm-tip").inner_text())
    said = r"lines (none|[\d.]+ dB on average), up to [\d.]+ dB in this cell"
    assert any(re.search(said, t) for t in texts), texts


def test_a_quiet_place_beside_a_line_says_so(page):
    """And the page says that large plants without an outline need a new download."""

    def answer(route):
        body = json.loads(route.fetch().text())
        for place, high in zip(body["sites"], (65.6, 41.0), strict=False):
            place |= {"noise_db": 40.0, "lines_high_db": high}
        route.fulfill(json=body | {"note": "2 large substations <b>x</b>"})

    page.route(re.compile(r"/api/rfmap\?"), answer)
    demo(page)
    rows = page.locator("#rm-sites tr[data-site]")
    expect(rows.nth(0)).to_contain_text("40.0 dB up to 66 beside a line or plant")
    expect(rows.nth(1)).not_to_contain_text("beside")
    expect(page.locator("#rm-card")).to_contain_text("The middle of each cell is named")
    expect(page.locator("#rm-note")).to_contain_text("2 large substations <b>x</b>")


def test_source_text_is_text_and_an_empty_map_has_no_table(page):
    rows = [
        {
            "label": "<img src=x onerror=boom>",
            "basis": "guess",
            "note": "<b>none</b>",
            "at_m": 30,
            "count": 2,
            "db": -4.0,
            "low_db": -19.0,
            "high_db": 11.0,
        }
    ]

    def answer(route):
        body = json.loads(route.fetch().text())
        route.fulfill(json=body | {"line_sources": rows})

    page.route(re.compile(r"/api/rfmap\?"), answer)
    demo(page)
    row = page.locator("#rm-lines-table tr").nth(1)
    expect(row).to_contain_text("<img src=x onerror=boom>")
    expect(row).to_contain_text("rough guess: <b>none</b>")
    expect(row).to_contain_text("below thermal")
    expect(row).to_contain_text("0 to 11 dB")
    assert page.locator("#rm-lines-table img").count() == 0
    rows.clear()
    page.select_option("#rm-band", "14.2M")
    expect(page.locator("#rm-summary")).to_contain_text("14.2 MHz", timeout=30000)
    expect(page.locator("#rm-lines")).to_be_hidden()
