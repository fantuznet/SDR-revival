"""Transmitting on a box with accounts: only a person with the right, only what they armed
themselves, and not a second longer than they have it. Fake transmitters, no radio."""

import io
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.web import create_app
from test_txbeacon import box  # noqa: F401
from test_txconsole import GOOD, FakeProc, audit, make, sdrdsp_env  # noqa: F401

from sdrbox import accounts, origin, txconsole

pytestmark = pytest.mark.checkout  # runs sdrdsp from the repository
pytest.importorskip("numpy")  # sdrdsp's --check needs it

TOKEN = "s3cret-token"


@pytest.fixture
def people(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "SCRYPT_LOG_N", 4)
    return accounts.Accounts(tmp_path / "accounts.json", tmp_path / "transmitters.json")


def grant(people, name, call):
    assert people.set_transmit(name, call, io.StringIO()) == 0


@pytest.fixture
def club(tmp_path, people, sdrdsp_env):  # noqa: F811
    """anna and bert may transmit, clara is an admin without that right."""
    m, guard, c = make(tmp_path, simulate=False, popen=FakeProc, accounts=people)
    app = create_app(m, autostart=False, extensions=[guard], token=TOKEN, accounts=people)
    out = {}
    for name, role in (("anna", "viewer"), ("bert", "operator"), ("clara", "admin")):
        first = people.add(name, role)
        who = people.choose_password(people.log_in(name, first), first, f"{first}-own")
        out[name] = TestClient(app, headers={"X-Sdrbox": "1"})
        out[name].cookies.set("sdrbox_session", people.session(who))
    grant(people, "anna", "HB9XYZ")
    grant(people, "bert", "DL1ABC")
    out["token"] = TestClient(app, headers={"X-Sdrbox": "1", "Authorization": f"Bearer {TOKEN}"})
    with TestClient(app):
        yield NS(c=c, people=people, path=tmp_path, **out)


def fire(browser, armed, confirm="HB9GUS"):
    return browser.post("/api/tx/fire", json={"arm_id": armed["arm_id"], "confirm": confirm})


def test_a_person_with_the_right_transmits_with_the_stations_callsign(club):
    armed = club.anna.post("/api/tx/arm", json=GOOD).json()
    assert armed["confirm"] == "HB9GUS"
    assert fire(club.anna, armed, "HB9XYZ").status_code == 422  # their own is not on the air
    r = fire(club.anna, armed)
    assert r.status_code == 200 and r.json()["by"] == "anna"
    assert club.clara.get("/api/tx/console").json()["on_air"]["by"] == "anna"
    lines = {e["event"]: e for e in audit(club.path)}
    for event in ("armed", "fire"):
        assert (lines[event]["person"], lines[event]["person_callsign"]) == ("anna", "HB9XYZ")
    assert "HB9GUS" in lines["fire"]["argv"] and "HB9XYZ" not in lines["fire"]["argv"]
    # Whoever is logged in may stop it, and the log says who did.
    assert club.clara.post("/api/tx/stop").status_code == 200
    assert wait_for(lambda: club.c.current is None)
    assert next(e for e in audit(club.path) if e["event"] == "stop")["person"] == "clara"
    history = club.bert.get("/api/tx/audit").text
    assert "HB9XYZ" in history and "clara" in history


@pytest.mark.parametrize("who", ["clara", "token"])
def test_nobody_else_arms_or_fires(club, who):
    other = getattr(club, who)
    armed = club.anna.post("/api/tx/arm", json=GOOD).json()
    for path, body in (
        ("/api/tx/arm", GOOD),
        ("/api/tx/preview", GOOD),
        ("/api/tx/fire", {"arm_id": armed["arm_id"], "confirm": "HB9GUS"}),
        ("/api/tx/gps/dismiss", {"time": 1}),
    ):
        assert other.post(path, json=body).status_code == 403, path
    assert club.c.current is None
    assert other.post("/api/tx/disarm").json()["disarmed"] == [armed["arm_id"]]


def test_the_console_asks_for_the_right_itself(club):
    """Not only the list of addresses: a mistake there must not open the transmitter."""
    for asked in (dict(where="1.2.3.4"), dict(name="clara", account="made-up")):
        with origin.by("person", asked.get("name", ""), account=asked.get("account", "")):
            with pytest.raises(txconsole.ConsoleError) as said:
                club.c.arm(GOOD, "x")
            assert said.value.status == 403
    assert audit(club.path)[-1]["reason"] == "no right to transmit"


def test_only_who_armed_it_sends_it(club):
    armed = club.anna.post("/api/tx/arm", json=GOOD).json()
    r = fire(club.bert, armed)
    assert r.status_code == 403 and "anna armed this" in r.json()["detail"]
    assert club.c.current is None and audit(club.path)[-1]["reason"] == "armed by somebody else"
    assert fire(club.anna, armed).status_code == 200


TAKEN = {
    "the right": lambda p: grant(p, "anna", None),
    "the account": lambda p: p.remove("anna"),
    "switched off": lambda p: p.set_off("anna", True),
    "a damaged file": lambda p: p.path.write_text("{"),
    "another callsign": lambda p: grant(p, "anna", "HB9AAA"),
}


@pytest.mark.parametrize("how", TAKEN)
def test_what_is_armed_is_not_sent_without_the_right(club, how):
    armed = club.anna.post("/api/tx/arm", json=GOOD).json()
    TAKEN[how](club.people)
    assert fire(club.anna, armed).status_code in (401, 403)
    assert club.c.current is None


@pytest.mark.parametrize("how", TAKEN)
def test_what_is_on_the_air_stops_with_the_right(club, how):
    assert fire(club.anna, club.anna.post("/api/tx/arm", json=GOOD).json()).status_code == 200
    tx = club.c.current
    grant(club.people, "bert", None)  # of somebody else: goes on
    club.people.set_role("anna", "operator")
    assert not wait_for(lambda: club.c.current is None, timeout=0.6)
    TAKEN[how](club.people)
    assert wait_for(lambda: club.c.current is None)
    assert tx.stop_reason == txconsole.NO_RIGHT_NOW


def test_the_first_account_ends_what_the_token_started(tmp_path, people, sdrdsp_env):  # noqa: F811
    _, _, c = make(tmp_path, simulate=False, popen=FakeProc, accounts=people)
    armed = c.arm(GOOD, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    assert c.current and "person" not in audit(tmp_path)[-1]
    people.add("anna", "admin")
    assert wait_for(lambda: c.current is None)


def test_a_beacon_ends_when_its_person_loses_the_right(box, people):  # noqa: F811
    b = box(accounts=people)
    people.add("anna", "viewer")
    grant(people, "anna", "HB9XYZ")
    ident = people.rows()[0]["id"]
    with origin.by("person", "anna", account=ident):
        view = b.ask()
    assert view["by"] == "anna" and b.events("beacon")[0]["person_callsign"] == "HB9XYZ"
    b.step(b.c.beacon.next)
    assert b.c.current.armed.by.name == "anna" and b.events("fire")[0]["person"] == "anna"
    b.finish()
    b.step()
    sent = len(b.procs)
    grant(people, "anna", None)
    beacon = b.c.beacon
    b.step(b.now + 3600)
    assert not beacon.on and "may not transmit any more" in beacon.ended_why
    assert len(b.procs) == sent
