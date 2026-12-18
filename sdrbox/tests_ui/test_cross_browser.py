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

            # The same authenticated browser context must carry the session to
            # another application page and retain usable primary controls at a
            # narrow viewport.
            page.goto(dashboard_server["url"] + "/map")
            page.wait_for_function("() => window.sdrmap?.state().traffic !== null")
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
