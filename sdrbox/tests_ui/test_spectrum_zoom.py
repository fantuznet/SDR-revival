"""Live spectrum: a closer look at part of the span, on the real page."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import re

import pytest
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401

VIEW = "() => sdrbox.spectrum.view()"
# The simulated band's beacon: 0.31 x rate under the centre.
BEACON = 144_800_000 - 0.31 * 2_400_000


@pytest.fixture
def live(page):
    log_in(page)
    go(page, "spectrum")
    expect(page.locator("#sp-source option[value='device:rtl-3']")).to_be_attached(timeout=15000)
    page.select_option("#sp-source", "device:rtl-3")
    page.click("#sp-go")
    expect(page.locator("#sp-info")).to_contain_text("simulated band", timeout=15000)
    page.wait_for_function("() => document.querySelector('#sp-meas').textContent.includes('floor')")
    page.locator("#sp-wf").scroll_into_view_if_needed()
    yield page
    page.click("#sp-stop")


def point(page, selector, fx, fy=0.5):
    box = page.locator(selector).bounding_box()
    return box["x"] + fx * box["width"], box["y"] + fy * box["height"]


def freq_at(page, fx):
    v = page.evaluate(VIEW)
    return v["low"] + fx * (v["high"] - v["low"])


def test_zoom_maths(page):
    """The window over the span: 0..1, never outside, never under a few bins."""
    log_in(page)
    go(page, "spectrum")
    page.wait_for_function("() => window.sdrbox?.spectrumMath?.zoom", timeout=15000)
    got = page.evaluate(
        """() => { const m = sdrbox.spectrumMath, all = {a: 0, b: 1};
          return [m.zoom(all, .5, .5, 1 / 64), m.zoom(all, .5, 0, 1 / 64), m.zoom({a: .25, b: .75}, .5, .2, 1 / 64),
            m.zoom({a: .5, b: .51}, .5, .5, 1 / 64), m.zoom({a: .9, b: 1}, 4, .5, 1 / 64), m.zoom({a: .2, b: .4}, 9, .5, 1 / 64),
            m.window(.8, .5), m.window(-.3, .5),
            m.pool(new Float32Array([1, 5, 2, 3, 9, 0, 0, 7]), 0, 1, 4).map((v) => +v),
            m.pool(new Float32Array([1, 5, 2, 3]), .25, .75, 4).map((v) => +v),
            m.ticks(144.2e6, 145.4e6, 6).map((f) => Math.round(f / 1e3))]; }"""
    )
    windows = [(w["a"], w["b"]) for w in got[:8]]
    want = [
        (0.25, 0.75),
        (0, 0.5),
        (0.3, 0.55),
        (0.497188, 0.512812),
        (0.6, 1),
        (0, 1),
        (0.5, 1),
        (0, 0.5),
    ]
    for have, w in zip(windows, want, strict=True):
        assert have == pytest.approx(w, abs=1e-5)
    # The strongest bin of each column survives: a carrier one bin wide does not vanish.
    assert list(got[8].values() if isinstance(got[8], dict) else got[8]) == [5, 3, 9, 7]
    assert list(got[9].values() if isinstance(got[9], dict) else got[9]) == [5, 5, 2, 2]
    assert got[10] == [144400, 144600, 144800, 145000, 145200]


def test_zoom_buttons_overview_and_marker(live):
    whole = live.evaluate(VIEW)
    assert whole["whole"] and whole["high"] - whole["low"] == pytest.approx(2_400_000)
    expect(live.locator("#sp-zfit")).to_be_disabled()
    # The strongest bin, then closer around it.
    live.select_option("#sp-mode", "4")
    live.click("#sp-pk")
    expect(live.locator("#sp-meas")).to_contain_text("M1 144.05")
    live.click("#sp-zmark")
    near = live.evaluate(VIEW)
    assert near["high"] - near["low"] == pytest.approx(2_400_000 / 8, rel=0.01)
    assert (near["high"] + near["low"]) / 2 == pytest.approx(BEACON, abs=5000)
    axis = live.locator("#sp-axis")
    expect(axis).to_contain_text("300 kHz of 2.4 MHz")
    expect(axis).to_contain_text("144.800 MHz")  # the centre the radio is tuned to
    live.click("#sp-zin")
    assert live.evaluate(VIEW)["high"] - live.evaluate(VIEW)["low"] == pytest.approx(
        150_000, rel=0.01
    )
    # A click still measures there, at the frequency the closer look shows.
    live.locator("#sp-trace").click(position={"x": 200, "y": 60}, modifiers=["Shift"])
    width = live.locator("#sp-trace").evaluate("e => e.clientWidth")
    want = freq_at(live, 200 / width) / 1e6
    text = live.locator("#sp-meas").inner_text()
    assert float(re.search(r"M2 ([\d.]+) MHz", text)[1]) == pytest.approx(want, abs=0.0035)
    # "Peak" looks at what is on screen only.
    live.click("#sp-zfit")
    assert live.evaluate(VIEW)["whole"]
    live.click("#sp-mclear")
    live.click("#sp-zin")
    live.click("#sp-pk")
    text = live.locator("#sp-meas").inner_text()
    v = live.evaluate(VIEW)
    assert v["low"] <= float(re.search(r"M1 ([\d.]+) MHz", text)[1]) * 1e6 <= v["high"]


def test_wheel_drag_and_keyboard(live):
    canvas = live.locator("#sp-wf")
    live.mouse.move(*point(live, "#sp-wf", 0.3))
    place, whole = freq_at(live, 0.3), live.evaluate(VIEW)
    top = live.evaluate("scrollY")
    live.mouse.wheel(0, 60)
    live.wait_for_function("t => scrollY !== t", arg=top)
    assert live.evaluate(VIEW) == whole  # the plain wheel scrolls the page
    canvas.scroll_into_view_if_needed()
    live.mouse.move(*point(live, "#sp-wf", 0.3))
    live.keyboard.down("Control")
    live.mouse.wheel(0, -240)
    live.wait_for_function("() => !sdrbox.spectrum.view().whole")
    live.keyboard.up("Control")
    assert freq_at(live, 0.3) == pytest.approx(place, abs=4000)
    # Drag moves the closer look and sets no marker.
    held = freq_at(live, 0.5)
    live.mouse.move(*point(live, "#sp-wf", 0.5))
    live.mouse.down()
    live.mouse.move(*point(live, "#sp-wf", 0.4), steps=4)
    live.mouse.up()
    assert freq_at(live, 0.4) == pytest.approx(held, abs=4000)
    expect(live.locator("#sp-meas")).not_to_contain_text("M1")
    # The same keys as the maps.
    trace = live.locator("#sp-trace")
    trace.focus()
    before = live.evaluate(VIEW)
    trace.press("ArrowRight")
    assert live.evaluate(VIEW)["low"] > before["low"]
    trace.press("Home")
    assert live.evaluate(VIEW)["whole"]


def test_pick_a_part_on_the_overview(live):
    """Drag across the overview to look closer there, then drag that window."""
    live.locator("#sp-over").scroll_into_view_if_needed()
    live.mouse.move(*point(live, "#sp-over", 0.1))
    live.mouse.down()
    live.mouse.move(*point(live, "#sp-over", 0.3), steps=4)
    live.mouse.up()
    v = live.evaluate(VIEW)
    assert (v["low"] - 143.6e6) / 2.4e6 == pytest.approx(0.1, abs=0.01)
    assert (v["high"] - 143.6e6) / 2.4e6 == pytest.approx(0.3, abs=0.01)
    live.mouse.move(*point(live, "#sp-over", 0.2))
    live.mouse.down()
    live.mouse.move(*point(live, "#sp-over", 0.6), steps=4)
    live.mouse.up()
    v = live.evaluate(VIEW)
    assert (v["low"] - 143.6e6) / 2.4e6 == pytest.approx(0.5, abs=0.01)
    # A click outside the window centres it there.
    live.mouse.click(*point(live, "#sp-over", 0.25))
    v = live.evaluate(VIEW)
    assert (v["low"] + v["high"]) / 2 == pytest.approx(143.6e6 + 0.25 * 2.4e6, abs=30_000)


def test_band_picker_and_fixed_levels(live):
    live.select_option("#sp-band", label="70 cm 430-440 MHz")
    expect(live.locator("#sp-info")).to_contain_text("435.000 MHz", timeout=15000)
    assert live.evaluate(VIEW)["whole"]
    # A fixed range keeps levels comparable; auto follows the band.
    live.uncheck("#sp-auto")
    live.fill("#sp-top", "-20")
    live.fill("#sp-low", "-120")
    live.locator("#sp-low").blur()
    assert live.evaluate("sdrbox.spectrum.levels()") == [-120, -20]
    live.fill("#sp-low", "10")
    live.locator("#sp-low").blur()
    expect(live.locator("#sp-low")).to_have_value("-120")
    live.check("#sp-auto")
    assert live.evaluate("sdrbox.spectrum.levels()") != [-120, -20]
