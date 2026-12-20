"""Local TX page estimates and redacted audit downloads on a simulated box."""

import json

from test_dashboard import expect, log_in, page, server  # noqa: F401


def test_review_snapshot_and_placement_do_not_arm(page, server):  # noqa: F811
    log_in(page)
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)

    def audit(route):
        rows = [
            {"event": "refused", "time": "2026-01-03T00:00:00Z", "mode": "cw"},
            {"event": "ended", "time": "2026-01-02T00:00:00Z", "mode": "aprs", "argv": ["private"]},
            {"event": "ended", "time": "2026-01-01T00:00:00Z", "mode": "cw"},
        ]
        route.fulfill(json=rows if route.request.url.endswith("=500") else rows[:1])

    page.route("**/api/tx/audit?*", audit)
    page.goto(server["url"] + "/tx")
    expect(page.locator("#audit")).to_contain_text("refused", timeout=15000)
    page.select_option("#t-mode", "cw")
    page.fill("#t-freq", "432.5")
    expect(page.locator("#placement")).to_be_visible()
    expect(page.locator("#placement-note")).to_contain_text("500 Hz")
    expect(page.locator("#placement-range")).to_contain_text("432,499,750 Hz")
    page.fill("#t-freq", "98.0")
    expect(page.locator("#placement")).to_be_hidden()
    expect(page.locator("#placement-note")).to_contain_text("do not fit")
    page.click("#audit-history")
    expect(page.locator("#audit-state")).to_contain_text("3 of 3")
    page.select_option("#audit-event", "ended")
    page.select_option("#audit-mode", "aprs")
    expect(page.locator("#audit-state")).to_contain_text("1 of 3")
    with page.expect_download() as downloaded:
        page.click("#audit-save")
    assert json.loads(downloaded.value.path().read_text()) == [
        {"event": "ended", "time": "2026-01-02T00:00:00Z", "mode": "aprs"}
    ]
    page.click("#audit-history")
    expect(page.locator("#audit")).to_contain_text("No events match")
    expect(page.locator("#audit-save")).to_be_disabled()
    expect(page.locator("#armed")).to_be_hidden()
    assert not posts
