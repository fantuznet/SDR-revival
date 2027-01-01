"""Small compatibility checks in browsers that do not run the full UI suite."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import contextlib
import os

import pytest
from test_dashboard import TOKEN, show
from test_dashboard import server as dashboard_server  # noqa: F401
from test_theme_phone import brightest, watch_size_loops

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect


def _browser_names() -> list[str]:
    names = [
        name.strip()
        for name in os.environ.get("SDRBOX_SMOKE_BROWSERS", "chromium").split(",")
        if name.strip()
    ]
    unknown = set(names) - {"chromium", "firefox", "webkit"}
    if not names or unknown:
        raise ValueError(f"invalid SDRBOX_SMOKE_BROWSERS: {sorted(unknown)}")
    return names


def _launch(pw, browser_name):
    options = {}
    if browser_name == "chromium" and os.environ.get("SDRBOX_CHROMIUM"):
        options["executable_path"] = os.environ["SDRBOX_CHROMIUM"]
    return getattr(pw, browser_name).launch(**options)


def _check_phone_position(page, origin):
    """Use the browser's secure loopback context and simulated coordinates."""
    assert page.evaluate("window.isSecureContext")
    page.context.grant_permissions(["geolocation"], origin=origin)
    page.context.set_geolocation({"latitude": 28.27, "longitude": -16.64})
    page.click("#rm-locate")
    page.click("#rm-here")
    expect(page.locator("#rm-lat")).to_have_value("28.27")
    expect(page.locator("#rm-lon")).to_have_value("-16.64")
    # Cancelling must restore the survey instead of leaving a picker map.
    legend = page.locator("#rm-legend")
    expect(legend).to_contain_text("km wide")
    page.click("#rm-pick-cancel")
    expect(legend).not_to_contain_text("km wide")
    expect(page.locator("#rm-terrain-check")).to_be_enabled(timeout=15000)

    # Native timeouts and permission prompts vary by platform. Inject just
    # the two error callbacks, retaining the page's normal permission checks.
    page.evaluate("""() => {
        const codes = [1, 3];
        navigator.geolocation.getCurrentPosition = (_, reject) => reject({code: codes.shift()});
    }""")
    page.click("#rm-locate")
    error = page.locator("#rm-pick-err")
    for message in ("Location permission denied", "Position timed out"):
        page.click("#rm-here")
        expect(error).to_contain_text(message)
        expect(error).to_contain_text("enter coordinates")
        expect(error).not_to_contain_text("HTTPS")
    page.fill("#rm-lat", "-34.75")
    page.fill("#rm-lon", "-58.5")
    page.locator("#rm-lon").blur()
    expect(error).to_be_empty()
    page.click("#rm-spot-go")
    expect(page.locator("#rm-spot-text")).to_contain_text("-34.75000, -58.50000")


@pytest.mark.parametrize("browser_name", _browser_names())
def test_resize_loop_reports_page_and_callback(browser_name):
    """Make one real loop in isolation. The dashboard smoke check must still reject every loop."""
    with playwright.sync_playwright() as pw:
        browser = _launch(pw, browser_name)
        try:
            page = browser.new_page()
            loops = watch_size_loops(page)
            page.route(
                "**/*",
                lambda route: route.fulfill(
                    content_type="text/html",
                    body="""<div id="probe"></div>
                    <script>
                    const box = document.getElementById("probe");
                    new ResizeObserver(function previousFrame(entries, observer) {
                      observer.disconnect();
                      requestAnimationFrame(() => {
                        new ResizeObserver(function watchProbe() {}).observe(box);
                        new ResizeObserver(function resizeProbe() {
                          if (!box.style.width) box.style.width = "40px";
                        }).observe(box);
                      });
                    }).observe(box);
                    </script>""",
                ),
            )
            with page.expect_console_message(
                lambda m: m.text.startswith("size loop"), timeout=15000
            ):
                page.goto("http://127.0.0.1/resize-check")
            assert loops and "size loop on /resize-check" in loops[0]
            assert "resizeProbe [probe]" in loops[0]
            assert "watchProbe [probe]" in loops[0]
            assert "previousFrame [probe]" not in loops[0]
        finally:
            browser.close()


@pytest.mark.parametrize("browser_name", _browser_names())
def test_login_live_updates_storage_and_mobile_map(dashboard_server, browser_name, request):
    """Keep the non-Chromium gate small while crossing the important browser boundaries."""
    with playwright.sync_playwright() as pw:
        browser = _launch(pw, browser_name)
        page = browser.new_page(viewport={"width": 375, "height": 667})
        errors = []
        page.on("pageerror", lambda error: errors.append(f"{error} {error.stack}"))
        loops = watch_size_loops(page)
        page.add_init_script("localStorage.setItem('sdrbox.folded', '{bad')")
        try:
            page.goto(dashboard_server["url"])
            expect(page.locator("#login")).to_be_visible()
            page.fill("#login-token", TOKEN)
            page.click("#login button[type=submit]")
            expect(page.locator("#login")).to_be_hidden()
            expect(page.locator("#live")).to_have_text("live", timeout=15000)
            expect(page.locator("#devices .card").first).to_be_visible()

            # The snapshot and the planner must work without live receiver access.
            # The first scroll starts lazy panels above the button. Let them draw
            # before the real click, just as the dedicated diagnostics test does.
            show(page, "#rh-refresh")
            with page.expect_response("**/api/system/receivers", timeout=15000) as snapshot:
                page.locator("#rh-refresh").click()
            assert snapshot.value.ok, snapshot.value.status
            expect(page.locator("#rh-time")).to_contain_text("Simulation")
            expect(page.locator("#rh-results")).to_contain_text("rtl-v3")

            # Follow the survey shortcut on a phone. Only check the simulated
            # box's local tile inventory, even if a control changes in future.
            page.route(
                "**/api/rfmap/terrain*",
                lambda route: route.continue_() if route.request.method == "GET" else route.abort(),
            )
            page.click('a[data-page="spectrum"]')
            survey = page.locator('#jump a[href="#p-antenna-survey"]')
            survey.click()
            # The link to the tiles comes with the panel's first picture (#641).
            show(page, "#sv-wizard")
            page.click("#sv-wizard > summary")  # on a phone the questions wait to be opened
            page.click("#sv-tiles")
            expect(page.locator("#rm-terrain-tools summary")).to_be_focused()
            expect(page.locator("#rm-terrain-area")).to_have_value("50k")
            expect(page.locator("#rm-terrain-status")).to_contain_text("missing", timeout=15000)
            page.go_back()
            expect(survey).to_have_attribute("aria-current", "location")
            expect(page.locator("#p-antenna-survey h2").first).to_be_in_viewport()

            stations = dashboard_server["stations"]
            before = stations.read_bytes()
            _check_phone_position(page, dashboard_server["url"])
            assert stations.read_bytes() == before

            page.click('#jump a[href="#p-direction-finding"]')
            page.select_option("#df-form [name=clock]", "reference")
            page.click("#df-form [type=submit]")
            expect(page.locator("#df-result")).to_contain_text("Switched levels")
            page.select_option("#df-form [name=method]", "pair")
            expect(page.locator("#df-result")).to_be_empty()

            # Carry the session across another page using the narrow tab strip.
            page.click("#map-link")
            page.wait_for_function("() => window.sdrmap?.state().traffic != null")
            expect(page.locator("#map")).to_be_visible()
            expect(page.locator("#zin")).to_have_attribute("aria-label", "Zoom in")
            assert page.locator("#mapbox").bounding_box()["height"] >= 280

            # Night: red light only, in this browser's way of mixing colours too.
            page.locator("#theme").select_option("night")
            for path in ("/map", "/point", "/"):
                page.goto(dashboard_server["url"] + path)
                expect(page.locator("#pages a[aria-current=page]")).to_be_visible()
                page.wait_for_timeout(1000)
                red, green, blue = brightest(browser, page.screenshot())
                assert red > 150 and max(green, blue) <= 2, (path, red, green, blue)
            page.locator("#stations button[data-action=edit]").first.click()
            expect(page.locator("#edit-dlg")).to_be_visible()
            red, green, blue = brightest(browser, page.screenshot())
            assert red > 150 and max(green, blue) <= 2, ("dialog", red, green, blue)
            # WebKit also emits a generic pageerror. Keep the frame details visible in pytest -q.
            assert not (loops or errors), "\n".join(loops + errors)
        finally:
            with contextlib.suppress(Exception):
                page.screenshot(
                    path=f"/tmp/sdrbox-ui-{request.node.name}-{browser_name}.png",
                    full_page=True,
                )
            browser.close()
