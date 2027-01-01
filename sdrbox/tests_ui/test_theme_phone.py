"""Light, dark and night (static/theme.js) on every page, and what every page
does for a phone (static/base.css, the tables in static/dom.js)."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import base64
import os
import re

import pytest
from sdrbox.extensions import PAGES
from test_dashboard import TOKEN, expect, go, log_in, page, playwright, server, show  # noqa: F401
from test_dashboard_polish import browser_page, no_sideways_scroll

PHONE = {"width": 390, "height": 844}
PATHS = ["/" if p == "home" else f"/{p}" for p in PAGES] + ["/map", "/point", "/tx"]

# The strongest red, green and blue of a screenshot, read by the browser itself.
BRIGHTEST = """async (png) => {
  const image = await createImageBitmap(await (await fetch("data:image/png;base64," + png)).blob());
  const canvas = new OffscreenCanvas(image.width, image.height), g = canvas.getContext("2d");
  g.drawImage(image, 0, 0);
  const most = [0, 0, 0], {data} = g.getImageData(0, 0, image.width, image.height);
  for (let i = 0; i < data.length; i += 4) for (let k = 0; k < 3; k++) most[k] = Math.max(most[k], data[i + k]);
  return most;
}"""

# Says which callbacks ran when a browser reports a "ResizeObserver loop" (issue 457).
# Only WebKit tells Playwright by itself; every browser tells the page.
SIZE_LOOPS = """(() => {
  const frame = [], Real = window.ResizeObserver;
  window.ResizeObserver = class extends Real {
    constructor(work) {
      const name = (work.name || "anonymous").slice(0, 64);
      const from = (new Error().stack || "").split("\\n").slice(1, 5)
        .map((l) => l.trim().slice(0, 180)).filter(Boolean).join(" < ");
      super((entries, observer) => {
        // A loop is reported after delivery, before the next animation frame.
        // Callbacks from an earlier frame are no longer candidates.
        if (!frame.length) requestAnimationFrame(() => { frame.length = 0; });
        const targets = entries.slice(0, 3).map(({target}) =>
          (target.id || target.closest("[id]")?.id || target.tagName).slice(0, 64));
        frame.push(name + " [" + targets.join(",") + "] " + from);
        if (frame.length > 6) frame.shift();
        work.call(observer, entries, observer);
      });
    }
  };
  addEventListener("error", (e) => {
    if (/ResizeObserver/.test(e.message)) console.warn("size loop on", location.pathname, "after", frame.join(" | "));
  });
})()"""


def watch_size_loops(page) -> list[str]:
    """What the page says about size loops, from now on."""
    said: list[str] = []
    page.add_init_script(SIZE_LOOPS)

    # Keep the earliest evidence even if a bug repeats on every frame.
    def remember(message):
        if len(said) < 6 and message.text.startswith("size loop"):
            said.append(message.text[:6400])

    page.on("console", remember)
    return said


def brightest(browser, png: bytes) -> list[int]:
    blank = browser.new_page()  # the dashboard's own page may not fetch a data: address
    try:
        return blank.evaluate(BRIGHTEST, base64.b64encode(png).decode())
    finally:
        blank.close()


def theme(pg):
    return pg.evaluate("document.documentElement.dataset.theme")


def test_the_choice_of_colours(page):
    log_in(page)
    pick = page.locator("#theme")
    # Auto follows the device, also while the page is open.
    expect(pick).to_have_value("auto")
    assert theme(page) == "light"
    page.emulate_media(color_scheme="dark")
    page.wait_for_function("() => document.documentElement.dataset.theme === 'dark'")
    # A choice wins over the device, on every page and after a reload.
    pick.select_option("light")
    assert theme(page) == "light"
    pick.select_option("night")
    assert page.locator("meta[name=theme-color]").get_attribute("content") == "#000000"
    for path in ("/map", "/point", "/tx", "/guide", "/"):
        page.goto(re.match(r"https?://[^/]+", page.url)[0] + path)
        expect(page.locator("#theme")).to_have_value("night")
        assert theme(page) == "night", path
    # What an older or a broken page left behind is no colour.
    page.evaluate("localStorage.setItem('sdrbox.theme', 'pink')")
    page.reload()
    expect(pick).to_have_value("auto")


def test_another_tab_follows(page, server):
    context = page.context.browser.new_context(color_scheme="dark")
    one, two = context.new_page(), context.new_page()
    for tab in (one, two):
        tab.goto(server["url"] + "/point")
    one.locator("#theme").select_option("night")
    two.wait_for_function("() => document.documentElement.dataset.theme === 'night'")
    expect(two.locator("#theme")).to_have_value("night")
    two.locator("#theme").select_option("auto")
    one.wait_for_function("() => document.documentElement.dataset.theme === 'dark'")
    expect(one.locator("#theme")).to_have_value("auto")
    assert one.evaluate("localStorage.getItem('sdrbox.theme')") is None


def test_night_gives_off_red_light_only(server):
    """Green and blue light end the eyes' night vision: not one pixel of them on
    any page, whatever its maps, charts and waterfalls draw."""
    with browser_page(server, PHONE) as pg:
        log_in(pg)
        browser = pg.context.browser
        assert min(brightest(browser, pg.screenshot())) > 200  # the check sees light
        pg.locator("#theme").select_option("night")
        for path in PATHS:
            pg.goto(server["url"] + path)
            expect(pg.locator("#pages a[aria-current=page]")).to_be_visible()
            pg.wait_for_timeout(1200)  # the first panels draw
            for part in ("top", "further down"):
                # After a jump a busy computer can take its picture before the page is painted.
                for _ in range(20):
                    red, green, blue = brightest(browser, pg.screenshot())
                    assert max(green, blue) <= 2, f"{path}, {part}: green {green}, blue {blue}"
                    if red > 150:
                        break
                    pg.wait_for_timeout(500)
                else:
                    raise AssertionError(
                        f"{path}, {part}: nothing to read at {pg.evaluate('scrollY')} px"
                    )
                pg.mouse.wheel(0, 1500)
                pg.wait_for_timeout(500)
        # A dialog lies above the page, and above what makes the page red.
        pg.goto(server["url"])
        pg.locator("#stations button[data-action=edit]").first.click()
        expect(pg.locator("#edit-dlg")).to_be_visible()
        red, green, blue = brightest(browser, pg.screenshot())
        assert red > 150 and max(green, blue) <= 2, (red, green, blue)


def test_state_is_told_by_shape_at_night(page):
    log_in(page)
    page.locator("#theme").select_option("night")
    look = """(kind) => {
      const dot = Object.assign(document.createElement("span"), {className: "dot " + kind});
      document.querySelector("main").append(dot);
      const s = getComputedStyle(dot), out = [s.borderRadius, s.borderWidth, s.rotate].join();
      dot.remove();
      return out;
    }"""
    assert len({page.evaluate(look, k) for k in ("ok", "warn", "fail")}) == 3
    # The same in the plan of the radios: what its legend shows differs without a colour.
    show(page, "#rp-card")
    marks = page.locator("#rp-key .rp-seg").evaluate_all(
        """(all) => all.map((e) => {
          const s = getComputedStyle(e);
          return [s.height, s.boxShadow.includes("inset"), s.backgroundImage].join();
        })"""
    )
    assert len(marks) == 6
    assert len(set(marks[:5])) == 5  # the last one, in between, is only fainter


# What is pressed or filled in, and tables that go over the edge of their place.
PHONE_LOOK = """() => {
  const name = (e) => `${e.closest(".panel")?.id || ""} ${e.id || e.textContent.trim().slice(0, 30) || e.className}`;
  const seen = (e) => e.offsetParent && getComputedStyle(e).visibility !== "hidden";
  const out = {low: [], zoom: [], wide: []};
  for (const e of document.querySelectorAll("button:not(.link), select, a.button, textarea, input")) {
    if (!seen(e) || e.classList.contains("visually-hidden")) continue;
    const box = ["checkbox", "radio", "range", "color", "file"].includes(e.type);
    if (!box && e.offsetHeight < 34) out.low.push(`${name(e)} ${e.offsetHeight}px`);
    if (!box && e.tagName !== "BUTTON" && e.tagName !== "A" && parseFloat(getComputedStyle(e).fontSize) < 16) out.zoom.push(name(e));
    if (["checkbox", "radio"].includes(e.type) && e.offsetHeight < 20) out.low.push(`${name(e)} ${e.offsetHeight}px`);
  }
  for (const t of document.querySelectorAll("main table:not(.grid)")) {
    if (seen(t) && t.offsetWidth > t.parentElement.clientWidth + 1) out.wide.push(name(t));
  }
  return out;
}"""


def test_every_page_fits_a_finger_and_a_phone(server):
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        context = browser.new_context(viewport=PHONE, is_mobile=True, has_touch=True)
        pg = context.new_page()
        loops = watch_size_loops(pg)
        pg.add_init_script("window.SDRBOX_EAGER = true")  # every panel draws at once
        pg.goto(server["url"])
        log_in(pg)
        for path in PATHS:
            pg.goto(server["url"] + path)
            pg.wait_for_timeout(2500)
            no_sideways_scroll(pg)
            # A browser lays a fold out only when it is opened: what is in it counts too.
            pg.evaluate(
                "document.querySelectorAll('main details:has(table)').forEach((d) => { d.open = true; })"
            )
            pg.wait_for_timeout(250)
            no_sideways_scroll(pg)
            look = pg.evaluate(PHONE_LOOK)
            assert look == {"low": [], "zoom": [], "wide": []}, path
            # The stations have a layout of their own for a phone.
            assert pg.locator("table.stations.stack").count() == 0, path
            # Turned on its side and back.
            for size in ({"width": 844, "height": 390}, PHONE):
                pg.set_viewport_size(size)
                pg.wait_for_timeout(250)
            assert loops == [], path
        browser.close()


def test_the_tabs_stay_where_they_are_after_the_login(page, server):
    """A tap on a tab that moves away under the finger opens nothing."""
    top = "() => document.getElementById('pages').getBoundingClientRect().top"
    before = {}
    page.wait_for_function("() => document.querySelector('#login:not([hidden])')")
    for width in (360, 375, 390, 412, 430, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        before[width] = page.evaluate(top)
    log_in(page)
    expect(page.locator("#summary")).to_contain_text("6/6 receivers present")
    for width, at in before.items():
        page.set_viewport_size({"width": width, "height": 800})
        assert page.evaluate(top) == at, width


def test_a_wide_table_becomes_blocks_on_a_phone(page):
    page.set_viewport_size(PHONE)
    loops = watch_size_loops(page)
    page.reload()
    log_in(page)
    page.evaluate(
        """() => {
          const place = Object.assign(document.createElement("div"), {id: "place", style: "overflow:auto"});
          place.innerHTML = `<table id="made"></table>`;
          document.querySelector("main").prepend(place);
        }"""
    )
    fill = """(name) => {
      const cells = ["rtl-v3", "1090 MHz", "a".repeat(60), "", "running"];
      sdrboxPatch(document.getElementById("made"), "<tr><th>Radio</th><th>MHz</th><th>" + name + "</th><th>Empty</th><th>State</th></tr>"
        + `<tr>${cells.map((c) => `<td>${c}</td>`).join("")}</tr>`);
    }"""
    page.evaluate(fill, 'What "it" does')
    made = page.locator("#made")
    expect(made).to_have_class("stack")
    expect(made.locator("th").first).to_be_hidden()
    expect(made.locator("td").nth(3)).to_be_hidden()  # nothing in it: no name either
    word = "(e) => getComputedStyle(e, '::before').content"
    assert "What" in made.locator("td").nth(2).evaluate(word)
    assert made.locator("td").nth(4).evaluate(word) == '"State "'
    assert made.evaluate("(e) => e.offsetWidth <= e.parentElement.clientWidth")
    # A live update that names a column otherwise.
    page.evaluate(fill, "Job")
    page.wait_for_function(
        "() => getComputedStyle(document.querySelector('#made').rows[1].cells[2], '::before').content.startsWith('\"Job')"
    )
    # A panel can update a heading inside a size callback. The mutation
    # observer must not synchronously change the table layout in that frame.
    assert page.evaluate("""() => new Promise(resolve => {
      const table = document.querySelector("#made");
      const probe = new ResizeObserver(() => {
        probe.disconnect();
        const old = table.style.getPropertyValue("--h3");
        table.rows[0].cells[2].textContent = "Activity";
        queueMicrotask(() => resolve(table.style.getPropertyValue("--h3") === old));
      });
      probe.observe(table);
    })""")
    page.wait_for_function(
        """() => document.querySelector('#made').style.getPropertyValue('--h3').includes('Activity')"""
    )
    # One that arrives whole.
    page.evaluate(
        """() => {
          const late = made.cloneNode(true);
          late.id = "late"; late.className = "";
          document.querySelector("#place").append(late);
        }"""
    )
    expect(page.locator("#late")).to_have_class("stack")
    page.wait_for_timeout(100)
    assert loops == []
    # Turned on its side or on a desk: a table again.
    page.set_viewport_size({"width": 1200, "height": 800})
    expect(made).not_to_have_class("stack")
    expect(made.locator("th").first).to_be_visible()


@pytest.mark.parametrize("size", [(375, 553), (390, 664), (390, 844), (844, 390)])
def test_meter_rose_and_button_on_one_screen(page, server, size):
    """The Point page in one hand: a phone with its browser's bars leaves this much."""
    page.set_viewport_size({"width": size[0], "height": size[1]})
    log_in(page)
    page.goto(server["url"] + "/point")
    expect(page.locator("#act")).to_be_visible()
    # Both come with answers of the box, and may start a second row in the header.
    expect(page.locator("#logout")).to_be_visible()
    expect(page.locator("#demo-tag")).to_be_visible()
    page.evaluate(
        "() => scrollTo(0, document.querySelector('#act').getBoundingClientRect().bottom + scrollY - innerHeight + 4)"
    )
    page.wait_for_timeout(200)
    for part in ("#m-level", "#m-scale", "#d-bearing", "#dial", "#act"):
        box = page.locator(part).bounding_box()
        assert box["y"] >= 0 and box["y"] + box["height"] <= size[1], (part, box)
    if size[1] > 800:  # a tall phone shows them without scrolling, on a box with real radios
        page.evaluate(
            "() => { document.querySelector('#demo-tag').hidden = true; scrollTo(0, 0); }"
        )
        box = page.locator("#act").bounding_box()
        assert box["y"] + box["height"] <= size[1], box
    # Nothing covers the rose or the reading over it.
    assert (
        page.evaluate(
            "() => { const r = document.querySelector('#d-bearing').getBoundingClientRect();"
            " return document.elementFromPoint(r.x + 5, r.y + r.height / 2).id; }"
        )
        == "d-bearing"
    )
