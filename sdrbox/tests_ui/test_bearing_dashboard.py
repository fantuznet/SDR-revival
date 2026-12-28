"""Direction finding works in the simulated dashboard, without any receivers."""

from test_dashboard import expect, go, log_in, server, show  # noqa: F401
from test_dashboard_polish import PHONE, browser_page, no_sideways_scroll


def test_compare_trials_and_override_on_phone(server):  # noqa: F811
    with browser_page(server, viewport=PHONE) as pg:
        log_in(pg)
        go(pg, "spectrum")
        show(pg, "#df-form")
        form = pg.locator("#df-form")
        result = pg.locator("#df-result")
        form.locator("[name=frequencies]").fill("28, 145, 433.92")
        form.locator("[name=clock]").select_option("reference")
        compare = form.locator("[type=submit]")
        compare.click()
        expect(result).to_contain_text("Switched levels")
        expect(result).to_contain_text("433.92 MHz")
        expect(result).to_contain_text("10 MHz")
        form.locator("[name=method]").select_option("triangle")
        expect(result).to_be_empty()
        compare.click()
        expect(result).to_contain_text("unsuitable")
        form.locator("[name=channels]").select_option("3")
        form.locator("[name=clock]").select_option("verified")
        compare.click()
        expect(result).to_contain_text("Phase triangle")
        expect(result).to_contain_text("aliases")
        no_sideways_scroll(pg)
        held = []
        pg.route("**/api/bearing/plan", lambda route: held.append(route))
        with pg.expect_request("**/api/bearing/plan"):
            compare.click()
        form.locator("[type=reset]").click()
        held[0].fulfill(json={"plans": [], "qualification": ["stale"]})
        expect(compare).to_be_enabled()
        expect(result).to_be_empty()


def test_diagnostics_use_cached_evidence_on_request_only(server):  # noqa: F811
    with browser_page(server, viewport=PHONE) as pg:
        calls = []
        pg.on(
            "request",
            lambda req: calls.append(req) if req.url.endswith("/system/receivers") else None,
        )
        log_in(pg)
        show(pg, "#rh-refresh")
        assert not calls
        pg.locator("#rh-refresh").click()
        expect(pg.locator("#rh-time")).to_contain_text("Simulation")
        expect(pg.locator("#rh-results")).to_contain_text("rtl-v3")
        expect(pg.locator("#rh-results")).to_contain_text("monitor unavailable")
        assert len(calls) == 1
        no_sideways_scroll(pg)
        pg.locator('#p-receiver-diagnostics a[href$="direction-finding"]').click()
        expect(pg.locator("#df-form")).to_be_visible()
