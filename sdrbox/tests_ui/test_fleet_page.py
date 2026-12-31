"""The Fleet page (static/fleet.js) in a real browser, against the made-up
fleet of `sdrbox serve --simulate demo` (sdrbox/fleetdemo.py)."""

import contextlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml
from test_dashboard import EXAMPLE, expect, free_port, playwright, show

NASTY = "<img src=x onerror=window.HACKED=1>\"'&"


@pytest.fixture(scope="module")
def fleet_server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("fleet")
    data = yaml.safe_load(EXAMPLE.read_text())
    for schedule in data["schedules"].values():
        schedule["enabled"] = False
    data["satellites"] = {"tle_file": str(EXAMPLE.parents[1] / "tests" / "data" / "sats.tle")}
    stations = tmp / "stations.yaml"
    stations.write_text(yaml.safe_dump(data, sort_keys=False))
    port = free_port()
    places = {"--data-dir": "data", "--db": "messages.db", "--health-log": "health.log",
              "--survey-dir": "survey", "--rfmap-dir": "rfmap", "--backup-dir": "backups",
              "--fleet-key": "fleet.key", "--token-file": "no-token"}  # fmt: skip
    with (tmp / "server.log").open("w") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "sdrbox.cli", "--config", str(stations), "--simulate", "demo",
             "serve", "--port", str(port),
             *(x for k, v in places.items() for x in (k, str(tmp / v)))],
            stdout=log, stderr=subprocess.STDOUT,
        )  # fmt: skip
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(200):
            try:
                with urllib.request.urlopen(url + "/api/auth", timeout=1):
                    break
            except OSError:
                assert proc.poll() is None, (tmp / "server.log").read_text()[-4000:]
                time.sleep(0.1)
        yield {"url": url, "stations": stations}
    finally:
        proc.terminate()
        proc.wait(15)


@pytest.fixture
def open_fleet(fleet_server, request):
    """Opens the page; every script error fails the test."""
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        errors, pages = [], []

        def open_page(answer=None, **options):
            pg = browser.new_page(**options)
            pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
            pg.on("pageerror", lambda e: errors.append(str(e)))
            if answer is not None:
                pg.route("**/api/fleet", lambda r: r.fulfill(json=answer))
            pg.goto(fleet_server["url"] + "/fleet")
            pages.append(pg)
            return pg

        yield open_page
        # Kept for the CI artifact when a test fails. A busy computer may not manage it in time:
        # what the test found counts.
        with contextlib.suppress(playwright.Error):
            pages[-1].screenshot(
                path=f"/tmp/sdrbox-ui-{request.node.name}.png", full_page=True, timeout=10_000
            )
        browser.close()
        assert errors == []


def box(page, name):
    return page.locator(f'.fl-box[data-box="{name}"]')


def answer_of(server):
    with urllib.request.urlopen(server["url"] + "/api/fleet", timeout=5) as r:
        return json.load(r)


def test_boxes_stations_and_decodes(open_fleet):
    page = open_fleet()
    expect(page.locator('#pages a[data-page="fleet"]')).to_have_attribute("aria-current", "page")
    expect(page.locator(".fl-box")).to_have_count(4, timeout=15000)
    expect(page.locator(".fl-box").first).to_contain_text("this box")
    expect(page.locator("#fl-sum")).to_contain_text("3 of 4 boxes up")
    expect(box(page, "attic")).to_contain_text("Raspberry Pi 4")
    expect(box(page, "attic")).to_contain_text("may start and stop")
    expect(box(page, "garden")).to_contain_text("rtl-ais missing")
    expect(box(page, "garden")).to_contain_text("look only")
    expect(box(page, "clubhouse")).to_contain_text("no route to host")
    link = box(page, "attic").locator("a", has_text="Open")
    expect(link).to_have_attribute("href", "https://attic-pi.example:8080")
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    heard = page.locator("#fl-heard")
    expect(heard).to_contain_text("attic")
    expect(heard).to_contain_text("N0CALL-9")

    # One box, and its stopped stations only when asked for.
    rows = page.locator("#fl-stations tr:has(td)")
    page.select_option("#fl-pick", label="attic")
    expect(rows).to_have_count(2)
    expect(page.locator("#fl-hidden")).to_have_text("1 stopped station not shown.")
    page.check("#fl-all")
    expect(rows).to_have_count(3)
    # Start and Stop reach the box, and the choice of the box stays.
    row = rows.filter(has_text="sensors")
    row.get_by_role("button", name="Stop").click()
    expect(row.locator(".st-state")).to_have_text("stopped", timeout=10000)
    expect(page.locator("#fl-pick")).to_have_value("box:attic")
    row.get_by_role("button", name="Start").click()
    expect(row.locator(".st-state")).to_have_text("running", timeout=10000)
    expect(page.locator("#fl-act-err")).to_have_text("")
    # A box that may only be looked at.
    page.select_option("#fl-pick", label="garden")
    expect(rows).to_have_count(2)
    for button in rows.get_by_role("button").all():
        expect(button).to_be_disabled()
    expect(rows.filter(has_text="ais-catcher")).to_contain_text("not plugged in")


def test_this_box_starts_and_stops_its_own(open_fleet):
    page = open_fleet()
    page.select_option("#fl-pick", index=1)
    page.check("#fl-all")
    row = page.locator("#fl-stations tr", has=page.locator("b", has_text="explore"))
    row.get_by_role("button", name="Stop").click()
    expect(row.locator(".st-state")).to_contain_text("stopped", timeout=10000)
    row.get_by_role("button", name="Start").click()
    expect(row.locator(".st-state")).to_contain_text("ready", timeout=10000)


def test_a_start_says_what_it_ended(open_fleet, fleet_server):
    """Seen between two real boxes: a network watch ended, and the page kept quiet about it."""
    page = open_fleet()
    expect(page.locator(".fl-box")).to_have_count(4, timeout=15000)
    answer = answer_of(fleet_server)
    attic = next(b for b in answer["boxes"] if b["name"] == "attic")["report"]["stations"]
    watch = {**attic[0], "name": "netwatch@airspy", "device": "airspy", "state": "running"}
    shared = next(s for s in attic if s["name"] == "airspy-shared")
    attic.append(watch)

    def start(route):
        shared["state"], watch["state"] = "held", "stopped"
        route.fulfill(json={})

    page.route("**/api/fleet", lambda r: r.fulfill(json=answer))
    page.route("**/api/fleet/boxes/attic/stations/airspy-shared/start", start)
    page.select_option("#fl-pick", label="attic")
    page.check("#fl-all")
    row = page.locator("#fl-stations tr", has=page.locator("b", has_text="airspy-shared"))
    expect(page.locator("#fl-stations")).to_contain_text("netwatch@airspy", timeout=10000)
    row.get_by_role("button", name="Start").click()
    expect(row.locator(".st-state")).to_have_text("ready")
    expect(page.locator("#fl-act-note")).to_contain_text(
        "netwatch@airspy ended, because airspy-shared needs airspy"
    )


def test_a_box_that_records_for_tdoa(open_fleet, fleet_server):
    answer = answer_of(fleet_server)
    boxes = {b["name"]: b for b in answer["boxes"]}
    boxes["attic"]["report"]["record"] = True
    boxes["clubhouse"].update(state="records", message="It records for TDOA runs.", report=None)
    page = open_fleet(answer)
    expect(box(page, "attic")).to_contain_text("records for TDOA")
    expect(box(page, "garden")).not_to_contain_text("records for TDOA")
    only = box(page, "clubhouse")
    expect(only).to_contain_text("TDOA recordings only")
    expect(only).not_to_contain_text("Never answered")


def test_a_box_with_an_older_version_says_so(open_fleet, fleet_server):
    answer = answer_of(fleet_server)
    for b in answer["boxes"]:
        assert b["version"] is None  # the demo's boxes run what this one runs
    answer["boxes"][1].update(version="older")
    answer["boxes"][1]["report"]["version"] = "0.1.0"
    page = open_fleet(answer)
    expect(box(page, answer["boxes"][1]["name"])).to_contain_text("Older than this box")
    expect(page.locator(".fl-box", has_text="Older than")).to_have_count(1)


def test_what_is_planned_on_all_boxes(open_fleet, fleet_server):
    answer = answer_of(fleet_server)
    here, attic, garden = answer["boxes"][:3]
    assert attic["report"]["plan"] and here["report"]["plan"] == []
    now = answer["now"]
    run = {"radio": "airspy", "title": "airband-hour", "station": "airband", "status": "planned",
           "start": now + 3600, "end": now + 7200, "booked": False}  # fmt: skip
    here["report"]["plan"] = [run, {**run, "title": "over", "start": now - 60, "end": now - 1}]
    garden["report"]["plan"] = None
    page = open_fleet(answer)
    show(page, "#p-fleet-plan")
    expect(page.locator("#fl-plan .fl-lane")).to_have_count(3)  # one here, two in the attic
    expect(page.locator("#fl-plan")).to_contain_text("METEOR-M2 4 (meteor)")
    expect(page.locator("#fl-plan")).to_contain_text("left out")
    expect(page.locator("#fl-plan .fl-lane-head").first).to_contain_text(here["name"])
    expect(page.locator("#fl-plan")).to_contain_text("airband-hour (airband)")
    expect(page.locator("#fl-plan")).not_to_contain_text("over")
    expect(page.locator("#fl-plan-note")).to_contain_text(f"Not known of {garden['name']}")
    page.get_by_text("As a list").click()
    expect(page.locator("#fl-plan-table tr")).to_have_count(6)
    seg = page.locator("#fl-plan .fl-seg").first
    lane = seg.locator("xpath=..").bounding_box()
    assert 0 < seg.bounding_box()["x"] - lane["x"] < lane["width"]


def test_the_map_shows_what_the_other_boxes_heard(open_fleet, fleet_server):
    page = open_fleet()
    page.goto(fleet_server["url"] + "/map")
    rows = page.locator("#list-body")
    expect(rows).to_contain_text("DEMO41", timeout=20000)
    expect(rows.locator("tr", has_text="N0CALL-9")).to_contain_text("garden")
    rows.locator("tr", has_text="DEMO41").click()
    expect(page.locator("#detail")).to_contain_text("attic: adsb")
    toggle = page.get_by_label("Heard by the other boxes (Fleet)")
    toggle.uncheck()
    expect(rows).not_to_contain_text("DEMO41")
    expect(rows).to_contain_text("HB9DMO-9")  # this box's own stay
    page.reload()
    expect(rows).to_contain_text("HB9DMO-9")
    expect(toggle).not_to_be_checked()
    expect(rows).not_to_contain_text("DEMO41")


def test_what_another_box_says_is_only_text(open_fleet, fleet_server):
    answer = answer_of(fleet_server)
    b = next(b for b in answer["boxes"] if b["name"] == "garden")
    b.update(name=NASTY, state="late", message=NASTY, url="https://h/" + NASTY, offset_s=-90)
    b["report"].update(version=NASTY, control=True, board={"key": "pc", "model": NASTY})
    b["report"]["radios"][1].update(name=NASTY, problem=NASTY)
    b["report"]["stations"][0].update(name=NASTY, device=NASTY, what=NASTY, error=NASTY)
    b["report"]["health"]["problems"][0].update(device=NASTY, check=NASTY, detail=NASTY)
    b["report"]["plan"] = [{"radio": NASTY, "title": NASTY, "station": NASTY, "status": "planned",
                            "start": answer["now"], "end": answer["now"] + 60, "booked": True}]  # fmt: skip
    answer["heard"] = [{"box": NASTY, "station": NASTY, "received": 1.0, "kind": NASTY,
                        "ident": NASTY, "label": NASTY, "text": NASTY}]  # fmt: skip
    page = open_fleet(answer)
    card = page.locator(".fl-box", has_text="onerror")
    expect(card).to_contain_text(NASTY)
    expect(card).to_contain_text("90.0 s behind")
    expect(card).to_have_attribute("data-old", "")
    expect(page.locator("#fl-stations")).to_contain_text(NASTY)
    expect(page.locator("#fl-heard")).to_contain_text(NASTY)
    show(page, "#p-fleet-plan")
    expect(page.locator("#fl-plan .fl-lane-head", has_text="onerror")).to_contain_text(NASTY)
    assert page.locator("main img").count() == 0
    assert page.evaluate("window.HACKED") is None
    # It does not answer now: nothing to press.
    late = page.locator("#fl-stations tr", has_text="onerror").get_by_role("button")
    expect(late.first).to_be_disabled()


def test_the_messages_of_another_box_are_kept_shown_and_filtered(open_fleet, fleet_server):
    page = open_fleet()
    attic = box(page, "attic")
    expect(box(page, "garden")).to_contain_text("message log not shared", timeout=15000)
    expect(attic).not_to_contain_text("kept here")
    page.goto(fleet_server["url"] + "/decode")
    pick = page.locator("#msg-box")
    expect(page.locator("#msg-total")).to_contain_text("Showing", timeout=15000)
    expect(pick).to_be_hidden()  # no other box: nothing to choose

    page.goto(fleet_server["url"] + "/fleet")
    attic.get_by_role("button", name="Keep its messages").click()
    expect(attic).to_contain_text("messages kept here", timeout=15000)
    expect(attic.get_by_role("button", name="Stop keeping its messages")).to_be_enabled()

    page.goto(fleet_server["url"] + "/decode")
    expect(pick).to_be_visible(timeout=15000)
    expect(pick.locator("option")).to_have_text(["All boxes", "This box", "attic"])
    expect(pick).to_have_value("*")
    rows = page.locator("#msg-table tr:has(td)")
    pick.select_option("attic")
    expect(rows.filter(has_text="Demo-TH 71").first).to_contain_text("attic")
    expect(rows.locator("td:nth-child(2) .tag:first-child", has_text="attic")).to_have_count(100)
    expect(page.locator("#msg-csv")).to_have_attribute("href", re.compile("[?&]box=attic"))
    page.locator("#msg-q").fill("rain")
    expect(rows.first).to_contain_text("Demo-Rain 5")
    expect(rows.filter(has_text="Demo-TH")).to_have_count(0)
    page.locator("#msg-clear").click()
    pick.select_option(label="This box")
    expect(rows.locator(".tag", has_text="attic")).to_have_count(0)
    expect(page.locator("#msg-csv")).not_to_have_attribute("href", re.compile("box="))
    # What the page draws every second leaves the choice alone.
    page.wait_for_timeout(2500)
    expect(pick).to_have_value("")

    page.goto(fleet_server["url"] + "/fleet")
    attic.get_by_role("button", name="Stop keeping its messages").click()
    expect(attic).to_contain_text("kept here, no new ones", timeout=15000)


def test_why_no_messages_come_is_said_beside_the_box(open_fleet, fleet_server):
    answer = answer_of(fleet_server)
    boxes = {b["name"]: b for b in answer["boxes"]}
    log = {"keep": True, "message": "", "behind": 0, "left_out": 0, "count": 0, "last": None}
    boxes["attic"]["messages"] = {
        **log,
        "state": "behind",
        "behind": 740,
        "count": 1,
        "left_out": 2,
    }
    boxes["garden"]["messages"] = {**log, "state": "error", "message": NASTY}
    boxes["clubhouse"].update(state="up", report={**boxes["garden"]["report"], "messages": None},
                              messages={**log, "keep": False, "state": "off"})  # fmt: skip
    answer["fixed"] = "changes are off"
    page = open_fleet(answer)
    attic = box(page, "attic")
    expect(attic).to_contain_text("1 message kept here · catching up, 740 to come · 2 left out")
    expect(attic.locator("button[data-keep]")).to_be_disabled()
    expect(attic.locator("button[data-keep]")).to_have_attribute("title", re.compile("changes are"))
    expect(box(page, "garden")).to_contain_text("Messages: " + NASTY)
    expect(box(page, "clubhouse")).to_contain_text("cannot hand out its message log")
    assert page.locator("main img").count() == 0 and page.evaluate("window.HACKED") is None


def test_the_name_of_a_box_is_only_text_in_the_message_log(open_fleet, fleet_server):
    page = open_fleet()
    item = {"id": 1, "time": 1.8e9, "iso": "", "station": NASTY, "kind": NASTY, "ident": NASTY,
            "label": NASTY, "run": None, "data": {"x": NASTY}, "box": NASTY}  # fmt: skip
    page.route("**/api/messages?*", lambda r: r.fulfill(json={"total": 1, "items": [item]}))

    def status(route):
        found = route.fetch().json()
        route.fulfill(json={**found, "store": {**found["store"], "boxes": {NASTY: 1}}})

    page.add_init_script("delete window.EventSource")  # the page then asks for its status
    page.route("**/api/status*", status)
    page.goto(fleet_server["url"] + "/decode")
    expect(page.locator("#msg-table")).to_contain_text(NASTY, timeout=15000)
    expect(page.locator("#msg-box option")).to_have_text(["All boxes", "This box", NASTY])
    assert (
        page.locator("main img:not(#sp-img)").count() == 0
        and page.evaluate("window.HACKED") is None
    )


def test_windows_needs_no_sudo(open_fleet):
    """The commands on the page are the ones that work on that computer."""
    page = open_fleet()

    def all_windows(route):
        found = route.fetch().json()
        for box in found["boxes"]:
            box["report"] = {**(box["report"] or {}), "windows": True} if box["report"] else None
        route.fulfill(json=found)

    expect(page.locator("#p-fleet-add")).to_contain_text("On this box: sudo sdrbox fleet join")
    page.route("**/api/fleet", all_windows)
    page.goto(page.url)
    expect(page.locator("#p-fleet-add")).to_contain_text("On this box:")
    expect(page.locator(".fl-sudo:visible")).to_have_count(0)
    assert page.locator("#fl-boxes [title*=sudo], #fl-stations [title*=sudo]").count() == 0


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_phone_shows_everything_without_scrolling_sideways(open_fleet, scheme):
    page = open_fleet(viewport={"width": 360, "height": 740}, color_scheme=scheme)
    expect(page.locator(".fl-box")).to_have_count(4, timeout=15000)
    show(page, "#fl-stations")
    expect(page.locator("#fl-stations .st-act button").first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    for part in ("#fl-boxes", "#fl-stations"):
        assert page.evaluate("(s) => { const e = document.querySelector(s); return e.scrollWidth - e.clientWidth; }", part) <= 1  # fmt: skip


# Last: it changes the stations file for good.
def test_a_box_added_while_the_page_is_open(open_fleet, fleet_server):
    page = open_fleet()
    expect(box(page, "attic")).to_be_visible(timeout=15000)
    with fleet_server["stations"].open("a") as fh:
        fh.write("\nremotes:\n  barn: {host: 127.0.0.1}\n")
    expect(box(page, "barn")).to_contain_text("not paired", timeout=15000)
    expect(page.locator(".fl-box")).to_have_count(2)  # the made-up ones are gone
    show(page, "#p-fleet-add")
    expect(page.locator("#p-fleet-add")).to_contain_text("sudo sdrbox fleet join")
