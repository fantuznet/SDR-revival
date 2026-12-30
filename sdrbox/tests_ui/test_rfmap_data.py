"""RF map: the official registers and the WiFi numbers, from the panel."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import json
import shutil
import subprocess
import sys
import time

import pytest
from test_dashboard import (  # noqa: F401
    FIXTURES,
    expect,
    go,
    hover_centre,
    log_in,
    page,
    server,
    show,
)
from test_dashboard_polish import browser_page

SITE = {
    "id": "ch-broadcast",
    "sites": 1,
    "emitters": [
        {"kind": "dab", "lat": 47.37, "lon": 8.54, "name": "Hill <1>", "eirp_dbm": 62.0,
         "bands": [[221.28e6, 222.82e6]], "info": "11C"},
    ],
}  # fmt: skip


@pytest.fixture
def rf(page, server):
    folder = server["stations"].parent / "rfmap"
    shutil.rmtree(folder, ignore_errors=True)
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    expect(page.locator("#rm-data-text")).to_contain_text("No open data", timeout=30000)
    yield page
    page.unroute_all(behavior="ignoreErrors")
    shutil.rmtree(folder, ignore_errors=True)


def test_official_register_for_this_country_only(rf, server):
    folder = server["stations"].parent / "rfmap"
    asked = []

    def download(route):
        # Only the download from opendata.swiss is a stand-in.
        asked.append(route.request.post_data_json)
        folder.mkdir(exist_ok=True)
        (folder / "register_ch-broadcast.json").write_text(
            json.dumps({"time": time.time(), **SITE})
        )
        got = {"id": "ch-broadcast", "sites": 1, "emitters": 1}
        route.fulfill(json={"register": got, "registers": [], "areas": [], "imports": {}})

    rf.route("**/api/rfmap/register", download)
    offered = rf.locator("#rm-registers")
    expect(offered).to_contain_text("OFCOM")
    expect(offered.locator("button[data-register]")).to_have_count(2)
    assert asked == []  # offered, never fetched on its own
    offered.locator("button[data-register=ch-broadcast]").click()
    expect(offered).to_contain_text("1 site, got today", timeout=20000)
    assert asked == [{"id": "ch-broadcast"}]
    expect(rf.locator("#rm-attrib")).to_contain_text("OFCOM")
    # The transmitter names itself; what the register says is text, not markup.
    rf.select_option("#rm-map", "off")
    rf.fill("#rm-freq", "222M")
    rf.press("#rm-freq", "Enter")
    expect(rf.locator("#rm-summary")).to_contain_text("222 MHz", timeout=20000)
    for name in ("#rm-overlay", "#rm-ham-show"):
        rf.evaluate("s => { const c = document.querySelector(s); if (c.checked) c.click(); }", name)
    rf.evaluate("document.querySelector('#rm-overlay').click()")
    rf.click("#rm-zin")
    # The box stands on the same spot: aim at the triangle beside its cross.
    rf.route("**/api/location", lambda r: r.fulfill(json={"stations": []}))
    rf.click("#rm-go")
    rf.wait_for_function("() => !document.getElementById('rm-go').disabled")
    hover_centre(rf, "#rm-canvas")
    tip = rf.locator("#rm-tip")
    expect(tip).to_contain_text("Hill <1>")
    expect(tip).to_contain_text("DAB+ · 11C · about 62 dBm EIRP · in this band")
    # Forgotten, it is offered again.
    offered.locator("button[data-forget=ch-broadcast]").click()
    expect(offered).not_to_contain_text("1 site", timeout=20000)
    assert not (folder / "register_ch-broadcast.json").exists()


def test_registers_are_not_offered_abroad(rf):
    expect(rf.locator("#rm-registers button")).to_have_count(2)
    rf.click("#rm-locate")
    rf.fill("#rm-goto", "52.52, 13.40")
    rf.press("#rm-goto", "Enter")
    rf.click("#rm-spot-go")
    expect(rf.locator("#rm-spot")).to_contain_text("52.52")
    expect(rf.locator("#rm-registers button")).to_have_count(0, timeout=20000)


def test_a_simulated_box_has_no_card_to_count_with(rf):
    rf.click("#rm-wifi summary")
    expect(rf.locator("#rm-wifi-card")).to_contain_text(
        "cannot count: this box is simulated", timeout=15000
    )
    expect(rf.locator("#rm-wifi-go")).to_be_disabled()


def test_count_wifi_with_the_boxs_own_card(rf, server):
    """The card is a stand-in; the count goes through the real store and model."""

    def card(route):
        if route.request.method == "GET":
            return route.fulfill(json={"available": True, "why": None})
        body = route.request.post_data_json
        at = {"lat": body.get("lat", 47.37), "lon": body.get("lon", 8.54), "source": "box"}
        run = subprocess.run(
            [sys.executable, "-m", "sdrdsp.panel", "rfmap-wifi-count", "--lat", str(at["lat"]),
             "--lon", str(at["lon"]), "--count", "31", "--dir", str(server["stations"].parent / "rfmap")],
            cwd=FIXTURES.parents[1], capture_output=True, text=True, check=True,
        )  # fmt: skip
        return route.fulfill(
            json={**json.loads(run.stdout), "heard": 31, "fresh": False, "position": at, "bands": ["2.4"]}
        )  # fmt: skip

    rf.route("**/api/rfmap/wifi", card)
    rf.click("#rm-wifi summary")
    count = rf.locator("#rm-wifi-go")
    expect(count).to_be_enabled(timeout=15000)
    count.click()
    status = rf.locator("#rm-wifi-status")
    expect(status).to_contain_text("31 networks heard at 47.37000, 8.54000", timeout=20000)
    expect(status).to_contain_text("last list, some minutes old")
    expect(status).to_contain_text(
        "hears 2.4 GHz only: networks that only use 5 or 6 GHz are missing"
    )
    expect(rf.locator("#rm-wifi-basis")).to_contain_text("counted in 1 place", timeout=20000)
    rf.select_option("#rm-layer", "wifi_counted")
    expect(rf.locator("#rm-legend")).to_contain_text("counted places only")
    rf.uncheck("#rm-overlay")
    hover_centre(rf, "#rm-canvas")
    expect(rf.locator("#rm-tip")).to_contain_text("(counted)")
    # Where the box is can also be clicked.
    rf.select_option("#rm-wifi-where", "click")
    count.click()
    expect(status).to_contain_text("Click the map where the box is")
    rf.locator("#rm-canvas").click(position={"x": 120, "y": 140})
    expect(rf.locator("#rm-wifi-basis")).to_contain_text("counted in 2 places", timeout=20000)
    # And taken back.
    rf.click("#rm-areas-open")
    expect(rf.locator("#rm-areas")).to_contain_text("2 WiFi counts")
    rf.locator("#rm-areas button[data-forget=wifi]").click()
    expect(rf.locator("#rm-wifi-basis")).not_to_contain_text("counted", timeout=20000)


def test_ask_wigle_with_an_account(rf):
    """WiGLE itself is a stand-in: what the page sends, says and never keeps."""
    sent, state = [], {"saved": False, "error": "WiGLE's daily allowance is used up"}

    def wigle(route):
        method = route.request.method
        if method == "GET":
            return route.fulfill(json={"saved": state["saved"]})
        if method == "DELETE":
            state["saved"] = False
            return route.fulfill(json={"removed": True, "saved": False})
        sent.append(route.request.post_data_json)
        state["saved"] = True
        got = {"wanted": 25, "tiles": 6, "asked": 6, "networks": 1234, "error": state["error"]}
        return route.fulfill(json={"wigle": got, "areas": [], "imports": {}, "registers": []})

    rf.route("**/api/rfmap/wigle", wigle)
    rf.click("#rm-wifi summary")
    ask, token = rf.locator("#rm-wigle-go"), rf.locator("#rm-wigle-token")
    expect(ask).to_be_enabled(timeout=15000)
    ask.click()
    expect(rf.locator("#rm-wifi-err")).to_contain_text("API name and token")
    assert sent == []
    rf.fill("#rm-wigle-name", "AID0123")
    token.fill("not-a-real-token")
    expect(token).to_have_attribute("type", "password")
    rf.check("#rm-wigle-keep")
    ask.click()
    status = rf.locator("#rm-wifi-status")
    expect(status).to_contain_text("1234 networks in 6 of 25 squares", timeout=20000)
    expect(rf.locator("#rm-wifi-err")).to_contain_text("daily allowance")
    assert sent == [
        {"lat": 47.37, "lon": 8.54, "radius": "15k", "name": "AID0123",
         "token": "not-a-real-token", "remember": True}
    ]  # fmt: skip
    # Kept on the box: the page forgets the token and stops asking for it.
    expect(token).to_have_value("")
    expect(rf.locator("#rm-wigle-account")).to_be_hidden()
    # A box without a WiFi card says so beside the answer, not over it.
    expect(rf.locator("#rm-wifi")).to_contain_text("no WiFi card")
    expect(status).to_contain_text("1234 networks in 6 of 25 squares")
    state["error"] = None
    ask.click()
    expect(rf.locator("#rm-wifi-err")).to_have_text("", timeout=20000)
    assert sent[1] == {"lat": 47.37, "lon": 8.54, "radius": "15k"}
    rf.click("#rm-wigle-forget")
    expect(rf.locator("#rm-wigle-account")).to_be_visible()
    assert (
        rf.evaluate("JSON.stringify(localStorage) + JSON.stringify(sessionStorage)").count(
            "not-a-real"
        )
        == 0
    )


def test_sections_stay_as_they_were_left(rf):
    display = rf.locator("#rm-sec-display")
    expect(display).to_have_attribute("open", "")
    rf.click("#rm-sec-display > summary")
    rf.click("#rm-wifi > summary")
    rf.reload()
    show(rf, "#rm-card")
    expect(rf.locator("#rm-wifi")).to_have_attribute("open", "")
    expect(rf.locator("#rm-overlay")).to_be_hidden()
    rf.click("#rm-sec-display > summary")
    expect(rf.locator("#rm-overlay")).to_be_visible()


def test_says_when_the_calculation_was_stopped_elsewhere(server):
    with browser_page(server, allowed=("status of 499",)) as pg:
        log_in(pg)
        go(pg, "spectrum")
        show(pg, "#rm-card")
        expect(pg.locator("#rm-data-text")).to_contain_text("No open data", timeout=30000)
        pg.route("**/api/rfmap?*", lambda r: r.fulfill(status=499, json={"detail": "cancelled"}))
        pg.locator("#rm-go").click()
        expect(pg.locator("#rm-card")).to_contain_text("Stopped from another page")
        expect(pg.locator("#rm-card")).to_contain_text("press Show")


def test_a_register_that_a_person_downloads_opens_the_import(rf, server):
    folder = server["stations"].parent / "rfmap"
    folder.mkdir(exist_ok=True)
    british = {**SITE, "id": "gb-radio", "time": time.time()}
    (folder / "register_gb-radio.json").write_text(
        json.dumps({k: british[k] for k in ("id", "time", "sites", "emitters")})
    )
    rf.reload()
    show(rf, "#rm-card")
    button = rf.locator("#rm-registers button[data-by-hand=ofcom]")
    expect(button).to_have_count(1, timeout=30000)
    expect(rf.locator("#rm-registers button[data-register=gb-radio]")).to_have_count(0)
    expect(rf.locator("#rm-import")).to_be_hidden()
    button.click()
    expect(rf.locator("#rm-import-kind")).to_have_value("ofcom")
    expect(rf.locator("#rm-import-file")).to_be_focused()
