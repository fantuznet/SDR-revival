"""The DMR panel on a narrow screen: recordings, the self-test and the live monitor."""

import json
import re
import time

from sdrbox.store import Store
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def test_dmr_panel_self_test(page, server):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 840})
    log_in(page)
    go(page, "decode")
    show(page, "#dmr-card")
    page.click("#dmr-demo")
    summary, table = page.locator("#dmr-summary"), page.locator("#dmr-channels")
    expect(summary).to_contain_text("Synthetic self-test · 6 DMR channels", timeout=30000)
    expect(summary).to_contain_text("self-test passed")
    expect(table.locator("tr")).to_have_count(7)
    row = table.locator("tr", has_text="438.2259")
    expect(row).to_contain_text("Tier III")
    expect(row).to_contain_text("31 (small), site 5")
    expect(row).to_contain_text("Motorola")
    expect(row).to_contain_text("encrypted")
    nets = page.locator("#dmr-nets")
    expect(nets).to_contain_text("438.2009")
    expect(nets).to_contain_text("site 6 on 439.40000; site 7 on channel 44")
    expect(table.locator("tr", has_text="Hytera")).to_contain_text("XPT")
    expect(page.locator("#dmr-demo")).to_be_enabled()
    assert page.locator("#dmr-card").evaluate("e => e.scrollWidth <= e.clientWidth + 1")

    folder = server["data"] / "recordings"
    folder.mkdir(parents=True, exist_ok=True)
    meta = folder / "silence & control.sigmf-meta"
    meta.write_text(
        json.dumps(
            {
                "global": {"core:sample_rate": 48000, "core:datatype": "ci8"},
                "captures": [{"core:sample_start": 0, "core:frequency": 438500000}],
            }
        )
    )
    meta.with_suffix(".sigmf-data").write_bytes(bytes(48000))
    page.click("#dmr-refresh")
    page.select_option("#dmr-file", "recordings/" + meta.name)
    page.click("#dmr-networks")
    expect(summary).to_contain_text(meta.name + " · 0 DMR channels", timeout=30000)
    expect(page.locator("#dmr-note")).to_contain_text("No DMR found")
    expect(table.locator("tr")).to_have_count(0)
    page.fill("#dmr-freq", "438.51M")
    page.click("#dmr-scan")
    expect(page.locator("#dmr-summary")).to_contain_text("Signal unconfirmed", timeout=30000)
    expect(page.locator("#dmr-summary")).to_contain_text(meta.name)
    expect(page.locator("#dmr-detail")).to_contain_text("438.51 MHz")
    expect(page.locator("#dmr-detail")).not_to_contain_text("markers")


def test_dmr_monitor_on_a_simulated_radio(page, server):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 840})
    log_in(page)
    go(page, "decode")
    show(page, "#dmr-card")
    expect(page.locator("#dmr-centre")).to_have_value("438.8M")
    page.select_option("#dmr-radio", "hackrf")
    page.fill("#dmr-centre", "14M")
    page.click("#dmr-start")
    expect(page.locator("#dmr-error")).to_contain_text("between 30 MHz and 1 GHz")
    page.fill("#dmr-centre", "439M")
    page.click("#dmr-start")
    live = page.locator("#dmr-live")
    expect(live).to_contain_text("invent-dmr@hackrf · 439 MHz", timeout=15000)
    expect(page.locator("#dmr-error")).to_be_hidden()

    # What the experiment stores for a busy block of a real radio.
    channel = {
        "frequency_hz": 438_700_120, "level_db": 21.5, "type": "tier3", "colour_code": 3,
        "system": {"model": "small", "net": 31, "site": 5}, "control_channel": True,
        "neighbours": [{"model": "small", "net": 31, "site": 6, "channel": 206, "online": False}],
        "channel_plan": [{"channel": 206, "frequency_hz": 438_212_500}],
        "makers": ["Hytera"], "encryption": "encrypted",
        "slots": [{"slot": "1", "voice_bursts": 0, "data_bursts": 0, "encryption": None},
                  {"slot": "2", "voice_bursts": 1500, "data_bursts": 50, "encryption": "encrypted"}],
    }  # fmt: skip
    event = {"event": "invent", "name": "dmr", "freq": 439e6, "rate": 2e6}
    store = Store(server["data"].parent / "messages.db")
    store.add("invent-dmr@hackrf", {**event, "result": {"channels": [channel]}}, time.time())
    store.close()
    page.select_option("#dmr-hours", "1")
    row = page.locator("#dmr-heard tr", has_text="438.70012")
    expect(row).to_contain_text("Tier III, control channel")
    expect(row).to_contain_text("slot 2 voice 2 min, data 3 s")
    expect(row).to_contain_text("encrypted")
    expect(page.locator("#dmr-heard-nets")).to_contain_text("31 (small)")
    expect(page.locator("#dmr-heard-nets")).to_contain_text("site 6 on 438.21250, offline")
    expect(live).to_contain_text("hears 438.00-440.00 MHz")
    assert page.locator("#dmr-card").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    page.click("#dmr-stop")
    expect(live).not_to_contain_text(re.compile("running|starting"), timeout=15000)
    expect(page.locator("#dmr-stop")).to_be_disabled()
