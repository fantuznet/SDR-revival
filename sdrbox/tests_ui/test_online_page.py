"""What goes online (static/online.js) in a real browser. A simulation leaves the
switches of its computer alone, so the answers are made up here."""

import json

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def test_the_switch_and_a_new_version(page, server):  # noqa: F811
    log_in(page)
    state = {"offline": False, "releases": False, "version": "0.1.0", "release": None,
             "newest": None, "page": "https://example.org/releases", "error": None,
             "editable": True, "chosen": [],
             "services": [{"what": "Weather", "who": "<img src=x>", "sent": "`1 km`", "when": "x",
                           "off": "x"}]}  # fmt: skip
    asked = []

    def answer(route):
        if route.request.method == "POST":
            asked.append(json.loads(route.request.post_data))
            if "releases" in asked[-1]:
                state.update(
                    newest="9.1.0", release={"version": "9.1.0", "asked": 1, "published": ""}
                )
            state.update(asked[-1])
        route.fulfill(json=state)

    page.route("**/api/online", answer)
    go(page, "system")
    show(page, "#p-online")
    page.get_by_text("Who is asked, and what they learn").click()
    expect(page.locator("#on-list code")).to_have_text("1 km")
    assert page.locator("#on-list img").count() == 0
    page.get_by_label("Ask GitHub once a day").check()
    expect(page.locator("#on-release")).to_contain_text("sdrbox 9.1.0 is out")
    page.get_by_label("Nothing goes online by itself").check()
    expect(page.get_by_label("Ask GitHub once a day")).to_be_disabled()
    assert asked == [{"releases": True}, {"offline": True}]
    expect(page.locator("#on-command")).to_be_hidden()


def test_a_simulation_changes_nothing(page, server):  # noqa: F811
    log_in(page)
    go(page, "system")
    show(page, "#p-online")
    expect(page.locator("#on-list tr", has_text="Open-Meteo")).to_have_count(1)
    expect(page.locator("#on-command")).to_be_visible()
    expect(page.get_by_label("Nothing goes online by itself")).to_be_disabled()
