"""scripts/ci/field_tests.py: every difference between the list of field tests and the
GitHub issues is found, and docs/field-tests.md shows the list of today."""

import importlib.util
import json
from pathlib import Path

import pytest
from sdrbox.fieldtests import catalog, parse

ROOT = Path(__file__).resolve().parents[2]


def _tool():
    path = ROOT / "scripts/ci/field_tests.py"
    spec = importlib.util.spec_from_file_location("field_tests", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tool = _tool()

LIST = """
checked: 2026-12-26
areas: {radios: Radios}
left_out: {9: nothing to try}
tests:
  - id: tee
    issue: 7
    area: radios
    title: Bias tee
    with: [airspy, hackrf]
    other: ["Idea for later"]
    checks:
      - {id: airspy, line: "Airspy R2: sdrbox bias-tee", text: "It works.",
         proven: {date: 2026-12-26, with: Airspy R2, said: 4.5 V}}
      - {id: hackrf, line: "HackRF One (see docs)", text: "It works."}
      - {id: extra, text: "Only in a comment."}
"""
BODY = """Try this on **real** radios:

- [x] **Airspy R2:** `sdrbox bias-tee set airspy on` gives 4.5 V
- [ ] HackRF One ([see docs](https://example.org/a)): 3.3 V
* [ ] Idea for later: a meter in the dashboard

- no task
"""


@pytest.fixture
def tests():
    import yaml

    return parse(yaml.safe_load(LIST))


def issue(number=7, body=BODY, state="open", labels=("hardware",), title="Bias tee"):
    names = [{"name": n} for n in labels]
    return {"number": number, "body": body, "state": state, "labels": names, "title": title}


def said(tests, *issues):
    found = tool.differences(tests, [*issues, issue(9)])
    return [d.partition(": ")[2] for d in found]


def test_nothing_to_say_when_both_agree(tests):
    assert said(tests, issue()) == []


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (("- [x] **Airspy", "- [ ] **Airspy"), "tee.airspy is proven in the list and not ticked"),
        (("- [ ] HackRF", "- [X] HackRF"), "tee.hackrf is ticked on GitHub and not proven"),
        (("- [ ] HackRF One", "- [ ] The HackRF"), "no line begins with 'HackRF One (see docs)'"),
        (("- no task", "- [ ] A new point"), "not on the list: 'A new point'"),
        (("- no task", "- [ ] HackRF One (see docs) again"), "2 lines begin with 'HackRF One"),
        (("* [ ] Idea", "* [ ] Thought"), "no line begins with 'Idea for later' (other)"),
    ],
)
def test_every_kind_of_difference_is_found(tests, change, words):
    assert BODY.count(change[0]) == 1
    found = said(tests, issue(body=BODY.replace(*change)))
    assert any(d.startswith(words) for d in found), found


def test_an_issue_is_closed_when_everything_is_proven_and_not_before(tests):
    assert said(tests, issue(state="closed")) == [
        "closed on GitHub, and the list still has tee.hackrf, tee.extra open"
    ]


def test_issues_that_nobody_put_on_the_list(tests):
    new = issue(12, labels=("hardware", "bug"), title="New radio")
    assert tool.differences(tests, [issue(), issue(9), new]) == [
        "https://github.com/fantuznet/sdr-revival/issues/12 (New radio): "
        "labelled 'hardware', not on the list"
    ]
    assert said(tests, issue(), issue(12, labels=("bug",)), issue(13, state="closed")) == []
    # A reason to leave an issue out ends with the issue.
    gone = tool.differences(tests, [issue(), issue(9, state="closed")])
    assert gone == [
        "https://github.com/fantuznet/sdr-revival/issues/9: left out of the list, "
        "and not open any more"
    ]
    assert said(tests) == ["there is no such issue"]


def test_the_command_reads_saved_answers_and_leaves_out_pull_requests(tests, tmp_path, monkeypatch):
    monkeypatch.setattr(tool, "catalog", lambda: tests)
    pull = {**issue(12), "pull_request": {}}
    (tmp_path / "1.json").write_text(json.dumps([issue(), pull]))
    (tmp_path / "2.json").write_text(json.dumps([issue(9)]))
    files = [str(tmp_path / "1.json"), str(tmp_path / "2.json")]
    assert tool.main(["compare", "--issues", *files]) == 0
    assert tool.main(["compare", "--issues", files[0]]) == 1


def test_all_pages_are_read(monkeypatch):
    asked = []

    class Answer:
        def __init__(self, rows):
            self.rows = rows

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read(self, *_):
            return json.dumps(self.rows).encode()

    def urlopen(req, timeout):
        asked.append(req.full_url.rsplit("=", 1)[1])
        n = {"1": 100, "2": 100, "3": 1}[asked[-1]]
        return Answer([{"number": i} for i in range(n)])

    monkeypatch.setattr(tool.urllib.request, "urlopen", urlopen)
    assert len(tool.fetch("a/b")) == 201 and asked == ["1", "2", "3"]


def test_the_document_shows_the_list_of_today():
    text = tool.DOC.read_text(encoding="utf-8")
    now = tool.written(text, catalog())
    assert text == now, "run: python3 scripts/ci/field_tests.py docs"


def test_only_what_stands_between_the_marks_is_written(tests):
    text = f"before\n{tool.BEGIN}\nold\n{tool.END}\nafter\n"
    new = tool.written(text, tests)
    assert new.startswith(f"before\n{tool.BEGIN}\n") and new.endswith(f"{tool.END}\nafter\n")
    assert "old" not in new and "- [x] It works. *2026-12-26, Airspy R2: 4.5 V*" in new
    assert tool.written(new, tests) == new
    with pytest.raises(SystemExit):
        tool.written("no marks", tests)
