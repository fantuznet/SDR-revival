"""The "Field tests" panel of the Guide page (static/fieldtests.js).

The box of these tests is simulated, and a simulated box takes no results. So the tests
that note one answer /api/fieldtests from the same engine with a file of its own."""

import json
import re
from datetime import date
from urllib.parse import parse_qs, urlparse

import pytest
from sdrbox.fieldtests import ResultError, Results, catalog, report, view
from test_dashboard import expect, log_in, page, server  # noqa: F401
from test_dashboard_polish import PHONE, no_sideways_scroll
from test_guide_page import WIDE


@pytest.fixture
def panel(page, server):  # noqa: F811
    log_in(page)
    page.goto(server["url"] + "/guide#p-field-tests")
    expect(page.locator("#ft-list details").first).to_be_visible(timeout=15000)
    return page


@pytest.fixture
def real(page, server, tmp_path):  # noqa: F811
    """The same page as a box with an Airspy and a HackRF would show it."""
    kept, asked = Results(tmp_path / "fieldtests.json"), []

    def answer(route):
        url, req, status = urlparse(route.request.url), route.request, 200
        asked.append((req.method, url.path))
        try:
            if req.method == "POST":
                kept.add(json.loads(req.post_data), catalog())
            elif req.method == "DELETE":
                kept.drop(int(url.path.rsplit("/", 1)[1]))
            if url.path.endswith("/report"):
                test = catalog().test(parse_qs(url.query)["test"][0])
                got = {"text": report(test, kept.all())}
            else:
                got = {"simulated": False, "error": "", "version": "9.9.9"}
                got |= view(catalog(), kept.all(), {"airspy", "hackrf"})
        except ResultError as exc:
            status, got = 422, {"detail": str(exc)}
        route.fulfill(status=status, content_type="application/json", body=json.dumps(got))

    log_in(page)
    page.route(re.compile(r"/api/fieldtests"), answer)
    page.goto(server["url"] + "/guide#p-field-tests")
    expect(page.locator("#ft-list details").first).to_be_visible(timeout=15000)
    return page, kept, asked


def unfold(page, test):  # noqa: F811
    one = page.locator(f'#ft-list details[data-test="{test}"]')
    one.locator("summary").click()
    return one


def test_a_simulated_box_shows_the_list_and_takes_no_results(panel):
    expect(panel.locator("#ft-sim")).to_be_visible()
    n = len(catalog().checks)
    expect(panel.locator("#ft-sum")).to_contain_text(f"of {n} points done")
    # What is proven in all points is not among the open ones.
    expect(panel.locator('details[data-test="tetra"]')).to_have_count(0)
    panel.locator("#ft-show").select_option("all")
    expect(panel.locator("#ft-list details")).to_have_count(len(catalog().tests))
    one = unfold(panel, "tetra")
    expect(one).to_contain_text("Proven by the project on 2026-12-24 with bladeRF x115")
    expect(one.locator('li[data-state="done"]')).to_have_count(2)
    expect(one.get_by_role("link", name="Issue 200")).to_have_attribute(
        "href", "https://github.com/fantuznet/sdr-revival/issues/200"
    )
    expect(one.get_by_role("link", name="Open Decoders")).to_have_attribute(
        "href", "/decode#p-tetra-networks"
    )
    expect(panel.locator("[data-note]")).to_have_count(0)


def test_note_a_result_copy_it_and_take_it_back(real):
    page, kept, _ = real  # noqa: F811
    one = unfold(page, "bias-tee")
    point = one.locator("li", has_text="On a stick without a bias tee")
    point.get_by_role("button", name="Note a result").click()
    # The box has no RTL-SDR now, but this point takes one: nothing else to choose.
    expect(point.get_by_role("checkbox")).to_have_count(1)
    expect(point.get_by_role("checkbox")).to_be_checked()
    expect(point.locator("[name=date]")).to_have_value(date.today().isoformat())
    point.locator("[name=note]").fill("0.0 V <b>before & after</b>")
    # The live updates leave a form alone while somebody writes in it.
    page.wait_for_timeout(2500)
    expect(point.locator("[name=note]")).to_have_value("0.0 V <b>before & after</b>")
    point.get_by_role("button", name="It passed").click()
    expect(point).to_have_attribute("data-state", "done")
    expect(point.locator(".ft-res")).to_contain_text("0.0 V <b>before & after</b>")
    expect(one.locator("summary")).to_contain_text("4 of 8")
    row = kept.all()[0]
    assert (row["check"], row["result"], row["radios"]) == ("bias-tee.nesdr", "pass", ["rtlsdr"])

    one.get_by_role("button", name="Copy the results for the issue").click()
    expect(one.locator("textarea")).to_have_value(re.compile(r"\*\*passed\*\* on .*RTL-SDR"))
    page.locator("#ft-show").select_option("here")
    expect(page.locator("#ft-list details")).to_have_count(1)

    unfold(page, "bias-tee").get_by_role("button", name="Take back").click()
    expect(page.locator('details[data-test="bias-tee"] summary')).to_contain_text("3 of 8")
    assert kept.all() == []


def test_a_failure_here_counts_more_than_a_tick_from_elsewhere(real):
    page, _, _ = real  # noqa: F811
    one = unfold(page, "bias-tee")
    point = one.locator("li", has_text="A HackRF gives 3.0 to 3.3 V")
    expect(point).to_have_attribute("data-state", "done")
    point.get_by_role("button", name="Note a result").click()
    point.get_by_role("button", name="It failed").click()
    expect(point).to_have_attribute("data-state", "failed")
    expect(point).to_contain_text("Proven by the project")
    expect(page.locator("#ft-sum")).to_contain_text("1 with trouble")


def test_what_is_missing_is_said_beside_the_form(real):
    page, kept, _ = real  # noqa: F811
    one = unfold(page, "together")
    point = one.locator("li").first
    point.get_by_role("button", name="Note a result").click()
    # Two radios of the box could have done it: the page does not guess.
    for box in point.get_by_role("checkbox").all():
        expect(box).not_to_be_checked()
    point.get_by_role("button", name="It passed").click()
    expect(page.locator("#ft-err")).to_contain_text("With which radio?")
    expect(point.locator("form")).to_be_visible()
    assert kept.all() == []


def test_only_what_the_radios_of_this_box_can_do(real):
    page, _, asked = real  # noqa: F811
    expect(page.locator('details[data-test="bladerf"]')).to_contain_text("needs bladeRF x115")
    page.locator("#ft-mine").check()
    expect(page.locator('details[data-test="bladerf"]')).to_have_count(0)
    expect(page.locator('details[data-test="hackrf"]')).to_have_count(1)
    # The list is read once, not with every live update.
    page.wait_for_timeout(5000)
    assert asked.count(("GET", "/api/fieldtests")) == 1


def test_field_tests_on_a_phone(real):
    page, _, _ = real  # noqa: F811
    page.set_viewport_size(PHONE)
    page.add_style_tag(content=WIDE)
    one = unfold(page, "bias-tee")
    one.get_by_role("button", name="Note a result").first.click()
    expect(one.locator("form")).to_be_visible()
    no_sideways_scroll(page)


def test_the_goals_lead_to_the_walkthrough_the_help_and_the_tests(panel):
    links = panel.locator("#gu-help a")
    ends = [a.get_attribute("href").rsplit("/", 1)[-1] for a in links.all()]
    assert ends == ["first-evening.md", "troubleshooting.md", "#p-field-tests"]
