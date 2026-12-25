"""Finding a place by name: what is asked of the geocoder and what is kept."""

import io
import json
import urllib.error
import urllib.parse

import pytest

from sdrdsp import panel
from sdrdsp.rfmap import places


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def row(**kw):
    return dict(
        display_name="Made-up Hill, Some Valley", lat="46.5123456", lon="7.0", addresstype="peak",
        importance=0.4,
    ) | kw  # fmt: skip


def test_asks_for_the_name_only_and_keeps_name_kind_and_place():
    asked = []

    def spy(req, timeout=0):
        asked.append(req)
        return Reply(json.dumps([row(), row(lat="95"), row(lon="east"), "odd"]).encode())

    assert places.search("  Made-up  Hill ", spy) == [
        {"name": "Made-up Hill, Some Valley", "kind": "peak", "lat": 46.512346, "lon": 7.0}
    ]
    (req,) = asked
    url = urllib.parse.urlsplit(req.full_url)
    assert url.scheme == "https" and url.netloc == "nominatim.openstreetmap.org"
    query = urllib.parse.parse_qs(url.query)
    assert query["q"] == ["Made-up Hill"] and set(query) == {"q", "format", "limit"}
    assert "sdr-revival" in req.get_header("User-agent")  # the server's rule: name the program


@pytest.mark.parametrize("name", ["", " x ", "a" * 121, "two\nlines", None, 7])
def test_refuses_what_is_not_a_name(name):
    with pytest.raises(ValueError, match="name of a place"):
        places.search(name, lambda *a, **k: pytest.fail("asked the server"))


def _fails(exc):
    def opener(req, timeout=0):
        raise exc

    return opener


@pytest.mark.parametrize(
    ("opener", "says"),
    [
        (_fails(urllib.error.HTTPError("u", 429, "slow down", {}, io.BytesIO())), "HTTP 429"),
        (_fails(urllib.error.URLError("no route")), "could not reach"),
        (_fails(TimeoutError()), "could not reach"),
        (lambda req, timeout=0: Reply(b"<html>"), "not understand"),
        (lambda req, timeout=0: Reply(b'{"error": 1}'), "not understand"),
        (lambda req, timeout=0: Reply(b" " * (places.MAX_BYTES + 1)), "not understand"),
    ],
)
def test_says_why_there_is_no_answer(opener, says):
    with pytest.raises(ValueError, match=says):
        places.search("Made-up Hill", opener)


def test_long_names_are_cut_and_cannot_hide_control_characters():
    data = json.dumps([row(display_name="A\u202e" + "b" * 500)] * 20).encode()
    got = places.search("Made-up Hill", lambda req, timeout=0: Reply(data))
    assert len(got) == places.LIMIT and len(got[0]["name"]) == places.NAME
    assert "\u202e" not in got[0]["name"]


def test_panel_command(monkeypatch, capsys):
    monkeypatch.setattr(
        places.urllib.request, "urlopen", lambda req, timeout=0: Reply(json.dumps([row()]).encode())
    )
    assert panel.main(["rfmap-place", "--name=-odd name"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["places"][0]["lat"] == 46.512346 and "OpenStreetMap" in got["credit"]
    assert panel.main(["rfmap-place", "--name="]) != 0
    assert "name of a place" in json.loads(capsys.readouterr().out)["error"]
