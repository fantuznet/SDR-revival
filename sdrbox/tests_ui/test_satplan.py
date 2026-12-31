"""The pass planner and passes of amateur satellites on the Decoders page (made up)."""

import json
import math
import re
from datetime import UTC, datetime, timedelta

import pytest
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401
from test_dashboard_polish import PHONE, browser_page, chart_fits_before_redraw, no_sideways_scroll
from test_satpictures import png


def plan(schedules=("amateur-satellites",), **more):
    """What /api/satplan answers, with one pass of each kind."""
    now = datetime.now(UTC).timestamp()

    def at(minutes):
        return datetime.fromtimestamp(now + 60 * minutes, UTC).isoformat(timespec="seconds")

    def one(name, begins, status, stars, up, why=None, **extra):
        track = [[k * 50, 20.0 + 12 * k, 5 + (up - 5) * (1 - abs(k - 6) / 6)] for k in range(13)]
        return {
            "satellite": name, "about": "", "start": at(begins), "end": at(begins + 10),
            "max_elevation": up, "worth": stars / 3, "stars": stars, "status": status, "why": why,
            "reasons": ["heard in 9 of 10 reports to AMSAT in 3 days"], "picked": False,
            "downlinks": [{"freq": 437.55e6, "modes": ["sstv"], "what": "pictures (SSTV)",
                           "note": ""}],
            "track": track, **extra,
        }  # fmt: skip

    on = "planned" if schedules else "best"
    return {
        "now": at(0), "hours": 24.0, "schedules": list(schedules), "loading": False,
        "satellites": 33, "checked": "2026-12-26", "errors": [], "pointing": True,
        "passes": [
            one("ISS", 40, on, 3, 71.0, about="International Space Station"),
            one("CO-57", 45, "left", 1, 24.0, "ISS at the same time"),
            one("RS40S", 300, on, 2, 45.0),
            one("XI-V", 700, "left", 1, 20.0, "12 better passes in 24 hours"),
        ],
        "reports": {"on": True, "at": now - 600, "error": None, "credit": "AMSAT"},
        **more,
    }  # fmt: skip


def way(begins=-240.0, seconds=600, satellite="ISS"):
    """What /api/satplan/pass answers: from the west over the south to the east."""
    start = datetime.now(UTC) + timedelta(seconds=begins)
    rows = []
    for k in range(0, seconds + 1, 5):
        u = (k - seconds / 2) / 60
        up = 60 / (1 + (u / 1.6) ** 2)
        rows.append(
            [k, round(180 - 80 * math.tanh(u / 2), 1), round(up, 1), round(420 + 330 * abs(u)),
             420, round(-2.3e-5 * math.tanh(u / 1.5), 9), int(k < 420)]
        )  # fmt: skip
    return {
        "satellite": satellite, "start": start.isoformat(timespec="seconds"),
        "end": (start + timedelta(seconds=seconds)).isoformat(timespec="seconds"),
        "columns": [], "rows": rows,
        "downlinks": [{"freq": 437.55e6, "what": "pictures (SSTV)"},
                      {"freq": 145.825e6, "what": "packets"}],
        "period_min": 92.9, "inclination": 51.6, "speed_kms": 7.66, "age_days": 0.4,
        "visible": [60, 410],
    }  # fmt: skip


@pytest.fixture
def answers(page):  # noqa: F811
    """The page gets made-up passes, and tells what it asks for."""
    sent = {"plan": plan(), "chosen": []}

    def choose(route):
        body = json.loads(route.request.post_data)
        sent["chosen"].append(body)
        for p in sent["plan"]["passes"]:
            if p["satellite"] == body["satellite"]:
                p["picked"] = body["record"] is True
                p["status"] = "planned" if body["record"] else "left"
                p["why"] = None if body["record"] else "left out by hand"
        route.fulfill(json={"ok": True})

    page.route("**/api/satplan", lambda route: route.fulfill(json=sent["plan"]))
    page.route("**/api/satplan/choose", choose)
    return sent


def test_what_is_worth_recording_tonight(page, answers):  # noqa: F811
    log_in(page)
    go(page, "decode")
    show(page, "#pl-card")
    rows = page.locator("#pl-list tr")
    expect(rows).to_have_count(3, timeout=15000)  # the head and the two that are recorded
    expect(rows.nth(1)).to_contain_text("International Space Station")
    expect(rows.nth(1)).to_contain_text("437.55 MHz")
    expect(rows.nth(1)).to_contain_text("71° high")
    expect(rows.nth(1).get_by_role("img", name="3 of 3 stars")).to_be_visible()
    expect(rows.nth(1).get_by_role("link", name="Point at it")).to_have_attribute(
        "href", "/point?sat=ISS&freq=437550000"
    )
    expect(page.locator("#pl-info")).to_contain_text("amateur-satellites records the most")
    expect(page.locator("#pl-credit a")).to_have_attribute("href", "https://status.amsat.org")
    # The drawing has an arc for each pass, two of them in colour, with their names.
    expect(page.locator("#pl-sky polyline")).to_have_count(4)
    expect(page.locator("#pl-sky polyline[data-on='1']")).to_have_count(2)
    expect(page.locator("#pl-sky svg")).to_contain_text("RS40S")
    chart_fits_before_redraw(page.locator("#pl-sky svg"))
    # All passes, and another choice.
    page.get_by_label("Show all 4 passes").check()
    expect(rows).to_have_count(5)
    expect(rows.nth(2)).to_contain_text("ISS at the same time")
    page.get_by_role("button", name=re.compile("^Record XI-V")).click()
    expect(rows.nth(4)).to_contain_text("will be recorded, as you asked")
    page.get_by_role("button", name=re.compile("^Do not record RS40S")).click()
    expect(rows.nth(3)).to_contain_text("left out by hand")
    asked = [(c["satellite"], c["record"]) for c in answers["chosen"]]
    assert asked == [("XI-V", True), ("RS40S", False)]
    page.get_by_role("button", name=re.compile("^Let the schedule decide on RS40S")).click()
    expect(page.locator("#pl-error")).to_be_hidden()
    assert answers["chosen"][-1]["record"] is None


def test_without_a_schedule_it_shows_what_there_is(page, answers):  # noqa: F811
    answers["plan"] = plan(schedules=())
    log_in(page)
    go(page, "decode")
    show(page, "#pl-card")
    expect(page.locator("#pl-info")).to_contain_text("Nothing records them yet", timeout=15000)
    expect(page.locator("#pl-list tr")).to_have_count(3)
    # Nothing to choose, only to look at.
    expect(page.locator("#pl-list button")).to_have_text(["Details", "Details"])
    expect(page.locator("#pl-list")).to_contain_text("one of the best")


def test_a_box_without_a_position_says_so(page, answers):  # noqa: F811
    answers["plan"] = {"error": "the position of the box is not set", "passes": []}
    log_in(page)
    go(page, "decode")
    show(page, "#pl-card")
    expect(page.locator("#pl-info")).to_contain_text(
        "position of the box is not set", timeout=15000
    )
    expect(page.locator("#pl-view")).to_be_hidden()


def test_the_real_answer_of_the_box_on_a_phone(server):  # noqa: F811
    """No made-up answer: the example stations file, with old orbits, still draws."""
    with browser_page(server, viewport=PHONE) as pg:
        log_in(pg)
        go(pg, "decode")
        show(pg, "#pl-card")
        expect(pg.locator("#pl-info")).not_to_be_empty(timeout=15000)
        expect(pg.locator("#pl-error")).to_be_hidden()
        no_sideways_scroll(pg)


def test_the_planner_on_a_phone(server):  # noqa: F811
    with browser_page(server, viewport=PHONE) as pg:
        pg.route("**/api/satplan", lambda route: route.fulfill(json=plan()))
        log_in(pg)
        go(pg, "decode")
        show(pg, "#pl-card")
        expect(pg.locator("#pl-list tr")).to_have_count(3, timeout=15000)
        no_sideways_scroll(pg)
        # The resize callback replaces the SVG. Measure the current drawing
        # and its parent together so a redraw cannot detach it between reads.
        chart = pg.locator("#pl-sky")
        expect(chart.locator("svg")).to_be_visible()
        wide, plotted = chart.evaluate(
            """el => [el.getBoundingClientRect().width,
                       el.querySelector("svg").getBoundingClientRect().width]"""
        )
        assert 0 < plotted <= wide + 1


def test_what_an_amateur_satellite_sent(page, server):  # noqa: F811
    root = server["stations"].parent / "data" / "satellites"

    def add(rid, satellite, state, **more):
        folder = root / rid
        (folder / "signals").mkdir(parents=True, exist_ok=True)
        (folder / "signals" / "sstv-1.png").write_bytes(png(320, 240, 3))
        note = {
            "id": rid, "satellite": satellite, "kind": "signals", "state": state,
            "time": f"{rid[:4]}-{rid[4:6]}-{rid[6:8]}T20:00:10+00:00", "max_elevation": 61.0,
            "recording": "recordings/gone.sigmf-meta", "how": {"keep": "heard"}, "frames": None,
            "pictures": [], "packets": 0, "beacons": [], "texts": [], "telemetry": 0, **more,
        }  # fmt: skip
        (folder / "pass.json").write_text(json.dumps(note))

    link = {"freq": 437.55e6, "modes": ["sstv"], "signal_s": 312.0, "peak_db": 18.2,
            "offset_hz": 240, "levels": [], "levels_step": 2}  # fmt: skip
    picture = {"file": "sstv-1.png", "title": "Robot 36 at 20:03:11 UTC", "width": 320,
               "height": 240, "bytes": 1, "share": 1.0}  # fmt: skip
    # An injected tag stays text: it came off the air.
    beacon = {"at": "2027-01-01T20:02:00+00:00", "wpm": 20, "db": 9.0, "text": "<b>DE XI5V"}
    add("20270101T200010Z_iss", "ISS", "done", heard=True, pictures=[picture], downlinks=[link])
    add("20270102T200010Z_xi-v", "XI-V", "done", heard=True, beacons=[beacon], downlinks=[link],
        texts=[{"at": beacon["at"], "src": "N0CALL", "text": "UBAT 8.1"}], packets=4,
        senders=[["N0CALL", 4]])  # fmt: skip
    add("20270103T200010Z_rs40s", "RS40S", "empty", heard=False, drop=False, saved=9, downlinks=[])
    add("20270104T200010Z_ao-73", "AO-73", "empty", heard=True, needs_gr=True, downlinks=[link])
    log_in(page)
    go(page, "decode")
    show(page, "#sp-card")
    list_ = page.locator("#sp-list")
    expect(list_).to_contain_text("4 packets, 1 Morse text", timeout=15000)
    expect(list_).to_contain_text("no signal")
    expect(list_).to_contain_text("signal for 312 s, nothing decoded: only gr-satellites reads it")
    img = page.locator("#sp-img")
    page.get_by_role("button", name=re.compile("Show what came from ISS")).click()
    expect(img).to_have_attribute("src", "/api/satpictures/20270101T200010Z_iss/0")
    assert page.evaluate("document.getElementById('sp-img').decode().then(() => true)")
    expect(page.locator("#sp-heard")).to_contain_text("up to 18 dB over the noise, +240 Hz")
    page.get_by_role("button", name=re.compile("Show what came from XI-V")).click()
    expect(img).to_be_hidden()
    expect(page.locator("#sp-texts tr")).to_have_count(3)
    expect(page.locator("#sp-texts")).to_contain_text("<b>DE XI5V")
    expect(page.locator("#sp-heard")).to_contain_text("Packets from N0CALL 4")
    # A recording that the clean-up took cannot be decoded again.
    row = list_.locator("tr", has_text="RS40S")
    expect(row.get_by_role("button")).to_have_count(0)


def test_one_pass_while_it_runs(page, answers):  # noqa: F811
    asked = []

    def one(route):
        asked.append(route.request.url)
        route.fulfill(json=way())

    page.route("**/api/satplan/pass?*", one)
    log_in(page)
    go(page, "decode")
    show(page, "#pl-card")
    page.get_by_role("button", name="Details of ISS").click(timeout=15000)
    expect(page.locator("#pl-name")).to_contain_text("ISS")
    assert "satellite=ISS&start=20" in asked[0] and "%2B00%3A00" in asked[0]
    live = page.locator("#pl-live")
    expect(live).to_contain_text(re.compile(r"Now \d+° high in the (S|SE|SW)"))
    expect(live).to_contain_text("coming nearer. Tune to 437.55")
    facts = page.locator("#pl-facts")
    expect(facts).to_contain_text("once around the Earth in 92.9 minutes")
    expect(facts).to_contain_text("In the sun until")
    expect(facts).to_contain_text("you can see it with your eyes")
    expect(page.locator("#pl-way svg")).to_have_attribute(
        "aria-label", re.compile("rises in the W, 60° high in the S, sets in the E")
    )
    # What is drawn moves on, and the other frequency has its own shift.
    before = page.locator("#pl-dot").get_attribute("cx")
    page.wait_for_function(
        "(old) => document.getElementById('pl-dot').getAttribute('cx') !== old", arg=before
    )
    page.locator("#pl-shift svg").hover(position={"x": 150, "y": 100})
    expect(page.locator("#pl-shift svg")).to_contain_text("° high, ")
    page.select_option("#pl-freq", "145825000")
    expect(live).to_contain_text("Tune to 145.82")
    page.get_by_text("Every half minute as a table").click()
    expect(page.locator("#pl-steps tr")).to_have_count(22)
    expect(page.locator("#pl-steps tr").nth(1)).to_contain_text("145.8283 MHz")
    page.get_by_role("button", name="Close").click()
    expect(page.locator("#pl-one")).to_be_hidden()


def test_a_pass_that_is_gone_is_said(server):  # noqa: F811
    with browser_page(server, viewport=PHONE, allowed=("status of 404",)) as pg:
        answers = {"code": 404}

        def one(route):
            if answers["code"] == 404:
                route.fulfill(status=404, json={"detail": "no such pass"})
            else:
                route.fulfill(json=way(begins=1500))

        pg.route("**/api/satplan", lambda route: route.fulfill(json=plan()))
        pg.route("**/api/satplan/pass?*", one)
        log_in(pg)
        go(pg, "decode")
        show(pg, "#pl-card")
        pg.get_by_role("button", name="Details of RS40S").click(timeout=15000)
        expect(pg.locator("#pl-error")).to_have_text("no such pass")
        answers["code"] = 200
        pg.get_by_role("button", name="Details of RS40S").click()
        expect(pg.locator("#pl-live")).to_contain_text("Rises in 25 minutes in the W")
        expect(pg.locator("#pl-dot")).to_be_hidden()
        no_sideways_scroll(pg)
