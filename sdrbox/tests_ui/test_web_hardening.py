"""Focused browser regressions for the dashboard security boundary and small screens."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import json
import os
import re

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
        aircraft = payload.setdefault("layers", {}).setdefault("adsb", [])
        aircraft.append(
            {
                "id": "earlier-row",
                "layer": "adsb",
                "ident": "FIRST",
                "points": [[payload["until"], 47.38, 8.56, 1100]],
                "stations": ["simulated"],
                "count": 1,
            }
        )
        aircraft.append(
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
        # Extras and traffic update independently. Force the sidebar redraw
        # between focus and activation, then use the keyboard without refocusing.
        row.focus()
        page.evaluate("window.dispatchEvent(new Event('sdrbox-theme'))")
        expect(row).to_be_focused()
        # Change the order without giving focus to the filter. An update
        # must never silently transfer keyboard activation to another track.
        for query in ("TEST<script>", ""):
            page.locator("#filter").evaluate(
                "(el, q) => { el.value = q; el.dispatchEvent(new Event('input')); }", query
            )
            expect(row).to_be_focused()
        page.keyboard.press("Enter")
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


@pytest.mark.parametrize("path", ["/", "/map", "/point", "/tx", "/kiosk"])
def test_first_login_on_small_screen(dashboard_server, path):
    with playwright.sync_playwright() as pw:
        browser, page = launch(pw, viewport={"width": 360, "height": 400})
        page.goto(dashboard_server["url"] + path)
        panel = page.locator("#login")
        expect(panel).to_be_visible()
        field = panel.locator("#login-token")
        expect(field).to_have_attribute("type", "password")
        field.fill("   ")
        panel.locator("[type=submit]").click()
        expect(panel.locator("#login-err")).to_contain_text("Paste")
        panel.locator("summary").click()
        expect(panel.locator("details")).to_contain_text("systemctl restart sdrbox")
        assert panel.locator("form").evaluate("f => f.scrollWidth <= f.clientWidth")
        field.fill("  " + TOKEN + "  ")
        panel.get_by_role("button", name="Show token").click()
        expect(field).to_have_attribute("type", "text")
        panel.get_by_role("button", name="Hide token").click()
        expect(field).to_have_attribute("type", "password")
        panel.get_by_role("button", name="Show token").click()
        with page.expect_request("**/api/login") as submitted:
            field.press("Enter")
        assert submitted.value.post_data_json == {"token": TOKEN}
        expect(panel).to_be_hidden()
        expect(field).to_have_attribute("type", "password")
        expect(field).to_have_value("")
        browser.close()


ASK = "(url) => void api(url).catch(() => {})"


@pytest.mark.parametrize(
    "path, url, ask",
    [
        ("/", "/api/status", lambda page: page.evaluate(ASK, "/api/status")),
        ("/tx", "/api/tx/console", lambda page: page.evaluate(ASK, "/api/tx/console")),
        ("/kiosk", "/api/status", lambda page: page.evaluate(ASK, "/api/status")),
        # These two ask by themselves as soon as they are open.
        ("/map", "/api/map/traffic", None),
        ("/point", "/api/fox", None),
    ],
)
def test_a_refusal_from_before_the_login_does_not_ask_for_it_again(
    dashboard_server, path, url, ask
):
    """A slow box can refuse what the page asked before the login only after it."""
    late = []

    def keep_the_first(route):
        if late:
            route.continue_()
        else:
            late.append((route, route.fetch()))

    with playwright.sync_playwright() as pw:
        browser, page = launch(pw)
        page.route(re.compile(re.escape(url) + r"(\?|$)"), keep_the_first)
        page.goto(dashboard_server["url"] + path)
        expect(page.locator("#login")).to_be_visible()
        if ask:
            ask(page)
        for _ in range(100):
            if late:
                break
            page.wait_for_timeout(50)
        login(page)
        route, answer = late[0]
        assert answer.status == 401
        with page.expect_response(lambda response: response.status == 401):
            route.fulfill(response=answer)
        page.wait_for_timeout(300)
        expect(page.locator("#login")).to_be_hidden()
        # A login that has ended since is asked for as before.
        page.context.clear_cookies()
        if path == "/point":
            page.fill("#h-name", "other")
            page.press("#h-name", "Enter")
        elif ask:
            ask(page)
        expect(page.locator("#login")).to_be_visible(timeout=15000)
        browser.close()
