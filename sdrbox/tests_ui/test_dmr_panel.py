"""The DMR panel works on a narrow screen without an attached receiver."""

import json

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
    expect(page.locator("#dmr-nets")).to_contain_text("438.2009")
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
