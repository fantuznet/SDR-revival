"""Overview, Decoders and Ham radio in a real browser: phone layout, feedback
on buttons, keyboard access and the small texts (see test_dashboard.py)."""

import contextlib
import json
import os
import re

from test_dashboard import expect, go, log_in, page, playwright, server, show  # noqa: F401

PHONE = {"width": 390, "height": 844}


@contextlib.contextmanager
def browser_page(srv, viewport=None, allowed=()):
    """A logged-out page like the page fixture, at a chosen size, that may
    also expect some failed requests (a test that makes the server fail)."""
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        pg = browser.new_page(viewport=viewport or {"width": 1400, "height": 900})
        errors = []
        pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(srv["url"])
        try:
            yield pg
        finally:
            browser.close()
        expected = ("status of 401", *allowed)
        assert [e for e in errors if not any(x in e for x in expected)] == []


def no_sideways_scroll(pg):
    width = pg.evaluate(
        "[document.documentElement.scrollWidth, document.documentElement.clientWidth]"
    )
    assert width[0] <= width[1], f"page scrolls sideways: {width}"


def chart_fits_before_redraw(chart):
    """Measure synchronously, before ResizeObserver can redraw the desktop SVG."""
    widths = chart.evaluate("""svg => {
        const box = svg.parentElement, width = box.style.width;
        try {
            box.style.width = "340px";
            return [box.scrollWidth, box.clientWidth, svg.getBoundingClientRect().width];
        } finally {
            box.style.width = width;
        }
    }""")
    assert widths[0] <= widths[1] and 0 < widths[2] <= widths[1] <= 340, widths


def right_edges(pg, selector):
    return pg.eval_on_selector_all(
        selector,
        "(els) => els.filter((e) => e.offsetParent).map((e) => e.getBoundingClientRect().right)",
    )


def test_phone_layout(server):  # noqa: F811
    with browser_page(server, PHONE) as pg:
        log_in(pg)
        expect(pg.locator("#live")).to_have_text("live", timeout=15000)
        # Overview: every station's buttons stay on screen.
        expect(pg.locator("#stations button[data-action=edit]").first).to_be_visible()
        edges = right_edges(pg, "#stations button")
        assert edges and max(edges) <= PHONE["width"], edges
        no_sideways_scroll(pg)
        # The tab strip fades at the edge it can still scroll to.
        expect(pg.locator("#pages")).to_have_attribute("data-more", re.compile("right|both"))

        go(pg, "decode")
        show(pg, "#msg-table")
        expect(pg.locator("#msg-total")).to_contain_text("Showing", timeout=15000)
        assert max(right_edges(pg, "#msg-kind, #msg-since, #msg-csv, #msg-near")) <= PHONE["width"]
        assert pg.locator("#msg-kind").bounding_box()["width"] >= 80
        show(pg, "#sn-grid")
        assert pg.locator("#sn-window").bounding_box()["width"] >= 100
        # Pagers: the channel field keeps one line's height beside the modes.
        show(pg, "#pg-card")
        expect(pg.locator("#pg-card fieldset legend")).to_have_text("Modes", timeout=15000)
        assert pg.locator("#pg-freq").bounding_box()["height"] < 50
        no_sideways_scroll(pg)

        go(pg, "ham")
        show(pg, "#hw-card")
        expect(pg.locator("#hw-body")).to_contain_text("Satellite passes", timeout=30000)
        no_sideways_scroll(pg)


def test_ham_info_short_weather_error(server):  # noqa: F811
    """A source that never answered: no URL on the page, "no data yet"."""
    long_error = (
        "FileNotFoundError: no saved response for https://api.open-meteo.com/v1/forecast?"
        + "x" * 500
    )

    def hamwx(route):
        res = route.fetch()
        data = res.json()
        sw = data.get("spacewx")
        if sw:
            sw["weather"] = None
            sw["sources"]["weather"] = {
                "url": "https://api.open-meteo.com/v1/forecast?" + "x" * 500,
                "fetched": None,
                "error": long_error,
                "refresh_s": 1800,
            }
        route.fulfill(
            response=res,
            body=json.dumps(data),
            headers={**res.headers, "content-type": "application/json"},
        )

    with browser_page(server, PHONE) as pg:
        pg.route("**/api/hamwx", hamwx)
        log_in(pg)
        go(pg, "ham")
        show(pg, "#hw-card")
        line = pg.locator("#hw-body div", has_text="not reachable yet")
        expect(line).to_have_text(
            "Open-Meteo (api.open-meteo.com) not reachable yet.", timeout=30000
        )
        expect(line).to_have_attribute("title", long_error)
        expect(pg.locator("#hw-status")).to_contain_text("1 source not reachable, no data yet")
        no_sideways_scroll(pg)


def test_band_outlook_names_the_licence_class(server):  # noqa: F811
    """The line under the grid says whose rights the bands are, as text."""

    def hamwx(route):
        res = route.fetch()
        data = res.json()
        if sw := data.get("spacewx"):
            sw["bands"] |= {
                "rules": "Switzerland",
                "classes": "licence class HB3 <b id=bad>",
                "notes": ["One note."],
            }
        route.fulfill(
            response=res,
            body=json.dumps(data),
            headers={**res.headers, "content-type": "application/json"},
        )

    with browser_page(server, PHONE) as pg:
        pg.route("**/api/hamwx", hamwx)
        log_in(pg)
        go(pg, "ham")
        show(pg, "#hw-card")
        expect(pg.locator("#hw-body")).to_contain_text(
            "Amateur bands of Switzerland, licence class HB3 <b id=bad>. One note.", timeout=30000
        )
        assert pg.locator("#bad").count() == 0


def test_invent_says_what_is_not_there(server):  # noqa: F811
    """An experiment for Europe names its reason elsewhere, as text."""

    def catalogue(route):
        res = route.fetch()
        data = res.json()
        item = next(i for i in data["inventions"] if i["name"] == "pmr446")
        item["guide"] |= {"absent": "PMR446 is <b id=bad>European</b>", "freqs": []}
        item["live"]["absent"] = item["guide"]["absent"]
        route.fulfill(
            response=res,
            body=json.dumps(data),
            headers={**res.headers, "content-type": "application/json"},
        )

    with browser_page(server) as pg:
        pg.route("**/api/invent", catalogue)
        log_in(pg)
        go(pg, "lab")
        show(pg, "#iv-card")
        pg.fill("#iv-filter", "pmr446")
        row = pg.locator("#iv-list tr[data-name=pmr446]")
        expect(row).to_be_visible(timeout=20000)
        row.click()
        guide = pg.locator("#iv-guide")
        expect(guide).to_contain_text("Not where you are: PMR446 is <b id=bad>European</b>")
        expect(guide).to_contain_text("Live: no")
        expect(guide).not_to_contain_text("Radios:")
        assert pg.locator("#bad").count() == 0


def test_message_log_senders_and_counts(page):  # noqa: F811
    log_in(page)
    go(page, "decode")
    show(page, "#msg-table")
    expect(page.locator("#msg-q")).to_have_attribute("aria-label", "Search messages")
    sender = page.locator("#msg-table button.msg-ident").first
    expect(sender).to_be_visible(timeout=15000)
    # Heading and info line give the same total.
    count = page.locator("#msg-count")
    expect(count).to_have_text(re.compile(r"^\d+ stored$"))
    stored = count.inner_text().split()[0]
    expect(page.locator("#msg-total")).to_contain_text(
        f"of {count.inner_text().split()[0]} messages"
    )
    assert int(stored) > 0
    # A sender is a button: Enter filters to it, the chip clears the filter.
    ident = sender.inner_text()
    sender.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#msg-q")).to_have_value(ident)
    expect(page.locator("#msg-total")).to_contain_text("matching", timeout=10000)
    expect(page.locator("#msg-clear")).to_be_visible()
    page.click("#msg-clear")
    expect(page.locator("#msg-q")).to_have_value("")
    expect(page.locator("#msg-clear")).to_be_hidden()


def test_pagers_decode_needs_a_recording(page):  # noqa: F811
    log_in(page)
    go(page, "decode")
    show(page, "#pg-card")
    expect(page.locator("#pg-decode")).to_be_disabled(timeout=15000)
    expect(page.locator("#pg-dhint")).to_contain_text("No recordings yet")


def test_sensor_texts(page):  # noqa: F811
    log_in(page)
    go(page, "decode")
    page.check("#sn-all")  # a fresh sensor counts once it was heard often
    show(page, "#sn-grid")
    card = page.locator(".sn-card", has_text="Acurite-Tower")
    expect(card).to_be_visible(timeout=30000)
    expect(page.locator("#sn-info")).not_to_have_text(re.compile(r"^1 sensors"))
    expect(card.locator("button[data-hide]")).to_have_text("Hide sensor")
    card.locator("button[data-edit]").click()
    expect(page.locator("#sn-name")).to_have_attribute("aria-label", "Sensor name")
    page.keyboard.press("Escape")


def test_callsign_keyboard_note_and_links(page):  # noqa: F811
    log_in(page)
    go(page, "ham")
    show(page, "#cs-table")
    expect(page.locator("#cs-q")).to_have_attribute("aria-label", "Search callsigns")
    row = page.locator("#cs-table tr[data-call='HB9XYZ-9']")
    expect(row).to_contain_text("Switzerland", timeout=30000)
    expect(page.locator("#cs-info")).to_contain_text("1 callsign from 1 country")
    # The demo's "aprs" station on APRS: the tag alone, not "aprs aprs".
    expect(row.locator("td").nth(5)).to_have_text("aprs")
    row.locator("button.cs-call").focus()
    page.keyboard.press("Enter")
    detail = page.locator("#cs-detail")
    expect(detail.locator("h3")).to_contain_text("HB9XYZ-9")
    expect(detail.locator("a[href^='/track?focus=aprs%3AHB9XYZ-9']")).to_be_visible()
    page.fill("#cs-note", "polish test")
    page.click("#cs-save")
    expect(page.locator("#cs-msg")).to_have_text("Saved for HB9XYZ.")
    expect(page.locator("#cs-table")).to_contain_text("polish test")


def test_calls_with_a_slash_open(page):  # noqa: F811
    """F/HB9XYZ on the page opens its own history, whole on the way there. A
    made-up "call" cannot turn the request into one for another address."""
    odd = "F/../../status"
    heard = {"first": 1.0, "last": 1.0, "count": 1, "sources": ["wspr"], "stations": []}
    calls = [{"call": c, "base": c, "ham": True, "note": "", "star": False} | heard
             for c in ("F/HB9XYZ", odd)]  # fmt: skip
    table = {"calls": calls, "others": 0, "countries": 1, "wspr_log": None, "store": True}
    page.route("**/api/callsigns?*", lambda route: route.fulfill(json=table))
    log_in(page)
    go(page, "ham")
    show(page, "#cs-table")
    row = page.locator("#cs-table tr[data-call='F/HB9XYZ']")
    with page.expect_response("**/api/callsigns/F/HB9XYZ?window=30d") as answer:
        row.locator("button.cs-call").click()
    assert answer.value.status == 200
    expect(page.locator("#cs-detail h3")).to_contain_text("F/HB9XYZ France (licence CH)")
    page.fill("#cs-note", "on holiday")
    page.click("#cs-save")
    expect(page.locator("#cs-msg")).to_have_text("Saved for F/HB9XYZ.")
    with page.expect_request("**/api/callsigns/F%2F..%2F..%2Fstatus?window=30d"):
        page.locator(f"#cs-table tr[data-call='{odd}'] button.cs-call").click()
    expect(page.locator("#cs-detail h3")).to_contain_text("F/../../STATUS")


def test_rescan_and_schedule_feedback(server):  # noqa: F811
    def broken(route):
        route.fulfill(
            status=500, content_type="application/json", body='{"detail": "scheduler down"}'
        )

    with browser_page(server, allowed=("status of 500",)) as pg:
        log_in(pg)
        expect(pg.locator("#live")).to_have_text("live", timeout=15000)
        pg.click("#rescan")
        expect(pg.locator("#notice")).to_contain_text(
            "Rescanned: 6 of 6 receivers present", timeout=10000
        )
        # The schedule panel shows why it has nothing instead of failing silently.
        pg.route("**/api/schedule", broken)
        pg.reload()
        expect(pg.locator("#live")).to_have_text("live", timeout=15000)
        show(pg, "#sch-info")
        expect(pg.locator("#sch-msg")).to_have_text(
            "Could not load the schedule: scheduler down", timeout=15000
        )
        expect(pg.locator("#sch-msg")).to_have_class(re.compile("err"))
