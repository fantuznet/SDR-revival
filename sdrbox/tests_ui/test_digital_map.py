"""The map's layer of fixed DMR and TETRA stations: what the key and the box beside one say."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import os
import time

from test_dashboard import expect, log_in, page, server  # noqa: F401

NOW = {"level_db": None, "read_share": None, "load": None, "last": None, "radios": 0}
NOW["missed"] = False


def station(name, lat, lon, state, **reception):
    return {
        "system": "dmr", "hz": 438_500_000, "name": name, "site": None, "code": 1, "credit": None,
        "lat": lat, "lon": lon, "reception": {**NOW, "state": state, "one_of": None, **reception},
    }  # fmt: skip


def test_stations_of_the_register_and_channels_without_a_place(page, server):
    log_in(page)
    heard = {"level_db": -41.5, "read_share": 0.9, "load": 0.25, "one_of": 2}
    answer = {
        "placed": [
            station("<b>DEMO-1</b>", 46.5, 7.0, "heard", **heard),
            station("DEMO-2", 46.5, 7.4, "not heard"),
        ],
        "unplaced": [{"system": "tetra", "hz": 420_112_500, "site": None,
                      "reception": {**NOW, "state": "heard"}, "reason": "no register entry"}],
        "counts": {"placed": 2, "unplaced": 1}, "within_km": 200, "netwatch": True, "home": None,
    }  # fmt: skip
    page.route("**/api/map/digital?*", lambda r: r.fulfill(json=answer))
    page.goto(server["url"] + "/map#46.5,7.0,9")
    key = page.locator("#digital-key")
    expect(key).to_contain_text("place unknown (heard, but no register has it): TETRA 420.1125")
    expect(key).to_contain_text("not heard")
    expect(page.locator(".lyr", has=page.locator('[data-layer="digital"]'))).to_contain_text("2")
    # The map opens with the first station in its middle.
    area = page.locator("canvas").first.bounding_box()
    tip = page.locator("#tip")
    page.mouse.move(area["x"] + area["width"] / 2, area["y"] + area["height"] / 2, steps=3)
    if folder := os.environ.get("SHOTS"):
        page.screenshot(path=f"{folder}/digital.png")
    expect(tip).to_contain_text("<b>DEMO-1</b> DMR 438.5000 MHz · CC 1")
    expect(tip).to_contain_text("this one or another of 2 on the frequency), -41.5 dB, 90 % read")
    page.locator('[data-layer="digital"]').uncheck()
    expect(key).to_have_count(0)


def test_no_other_layer_waits_for_the_digital_stations(page, server):
    """Their answer is the slowest; the satellites came only after it."""
    log_in(page)
    held = []
    page.route("**/api/map/digital?*", held.append)
    page.goto(server["url"] + "/map")
    page.wait_for_function("() => window.sdrmap?.state().counts.sats > 0")
    expect(page.locator("#digital-key")).to_have_text("loading…")
    answer = {"placed": [station("DEMO-1", 46.5, 7.0, "heard")], "unplaced": [],
              "counts": {"placed": 1, "unplaced": 0}, "within_km": 200}  # fmt: skip
    held[0].fulfill(json=answer)
    expect(page.locator(".lyr", has=page.locator('[data-layer="digital"]'))).to_contain_text("1")


def test_a_station_last_heard_hours_ago_is_not_heard_now(page, server):
    """The layer reached back 24 hours, whatever the page showed, and called all of it "now"."""
    log_in(page)
    asked = []

    def answer(route):
        hours = float(route.request.url.split("hours=")[1])
        asked.append(hours)
        ago = {"last": time.time() - 21 * 3600, "level_db": 13.5, "missed": True}
        placed = [station("DEMO-1", 46.5, 7.0, "heard earlier", **ago)] if hours > 21 else []
        channel = {"system": "tetra", "hz": 420_112_500, "site": None, "reason": "no register entry",
                   "reception": {**NOW, "state": "heard earlier", **ago}}  # fmt: skip
        route.fulfill(json={
            "placed": placed or [station("DEMO-1", 46.5, 7.0, "not heard", missed=True)],
            "unplaced": [channel] if placed else [], "counts": {"placed": 1, "unplaced": 0},
            "within_km": 200, "netwatch": True, "running": bool(placed), "hours": hours,
        })  # fmt: skip

    page.route("**/api/map/digital?*", answer)
    page.goto(server["url"] + "/map#46.5,7.0,9")
    key, tip = page.locator("#digital-key"), page.locator("#tip")
    expect(key).to_contain_text("not heard, last hour")
    expect(key).to_contain_text("No network watch is running")
    page.locator("#window").select_option("86400")
    expect(key).to_contain_text("heard earlier, last 24 hours")
    expect(key).not_to_contain_text("No network watch")
    expect(key).to_contain_text("TETRA 420.1125 (21 h ago)")
    area = page.locator("canvas").first.bounding_box()
    page.mouse.move(area["x"] + area["width"] / 2, area["y"] + area["height"] / 2, steps=3)
    expect(tip).to_contain_text("heard 21 h ago, 13.5 dB")
    expect(tip).to_contain_text("A radio has listened there since and heard nothing.")
    if folder := os.environ.get("SHOTS"):
        page.screenshot(path=f"{folder}/digital-earlier.png")
    assert set(asked) == {1.0, 24.0}


def test_an_answer_for_another_time_is_not_shown(page, server):
    log_in(page)
    held = []
    page.route("**/api/map/digital?*", held.append)
    page.goto(server["url"] + "/map#46.5,7.0,9")
    key = page.locator("#digital-key")
    expect(key).to_have_text("loading…")
    page.locator("#window").select_option("900")
    page.wait_for_timeout(300)
    assert [r.request.url.split("hours=")[1] for r in held] == ["1", "0.25"]
    empty = {"unplaced": [], "counts": {"placed": 1, "unplaced": 0}, "within_km": 200}
    held[1].fulfill(json={"placed": [station("NEW", 46.5, 7.0, "not listened")], **empty})
    expect(key).to_contain_text("not listened, last 15 min")
    held[0].fulfill(json={"placed": [station("OLD", 46.5, 7.0, "heard")], **empty})
    page.wait_for_timeout(300)
    expect(key).to_contain_text("not listened, last 15 min")
