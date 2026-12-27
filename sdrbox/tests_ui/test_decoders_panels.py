"""The three new Decoders-page panels in a real browser: the digital-decoders overview,
the station watch, and the decoder test. Also checked at a phone's width."""

import time

from sdrbox.store import Store
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401

from sdrbox import netdemo

BANDS = ["tetra:420M", "dmr:438.8M", "tetrapol:391M"]


def _heard_before(folder):
    """Seed the message store so the live network view has networks to summarise."""
    store = Store(folder / "messages.db")
    lines = netdemo.lines("hackrf", {"slices": BANDS, "dwell": 2.5})
    for _ in range(3 * len(BANDS)):
        if line := next(lines):
            store.add("netwatch@hackrf", line, time.time() - 30)
    store.close()


def _fits(pg, card):
    """The card is no wider than the window once the viewport changed."""
    pg.wait_for_function(
        """(id) => {
          const card = document.querySelector(id);
          return card && card.scrollWidth <= card.clientWidth + 1;
        }""",
        arg=card,
    )


def test_overview_sums_up_the_systems_and_the_watch(page, server):  # noqa: F811
    _heard_before(server["data"].parent)
    log_in(page)
    go(page, "decode")
    show(page, "#dov-card")

    net = page.locator("#dov-net")
    expect(net).to_contain_text("TETRA", timeout=15000)
    expect(net).to_contain_text("DMR")
    expect(net).to_contain_text("TETRAPOL")
    # Networks were heard, so the "nothing yet" note is gone.
    expect(page.locator("#dov-empty")).to_be_hidden()
    # The demo seeds three watched stations, so the watch line counts them.
    expect(page.locator("#dov-watch")).to_contain_text("watched")

    page.set_viewport_size({"width": 390, "height": 840})
    _fits(page, "#dov-card")


def test_station_watch_lists_adds_and_removes(page, server):  # noqa: F811
    _heard_before(server["data"].parent)
    log_in(page)
    go(page, "decode")
    show(page, "#sw-card")

    table = page.locator("#sw-table")
    expect(table).to_contain_text("Home repeater", timeout=15000)  # a demo station
    expect(table).to_contain_text("DMR")

    # Add one from the form; it appears in the table.
    page.select_option("#sw-system", "dmr")
    page.fill("#sw-freq", "439.9M")
    page.fill("#sw-name", "My test cell")
    page.click("#sw-add-btn")
    row = table.locator("tr", has_text="My test cell")
    expect(row).to_contain_text("439.9000", timeout=10000)

    # A frequency it refuses is said, and nothing is added.
    page.fill("#sw-freq", "not a frequency")
    page.click("#sw-add-btn")
    expect(page.locator("#sw-err")).to_contain_text("bad frequency")

    # Remove the one we added.
    row.get_by_role("button", name="Stop watching this station").click()
    expect(table.locator("tr", has_text="My test cell")).to_have_count(0, timeout=10000)

    page.set_viewport_size({"width": 390, "height": 840})
    _fits(page, "#sw-card")


def test_station_watch_says_what_is_wrong(page, server):  # noqa: F811
    """A quiet station whose radio is gone, a list that cannot be read, a page that cannot edit."""
    answer = {"stations": [], "available": [], "alerts": True, "netwatch": True, "can_edit": False}
    page.route("**/api/stationwatch?*", lambda route: route.fulfill(json=answer))
    log_in(page)
    go(page, "decode")
    show(page, "#sw-card")
    expect(page.locator("#sw-empty")).to_contain_text("sudo sdrbox stationwatch add")
    expect(page.locator("#sw-problem")).to_be_hidden()

    quiet = {"id": "dmr:1", "system": "dmr", "hz": 439.1e6, "name": "Hill", "state": "quiet"}
    quiet["says"] = "quiet, no radio there now"
    answer["stations"] = [quiet | {"listening": False, "last": time.time() - 9 * 3600}]
    answer["problem"] = "cannot read the list: Permission denied"
    page.reload()
    show(page, "#sw-card")
    expect(page.locator("#sw-table")).to_contain_text("quiet, no radio there now")
    expect(page.locator("#sw-problem")).to_contain_text("cannot be used: cannot read the list")


def test_decoder_test_runs_the_demo(page, server):  # noqa: F811
    log_in(page)
    go(page, "decode")
    show(page, "#dt-card")

    # No recording in a fresh data folder: Run is disabled and the empty note shows.
    expect(page.locator("#dt-empty")).to_contain_text("No SigMF recordings")
    expect(page.locator("#dt-run")).to_be_disabled()

    # The demo needs no recording: it runs every reader on its made-up scene.
    page.click("#dt-demo")
    table = page.locator("#dt-table")
    expect(table).to_contain_text("System identifier", timeout=60000)
    expect(table).to_contain_text("DMR")
    expect(table).to_contain_text("TETRA")
    expect(table).to_contain_text("TETRAPOL")
    expect(page.locator("#dt-what")).to_contain_text("made-up demo")

    page.set_viewport_size({"width": 390, "height": 840})
    _fits(page, "#dt-card")
