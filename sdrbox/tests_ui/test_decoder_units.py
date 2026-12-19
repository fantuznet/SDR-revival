"""Simulated decodes keep their level and units in the feed, Tracks and Pagers."""

import time

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401

from sdrbox import pagers, tracks


def test_aprs_audio_and_pager_channel_levels(page):  # noqa: F811
    log_in(page)
    now = time.time()
    live = tracks.Live()
    for data, expected in (
        ({"src": "N0CALL", "info": "TEST", "audio_level": 42}, "42 audio"),
        ({"address": 7, "message": "TEST", "channel_dbfs": None}, "Level unavailable"),
    ):
        item = {"received": now, "station": "a", "meta": live.add("a", now, data), "data": data}
        assert expected in page.evaluate("item => window.sdrboxFeedRow(item)", item)

    rows = [
        (now - 10, "air", "pager", "7", "", {"channel_dbfs": -43.5}),
        (now - 5, "rtl", "pager", "7", "", {"channel_dbfs": None}),
    ]
    result = tracks.build(rows, now)
    detail = tracks.one(rows, "pager", "7", now, 86400)
    detail["stations"] = {"air": {}, "rtl": {}}
    page.route("**/api/tracks?*", lambda route: route.fulfill(json={**result, "available": True}))
    page.route("**/api/tracks/one?*", lambda route: route.fulfill(json=detail))
    go(page, "track")
    show(page, "#tk-table")
    row = page.locator("#tk-table tr[data-track='pager:7']")
    expect(row).to_contain_text("-43.5 dBFS (channel)", timeout=15000)
    expect(row).to_contain_text("unavailable")
    row.click()
    expect(page.locator("#tk-detail")).to_contain_text("dBFS (channel)")

    def pages(route):
        response = route.fetch()
        items = [
            pagers.page_row({"time": ts, "station": st, "ident": ident, "data": data})
            for ts, st, _, ident, _, data in rows
        ]
        route.fulfill(response=response, json={**response.json(), "items": items, "total": 2})

    page.route("**/api/pagers?*", pages)
    go(page, "decode")
    show(page, "#pg-card")
    expect(page.locator("#pg-pages")).to_contain_text("-43.5 dBFS (channel)", timeout=15000)
    expect(page.locator("#pg-pages")).to_contain_text("unavailable")
    page.click("#pg-demo")
    expect(page.locator("#pg-decoded")).to_contain_text("dBFS (burst)", timeout=30000)
