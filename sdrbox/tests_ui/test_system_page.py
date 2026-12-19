"""The System page (static/system.js) in a real browser, against
`sdrbox serve --simulate demo` (the server and page fixtures of test_dashboard.py)."""

from test_dashboard import expect, go, log_in, page, server  # noqa: F401


def test_system_page_panels_backup_and_report(page, server):  # noqa: F811
    log_in(page)
    expect(page.locator("#live")).to_have_text("live", timeout=15000)
    go(page, "system")
    tab = page.locator('#pages a[data-page="system"]')
    expect(tab).to_have_attribute(
        "title", "Storage, backups, diagnostics, bias tee, alerts, host limits"
    )
    # Between Lab and Map in the top row.
    order = page.locator("#pages a").evaluate_all("els => els.map((e) => e.dataset.page)")
    assert order.index("system") == order.index("lab") + 1 < order.index("map")
    for box in ("storage", "backups", "report", "bias", "alerts", "host"):
        panel = page.locator(f"#p-sys-{box}")
        panel.scroll_into_view_if_needed()
        expect(panel.locator("h2 button.fold")).to_have_text("Hide")
        expect(panel.locator("code").first).to_be_visible()  # the command-line line
    expect(page.locator("#sy-st")).to_contain_text(str(server["data"]))
    expect(page.locator("#sy-bt")).to_contain_text("Simulated radio: nothing is switched.")
    expect(page.locator("#sy-al")).to_contain_text("No alerts: section")
    expect(page.locator("#sy-ho")).to_contain_text("On by default")
    expect(page.locator("#sy-bk-list")).to_contain_text("No backups in this folder yet")

    # Back up now: into the server's --backup-dir (a simulation never uses the box's folder).
    page.click("#sy-bk-now")
    expect(page.locator("#sy-bk-job")).to_contain_text("Wrote sdrbox-backup-", timeout=30000)
    archives = list(server["backups"].glob("sdrbox-backup-*.tar.gz"))
    assert len(archives) == 1
    expect(page.locator("#sy-bk-list code")).to_have_text(archives[0].name)
    page.locator("#sy-bk-list button[data-verify]").click()
    expect(page.locator("#sy-bk-job")).to_contain_text("is whole", timeout=30000)
    page.locator("#sy-bk-list button[data-plan]").click()
    expect(page.locator("#sy-bk-plan")).to_contain_text(str(server["stations"]), timeout=20000)
    expect(page.locator("#sy-bk-cli")).to_contain_text(f"sudo sdrbox restore {archives[0]}")

    # The diagnostics report: generated in the background, shown with Copy and Download.
    page.click("#sy-dr-go")
    expect(page.locator("#sy-dr-text")).to_contain_text("# sdrbox doctor report", timeout=90000)
    expect(page.locator("#sy-dr-text")).to_contain_text("Simulated radios")
    expect(page.locator("#sy-dr-copy")).to_be_visible()
    with page.expect_download() as dl:
        page.click("#sy-dr-save")
    assert dl.value.suggested_filename.startswith("sdrbox-doctor-")
