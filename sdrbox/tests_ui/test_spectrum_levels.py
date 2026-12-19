"""Measurement units and per-row averaging in the simulated live view."""

from test_dashboard import expect, go, log_in, page, server  # noqa: F401


def test_fft_averaging_warns_before_start_and_keeps_tones_separate(page):  # noqa: F811
    log_in(page)
    go(page, "spectrum")
    expect(page.locator("#sp-source option[value='device:rtl-3']")).to_be_attached(timeout=15000)
    page.select_option("#sp-source", "device:rtl-3")
    expect(page.locator("#sp-average")).to_have_value("4")
    page.select_option("#sp-rate", "1024000")
    page.select_option("#sp-bins", "4096")
    page.select_option("#sp-average", "32")
    warning = page.locator("#sp-timing")
    expect(warning).to_be_visible()
    expect(warning).to_contain_text("0.128 s")
    expect(warning).to_contain_text("7.81 rows/s")
    page.select_option("#sp-average", "25")
    expect(warning).to_be_hidden()
    page.click("#sp-go")
    expect(page.locator("#sp-info")).to_contain_text("25 FFTs/row", timeout=15000)
    expect(page.locator("#sp-meas")).to_contain_text("dBFS/Hz · row peak")
    page.select_option("#sp-mode", "4")
    page.click("#sp-pk")
    expect(page.locator("#sp-meas")).to_contain_text("dBFS · channel")
    page.click("#sp-stop")
