"""Networks across radios: pick radios, read who listens where, one view per network."""

import re
import time

from sdrbox.store import Store
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401
from test_dashboard_polish import chart_fits_before_redraw

from sdrbox import netdemo

BANDS = ["tetra:420M", "tetra:422.5M", "tetra:425M", "tetra:428M", "dmr:438.8M"]


def _heard_before(folder):
    """What two radios found in the last minutes, as their jobs store it."""
    store = Store(folder / "messages.db")
    for device in ("nesdr", "hackrf"):
        lines = netdemo.lines(device, {"slices": BANDS, "dwell": 2.5})
        for _ in range(2 * len(BANDS)):
            if line := next(lines):
                store.add(f"netwatch@{device}", line, time.time() - 30)
    store.close()


def fits(pg):
    """The panel is as wide as the window. Its pictures are drawn anew a moment after that changed."""
    pg.wait_for_function(
        """() => {
          const card = document.querySelector("#nw-card");
          return card.scrollWidth <= card.clientWidth + 1;
        }"""
    )


def test_several_radios_share_the_networks(page, server):  # noqa: F811
    _heard_before(server["data"].parent)
    log_in(page)
    go(page, "decode")
    show(page, "#nw-card")
    start, radios = page.locator("#nw-start"), page.locator("#nw-radios")
    expect(radios).to_contain_text("nesdr")
    expect(start).to_be_disabled()  # no radio picked yet
    expect(page.locator("#nw-bands input:checked")).to_have_count(2)

    # Each band says how many channels were heard there, others say nothing.
    bands = page.locator("#nw-bands label")
    expect(bands.filter(has_text="TETRA 420-431")).to_have_text(re.compile(r"\) [1-9]\d* heard$"))
    expect(bands.filter(has_text="DMR amateur")).to_have_text(re.compile(r"MHz [1-9]\d* heard$"))
    expect(bands.filter(has_text="heard")).to_have_count(2)
    # The view needs no running watch: it is what the box heard.
    nets = page.locator("#nw-nets")
    expect(nets).to_contain_text("TETRA 901-9999")
    row = nets.locator("tr", has_text="420.11250")
    expect(row).to_contain_text("control")
    expect(row).to_contain_text(re.compile(r"hackrf \d+ dB, nesdr \d+ dB|nesdr \d+ dB, hackrf"))
    expect(nets.locator("tr", has_text="426.73750")).to_contain_text("handed out")
    expect(nets.locator("tr", has_text="429.98750")).to_contain_text("no radio covers it yet")
    expect(nets.locator("tr", has_text="channel 91")).to_contain_text("not known yet")
    # Channel numbers with the way their frequency was found, and the sites with their neighbours.
    expect(nets.locator("tr", has_text="438.21250")).to_contain_text("206, sent by the site")
    expect(nets.locator("tr", has_text="438.90000").last).to_contain_text("44, from a neighbour")
    sites = page.get_by_role("table", name="Sites of DMR 31 (small)")
    expect(sites.locator("tr", has_text="site 6")).to_contain_text("438.90000 (44)")
    expect(sites.locator("tr", has_text="site 7")).to_contain_text("channel 45")
    expect(sites.locator("tr", has_text="site 5").first).to_contain_text("6, 7")

    for name in ("nesdr", "rtl-3", "hackrf"):
        radios.get_by_label(name).check()
    expect(page.locator("#nw-hint")).to_contain_text("nesdr from ism")
    page.click("#nw-plan")
    jobs = page.locator("#nw-jobs")
    expect(page.locator("#nw-state")).to_contain_text("nothing is started")
    expect(jobs.locator("tr", has_text="nesdr")).to_contain_text("stays on")
    expect(jobs.locator("tr", has_text="hackrf")).to_contain_text("searches")
    expect(page.locator("#nw-stop")).to_be_disabled()

    start.click()
    expect(start).to_have_text("Apply", timeout=15000)
    expect(page.locator("#nw-state")).to_contain_text("since")
    expect(jobs.locator("tr", has_text="rtl-3")).to_contain_text(re.compile("running|starting"))
    strips = page.locator(".nw-strip")
    expect(strips).to_have_count(2)  # TETRA and the amateur DMR band
    assert strips.first.locator("[title*=' stays on ']").count() == 1  # one of the narrow two
    assert strips.first.locator("[title*='426.73750 MHz']").count() == 1
    # The panels of one system show the shared job, and leave stopping it to this one.
    show(page, "#tt-card")
    expect(page.locator("#tt-live")).to_contain_text("networks across radios", timeout=20000)
    expect(page.locator("#tt-stop")).to_be_disabled()

    show(page, "#nw-card")
    page.click("#nw-stop")
    expect(page.locator("#nw-watch")).to_be_hidden(timeout=15000)
    expect(start).to_have_text("Start watching")

    # A dwell the box refuses is said, and nothing starts.
    page.fill("#nw-dwell", "1")
    start.click()
    expect(page.locator("#nw-err")).to_contain_text("2.5 to 3600 seconds")
    page.fill("#nw-dwell", "10")

    page.set_viewport_size({"width": 390, "height": 840})
    fits(page)


def test_what_a_paired_box_heard(page, server):  # noqa: F811
    """The attic's radio hears a cell that ours do not, and one that both hear."""
    _heard_before(server["data"].parent)
    store, now = Store(server["data"].parent / "messages.db"), time.time()
    bare = {"left_out": "10002 bytes, too long to hand over"}
    far = {**netdemo.CARRIERS[0], "frequency_hz": 422_012_500, "cell_hz": 422_012_500}
    cells = [{**netdemo.CARRIERS[0], "level_db": 24.0}, {**far, "level_db": 8.0, "neighbours": []}]
    line = {"event": "invent", "name": "tetra", "freq": 420.9e6, "rate": 2.4e6}
    rows = [
        {"time": now - 30 + k, "station": "netwatch@airspy", "kind": "other", "ident": None,
         "label": None, "data": data}
        for k, data in enumerate(({**line, "result": {"carriers": cells}}, bare))
    ]  # fmt: skip
    store.add_from_box("attic", rows, "its log", 2, now)
    store.close()
    log_in(page)
    go(page, "decode")
    show(page, "#nw-card")
    pick, nets, said = page.locator("#nw-box"), page.locator("#nw-nets"), page.locator("#nw-from")
    expect(nets).to_contain_text("420.11250")
    expect(pick).to_have_value("")  # what this box heard, unless asked
    expect(nets).not_to_contain_text("attic")
    expect(said).to_be_hidden()
    expect(pick.locator("option", has_text="attic")).to_have_count(1)

    pick.select_option("attic")
    expect(nets).to_contain_text("422.01250")
    expect(nets).not_to_contain_text("hackrf")
    expect(said).to_contain_text("What attic heard.")
    expect(said).to_contain_text("1 result came without details")
    pick.select_option("All boxes")
    both = nets.locator("tr", has_text="420.11250").filter(has_text="control")
    expect(both.last).to_contain_text(re.compile(r"attic airspy 24 dB.*(nesdr|hackrf) \d+ dB"))
    expect(nets.get_by_text("TETRA 901-9999", exact=True)).to_have_count(1)
    expect(page.locator("#nw-radios")).not_to_contain_text(
        "attic"
    )  # its radios are not ours to start
    page.set_viewport_size({"width": 390, "height": 840})
    fits(page)

    # The box leaves while its networks are shown (a 404, which the browser would log as an error).
    page.route("**/api/netwatch?*box=*", lambda r: r.fulfill(
        status=422, json={"detail": "no messages of a box named attic are kept here"}))  # fmt: skip
    pick.select_option("attic")
    expect(page.locator("#nw-err")).to_contain_text("No messages of a box named attic")
    expect(pick).to_have_value("")
    expect(nets).to_contain_text("hackrf")


def test_networks_over_days(page, server):  # noqa: F811
    """The demo has a month and a half of made-up load."""
    log_in(page)
    go(page, "decode")
    show(page, "#nw-card")
    rows = page.locator("#nw-past-rows")
    expect(rows).to_contain_text("TETRA 901-9999", timeout=15000)
    expect(rows).to_contain_text(re.compile(r"busiest from 1\d:00"))
    silent = rows.locator(".nw-days > div", has_text="cell 429.9875")
    expect(silent).to_contain_text("silent")
    expect(rows.locator(".nw-days > div", has_text="site 6")).to_contain_text("new")
    # The last date can be wider than 44 px with other locales or fonts.
    wide = page.add_style_tag(content=".nw-days > .muted { letter-spacing: 4px }")
    try:
        chart_fits_before_redraw(rows.locator(".nw-days > svg").first)
    finally:
        wide.evaluate("el => el.remove()")

    # Pointing at a column reads it, and so do the arrow keys.
    pic, tip = (
        rows.get_by_role("img", name="TETRA 901-9999, cell 420.1125"),
        page.locator("#nw-tip"),
    )
    pic.scroll_into_view_if_needed()
    box = pic.bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.6, box["y"] + 8)
    expect(tip).to_be_visible()
    expect(tip).to_contain_text("of its time slots in use")
    page.mouse.move(0, 0)
    expect(tip).to_be_hidden()
    gone = rows.get_by_role("img", name="TETRA 901-9999, cell 429.9875")
    gone.focus()
    page.keyboard.press("End")
    expect(tip).to_contain_text("not heard, though a radio listened")
    page.keyboard.press("Home")
    expect(tip).to_contain_text("% of its time slots in use")

    page.select_option("#nw-days", "30")
    expect(pic.locator("path").nth(1)).to_have_attribute("d", re.compile(r"^(M\S+ 32h\S+){29,30}$"))
    page.locator("#nw-past-table summary").click()
    line = page.locator("#nw-past-sites tr", has_text="cell 420.1125")
    expect(line).to_contain_text("420.11250")
    expect(line).to_contain_text("100 %")

    page.set_viewport_size({"width": 390, "height": 840})
    fits(page)
    widths = "e => e.getBoundingClientRect().right <= innerWidth"
    page.wait_for_function(
        f"() => innerWidth === 390 && [...document.querySelectorAll('.nw-days svg')].every({widths})"
    )


def test_a_tetrapol_network_with_its_channel_numbers(page, server):  # noqa: F811
    """Cells are named by their number in the network, channels by theirs, with a frequency."""
    store = Store(server["data"].parent / "messages.db")
    lines = netdemo.lines("hackrf", {"slices": ["tetrapol:391M", "tetrapol:393.7M"], "dwell": 2.5})
    for _ in range(4):
        if line := next(lines):
            store.add("netwatch@hackrf", line, time.time() - 30)
    store.close()
    log_in(page)
    go(page, "decode")
    show(page, "#nw-card")
    expect(page.locator("#nw-bands")).to_contain_text("TETRAPOL 390-395 MHz")
    nets = page.locator("#nw-nets")
    expect(nets).to_contain_text("TETRAPOL 99-1")
    expect(nets).to_contain_text(re.compile(r"2 of 3 known cells heard"))
    expect(nets).to_contain_text("7 channel numbers seen, 7 with a frequency, 6 of them on one")
    channels = page.get_by_role("table", name="Channels of TETRAPOL 99-1")
    cell = channels.locator("tr", has_text="391.05000")
    expect(cell).to_contain_text("cell 3-2-5, area 7")
    expect(cell).to_contain_text("% in use")
    told = channels.locator("tr", has_text="391.35000")
    expect(told).to_contain_text("3135, guessed from the grid")
    expect(told).to_contain_text("handed out 2 times")
    expect(told).to_contain_text("encrypted")
    expect(channels.locator("tr", has_text="391.65000")).to_contain_text("data")
    expect(channels.locator("tr", has_text="394.65000")).to_contain_text("cell on channel 3465")
    cells = page.get_by_role("table", name="Cells of TETRAPOL 99-1")
    expect(cells.locator("tr", has_text="cell 3-2-5").first).to_contain_text("3-2-6, channel 3465")
    # Its days before stand below, like those of the others.
    past = page.locator("#nw-past-rows")
    expect(past).to_contain_text("TETRAPOL 99-1", timeout=15000)
    expect(past.locator(".nw-days > div", has_text="cell 3-2-6")).to_contain_text("in use")

    page.set_viewport_size({"width": 390, "height": 840})
    fits(page)


def test_a_late_answer_does_not_move_the_panels_below(page, server):  # noqa: F811
    """Issue 490: the panel grew by 1,000 pixels above somebody who read the next one."""
    _heard_before(server["data"].parent)
    log_in(page)
    go(page, "decode")
    show(page, "#nw-card")
    nets = page.locator("#nw-nets")
    expect(nets).to_contain_text("TETRA 901-9999")
    tall = page.locator("#nw-card").bounding_box()["height"]
    # A delayed wait_for_function retry uses eval in the page, which CSP blocks.
    # Read the saved size from the test driver until the panel has settled.
    deadline = time.monotonic() + 10
    while not page.evaluate(
        """() => 'p-networks-across-radios' in JSON.parse(localStorage.getItem('sdrbox.heights') || '{}')"""
    ):
        assert time.monotonic() < deadline, "network panel size was never saved"
        page.wait_for_timeout(50)

    held, late = [], [True]
    page.route(
        re.compile(r"/api/netwatch"),
        lambda route: held.append(route) if late[0] else route.continue_(),
    )
    page.reload()
    show(page, "#p-station-watch")
    page.wait_for_timeout(300)
    # The end of the panel is still on the screen. Growth above the screen the browser evens out.
    below = page.locator("#p-station-watch")
    below.evaluate("e => scrollBy(0, e.getBoundingClientRect().top - 400)")
    page.wait_for_timeout(300)
    top = below.bounding_box()["y"]
    assert held and "TETRA 901-9999" not in nets.inner_text()
    late[0] = False
    for route in held:
        route.continue_()
    expect(nets).to_contain_text("TETRA 901-9999")
    page.wait_for_timeout(300)
    assert tall > 800
    moved = below.bounding_box()["y"] - top
    assert abs(moved) < 150, moved
