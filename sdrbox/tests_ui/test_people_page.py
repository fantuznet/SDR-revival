"""People who log in by name: the form, the name at the top, controls that a role may not
use, and the People panel. The demo box with made-up people, at desktop and phone width."""

import io
import json
import os
import subprocess
import sys
import time
import urllib.request
from types import SimpleNamespace

import pytest
import yaml
from sdrbox.accounts import Accounts
from test_dashboard import EXAMPLE, TOKEN, expect, free_port, playwright

WIDTHS = {"desktop": {"width": 1280, "height": 900}, "phone": {"width": 390, "height": 844}}
PASSWORD = "a made up phrase 42"
OPERATOR = "This needs the operator role. An admin of this box can give it to you."


@pytest.fixture(scope="module")
def club(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("club")
    data = yaml.safe_load(EXAMPLE.read_text())
    for schedule in data["schedules"].values():
        schedule["enabled"] = False
    data["satellites"] = {"tle_file": str(EXAMPLE.parents[1] / "tests" / "data" / "sats.tle")}
    data["licence"] = {"country": "CH", "callsign": "HB9GUS"}
    (tmp / "stations.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    (tmp / "token").write_text(TOKEN + "\n")
    port = free_port()
    places = {"--data-dir": "data", "--db": "messages.db", "--health-log": "health.log",
              "--survey-dir": "survey", "--rfmap-dir": "rfmap", "--backup-dir": "backups",
              "--token-file": "token", "--accounts-file": "accounts.json",
              "--transmitters-file": "transmitters.json"}  # fmt: skip
    with (tmp / "server.log").open("w") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "sdrbox.cli", "--config", str(tmp / "stations.yaml"),
             "--simulate", "demo", "serve", "--port", str(port), "--allow-edit", "--allow-tx",
             *(x for k, v in places.items() for x in (k, str(tmp / v)))],
            stdout=log, stderr=subprocess.STDOUT,
            env={**os.environ, "SDRBOX_SDRDSP_PYTHON": sys.executable,
                 "SDRBOX_SDRDSP_DIR": str(EXAMPLE.parents[2])},
        )  # fmt: skip
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(200):
            try:
                with urllib.request.urlopen(url + "/api/auth", timeout=1):
                    break
            except OSError:
                assert proc.poll() is None, (tmp / "server.log").read_text()[-4000:]
                time.sleep(0.1)
        people = Accounts(tmp / "accounts.json", tmp / "transmitters.json")
        for name, role in (("anna", "admin"), ("bert", "operator"), ("clara", "viewer")):
            first = people.add(name, role)
            people.choose_password(people.log_in(name, first), first, PASSWORD)
        assert people.set_transmit("bert", "HB9XYZ", io.StringIO()) == 0
        yield SimpleNamespace(url=url, people=people)
    finally:
        proc.terminate()
        proc.wait(15)


@pytest.fixture(params=WIDTHS)
def browser(club, request):
    """Opens pages in one width; every script error fails the test."""
    with playwright.sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        errors = []

        def open_page(path="/", name=None, password=PASSWORD):
            pg = b.new_context(viewport=WIDTHS[request.param]).new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(club.url + path)
            if name:
                by_name(pg, name, password)
                expect(pg.locator("#login")).to_be_hidden()
            return pg

        yield SimpleNamespace(open=open_page, width=request.param)
        b.close()
        assert not errors, errors


def by_name(pg, name, password):
    pg.fill("#login-name", name)
    pg.fill("#login-password", password)
    pg.click("#login button[type=submit]")


def fits(pg):
    """Nothing makes the page wider than the screen."""
    return pg.evaluate("document.documentElement.scrollWidth <= innerWidth")


def people_panel(pg):
    # Panels above it grow when their answers come, and one off the screen asks nothing.
    def there():
        pg.evaluate("document.getElementById('p-people')?.scrollIntoView()")
        return pg.locator("#pe-list tr").count() > 1

    end = time.time() + 15
    while not there():
        assert time.time() < end
        pg.wait_for_timeout(200)
    return pg.locator("#p-people")


def test_first_login_with_a_password_from_somebody_else(club, browser):
    name = f"dora-{browser.width}"
    first = club.people.add(name, "viewer")
    pg = browser.open("/map")
    expect(pg.locator("#login-token")).to_be_hidden()
    by_name(pg, name, "not this one")
    expect(pg.locator("#login-err")).to_contain_text("Wrong name or password")
    by_name(pg, name.upper(), first)
    expect(pg.locator("#login-say")).to_contain_text(f"Welcome, {name}")
    pg.fill("#login-new", "short")
    pg.fill("#login-again", "shorter")
    pg.click("#login button[type=submit]")
    expect(pg.locator("#login-err")).to_contain_text("not the same")
    pg.fill("#login-again", "short")
    pg.click("#login button[type=submit]")
    expect(pg.locator("#login-err")).to_contain_text("at least 10")
    assert fits(pg)
    pg.fill("#login-new", PASSWORD)
    pg.fill("#login-again", PASSWORD)
    pg.click("#login button[type=submit]")
    expect(pg.locator("#login")).to_be_hidden()
    expect(pg.locator("#who-me")).to_have_text(name)
    pg.goto(club.url)
    expect(pg.locator("#who-me")).to_have_text(name)
    expect(pg.locator("#login")).to_be_hidden()


def test_a_viewer_looks_and_is_told_why_not_more(browser):
    pg = browser.open("/", "clara")
    start = pg.locator('#overview [data-action="start"]').first
    expect(start).to_be_visible()
    expect(pg.locator("#who-me")).to_have_text("clara")
    asked = []
    pg.on("request", lambda r: r.method == "POST" and asked.append(r.url))
    start.click()
    expect(pg.locator("#who-note")).to_have_text(OPERATOR)
    assert start.get_attribute("title") == OPERATOR and not asked
    assert float(start.evaluate("e => getComputedStyle(e).opacity")) < 0.6
    assert fits(pg)
    pg.goto(browser_url(pg) + "/decode")
    expect(pg.locator("#live")).to_have_text("live", timeout=15000)
    expect(pg.locator("#p-message-log")).to_be_attached()
    expect(pg.locator("#p-pagers")).to_have_count(0)
    # Enter in a form is the same as its button.
    pg.goto(browser_url(pg) + "/tx")
    expect(pg.locator("#off-title")).to_have_text("You may not transmit on this box.")
    pg.locator("#arm").click()
    expect(pg.locator("#who-note")).to_contain_text("sudo sdrbox user transmit")
    assert not asked


def browser_url(pg):
    return pg.evaluate("location.origin")


def test_an_operator_starts_stations_under_their_name(club, browser):
    pg = browser.open("/", "bert")
    asked = []
    pg.on("request", lambda r: r.method == "POST" and asked.append(r.url))
    pg.locator('#stations [data-action="stop"]').first.click()
    expect(pg.locator("#error")).to_be_empty()
    assert asked and "/stop" in asked[0]
    expect(pg.locator("#add-station")).to_be_hidden()
    pg.goto(club.url + "/tx")  # bert may transmit
    expect(pg.locator("#off")).to_be_hidden()
    expect(pg.locator("#arm")).to_be_enabled()
    expect(pg.locator("#t-device option")).to_have_count(2)  # the radios are there
    pg.fill("#t-freq", "432.5M")
    pg.check("#t-dummy")
    pg.click("#arm")
    expect(pg.locator("#armed-left")).to_contain_text("armed by bert", timeout=20000)
    pg.get_by_role("button", name="Disarm").click()
    expect(pg.locator("#armed")).to_be_hidden()
    expect(pg.locator("#audit")).to_contain_text("bert (HB9XYZ)")


def test_an_admin_adds_and_removes_people(club, browser):
    pg = browser.open("/system", "anna")
    panel = people_panel(pg)
    name = f"emil-{browser.width}"
    pg.fill("#pe-name", name)
    pg.select_option("#pe-role", "operator")
    pg.click("#pe-add")
    first = pg.locator("#pe-password").text_content()
    assert club.people.log_in(name, first).role == "operator"
    row = panel.locator("tr", has_text=name)
    expect(row).to_contain_text("has not chosen a password yet")
    row.locator("select").select_option("viewer")
    expect(row.locator("select")).to_have_value("viewer")
    row.get_by_role("button", name="Switch off").click()
    expect(row).to_contain_text("switched off")
    assert fits(pg)
    row.get_by_role("button", name="Remove").click()
    row.get_by_role("button", name="Click again").click()
    expect(panel.locator("tr", has_text=name)).to_have_count(0)
    # Who may transmit gets a new password on the box only.
    panel.locator("tr", has_text="bert").get_by_role("button", name="New password").click()
    expect(pg.locator("#pe-err")).to_contain_text("sudo sdrbox user password bert")


def test_a_press_during_another_change_is_not_lost(club, browser):
    """On a slow box the answer to a new role can take longer than the way to the next button."""
    name = f"hugo-{browser.width}"
    club.people.add(name, "operator")
    pg = browser.open("/system", "anna")
    row = people_panel(pg).locator("tr", has_text=name)
    held = []
    pg.route(f"**/api/people/{name}/role", held.append)
    row.locator("select").select_option("viewer")
    off = row.get_by_role("button", name="Switch off")
    off.click()
    off.click()  # impatient: the same change is sent once
    sent = []
    pg.on("request", lambda r: r.method == "POST" and sent.append(r.url.rsplit("/", 1)[1]))
    assert held
    held[0].continue_()
    expect(row).to_contain_text("switched off")
    expect(row.locator("select")).to_have_value("viewer")
    assert sent == ["off"]


def test_a_change_of_role_reaches_an_open_page(club, browser):
    name = f"fred-{browser.width}"
    first = club.people.add(name, "operator")
    club.people.choose_password(club.people.log_in(name, first), first, PASSWORD)
    pg = browser.open("/decode", name)
    expect(pg.locator("#p-pagers")).to_be_attached()
    expect(pg.locator("#live")).to_have_text("live", timeout=15000)
    club.people.set_role(name, "viewer")
    expect(pg.locator("#p-pagers")).to_have_count(0, timeout=20000)  # loaded again
    expect(pg.locator("#live")).to_have_text("live", timeout=15000)
    club.people.remove(name)
    expect(pg.locator("#login")).to_be_visible(timeout=20000)


def test_a_person_changes_their_password_and_the_token_still_works(club, browser):
    name = f"gina-{browser.width}"
    first = club.people.add(name, "viewer")
    club.people.choose_password(club.people.log_in(name, first), first, PASSWORD)
    pg = browser.open("/", name)
    pg.click("#who-me")
    for field, text in (("old", PASSWORD), ("new", "another phrase 43"), ("again", "typo")):
        pg.fill(f"#who-{field}", text)
    pg.click("#who-form button[type=submit]")
    expect(pg.locator("#who-err")).to_contain_text("not the same")
    pg.fill("#who-again", "another phrase 43")
    pg.click("#who-form button[type=submit]")
    expect(pg.locator("#who-dlg")).to_be_hidden()
    assert club.people.log_in(name, "another phrase 43")
    pg.click("#who-me")
    pg.click("#who-out")
    expect(pg.locator("#login-name")).to_be_visible()
    pg.click("#login-other")
    pg.fill("#login-token", TOKEN)
    pg.click("#login button[type=submit]")
    expect(pg.locator("#login")).to_be_hidden()
    expect(pg.locator("#who-me")).to_have_text("box token")
    assert json.loads(pg.evaluate("fetch('/api/auth').then(r => r.text())"))["you"]["name"] == ""
