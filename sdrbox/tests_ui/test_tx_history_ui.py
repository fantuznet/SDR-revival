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


def test_armed_request_can_be_looked_at_before_it_is_sent(page, server):  # noqa: F811
    log_in(page)
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    row = [-100] * 160
    row[80] = 0
    answer = {
        "seconds": 10.0, "peak_dbfs": -3.1, "mean_dbfs": -6.4, "occupied_hz": 305,
        "planned_hz": 500, "outside_db": -37.6, "strongest_outside_hz": -269, "images_db": -90.5,
        "spectrum": {"from_hz": -4968.75, "step_hz": 62.5, "db": row}, "waterfall": [row] * 20,
    }  # fmt: skip

    def preview(route):
        arm_id = route.request.post_data_json["arm_id"]
        route.fulfill(json={"arm_id": arm_id, "preview": answer, "below_most_db": 53.4})

    page.route("**/api/tx/preview", preview)
    page.goto(server["url"] + "/tx")
    page.select_option("#t-mode", "cw")
    page.fill("#t-freq", "432.5")
    page.check("#t-dummy")
    page.click("#arm")
    expect(page.locator("#armed")).to_be_visible(timeout=30000)
    expect(page.locator("#look")).to_be_hidden()
    page.click("#look-run")
    expect(page.locator("#look")).to_be_visible()
    text = page.locator("#look-text")
    for words in ("305 Hz", "500 Hz", "37.6 dB", "53.4 dB below", "first 10 s"):
        expect(text).to_contain_text(words)
    lit = """() => { const c = document.getElementById("look-wf"), d = c.getContext("2d")
      .getImageData(80, 5, 1, 1).data; return [c.width, c.height, d[0] + d[1] + d[2]]; }"""
    width, height, light = page.evaluate(lit)
    assert (width, height) == (160, 20) and light > 500
    # Changing the form drops the request and what was drawn for it.
    page.fill("#t-freq", "432.6")
    expect(page.locator("#armed")).to_be_hidden()
    page.click("#arm")
    expect(page.locator("#armed")).to_be_visible(timeout=30000)
    expect(page.locator("#look")).to_be_hidden()
    assert not any("/fire" in url for url in posts)


def test_arm_waits_until_the_request_before_is_taken_back(page, server):  # noqa: F811
    """The page's own poll can show the armed request before the answer to Arm is there. An edit
    in between takes the request back, and that late answer must not offer Arm meanwhile: the
    press was ignored without a word."""
    log_in(page)
    page.goto(server["url"] + "/tx")
    page.select_option("#t-device", "hackrf")
    page.select_option("#t-mode", "cw")
    page.fill("#t-freq", "432.5")
    page.check("#t-dummy")
    armed, taken_back = [], []

    def keep(route):
        if armed:
            route.continue_()
        else:
            armed.append((route, route.fetch()))

    page.route("**/api/tx/arm", keep)
    page.route("**/api/tx/disarm", taken_back.append)
    page.click("#arm")
    expect(page.locator("#armed")).to_be_visible()
    page.fill("#t-freq", "432.6")
    expect(page.locator("#arm-err")).to_contain_text("press Arm again")
    page.evaluate("""() => {
      window.offered = 0;
      new MutationObserver(() => { offered += disarming && !$("arm").disabled; })
        .observe($("arm"), {attributes: true});
    }""")
    route, answer = armed[0]
    route.fulfill(response=answer)
    page.wait_for_timeout(1500)
    assert page.evaluate("offered") == 0
    taken_back[0].continue_()
    page.click("#arm")
    expect(page.locator("#armed")).to_be_visible()
