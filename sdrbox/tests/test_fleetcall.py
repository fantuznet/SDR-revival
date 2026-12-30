"""A box that calls the main box (fleetcall.py), over real HTTPS on this computer."""

import http.client
import io
import json
import socket
import ssl
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sdrbox.cli import main
from sdrbox.tlspin import pin_of_file
from test_fleet import REPORT, new_certificate

from sdrbox import fleet, fleetcall


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    return new_certificate(tmp_path_factory.mktemp("cert"))


def run(*argv):
    out = io.StringIO()
    return main(["fleet", *map(str, argv)], out), out.getvalue()


@pytest.fixture
def invited(tmp_path, certificate):
    """One invited box, "cabin": where the listener is, its code, what came in."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    file = tmp_path / "invited.json"
    code, text = run("invite", "cabin", "--host", "127.0.0.1", "--port", port, "--file", file,
                     "--cert-file", certificate[0])  # fmt: skip
    assert code == 0, text
    now = [time.time()]
    post = fleetcall.Post(file, clock=lambda: now[0])
    door = fleetcall.Reception("127.0.0.1", *map(str, certificate), post)
    door.turn()
    assert door.error is None
    word = next(w for w in text.split() if w.startswith(fleetcall.PREFIX))
    yield SimpleNamespace(port=port, file=file, code=word, post=post, door=door, now=now, text=text,
                          cert=certificate[0])  # fmt: skip
    door._close()


def caller(tmp_path, code, report=lambda: REPORT):
    said = run("call", code, "--file", tmp_path / "call.json")
    assert said[0] == 0, said
    return fleetcall.Caller(report, tmp_path / "call.json"), said[1]


def ask(at, method="POST", path="/report", key="", body=b"{}", headers=None):
    context = ssl._create_unverified_context()
    c = http.client.HTTPSConnection("127.0.0.1", at.port, context=context, timeout=10)
    c.request(method, path, body, {"Authorization": f"Bearer {key}", **(headers or {})})
    r = c.getresponse()
    out = r.status, r.read()
    c.close()
    return out


def test_a_box_calls_and_is_on_the_page(invited, tmp_path):
    key = fleet.read_code(invited.code, fleetcall.PREFIX).key
    assert key not in invited.file.read_text()  # only its hash is kept
    assert key not in invited.text.replace(invited.code, "")
    c, said = caller(tmp_path, invited.code)
    assert "every 30 seconds" in said and "does not answer" not in said
    assert c.turn() == fleetcall.EVERY and c.state == "calls 127.0.0.1"
    f = fleet.Fleet([], SimpleNamespace(report=lambda: {"host": "pc", "started": 0, "decodes": []}))
    f.post = invited.post
    row = f.page()["boxes"][1]
    assert (row["name"], row["state"], row["calls"]) == ("cabin", "up", True)
    # It said that it may be controlled: from here it cannot.
    assert not row["report"]["control"] and not row["report"]["messages"]
    assert f.act("cabin", "ism", "start")[0] == 409
    assert f.act("nobody", "ism", "start")[0] == 404
    assert [r.status for r in f.health()] and f.health()[0].status != "FAIL"
    invited.now[0] += fleetcall.QUIET + 1
    assert f.page()["boxes"][1]["state"] == "down"
    assert f.health()[0].status == "FAIL"
    c.turn()
    assert f.page()["boxes"][1]["state"] == "up"


def test_everybody_else_learns_nothing(invited):
    key = fleet.read_code(invited.code, fleetcall.PREFIX).key
    nothing = (404, b'{"detail": "nothing here"}')
    assert ask(invited) == ask(invited, key="x" * 43) == nothing
    assert ask(invited, key=key, path="/api/fleet") == nothing
    assert ask(invited, "GET", key=key, path="/") == nothing
    assert ask(invited, key=key, body=b"[]")[0] == 422
    assert ask(invited, key=key, body=b"[" * 9999)[0] == 422
    assert ask(invited, key=key, headers={"Content-Length": str(10**8)})[0] == 413
    assert ask(invited, key=key, headers={"Content-Length": "-1"})[0] == 413
    assert invited.post.boxes()[0].state == "new"


def test_silent_callers_do_not_shut_out_the_others(invited, tmp_path):
    idle = [socket.create_connection(("127.0.0.1", invited.port)) for _ in range(3)]
    try:
        assert caller(tmp_path, invited.code)[0].turn() == fleetcall.EVERY
        assert invited.post.boxes()[0].state == "up"
    finally:
        for s in idle:
            s.close()


def test_a_box_is_shut_out_again(invited, tmp_path):
    c, _ = caller(tmp_path, invited.code)
    c.turn()
    assert run("invite", "--file", invited.file)[1].startswith("cabin\n")
    assert run("invite", "cabin", "--off", "--file", invited.file)[0] == 0
    invited.door.turn()
    assert invited.door._server is None  # the port is closed again
    assert invited.post.boxes() == []
    c.turn()
    assert c.state.startswith("cannot reach 127.0.0.1")
    assert run("call", "--off", "--file", c.path)[0] == 0
    c.turn()
    assert c.state == ""


def test_a_new_invitation_ends_the_old_one(invited, tmp_path):
    c, _ = caller(tmp_path, invited.code)
    run(
        "invite",
        "cabin",
        "--host",
        "127.0.0.1",
        "--file",
        invited.file,
        "--cert-file",
        invited.cert,
    )
    invited.door.turn()
    c.turn()
    assert "HTTP 404" in c.state and invited.post.port == invited.port


def test_another_machine_at_that_address_gets_nothing(invited, tmp_path):
    other, _ = new_certificate(tmp_path, "other")
    p = fleet.read_code(invited.code, fleetcall.PREFIX)
    wrong = fleet.Pairing(p.host, p.addresses, p.port, pin_of_file(other), p.key)
    c, said = caller(tmp_path, wrong.code(fleetcall.PREFIX))
    assert "another machine" in said
    c.turn()
    assert "another key" in c.state and invited.post.boxes()[0].state == "new"


def test_the_two_kinds_of_code_are_not_mixed_up(invited, tmp_path):
    assert "starts with sdrbox-call:" in run("call", "sdrbox-fleet:x", "--file", tmp_path / "c")[1]
    with pytest.raises(fleet.PairingError):
        fleet.read_code(invited.code)


@pytest.mark.parametrize("argv", [("a/b", "--host", "x"), ("cabin",), ("cabin", "--host", "-x y")])
def test_an_invitation_that_makes_no_sense(argv, tmp_path):
    code, text = run("invite", *argv, "--file", tmp_path / "i.json")
    assert code == 2 and text.startswith("error: ") and not Path(tmp_path / "i.json").exists()


@pytest.mark.parametrize("text", ["", "[]", "{", '{"port": 0, "boxes": {}}', '{"port": 1, "boxes": []}',
                                  '{"port": 8443, "boxes": {"a": "short", "b": 5}}'])  # fmt: skip
def test_a_broken_file_invites_nobody(text, tmp_path):
    (tmp_path / "i.json").write_text(text)
    assert fleetcall.invited(tmp_path / "i.json")[1] == {}
    (tmp_path / "c.json").write_text(json.dumps({"host": "x"}))
    c = fleetcall.Caller(dict, tmp_path / "c.json", http=lambda *a, **k: pytest.fail("called"))
    c.turn()
    assert "cannot read" in c.state
