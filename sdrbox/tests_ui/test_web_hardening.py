"""Focused browser regressions for the dashboard security boundary and small screens."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import json
import os

import pytest
from test_dashboard import TOKEN
from test_dashboard import server as dashboard_server  # noqa: F401

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect


def launch(pw, **page_options):
    browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
    return browser, browser.new_page(**page_options)


def login(page):
    expect(page.locator("#login")).to_be_visible()
    page.fill("#login-token", TOKEN)
    page.click("#login button[type=submit]")
    expect(page.locator("#login")).to_be_hidden()


@pytest.mark.parametrize("stored", ["{bad", "{}"])
def test_corrupt_folded_storage_does_not_stop_dashboard_boot(dashboard_server, stored):
    with playwright.sync_playwright() as pw:
        browser, page = launch(pw)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script(f"localStorage.setItem('sdrbox.folded', {json.dumps(stored)});")
        page.goto(dashboard_server["url"])
        expect(page.locator("#login")).to_be_visible()
        assert errors == []
        browser.close()


def test_dashboard_treats_device_names_as_data(dashboard_server):
    with playwright.sync_playwright() as pw:
        browser, page = launch(pw)
        page.goto(dashboard_server["url"])
        login(page)
        expect(page.locator("#live")).to_have_text("live", timeout=15000)
        executed = page.evaluate(
            """async () => {
              const status = await (await fetch('/api/status')).json();
              const name = "x'];window.__sdrbox_xss=1;//";
              const station = status.stations[0];
              status.devices.push({name, key: name, driver: 'test', label: name,
                present: true, problem: null, active: null, stations: [station.name]});
              window.__sdrbox_xss = 0;
              render(status);
              const select = [...document.querySelectorAll('.device-choice')]
                .find((node) => node.dataset.device === name);
              select.dispatchEvent(new Event('change', {bubbles: true}));
              return window.__sdrbox_xss;
            }"""
        )
        assert executed == 0
        browser.close()


def test_map_treats_decoded_aircraft_labels_as_data(dashboard_server):
    attack = '<img src=x onerror="window.__sdrbox_xss=1">'

    def add_hostile_aircraft(route):
        response = route.fetch()
        if response.status != 200:
            route.fulfill(response=response)
            return
        payload = response.json()
        payload.setdefault("layers", {}).setdefault("adsb", []).append(
            {
                "id": "hostile-aircraft",
                "layer": "adsb",
                "ident": "TEST<script>",
                "label": attack,
                "points": [[payload["until"], 47.37, 8.54, 1200]],
                "stations": ["simulated"],
                "count": 1,
            }
        )
        route.fulfill(response=response, json=payload)

    with playwright.sync_playwright() as pw:
        browser, page = launch(pw)
        page.add_init_script("window.__sdrbox_xss = 0")
        page.route("**/api/map/traffic?*", add_hostile_aircraft)
        page.goto(dashboard_server["url"] + "/map")
        login(page)

        row = page.locator('tr[data-id="hostile-aircraft"]')
        expect(row).to_be_visible()
        expect(row).to_contain_text(attack)
        assert row.locator("img, script").count() == 0
        assert page.evaluate("window.__sdrbox_xss") == 0

        # The result list is a keyboard control, not only a mouse target.
        row.focus()
        row.press("Enter")
        expect(page.locator("#detail")).to_be_visible()
        expect(page.locator("#detail")).to_contain_text(attack)
        assert page.locator("#detail img, #detail script").count() == 0
        assert page.evaluate("window.__sdrbox_xss") == 0
        browser.close()


def test_kiosk_can_log_in_again_after_its_stream_is_closed(dashboard_server):
    with playwright.sync_playwright() as pw:
        browser, page = launch(pw)
        page.goto(dashboard_server["url"] + "/kiosk")
        login(page)
        expect(page.locator("#live")).to_have_text("live", timeout=15000)
        page.context.clear_cookies()
        page.evaluate("showLogin()")
        login(page)
        expect(page.locator("#live")).to_have_text("live", timeout=15000)
        browser.close()


def test_mobile_map_and_kiosk_keep_their_primary_controls_visible(dashboard_server):
    with playwright.sync_playwright() as pw:
        browser, page = launch(pw, viewport={"width": 375, "height": 667})
        page.goto(dashboard_server["url"] + "/map")
        login(page)
        assert page.locator("#mapbox").bounding_box()["height"] >= 280

        kiosk = browser.new_page(viewport={"width": 320, "height": 480})
        kiosk.goto(dashboard_server["url"] + "/kiosk")
        login(kiosk)
        last = kiosk.locator("#tabs button").last.bounding_box()
        assert kiosk.evaluate("document.documentElement.scrollWidth") <= 320
        assert last["x"] + last["width"] <= 320
        browser.close()


def test_https_kiosk_never_embeds_http_auxiliary_service(dashboard_server):
    with playwright.sync_playwright() as pw:
        browser, page = launch(pw)
        page.goto(dashboard_server["url"] + "/kiosk")
        login(page)
        result = page.evaluate(
            """() => {
              S.status = {...S.status, openwebrx_url: 'http://radio-box:8073'};
              configureOpenWebRX('https:');
              return {
                mixed: mixedActiveContent(S.status.openwebrx_url, 'https:'),
                frame: document.querySelector('#owrx-frame').getAttribute('src'),
                toggleHidden: document.querySelector('#owrx-toggle').hidden,
                linkHidden: document.querySelector('#owrx-open').hidden,
                link: document.querySelector('#owrx-open').href,
                note: document.querySelector('#owrx-note').textContent,
              };
            }"""
        )
        assert result["mixed"] is True
        assert result["frame"] == "about:blank"
        assert result["toggleHidden"] is True and result["linkHidden"] is False
        assert result["link"].startswith("http://")
        assert "cannot embed" in result["note"]
        assert page.locator("iframe[src^='http:']").count() == 0
        browser.close()
