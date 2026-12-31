"""Band occupancy: the heat map of made-up days, reading it by keyboard, and a start."""

import re

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401

# The colours of a few points of the map, as the canvas has them.
PIXELS = """(xs) => {
  const c = document.querySelector("#oc-map"), k = c.width / c.clientWidth, g = c.getContext("2d");
  return xs.map((x) => [...g.getImageData(Math.round(x * k), Math.round(100 * k), 1, 1).data]);
}"""
# Where a channel stands on the map: 144.0 MHz is the first of 161 of 12.5 kHz.
AT = """(mhz) => {
  const left = 52, wide = document.querySelector("#oc-wrap").clientWidth - left - 1;
  return left + ((mhz - 144) / 0.0125 + 0.5) * Math.floor(wide) / 161;
}"""


def light(pixel):
    return sum(pixel[:3])


def wait_drawn(pg):
    pg.wait_for_function("() => document.querySelector('#oc-map').getAttribute('aria-label')")


def test_the_map_of_a_band_over_days(page, server):  # noqa: F811
    log_in(page)
    go(page, "spectrum")
    show(page, "#oc-card")
    expect(page.locator("#oc-made-up")).to_contain_text("Made up")
    wait_drawn(page)
    expect(page.locator("#oc-says")).to_contain_text("161 channels of 12.5 kHz")
    top = page.locator("#oc-busy tr").nth(1)
    expect(top).to_contain_text("145.9000")
    expect(top).to_contain_text("99 %")

    # Always in use is far from silent in brightness, in every theme.
    busy, silent = page.evaluate(AT, 145.9), page.evaluate(AT, 144.6)
    for theme in ("light", "dark", "night"):
        page.select_option("#theme", theme)
        a, b = (light(p) for p in page.evaluate(PIXELS, [busy, silent]))
        assert abs(a - b) > 300 and (a < b) == (theme == "light"), (theme, a, b)
    page.select_option("#theme", "light")

    # The keyboard reads one channel at one time, and says what it is.
    canvas, read = page.locator("#oc-map"), page.locator("#oc-read")
    expect(read).to_contain_text("arrow keys")
    canvas.focus()
    page.keyboard.press("Home")
    expect(read).to_contain_text("144.0000 MHz, 00:00 to 01:00: silent")
    page.keyboard.press("PageDown")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowDown")
    expect(read).to_contain_text("144.1375 MHz, 01:00 to 02:00")
    page.keyboard.press("End")
    expect(read).to_contain_text("146.0000 MHz")
    # The pointer does the same.
    canvas.hover(position={"x": busy, "y": 100})
    expect(read).to_contain_text(re.compile(r"145\.9000 MHz, .*in use 9\d\s% of the time"))
    expect(page.locator("#oc-mark")).to_be_visible()

    # Every hour in turn, the newest on top: the day without a radio is told from silence.
    page.select_option("#oc-view", "over_days")
    expect(page.locator("#oc-says")).to_contain_text("the newest on top")
    canvas.focus()
    page.keyboard.press("Home")
    for _ in range(100):
        if "nobody listened" in read.inner_text():
            break
        page.keyboard.press("ArrowDown")
    expect(read).to_contain_text("nobody listened")
    page.select_option("#oc-days", "30")
    expect(page.locator("#oc-says")).to_contain_text("One row is 3 hours")

    # The other radio measured another band.
    page.locator("#oc-band").select_option(index=1)
    expect(page.locator("#oc-says")).to_contain_text("761 channels of 25 kHz")


def test_it_fits_a_phone(page, server):  # noqa: F811
    log_in(page)
    page.set_viewport_size({"width": 390, "height": 800})
    go(page, "spectrum")
    show(page, "#oc-card")
    wait_drawn(page)
    page.wait_for_function(
        """() => {
          const card = document.querySelector("#oc-card"), map = document.querySelector("#oc-map");
          return card.scrollWidth <= card.clientWidth + 1 && map.clientWidth <= card.clientWidth
            && Math.abs(map.width / map.clientWidth - Math.min(2, devicePixelRatio)) < 0.05;
        }"""
    )


def test_start_and_stop_from_the_panel(page, server):  # noqa: F811
    log_in(page)
    go(page, "spectrum")
    show(page, "#oc-card")
    start = page.locator("#oc-start")
    expect(page.locator("#oc-radio option")).not_to_have_count(0)
    expect(start).to_be_disabled()  # no band yet
    page.select_option("#oc-radio", "hackrf")
    page.locator("#oc-choice").select_option("2m")
    expect(page.locator("#oc-low")).to_have_value("144")
    page.fill("#oc-low", "146")
    expect(start).to_be_disabled()  # the wrong way round
    page.fill("#oc-low", "9000")
    page.fill("#oc-high", "9001")
    start.click()
    expect(page.locator("#oc-err")).to_be_visible()
    page.fill("#oc-low", "433")
    page.fill("#oc-high", "435")
    start.click()
    running = page.locator("#oc-running")
    expect(running).to_contain_text("hackrf measures 433-435 MHz", timeout=15000)
    expect(page.locator("#oc-err")).to_be_hidden()
    expect(start).to_have_text("Start again")
    running.get_by_role("button", name="Stop occupancy@hackrf").click()
    expect(running).to_be_empty(timeout=15000)
