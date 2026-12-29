"""The demo website (GitHub Pages) in a real browser.

Builds the site with tools/make_site.py --quick (or uses SDRBOX_SITE, a folder
it already built) and opens every page: no script errors, and each replay
shows what it should. Map tiles are answered locally with a blank picture, so
the test needs no network.

Run: pytest -q tests_ui/test_site.py   (needs the same packages as test_dashboard.py)
"""

import base64
import contextlib
import functools
import http.server
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from xml.etree import ElementTree

import pytest

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

# Building the site takes a minute: with several workers one of them runs this file.
pytestmark = pytest.mark.xdist_group("site")

ROOT = Path(__file__).resolve().parents[2]
PROJECT_LINK = 'a[href="https://github.com/fantuznet/SDR-revival"]'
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
        # Kept for the CI artifact when a test fails. A busy computer may not manage it in time:
        # what the test found counts.
        with contextlib.suppress(playwright.Error):
            pg.screenshot(
                path=f"/tmp/sdrbox-ui-{request.node.name}.png", full_page=True, timeout=10_000
            )
        browser.close()
        assert errors == [], errors


def targets(pg, selector):
    """The files a page's links lead to."""
    links = pg.locator(selector).evaluate_all("els => els.map(e => e.getAttribute('href'))")
    return {h.split("#")[0].split("?")[0] for h in links if h and "://" not in h} - {""}


def test_overview_links_every_demo(open_page, site):
    pg = open_page("index.html")
    expect(pg.locator(f".top {PROJECT_LINK}")).to_be_visible()
    pages = targets(pg, "main a")
    assert {"tdoa.html", "adsb.html", "signals.html", "inventions.html"} <= pages
    assert {"measured.html", "decoders.html", "dashboard/map.html"} <= pages
    for href in pages | targets(pg, ".top nav a"):
        assert (site["dir"] / href).exists(), href
    expect(pg.locator(".top nav a")).to_have_count(8)
    assert pg.locator(".demo-card:visible").count() > 20
    # The pictures are taken at the build (--pictures); without them nothing is broken.
    build = json.loads((site["dir"] / "data" / "build.json").read_text())
    for name in pg.locator("img[data-card]").evaluate_all("els => els.map(e => e.dataset.card)"):
        shown = pg.locator(f'img[data-card="{name}"]')
        if name in build["pictures"]:
            shown.scroll_into_view_if_needed()
            pg.wait_for_function(
                'n => document.querySelector(`img[data-card="${n}"]`).naturalWidth > 300', arg=name
            )
        else:
            expect(shown).to_be_hidden()


OWN_PAGES = ("index", "measured", "decoders", "tdoa", "adsb", "signals", "inventions")


@pytest.mark.parametrize("page", OWN_PAGES)
def test_own_pages_fit_a_phone(open_page, page):
    pg = open_page(f"{page}.html")
    pg.set_viewport_size({"width": 390, "height": 800})
    pg.reload()
    pg.wait_for_timeout(1000)
    assert pg.evaluate("document.documentElement.scrollWidth") <= 390
    # Another phone, another font: some are a good deal wider.
    pg.add_style_tag(content="body { letter-spacing: 1px }")
    assert pg.evaluate("document.documentElement.scrollWidth") <= 390


def test_front_page_stays_short_on_a_phone(open_page):
    """Its pictures stand side by side in rows to swipe, each wide enough to read (#316)."""
    pg = open_page("index.html")
    pg.set_viewport_size({"width": 390, "height": 844})
    # CI's font is wider than most: test with a wide one everywhere.
    pg.add_style_tag(content="body { font-family: 'DejaVu Sans' !important; letter-spacing: 1px }")
    pg.evaluate(
        "document.querySelectorAll('[data-card]').forEach((i) => { i.src = 'assets/icon.svg'; })"
    )
    assert pg.evaluate("document.documentElement.scrollWidth") <= 390
    assert pg.evaluate("document.documentElement.scrollHeight") < 8000
    rows = pg.locator(".row")
    assert rows.count() == 5
    for i in range(5):
        wide, inside, card = rows.nth(i).evaluate(
            "e => [e.scrollWidth, e.clientWidth, e.querySelector('img').clientWidth]"
        )
        assert wide > inside and card >= 250


def test_measured_page_shows_the_real_radios(open_page, site):
    pg = open_page("measured.html")
    expect(pg.locator("#chart-clocks circle")).to_have_count(5)
    expect(pg.locator("#chart-offset path")).to_have_count(6)
    expect(pg.locator(".source a").first).to_be_visible()
    assert "undefined" not in pg.locator("main").inner_text()

    real = json.loads((site["dir"] / "captures" / "coverage.json").read_text())
    expect(pg.locator("#coverage-place")).to_have_text(real["place"])
    squares = pg.locator("#coverage-map .leaflet-overlay-pane path")
    every = squares.count()
    assert every > 60
    pg.select_option("#coverage-layer", label="9 km and higher")
    assert 10 < squares.count() < every
    pg.select_option("#coverage-radio", label=real["captures"][1]["radio"])
    expect(pg.locator("#coverage-facts")).to_contain_text(real["captures"][1]["radio"])

    assert pg.locator("#sweeps svg").count() >= 2
    pg.select_option("#sweep-band", "adsb")
    expect(pg.locator("#sweeps svg")).to_have_count(1)

    pg.locator("#coverage-3d").click()
    expect(pg).to_have_url(re.compile(r"spectrum\.html\?capture=coverage-1$"))
    expect(pg.locator("#replay-bar")).to_contain_text("not where it stands")
    expect(pg.locator("#replay-bar")).to_contain_text(real["captures"][1]["radio"])


def test_measured_page_shows_real_waterfalls_once_there_are_some(open_page, site):
    pg = open_page("measured.html")
    expect(pg.locator("#chart-clocks circle")).to_have_count(5)
    captures = json.loads((site["dir"] / "data" / "build.json").read_text())["captures"]
    if "waterfall" not in captures:
        expect(pg.locator("#waterfalls")).to_be_hidden()
    rows, cols = 120, 256
    picture = bytes(255 if x == 64 else 0 for _ in range(rows) for x in range(cols))
    made_up = {"radio": "Airspy R2", "kind": "dab", "month": "2026-12", "gain": "15 dB"}
    made_up |= {"khz": 2000, "seconds": 60, "rows": rows, "cols": cols}
    made_up |= {"low_db": -90.0, "high_db": -40.0, "data": base64.b64encode(picture).decode()}
    doc = {"format": 1, "waterfalls": [made_up]}
    pg.route("**/data/build.json", lambda r: r.fulfill(json={"captures": ["waterfall"]}))
    pg.route("**/captures/waterfall.json", lambda r: r.fulfill(json=doc))
    pg.reload()
    card = pg.locator("#waterfall-cards .card")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("DAB+ ensemble")
    expect(card).to_contain_text("Airspy R2, gain 15 dB, December 2026, 60 s.")
    pixel = "(c, x) => [...c.getContext('2d').getImageData(x, 60, 1, 1).data]"
    assert card.locator("canvas").evaluate(pixel, 64) == [255, 255, 255, 255]
    assert card.locator("canvas").evaluate(pixel, 65) == [0, 0, 16, 255]


def test_real_capture_fills_the_3d_map_alone(open_page):
    pg = open_page("dashboard/spectrum.html?capture=coverage-0")
    expect(pg.locator(f"#replay-bar {PROJECT_LINK}")).to_be_visible()
    expect(pg.locator("#r3-compass svg")).to_be_visible(timeout=15_000)
    expect(pg.locator("#replay-bar")).to_contain_text("Real capture")
    # Nothing simulated beside it, and no tool that needs what the file leaves out.
    for other in ("#p-rf-map", "#p-live-spectrum", "#r3-helper", "#r3-controls", "header"):
        expect(pg.locator(other).first).to_be_hidden()
    pg.locator("summary", has_text="Every direction reach").click()
    assert pg.locator("#r3-table tr").count() >= 36
    assert pg.evaluate("[...window.SDRBOX_MISSING]") == []


def test_decoders_page_lists_the_evidence(open_page, site):
    pg = open_page("decoders.html")
    rows = pg.locator("#decoders tr")
    assert rows.count() >= 12
    for href in targets(pg, "#decoders a"):
        assert (site["dir"] / href).exists(), href
    expect(rows.filter(has_text="ACARS").locator(".proof.radio")).to_have_count(1)
    expect(rows.filter(has_text="Ships").locator(".proof.radio")).to_have_count(0)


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


def test_signals_tuner(open_page):
    pg = open_page("signals.html#tuner")
    expect(pg.locator("#tune-name")).to_have_text("Steady signal")
    pg.locator("[data-tune='650']").click()
    expect(pg.locator("#tune-khz")).to_have_text("650 kHz")
    expect(pg.locator("#tune-name")).to_have_text("Pulsed signal")
    expect(pg.locator("[data-tune='650']")).to_have_attribute("aria-pressed", "true")
    box = pg.locator("#tune-plot").bounding_box()
    pg.locator("#tune-plot").click(position={"x": box["width"] * 0.83, "y": 60})
    expect(pg.locator("#tune-name")).to_have_text("Drifting signal")
    pg.locator("#tune").fill("400")
    expect(pg.locator("#tune-name")).to_have_text("Between the peaks")


def test_every_page_has_a_link_preview(site):
    folder = site["dir"]
    site_url = "https://fantuznet.github.io/SDR-revival/"
    verification = folder / "googlec1debb472ff377e9.html"
    assert verification.read_bytes() == b"google-site-verification: googlec1debb472ff377e9.html"
    pages = [p for p in folder.rglob("*.html") if p.name != "404.html" and p != verification]
    assert len(pages) > 15
    addresses, titles = set(), set()
    for page in pages:
        text = page.read_text(encoding="utf-8")
        for tag in (
            'name="description"',
            'rel="canonical"',
            'property="og:title"',
            'property="og:description"',
            'property="og:image"',
            'name="twitter:card"',
            'name="twitter:title"',
            'name="twitter:description"',
            'name="twitter:image"',
            'rel="icon"',
        ):
            assert text.count(tag) == 1, (page, tag)
        canonical = re.search(r'<link rel="canonical" href="([^"]+)">', text)[1]
        name = page.relative_to(folder).as_posix()
        assert canonical == site_url + re.sub(r"(^|/)index\.html$", r"\1", name)
        addresses.add(canonical)
        titles.add(re.search(r"<title>(.*?)</title>", text)[1])
        og = re.search(r'<meta property="og:image" content="([^"]+)">', text)[1]
        twitter = re.search(r'<meta name="twitter:image" content="([^"]+)">', text)[1]
        assert og == twitter and og.startswith(site_url)
        assert (folder / og.removeprefix(site_url)).is_file(), (page, og)
    assert len(addresses) == len(pages)
    assert len(titles) == len(pages)

    sitemap = ElementTree.parse(folder / "sitemap.xml")
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locations = [loc.text for loc in sitemap.findall("s:url/s:loc", ns)]
    assert set(locations) == addresses and len(locations) == len(addresses)
    home = (folder / "index.html").read_text(encoding="utf-8")
    schema = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', home)[1])
    assert schema["@type"] == "SoftwareSourceCode"
    assert schema["url"] == site_url
    assert schema["codeRepository"] == "https://github.com/fantuznet/SDR-revival"
    assert schema["image"].startswith(site_url)
    assert (folder / schema["image"].removeprefix(site_url)).is_file()
    assert '<meta name="robots" content="noindex">' in (folder / "404.html").read_text()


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
    # The GPS receiver shows the recorded (simulated) fix (#317).
    expect(pg.locator("#gnss-result")).to_contain_text("satellites in fix")
    expect(pg.locator("#gnss-result")).to_contain_text("Simulated")
    expect(pg.locator("#gnss-radio option").nth(1)).to_be_attached()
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
        ("guide", {"#gu-goals .gu-goal": 9, "#gu-steps li": 4}),
        ("decode", {"#sn-grid > *": 8, "#tt-carriers tr": 4, "#nw-nets tr": 8}),
        (
            "track",
            {"#fx-related *": 1, "#gd-catches tr": 5, "#tk-catches tr": 2, "#tk-table tr": 20},
        ),
        ("spectrum", {"#rm-sites tr": 2, "#sv-list tr": 3, "#r3-compass svg": 1}),
        ("ham", {"#hw-body table": 2, "#cr-table tr": 10}),
        ("lab", {"#wb-caps tr[data-id]": 3}),
        ("fleet", {"#fl-boxes .fl-box": 4, "#fl-stations tr": 5, "#fl-heard .msg": 3}),
        ("system", {"#sy-bt tr": 2}),
        ("map", {}),
        ("point", {"#dial circle": 3, "#h-list li": 5, "#h-found b": 1, "#s-list li": 2}),
        ("tx", {"#off-why li": 2}),
        ("kiosk", {}),
    ],
)
def test_dashboard_pages_find_every_answer(open_page, page, shows):
    """No panel asks for something that tools/site_record.py did not record."""
    pg = open_page(f"dashboard/{page}.html")
    project = pg.locator(f"#replay-bar {PROJECT_LINK}")
    expect(project).to_be_visible()
    for selector, least in shows.items():
        expect(pg.locator(selector).nth(least - 1)).to_be_attached(timeout=15_000)
    pg.wait_for_timeout(3000)
    assert pg.evaluate("[...window.SDRBOX_MISSING]") == []
    expect(pg.locator("body")).not_to_contain_text("not in this recording")
    expect(pg.locator("body")).not_to_contain_text("[object Object]")
    if page == "kiosk":
        # The fixed-height kiosk bar must fit both the controls and the links.
        pg.set_viewport_size({"width": 320, "height": 640})
        for control in pg.locator("#replay-clock, #replay-bar :is(button, select, a)").all():
            expect(control).to_be_in_viewport(ratio=1)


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


def test_dashboard_shows_the_doppler_shift_of_a_pass(open_page):
    """Before a pass in the planner, and after one from its recording."""
    pg = open_page("dashboard/decode.html")
    fall = pg.locator("#sp-fall")
    expect(fall.locator("canvas")).to_be_attached(timeout=15_000)
    expect(fall.locator("circle").nth(5)).to_be_attached()
    expect(pg.locator("#sp-said")).to_contain_text("LASARSAT, by its curve and its frequency")
    pg.get_by_role("button", name=re.compile("^Details of")).first.click()
    expect(pg.locator("#pl-shift polyline")).to_be_attached(timeout=10_000)
    assert pg.evaluate("[...window.SDRBOX_MISSING]") == []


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
    # The land around, from a file of its own, for the recorded antenna height.
    expect(pg.locator("#r3-ground")).to_contain_text("Terrain 200 km", timeout=20_000)
    pg.select_option("#r3-land", "ways")
    expect(pg.locator("#r3-open-words")).to_contain_text("of the land within 200 km")
    assert pg.locator("#r3-station option:not([disabled])").count() == 1
    pg.select_option("#r3-land", "height")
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
