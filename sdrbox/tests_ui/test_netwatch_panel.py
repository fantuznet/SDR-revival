"""Networks across radios: pick radios, read who listens where, one view per network."""

import re
import time

from sdrbox.store import Store
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401

from sdrbox import netdemo

BANDS = ["tetra:420M", "tetra:422.5M", "tetra:425M", "tetra:428M", "dmr:438.8M"]


def _heard_before(folder):
    """What two radios found in the last minutes, as their jobs store it."""
    store = Store(folder / "messages.db")
    for device in ("nesdr", "hackrf"):
        lines = netdemo.lines(device, {"slices": BANDS, "dwell": 2.5})
        for _ in range(2 * len(BANDS)):
            if line := next(lines):
                store.add(f"netwatch@{device}", line, time.time() - 30)
    store.close()


def test_several_radios_share_the_networks(page, server):  # noqa: F811
    _heard_before(server["data"].parent)
    log_in(page)
    go(page, "decode")
    show(page, "#nw-card")
    start, radios = page.locator("#nw-start"), page.locator("#nw-radios")
    expect(radios).to_contain_text("nesdr")
    expect(start).to_be_disabled()  # no radio picked yet
    expect(page.locator("#nw-bands input:checked")).to_have_count(2)

    # The view needs no running watch: it is what the box heard.
    nets = page.locator("#nw-nets")
    expect(nets).to_contain_text("TETRA 901-9999")
    row = nets.locator("tr", has_text="420.11250")
    expect(row).to_contain_text("control")
    expect(row).to_contain_text(re.compile(r"hackrf \d+ dB, nesdr \d+ dB|nesdr \d+ dB, hackrf"))
    expect(nets.locator("tr", has_text="426.73750")).to_contain_text("handed out")
    expect(nets.locator("tr", has_text="429.98750")).to_contain_text("no radio covers it yet")
    expect(nets.locator("tr", has_text="channel 91")).to_contain_text("not announced yet")

    for name in ("nesdr", "rtl-3", "hackrf"):
        radios.get_by_label(name).check()
    expect(page.locator("#nw-hint")).to_contain_text("nesdr from ism")
    page.click("#nw-plan")
    jobs = page.locator("#nw-jobs")
    expect(page.locator("#nw-state")).to_contain_text("nothing is started")
    expect(jobs.locator("tr", has_text="nesdr")).to_contain_text("stays on")
    expect(jobs.locator("tr", has_text="hackrf")).to_contain_text("searches")
    expect(page.locator("#nw-stop")).to_be_disabled()

    start.click()
    expect(start).to_have_text("Apply", timeout=15000)
    expect(page.locator("#nw-state")).to_contain_text("since")
    expect(jobs.locator("tr", has_text="rtl-3")).to_contain_text(re.compile("running|starting"))
    strips = page.locator(".nw-strip")
    expect(strips).to_have_count(2)  # TETRA and the amateur DMR band
    assert strips.first.locator("[title*='nesdr stays on']").count() == 1
    assert strips.first.locator("[title*='426.73750 MHz']").count() == 1
    # The panels of one system show the shared job, and leave stopping it to this one.
    show(page, "#tt-card")
    expect(page.locator("#tt-live")).to_contain_text("networks across radios", timeout=20000)
    expect(page.locator("#tt-stop")).to_be_disabled()

    show(page, "#nw-card")
    page.click("#nw-stop")
    expect(page.locator("#nw-watch")).to_be_hidden(timeout=15000)
    expect(start).to_have_text("Start watching")

    # A dwell the box refuses is said, and nothing starts.
    page.fill("#nw-dwell", "1")
    start.click()
    expect(page.locator("#nw-err")).to_contain_text("2.5 to 3600 seconds")
    page.fill("#nw-dwell", "10")

    page.set_viewport_size({"width": 390, "height": 840})
    assert page.locator("#nw-card").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
