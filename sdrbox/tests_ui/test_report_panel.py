"""The station report on the Overview, with an answer that holds everything it can show."""

import json

from playwright.sync_api import expect
from test_dashboard import go, log_in, page, server  # noqa: F401

UNTIL = 1798655000
SINCE = UNTIL - 7 * 86400
REPORT = {
    "since": SINCE,
    "until": UNTIL,
    "made": UNTIL,
    "place": True,
    "log_since": SINCE - 30 * 86400,
    "stations": [
        {"station": "adsb", "n": 151234, "before": 100000, "hours": 168, "last": UNTIL - 5,
         "kinds": []},
        {"station": "<b>pagers", "n": 0, "before": 40, "hours": 0, "last": None, "kinds": []},
    ],
    "kinds": [
        {"kind": "adsb", "words": "aircraft", "heard": 1810, "new": 7,
         "names": [{"ident": "4b1805", "label": "SWR7XX"}],
         "farthest": {"km": 312, "time": UNTIL - 900, "label": "SWR7XX", "ident": "4b1805",
                      "station": "adsb"}},
        {"kind": "ism", "words": "sensors", "heard": 4, "new": 0, "names": []},
    ],
    "passes": {"done": 1, "empty": 1, "failed": 0, "waiting": 0, "list": [
        {"time": UNTIL - 9000, "satellite": "METEOR-M2 4", "result": "done", "id": "a"},
        {"time": UNTIL - 99000, "satellite": "METEOR-M2 3", "result": "empty", "id": "b"}]},
    "sensors": [{"key": "WH25/7", "name": "Balcony", "model": "WH25", "readings": 900,
                 "last": UNTIL - 60, "battery": "low", "metrics": {"temperature": {
                     "label": "Temperature", "unit": "°C", "min": -3.5, "max": 12}}}],
    "troubles": {"known_since": SINCE - 86400, "off_times": 1, "off_seconds": 7200,
                 "off": [{"since": UNTIL - 90000, "until": UNTIL - 82800}],
                 "list": [{"device": "airspy", "check": "present", "status": "FAIL", "times": 3,
                           "seconds": 5400, "now": False, "last": UNTIL - 80000,
                           "detail": "not on the USB bus"}]},
}  # fmt: skip


def test_the_report(page):  # noqa: F811
    asked = []

    def answer(route):
        asked.append(route.request.url)
        days = int(route.request.url.rsplit("=", 1)[1])
        body = {"days": days, "report": REPORT, "sends": None}
        if len(asked) == 1:
            body = {"days": days, "pending": True}
        if days == 7:
            body["sends"] = {"at": "mon 07:30", "days": 7, "to": ["ntfy"]}
        route.fulfill(content_type="application/json", body=json.dumps(body))

    page.route("**/api/report?days=*", answer)
    log_in(page)
    go(page, "home")
    panel = page.locator("#p-report")
    panel.scroll_into_view_if_needed()  # it reads the log only when somebody can see it
    expect(panel).to_contain_text("As of", timeout=15000)  # it asked again by itself
    for words in (
        "The box was not running for 2 h, last from",
        "airspy present",
        "well again",
        "51% more",
        "<b>pagers",  # text from outside stays text
        "nothing, 40 before",
        "168 of 168",
        "up to 312 km away (SWR7XX",
        "7 not in the log before: SWR7XX (4b1805) …",
        "Sensors: 4, none of them new",
        "1 decoded, 1 with nothing in them",
        "temperature -3.5 to 12°C battery low",
    ):
        expect(panel).to_contain_text(words)
    page.get_by_label("Period").select_option("7")
    expect(panel).to_contain_text("Sent mon 07:30 by ntfy.")
    assert asked[-1].endswith("days=7")


def test_the_report_of_simulated_radios(page):  # noqa: F811
    log_in(page)
    go(page, "home")
    panel = page.locator("#p-report")
    panel.scroll_into_view_if_needed()  # it reads the log only when somebody can see it
    expect(panel).to_contain_text("As of", timeout=15000)
    expect(panel).to_contain_text("What was heard")
