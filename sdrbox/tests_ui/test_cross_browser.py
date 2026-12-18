"""Small compatibility checks in browsers that do not run the full UI suite."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import contextlib
import os

import pytest
from test_dashboard import TOKEN
from test_dashboard import server as dashboard_server  # noqa: F401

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


@pytest.mark.parametrize("browser_name", _browser_names())
def test_login_live_updates_storage_and_mobile_map(dashboard_server, browser_name, request):
    """Keep the non-Chromium gate small while crossing the important browser boundaries."""
    with playwright.sync_playwright() as pw:
        launch = getattr(pw, browser_name)
        options = {}
        if browser_name == "chromium" and os.environ.get("SDRBOX_CHROMIUM"):
            options["executable_path"] = os.environ["SDRBOX_CHROMIUM"]
        browser = launch.launch(**options)
        page = browser.new_page(viewport={"width": 375, "height": 667})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script("localStorage.setItem('sdrbox.folded', '{bad')")
        try:
            page.goto(dashboard_server["url"])
            expect(page.locator("#login")).to_be_visible()
            page.fill("#login-token", TOKEN)
            page.click("#login button[type=submit]")
            expect(page.locator("#login")).to_be_hidden()
            expect(page.locator("#live")).to_have_text("live", timeout=15000)
            expect(page.locator("#devices .card").first).to_be_visible()

            # Follow the survey shortcut on a phone. Only check the simulated
            # box's local tile inventory, even if a control changes in future.
            page.route(
                "**/api/rfmap/terrain*",
                lambda route: route.continue_() if route.request.method == "GET" else route.abort(),
            )
            page.click('a[data-page="spectrum"]')
            survey = page.locator('#jump a[href="#p-antenna-survey"]')
            survey.click()
            page.click("#sv-tiles")
            expect(page.locator("#rm-terrain-tools summary")).to_be_focused()
            expect(page.locator("#rm-terrain-area")).to_have_value("50k")
            expect(page.locator("#rm-terrain-status")).to_contain_text("missing", timeout=15000)
            page.go_back()
            expect(survey).to_have_attribute("aria-current", "location")
            expect(page.locator("#p-antenna-survey h2").first).to_be_in_viewport()

            # Carry the session across another page using the narrow tab strip.
            page.click("#map-link")
            page.wait_for_function("() => window.sdrmap?.state().traffic != null")
            expect(page.locator("#map")).to_be_visible()
            expect(page.locator("#zin")).to_have_attribute("aria-label", "Zoom in")
            assert page.locator("#mapbox").bounding_box()["height"] >= 280
            assert errors == []
        finally:
            with contextlib.suppress(Exception):
                page.screenshot(
                    path=f"/tmp/sdrbox-ui-{request.node.name}-{browser_name}.png",
                    full_page=True,
                )
            browser.close()
