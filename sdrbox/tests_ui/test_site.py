"""The demo website (GitHub Pages) in a real browser.

Builds the site with tools/make_site.py --quick (or uses SDRBOX_SITE, a folder
it already built) and opens every page: no script errors, and each replay
shows what it should. Map tiles are answered locally with a blank picture, so
the test needs no network.

Run: pytest -q tests_ui/test_site.py   (needs the same packages as test_dashboard.py)
"""

import functools
import http.server
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

ROOT = Path(__file__).resolve().parents[2]
# A 1x1 transparent PNG for every map tile.
BLANK_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360606060000000050001a5f645400000000049454e44ae426082"
)


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    out = os.environ.get("SDRBOX_SITE")
    if out:
        folder = Path(out)
    else:
        folder = tmp_path_factory.mktemp("site") / "_site"
        subprocess.run(
            [sys.executable, str(ROOT / "tools" / "make_site.py"), "--quick", "--out", str(folder)],
            check=True,
            cwd=ROOT,
        )
    handler = functools.partial(QuietHandler, directory=str(folder))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield {"url": f"http://127.0.0.1:{httpd.server_address[1]}", "dir": folder}
    httpd.shutdown()


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def open_page(site, request):
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        pg = browser.new_page(viewport={"width": 1280, "height": 900})
        errors = []
        pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.route(
            "https://tile.openstreetmap.org/**",
            lambda route: route.fulfill(
                body=BLANK_PNG,
                content_type="image/png",
                headers={"Access-Control-Allow-Origin": "*"},  # as the real one: Map reads them
            ),
        )

        def go(path):
            pg.goto(f"{site['url']}/{path}")
            return pg

        yield go
        pg.screenshot(path=f"/tmp/sdrbox-ui-{request.node.name}.png", full_page=True)
        browser.close()
        assert errors == [], errors


def test_overview_links_every_demo(open_page, site):
    pg = open_page("index.html")
    expect(pg.locator(".demo-card")).to_have_count(5)
    for href in pg.locator(".demo-card").evaluate_all(
        "els => els.map(e => e.getAttribute('href'))"
    ):
        target = site["dir"] / href
        assert target.exists(), href
    expect(pg.locator(".top nav a")).to_have_count(6)


def test_tdoa_hunt_replays_fixes(open_page):
    pg = open_page("tdoa.html")
    expect(pg.locator("#fix")).to_contain_text("Error")
    expect(pg.locator("#delays tr")).to_have_count(5)  # header + 4 nodes
    # Hyperbolas, track and markers are SVG paths in Leaflet's overlay pane.
    assert pg.locator(".leaflet-overlay-pane path").count() > 5
    pg.locator("#show-plan").check()
    expect(pg.locator(".leaflet-image-layer")).to_have_count(1)
    first = pg.locator("#fix").inner_text()
    pg.locator(".player input[type=range]").fill("900")
    expect(pg.locator("#fix")).not_to_have_text(first)


def test_adsb_shows_aircraft(open_page):
    pg = open_page("adsb.html")
    expect(pg.locator("#planes tr").nth(2)).to_be_visible()
    assert pg.locator(".leaflet-marker-pane svg").count() >= 2
    expect(pg.locator("#sync")).to_contain_text("pi-north")


def test_signals_waterfall_scrolls(open_page):
    pg = open_page("signals.html")
    expect(pg.locator("#scene tr")).to_have_count(6)  # header + 5 emitters
    pg.wait_for_function(
        "() => document.querySelector('.player span').textContent.startsWith('1.')"
    )
    lit = pg.evaluate(
        "() => { const c = document.getElementById('wf'), d = c.getContext('2d')"
        ".getImageData(0, 0, c.width, 40).data; let n = 0;"
        " for (let i = 0; i < d.length; i += 4) if (d[i] + d[i+1] + d[i+2] > 120) n++; return n; }"
    )
    assert lit > 100


def test_inventions_every_demo_has_a_card(open_page, site):
    pg = open_page("inventions.html")
    inventions = json.loads((site["dir"] / "data" / "inventions.json").read_text())
    expect(pg.locator("#cards > .card")).to_have_count(len(inventions))
    expect(pg.locator("#cards")).not_to_contain_text("demo failed")
    assert pg.locator(".leaflet-overlay-pane path").count() > 10  # ISM census on the map


def test_dashboard_replay_is_the_real_page(open_page):
    pg = open_page("dashboard/")
    expect(pg.locator("#live")).to_have_text("replay", timeout=10_000)
    assert pg.locator("#devices .card").count() >= 5
    expect(pg.locator("#stations tr").nth(3)).to_be_visible()
    expect(pg.locator("#feed .msg").first).to_be_visible()
    # Buttons only say that this is a replay.
    pg.locator("#stations button", has_text="Stop").first.click()
    expect(pg.locator("#replay-notice")).to_be_visible()
    # The page tabs lead to the other pages of the same replay.
    pg.locator('#pages a[data-page="track"]').click()
    expect(pg).to_have_url(re.compile(r"dashboard/track\.html$"))
    expect(pg.locator("#tdoa-map circle").first).to_be_attached()
    expect(pg.locator("#devices")).to_be_hidden()


@pytest.mark.parametrize(
    "page, shows",
    [
        ("index", {"#devices .card": 6, "#stations tr": 5}),
        ("decode", {"#sn-grid > *": 8, "#tt-carriers tr": 4}),
        (
            "track",
            {"#fx-related *": 1, "#gd-catches tr": 5, "#tk-catches tr": 2, "#tk-table tr": 20},
        ),
        ("spectrum", {"#rm-sites tr": 2, "#sv-list tr": 3, "#r3-compass svg": 1}),
        ("ham", {"#hw-body table": 2}),
        ("lab", {"#wb-caps tr[data-id]": 3}),
        ("system", {"#sy-bt tr": 2}),
        ("map", {}),
        ("tx", {"#off-why li": 3}),
        ("kiosk", {}),
    ],
)
def test_dashboard_pages_find_every_answer(open_page, page, shows):
    """No panel asks for something that tools/site_record.py did not record."""
    pg = open_page(f"dashboard/{page}.html")
    for selector, least in shows.items():
        expect(pg.locator(selector).nth(least - 1)).to_be_attached(timeout=15_000)
    pg.wait_for_timeout(3000)
    assert pg.evaluate("[...window.SDRBOX_MISSING]") == []
    expect(pg.locator("body")).not_to_contain_text("not in this recording")
    expect(pg.locator("body")).not_to_contain_text("[object Object]")


def test_dashboard_replay_keeps_the_time_of_the_recording(open_page, site):
    """Months later the panels still say "3 min ago", and go on after the last frame."""
    rec = json.loads((site["dir"] / "data" / "dashboard.json").read_text())
    pg = open_page("dashboard/")
    assert abs(pg.evaluate("Date.now() / 1000") - rec["started"]) < 60
    assert abs(pg.evaluate("new Date().getTime() / 1000") - rec["started"]) < 60
    assert pg.evaluate("new Date(0).getTime()") == 0
    pg.evaluate("document.getElementById('replay-speed').value = '4'")
    pg.locator("#replay-speed").dispatch_event("change")
    pg.wait_for_function(f"Date.now() / 1000 > {rec['started'] + rec['frames'][-1]['t'] + 8}")
    newest = pg.evaluate(
        "fetch('/api/feed?limit=60').then(r => r.json())"
        ".then(f => Date.now() / 1000 - Math.max(...f.map(m => m.received)))"
    )
    assert newest < rec["frames"][-1]["t"] + 5


def test_dashboard_replay_plays_the_live_spectrum_and_self_tests(open_page):
    pg = open_page("dashboard/spectrum.html")
    expect(pg.locator("#sp-go")).to_have_text("Retune", timeout=15_000)
    expect(pg.locator("#sp-info")).to_contain_text("simulated", timeout=10_000)
    pg.goto(pg.url.replace("spectrum.html", "decode.html"))
    pg.locator("#tt-demo").click(timeout=10_000)
    expect(pg.locator("#replay-notice")).to_contain_text("Recorded answer")
    expect(pg.locator("#tt-demores")).to_contain_text("Decoder works")


def test_dashboard_lab_replays_capture_waterfall(open_page):
    pg = open_page("dashboard/lab.html")
    pg.locator("#wb-caps tr[data-id]").first.click(timeout=10_000)
    expect(pg.locator("#wb-axis")).to_contain_text("per pixel", timeout=10_000)
    pg.locator("#wb-len").fill("0.1")
    pg.locator("#wb-show").click()
    expect(pg.locator("#wb-axis")).to_contain_text("not in this recording")


def test_dashboard_spectrum_replays_rfmap_demo(open_page):
    """The replay keeps the empty real view and explicit demo town distinct."""
    pg = open_page("dashboard/spectrum.html")
    expect(pg.locator('#pages a[data-page="spectrum"]')).to_have_attribute("aria-current", "page")
    expect(pg.locator("#rm-note")).to_contain_text("Made-up demo town", timeout=10_000)
    expect(pg.locator("#rm-summary")).to_contain_text("score at map centre")
    assert pg.locator("#rm-sites tr").count() > 1

    pg.locator("#rm-demo").uncheck()
    expect(pg.locator("#rm-summary")).to_contain_text("no map yet", timeout=10_000)


def test_dashboard_replays_the_3d_reception_map(open_page):
    """The recorded receptions, one recorded path; other filters say that they
    are not in the recording instead of showing something else."""
    pg = open_page("dashboard/spectrum.html")
    pg.locator("#r3-card").scroll_into_view_if_needed()
    expect(pg.locator("#r3-compass svg")).to_be_visible(timeout=15_000)
    expect(pg.locator("#r3-new")).to_be_disabled()
    pg.locator("#r3-best").click()
    expect(pg.locator("#r3-verdict")).to_contain_text("Not in direct sight", timeout=10_000)
    expect(pg.locator("#r3-trend svg")).to_have_count(2, timeout=10_000)
    pg.locator("#r3-live").check()
    expect(pg.locator("#r3-now")).to_contain_text("direct", timeout=10_000)
    pg.locator("#r3-go").click()  # 15 m, here: the comparison in the recording
    expect(pg.locator("#r3-verdict2")).to_be_visible(timeout=10_000)
    pg.locator("#r3-h").fill("22")
    pg.locator("#r3-go").click()
    expect(pg.locator("#r3-planned")).to_contain_text("one comparison only")
    pg.locator("#r3-find").click()
    expect(pg.locator("#r3-spots")).to_contain_text("one search only")
    pg.locator("#r3-h").fill("15")
    pg.locator("#r3-find").click()
    expect(pg.locator("#r3-spots tr")).to_have_count(7, timeout=10_000)
    expect(pg.locator("#r3-kml")).to_be_hidden()
    pg.select_option("#r3-kind", "aprs")
    expect(pg.locator("#r3-err")).to_contain_text("not in this recording")


def test_dashboard_system_page_replays(open_page):
    """The System page draws every panel from the recording; its buttons
    only say that this is a replay."""
    pg = open_page("dashboard/system.html")
    expect(pg.locator('#pages a[data-page="system"]')).to_have_attribute("aria-current", "page")
    expect(pg.locator("#sy-st")).to_contain_text("Data folder", timeout=10_000)
    expect(pg.locator("#sy-bk-list")).to_contain_text("No backups in this folder yet")
    expect(pg.locator("#sy-bt tr").nth(1)).to_be_visible()
    expect(pg.locator("#sy-al")).to_contain_text("No alerts: section")
    expect(pg.locator("#sy-ho")).to_contain_text("Board:")
    pg.click("#sy-dr-go")
    expect(pg.locator("#replay-notice")).to_be_visible()
    expect(pg.locator("#sy-dr-err")).to_contain_text("recorded demo")
