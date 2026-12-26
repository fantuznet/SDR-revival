"""Dashboard-only terrain acquisition and mixed controller/DSP versions."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import re
from urllib.parse import parse_qs, urlsplit

from test_dashboard import api, expect, go, log_in, page, server, show  # noqa: F401


def test_cached_map_replaces_pending_terrain_on_revisit(page):
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    summary = page.locator("#rm-summary")
    expect(summary).to_contain_text("no map yet", timeout=30000)
    with page.expect_response(re.compile(r"/api/rfmap\?.*demo=1")) as first:
        page.check("#rm-demo")
    generated = first.value.json()["time"]
    expect(summary).to_contain_text("145 MHz", timeout=30000)

    go(page, "home")
    go(page, "spectrum")
    show(page, "#rm-card")
    expect(summary).to_contain_text("no map yet", timeout=30000)
    # Hold only terrain requests until aborted. The other maps use the real server.
    page.evaluate("""() => {
        const original = window.fetch;
        window.fetch = (url, opts) =>
          String(url).startsWith("/api/rfmap?") && url.includes("terrain=1")
            ? new Promise((_, reject) => opts.signal.addEventListener(
                "abort", () => reject(opts.signal.reason), {once: true}))
            : original(url, opts);
    }""")
    page.check("#rm-terrain")
    busy = page.locator("#rm-busy")
    expect(busy).to_be_visible()
    expect(busy).to_contain_text("Terrain")
    # Inspect the same turn as the change so a flash cannot escape the assertion.
    assert page.locator("#rm-demo").evaluate("""box => {
        box.click();
        return document.getElementById("rm-busy").hidden &&
          document.getElementById("rm-cancel").hidden &&
          document.getElementById("rm-go").textContent === "Show";
    }""")
    timestamp = page.evaluate("t => sdrbox.when(t)", generated)
    expect(summary).to_contain_text("score at map centre")
    expect(summary).to_contain_text("Cached result from " + timestamp)
    expect(page.locator("#rm-go")).to_be_enabled()
    page.select_option("#rm-band", "50.2M")
    expect(summary).to_contain_text("50.2 MHz", timeout=30000)
    expect(summary).not_to_contain_text("Cached result")

    page.uncheck("#rm-demo")
    page.click("#rm-cancel")
    expect(page.locator("#rm-err")).to_contain_text("Cancelled")
    expect(summary).to_be_empty()
    expect(busy).to_be_hidden()
    expect(page.locator("#rm-go")).to_be_enabled()


def test_terrain_from_an_empty_map(page, server):
    # Intercept only the external acquisition step. All status and elevation
    # requests use the running controller and its actual DSP subprocess.
    calls = []
    folder = server["stations"].parent / "dem"

    def acquisition(route):
        req = route.request
        if req.method != "POST":
            route.continue_()
            return
        calls.append(parse_qs(urlsplit(req.url).query))
        assert req.headers["x-sdrbox"] == "1"
        folder.mkdir(exist_ok=True)
        (folder / "N46E007.hgt").write_bytes(b"\x01\x9a" * 25)
        route.fulfill(
            json={
                "total": 1,
                "available": 1,
                "missing": 0,
                "downloaded": 1,
                "removable": 0,
                "errors": [],
                "tiles": [{}],
                "cache_bytes": 0,
            }
        )

    page.route("**/api/rfmap/terrain?*", acquisition)
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    expect(page.locator("#rm-summary")).to_contain_text("no map yet", timeout=30000)
    page.click("#rm-locate")
    page.fill("#rm-lat", "46.5")
    page.fill("#rm-lon", "7.5")
    page.locator("#rm-lon").blur()
    page.click("#rm-spot-go")
    page.click("#rm-terrain-tools summary")
    status = page.locator("#rm-terrain-status")
    expect(status).to_contain_text("1 missing", timeout=20000)
    assert not calls
    page.click("#rm-terrain-fetch")
    expect(status).to_contain_text("1 downloaded")
    expect(page.locator("#rm-legend")).to_contain_text("410 m", timeout=20000)
    expect(page.locator("#rm-layer")).to_have_value("elevation_m")
    expect(page.locator("#rm-summary")).to_contain_text("Elevation only")
    expect(page.locator("#rm-terrain-fetch")).to_be_disabled()
    expect(page.locator("#rm-terrain-clear")).to_be_hidden()
    page.select_option("#rm-terrain-area", "50k")
    expect(status).to_contain_text("2 missing", timeout=15000)
    expect(page.locator("#rm-elevation")).to_be_enabled()
    page.select_option("#rm-terrain-area", "200k")  # coarse tiles, for the 3D map only
    expect(status).to_contain_text("1 of ", timeout=15000)
    expect(page.locator("#rm-elevation")).to_be_disabled()
    page.check("#rm-demo")
    expect(page.locator("#rm-summary")).to_contain_text("score at map centre", timeout=20000)
    expect(page.locator("#rm-terrain-fetch")).to_be_disabled()
    assert calls == [{"lat": ["46.5"], "lon": ["7.5"], "radius": ["15k"]}]


def test_older_dsp_without_measured_noise_does_not_break_the_panel(page):
    # The older DSP substituted demo data on an empty store and returned
    # neither measured.points nor layers.measured_db.
    url = re.compile(r"/api/rfmap\?")
    page.route(
        url,
        lambda r: r.fulfill(
            json={
                "source": "demo",
                "note": "Showing the made-up demo scene.",
                "layers": {"score": [[0.5]]},
            }
        ),
    )
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    page.select_option("#rm-layer", "measured_db")
    expect(page.locator("#rm-err")).to_contain_text("sdrbox and sdrdsp")
    expect(page.locator("#rm-summary")).to_be_empty()
    page.unroute(url)
    page.click("#rm-go")
    expect(page.locator("#rm-summary")).to_contain_text("no map yet", timeout=20000)
    expect(page.locator("#rm-err")).to_be_empty()


def test_browser_position_selects_the_terrain_area_without_downloading(page):
    page.context.grant_permissions(["geolocation"])
    # Use a different one-degree square from the shared server's HGT fixture.
    page.context.set_geolocation({"latitude": 28.27, "longitude": -16.64})
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    # Wait for initial map layout and station discovery before pointer input.
    expect(page.locator("#rm-data-text")).not_to_contain_text("checking", timeout=20000)
    page.click("#rm-locate")
    page.click("#rm-here")
    expect(page.locator("#rm-lat")).to_have_value("28.27")
    page.click("#rm-spot-go")
    page.click("#rm-terrain-tools summary")
    expect(page.locator("#rm-terrain-target")).to_contain_text("28.27, -16.64")
    expect(page.locator("#rm-terrain-status")).to_contain_text("1 missing", timeout=20000)
    expect(page.locator("#rm-terrain-fetch")).to_be_enabled()


def test_manual_location_stays_available_when_phone_gps_requires_https(page, server):
    api(server, "/api/devices/hackrf/free", "POST")
    log_in(page)
    page.add_init_script("Object.defineProperty(window, 'isSecureContext', {value: false});")
    go(page, "spectrum")
    show(page, "#rm-card")
    page.click("#rm-m-walk")
    expect(page.locator("#rm-m-err")).to_contain_text("trusted HTTPS")
    page.click("#rm-locate")
    page.click("#rm-here")
    expect(page.locator("#rm-pick-err")).to_contain_text("trusted HTTPS")
    page.fill("#rm-lat", "46.5")
    page.fill("#rm-lon", "7.5")
    page.locator("#rm-lon").blur()
    page.click("#rm-spot-go")
    expect(page.locator("#rm-spot-text")).to_contain_text("46.50000")


def test_survey_does_not_reuse_old_location_or_leave_watchers(page, server):
    api(server, "/api/devices/hackrf/free", "POST")
    log_in(page)
    page.add_init_script("""
        window.released = [];
        Object.defineProperty(navigator, "geolocation", {value: {
          watchPosition(success) {
            success({coords:{latitude:46,longitude:7,accuracy:10}, timestamp:Date.now()-60000});
            return 42;
          },
          clearWatch(n) { window.released.push(n); }
        }});
    """)
    go(page, "spectrum")
    show(page, "#rm-card")
    page.click("#rm-m-walk")
    expect(page.locator("#rm-m-status")).to_contain_text("fresh position")
    page.click("#rm-m-walk")
    assert page.evaluate("window.released") == [42]
    page.click("#rm-m-walk")
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    assert page.evaluate("window.released") == [42, 42]
