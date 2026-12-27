"""Open an indexed recording and measure a waterfall without a pointer."""

import json

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401
from test_dashboard_polish import browser_page


def test_open_in_captures_and_measure_by_keyboard(page, server):  # noqa: F811
    folder = server["data"] / "recordings" / "keyboard"
    folder.mkdir(parents=True, exist_ok=True)
    meta = {
        "global": {"core:datatype": "ci8", "core:sample_rate": 48000},
        "captures": [{"core:sample_start": 0, "core:frequency": 145_500_000}],
    }
    (folder / "demo.sigmf-meta").write_text(json.dumps(meta))
    (folder / "demo.sigmf-data").write_bytes(bytes(48000 * 2))
    log_in(page)
    go(page, "lab")
    expect(page.locator("#wb-caps")).to_contain_text("demo", timeout=15000)
    page.locator("#p-captures button.fold").press("Enter")
    show(page, "#rc-folders")
    page.locator('#rc-folders [data-view="recordings"]').press("Enter")
    row = page.locator("#rc-folder-view tr", has_text="keyboard/demo.sigmf")
    for value in ("145.5 MHz", "48 kS/s", "1 s"):
        expect(row).to_contain_text(value)
    row.get_by_role("link", name="Open in Captures").press("Enter")
    expect(page.locator("#wb-name")).to_be_focused()
    expect(page.locator("#wb-name")).to_have_text("demo")
    expect(page.locator("#wb-axis")).to_contain_text("per pixel", timeout=30000)
    # A 9 kHz AM replay on this 48 kHz span covers pixels 416 through 608.
    # Supply the bounded run-detail response a decoder would have produced.
    run = {
        "id": 10,
        "kind": "replay",
        "station": "am",
        "source": str(folder / "demo.sigmf-meta"),
        "state": "done",
        "messages": 1,
        "items": [
            {
                "kind": "signal",
                "data": {"t": 0.25, "duration_s": 0.25, "freq": 145_500_000},
                "freq_edges_hz": [145_495_500, 145_504_500],
            }
        ],
    }
    page.route("**/api/runs/*?limit=300", lambda route: route.fulfill(json=run))
    page.locator("#wb-runs a[data-show]").first.press("Enter")
    expect(page.locator("#wb-out")).to_contain_text("replay of am")
    assert page.locator("#wb-ov").evaluate(
        """c => [416, 608, 379, 645].map(x => c.getContext('2d').getImageData(x, 112, 1, 1).data[3])"""
    ) == [255, 255, 0, 0]
    page.locator("#wb-syms").fill("4")
    page.get_by_text("Set measuring box by time and frequency").press("Enter")
    page.get_by_label("Start (s)", exact=True).fill("0.25")
    page.get_by_label("End (s)", exact=True).fill("0.5")
    page.get_by_label("Low (Hz)", exact=True).fill("145495500")
    high = page.get_by_label("High (Hz)", exact=True)
    high.fill("145530000")
    high.press("Enter")
    expect(page.locator("#wb-box-error")).to_contain_text("145524000 Hz")
    measure = page.locator("#wb-measure")
    expect(measure).to_be_empty()
    high.fill("145504500")
    high.press("Enter")
    expect(page.locator("#wb-box-error")).to_be_empty()
    for value in ("Δt 250.000 ms", "Δf 9.00 kHz", "145.5000 MHz", "16.00 Bd"):
        expect(measure).to_contain_text(value)
    high.press("Escape")
    expect(measure).to_be_empty()
    page.fill("#wb-t0", "0.25")
    page.fill("#wb-t1", "0.5")
    page.locator("#wb-place").press("Enter")
    page.locator("#wb-zoomsel").press("Enter")
    expect(page.locator("#wb-axis")).to_contain_text("of 1.000 s", timeout=30000)
    expect(page.locator("#wb-t0")).to_have_value("0.25")
    page.fill("#wb-t0", "0")
    page.locator("#wb-place").press("Enter")
    expect(page.locator("#wb-box-error")).to_contain_text("0.25 to 0.5 seconds")
    expect(measure).to_be_empty()


def test_the_recordings_are_asked_for_once_at_a_time(server):  # noqa: F811
    """The box refuses a second look through the recordings beside the first."""
    asked = []
    with browser_page(server, allowed=("status of 429",)) as pg:
        pg.route("**/api/captures", lambda route: asked.append(route))  # no answer for now
        log_in(pg)
        go(pg, "lab")
        # The box's status is on the page, which was the second to ask.
        expect(pg.locator("#wb-count")).to_contain_text("recordings", timeout=15000)
        pg.wait_for_timeout(500)
        assert len(asked) == 1
        # Another browser was first: the page asks again after a second, not after ten.
        asked[0].fulfill(status=429, json={"detail": "retry shortly"})
        pg.unroute("**/api/captures")
        expect(pg.locator("#wb-info")).to_contain_text("Recordings (SigMF) in", timeout=5000)
