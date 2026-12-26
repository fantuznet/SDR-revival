"""Lost samples in the live views, on the real pages.

No radio is here: a made-up stream takes the place of the server's, with the
rows `sdrdsp spectrum` writes when a radio's driver reports overflows. That
sdrdsp and sdrbox really send such rows is tested in tests/test_streamloss.py,
at the root and here in sdrbox/.
"""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import base64
import json

import pytest
from test_dashboard import expect, go, log_in, open_kiosk, page, server  # noqa: F401

RATE = 2_400_000
STREAM = "**/api/spectrum/stream?*"


def row(t, overflows=0, bins=512, **lost):
    return {
        "type": "row",
        "t": t,
        "overflows": overflows,
        **lost,
        "min_db": -90.0,
        "max_db": -30.0,
        "data": base64.b64encode(bytes([40]) * bins).decode(),
    }


def body(rows, bins=512):
    """What the server sends: a header, then the rows. The page's own retry
    waits ten minutes, so nothing comes behind them."""
    head = {
        "type": "start",
        "frequency": 144_800_000,
        "sample_rate": RATE,
        "bins": bins,
        "fps": 10,
        "average": 4,
        "source": "radio",
        "gain": "auto",
        "label": "rtl-3",
        "units": "dBFS",
        "enbw_bins": 1.5,
    }
    out = f"retry: 600000\nevent: start\ndata: {json.dumps(head)}\n\n"
    return out + "".join(f"event: row\ndata: {json.dumps(r)}\n\n" for r in rows)


class Radio:
    """The stream the page gets at its next start."""

    def __init__(self, page):
        self.rows = [row(0.1)]
        page.route(STREAM, self._answer)

    def _answer(self, route):
        route.fulfill(
            status=200,
            headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"},
            body=body(self.rows),
        )

    def loses(self, times, seconds, first, last, until):
        """Two clean rows, then one with the loss."""
        self.rows = [row(first - 0.2), row(first - 0.1)]
        self.rows.append(row(until, times, lost_s=seconds, lost_first_t=first, lost_last_t=last))


@pytest.fixture
def radio(page):
    radio = Radio(page)
    log_in(page)
    go(page, "spectrum")
    expect(page.locator("#sp-source option[value='device:rtl-3']")).to_be_attached(timeout=15000)
    page.select_option("#sp-source", "device:rtl-3")
    return radio


def start(page):
    page.click("#sp-go")
    expect(page.locator("#sp-info")).to_contain_text("rtl-3", timeout=15000)


def test_lost_samples_are_shown_with_what_helps(page, radio):
    start(page)
    box = page.locator("#sp-loss")
    expect(page.locator("#sp-meas")).to_contain_text("floor")
    expect(box).to_be_hidden()  # a count of 0 is no news

    radio.loses(times=3, seconds=2.52, first=100.0, last=279.0, until=280.0)
    page.clock.set_fixed_time("2026-07-01T14:32:10")  # local time
    start(page)
    expect(box).to_be_visible()
    expect(page.locator("#sp-loss-now")).to_have_text("The radio is losing samples.")
    how = page.locator("#sp-loss-how")
    since, last = page.evaluate(
        """() => ["2026-07-01T14:29:10", "2026-07-01T14:32:09"].map((t) => new Date(t)
             .toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}))"""
    )
    expect(how).to_contain_text(f"3 times since {since}, last at {last}: ")
    expect(how).to_contain_text("about 2.5 s of signal is missing (0.9 %).")
    helps = page.locator("#sp-loss-help")
    expect(helps).to_contain_text("a lower sample rate (")
    expect(helps).to_contain_text("another USB port")
    # The next lower rate the radio can do, from the list on the page.
    rates = page.evaluate("[...document.querySelector('#sp-rate').options].map((o) => +o.value)")
    lower = max(r for r in rates if r < RATE)
    expect(helps).to_contain_text(f"({lower / 1e6:g} MS/s is the next one)")

    # The next start counts from nothing.
    radio.rows = [row(0.1), row(0.2)]
    start(page)
    expect(box).to_be_hidden()


def test_the_waterfall_marks_the_row_with_the_gap(page, radio):
    radio.rows = [row(1.0), row(1.1)]
    lost = {"lost_s": 0.8, "lost_first_t": 1.2, "lost_last_t": 1.2}
    radio.rows += [row(1.2, 1, **lost), row(1.3, 1, **lost), row(1.4, 1, **lost)]
    start(page)
    expect(page.locator("#sp-loss")).to_be_visible()
    expect(page.locator("#sp-loss-how")).to_contain_text("1 time since")
    expect(page.locator("#sp-loss-how")).to_contain_text("orange mark")
    # Newest on top: the gap is the third row, and only there.
    left = page.locator("#sp-wf").evaluate(
        """(el) => { const c = el.getContext("2d");
             return [0, 1, 2, 3, 4].map((y) => [...c.getImageData(0, y, 1, 1).data].slice(0, 3)); }"""
    )
    marks = [pixel == [255, 140, 0] for pixel in left]
    assert marks == [False, False, True, False, False]


def test_a_loss_long_ago_is_over_and_a_silent_one_says_so(page, radio):
    radio.loses(times=1, seconds=0.82, first=30.0, last=30.0, until=3630.0)
    start(page)
    expect(page.locator("#sp-loss-now")).to_have_text("The radio lost samples.")
    expect(page.locator("#sp-loss-how")).to_contain_text("0.8 s of signal is missing (under 0.1 %)")

    # The clock saw it, the driver said nothing.
    radio.loses(times=0, seconds=12.4, first=10.0, last=99.0, until=100.0)
    start(page)
    expect(page.locator("#sp-loss-now")).to_have_text("The radio is losing samples.")
    how = page.locator("#sp-loss-how")
    expect(how).to_contain_text("about 12 s of signal is missing (12 %)")
    expect(how).to_contain_text("The radio's driver did not report it.")
    expect(how).not_to_contain_text("orange")


def test_what_a_row_says_was_lost(page, radio):
    page.wait_for_function("() => window.sdrbox?.spectrumMath?.lost")
    got = page.evaluate(
        """() => { const lost = sdrbox.spectrumMath.lost, at = 1e12;
          return [lost({t: 5}, at), lost({t: 5, overflows: 0}, at),
            lost({t: 280, overflows: 3, lost_s: 2.8, lost_first_t: 100, lost_last_t: 279}, at),
            lost({t: 280, overflows: 3, lost_s: 2.8, lost_first_t: 100, lost_last_t: 259}, at),
            lost({t: 100, overflows: 0, lost_s: 10, lost_first_t: 50, lost_last_t: 60}, at)]; }"""
    )
    assert got[:2] == [None, None]
    known = {"times": 3, "seconds": 2.8, "from": 1e12 - 180_000}
    assert got[2] == {**known, "share": pytest.approx(1), "last": 1e12 - 1000, "goesOn": True}
    assert got[3] == {**known, "share": pytest.approx(1), "last": 1e12 - 21_000, "goesOn": False}
    assert (got[4]["times"], got[4]["seconds"], got[4]["share"]) == (0, 10, 10)


def test_the_kiosk_says_it_too(page, server):
    radio = Radio(page)
    open_kiosk(page, server)
    page.click("#tabs button[data-tab=spectrum]")
    line = page.locator("#lv-loss")
    pick = page.locator("#lv-radios button", has_text="rtl-3")
    pick.click()
    expect(page.locator("#lv-min")).to_have_text("-90.0 dBFS", timeout=15000)
    expect(line).to_be_hidden()

    radio.loses(times=2, seconds=1.64, first=60.0, last=61.0, until=62.0)
    pick.click()
    expect(line).to_be_visible(timeout=15000)
    expect(line).to_contain_text("The radio has lost samples since ")
    expect(line).to_contain_text("about 1.6 s of signal")
    expect(line).to_contain_text("A lower sample rate or another USB port helps.")
    page.click("#lv-stop")
    expect(line).to_be_hidden()
