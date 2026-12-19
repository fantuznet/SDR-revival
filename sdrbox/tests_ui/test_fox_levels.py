"""Fox hunt measurements with a simulated radio and synthetic locations."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import re

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def test_measured_cells_exclude_unplaced_or_incompatible_readings(page):
    log_in(page)
    base = {
        "hunt": "omni",
        "radio": "sim<test>",
        "freq": 145500000,
        "bandwidth_hz": 12500,
        "lat": 47,
        "lon": 8,
        "level": -55,
    }
    readings = [
        {**base, "level": -20, "bearing": 0},
        {**base, "freq": 144800000},
        {**base, "radio": "other"},
        {**base, "bandwidth_hz": 25000},
        {**base, "bandwidth_hz": None},
        {**base, "level": None},
        {**base, "level": -10, "lat": None, "lon": None},
        base,
        {**base, "level": -65},
        {**base, "level": -85, "lon": 8.001},
    ]
    page.evaluate(
        """async rows => {
          for (const json of rows) {
            const r = await sdrbox.api("/api/fox/reading", {method:"POST", json});
            if (!r.ok) throw Error(await r.text());
          }
        }""",
        readings,
    )
    go(page, "track")
    show(page, "#fx-mark")
    expect(page.locator("#fx-plot line")).to_have_count(1)
    page.locator("#fx-heat").check()
    scale = page.locator("#fx-scale")
    expect(scale).to_contain_text("145.5 MHz · sim<test> · 12.5 kHz")
    expect(scale).to_contain_text("3 readings")
    expect(page.locator("#fx-plot line")).to_have_count(0)
    cells = page.locator("#fx-plot rect")
    expect(cells).to_have_count(2)
    expect(cells.first.locator("title")).to_contain_text("#8 · -55 dB")
    expect(cells.last.locator("title")).to_contain_text("#10 · -85 dB")
    assert cells.first.get_attribute("fill") != cells.last.get_attribute("fill")
    page.locator("#fx-heat").uncheck()
    expect(page.locator("#fx-plot line")).to_have_count(1)


def test_walking_meter_uses_active_settings_only(page):
    log_in(page)
    go(page, "track")
    show(page, "#fx-go")
    expect(page.locator("#fx-radio option[value='rtl-3']")).to_be_attached(timeout=15000)
    page.fill("#fx-hunt", "walk")
    page.select_option("#fx-radio", "rtl-3")
    page.click("#fx-go")
    expect(page.locator("#fx-level")).to_contain_text(re.compile(r"-?\d+\.\d dB"), timeout=15000)
    page.fill("#fx-lat", "47")
    page.fill("#fx-lon", "8")
    page.click("#fx-mark")
    expect(page.locator("#fx-heat")).to_be_checked()
    expect(page.locator("#fx-plot")).to_be_visible()
    expect(page.locator("#fx-plot rect")).to_have_count(1)
    expect(page.locator("#fx-scale")).to_contain_text("rtl-3 · 12.5 kHz")
    page.select_option("#fx-bw", "25000")
    expect(page.locator("#fx-stop")).to_be_disabled()
    page.click("#fx-mark")
    expect(page.locator("#fx-readings tr")).to_have_count(3)
    expect(page.locator("#fx-readings tr").last.locator("td").nth(2)).to_be_empty()
