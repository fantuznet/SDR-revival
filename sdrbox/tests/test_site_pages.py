"""The demo website says nothing that the repository does not back up."""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "site"
MISSING = SITE / "404.html"  # what GitHub Pages shows for an address that is not there
VERIFICATION = SITE / "googlec1debb472ff377e9.html"  # machine-readable site ownership token
PAGES = sorted(set(SITE.glob("*.html")) - {MISSING, VERIFICATION})
MEASURED = json.loads((SITE / "assets" / "measured.json").read_text(encoding="utf-8"))


def flat(text: str) -> str:
    return " ".join(text.split())


def anchors(doc: Path) -> set[str]:
    """The headings of a document as GitHub links them, and its own anchors."""
    text = doc.read_text(encoding="utf-8")
    heads = re.findall(r"^#{1,6} +(.+?) *$", text, re.M)
    slugs = {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in heads}
    return slugs | set(re.findall(r'<a id="([^"]+)"', text))


@pytest.mark.parametrize("name", sorted(MEASURED))
def test_measured_figures_are_quoted_from_the_docs(name):
    figure = MEASURED[name]
    text = flat((ROOT / figure["doc"].split("#")[0]).read_text(encoding="utf-8"))
    assert figure["quotes"]
    for quote in figure["quotes"]:
        assert flat(quote) in text, f"{figure['doc']} no longer says: {quote}"


def test_links_into_the_docs_lead_somewhere():
    found = {m["doc"] for m in MEASURED.values()}
    for path in [*PAGES, *(SITE / "assets").glob("*.js")]:
        text = path.read_text(encoding="utf-8")
        found |= set(re.findall(r"SDR-revival/blob/main/([\w./#-]+)", text))
        if path.name == "decoders.html":
            rows = re.findall(r'"([\w-]+\.md(?:#[\w-]+)?)", "', text)
            assert len(rows) >= 12
            found |= {f"docs/{r}" for r in rows}
    assert len(found) > 12
    for link in sorted(found):
        file, _, anchor = link.partition("#")
        assert (ROOT / file).exists(), link
        if anchor:
            assert anchor in anchors(ROOT / file), link


def test_demo_schedules_cannot_take_a_radio_during_checkup(tmp_path, monkeypatch):
    from sdrbox import config, scheduler

    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import site_record

    def schedules(path):
        return {s.name: s.enabled for s in scheduler.parse_schedules(config.load(path))}

    examples = schedules(site_record.EXAMPLE_STATIONS)
    assert examples["meteor-passes"]
    demo = schedules(site_record._station_file(tmp_path))
    assert demo == dict.fromkeys(examples, False)
    assert schedules(site_record.EXAMPLE_STATIONS) == examples


def test_overview_pictures_are_the_ones_the_build_takes():
    page = set(re.findall(r'data-card="(\w+)"', (SITE / "index.html").read_text(encoding="utf-8")))
    make = (ROOT / "tools" / "make_site.py").read_text(encoding="utf-8")
    page |= set(re.findall(r'^    "[\w/]+\.html": "(\w+)",$', make, re.M))  # for shared links only
    tool = (ROOT / "tools" / "site_screenshots.py").read_text(encoding="utf-8")
    assert page == set(re.findall(r'^    Card\(\s*"(\w+)"', tool, re.M))


def test_readme_charts_show_the_measured_figures(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import make_result_charts

    drawn = make_result_charts.charts()
    assert len(drawn) == 6
    for name, svg in drawn.items():
        kept = (ROOT / "docs" / "img" / name).read_text(encoding="utf-8")
        assert kept == svg, f"run tools/make_result_charts.py: docs/img/{name} is old"


def test_pictures_of_the_front_page_are_there():
    make = (ROOT / "tools" / "make_site.py").read_text(encoding="utf-8")
    shared = set(
        re.findall(r'"([\w-]+\.(?:svg|png|jpg|webp))"', make.split("SITE_IMAGES")[1].split("]")[0])
    )
    for page in PAGES:
        text = page.read_text(encoding="utf-8")
        used = set(re.findall(r'(?:src|srcset)="img/([\w.-]+)"', text))
        assert used <= shared, page.name
    for name in shared:
        assert (ROOT / "docs" / "img" / name).exists(), name


def test_every_own_page_is_in_the_menu():
    menu = set(
        re.findall(r'\["([\w/.]*)", "', (SITE / "assets" / "common.js").read_text(encoding="utf-8"))
    )
    assert {p.name for p in PAGES} <= menu


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_every_page_says_what_it_is(page):
    """The build makes the link previews out of these two."""
    text = page.read_text(encoding="utf-8")
    assert re.search(r"<title>SDR box: .+</title>", text)
    about = re.search(r'<meta name="description" content="([^"]+)">', text)
    assert about and 60 < len(about[1]) < 200


def test_the_missing_page_works_at_any_depth():
    links = re.findall(r'(?:href|src)="([^"]+)"', MISSING.read_text(encoding="utf-8"))
    assert len(links) >= 4
    for link in links:
        assert link.startswith(("/SDR-revival/", "https://")), link
        file = link.removeprefix("/SDR-revival/")
        if file != link and file and not file.startswith("dashboard/"):  # made by the build
            assert (SITE / file).exists(), link


def test_share_pictures_are_taken_by_the_build():
    make = (ROOT / "tools" / "make_site.py").read_text(encoding="utf-8")
    shown = set(re.findall(r'^    "[\w/]+\.html": "(\w+)",$', make, re.M))
    tool = (ROOT / "tools" / "site_screenshots.py").read_text(encoding="utf-8")
    assert len(shown) > 10
    assert shown <= set(re.findall(r'^    Card\(\s*"(\w+)"', tool, re.M))
