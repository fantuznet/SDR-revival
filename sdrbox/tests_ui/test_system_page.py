"""The System page (static/system.js) in a real browser, against
`sdrbox serve --simulate demo` (the server and page fixtures of test_dashboard.py)."""

import json

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def test_system_page_panels_backup_and_report(page, server):  # noqa: F811
    log_in(page)
    expect(page.locator("#live")).to_have_text("live", timeout=15000)
    go(page, "system")
    tab = page.locator('#pages a[data-page="system"]')
    expect(tab).to_have_attribute(
        "title", "Storage, backups, diagnostics, bias tee, alerts, host limits"
    )
    # After Fleet, before Map in the top row.
    order = page.locator("#pages a").evaluate_all("els => els.map((e) => e.dataset.page)")
    assert order.index("system") == order.index("fleet") + 1 < order.index("map")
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


def test_hardware_download_without_doctor_or_edits(page):  # noqa: F811
    log_in(page)
    go(page, "system")
    with page.expect_download() as pending:
        page.get_by_role("link", name="Download hardware JSON").click()
    download = pending.value
    assert download.suggested_filename == "sdrbox-hardware.json"
    text = download.path().read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["simulated"] is True and data["gpsdo"] is None
    assert {"hackrf", "airspy"} <= {r["driver"] for r in data["radios"]}
    assert "HB9GUS" not in text and "a74068c82f531693" not in text


def test_private_snapshot_summary(page):  # noqa: F811
    name = "sdrbox-backup-dashboard-latest.tar.gz"
    status = {"kind": "backup", "ok": True, "result": {"name": name, "included": 3, "omitted": 1}}

    def intercept(route):
        if route.request.method == "POST":
            status.update(kind="verify", result={"name": name, "whole": False})
            route.fulfill(json=status)
        elif "/plan?" in route.request.url:
            route.fulfill(json={"name": name, "count": 5})
        else:
            data = route.fetch().json()
            data.update(
                private=True,
                simulate=False,
                job=status,
                archives=[{"name": name, "size": 24, "mtime": 500}],
            )
            route.fulfill(json=data)

    page.route("**/api/system/backups**", intercept)
    log_in(page)
    go(page, "system")
    expect(page.locator("#sy-bk-info")).to_contain_text("Private service")
    expect(page.locator("#sy-bk-job")).to_contain_text("3 groups included")
    page.click("#sy-bk-list button[data-plan]")
    expect(page.locator("#sy-bk-plan")).to_contain_text("5 files")
    expect(page.locator("#sy-bk-plan")).to_contain_text("on the host")
    expect(page.locator("#sy-bk-cli")).to_contain_text(name + " --dry-run")
    page.click("#sy-bk-list button[data-verify]")
    expect(page.locator("#sy-bk-job")).to_contain_text("Archive verification failed")


def test_host_panel_names_an_old_decoder(page):  # noqa: F811
    def intercept(route):
        data = route.fetch().json()
        data["updates"] = [
            {
                "program": "readsb",
                "installed": "3.16.9",
                "pinned": "v3.16.22",
                "command": "sudo sdrbox extras install adsb",
            }
        ]
        route.fulfill(json=data)

    page.route("**/api/system/host", intercept)
    log_in(page)
    go(page, "system")
    page.locator("#p-sys-host").scroll_into_view_if_needed()
    note = page.locator("#sy-ho .note.warn")
    expect(note).to_contain_text("readsb 3.16.9 is older than the v3.16.22")
    expect(note.locator("code")).to_have_text("sudo sdrbox extras install adsb")


def test_windows_is_not_told_to_use_sudo(page):  # noqa: F811
    def backups(route):
        data = route.fetch().json()
        data.update(archives=[], commands={}, unsupported=True, problem="backups need Linux")
        route.fulfill(json=data)

    def biastee(route):
        data = route.fetch().json()
        data["commands"] = ["sdrbox bias-tee status", "sdrbox bias-tee set RADIO on|off"]
        route.fulfill(json=data)

    page.route("**/api/system/backups", backups)
    page.route("**/api/system/biastee", biastee)
    log_in(page)
    go(page, "system")
    page.locator("#p-sys-backups").scroll_into_view_if_needed()
    expect(page.locator("#p-sys-backups")).to_contain_text("backups need Linux")
    expect(page.locator("#p-sys-backups")).not_to_contain_text("weekly timer")
    expect(page.locator("#sy-bk-cli")).to_be_empty()
    expect(page.locator("#sy-bk-now")).to_be_hidden()
    page.locator("#p-sys-bias").scroll_into_view_if_needed()
    expect(page.locator("#sy-bt-cli")).to_contain_text("sdrbox bias-tee set RADIO on|off")
    expect(page.locator("#sy-bt-cli")).not_to_contain_text("sudo")


def test_storage_shows_the_message_log_and_its_limit(page):  # noqa: F811
    log_in(page)
    go(page, "system")
    row = page.locator("#sy-st tr", has_text="Message log")
    expect(row).to_contain_text("default limit")
    expect(row).to_contain_text("messages of this box")
    expect(row.locator("[role=meter]")).to_have_attribute("aria-valuemax", "100")
    expect(page.locator("#sy-st .note.warn", has_text="Message log")).to_have_count(0)

    def intercept(route):
        data = route.fetch().json()
        data["messages"] = {
            "bytes": 3_100_000_000, "count": 1200, "first": 1.7e9, "limit": 4_000_000_000,
            "default": False, "days": 9, "retention_days": 30, "state": "filling",
            "advice": "It is full in about 3 days <b>soon</b>.",
        }  # fmt: skip
        route.fulfill(json=data)

    page.route("**/api/system/storage", intercept)
    page.reload()
    expect(row).to_contain_text("3.1 GB of 4.0 GB (78 %)")
    expect(row).to_contain_text("limit from the stations file")
    note = page.locator("#sy-st .note.warn", has_text="Message log")
    expect(note).to_have_text("Message log: It is full in about 3 days <b>soon</b>.")


def test_a_run_whose_decodes_were_deleted_says_so(page):  # noqa: F811
    runs = [
        {"id": i, "kind": "live", "station": "aprs", "source": "rtl", "started": 1.7e9 + i,
         "ended": 1.7e9 + 50, "state": "stopped", "meta": {}, "stats": {}, "messages": n,
         "deleted_to": gone}
        for i, n, gone in ((1, 0, 1.7e9 + 90), (2, 4, None), (3, 0, None))
    ]  # fmt: skip
    page.route("**/api/runs?*", lambda route: route.fulfill(json={"items": runs}))

    def one(route):
        number = int(route.request.url.split("/api/runs/")[1].split("?")[0])
        route.fulfill(json={**runs[number - 1], "items": []})

    page.route("**/api/runs/*?*", one)
    log_in(page)
    go(page, "lab")
    show(page, "#wb-runs")
    rows = page.locator("#wb-runs tr:has(input[data-run])")
    expect(rows.nth(0).locator("td").nth(7)).to_have_text("0 left")
    expect(rows.nth(1).locator("td").nth(7)).to_have_text("4")
    page.locator('#wb-runs a[data-show="1"]').click()
    out = page.locator("#wb-out")
    expect(out).to_contain_text("No decodes left.")
    expect(out).to_contain_text("are no longer in the message log")
    page.locator('#wb-runs a[data-show="3"]').click()
    expect(out).to_contain_text("This run decoded nothing.")
    expect(out).not_to_contain_text("no longer")
