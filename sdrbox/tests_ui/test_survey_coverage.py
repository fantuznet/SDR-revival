"""Interactive coverage review and download with simulated traffic."""

import csv
import json

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def test_coverage_by_receiver_and_sector_downloads(page):  # noqa: F811
    log_in(page)
    go(page, "spectrum")
    show(page, "#sv-card")
    rows = page.locator("#sv-radios tr[data-dev]")
    expect(rows).to_have_count(6, timeout=15000)
    # Open the local tile check without opting in to a download.
    page.click("#sv-tiles")
    expect(page.locator("#rm-terrain-area")).to_be_visible()
    expect(page.locator("#rm-terrain-area")).to_have_value("50k")
    page.click('#jump a[href="#p-antenna-survey"]')
    for row in rows.all():
        selected = row.get_attribute("data-dev") in ("airspy", "hackrf")
        row.locator(".sv-use").set_checked(selected)
        if selected:
            row.locator(".sv-job").select_option("adsb")
    label = '=1+2, "roof"'
    page.locator('#sv-radios tr[data-dev="airspy"] .sv-label').fill(label)
    page.uncheck("#sv-noise")
    page.fill("#sv-name", "Coverage survey")
    page.click("#sv-start")
    expect(page.locator("#sv-legend")).to_contain_text("airspy", timeout=15000)
    expect(page.locator("#sv-csv")).to_be_hidden()
    page.click("#sv-finish")
    expect(page.locator("#sv-title")).to_have_text("Coverage survey", timeout=15000)
    expect(page.locator("#sv-list")).to_contain_text("km²", timeout=15000)
    expect(page.locator("#sv-terrain-status")).to_have_text("Simulated")
    expect(page.locator("#sv-legend")).to_contain_text("hackrf")

    page.set_viewport_size({"width": 1520, "height": 940})
    canvas = page.locator("#sv-canvas")
    initial = canvas.bounding_box()["width"]
    page.check("#sv-expand")
    assert canvas.bounding_box()["width"] > initial
    page.select_option("#sv-receiver", "airspy")
    expect(page.locator("#sv-legend")).not_to_contain_text("hackrf")
    canvas.hover()
    expect(page.locator("#sv-tip")).to_contain_text("airspy")
    expect(page.locator("#sv-tip")).not_to_contain_text("hackrf")
    with page.expect_download() as csv_download:
        page.click("#sv-csv")
    with csv_download.value.path().open(encoding="utf-8", newline="") as fp:
        table = list(csv.DictReader(fp))
    assert len(table) == 36 and {row["receiver"] for row in table} == {"airspy"}
    assert table[0]["antenna"] == "'" + label
    assert "lat" not in table[0] and "ident" not in table[0]
    assert table[0]["demo"] == "true"
    with page.expect_download() as json_download:
        page.click("#sv-json")
    run = json.loads(json_download.value.path().read_text(encoding="utf-8"))
    assert run["id"] == table[0]["survey"] and len(run["result"]["receivers"]) == 2

    # A past result stays selectable after leaving the Spectrum page.
    go(page, "track")
    go(page, "spectrum")
    show(page, "#sv-card")
    page.locator("#sv-list button[data-show]").first.click()
    expect(page.locator("#sv-title")).to_have_text("Coverage survey")
    page.set_viewport_size({"width": 375, "height": 747})
    assert canvas.bounding_box()["width"] <= 375
    assert page.locator("#sv-view").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
