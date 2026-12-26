"""The Point page (static/point.js) on a phone-sized screen, against
`sdrbox serve --simulate demo`: no antenna and no compass, so the levels come
from the demo's made-up Yagi and the phone's compass from events made here."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import re

import pytest
from test_dashboard import TOKEN, api, expect, go, log_in, page, server, show  # noqa: F401
from test_dashboard_polish import no_sideways_scroll

PHONE = {"width": 390, "height": 844}
DEMO_BEARING = 125  # pointing.py

# The meter's stream alone is played by the test: one flat row whenever it
# likes. The page shapes the level itself, because the source is "simulated".
STREAM = """
  const ES = window.EventSource;
  window.EventSource = class extends ES {
    constructor(url, ...args) {
      if (!url.startsWith('/api/spectrum/stream?')) { super(url, ...args); return; }
      const q = new URLSearchParams(url.split('?')[1]), stream = window.meter = new EventTarget();
      stream.url = url;
      stream.close = () => { stream.readyState = ES.CLOSED; };
      stream.say = (type, data) => stream.dispatchEvent(new MessageEvent(type, {data: JSON.stringify(data)}));
      stream.row = () => stream.say('row', {data: btoa('U'.repeat(2048)), min_db: -120, max_db: -20, peak_dbfs: -40});
      setTimeout(() => {
        stream.readyState = ES.OPEN;
        stream.say('start', {source: 'simulated', frequency: +q.get('freq'), sample_rate: 2400000, bins: 2048});
      }, 0);
      return stream;
    }
  };
  // The phone's owner says yes. Without a yes for the magnetometer (`true`) a browser that
  // asks, Chrome since 151, sends no `deviceorientationabsolute`.
  if (window.DeviceOrientationEvent)
    DeviceOrientationEvent.requestPermission = async (absolute) => absolute === true ? 'granted' : 'denied';
  // The phone's angles (degrees) as its browser reports them.
  window.held = (alpha, beta, gamma, more = {absolute: true}, type = 'deviceorientationabsolute') => {
    const e = new DeviceOrientationEvent(type, {alpha, beta, gamma, absolute: !!more.absolute});
    for (const k of Object.keys(more)) if (k !== 'absolute') Object.defineProperty(e, k, {value: more[k]});
    window.dispatchEvent(e);
  };
"""


@pytest.fixture
def point(page, server):
    """Opens the Point page, logged in, with the test's own stream."""
    page.set_viewport_size(PHONE)
    log_in(page)
    page.add_init_script(STREAM)

    def open_(query=""):
        page.goto(server["url"] + "/point" + query)
        expect(page.locator("#demo-tag")).to_be_visible()
        expect(page.locator("#w-info")).to_contain_text("At the box")
        expect(page.locator("#m-radio option:not([disabled])").first).to_be_attached()
        return page

    return open_


def listen(page):
    page.click("#m-go")
    page.wait_for_function("() => window.meter && meter.readyState === 1")
    page.evaluate("meter.row()")
    expect(page.locator("#m-level")).not_to_have_text("–")


def level(page):
    """dB over the noise at the direction set now."""
    page.evaluate("meter.row()")
    return float(page.locator("#m-level").inner_text())


def turn_to(page, degrees):
    page.fill("#d-typed", str(degrees))
    page.press("#d-typed", "Enter")
    page.wait_for_function(f"() => sdrpoint.state().bearing === {degrees}")


def compass_on(page):
    page.click("#c-go")
    expect(page.locator("#c-more")).to_be_visible()


def test_bearings_from_two_places_cross_on_the_map(point, server):
    page = point("?hunt=ui-point&freq=145.5&radio=rtl-3")
    no_sideways_scroll(page)
    # Without the meter a bearing can still be saved, and the page says what is missing.
    expect(page.locator("#act")).to_have_text("Save 0° as a bearing")
    expect(page.locator("#act-why")).to_contain_text("only the direction")
    listen(page)
    assert "source=device%3Artl-3" in page.evaluate("meter.url")
    turn_to(page, DEMO_BEARING)
    front = level(page)
    turn_to(page, DEMO_BEARING + 180)
    assert front > 25 and front - level(page) > 10

    # The rose: a tap on its east side, then the buttons and the keys.
    dial = page.locator("#dial")
    dial.scroll_into_view_if_needed()
    size = dial.bounding_box()
    dial.click(position={"x": size["width"] * 0.8, "y": size["height"] / 2})
    expect(page.locator("#d-bearing")).to_have_text("90°")
    page.click("[data-nudge='5']")
    dial.press("ArrowLeft")
    expect(page.locator("#d-bearing")).to_have_text("94°")
    expect(dial).to_have_attribute("aria-valuenow", "94")

    # Swung over the signal: the page names the strongest direction by itself.
    for b in range(65, 190, 5):
        turn_to(page, b)
        page.evaluate("meter.row()")
    loud = page.locator("#h-loud button")
    expect(loud).to_be_visible()
    strongest = int(loud.get_attribute("data-loud"))
    assert abs(strongest - DEMO_BEARING) <= 4
    page.fill("#w-typed", "46.5, 7.0")
    page.press("#w-typed", "Enter")
    expect(page.locator("#w-info")).to_contain_text("Typed: JN36")
    loud.click()
    expect(page.locator("#h-list li")).to_have_count(1)
    expect(page.locator("#h-list li")).to_contain_text(f"{strongest}°")
    expect(page.locator("#h-found")).to_contain_text("One more bearing")
    # The second one from 10 km further east, straight to the south and sharper.
    page.fill("#w-typed", "46.5, 7.13")
    page.press("#w-typed", "Enter")
    expect(page.locator("#w-info")).to_contain_text("7.13")
    page.select_option("#h-sure", "5")
    turn_to(page, 180)
    page.click("#act")
    expect(page.locator("#h-list li")).to_have_count(2)
    expect(page.locator("#h-found")).to_contain_text("2 bearings cross")
    expect(page.locator("#h-found")).to_contain_text("95\u00a0% sure within")
    kept = api(server, "/api/fox?hunt=ui-point")["readings"]
    assert [r["accuracy"] for r in kept] == [8, 5]
    assert kept[0]["lat"] == 46.5 and kept[0]["where"] == "typed" and "level" in kept[1]
    # The crossing is something to aim at, on the way there.
    page.select_option("#a-what", "fox")
    expect(page.locator("#d-turn")).to_contain_text("Crossing")
    expect(page.locator("#d-turn")).to_contain_text("On the aim")
    no_sideways_scroll(page)

    page.click("#h-links a[href='/map?hunt=ui-point']")
    page.wait_for_function("() => window.sdrmap && sdrmap.state().fox")
    fox = page.evaluate("sdrmap.state().fox")
    assert fox["hunt"] == "ui-point" and len(fox["bearings"]) == 2
    expect(page.locator("#fox-key")).to_contain_text("ui-point")
    # The Fox hunt panel draws the same readings, with a way back.
    page.set_viewport_size({"width": 1200, "height": 900})
    page.goto(server["url"] + "/track")
    show(page, "#fx-hunt")
    page.fill("#fx-hunt", "ui-point")
    page.press("#fx-hunt", "Enter")
    expect(page.locator("#fx-est")).to_contain_text("sure within", timeout=15000)
    expect(page.locator("#fx-est a[href='/point?hunt=ui-point']")).to_be_visible()


def test_level_is_dropped_when_the_radio_goes_silent(point):
    page = point("?radio=rtl-3")
    listen(page)
    expect(page.locator("#m-level")).to_have_text("–", timeout=5000)
    expect(page.locator("#act-why")).to_contain_text("only the direction")
    page.evaluate("meter.row()")
    expect(page.locator("#m-level")).not_to_have_text("–")
    page.evaluate(
        "meter.readyState = EventSource.CONNECTING; meter.dispatchEvent(new Event('error'))"
    )
    expect(page.locator("#m-level")).to_have_text("–")
    expect(page.locator("#m-info")).to_contain_text("Trying again")
    page.click("#m-go")
    expect(page.locator("#m-info")).to_have_text("Stopped.")


def test_sweep_in_steps_and_with_the_compass(point, server):
    page = point("?mode=sweep&radio=rtl-3")
    before = len(api(server, "/api/point")["sweeps"])
    page.select_option("#s-step", "30")
    page.fill("#s-name", "By hand")
    turn_to(page, 0)
    page.click("#act")
    page.wait_for_function("() => window.meter && meter.readyState === 1")
    for stop in range(13):  # the start is measured again at the end
        if stop:
            expect(page.locator("#act")).to_have_text(f"Measure at {stop * 30 % 360}°")
            page.click("#act")
        page.evaluate("for (let i = 0; i < 15; i++) meter.row()")
    result = page.locator("#s-result")
    expect(result).to_contain_text("By hand")
    expect(result).to_contain_text("Front to back")
    shown = page.evaluate("sdrpoint.state().shown.result")
    assert shown["ok"] and abs(shown["bearing"] - DEMO_BEARING) < 5
    # The antenna is where it was found: the needle says so.
    # As Math.round does it: 126.5 is 127 there, and 126 with round().
    expect(page.locator("#d-bearing")).to_have_text(f"{int(shown['bearing'] + 0.5)}°")

    # The same with the phone on the boom, turned slowly once around.
    page.fill("#s-name", "By compass")
    compass_on(page)
    page.evaluate("held(0, 0, 0)")
    expect(page.locator("#act")).to_have_text("Start, then turn slowly around")
    page.evaluate(
        """async () => {
          // A minute of turning in a moment: the compass is smoothed over time.
          let t = performance.now();
          performance.now = () => t;
          document.getElementById('act').click();
          await new Promise((r) => setTimeout(r, 200));
          for (let turned = 0; sdrpoint.state().sweep && turned < 420; turned++) {
            t += 180;
            held((720 - turned) % 360, 0, 0);
            meter.row();
          }
        }"""
    )
    expect(result).to_contain_text("By compass")
    turned = page.evaluate("sdrpoint.state().shown.result")
    assert turned["ok"] and abs(turned["bearing"] - DEMO_BEARING) < 4
    assert turned["beam"] < 90 and turned["front_back_db"] > 10
    # Both on one rose, and the better one as a bearing for the hunt.
    page.locator("#s-list li", has_text="By hand").locator("[data-with]").click()
    expect(result.locator(".key.two")).to_be_visible()
    expect(result).to_contain_text("with the same radio, gain and frequency")
    no_sideways_scroll(page)
    page.click("#c-go")  # off
    result.locator("[data-do=bearing]").click()
    expect(page.locator("#h-info")).to_contain_text("Saved")
    saved = page.evaluate("fetch('/api/fox').then(r => r.json())")["readings"][-1]
    assert saved["note"] == "from a sweep" and saved["accuracy"] == turned["accuracy"]
    # Deleting asks a second time.
    page.click("[data-mode=sweep]")
    assert len(api(server, "/api/point")["sweeps"]) == before + 2
    for name in ("By hand", "By compass"):
        row = page.locator("#s-list li", has_text=name)
        row.locator("[data-drop]").click()
        expect(row.locator("[data-drop]")).to_have_text("Delete?")
        row.locator("[data-drop]").click()
        expect(row).to_have_count(0)
    assert len(api(server, "/api/point")["sweeps"]) == before


def test_compass_of_a_phone(point, server):
    page = point()
    # Out of the top edge and out of the back camera, for ways to hold a phone
    # (alpha, beta, gamma): east, north, up.
    ways = page.evaluate(
        """[[0, 0, 0, 'top'], [270, 0, 0, 'top'], [270, 30, 0, 'top'], [0, 90, 0, 'camera'],
            [270, 90, 0, 'camera'], [90, 120, 0, 'camera']].map((a) => sdrpoint.heading(...a))"""
    )
    for got, want in zip(
        ways,
        [(0, 1, 0), (1, 0, 0), (0.866, 0, 0.5), (0, 1, 0), (1, 0, 0), (-0.866, 0, 0.5)],
        strict=True,
    ):
        assert got == pytest.approx(want, abs=1e-3)

    declination = api(server, "/api/point")["declination"]
    compass_on(page)
    page.evaluate("held(270, 0, 0)")
    east = page.evaluate("sdrpoint.state().bearing")
    assert east == pytest.approx(90 + declination, abs=0.01)
    expect(page.locator("#c-info")).to_contain_text("Declination")
    # By hand and by compass at once would fight for the needle.
    page.click("[data-nudge='5']")
    expect(page.locator("#c-info")).to_contain_text("The compass turns the needle")
    # Corrected on something whose direction is known.
    page.select_option("#a-what", "typed")
    page.fill("#a-typed", "100")
    expect(page.locator("#d-turn")).to_contain_text("Turn right")
    page.click("#c-set")
    expect(page.locator("#d-bearing")).to_have_text("100°")
    expect(page.locator("#c-info")).to_contain_text("Corrected by")
    page.click("#c-reset")
    page.click("#c-go")
    expect(page.locator("#c-go")).to_have_text("Use this phone's compass")


def test_compass_of_an_iphone(point, server):
    page = point()
    page.evaluate("DeviceOrientationEvent.requestPermission = async () => 'denied'")
    page.click("#c-go")
    expect(page.locator("#c-info")).to_contain_text("not allowed")
    page.evaluate("DeviceOrientationEvent.requestPermission = async () => 'granted'")
    page.click("#c-go")
    expect(page.locator("#c-more")).to_be_visible()
    # alpha counts from anywhere (here 200); the heading beside it is north's.
    flat = "{webkitCompassHeading: 90, webkitCompassAccuracy: 10}, 'deviceorientation'"
    page.evaluate(f"held(200, 80, 0, {flat})")
    expect(page.locator("#c-info")).to_contain_text("Hold the phone flat")
    page.evaluate(f"held(200, 0, 0, {flat})")
    declination = api(server, "/api/point")["declination"]
    assert page.evaluate("sdrpoint.state().bearing") == pytest.approx(90 + declination, abs=0.01)
    # A turn of 20 degrees to the right makes alpha smaller by 20.
    page.evaluate(
        """async () => {
          for (let i = 0; i < 40; i++) {
            held(180, 0, 0, {webkitCompassHeading: 110, webkitCompassAccuracy: 30}, 'deviceorientation');
            await new Promise((r) => setTimeout(r, 50));
          }
        }"""
    )
    assert page.evaluate("sdrpoint.state().bearing") == pytest.approx(110 + declination, abs=0.5)
    expect(page.locator("#c-info")).to_contain_text("figure of eight")
    page.click("#c-go")


def test_compass_that_a_browser_cannot_give(point, page):
    point()
    # A relative orientation, as some tablets send, counts from anywhere: no compass.
    compass_on(page)
    page.evaluate("held(270, 0, 0, {absolute: false}, 'deviceorientation')")
    assert page.evaluate("sdrpoint.state().bearing") == 0
    expect(page.locator("#c-info")).to_contain_text("no compass readings", timeout=6000)
    page.add_init_script("Object.defineProperty(window, 'isSecureContext', {value: false})")
    point()
    page.click("#c-go")
    expect(page.locator("#c-info")).to_contain_text("https address")


def test_satellite_pass_guides_the_antenna(point, page):
    # Rises in the west, now a third through its pass; 10 degrees of azimuth a minute.
    track = """() => {
      const t = Date.now() / 1000, track = [];
      for (let i = 0; i <= 60; i++) {
        const k = i / 60;
        track.push([t - 200 + i * 10, (300 + 100 * k) % 360, 70 * Math.sin(Math.PI * k), 1500 - 900 * Math.sin(Math.PI * k), -6 + 12 * k]);
      }
      return {name: 'TESTSAT', aos: t - 200, los: t + 400, aos_az: 300, los_az: 40, max_az: 350, max_elevation: 70, slow: false, track};
    }"""
    made = page.evaluate(track)
    row = {k: v for k, v in made.items() if k != "track"}
    page.route("**/api/point/passes*", lambda r: r.fulfill(json={"passes": [row], "errors": []}))
    page.route("**/api/point/pass?*", lambda r: r.fulfill(json=made))
    point("?sat=TESTSAT&freq=145800000&radio=rtl-3")
    now = page.locator("#p-now")
    expect(now).to_contain_text("TESTSAT")
    expect(now).to_contain_text("up for another")
    expect(now).to_contain_text(re.compile(r"Direction\s*33\d°"))
    # It comes nearer at about 2 km/s: heard a kilohertz higher, and the meter follows.
    expect(now).to_contain_text(re.compile(r"Doppler\s*\+(0\.[89]|1\.\d)\d? kHz"))
    expect(now).to_contain_text(
        re.compile(r"The meter listens at 145\.80(09|1\d) MHz, for 145\.8 MHz sent")
    )
    expect(page.locator("#d-turn")).to_contain_text(re.compile(r"Turn left 2\d°"))
    expect(page.locator("#act")).to_be_hidden()
    listen(page)
    turn_to(page, 180)
    away = level(page)
    turn_to(page, 335)
    assert level(page) > away + 10
    expect(page.locator("#d-turn")).to_contain_text("On the aim")
    # The phone on the boom gives the height too.
    compass_on(page)
    page.evaluate("held(25, 20, 0)")
    expect(page.locator("#d-turn")).to_contain_text(re.compile(r"up \d+°"))
    expect(page.locator("#d-bearing")).to_contain_text("↑20°")
    no_sideways_scroll(page)
    page.click("#c-go")


def test_box_that_does_not_know_where_it_is(point, page, server):
    """The page says what it needs, and works from a typed place."""

    def nowhere(route):
        got = route.fetch()
        route.fulfill(
            json={**got.json(), "home": None, "declination": None, "sun": None, "why": "No place."}
        )

    page.route(re.compile(r"/api/point$"), nowhere)
    page.goto(server["url"] + "/point")
    expect(page.locator("#w-info")).to_contain_text("No place.")
    expect(page.locator("#act")).to_be_disabled()
    expect(page.locator("#act-why")).to_contain_text("Say where you are")
    page.fill("#w-typed", "JN36")
    page.press("#w-typed", "Enter")
    expect(page.locator("#act")).to_be_enabled()
