"""The map's layer of fixed DMR and TETRA stations: what the key and the box beside one say."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import os

from test_dashboard import expect, log_in, page, server  # noqa: F401

NOW = {"level_db": None, "read_share": None, "load": None, "last": None, "radios": 0}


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
    page.route("**/api/map/digital", lambda r: r.fulfill(json=answer))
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
    page.route("**/api/map/digital", held.append)
    page.goto(server["url"] + "/map")
    page.wait_for_function("() => window.sdrmap?.state().counts.sats > 0")
    expect(page.locator("#digital-key")).to_have_text("loading…")
    answer = {"placed": [station("DEMO-1", 46.5, 7.0, "heard")], "unplaced": [],
              "counts": {"placed": 1, "unplaced": 0}, "within_km": 200}  # fmt: skip
    held[0].fulfill(json=answer)
    expect(page.locator(".lyr", has=page.locator('[data-layer="digital"]'))).to_contain_text("1")
