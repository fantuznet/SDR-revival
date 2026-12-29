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
      // As `sdrdsp spectrum --near` sends them: 1 kHz steps around the wanted
      // frequency, a signal `off` Hz beside it, measured `ago` ms before now.
      stream.near = ({level = -50, off = 0, full = 0, ago, noise = -90, peak = level} = {}) => {
        const [hz, span] = q.get('near').split(':').map(Number), step = 1000, n = 2 * Math.round(span / 2 / step) + 1;
        const at = (db) => Array.from({length: n}, (_, i) => Math.round(100 * (Math.abs((i - (n - 1) / 2) * step - off) <= 7000 ? db : noise)));
        stream.say('row', {near: {hz: hz - step * (n - 1) / 2, step, mean: at(level), peak: at(peak)}, noise, noise_peak: noise + 3,
          full_scale: full, peak_dbfs: -20, at: ago === undefined ? undefined : (performance.timeOrigin + performance.now() - ago) / 1000, t: 0});
      };
      stream.row = () => stream.say('row', {data: btoa('U'.repeat(2048)), min_db: -120, max_db: -20, peak_dbfs: -40});
      setTimeout(() => {
        stream.readyState = ES.OPEN;
        stream.say('start', {source: window.source || 'simulated', frequency: +q.get('freq'), sample_rate: 2400000, bins: 2048});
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


def test_phone_fix_cannot_replace_a_newer_manual_choice(point):
    page = point()
    page.evaluate("""() => {
      navigator.geolocation.getCurrentPosition = (ok, fail) => {
        window.finishFix = () => ok({coords: {latitude: 20, longitude: 30, accuracy: 3}});
        window.denyFix = () => fail({code: 1});
      };
    }""")
    phone, info = page.locator("#w-phone"), page.locator("#w-info")
    phone.click()
    page.fill("#w-typed", "46.5, 7.0")
    page.press("#w-typed", "Enter")
    expect(info).to_contain_text("Typed: JN36")
    page.evaluate("finishFix()")
    expect(phone).to_be_enabled()
    expect(info).to_contain_text("Typed: JN36")
    phone.click()
    page.click("#w-box")
    page.evaluate("denyFix()")
    expect(phone).to_be_enabled()
    expect(info).to_contain_text("At the box")
    phone.click()
    page.evaluate("denyFix()")
    expect(info).to_contain_text("Location permission denied")
    expect(info).to_contain_text("type a locator")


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
    page.fill("#w-typed", "46.5, 7.0")
    page.press("#w-typed", "Enter")
    expect(page.locator("#w-info")).to_contain_text("Typed: JN36")
    # Read and pressed in one go: the next look at the levels can name a neighbouring degree.
    strongest = int(loud.evaluate("(b) => { b.click(); return b.dataset.loud; }"))
    assert abs(strongest - DEMO_BEARING) <= 4
    expect(page.locator("#h-list li")).to_have_count(1)
    expect(page.locator("#h-list li")).to_contain_text(f"{strongest}°")
    expect(page.locator("#h-found")).to_contain_text("One more bearing")
    # The second one from 10 km further east, straight to the south and sharper.
    page.fill("#w-typed", "46.5, 7.13")
    page.press("#w-typed", "Enter")
    expect(page.locator("#w-info")).to_contain_text("7.13")
    page.select_option("#h-sure", "5")
    turn_to(page, 180)
    # A level counts for a moment only, less than a slow computer needs to come to the button.
    page.evaluate("() => { meter.row(); document.getElementById('act').click(); }")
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
            [270, 90, 0, 'camera'], [90, 120, 0, 'camera']].map((a) => sdrboxCompass.heading(...a))"""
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


def test_a_bearing_that_does_not_fit_and_where_the_next_one_helps(point, server, page):
    point("?hunt=ui-odd")
    # Four from the south that agree on 46.5, 7.0, and a reflection.
    page.evaluate(
        """async () => {
          for (const [lat, lon, bearing] of [[46.48, 7.0, 0], [46.48, 7.003, 354], [46.48, 6.997, 6], [46.475, 7.0, 0], [46.48, 7.001, 260]])
            await fetch('/api/fox/reading', {method: 'POST', headers: {'X-Sdrbox': '1', 'Content-Type': 'application/json'},
              body: JSON.stringify({hunt: 'ui-odd', freq: 145.5e6, lat, lon, bearing, accuracy: 5})});
        }"""
    )
    # The hunt can be there before the box has said where it is: then it is drawn again.
    held, let = [], []
    page.route(
        re.compile(r"/api/point(\?|$)"),
        lambda route: route.continue_() if let else held.append(route),
    )
    page.reload()
    found = page.locator("#h-found")
    expect(found).to_contain_text("4 bearings cross at")
    let.append(True)
    for route in held:
        route.continue_()
    expect(found).to_contain_text("from you")
    expect(found).to_contain_text("1 of the bearings does not fit")
    expect(found).to_contain_text("The next bearing helps most from")
    expect(page.locator("#h-list li", has_text="does not fit")).to_contain_text("260°")
    page.select_option("#a-what", "next")
    expect(page.locator("#d-turn")).to_contain_text("Next place")
    page.click("[data-mode=check]")  # an estimate is nothing to check against
    expect(page.locator("#act-why")).to_contain_text("That is an estimate")
    expect(page.locator("#act")).to_be_disabled()
    page.click("[data-mode=hunt]")
    no_sideways_scroll(page)
    page.goto(server["url"] + "/map?hunt=ui-odd")
    page.wait_for_function("() => window.sdrmap && sdrmap.state().fox")
    assert page.evaluate("sdrmap.state().fox.estimate.doubtful") == [4]
    page.goto(server["url"] + "/track")
    show(page, "#fx-hunt")
    page.fill("#fx-hunt", "ui-odd")
    page.press("#fx-hunt", "Enter")
    expect(page.locator("#fx-est")).to_contain_text("dashed circle", timeout=15000)
    expect(page.locator("#fx-plot line[stroke-dasharray]")).to_have_count(1)
    expect(page.locator("#fx-readings")).to_contain_text("does not fit the others")


RADIO = "window.source = 'device:rtl-3'"  # a real radio: the levels are what the test says


def test_the_next_answer_of_the_box_brings_what_the_first_one_did_not(point, server, page):
    """Issue 438: once a minute the page asks again, for the sun and for a place it missed."""
    page.clock.install()
    point("?hunt=ui-first&freq=145.5")
    page.evaluate(
        """async () => {
          for (const [lat, lon, bearing] of [[46.50, 7.00, 90], [46.52, 7.04, 180]])
            await fetch('/api/fox/reading', {method: 'POST', headers: {'X-Sdrbox': '1', 'Content-Type': 'application/json'},
              body: JSON.stringify({hunt: 'ui-first', freq: 145.5e6, lat, lon, bearing, accuracy: 5})});
        }"""
    )
    sun = {"el": -3.0}

    def answer(route):
        got = route.fetch()
        route.fulfill(response=got, json={**got.json(), "sun": {"az": 100.0, "el": sun["el"]}})

    page.route(re.compile(r"/api/point(\?|$)"), answer)
    # The first answer is lost, as fetch() tells it.
    page.add_init_script(
        """window.lost = true; const real = window.fetch;
           window.fetch = (url, o) => window.lost && /\\/api\\/point(\\?|$)/.test(url)
             ? Promise.reject(new TypeError('Failed to fetch')) : real(url, o);"""
    )
    page.reload()
    found, aims = page.locator("#h-found"), page.locator("#a-what")
    expect(found).to_contain_text("2 bearings cross at")
    expect(found).not_to_contain_text("from you")
    expect(page.locator("#w-info")).to_contain_text("Failed to fetch")
    expect(aims.locator("option[value=fox]")).to_have_count(0)
    aims.select_option("typed")
    page.fill("#a-typed", "214")

    page.wait_for_load_state("networkidle")  # the timers start after the first answers
    page.evaluate("window.lost = false")
    page.clock.run_for(61_000)
    expect(found).to_contain_text("from you")
    expect(page.locator("#w-info")).to_contain_text("At the box")
    expect(aims.locator("option[value=fox]")).to_have_count(1)
    expect(aims.locator("option[value=sun]")).to_have_count(0)

    sun["el"] = 2.0  # it rose
    page.clock.run_for(61_000)
    expect(aims.locator("option[value=sun]")).to_have_count(1)
    expect(aims).to_have_value("typed")  # and what was chosen stays
    assert page.evaluate("sdrpoint.state().aim.bearing") == 214


def test_every_level_belongs_to_the_direction_it_was_measured_in(point, page):
    """Wi-Fi brings the rows in bunches, a second late, while the antenna turns on."""
    page.add_init_script(RADIO)
    point("?radio=rtl-3")
    compass_on(page)
    listen_near(page)
    page.evaluate(
        """async () => {
          // 30 degrees a second for 3 s; the signal is at magnetic 45.
          const real = performance.now.bind(performance), t0 = real();
          let t = t0;
          performance.now = () => t;
          const wait = [];
          for (let i = 0; i <= 150; i++) {
            t = t0 + i * 20;
            const b = 0.03 * (t - t0);
            held(500 - b, 0, 0, {absolute: false}, 'deviceorientation');
            held(360 - b, 0, 0);
            if (i % 5 === 0) wait.push({t, level: -40 - 0.3 * Math.abs(b - 45)});
            // The first one comes at once: from it the page learns how the clocks go.
            if (i === 0 || i === 60 || i === 110 || i === 150) for (const w of wait.splice(0)) meter.near({level: w.level, ago: t - w.t});
          }
          performance.now = real;
        }"""
    )
    loud = page.locator("#h-loud button")
    expect(loud).to_be_visible()
    declination = page.evaluate("fetch('/api/point').then(r => r.json())")["declination"]
    # One second late at 30 degrees a second would be 30 degrees off.
    assert abs(int(loud.get_attribute("data-loud")) - 45 - declination) <= 4


def listen_near(page):
    page.click("#m-go")
    page.wait_for_function("() => window.meter && meter.readyState === 1")
    page.evaluate("meter.near()")
    expect(page.locator("#m-level")).to_have_text("+40")


def test_a_signal_beside_the_channel_and_one_that_is_too_strong(point, page):
    page.add_init_script(RADIO)
    point("?radio=rtl-3&freq=145.5")
    listen_near(page)
    page.evaluate("for (let i = 0; i < 10; i++) meter.near({off: 9000})")
    expect(page.locator("#m-near")).to_contain_text("9.0 kHz higher")
    page.click("#m-near button")
    expect(page.locator("#m-freq")).to_have_value("145.509")
    page.wait_for_function("() => meter.url.includes('near=145509000')")
    # Half a second of samples at the converter's limit: less gain, and it says so.
    before = page.evaluate("sdrpoint.state().prefs.gain")
    page.wait_for_function("() => meter.readyState === 1")
    page.evaluate("for (let i = 0; i < 6; i++) meter.near({full: 0.01})")
    expect(page.locator("#m-info")).to_contain_text(f"went down to {before - 10} dB")
    page.wait_for_function(
        f"() => meter.url.includes('gain={before - 10}') && meter.readyState === 1"
    )
    page.evaluate("for (let i = 0; i < 3; i++) meter.near()")  # and it stays to be read
    expect(page.locator("#m-info")).to_contain_text("went down")


def test_a_signal_that_comes_and_goes(point, page):
    page.add_init_script(RADIO)
    point("?radio=rtl-3")
    listen_near(page)
    page.evaluate("document.getElementById('m-set').open = true")
    page.select_option("#m-signal", "pulsed")
    # A pulse of 15 ms in a row of 100: the strongest moment counts, and is held.
    page.evaluate("meter.near({level: -80, peak: -50})")
    expect(page.locator("#m-level")).to_have_text("+37")
    page.evaluate("for (let i = 0; i < 5; i++) meter.near({level: -90, peak: -87})")
    expect(page.locator("#m-level")).to_have_text("+37")
    page.wait_for_timeout(1600)
    page.evaluate("meter.near({level: -90, peak: -87})")
    expect(page.locator("#m-level")).to_have_text("0")


def test_what_is_saved_while_the_box_is_out_of_reach_arrives_later(point, server, page):
    point("?hunt=ui-late&radio=rtl-3")
    turn_to(page, 77)
    # A lost Wi-Fi, as fetch() tells it.
    page.evaluate(
        """window.real = window.fetch;
           window.fetch = (url, o) => String(url).includes('/api/fox/reading')
             ? Promise.reject(new TypeError('Failed to fetch')) : window.real(url, o); 0"""
    )
    page.click("#act")
    expect(page.locator("#h-info")).to_contain_text("kept on this phone")
    expect(page.locator("#o-info")).to_contain_text("1 bearing kept")
    expect(page.locator("#h-list")).to_contain_text("waits for the box")
    no_sideways_scroll(page)
    # The page may be closed meanwhile; an answer that was lost brings no second copy.
    kept = page.evaluate("sdrpoint.state().outbox[0]")
    assert page.evaluate(
        """(k) => window.real(k.url, {method: 'POST', headers: {'X-Sdrbox': '1', 'Content-Type': 'application/json'},
              body: JSON.stringify(k.json)}).then((r) => r.ok)""",
        kept,
    )
    page.reload()
    expect(page.locator("#o-info")).to_be_hidden(timeout=15000)
    readings = api(server, "/api/fox?hunt=ui-late")["readings"]
    assert [r["bearing"] for r in readings] == [77]
    assert readings[0]["time"] == pytest.approx(kept["json"]["time"], abs=0.01)
    expect(page.locator("#h-list li")).to_have_count(1)


def test_a_sweep_goes_on_after_the_page_was_loaded_again(point, server, page):
    point("?mode=sweep&radio=rtl-3")
    page.select_option("#s-step", "45")
    page.fill("#s-name", "Twice")
    turn_to(page, 0)
    page.click("#act")
    page.wait_for_function("() => window.meter && meter.readyState === 1")
    for stop in range(9):
        if stop == 4:
            page.reload()
            # Only the box's answer says where the made-up transmitter is.
            expect(page.locator("#demo-tag")).to_be_visible()
            expect(page.locator("#s-half")).to_contain_text("4 of 9 stops")
            page.click("[data-half=on]")
            page.wait_for_function("() => window.meter && meter.readyState === 1")
            expect(page.locator("#s-name")).to_have_value("Twice")
        if stop:
            expect(page.locator("#act")).to_have_text(f"Measure at {stop * 45 % 360}°")
            page.click("#act")
        page.evaluate("for (let i = 0; i < 15; i++) meter.row()")
    expect(page.locator("#s-result")).to_contain_text("Twice")
    done = page.evaluate("sdrpoint.state().shown")
    assert done["result"]["directions"] == 8 and len(done["samples"]) == 9 * 15
    assert abs(done["result"]["bearing"] - DEMO_BEARING) < 8
    page.reload()
    expect(page.locator("#s-list")).to_contain_text("Twice")
    expect(page.locator("#s-half")).to_be_empty()


def test_a_turn_with_gyroscope_takes_out_the_metal(point, server, page):
    point("?mode=sweep&radio=rtl-3")
    compass_on(page)
    page.evaluate("held(0, 0, 0)")
    page.evaluate(
        """async () => {
          // 6 degrees a second. The gyroscope counts from anywhere; the mast's
          // metal pulls the compass by up to 15 degrees.
          let t = performance.now();
          performance.now = () => t;
          document.getElementById('act').click();
          await new Promise((r) => setTimeout(r, 200));
          for (let i = 0; sdrpoint.state().sweep && i < 900; i++) {
            const b = i * 0.6, rad = Math.PI / 180;
            t += 100;
            held(720 + 111 - b, 0, 0, {absolute: false}, 'deviceorientation');
            held(720 - b - 15 * Math.sin((b - 20) * rad), 0, 0);
            meter.row();
          }
        }"""
    )
    expect(page.locator("#s-result")).to_contain_text("Something pulled the compass")
    found = page.evaluate("sdrpoint.state().shown.result")
    # The made-up signal follows the needle, which the metal has turned: what is
    # tested here is that both columns arrive and are used.
    assert found["ok"] and found["pulled_deg"] == pytest.approx(15, abs=3)
    page.click("#c-go")


def test_checks_against_known_directions(point, server, page):
    point("?mode=check&radio=rtl-3")
    act = page.locator("#act")
    expect(act).to_be_disabled()
    page.select_option("#a-what", "typed")
    page.fill("#a-typed", "120")
    # The page does not say where it is, or everybody would find it there.
    expect(page.locator("#d-turn")).to_be_empty()
    compass_on(page)
    for read in (127, 129, 131):
        declination = api(server, "/api/point")["declination"]
        page.evaluate(
            """async (b) => {
              for (let i = 0; i < 60; i++) { held(360 - b, 0, 0); await new Promise((r) => setTimeout(r, 20)); }
            }""",
            read - declination,
        )
        expect(act).to_have_text(f"Compare {read}° with 120°")
        act.click()
        expect(page.locator("#k-info")).to_contain_text(f"you read {read}°")
    expect(page.locator("#k-result")).to_contain_text("9° too far right")
    no_sideways_scroll(page)
    page.locator("#k-result [data-fix]").click()
    expect(page.locator("#d-bearing")).not_to_have_text("131°")
    page.evaluate("held(270, 0, 0)")
    assert page.evaluate("sdrpoint.state().prefs.correction") == pytest.approx(-9, abs=0.2)
    expect(page.locator("#k-result [data-fix]")).to_have_count(0)  # it is corrected now
    page.locator("#k-result [data-sure]").click()
    page.click("[data-mode=hunt]")
    expect(page.locator("#h-sure")).to_have_value("5")
    page.click("#c-go")
