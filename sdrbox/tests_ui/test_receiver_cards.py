"""The Overview filter follows live updates without changing the other panels."""

from test_dashboard import expect, log_in
from test_dashboard import server as dashboard_server  # noqa: F401
from test_dashboard_polish import PHONE, browser_page, no_sideways_scroll


def test_matching_receiver_cards_and_unavailable_toggle(dashboard_server):  # noqa: F811
    with browser_page(dashboard_server, PHONE) as pg:
        log_in(pg)
        cards = pg.locator("#devices .card")
        toggle = pg.locator("#show-unavailable")
        expect(cards).to_have_count(6)
        expect(toggle).to_be_hidden()
        # Freeze the demo stream and send controlled changes through the same renderer.
        rows = pg.evaluate("() => { stopLive(); return lastStatus.devices; }")

        def update(devices):
            pg.evaluate(
                'devices => apply({...lastStatus, devices}, undefined, ["devices"])', devices
            )

        first, second = rows[:2]
        missing = dict(first, present=False, key=None, active=None, problem="not plugged in")
        duplicate = dict(rows[2], present=False, key=None, problem="matches 2 devices")
        unverified = dict(rows[3], serial_unverified=True)
        busy = dict(rows[4], active=None, in_use=True)
        remote = dict(rows[5], key="hackrf:0123@roof", label="Radio <b>upstairs</b>")
        picks = [second, duplicate, unverified, busy, remote]
        update([first, *picks])
        expect(cards).to_have_count(4)
        # A panel's script that arrives before the next picture must not bring the old state back.
        pg.evaluate(
            """devices => {
              apply({...lastStatus, devices}, undefined, ["devices"]);
              document.querySelector('script[src*="features.js"]').dispatchEvent(new Event("load"));
            }""",
            [first, second],
        )
        expect(cards).to_have_count(2)
        update([first, *picks])
        expect(cards).to_have_count(4)
        menu = pg.locator(".device-choice").nth(1)
        menu.focus()
        update([missing, *picks])
        expect(cards).to_have_count(3)
        expect(pg.locator(".device-choice").first).to_be_focused()
        expect(pg.locator(".device-choice").first).to_have_attribute("data-device", second["name"])
        expect(pg.locator("#summary")).to_contain_text("3/6 receivers present")
        expect(cards.nth(1)).to_contain_text("On USB, possibly in use")
        expect(cards.last).to_contain_text("Radio <b>upstairs</b>")
        expect(cards.last).to_contain_text("hackrf:0123@roof")
        expect(pg.locator("#stations")).to_contain_text(first["name"])
        expect(toggle).to_have_text("Show unavailable (3)")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        toggle.press("Enter")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(cards).to_have_count(6)
        expect(cards.first).to_contain_text("not plugged in")
        expect(cards.first.get_by_role("button", name="Start")).to_be_disabled()
        expect(cards.nth(2)).to_contain_text("matches 2 devices")
        expect(cards.nth(3)).to_contain_text("did not report the required serial")
        expect(cards.nth(3).get_by_role("button", name="Start")).to_be_disabled()
        expect(cards.nth(3).locator(".device-choice")).to_be_disabled()
        no_sideways_scroll(pg)
        toggle.press("Space")
        update([missing])
        expect(cards).to_have_count(0)
        hint = pg.locator("#receivers-empty[role=status]")
        expect(hint).to_be_visible()
        expect(hint).to_contain_text("Rescan USB")
        update(rows)
        expect(cards).to_have_count(6)
        expect(hint).to_be_hidden()
        expect(toggle).to_be_hidden()
