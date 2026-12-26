"""The Invent panel says what an update of a live experiment does not show.

No radio is here: the feed's answer is made up, with the counts that `sdrdsp
invent live` puts into each update (tests/test_streamloss.py at the root).
"""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import json
import re
import time

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401

STATION = "invent-meteors@airspy"


def test_the_panel_shows_blocks_left_out_and_lost_samples(page, server):
    counts = {"overflows": 0, "blocks_left_out": 0}

    def feed(route):
        update = {"event": "invent", "name": "meteors", "block": 3, **counts, "result": {"n": 1}}
        message = {"station": STATION, "decoder": "sdrdsp", "received": time.time()}
        decode = {**message, "data": {"type": "text"}}  # a line of its own behind it (newest first)
        route.fulfill(json=[decode, {**message, "data": update}])

    page.route(re.compile(r"/api/feed\?station=invent-meteors"), feed)
    page.set_viewport_size({"width": 390, "height": 840})
    log_in(page)
    go(page, "lab")
    show(page, "#iv-card")
    page.fill("#iv-filter", "meteor")
    page.locator("#iv-list tr[data-name]").first.click()
    expect(page.locator("#iv-radio option[value='airspy']")).to_be_enabled(timeout=15000)
    page.select_option("#iv-radio", "airspy")
    page.evaluate("sdrbox.post('/api/stations/wide/start')")
    expect(page.locator("#iv-livewhy")).to_contain_text("starting replaces it", timeout=10000)
    page.click("#iv-start")
    expect(page.locator("#iv-start")).to_have_text("Replace and start")
    page.click("#iv-start")
    gaps = page.locator("#iv-livegaps")
    expect(page.locator("#iv-livecount")).to_contain_text("2 results", timeout=15000)
    expect(gaps).to_have_text("")
    counts.update(blocks_left_out=12)
    expect(gaps).to_have_text("12 blocks left out: the analysis is slower than the radio.")
    counts.update(blocks_left_out=0, lost_s=14.2)
    expect(gaps).to_have_text("The radio lost samples: about 14 s of signal is missing.")
    counts.update(overflows=1, lost_s="<b>9</b>")
    expect(gaps).to_have_text("The radio lost samples 1 time.")
    expect(page.locator("#iv-livetable")).to_contain_text(
        json.dumps({"n": 1}, separators=(",", ":"))
    )
    assert page.locator("#iv-card").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    page.click("#iv-stop")
