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
    expect(box.get_by_role("button", name="Read satellites")).to_have_count(0)


def modern_clock(model, settings=None):
    return {
        "model": model,
        "serial": model + "-test",
        "supported": False,
        "read_only": True,
        "status": {"sat_lock": True, "pll_lock": False, "antenna_ok": True, "mode": None},
        "settings": settings,
    }


def test_142x_clocks_are_read_only_and_preserve_unknowns(dashboard_page):  # noqa: F811
    single = modern_clock(
        "LBE-1420",
        {
            "drive_ma": None,
            "drive_dbm": None,
            "outputs": [
                {"n": 1, "enabled": None, "text": "10 MHz", "hz": 10_000_000, "power_low": True}
            ],
        },
    )
    single["status"].update(mode="FLL", antenna_ok=False)
    dual = modern_clock(
        "LBE-1421",
        {
            "outputs": [
                {"n": 1, "enabled": True, "text": "1 PPS", "hz": 1, "power_low": False},
                {"n": 2, "enabled": False, "text": "25 MHz", "hz": 25_000_000, "power_low": True},
            ]
        },
    )
    dual["status"].update(mode="PLL", pps_enabled=True)
    differential = modern_clock("LBE-1423")
    box = panel(
        dashboard_page,
        {
            "devices": [],
            "editing": True,
            "limits": {"bodnar": "Output limits"},
            "bodnar": [single, dual, differential],
            "gpsdo_serial": dual["serial"],
            "gpsdo_feeds": {"1": ["hackrf"]},
        },
    )
    expect(box.get_by_text("Read only", exact=True)).to_have_count(3)
    expect(box).to_contain_text("Loop mode FLL")
    expect(box).to_contain_text("Antenna warning")
    expect(box).to_contain_text("Output 1: 10 MHz (enable unknown) · low power")
    expect(box).to_contain_text("Output 1: 1 PPS on · normal power → hackrf")
    expect(box).to_contain_text("Output 2: 25 MHz OFF · low power")
    expect(box).to_contain_text("Output settings unavailable")
    expect(box).not_to_contain_text("Drive")
    expect(box).not_to_contain_text("Configured GPS clock unavailable")
    expect(box.locator("button, input, select")).to_have_count(0)


@pytest.mark.parametrize("available", [True, False])
def test_on_demand_clock_satellites(dashboard_page, available):  # noqa: F811
    page = dashboard_page
    requests = []

    def sample(route):
        requests.append((route.request.method, route.request.post_data_json))
        if available:
            route.fulfill(
                json={
                    "available": True,
                    "fix": "3D",
                    "fix_ok": False,
                    "seen": 2,
                    "used": 1,
                    "satellites": [
                        {"gnss": "GPS", "sv": 8, "cno": 43, "used": True},
                        {"gnss": "Galileo", "sv": 13, "cno": 0, "used": False},
                    ],
                    "stats": {"checksum_errors": 1},
                    "note": "",
                    "lat": 49.99999,
                }
            )
        else:
            route.fulfill(
                json={
                    "available": False,
                    "seen": None,
                    "used": None,
                    "fix": None,
                    "satellites": [],
                    "stats": {"data_reports": 0},
                    "note": "No UBX stream observed. <test>",
                }
            )

    page.route("**/api/gpsdo/telemetry", sample)
    box = panel(
        page,
        {
            "devices": [],
            "editing": False,
            "limits": {"bodnar": "Output limits"},
            "bodnar": [clock(outputs=1)],
        },
    )
    page.set_viewport_size({"width": 390, "height": 840})
    read = box.get_by_role("button", name="Read satellites")
    expect(read).to_be_enabled()
    assert not requests
    read.click()
    if available:
        expect(box).to_contain_text("3D (invalid)")
        expect(box).to_contain_text("1 used of 2 seen")
        expect(box).to_contain_text("Satellite C/N₀")
        expect(box.get_by_role("meter", name="GPS 8")).to_have_attribute("value", "43")
        expect(box).to_contain_text("43 dB-Hz")
        expect(box).to_contain_text("0 dB-Hz")
        expect(box).to_contain_text("unused")
        expect(box).not_to_contain_text("49.99999")
    else:
        expect(box).to_contain_text("No UBX stream observed. <test>")
        expect(box.locator("test, meter")).to_have_count(0)
        expect(box).not_to_contain_text("0 seen")
    assert box.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    assert requests == [("POST", {"serial": "clock1"})]


def test_cancel_clock_sample_discards_a_late_reply(dashboard_page):  # noqa: F811
    page = dashboard_page
    box = panel(
        page,
        {
            "devices": [],
            "editing": True,
            "limits": {"bodnar": "Output limits"},
            "bodnar": [clock()],
        },
    )
    # Resolve the browser mock after cancellation to simulate a delayed USB reply.
    page.evaluate("""() => {
        const original = window.fetch;
        window.fetch = (url, opts) => url === "/api/gpsdo/telemetry"
            ? new Promise(resolve => {
                window.reply = () => resolve(Response.json({available: false, note: "late reply"}));
            })
            : original(url, opts);
    }""")
    box.get_by_role("button", name="Read satellites").click()
    expect(box.get_by_label("Drive strength")).to_be_disabled()
    box.get_by_role("button", name="Cancel sample").click()
    page.evaluate("window.reply()")
    expect(box).to_contain_text("Sample cancelled")
    expect(box.get_by_label("Drive strength")).to_be_enabled()
    expect(box).not_to_contain_text("late reply")


def test_sample_error_is_text_and_never_retried(dashboard_page):  # noqa: F811
    page = dashboard_page
    requests = []

    def fail(route):
        requests.append(route.request.post_data_json)
        route.fulfill(status=422, json={"detail": "Clock <missing>"})

    page.route("**/api/gpsdo/telemetry", fail)
    box = panel(
        page,
        {
            "devices": [],
            "limits": {"bodnar": "Output limits"},
            "bodnar": [clock(), modern_clock("LBE-1423")],
        },
    )
    page.clock.set_fixed_time(1_700_000_000_000)
    sample = box.get_by_role("button", name="Read satellites")
    sample.click()
    expect(box).to_contain_text("Sample failed. Clock <missing>")
    expect(box.locator("missing")).to_have_count(0)
    sample.click()
    expect(box).to_contain_text("Wait 5 s")
    assert requests == [{"serial": "clock1"}]


def test_explicit_clock_poll_distinguishes_fix_and_lock_and_expires(dashboard_page):  # noqa: F811
    page = dashboard_page
    unit = clock()
    unit.update(firmware="1.17", can_query_receiver=True, command_identity_ok=True)
    unit["status"].update(sat_lock=False)
    requests = []

    def sample(route):
        requests.append(route.request.post_data_json)
        route.fulfill(
            json={
                "available": True,
                "fix": "3D",
                "fix_ok": True,
                "used": 9,
                "clock": {"sat_lock": False, "pll_lock": True, "loss_count": 3},
                "satellites": [{"gnss": "GPS", "sv": 8, "cno": 43, "used": True}],
            }
        )

    page.route("**/api/gpsdo/telemetry", sample)
    box = panel(
        page,
        {
            "devices": [],
            "gpsdo_editing": True,
            "gnss_checked": 1_700_000_000,
            "limits": {"bodnar": "Output limits"},
            "bodnar": [unit],
        },
    )
    expect(box).to_contain_text("Clock status snapshot")
    assert not requests
    box.get_by_role("button", name="Ask receiver once").click()
    expect(box).to_contain_text("Clock GPS not locked · PLL locked · Receiver 3D (valid)")
    expect(box).to_contain_text("Check the PLL and radio reference separately")
    expect(box.get_by_text("GPS not locked", exact=True)).to_be_visible()
    expect(box.get_by_role("meter")).to_have_count(1)
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    expect(box).to_contain_text("Sample expired")
    expect(box.get_by_role("meter")).to_have_count(0)
    expect(box).not_to_contain_text("Receiver 3D")
    assert requests == [{"serial": "clock1", "ask": True}]


def test_incompatible_or_unidentified_clocks_never_offer_queries(dashboard_page):  # noqa: F811
    old = clock()
    old.update(firmware="1.05", can_query_receiver=False, command_identity_ok=True)
    placeholder = clock("0000000000")
    placeholder.update(can_query_receiver=True)
    duplicate = clock("CLOCK2")
    duplicate.update(can_query_receiver=True)
    unsafe = clock("truncated")
    unsafe.update(can_query_receiver=False, command_identity_ok=False)
    box = panel(
        dashboard_page,
        {
            "devices": [],
            "gpsdo_editing": True,
            "limits": {"bodnar": "Output limits"},
            "bodnar": [old, placeholder, duplicate, clock("clock2"), unsafe],
        },
    )
    expect(box).to_contain_text("Receiver data unavailable on this firmware")
    expect(box).to_contain_text("Cannot identify this clock")
    expect(box.get_by_role("button", name="Ask receiver once")).to_have_count(0)
    expect(box.get_by_role("button", name="Read satellites")).to_have_count(0)
    expect(box.get_by_role("button", name="Write to GPS clock")).to_have_count(1)
    expect(box.get_by_text("GPS locked", exact=True)).to_have_count(5)


def test_an_only_clock_without_a_serial_is_confirmed_before_a_change(dashboard_page):  # noqa: F811
    page = dashboard_page
    unit = clock("0000000000")
    unit.update(only_clock=True, identity_ok=False, command_identity_ok=False)
    unit.update(can_query_receiver=True, firmware="1.17")
    response = {
        "devices": [],
        "gpsdo_editing": True,
        "limits": {"bodnar": "Output limits"},
        "bodnar": [unit],
    }
    requests = []

    def change(route):
        requests.append(route.request.post_data_json)
        route.fulfill(json={**response, "result": {"new": unit["settings"], "sent": []}})

    page.route("**/api/gpsdo/settings", change)
    box = panel(page, response)
    expect(box).to_contain_text("This clock reports no serial number")
    expect(box).not_to_contain_text("Cannot identify this clock")
    expect(box.get_by_role("button", name="Ask receiver once")).to_have_count(1)
    write = box.get_by_role("button", name="Write to GPS clock")
    box.get_by_label("Drive strength").select_option("16")
    expect(write).to_be_disabled()
    box.get_by_role("checkbox", name="This is the clock I want to change").check()
    expect(write).to_be_enabled()
    # Another value does not change which clock it is.
    box.get_by_label("Drive strength").select_option("24")
    expect(write).to_be_enabled()
    write.click()
    expect(page.locator("#clk-gpsdo-status")).to_contain_text("Nothing changed")
    want = {"serial": "0000000000", "dry_run": False, "drive_ma": 24, "only_clock": True}
    assert requests == [want]
