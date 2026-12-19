"""The simulated sweep never opens a radio or adds to the comparison log."""

from test_dashboard import (
    expect,
    go,
    log_in,
    page,  # noqa: F401
    server,  # noqa: F401
    show,
)


def test_sweep_preview_and_report_on_phone(page):  # noqa: F811
    log_in(page)
    go(page, "spectrum")
    page.set_viewport_size({"width": 390, "height": 840})
    show(page, "#p-calibration")
    page.select_option("#cal-radio", "airspy")
    page.select_option("#cal-method", "noise")
    expect(page.locator("#cal-gains")).to_have_value("0,5,10,15,20")
    page.fill("#cal-bands", "144M:146M")
    page.fill("#cal-gains", "0,20")
    page.select_option("#cal-rate", "3000000")
    page.fill("#cal-antenna", "roof")
    start = page.get_by_role("button", name="Start noise sweep")
    page.select_option("#cal-bias", "on")
    expect(start).to_be_disabled()
    page.check("#cal-confirm")
    start.click()
    expect(page.locator("#cal-status")).to_contain_text("Simulation only")
    expect(page.locator("#cal-status")).to_contain_text("3 MS/s")
    expect(page.locator("#cal-noise")).to_contain_text("dBFS/Hz")
    expect(page.locator("#cal-noise tbody tr")).to_have_count(2)
    expect(page.locator("#cal-save")).to_be_hidden()
    expect(start).to_be_disabled()
    assert page.locator("#cal-controls").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    page.click("#cal-rank")
    expect(page.locator("#cal-antennas")).not_to_contain_text("roof")
    with page.expect_download() as download:
        page.click("#cal-report")
    assert download.value.suggested_filename == "calibration.md"
    assert "### Antennas" in download.value.path().read_text(encoding="utf-8")
    page.select_option("#cal-radio", "nesdr")
    expect(page.locator("#cal-antenna")).to_have_value("")
    expect(page.locator("#cal-noise")).to_be_hidden()
