"""3D reception map on Spectrum & RF, its layer on the map, simulated traffic."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import itertools
import re

import pytest
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401

# Without a graphics card every 3D picture is drawn by the processor, and the page
# waits for it. Another period draws two or three before the chapters are asked again.
ANOTHER_PERIOD_MS = 60_000


def opened(page):
    # This hook runs after the 3D meshes are drawn and before the browser
    # clears the WebGL buffer. A separate animation callback can miss the frame.
    page.add_init_script("""(window.sdrboxReach ||= []).push((r3) => {
        r3.on("label", () => window.sampleReceptionFrame?.(r3));
    })""")
    log_in(page)
    go(page, "spectrum")
    show(page, "#r3-card")
    expect(page.locator("#r3-compass svg")).to_be_visible(timeout=30000)


def sample_frame(page, *, full_size=False):
    """Count colours and strongly coloured pixels before WebGL compositing."""
    colours, strong, lost = page.evaluate(
        """(fullSize) => new Promise((done) => {
          const gl = document.querySelector("#r3-gl"), c = document.createElement("canvas");
          const ctx = c.getContext("2d", {willReadFrequently: true});
          let frames = 0, colours = 0, strong = 0;
          function finish() {
            clearTimeout(timer);
            delete window.sampleReceptionFrame;
            done([colours, strong, !!gl.getContext("webgl")?.isContextLost()]);
          }
          // A restored context draws again by itself. Bound the wait even
          // when the browser stops delivering animation frames altogether.
          const timer = setTimeout(finish, 10000);
          window.sampleReceptionFrame = (r3) => {
            if (r3.gl.isContextLost()) return;
            c.width = fullSize ? gl.width : 80;
            c.height = fullSize ? gl.height : 50;
            ctx.drawImage(gl, 0, 0, c.width, c.height);
            const d = ctx.getImageData(0, 0, c.width, c.height).data, seen = new Set();
            strong = 0;
            for (let i = 0; i < d.length; i += 4) {
              const r = d[i], g = d[i + 1], b = d[i + 2];
              seen.add(((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4));
              if (Math.max(r, g, b) - Math.min(r, g, b) > 90) strong++;
            }
            colours = seen.size;
            if (colours > 1 || ++frames >= 3) finish();
            else r3.draw();
          };
          document.querySelector('[data-look="tilt"]').click();
        })""",
        full_size,
    )
    assert not lost, "the browser took the graphics away and did not give them back"
    assert colours, "the 3D view did not draw a frame within 10 seconds"
    return colours, strong


def drawn(page):
    return sample_frame(page)[0]


def strong_pixels(page):
    colours, strong = sample_frame(page, full_size=True)
    # A cleared buffer must never pass the assertion for a dimmer picture.
    assert colours > 1, "the 3D view is blank"
    return strong


def test_space_dome_and_the_way_of_one_signal(page):
    opened(page)
    expect(page.locator("#r3-card")).to_contain_text("Demo mode: made-up receptions")
    expect(page.locator("#r3-legend")).to_contain_text("beyond the terrain")
    expect(page.locator("#r3-even")).to_contain_text(re.compile(r"\d+\s*%"))
    expect(page.locator("#r3-helper")).to_contain_text("the terrain is not the reason")
    expect(page.locator("#r3-change")).to_contain_text("Behind the chimney")
    assert drawn(page) > 6

    # A reflected signal: the terrain on its way, and what each way would cost.
    page.click("#r3-best")
    # The made-up landscape is slow to work out: 3 s alone, much more beside other tests.
    expect(page.locator("#r3-profile")).to_be_visible(timeout=60000)
    expect(page.locator("#r3-verdict")).to_contain_text("Not in direct sight")
    expect(page.locator("#r3-point")).to_contain_text("measured")
    expect(page.locator("#r3-point")).to_contain_text("bent over the terrain")

    # Every value of the picture is in the table too.
    page.locator("summary", has_text="Every direction").click()
    expect(page.locator("#r3-table tr")).to_have_count(37)

    page.click("#r3-dome")
    expect(page.locator("#r3-dome")).to_have_attribute("aria-pressed", "true")
    page.click("#r3-space")
    page.select_option("#r3-kind", "aprs")
    expect(page.locator("#r3-card")).to_contain_text("APRS")
    expect(page.locator("#r3-err")).to_be_hidden()


def test_turning_with_mouse_and_keyboard_and_a_phone(page):
    page.set_viewport_size({"width": 375, "height": 800})
    opened(page)
    stage = page.locator("#r3-stage")
    stage.scroll_into_view_if_needed()
    assert page.evaluate("document.documentElement.scrollWidth") <= 375
    before = page.evaluate("document.querySelector('#r3-over').toDataURL()")
    page.locator("#r3-gl").focus()
    page.keyboard.press("ArrowRight")
    page.wait_for_function(
        "(old) => document.querySelector('#r3-over').toDataURL() !== old", arg=before
    )


def test_a_survey_opens_in_3d(page):
    log_in(page)
    go(page, "spectrum")
    show(page, "#sv-card")
    expect(page.locator("#sv-radios tr[data-dev]")).to_have_count(6, timeout=15000)
    page.uncheck("#sv-noise")
    page.fill("#sv-name", "Roof survey")
    page.click("#sv-start")
    expect(page.locator("#sv-finish")).to_be_visible(timeout=15000)
    page.click("#sv-finish")
    row = page.locator("#sv-list tr", has_text="Roof survey")
    row.locator("[data-space]").click(timeout=20000)
    expect(page.locator("#r3-setup")).to_contain_text("Roof survey", timeout=20000)
    expect(page.locator("#r3-compass svg")).to_be_visible(timeout=20000)


def test_another_height_and_another_place(page):
    opened(page)
    page.fill("#r3-h", "30")
    page.click("#r3-go")
    verdict = page.locator("#r3-verdict2")
    expect(verdict).to_contain_text("30 m covers", timeout=30000)
    expect(page.locator("#r3-planned tr", has_text="30 m")).to_contain_text("+")
    expect(page.locator("#r3-planned tr", has_text="as now")).to_have_count(1)
    expect(page.locator("#r3-compass-key")).to_contain_text("solid line: from 30 m")
    page.click("#r3-unplan")
    expect(verdict).to_have_count(0)

    # Any place, typed or picked in the picture.
    page.fill("#r3-at", "on the hill")
    page.click("#r3-go")
    expect(page.locator("#r3-planned")).to_contain_text("Not a place")
    page.fill("#r3-at", "")
    page.click("#r3-pick")
    stage = page.locator("#r3-stage").bounding_box()
    page.mouse.click(stage["x"] + stage["width"] * 0.5, stage["y"] + stage["height"] * 0.62)
    expect(verdict).to_be_visible(timeout=30000)
    expect(page.locator("#r3-at")).to_have_value(re.compile(r"^4\d\.\d+, \d+\.\d+$"))
    expect(page.locator("#r3-compass-key")).to_contain_text("at the place")
    expect(page.locator("#r3-pick")).to_have_attribute("aria-pressed", "false")


def test_the_best_places_nearby_are_found_and_compared(page):
    opened(page)
    page.fill("#r3-h", "12")
    page.select_option("#r3-within", "10")
    page.click("#r3-find")
    rows = page.locator("#r3-spots tr:has(td)")
    expect(rows).to_have_count(6, timeout=30000)
    expect(page.locator("#r3-spots")).to_contain_text("within 10 km with the antenna 12 m up")
    rows.nth(1).get_by_role("button", name=re.compile(r"^\d+\.\d km [NESW]+$")).click()
    verdict = page.locator("#r3-verdict2")
    expect(verdict).to_contain_text("That place covers", timeout=30000)
    expect(page.locator("#r3-at")).to_have_value(re.compile(r"^4\d\.\d{5}, \d\.\d{5}$"))
    page.click("#r3-nospots")
    expect(rows).to_have_count(0)
    page.fill("#r3-h", "900")  # the browser says what is wrong, nothing is asked
    page.click("#r3-find")
    expect(page.locator("#r3-find")).to_be_enabled()
    expect(rows).to_have_count(0)


def test_the_file_for_google_earth_follows_the_filters(page):
    opened(page)
    page.select_option("#r3-days", "7")
    page.select_option("#r3-kind", "aprs")
    link = page.locator("#r3-kml")
    expect(link).to_have_attribute("href", re.compile(r"days=7&kind=aprs"), timeout=20000)
    with page.expect_download() as got:
        link.click()
    assert re.fullmatch(r"reception-3d-[\d-]+\.kml", got.value.suggested_filename)
    text = got.value.path().read_text(encoding="utf-8")
    assert "Covered space" in text and "APRS" in text and "ADS-B" not in text


def test_a_cut_through_one_direction(page):
    opened(page)
    page.locator("summary", has_text="Every direction").click()
    page.locator('#r3-table [data-cut="8"]').click()  # behind the ridge in the east
    expect(page.locator("#r3-point h3")).to_contain_text("Cut toward 85° E")
    expect(page.locator("#r3-cut-words")).to_contain_text("beyond the terrain")
    page.click("#r3-cut-near")
    expect(page.locator("#r3-cut-near")).to_have_text("whole range")
    # Another one from the compass chart, then a point in the cut itself.
    page.locator('#r3-compass polygon[data-i="20"][fill="transparent"]').click()
    expect(page.locator("#r3-point h3")).to_contain_text("Cut toward 205°")
    page.locator("#r3-cut circle[data-p]").first.dispatch_event("click")
    expect(page.locator("#r3-profile")).to_be_visible(timeout=60000)
    page.locator('#r3-table [data-cut="0"]').click()
    page.click("#r3-cut-close")
    expect(page.locator("#r3-point")).to_contain_text("Click a point")


def shaped(page):
    """The 3D reception map with the covered space drawn as a body."""
    opened(page)
    expect(page.locator("#r3-shape")).to_be_visible(timeout=30000)


def test_the_covered_space_and_what_it_misses(page):
    shaped(page)
    expect(page.locator("#r3-shape")).to_have_value("nest")
    expect(page.locator("#r3-legend")).to_contain_text("half are heard")
    many = drawn(page)
    for part, words in (("far", "furthest heard"), ("half", "heard half of the time"),
                        ("most", "heard 9 times of 10")):  # fmt: skip
        page.select_option("#r3-shape", part)
        expect(page.locator("#r3-shape option:checked")).to_have_text(words)
        assert drawn(page) > 6 and many > 6
    # Why, in words and numbers: the shadow of the demo's metal roof is in the south.
    words = page.locator("#r3-missed-words")
    expect(words).to_contain_text(re.compile(r"\d+ % of [\d,]+ aircraft minutes were heard"))
    why = page.locator("#r3-reasons")
    expect(why).to_contain_text("behind the terrain")
    expect(why.locator("tr", has_text="weak side of the antenna")).to_contain_text("SSW")
    share = [int(t.split()[0]) for t in why.locator("td:nth-child(2)").all_inner_texts()]
    assert sum(share) in (99, 100, 101) and share == sorted(share, reverse=True)
    more = page.locator("#r3-more tr:has(td)")
    expect(more).to_have_count(4)
    heard = [int(t.split()[0]) for t in more.locator("td:last-child").all_inner_texts()]
    assert heard == sorted(heard) and heard[0] < heard[-1]
    # The missed ones as rings: one of them in the cut, and the terrain on its way.
    page.check("#r3-miss")
    expect(page.locator("#r3-legend")).to_contain_text("weak side of the antenna")
    page.locator('#r3-compass polygon[data-i="20"][fill="transparent"]').click()
    rings = page.locator("#r3-cut circle[data-m]")
    expect(rings.first).to_be_attached()
    expect(page.locator("#r3-point")).to_contain_text("Rings: aircraft not heard")
    rings.last.dispatch_event("click")
    expect(page.locator("#r3-point h3")).to_contain_text("Aircraft not heard on")
    expect(page.locator("#r3-profile")).to_be_visible(timeout=60000)


def test_two_antennas_in_one_picture(page):
    """static/reachtwo.js: what a second antenna adds, and which space only one covers."""
    shaped(page)
    even = page.locator("#r3-legend")
    expect(even).to_contain_text("half are heard")
    box = page.locator("#r3-two")
    box.locator("summary").first.click()
    expect(page.locator("#r3-two-verdict")).to_contain_text("Keeping both is worth it")
    words = page.locator("#r3-two-words")
    expect(words).to_contain_text(
        re.compile(r"B adds \d+ % to the aircraft minutes that A hears, .* between S and")
    )
    space = page.locator("#r3-two-space")
    expect(space).to_contain_text(re.compile(r"at \d+ km or more with A, and at \d+ km .* with B"))
    # Both reaches in one compass, and the shares by distance, with their units.
    expect(page.locator("#r3-two-compass svg")).to_have_attribute(
        "aria-label", re.compile(r"both antennas .* 12,000 m, heard half of the time")
    )
    for chart in ("#r3-two-compass svg", "#r3-two-rings"):
        texts = [t.strip() for t in page.locator(f"{chart} text").all_text_contents()]
        assert "100 km" in texts and not [t for t in texts if re.fullmatch(r"-?[\d.,]+", t)], texts
    assert {"only A", "only B"} <= set(page.locator("#r3-two-compass text").all_text_contents())
    page.locator("#r3-two-ways summary").click()
    rows = page.locator("#r3-two-table tr:has(td)")
    expect(rows).to_have_count(36)
    south = [
        int(t.split()[0].replace("<", "0"))
        for t in rows.nth(20).locator("td").all_inner_texts()[4:]
    ]
    assert south[1] > 2 * south[0] and south[3] > south[2]  # B hears toward the roof, A does not

    # In the 3D picture, told apart without a colour.
    page.click("#r3-two-3d")
    expect(even).to_contain_text("solid edge and full: A (")
    expect(even).to_contain_text("dashed edge and striped: B (")
    expect(even).not_to_contain_text("half are heard")
    bar = page.locator("#r3-two-bar")
    expect(bar).to_be_visible()
    assert drawn(page) > 6
    bar.locator("select").select_option("far")
    expect(even).to_contain_text("furthest heard")
    expect(space).to_contain_text("the furthest airliners were heard")

    # One radio before and after its change: no common minutes, and the table stays open.
    options = page.locator('#r3-two [data-two="a"] option')
    old = options.filter(has_text="Behind the chimney").first.get_attribute("value")
    now = options.first.get_attribute("value")
    page.select_option('#r3-two [data-two="a"]', old)
    expect(page.locator('#r3-two [data-two="a"]')).to_have_value(old)
    page.select_option('#r3-two [data-two="b"]', now)
    expect(page.locator("#r3-two-rings")).to_have_count(0)
    expect(words).to_have_count(0)
    expect(page.locator("#r3-two-verdict")).to_contain_text("cover")
    expect(even).to_contain_text("(Behind the chimney)")
    expect(box).to_contain_text("The two saw the traffic of different days")
    expect(rows).to_have_count(36)
    # The same one twice: they change places.
    page.select_option('#r3-two [data-two="a"]', now)
    expect(page.locator('#r3-two [data-two="b"]')).to_have_value(old)

    bar.get_by_role("button", name="Back to one antenna").click()
    expect(bar).to_be_hidden()
    expect(even).to_contain_text("half are heard")
    expect(page.locator("#r3-two-3d")).to_have_text("Show both in the 3D picture")
    expect(page.locator("#r3-err")).to_be_hidden()


def test_how_often_aircraft_would_be_heard_from_there(page):
    """The planner with the measured space: a share of the aircraft, not only an area."""
    shaped(page)
    page.fill("#r3-h", "20")
    page.click("#r3-go")
    words = page.locator("#r3-heard-words")
    expect(words).to_contain_text(
        re.compile(
            r"From 20 m: \d+ % of the aircraft minutes heard.*, and \d+ % if nothing stands"
        ),
        timeout=30000,
    )
    row = page.locator("#r3-planned tr", has_text="as now").first
    expect(row.locator("td").nth(1)).to_have_text(re.compile(r"^\d+ to \d+ %$"))
    expect(page.locator("#r3-legend")).to_contain_text(
        "dashed: half of the airliners heard from 20 m"
    )
    assert drawn(page) > 6
    # By distance and direction, with the sum that checks it.
    box = page.locator("#r3-heard")
    box.locator("summary").click()
    rings = box.locator("tr:has(td)")
    expect(rings.first).to_contain_text(re.compile(r"0 to 50 km\s*[\d,]+\s*\d+ %\s*\d+ %"))
    check = re.search(r"same sum gives (\d+) %, and (\d+) % were measured", box.inner_text())
    assert abs(int(check[1]) - int(check[2])) <= 3
    expect(box.locator("svg text", has_text="100 km")).to_be_visible()
    # Too far away for the aircraft that are watched from here: only the terrain counts.
    lat, lon = page.evaluate(
        "fetch('/api/reception').then((r) => r.json()).then((d) => [d.home.lat, d.home.lon])"
    )
    page.fill("#r3-at", f"{lat + 1}, {lon}")
    page.click("#r3-go")
    expect(words).to_contain_text("111 km away", timeout=30000)
    expect(page.locator("#r3-verdict2")).to_be_visible()
    expect(box).to_have_count(0)
    page.click("#r3-unplan")
    expect(words).to_have_count(0)
    # The best places have it too.
    page.click("#r3-find")
    spots = page.locator("#r3-spots")
    expect(spots.locator("tr:has(td)")).to_have_count(6, timeout=30000)
    expect(spots.locator("th").nth(3)).to_have_text("Aircraft heard")
    expect(spots.locator("tr:has(td)").first.locator("td").nth(3)).to_have_text(
        re.compile(r"^\d+( to \d+)? %$")
    )
    expect(spots).to_contain_text(re.compile(r"As it stands: \d+ %"))


def test_every_scale_says_its_unit(page):
    shaped(page)

    def ticks(chart):
        texts = page.locator(f"{chart} text").all_text_contents()
        return [t.replace("\u2212", "-") for t in texts]

    page.locator('#r3-compass polygon[data-i="20"][fill="transparent"]').click()
    expect(page.locator("#r3-cut")).to_be_visible()
    for chart in ("#r3-cut", "#r3-shares", "#r3-compass svg"):
        bare = [t for t in ticks(chart) if re.fullmatch(r"-?[\d.,]+", t)]
        assert not bare, (chart, bare)
    cut = ticks("#r3-cut")
    assert {"height above the sea", "distance from the antenna", "0 km", "0 m"} <= set(cut)
    page.click("#r3-best")
    expect(page.locator("#r3-profile")).to_be_visible(timeout=60000)
    line = ticks("#r3-profile")
    assert {"height above the sea", "distance from the antenna", "0 km"} <= set(line)
    assert any(re.fullmatch(r"antenna [\d,]+ m", t) for t in line)
    assert any(re.fullmatch(r"[\d,]+ m (in the way|free) at [\d.]+ km", t) for t in line), line
    assert not [t for t in line if re.fullmatch(r"-?[\d.,]+", t)]


def test_one_height_the_other_bands_and_the_lowest_aircraft(page):
    shaped(page)
    pale = page.locator('#r3-compass polygon[data-i="0"]:not([fill="transparent"])')
    expect(pale).to_have_count(1)
    last = page.locator("#r3-level option").last
    expect(last).to_contain_text(" m")
    page.select_option("#r3-level", last.get_attribute("value"))
    expect(pale).to_have_count(3)  # ever, half of the time, 9 times of 10
    expect(page.locator("#r3-compass-key")).to_contain_text("half of the time")
    page.check("#r3-bands")
    expect(page.locator("#r3-legend")).to_contain_text("APRS")
    page.select_option("#r3-land", "low")
    expect(page.locator("#r3-legend")).to_contain_text("lowest aircraft")
    assert drawn(page) > 6


def test_the_pattern_as_a_data_sheet_shows_it(page):
    shaped(page)
    page.click("#r3-dome")
    charts = page.locator("#r3-pattern svg")
    expect(charts).to_have_count(2)
    expect(page.locator("#r3-pattern")).to_contain_text("from how often it hears")
    expect(charts.first).to_contain_text("-10 dB")
    before = charts.first.inner_html()
    page.select_option("#r3-from", "level")
    expect(page.locator("#r3-pattern")).to_contain_text("from the received level")
    assert charts.first.inner_html() != before
    page.click("#r3-space")
    expect(charts).to_have_count(0)


def test_a_change_of_colours_reaches_every_chart(page):
    shaped(page)
    page.locator('#r3-compass polygon[data-i="20"][fill="transparent"]').click()
    expect(page.locator("#r3-cut")).to_be_visible()
    expect(page.locator("#r3-trend svg").first).to_be_visible(timeout=30000)
    for choice in ("dark", "night", "light"):
        page.select_option("#theme", choice)
        text = page.evaluate(
            "getComputedStyle(document.documentElement).getPropertyValue('--text')"
        )
        for chart in ("#r3-cut", "#r3-trend", "#r3-compass"):
            assert text.strip() in page.locator(chart).inner_html(), (choice, chart)
        if choice == "night":  # all is red then: the ways of a signal differ in brightness
            seen = page.locator("#r3-paths td .dot").evaluate_all(
                "(all) => all.map((e) => +getComputedStyle(e).backgroundColor.match(/\\d+/)[0])"
            )
            assert len(seen) > 1
            assert all(b - a > 40 for a, b in itertools.pairwise(sorted(seen))), seen


def test_live_traffic_flies_through_the_picture(page):
    opened(page)
    with page.expect_response("**/api/reception/live?trail=900") as first:
        page.check("#r3-live")
    # How many aircraft the demo hears depends on the time of day (#298).
    assert any(len(s["trail"]) > 10 for s in first.value.json()["senders"])
    expect(page.locator("#r3-now")).to_contain_text(re.compile(r"Now \d+: .*direct"))
    with page.expect_response("**/api/reception/live?trail=0", timeout=15000):
        pass  # goes on by itself, without asking for the trails again
    assert drawn(page) > 6
    page.uncheck("#r3-live")
    expect(page.locator("#r3-now")).to_be_empty()


def test_live_response_finishing_after_switch_off_stays_off(page):
    opened(page)
    page.evaluate("""() => {
      const read = Response.prototype.json;
      Response.prototype.json = async function() {
        const body = await read.call(this);
        if (this.url.includes("/api/reception/live?")) {
          Response.prototype.json = read;
          await new Promise(resolve => {
            window.finishTrail = resolve;
            document.body.dataset.trailReady = "1";
          });
        }
        return body;
      };
    }""")
    page.check("#r3-live")
    expect(page.locator("body")).to_have_attribute("data-trail-ready", "1")
    page.uncheck("#r3-live")
    # Finish the previous response before a new poll can run.
    page.evaluate("() => { window.finishTrail(); return new Promise(r => setTimeout(r, 0)); }")
    expect(page.locator("#r3-now")).to_be_empty()
    page.check("#r3-live")
    expect(page.locator("#r3-now")).to_contain_text("Now ")


def test_live_without_traffic_leaves_the_picture_as_it_was(page):
    """Nothing heard, as while another job has the radio: the receptions stay, with the
    reason. They step back only behind traffic, which stays a while after it was heard."""
    seen = {"senders": "none", "asked": []}

    def answer(route):
        seen["asked"].append(route.request.url.rpartition("=")[2])
        got = route.fetch()
        out = got.json()
        if seen["senders"] == "none":
            out.update(senders=[], heard=0, receiving=False, last=out["time"] - 7200)
        elif seen["senders"] == "one":
            out["senders"] = out["senders"][:1]
        else:  # not heard since, two minutes later
            out.update(senders=[], heard=0, time=out["time"] + 125)
        route.fulfill(response=got, json=out)

    opened(page)
    page.uncheck("#r3-cone")  # the points alone
    page.route("**/api/reception/live?*", answer)
    before = strong_pixels(page)
    assert before > 1000
    page.check("#r3-live")
    now = page.locator("#r3-now")
    expect(now).to_contain_text("the picture stays as it was")
    expect(now).to_contain_text("No aircraft receiver is running")
    expect(now).to_contain_text("Last aircraft:")
    assert strong_pixels(page) > 0.95 * before

    seen["senders"] = "one"
    expect(now).to_contain_text("Now 1:", timeout=15000)
    assert seen["asked"][-1] == "900"  # with its way, though this is not the first answer
    assert strong_pixels(page) < 0.8 * before
    seen["senders"] = "gone"
    expect(now).to_contain_text("Now 0 · 1 heard shortly before", timeout=15000)
    page.uncheck("#r3-live")
    expect(now).to_be_empty()
    assert strong_pixels(page) > 0.95 * before


def test_the_hours_of_the_day_and_which_are_worse(page):
    """The demo's evenings are noisy (reachhours.NOISE_DB): the chapter finds them."""
    opened(page)
    page.click("#r3-hours summary")
    words = page.locator("#r3-hours-words")
    expect(words).to_contain_text(
        re.compile(r"Between \d+:\d\d and \d+:\d\d this antenna hears \d+ % of the aircraft"),
        timeout=30000,
    )
    expect(words).to_contain_text("What it is was not measured.")
    chart = page.locator("#r3-hours-chart")
    expect(chart).to_have_attribute("aria-label", re.compile(r"from 18:00 to 20:00 \d+ % instead"))
    expect(page.locator("#r3-hours-body")).to_contain_text("Hours on your clock")
    page.click("#r3-hours-table > summary")
    rows = page.locator("#r3-hours-table tr")
    expect(rows).to_have_count(25)
    expect(rows.nth(19)).to_contain_text("clearly worse")
    expect(rows.nth(13)).to_contain_text(re.compile(r"\d+ %.*dB.*as expected"))
    # From the finding straight into the picture, a little before it starts.
    page.click("#r3-hours-play")
    expect(page.locator("#r3-day-now")).to_contain_text(
        re.compile(r"1[78]:\d\d, \d+ aircraft there, \d+ heard, \d+ missed"), timeout=20000
    )
    expect(page.locator("#r3-err")).to_be_hidden()


def test_the_picture_comes_back_after_the_graphics_were_away(page):
    opened(page)
    assert drawn(page) > 6
    page.evaluate("""() => {
      const lose = document.querySelector("#r3-gl").getContext("webgl").getExtension("WEBGL_lose_context");
      lose.loseContext();
      setTimeout(() => lose.restoreContext(), 1000);
    }""")
    assert drawn(page) > 6


def test_a_blank_3d_frame_is_still_detected(page):
    opened(page)
    assert drawn(page) > 6
    # Leave WebGL working but omit every mesh. The background and the labels
    # are still painted. Only the background should reach the sample.
    page.evaluate("""() => {
      const gl = document.querySelector("#r3-gl").getContext("webgl");
      gl.drawArrays = gl.drawElements = () => {};
    }""")
    assert drawn(page) == 1
    with pytest.raises(AssertionError, match="the 3D view is blank"):
        strong_pixels(page)


def test_a_day_is_played(page):
    opened(page)
    page.check("#r3-live")
    page.check("#r3-day-on")
    now, slider, button = (page.locator(f"#r3-day-{x}") for x in ("now", "at", "play"))
    seen = re.compile(r"^\d\d:\d\d, \d+ aircraft there, \d+ heard, \d+ missed$")
    expect(now).to_have_text(seen, timeout=20000)
    # Either the traffic of now or that of a day, never both; and the clock runs by itself.
    expect(page.locator("#r3-live")).not_to_be_checked()
    expect(page.locator("#r3-legend")).to_contain_text("there and not heard")
    began = int(slider.input_value())
    page.wait_for_function(
        "(was) => Number(document.getElementById('r3-day-at').value) > was + 5", arg=began
    )
    expect(button).to_have_text("Pause")
    button.click()
    expect(button).to_have_text("Play")
    held = slider.input_value()

    # By keyboard, and to a time of its own.
    slider.focus()
    page.keyboard.press("ArrowRight")
    expect(slider).to_have_value(str(int(held) + 1))
    slider.fill("750")
    expect(now).to_have_text(re.compile(r"^12:30, \d+ aircraft there"), timeout=20000)
    assert re.match(r"12:30", slider.get_attribute("aria-valuetext"))
    assert drawn(page) > 6
    page.keyboard.press("Space")
    expect(button).to_have_text("Pause")
    page.keyboard.press("Space")

    # Three days ago the demo's box was off for three hours at night: no empty sky.
    assert page.locator("#r3-day-day option").count() >= 6
    midnight = "(() => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth(), d.getDate() - 3) / 1000; })()"
    page.select_option("#r3-day-day", str(page.evaluate(midnight)))
    slider.fill("150")
    expect(now).to_contain_text("nothing was recorded from", timeout=20000)

    # Leaving puts back what was there before.
    page.uncheck("#r3-day-on")
    expect(page.locator("#r3-day")).to_be_hidden()
    expect(page.locator("#r3-live")).to_be_checked()
    expect(page.locator("#r3-legend")).not_to_contain_text("there and not heard")
    page.check("#r3-day-on")
    expect(page.locator("#r3-live")).not_to_be_checked()
    page.check("#r3-live")
    expect(page.locator("#r3-day-on")).not_to_be_checked()
    expect(page.locator("#r3-day")).to_be_hidden()
    expect(page.locator("#r3-err")).to_be_hidden()


def test_ground_in_sight_level_colours_and_the_picture_as_a_file(page):
    opened(page)
    page.uncheck("#r3-cone")
    before = drawn(page)
    page.select_option("#r3-land", "seen")
    expect(page.locator("#r3-legend")).to_contain_text("ground in sight")
    page.select_option("#r3-colour", "level")
    expect(page.locator("#r3-legend")).to_contain_text("weaker than usual")
    assert before > 3 and drawn(page) > 3
    with page.expect_download() as got:
        page.click("#r3-save")
    assert re.fullmatch(r"reception-3d-\d{4}-\d\d-\d\d\.png", got.value.suggested_filename)
    data = got.value.path().read_bytes()
    assert data.startswith(b"\x89PNG") and len(data) > 20_000


def with_land(page):
    opened(page)
    expect(page.locator("#r3-ground")).to_contain_text("Terrain 200 km", timeout=60000)


# The same table as in tests/test_reception_land.py, where sdrdsp works it out.
SAME_IN_SDRDSP = [
    ((20, -40, None, None, 0, 400), 145, "bent", 30.34),
    ((20, -60, None, None, 0, 700), 1296, "direct", 0.0),
    ((60, 55, 12, None, 98, 520), 145, "bent", 35.67),
    ((60, 55, 12, None, 98, 700), 1296, "bent", 34.49),
    ((180, 160, 70, 44, 310, 460), 435, "scattered", 64.46),
]


def test_the_land_says_how_signals_get_here_and_on_which_bands(page):
    with_land(page)
    for (km, v1, v2, v3, theta, low), mhz, way, want in SAME_IN_SDRDSP:
        got = page.evaluate(
            """([km, mhz, ...c]) => {
              const [v1, v2, v3, theta, low] = c.map((v) => [v ?? sdrboxLand.NONE]);
              return sdrboxLand.loss({v1, v2, v3, theta, low, echo: [255]}, 0, km, mhz);
            }""",
            [km, mhz, v1, v2, v3, theta, low],
        )
        assert got[0] == way and abs(got[1] - want) < 0.02, (got, way, want)

    page.select_option("#r3-land", "ways")
    legend, words = page.locator("#r3-legend"), page.locator("#r3-open-words")
    expect(legend).to_contain_text("reflected off a slope")
    # What the receptions mean in the same colours steps aside, and comes back.
    expect(page.locator("#r3-points")).not_to_be_checked()
    expect(page.locator("#r3-cone")).not_to_be_checked()
    share = lambda: int(re.search(r"from (\d+) % of the land", words.inner_text())[1])  # noqa: E731
    expect(words).to_contain_text("2 m, FM or digital voice, from a home station")
    voice = share()
    page.select_option("#r3-mode", "ft8")
    expect(words).to_contain_text("FT8")
    assert share() > voice  # hears 26 dB deeper
    page.select_option("#r3-band", "1296")
    expect(words).to_contain_text("23 cm")
    assert drawn(page) > 4
    page.locator("#r3-open-table summary").click()
    expect(page.locator("#r3-open-table tr")).to_have_count(6)
    expect(page.locator("#r3-open-table")).to_contain_text("100 to 200 km")

    # Another station at the other end: its height is asked for once.
    with page.expect_response(
        re.compile(r"/api/reception/land\?height=\d+&other=2&relief=false$")
    ) as got:
        page.select_option("#r3-station", "hand")
    assert got.value.json()["ways"]["other_m"] == 2 and got.value.json()["heights"] is None
    expect(words).to_contain_text("hand-held")

    page.select_option("#r3-land", "bands")
    expect(words).to_contain_text("70 cm")
    expect(page.locator("#r3-band-box")).to_be_hidden()
    page.select_option("#r3-land", "echo")
    expect(legend).to_contain_text("slopes that reflect most")
    expect(page.locator("#r3-link")).to_be_hidden()
    page.select_option("#r3-land", "height")
    expect(page.locator("#r3-points")).to_be_checked()
    expect(page.locator("#r3-cone")).to_be_checked()
    expect(page.locator("#r3-err")).to_be_hidden()


def test_land_colours_chosen_before_the_land_is_there(page):
    """On a slow computer the receptions stayed on top of them, and the picture too far away."""
    waiting, first = [], []
    page.route("**/api/reception/land?*", lambda route: waiting.append(route))
    # Chosen while the page still waits for its first answer: from then on, the colours that
    # need the terrain cannot be chosen until it is there.
    page.route("**/api/reception?*", lambda route: first.append(route))
    log_in(page)
    go(page, "spectrum")
    show(page, "#r3-card")
    page.select_option("#r3-land", "ways")
    page.unroute("**/api/reception?*")
    for route in first:
        route.continue_()
    expect(page.locator("#r3-compass svg")).to_be_visible(timeout=30000)
    # Not to_be_disabled(): for a list in a label, older versions of Playwright answer for the list.
    expect(page.locator('#r3-land option[value="ways"]')).to_have_js_property("disabled", True)
    for _ in range(100):
        if waiting:
            break
        page.wait_for_timeout(100)
    assert len(waiting) == 1
    points = page.locator("#r3-points")
    expect(points).to_be_checked()
    waiting[0].continue_()
    expect(points).not_to_be_checked(timeout=60000)
    page.select_option("#r3-land", "height")
    expect(points).to_be_checked()


def test_a_click_on_the_land_lists_its_bands(page):
    with_land(page)
    page.select_option("#r3-land", "ways")
    # The receptions step aside as soon as the land itself is there.
    expect(page.locator("#r3-points")).not_to_be_checked(timeout=60000)
    page.click('[data-look="top"]')
    stage = page.locator("#r3-stage")
    stage.scroll_into_view_if_needed()
    at = stage.bounding_box()
    page.wait_for_timeout(300)
    page.mouse.move(at["x"] + at["width"] * 0.42, at["y"] + at["height"] * 0.55)
    expect(page.locator("#r3-tip")).to_contain_text("dB over free space")
    page.mouse.click(at["x"] + at["width"] * 0.42, at["y"] + at["height"] * 0.55)
    rows = page.locator("#r3-land-bands tr:has(td)")
    expect(rows).to_have_count(4, timeout=30000)
    expect(rows.nth(1)).to_contain_text("2 m 145 MHz")
    expect(page.locator("#r3-land-words")).to_contain_text(re.compile("direct sight"))
    expect(page.locator("#r3-land-bands")).to_contain_text("FT8")
    expect(page.locator("#r3-profile")).to_be_visible()

    # Exercise an endpoint where (D * 40) / 40 exceeds D by one rounding step.
    def rounded_endpoint(route):
        response = route.fetch()
        path = response.json()
        end = 51.207
        path["profile"]["km"] = [k / path["km"] * end for k in path["profile"]["km"]]
        path["km"] = end
        route.fulfill(response=response, json=path)

    page.route("**/api/reception/path?*", rounded_endpoint, times=1)
    # Less power on the same way: the same table with other margins.
    before = rows.nth(1).inner_text()
    page.select_option("#r3-station", "hand")
    expect(page.locator("#r3-land-words")).to_contain_text("hand-held", timeout=30000)
    expect(rows).to_have_count(4, timeout=30000)
    assert rows.nth(1).inner_text() != before
    # Both sides of the Fresnel zone must meet exactly at the far antenna.
    assert page.locator("#r3-profile polygon").first.evaluate("""el => {
        const points = el.points;
        const target = el.ownerSVGElement.querySelector("circle:last-of-type");
        return points.length === 82 && [points[40], points[41]].every(
            p => Math.abs(p.x - target.cx.baseVal.value) < 0.1 &&
                 Math.abs(p.y - target.cy.baseVal.value) < 0.1
        );
    }""")
    page.click("#r3-centre")
    page.click("#r3-try-it")
    expect(page.locator("#r3-verdict2")).to_be_visible(timeout=30000)
    page.click("#r3-land-close")
    expect(page.locator("#r3-land-bands")).to_have_count(0)


def test_the_land_in_miles(page):
    """Every sentence about the land in miles and feet; antennas stay in metres."""
    opened(page)
    page.select_option("#units", "miles")  # loads the page again
    expect(page.locator("#units")).to_have_value("miles")
    show(page, "#r3-card")
    expect(page.locator("#r3-ground")).to_contain_text("Terrain 124 mi around", timeout=60000)
    page.select_option("#r3-land", "ways")
    expect(page.locator("#r3-open-words")).to_contain_text("of the land within 124 mi")
    page.locator("#r3-open-table summary").click()
    ways = page.locator("#r3-open-table tr td:first-child").all_inner_texts()
    assert ways == ["0 to 10 mi", "10 to 25 mi", "25 to 50 mi", "50 to 100 mi", "100 to 124 mi"]
    page.click('[data-look="top"]')
    stage = page.locator("#r3-stage")
    stage.scroll_into_view_if_needed()
    at = stage.bounding_box()
    page.wait_for_timeout(300)
    spot = at["x"] + at["width"] * 0.42, at["y"] + at["height"] * 0.55
    page.mouse.move(*spot)
    expect(page.locator("#r3-tip")).to_contain_text(re.compile(r"\d mi .*ground [\d,]+ ft"))
    page.mouse.click(*spot)
    expect(page.locator("#r3-land-bands tr:has(td)")).to_have_count(4, timeout=30000)
    card = page.locator("#r3-point").inner_text()
    assert " ft" in card and " mi" in card and "Feet above the sea" in card
    assert not re.search(r"\d km\b", card), card
    # The same in what the antenna misses, and in a cut.
    page.locator('#r3-compass polygon[data-i="20"][fill="transparent"]').click()
    expect(page.locator("#r3-cut")).to_contain_text("0 mi")
    for box in ("#r3-missed", "#r3-point", "#r3-compass"):
        text = page.locator(box).inner_text()
        assert " mi" in text and not re.search(r"\d (km|m)\b(?! of thin| of LMR)", text), text


def test_the_view_from_the_antenna_and_moving_over_the_land(page):
    with_land(page)
    over = "document.querySelector('#r3-over').toDataURL()"
    page.click("#r3-inside")
    expect(page.locator("#r3-stretch-n")).to_have_text("1")  # true to scale
    page.locator("#r3-gl").focus()
    seen = page.evaluate(over)
    page.keyboard.press("ArrowRight")
    page.wait_for_function(f"(old) => {over} !== old", arg=seen)
    page.click('[data-look="near"]')
    page.locator("#r3-gl").focus()
    seen = page.evaluate(over)
    page.keyboard.press("Shift+ArrowUp")
    page.wait_for_function(f"(old) => {over} !== old", arg=seen)
    assert drawn(page) > 6


def test_the_terrain_to_200_km_is_downloaded_on_a_click_only(page):
    """The demo has its own land; here its answers say they are real ones."""
    calls, wide = [], {"km": 50}

    def real(route):
        got = route.fetch()
        body = got.json()
        body["demo"] = False
        if "sight_km" in body:
            body["sight_km"] = wide["km"]
        route.fulfill(response=got, json=body)

    def store(route):
        calls.append(route.request.method)
        got = {"total": 30, "tile_mb": 5, "cell_m": 90, "errors": [], "tiles": [{}]}
        if route.request.method == "POST":
            wide["km"] = 200
            route.fulfill(json={**got, "available": 30, "missing": 0, "downloaded": 28})
        else:
            route.fulfill(json={**got, "available": 2, "missing": 28, "downloaded": 0})

    page.route(re.compile(r"/api/reception(/site)?(\?|$)"), real)
    page.route("**/api/rfmap/terrain?*", store)
    opened(page)
    ground, get = page.locator("#r3-ground"), page.locator("#r3-get")
    expect(get).to_have_text("Get the terrain to 200 km", timeout=60000)
    expect(ground).to_contain_text("28 tiles, up to 140 MB")
    assert set(calls) == {"GET"}
    with page.expect_response("**/api/reception/site?fresh=true"):
        get.click()
    assert calls.count("POST") == 1
    expect(ground).to_contain_text("Terrain 200 km", timeout=60000)
    expect(get).to_have_count(0)


def test_level_and_area_over_the_days(page):
    opened(page)
    charts = page.locator("#r3-trend svg")
    expect(charts).to_have_count(2, timeout=15000)
    expect(charts.first).to_have_attribute("aria-label", re.compile("Level over time"))
    expect(page.locator("#r3-worse")).to_have_count(0)


def test_received_points_on_the_traffic_map(page):
    log_in(page)
    page.click("#map-link")
    layer = page.locator('[data-layer="reception"]')
    expect(layer).not_to_be_checked(timeout=15000)  # live traffic first
    with page.expect_response("**/api/reception/layer?days=30") as got:
        layer.check()
    points, limits = got.value.json()["points"], got.value.json()["limits"]
    assert points["rows"] and points["paths"] == ["direct", "edge", "beyond", "unknown"]
    expect(page.locator("#heard-key")).to_contain_text("beyond the terrain")
    assert [r["alt_m"] for r in limits] == [1500, 3000, 10_000]
    expect(page.locator("#heard-key")).to_contain_text("behind the terrain beyond this line")
    expect(page.locator("#heard-key a")).to_have_attribute("href", "/spectrum#p-3d-reception-map")
    page.reload()
    expect(page.locator('[data-layer="reception"]')).to_be_checked(timeout=15000)


def test_a_weather_balloon_from_the_ground_to_its_burst(page):
    """reachballoon.js: the share of its signal by elevation, and one flight in the picture."""
    faults = []
    page.on("pageerror", lambda e: faults.append(str(e)))
    opened(page)
    page.locator("#r3-balloons > summary").click()
    words = page.locator("#r3-balloon-words")
    expect(words).to_contain_text(re.compile(r"this antenna hears 400 MHz surely: 9\d(\.\d)? %"))
    expect(words).to_contain_text("Overhead it loses them")
    expect(page.locator("#r3-balloon-shares")).to_have_attribute(
        "aria-label", re.compile(r"Surely heard from \d+ to \d+ degrees")
    )
    flights = page.locator("#r3-balloon-list > div [data-balloon]")
    expect(flights).to_have_count(6)
    # The newest one is drawn, with its height over the time.
    bar, one = page.locator("#r3-balloon-bar"), page.locator("#r3-balloon-one")
    expect(bar).to_contain_text("RS1312")
    expect(page.locator("#r3-legend")).to_contain_text("balloon heard")
    expect(page.locator("#r3-balloon-profile")).to_contain_text(re.compile(r"burst [23]\d,\d{3} m"))
    flights.nth(2).click()
    expect(one).to_contain_text("RS1212")
    expect(bar).to_contain_text("RS1212")
    expect(flights.nth(2)).to_have_attribute("aria-pressed", "true")
    page.click("#r3-balloon-hide")
    expect(bar).to_be_hidden()
    expect(page.locator("#r3-legend")).not_to_contain_text("balloon heard")
    expect(page.locator("#r3-err")).to_be_hidden()
    assert faults == []


def test_senders_that_never_move_in_the_picture_and_in_words(page):
    """reachfixed.js: pins on the land, what should be heard and is not, and the way of one."""
    faults = []
    page.on("pageerror", lambda e: faults.append(str(e)))
    opened(page)
    legend, box = page.locator("#r3-legend"), page.locator("#r3-fixed")
    expect(box).not_to_be_checked()
    box.check()
    expect(legend).to_contain_text("DMR repeaters", timeout=30000)
    expect(legend).to_contain_text("with a cross: not heard, and it should be")
    page.locator("#r3-fixed-fold > summary").click()
    words = page.locator("#r3-fixed-words")
    expect(words).to_contain_text("17 of 18 FM transmitters, 6 of 11 DMR repeaters and 8 of 8 APRS")
    expect(words).to_contain_text("look at the antenna, its cable and the receiver for 436 MHz")
    expect(words).to_contain_text(re.compile(r"Toward SW FM transmitters arrive 1\d dB weaker"))
    expect(page.locator("#r3-fixed-bars")).to_have_attribute(
        "aria-label", re.compile(r"DMR repeaters at 436 MHz: 6 of 11 heard that should be")
    )
    expect(page.locator("#r3-fixed-ways")).to_contain_text(re.compile(r"-1\d\.\d dB"))
    fold = page.locator("#r3-fixed-fold")
    # What is missing comes first, what cannot be expected behind a fold.
    expect(fold.locator("[data-fixed]").first).to_have_text("Demo FM P")
    rest = fold.locator("details[data-rest]").first
    expect(rest.locator("table")).to_have_count(0)
    rest.locator("summary").click()
    expect(rest.locator("table")).to_contain_text("never looked for")
    expect(rest.locator("table")).to_contain_text("hidden by the land")
    # Its name shows the way over the land, at its own frequency.
    with page.expect_response(lambda r: "/api/reception/path?" in r.url) as way:
        fold.locator("[data-fixed]").first.click()
    assert "freq=98800000" in way.value.url and way.value.ok
    expect(page.locator("#r3-point")).to_contain_text("Demo FM P, FM transmitter, 98.8 MHz")
    expect(page.locator("#r3-point svg").first).to_be_visible()
    page.click("#r3-fixed-look")
    expect(box).to_be_checked()
    box.uncheck()
    expect(legend).not_to_contain_text("DMR repeaters")
    # A box that never looked says what to press.
    none = {"setup": 1, "bands": [], "senders": [], "looked": False, "credits": [], "more": 0,
            "unplaced": 0, "enough_s": 3600, "demo": False}  # fmt: skip
    page.route("**/api/reception/fixed?*", lambda route: route.fulfill(json=none))
    page.select_option("#r3-days", "7")
    expect(fold.locator(".empty")).to_contain_text("Find stations", timeout=ANOTHER_PERIOD_MS)
    for name, href in (("FM stations", "#p-fm-stations"), ("RF map", "#p-rf-map"),
                       ("Decoders, DMR networks", "/decode#p-dmr-networks")):  # fmt: skip
        expect(fold.get_by_role("link", name=name)).to_have_attribute("href", href)
    expect(page.locator("#r3-err")).to_be_hidden()
    assert faults == []


PART = """
(window.sdrboxReach ||= []).push((r3) => {
  let runs = 0, picked = "";
  const mark = () => (r3.data ? [{pos: r3.at(40, 60, 2), tip: () => "<b>A part's own point</b>", pick: () => { picked = "yes"; }}] : []);
  r3.layer("test-dots", {ontop: true});
  r3.on("build", () => { const out = []; for (const p of mark()) r3.vert(out, p.pos, r3.rgb(r3.T.weak), 1, undefined, 30); r3.upload("test-dots", "point", out); });
  r3.on("label", (put) => { for (const p of mark()) put("test", p.pos); });
  r3.dots(mark);
  r3.key(() => "<span id='test-key'>the test's own mark</span>");
  r3.fold("test-fold", "A chapter", "opened by a test", async (body) => { body.textContent = `run ${++runs} for ${r3.query({setup: null})}`; });
  window.testPart = () => ({at: r3.project(mark()[0].pos), picked, quiet: (on) => r3.quiet("test", on), hide: (on) => r3.hide(["skin", "reach"], on)});
});
"""


def test_every_band_in_one_list(page):
    """The chapter with all sources: a compass for each, the time that was listened, what
    several bands say together, and what to start for the sources that brought nothing."""
    log_in(page)
    go(page, "spectrum")
    show(page, "#r3-card")
    fold = page.locator("#r3-every-fold")
    expect(fold).to_be_attached(timeout=30000)
    fold.locator("> summary").click()
    air = fold.locator('[data-band="1090"]')
    expect(air).to_contain_text("Aircraft, 1090 MHz", timeout=60000)
    expect(air).to_contain_text("minutes in which an aircraft was in direct sight")
    expect(air).to_contain_text("Listened")
    assert fold.locator("[data-band]").count() >= 8
    # Every source has its compass, except where nobody publishes a place.
    expect(fold.locator('[data-band="gov"] svg')).to_have_count(0)
    expect(fold.locator('[data-band="gov"]')).to_contain_text("place unknown")
    expect(fold.locator('[data-band="gov"]')).not_to_contain_text("399")
    expect(fold.locator('[data-findings] [data-kind="change"]').first).to_contain_text(
        "steady senders arrive"
    )
    expect(fold.locator("[data-idle]")).to_contain_text("nobody listened")
    page.set_viewport_size({"width": 390, "height": 840})
    assert fold.evaluate("e => e.scrollWidth <= e.clientWidth + 1")


def test_a_part_in_a_file_of_its_own(page):
    """The hooks at the end of reception.js: a chapter, a layer, points to click."""
    page.add_init_script(PART)
    opened(page)
    expect(page.locator("#test-key")).to_be_visible()
    # Asks for nothing until it is opened, and again when another period is asked for.
    expect(page.locator("#test-fold-body")).to_be_empty()
    page.click("#test-fold summary")
    expect(page.locator("#test-fold-body")).to_contain_text("run 1 for days=30")
    page.select_option("#r3-days", "7")
    expect(page.locator("#test-fold-body")).to_contain_text(
        "run 2 for days=7", timeout=ANOTHER_PERIOD_MS
    )
    assert drawn(page) > 6
    x, y = page.evaluate("testPart().at.slice(0, 2)")
    page.locator("#r3-gl").hover(position={"x": x, "y": y})
    expect(page.locator("#r3-tip")).to_contain_text("A part's own point")
    page.locator("#r3-gl").click(position={"x": x, "y": y})
    assert page.evaluate("testPart().picked") == "yes"
    # Its own picture in the place of the covered space.
    expect(page.locator("#r3-legend")).to_contain_text("an even antenna")
    page.evaluate("testPart().hide(true)")
    expect(page.locator("#r3-legend")).not_to_contain_text("an even antenna")
    page.evaluate("testPart().hide(false); testPart().quiet(true)")
    expect(page.locator("#r3-legend")).to_contain_text("an even antenna")


def test_how_many_of_the_messages_arrive(page):
    """The chapter "Messages received" and its patches on the land."""
    asked, wrong = [], []
    page.on("request", lambda r: asked.append(r.url) if "/api/reception/count" in r.url else None)
    page.on("pageerror", lambda e: wrong.append(str(e)))
    opened(page)
    page.on("console", lambda m: wrong.append(m.text) if m.type == "error" else None)
    assert not asked  # nothing is asked for until it is opened
    page.locator("#rc-fold > summary").click()
    words = page.locator("#rc-words")
    expect(words).to_contain_text(
        re.compile(r"\d+ % of the messages from .* aircraft arrived"), timeout=30000
    )
    expect(words).to_contain_text("are lost")
    expect(page.locator("#rc-compare")).to_contain_text("loses whole aircraft")
    expect(page.locator("#rc-rings")).to_have_attribute(
        "aria-label", re.compile(r"by distance: .*%")
    )
    expect(page.locator("#rc-levels")).to_have_attribute(
        "aria-label", re.compile("strongest aircraft")
    )
    expect(page.locator("#rc-why")).to_contain_text("lost because the signal is weak")
    expect(page.locator("#rc-why")).to_contain_text("Two messages came at the same moment")
    expect(page.locator("#rc-way-words")).to_contain_text("is usual")
    expect(page.locator("#rc-ships")).to_contain_text("Both channels were heard")
    page.locator("#rc-table summary").click()
    expect(page.locator("#rc-table")).to_contain_text("A position every")

    # On the land: a layer that is off until somebody asks for it.
    expect(page.locator("#rc-key")).to_have_count(0)
    page.click("#rc-show")
    expect(page.locator("#rc-key")).to_contain_text("filled from side to side")
    expect(page.locator("#rc-on")).to_be_checked()
    assert drawn(page) > 6
    page.select_option("#rc-who", "ships")
    expect(page.locator("#rc-key")).to_be_visible()
    page.locator("#rc-on").uncheck()
    expect(page.locator("#rc-key")).to_have_count(0)
    assert len(asked) == 1  # the same question again costs nothing

    # Other traffic sends when it likes: nothing to count.
    page.select_option("#r3-kind", "aprs")
    expect(page.locator("#rc-fold-body")).to_contain_text(
        "Counted are aircraft and ships only", timeout=15000
    )
    page.select_option("#r3-kind", "adsb")
    expect(page.locator("#rc-words")).to_be_visible(timeout=15000)
    expect(page.locator("#rc-ships")).to_have_count(0)
    expect(page.locator("#r3-err")).to_be_hidden()
    assert not wrong


def test_the_aircraft_that_are_never_heard(page):
    """The demo's made-up comparison beside the box's own count, and every number of it."""
    shaped(page)
    words = page.locator("#r3-never-words")
    expect(words).to_contain_text("The count above is too high", timeout=30000)
    expect(words).to_contain_text(re.compile(r"\d+ %, corrected by adsb\.fi"))
    expect(page.locator("#r3-never")).to_contain_text("made up in this demo")
    chart = page.locator("#r3-never-chart")
    expect(chart).to_have_attribute("role", "img")
    expect(chart).to_have_attribute("aria-label", re.compile(r"20 to 50 km: \d+ % by the count"))
    texts = chart.locator("text").all_text_contents()
    over = [t for t in texts if re.fullmatch(r"\d+ points", t)]
    assert len(over) == 5 and not [t for t in texts if re.fullmatch(r"[\d.,]+", t)], texts
    # The box's own share of the chapter above stays the same number.
    own = re.search(r"(\d+) % of", page.locator("#r3-missed-words").inner_text())[1]
    said = re.search(r"its (\d+) % would be about (\d+) %", words.inner_text())
    assert said[1] == own and int(said[2]) < int(own)
    page.click("#r3-never-more summary")
    expect(page.locator("#r3-never-runs tr:has(td)")).to_have_count(2)
    expect(page.locator("#r3-never-runs")).to_contain_text("20 hours")
    expect(page.locator("#r3-never-more")).to_contain_text("the same, corrected by adsb.fi")
    # Nothing for a kind of signal that the service does not know.
    page.select_option("#r3-kind", "aprs")
    expect(page.locator("#r3-never")).to_be_empty()


def test_what_the_never_heard_say_without_a_comparison(page):
    """No comparison, one of the antenna before, and one that is too short."""
    kept = {}

    def answer(route):
        got = route.fetch().json()
        kept["change"](got)
        route.fulfill(json=got)

    page.route("**/api/reception/never*", answer)
    kept["change"] = lambda d: d.update(runs=[])
    shaped(page)
    how = page.locator("#r3-never-how")
    expect(how).to_contain_text("tick Missed aircraft (online data)", timeout=30000)
    expect(how).to_contain_text("Compare 10 min")
    expect(page.locator("#r3-never-chart")).to_have_count(0)
    # The names in that sentence are those of the Map page.
    source = page.evaluate("async () => (await fetch(document.querySelector('#r3-never-how a[href=\"/map\"]').href)).text()")  # fmt: skip
    scripts = re.findall(r'src="(/static/[\w./-]+\.js)', source)
    source += "".join(page.evaluate("async (u) => (await fetch(u)).text()", u) for u in scripts)
    for name in ("Missed aircraft (online data)", "Compare 10 min", "1 hour"):
        assert name in source, (name, scripts)

    kept["change"] = lambda d: d.update(before=True, label="On the balcony")
    page.select_option("#r3-days", "7")
    expect(page.locator("#r3-never-before")).to_contain_text(
        "“On the balcony”", timeout=ANOTHER_PERIOD_MS
    )

    def short(d):
        d["total"]["over"] = None

    kept["change"] = short
    page.select_option("#r3-days", "30")
    expect(page.locator("#r3-never-words")).to_contain_text(
        "too little to say", timeout=ANOTHER_PERIOD_MS
    )
    expect(page.locator("#r3-never-chart")).to_have_count(0)


def test_the_covered_space_as_a_file_to_print_or_to_open_in_blender(page):
    shaped(page)
    row = page.locator("#r3-solid")
    expect(row).to_be_hidden()
    page.click("#r3-solid-open")
    expect(row).to_be_visible()
    expect(page.locator("#r3-solid-words")).to_contain_text("notch in the foot points north")
    page.select_option("#r3-solid-shape", "far")
    page.select_option("#r3-solid-size", "80")
    get = page.locator("#r3-solid-get")
    with page.expect_download(timeout=60000) as got:
        get.click()
    assert re.fullmatch(r"reception-3d-far-80mm-[\d-]+\.stl", got.value.suggested_filename)
    raw = got.value.path().read_bytes()
    assert raw.startswith(b"sdrbox: 1 mm = ") and len(raw) == 84 + 50 * int.from_bytes(raw[80:84], "little")  # fmt: skip

    page.select_option("#r3-solid-format", "glb")
    expect(page.locator("#r3-solid-size")).to_be_hidden()
    expect(page.locator("#r3-solid-words")).to_contain_text("no position, name or address")
    with page.expect_download(timeout=60000) as got:
        get.click()
    assert re.fullmatch(r"reception-3d-space-[\d-]+\.glb", got.value.suggested_filename)
    raw = got.value.path().read_bytes()
    assert raw[:4] == b"glTF" and int.from_bytes(raw[8:12], "little") == len(raw)
    # With the land around: said before the file is there.
    page.check("#r3-solid-land")
    expect(page.locator("#r3-solid-words")).to_contain_text("can find the antenna with it")
    expect(get).to_have_attribute("href", re.compile("terrain=true"))
    # The antenna pattern has no body to print.
    page.click("#r3-dome")
    expect(page.locator("#r3-solid-open")).to_be_hidden()
    expect(row).to_be_hidden()


# The last one: it leaves the server with an empty antenna setup.
def test_a_new_antenna_setup_starts_empty_and_keeps_the_old_one(page):
    opened(page)
    page.locator("summary", has_text="I moved or changed the antenna").click()
    page.fill("#r3-label", "On the mast")
    page.click("#r3-new")
    expect(page.locator("#r3-setup")).to_contain_text("On the mast", timeout=15000)
    expect(page.locator("#r3-setup")).to_contain_text("Behind the chimney")

    # The map shows the antenna as it stands now: nothing yet, and it says so.
    page.click("#map-link")
    page.locator('[data-layer="reception"]').check(timeout=15000)
    expect(page.locator("#heard-key")).to_contain_text("nothing yet", timeout=15000)
