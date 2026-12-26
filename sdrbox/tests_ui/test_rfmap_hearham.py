"""HearHam controls using an offline directory and the real RF Map renderer."""

# ruff: noqa: F811
import json
from urllib.parse import urlsplit

from test_dashboard import expect, go, hover_centre, log_in, page, server, show  # noqa: F401


def test_directory_updates_plot_and_preserve_imports(page, server):
    folder = server["stations"].parent / "rfmap"
    folder.mkdir(exist_ok=True)
    cache = folder / "hearham.json"
    local = folder / "repeaters.json"
    row = dict(name="TEST-A", lat=47.37, lon=8.54, mode="FM", freq=145625000)
    local.write_text(json.dumps([{**row, "name": "TEST-B", "lat": 47.38}]))
    status = dict(enabled=False, available=True, updated=None, busy=False, retry_after=0)
    actions = []

    def directory(route):
        req = route.request
        query = urlsplit(req.url).query
        assert not req.post_data
        if req.method == "POST":
            assert req.headers["x-sdrbox"] == "1"
            actions.append(query)
            if query == "action=refresh":
                if cache.exists():
                    route.fulfill(status=422, json={"detail": "Provider <offline>"})
                    return
                exact = {**row, "name": "TEST-C", "freq": 145000000}
                cache.write_text(json.dumps([row, exact, {**row, "name": "FAR", "lat": 55}]))
                status.update(updated=1800000000)
            elif query == "action=forget":
                cache.unlink()
                status.update(updated=None, enabled=False)
            else:
                status.update(enabled=query == "action=enable")
        else:
            assert req.method == "GET" and not query
        route.fulfill(json=status)

    page.route("**/api/rfmap/hearham*", directory)
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    page.click("#rm-ham summary")
    table = page.locator("#rm-ham-table")
    expect(table).to_contain_text("TEST-B", timeout=20000)
    expect(table).to_contain_text("CSV")
    expect(page.locator("#rm-hearham-status")).to_contain_text("Daily updates off")
    assert not actions
    page.click("#rm-hearham-fetch")
    expect(table).to_contain_text("TEST-A", timeout=20000)
    expect(table).to_contain_text("HearHam")
    expect(table).not_to_contain_text("FAR")
    hover_centre(page, "#rm-canvas")
    expect(page.locator("#rm-tip")).to_contain_text("TEST-A · 145.625 MHz · FM · HearHam")
    assert page.locator("#rm-tip").text_content().startswith("TEST-C · 145 MHz")
    # A second output at the same position must not obscure the gold marker.
    assert page.locator("#rm-canvas").evaluate("""cv => {
      const rgba = cv.getContext("2d").getImageData(0, 0, cv.width, cv.height).data;
      for (let i = 0; i < rgba.length; i += 4) {
        if (rgba[i] === 255 && rgba[i+1] === 204 && rgba[i+2] === 77) return true;
      }
      return false;
    }""")
    page.click("#rm-hearham-auto")
    expect(page.locator("#rm-hearham-status")).to_contain_text("Daily updates on")
    page.click("#rm-hearham-auto")
    expect(page.locator("#rm-hearham-status")).to_contain_text("Daily updates off")
    expect(table).to_contain_text("TEST-A")
    page.click("#rm-hearham-fetch")
    expect(page.locator("#rm-hearham-error")).to_contain_text("Provider <offline>")
    expect(table).to_contain_text("TEST-A")
    page.set_viewport_size({"width": 375, "height": 780})
    assert page.locator("#rm-ham").evaluate("e => e.scrollWidth <= e.clientWidth+1")
    page.once("dialog", lambda d: d.accept())
    page.click("#rm-hearham-forget")
    expect(table).not_to_contain_text("TEST-A", timeout=20000)
    expect(table).to_contain_text("TEST-B")
    assert actions == [
        "action=refresh",
        "action=enable",
        "action=disable",
        "action=refresh",
        "action=forget",
    ]


def test_austrian_directory_near_austria_or_with_a_copy(page, server):
    folder = server["stations"].parent / "rfmap"
    folder.mkdir(exist_ok=True)
    row = dict(name="TEST/B", lat=47.37, lon=8.54, mode="CW", freq=10368900000, kind="beacon")
    status = dict(enabled=False, available=True, updated=None, busy=False, retry_after=0)
    actions = []

    def directory(route):
        if route.request.method == "POST":
            actions.append(urlsplit(route.request.url).query)
            (folder / "oevsv.json").write_text(json.dumps([row]))
            status.update(updated=1800000000)
        route.fulfill(json=status)

    page.route("**/api/rfmap/oevsv*", directory)
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    page.click("#rm-ham summary")
    offer = page.locator("#rm-oevsv")
    expect(offer).to_contain_text("CC BY 4.0", timeout=20000)
    page.click("#rm-oevsv-fetch")
    found = page.locator("#rm-ham-table tr", has_text="TEST/B")
    expect(found).to_contain_text("Beacon CW", timeout=20000)
    expect(found).to_contain_text("ÖVSV")
    expect(found).to_contain_text("10368.9 MHz")
    assert not found.locator("button").count() and actions == ["action=refresh"]
    (folder / "oevsv.json").unlink()
    status.update(updated=None)
    # Far from Austria, and without a copy, only the world list is offered.
    page.click("#rm-locate")
    page.fill("#rm-goto", "52.52, -1.40")
    page.press("#rm-goto", "Enter")
    page.click("#rm-spot-go")
    expect(page.locator("#rm-spot")).to_contain_text("52.52")
    expect(offer).to_be_hidden(timeout=20000)
    expect(page.locator("#rm-hearham")).to_be_visible()


def test_missing_position_and_demo_cannot_download(page):
    requests = []

    def status(route):
        requests.append(route.request.method)
        route.fulfill(
            json={"available": False, "reason": "Set the box position.", "enabled": False}
        )

    page.route("**/api/rfmap/hearham*", status)
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    page.click("#rm-ham summary")
    expect(page.locator("#rm-hearham-status")).to_contain_text("Set the box position.")
    expect(page.locator("#rm-hearham-fetch")).to_be_disabled()
    expect(page.locator("#rm-hearham-auto")).to_be_disabled()
    page.check("#rm-demo")
    expect(page.locator("#rm-hearham")).to_be_hidden()
    expect(page.locator("#rm-summary")).to_contain_text("score at map centre", timeout=20000)
    assert requests == ["GET"]


def test_recheck_after_move_and_busy_update(page):
    reads = []

    def status(route):
        reads.append(route.request.method)
        route.fulfill(
            json={
                "available": len(reads) > 1,
                "reason": "Choose a position." if len(reads) == 1 else "",
                "busy": len(reads) == 2,
                "retry_after": 1 if len(reads) == 3 else 0,
                "enabled": False,
            }
        )

    page.route("**/api/rfmap/hearham*", status)
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    page.click("#rm-ham summary")
    message = page.locator("#rm-hearham-status")
    expect(message).to_contain_text("Choose a position.")
    page.click("#rm-locate")
    page.fill("#rm-lat", "46.5")
    page.fill("#rm-lon", "7.5")
    page.locator("#rm-lon").blur()
    page.click("#rm-spot-go")
    expect(message).to_contain_text("Updating")
    expect(page.locator("#rm-hearham-fetch")).to_be_disabled()
    expect(page.locator("#rm-hearham-fetch")).to_be_enabled(timeout=15000)
    assert reads == ["GET"] * 4


def test_location_controls_stay_put_as_directory_expands(page):
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    page.click("#rm-locate")
    expect(page.locator("#rm-here")).to_be_visible()
    # Measure relative to the RF card so panel changes elsewhere cannot affect it.
    # Opening a directory with entries can move the picker far past a pointer.
    movement = page.evaluate("""() => {
        const here = document.getElementById('rm-here');
        const panel = document.getElementById('rm-card');
        const offset = () => here.getBoundingClientRect().top - panel.getBoundingClientRect().top;
        const before = offset();
        document.getElementById('rm-ham').open = true;
        return offset() - before;
    }""")
    assert abs(movement) < 1


def test_late_device_position_cannot_replace_an_in_progress_edit(page):
    page.add_init_script("""
        Object.defineProperty(navigator, 'geolocation', {value: {
            getCurrentPosition(success) {window.givePosition = success;}
        }});
    """)
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    page.click("#rm-locate")
    page.click("#rm-here")
    expect(page.locator("#rm-here")).to_be_disabled()
    page.fill("#rm-lat", "45.25")
    page.evaluate("window.givePosition({coords:{latitude:39,longitude:12}})")
    expect(page.locator("#rm-here")).to_be_enabled()
    expect(page.locator("#rm-lat")).to_have_value("45.25")
