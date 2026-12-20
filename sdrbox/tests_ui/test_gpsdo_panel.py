"""GPSDO display and write safeguards using simulated dashboard responses."""

import pytest
from test_dashboard import go, log_in, server, show  # noqa: F401
from test_dashboard import page as dashboard_page  # noqa: F401

expect = pytest.importorskip("playwright.sync_api").expect


def clock(serial="clock1", outputs=2):
    ports = [
        {"n": n, "enabled": True, "hz": 10_000_000, "text": "10 MHz"} for n in range(1, outputs + 1)
    ]
    return {
        "model": "Mini" if outputs == 1 else "LBE-1418",
        "serial": serial,
        "outputs": outputs,
        "supported": True,
        "status": {"sat_lock": True, "pll_lock": True, "loss_count": 3},
        "settings": {"outputs": ports, "drive_ma": 8, "drive_dbm": 7.7 if outputs == 2 else None},
    }


def panel(page, response):
    page.route("**/api/clock", lambda route: route.fulfill(json=response))
    log_in(page)
    go(page, "spectrum")
    show(page, "#clk-gnss")
    box = page.locator("#clk-gnss")
    expect(box).to_contain_text("Output limits")
    return box


def test_drive_acknowledgement_and_partial_write(dashboard_page):  # noqa: F811
    page = dashboard_page
    unit = clock()
    response = {
        "devices": [],
        "editing": True,
        "limits": {"bodnar": "Output limits"},
        "bodnar": [clock("other", 1), unit],
        "gpsdo_serial": "CLOCK1",
        "gpsdo_feeds": {"1": ["airspy"], "2": ["hackrf"]},
    }
    requests = []

    def change(route):
        data = route.request.post_data_json
        requests.append(data)
        new = {**unit["settings"], "drive_ma": data["drive_ma"], "drive_dbm": 11.4}
        if data["dry_run"]:
            route.fulfill(json={**response, "result": {"new": new, "sent": []}})
        elif len(requests) == 2:
            unit.update(settings=None, error="Settings unavailable")
            route.fulfill(status=422, json={"detail": "Partial write <check> on clock1"})
        else:
            pytest.fail("No retries after a partial write")

    page.route("**/api/gpsdo/settings", change)
    box = panel(page, response)
    expect(box).to_contain_text("Drive 8 mA, about 7.7 dBm")
    expect(box.get_by_text("Drive 8 mA", exact=True)).to_have_count(1)
    expect(box.get_by_text("Output 1: 10 MHz on → airspy", exact=True)).to_have_count(1)
    drive = box.get_by_label("Drive strength")
    check = box.get_by_role("button", name="Check plan")
    write = box.get_by_role("button", name="Write to GPS clock")
    drive.select_option("16")
    confirm = box.get_by_role("checkbox", name="I checked")
    expect(confirm).to_be_visible()
    expect(confirm).to_have_accessible_name(
        "I checked the new drive level for output 1 → airspy and output 2 → hackrf."
    )
    expect(check).to_be_disabled()
    expect(write).to_be_disabled()
    confirm.check()
    drive.select_option("24")
    expect(confirm).not_to_be_checked()
    drive.select_option("16")
    confirm.check()
    check.click()
    expect(page.locator("#clk-gpsdo-status")).to_contain_text("Would set")
    write.click()
    expect(page.locator("#clk-gpsdo-status")).to_contain_text("Partial write <check>")
    expect(page.locator("#clk-gpsdo-status check")).to_have_count(0)
    expect(box).to_contain_text("Settings unavailable")
    expect(box.get_by_text("GPS locked", exact=True)).to_have_count(2)
    expect(write).to_have_count(0)
    assert requests == [
        {"serial": "clock1", "drive_ma": 16, "dry_run": dry, "confirm_drive": True}
        for dry in (True, False)
    ]


def test_frequency_edit_does_not_resend_cached_drive(dashboard_page):  # noqa: F811
    page = dashboard_page
    unit = clock(outputs=1)
    response = {
        "devices": [],
        "editing": True,
        "limits": {"bodnar": "Output limits"},
        "bodnar": [unit],
    }
    sent = []

    def change(route):
        sent.append(route.request.post_data_json)
        new = unit["settings"]
        new["outputs"][0].update(hz=25_000_000, text="25 MHz")
        route.fulfill(json={**response, "result": {"new": new, "sent": ["PLL dividers"]}})

    page.route("**/api/gpsdo/settings", change)
    box = panel(page, response)
    expect(box).not_to_contain_text("dBm")
    box.get_by_label("Output 1").fill("25M")
    box.get_by_role("button", name="Write to GPS clock").click()
    expect(page.locator("#clk-gpsdo-status")).to_contain_text("Written and read back")
    expect(box.get_by_label("Output 1")).to_have_value("25 MHz")
    assert sent == [{"serial": "clock1", "dry_run": False, "f1": "25M"}]


@pytest.mark.parametrize(
    ("serial", "reason"),
    [("", "Several GPS clocks"), ("absent", "Configured GPS clock unavailable")],
)
def test_unresolved_feeds_are_read_only(dashboard_page, serial, reason):  # noqa: F811
    box = panel(
        dashboard_page,
        {
            "devices": [],
            "editing": True,
            "limits": {"bodnar": "Output limits"},
            "bodnar": [clock(), clock("clock2", 1)],
            "gpsdo_serial": serial,
            "gpsdo_feeds": {"1": ["airspy"]},
        },
    )
    expect(box).to_contain_text(reason)
    expect(box).not_to_contain_text("→ airspy")
    expect(box.get_by_label("Drive strength")).to_have_count(0)
