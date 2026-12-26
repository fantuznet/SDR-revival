"""Field tests (fieldtests.py, fieldtests.yaml): the list points to what is there, a tick
needs a day and a radio, and nothing that somebody noted is ever lost."""

import copy
import dataclasses
import io
import json
import re
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml
from sdrbox.cli import build_parser, main
from sdrbox.fieldtests import (
    FILE,
    MAX_RESULTS,
    ListError,
    ResultError,
    Results,
    catalog,
    make_extension,
    parse,
    report,
    view,
)
from test_guide import panels_of, text

from sdrbox import __version__, extensions, userdata

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "sdrbox/src/sdrbox/static"
DOCS = ROOT / "docs"
DAY = date(2026, 12, 27)
NOW = 1_798_372_800.0  # noon of that day, UTC


@pytest.fixture
def kept(tmp_path):
    return Results(tmp_path / "state" / "fieldtests.json", clock=lambda: NOW)


def note(check="bias-tee.hackrf", result="pass", radios=("hackrf",), day=DAY, **more):
    return {
        "check": check,
        "result": result,
        "radios": list(radios),
        "date": day.isoformat(),
        **more,
    }


def point(kept, check="bias-tee.hackrf", here=frozenset()):
    tests = view(catalog(), kept.all(), here)["tests"]
    return next(c for t in tests for c in t["checks"] if c["id"] == check)


# -- the list points to what is there --------------------------------------------------


def pages() -> dict[str, str]:
    source = text(STATIC / "nav.js").split("const PAGES = [")[1].split("];")[0]
    return dict(re.findall(r'\["(\w+)", "([^"]+)"', source))


def test_every_test_opens_a_panel_of_its_page(client, tmp_path):
    m = client.manager
    m.settings = dataclasses.replace(m.settings, data_dir=tmp_path / "data")
    args = build_parser().parse_args(
        ["serve", "--db", str(tmp_path / "m.db"), "--survey-dir", str(tmp_path / "survey"),
         "--data-dir", str(tmp_path / "data"), "--allow-edit", "--allow-tx"]
    )  # fmt: skip
    args.simulate = "demo"
    extensions.build(args, m.config, m)
    try:
        there = {
            (ext.page, p)
            for ext in m.extensions.values()
            if ext.script
            for p in panels_of(ext.script)
        }
        # Only on a box with TDOA nodes, which the demo has not.
        there |= {("track", p) for p in panels_of("tdoa.js")}
        for t in catalog().tests:
            assert not t.page or t.page in pages(), t.id
            assert not t.panel or (t.page, t.panel) in there, f"{t.id}: no {t.panel} on {t.page}"
    finally:
        m.extensions["store"].store.close()


def anchors(doc: Path) -> set[str]:  # as GitHub makes them
    heads = re.findall(r"^#+ (.+)$", re.sub(r"^```.*?^```", "", text(doc), flags=re.M | re.S), re.M)
    plain = [re.sub(r"[^\w\- ]", "", h.replace("`", "").lower()) for h in heads]
    named = re.findall(r'<a id="([^"]+)">', text(doc))
    return {p.strip().replace(" ", "-") for p in plain} | set(named)


def test_every_document_and_heading_exists():
    for t in catalog().tests:
        doc, _, heading = t.doc.partition("#")
        assert (DOCS / doc).is_file(), f"{t.id}: no docs/{doc}"
        assert not heading or heading in anchors(DOCS / doc), f"{t.id}: {doc} has no #{heading}"


def test_quoted_commands_are_real():
    """“sdrbox ...” in a text is a command of this version."""
    parser, seen = build_parser(), 0
    words = [t.needs for t in catalog().tests] + [c.text for c in catalog().checks.values()]
    for command in re.findall(r"“(sdrbox [^”]+)”", "\n".join(words)):
        parser.parse_args(command.split()[1:])
        seen += 1
    assert seen > 5


def test_texts_are_whole_sentences_and_proofs_are_dated():
    for c in catalog().checks.values():
        assert not c.text[0].islower() or c.text.startswith("iPhone"), c.id
        assert c.text.endswith((".", "?")), c.id
        assert len(c.text) <= 200, c.id
        if c.proven:
            assert "2026-12-12" <= c.proven["date"] <= catalog().checked, c.id


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (lambda r: r["tests"].append(copy.deepcopy(r["tests"][0])), "twice in the list: host"),
        (lambda r: r["tests"][0]["checks"][0].update(prooven={}), "unknown key prooven"),
        (lambda r: r["tests"][0]["checks"][0].update(proven={"date": DAY}), "date, with and said"),
        (lambda r: r["tests"][0].update({"with": ["airspyhf"]}), "with: any of"),
        (lambda r: r["tests"][0].update(area="space"), "unknown area"),
        (lambda r: r["left_out"].update({8: "also on the list"}), "twice in the list: 8"),
    ],
)
def test_a_wrong_list_is_refused(change, words):
    raw = yaml.safe_load(FILE.read_text(encoding="utf-8"))
    change(raw)
    with pytest.raises(ListError, match=words):
        parse(raw)


# -- results ------------------------------------------------------------------------------


def test_a_result_is_kept_with_day_radio_and_version(kept):
    kept.add(note(note="3.27 V\n on,  0 V off"), catalog())
    again = Results(kept.path).all()
    assert again == kept.all()
    row = again[0]
    assert (row["date"], row["radios"], row["version"]) == ("2026-12-27", ["hackrf"], __version__)
    assert row["note"] == "3.27 V on, 0 V off"
    assert row["text"].startswith("A HackRF gives 3.0 to 3.3 V")


def test_the_newest_day_counts_whatever_was_proven_elsewhere(kept):
    assert point(kept)["state"] == "done" and not point(kept)["results"]
    kept.add(note(result="fail"), catalog())
    assert point(kept)["state"] == "failed"
    # Noted later, but it was seen earlier.
    kept.add(note(result="pass", day=DAY - timedelta(days=2)), catalog())
    assert point(kept)["state"] == "failed"
    kept.add(note(result="partly"), catalog())  # the same day: the one noted last
    assert [r["result"] for r in point(kept)["results"]] == ["partly", "fail", "pass"]
    assert point(kept)["state"] == "partly"
    counts = view(catalog(), kept.all(), set())["counts"]
    assert (counts["here"], counts["trouble"]) == (1, 1)
    assert counts["done"] == counts["proven"] - 1


@pytest.mark.parametrize(
    ("data", "words"),
    [
        (note(check="bias-tee.nothing"), "no such check"),
        (note(result="yes"), "one of: pass, partly, fail"),
        (note(day=DAY + timedelta(days=2)), "still to come"),
        ({**note(), "date": "27.12.2026"}, "On which day"),
        ({**note(), "date": None}, "On which day"),
        (note(radios=()), "With which radio"),
        (note(radios=("airspy",)), "takes HackRF One"),
        (note(radios=("my-hackrf-0000001",)), "Radios are any of"),
        (note(note="x" * 301), "longer than 300"),
        (note(note=["no", "text"]), "is text"),
        (["no table"], "send {check"),
    ],
)
def test_what_is_no_result_is_refused_in_words(kept, data, words):
    with pytest.raises(ResultError, match=re.escape(words)):
        kept.add(data, catalog())
    assert not kept.path.exists()


def test_a_point_without_a_radio_takes_none(kept):
    kept.add(note("host.ports", radios=()), catalog())
    assert point(kept, "host.ports")["state"] == "done"


def test_a_file_that_cannot_be_read_is_never_written_over(kept):
    kept.path.parent.mkdir()
    for broken in ('{"version": 1, "results": [{"id": 1}]}', "half a fi", "[]"):
        kept.path.write_text(broken)
        with pytest.raises(ResultError, match="cannot be read"):
            kept.all()
        with pytest.raises(ResultError, match="cannot be read"):
            kept.add(note(), catalog())
        with pytest.raises(ResultError, match="cannot be read"):
            kept.drop(1)
        assert kept.path.read_text() == broken


def test_a_file_that_was_repaired_or_restored_is_read_again(kept):
    kept.add(note(), catalog())
    good = kept.path.read_text()
    kept.path.write_text("half")
    with pytest.raises(ResultError):
        kept.all()
    kept.path.write_text(good)
    assert len(kept.all()) == 1
    kept.path.unlink()
    assert kept.all() == []


def test_results_of_points_that_left_the_list_stay_visible(kept):
    kept.add(note(), catalog())
    raw = json.loads(kept.path.read_text())
    raw["results"][0]["check"] = "bias-tee.gone"
    kept.path.write_text(json.dumps(raw))
    got = view(catalog(), kept.all(), set())
    assert [r["check"] for r in got["old"]] == ["bias-tee.gone"]
    assert got["counts"]["here"] == 0
    assert kept.drop(got["old"][0]["id"]) and kept.all() == []


def test_ids_are_not_reused_while_a_result_stands(kept):
    for _ in range(3):
        kept.add(note(), catalog())
    assert kept.drop(2) and not kept.drop(2)
    kept.add(note(), catalog())
    assert [r["id"] for r in kept.all()] == [1, 3, 4]


def test_a_full_file_says_so_and_drops_nothing(kept):
    kept.add(note(), catalog())
    rows = [{**kept.all()[0], "id": i} for i in range(1, MAX_RESULTS + 1)]
    kept._write(rows)
    with pytest.raises(ResultError, match="Take back some"):
        kept.add(note(), catalog())
    assert len(kept.all()) == MAX_RESULTS


def test_the_report_names_no_radio_by_name(kept):
    kept.add(note(note="3.27 V"), catalog())
    kept.add(note("bias-tee.change", "fail", ("airspy", "hackrf")), catalog())
    text_ = report(catalog().test("bias-tee"), kept.all())
    assert text_.splitlines()[0].startswith("Field test: Power for an amplifier")
    assert f"- **passed** on 2026-12-27, HackRF One, sdrbox {__version__}: A HackRF" in text_
    assert text_.count("Note: 3.27 V") == 1
    assert "- **failed** on 2026-12-27, Airspy R2 / Mini and HackRF One" in text_
    assert report(catalog().test("host"), kept.all()) == ""


# -- the API ---------------------------------------------------------------------------------


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A box with a real HackRF and an RTL-SDR that is not plugged in."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(userdata, "STATE", tmp_path)

    def radio(driver, there):
        return NS(spec=NS(match={"driver": driver}), device=object() if there else None)

    def make(demo=False):
        resolved = {"one": radio("hackrf", True), "two": radio("rtlsdr", False)}
        m = NS(settings=NS(demo=demo), resolved=resolved)
        ext = make_extension(None, None, m)
        ext.attach(m)
        app = FastAPI()
        ext.routes(app)
        return TestClient(app)

    return make


def test_the_api_takes_a_result_and_gives_it_back(box, tmp_path):
    c = box()
    got = c.get("/api/fieldtests").json()
    assert not got["simulated"] and got["version"] == __version__
    assert [r["id"] for r in got["radios"] if r["here"]] == ["hackrf"]
    can = {t["id"]: t["possible"] for t in got["tests"]}
    assert can["hackrf"] and can["host"] and not can["rtlsdr"]
    today = {**note(), "date": date.today().isoformat()}
    got = c.post("/api/fieldtests/result", json=today).json()
    assert got["counts"]["here"] == 1
    assert (tmp_path / "fieldtests.json").is_file()
    assert "**passed**" in c.get("/api/fieldtests/report?test=bias-tee").json()["text"]
    assert c.post("/api/fieldtests/result", json={**today, "radios": []}).status_code == 422
    assert c.get("/api/fieldtests/report?test=nothing").status_code == 404
    assert c.delete("/api/fieldtests/result/1").json()["counts"]["here"] == 0
    assert c.delete("/api/fieldtests/result/1").status_code == 404


def test_simulated_radios_prove_nothing(box, tmp_path):
    c = box(demo=True)
    assert c.get("/api/fieldtests").json()["simulated"]
    answer = c.post("/api/fieldtests/result", json=note())
    assert answer.status_code == 409 and "simulated" in answer.json()["detail"]
    assert c.delete("/api/fieldtests/result/1").status_code == 409
    assert list(tmp_path.iterdir()) == []


def test_a_broken_file_is_said_and_the_list_still_shown(box, tmp_path):
    (tmp_path / "fieldtests.json").write_text("half")
    c = box()
    got = c.get("/api/fieldtests").json()
    assert "cannot be read" in got["error"] and got["counts"]["checks"] == len(catalog().checks)
    assert c.post("/api/fieldtests/result", json=note()).status_code == 422
    assert (tmp_path / "fieldtests.json").read_text() == "half"


def test_the_page_never_asks_github():
    source = text(STATIC / "fieldtests.js")
    assert set(re.findall(r'api\((?:"|`)([^"`?$]+)', source)) == {
        "/api/fieldtests",
        "/api/fieldtests/report",
        "/api/fieldtests/result/",
    } - {"/api/fieldtests/result/"}
    assert "fetch(" not in source
    engine = text(ROOT / "sdrbox/src/sdrbox/fieldtests.py")
    assert not re.search(r"\b(urllib|requests|http\.client|subprocess|socket)\b", engine)


def test_backups_and_profiles_hold_the_results(tmp_path):
    from sdrbox.backup import default_items
    from sdrbox.profile import automatic_items

    items = {i.name: i for i in default_items(tmp_path / "stations.yaml")}
    assert items["field-tests"].path.name == "fieldtests.json"
    assert items["field-tests"].path.parent == userdata.STATE
    assert "field-tests" in {i.name for i in automatic_items()}


# -- the command --------------------------------------------------------------------------------


def run(*argv):
    out = io.StringIO()
    return main(["fieldtests", *argv], out), out.getvalue()


def test_the_command_lists_shows_and_reports(kept):
    kept.add(note(note="3.27 V"), catalog())
    file = str(kept.path)
    code, said = run("list", "--file", file)
    assert code == 0 and "1 noted on this box" in said
    assert all(f"  {t.id} " in said and f"(issue {t.issue})" in said for t in catalog().tests)
    code, said = run("list", "--json", "--file", file)
    assert code == 0 and json.loads(said)["counts"]["here"] == 1
    code, said = run("show", "bias-tee", "--file", file)
    assert code == 0 and "[x] A HackRF gives" in said and "[ ] On a stick" in said
    assert "passed here on 2026-12-27 with HackRF One. 3.27 V" in said
    assert run("report", "bias-tee", "--file", file)[1].startswith("Field test: ")
    assert run("report", "host", "--file", file)[0] == 1
    assert run("show", "nothing", "--file", file)[0] == 2
    kept.path.write_text("half")
    assert run("list", "--file", file)[0] == 1
