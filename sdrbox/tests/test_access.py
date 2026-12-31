"""Roles (access.py): one list has every address, and web.py keeps to it."""

import io
import json
import re
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.access import LOOK, MANAGE, NEEDS, OPERATE, RIGHTS, TRANSMIT
from sdrbox.cli import build_parser
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import CSRF_HEADER, create_app

from sdrbox import access, accounts, extensions
from sdrbox import config as cfg

TOKEN = "s3cret-token"
FIXED = ("/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc", "/static")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(accounts, "SCRYPT_LOG_N", 4)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Every address is asked here, also those that ask other computers. None is reached."""
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")  # for the programs it starts, too
    monkeypatch.setattr(urllib.request, "_opener", None)  # it keeps the proxies it began with


@pytest.fixture
def box(example_config_path, tmp_path):
    """The demo box with every feature, a token and an empty list of people."""
    raw = yaml.safe_load(example_config_path.read_text())
    raw["tdoa_node"] = {"device": next(iter(raw["devices"])), "name": "pi-far"}
    nodes = example_config_path.parents[2] / "config" / "tdoa-nodes.example.toml"
    raw["tdoa"] = {"nodes": str(nodes), "freq": "227.0M", "rate": "2.4M", "seconds": 1}
    m = Manager(
        cfg.parse(raw),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path / "data"),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    args = build_parser().parse_args(
        ["serve", "--db", str(tmp_path / "m.db"), "--survey-dir", str(tmp_path / "survey"),
         "--data-dir", str(tmp_path / "data"), "--allow-edit", "--allow-tx",
         "--fleet-key", str(tmp_path / "fleet.key")]
    )  # fmt: skip
    args.simulate, args.token_set = "demo", True
    args.accounts = people = accounts.Accounts(tmp_path / "accounts.json", tmp_path / "tx.json")
    exts = extensions.build(args, m.config, m)
    app = create_app(
        m, autostart=False, health_interval=3600, extensions=exts, token=TOKEN, accounts=people,
        event_interval=0.05,
    )  # fmt: skip
    with TestClient(app, headers={CSRF_HEADER: "1"}) as c:
        yield NS(app=app, client=c, m=m, people=people, exts=exts)


def person(box, name, role, callsign=None):
    """A browser of somebody who is logged in by name."""
    first = box.people.add(name, role)
    who = box.people.choose_password(box.people.log_in(name, first), first, f"{first}-{name}!")
    if callsign:
        assert box.people.set_transmit(name, callsign, io.StringIO()) == 0
    browser = TestClient(box.app, headers={CSRF_HEADER: "1"})
    browser.cookies.set("sdrbox_session", box.people.session(who))
    browser.password = f"{first}-{name}!"
    return browser


def routes(app):
    for r in app.router.routes:
        if isinstance(r, APIRoute):
            for method in r.methods:
                yield method, r.path
        else:
            assert r.path in FIXED, r


# -- the list -----------------------------------------------------------------------


def test_every_address_says_what_it_needs(box):
    """A new address: put it into access.py. Until then only admins get to it."""
    there = set(routes(box.app)) | {("GET", p) for p in FIXED if p != "/static"}
    missing = sorted(there - set(RIGHTS))
    assert not missing, f"not in access.py: {missing}"
    # What only a box with real radios has is not in the demo, but in the code.
    code = [f for f in Path(access.__file__).parent.glob("*.py") if f.name != "access.py"]
    code = "".join(f.read_text(encoding="utf-8") for f in code)
    stale = sorted(k for k in set(RIGHTS) - there if f'app.{k[0].lower()}("{k[1]}")' not in code)
    assert not stale, f"in access.py, but nowhere: {stale}"


def test_what_changes_something_is_not_for_looking(box):
    """Each exception is named here, so that a new one is a decision."""
    looks = {k for k, right in RIGHTS.items() if right == LOOK and k[0] != "GET"}
    assert looks == {
        ("POST", "/api/account/password"),
        ("POST", "/api/bearing/plan"),
        ("POST", "/api/login"),
        ("POST", "/api/logout"),
        ("POST", "/api/tx/disarm"),
        ("POST", "/api/tx/stop"),
    }
    assert all(right == MANAGE for (method, _), right in RIGHTS.items() if method == "PUT")


def filled(path):
    return re.sub(r"\{[^}]+\}", "1", path)


ROLES = {
    "viewer": {LOOK},
    "operator": {LOOK, OPERATE},
    "admin": {LOOK, OPERATE, MANAGE},
}


@pytest.mark.parametrize("role", ROLES)
def test_each_role_against_every_address(box, role):
    """What the address itself does is not asked here: only whether it is reached."""
    browser = person(box, "anna", role)
    reached = []

    async def reach(scope, receive, send):
        from starlette.responses import PlainTextResponse

        reached.append((scope["method"], scope["path"]))
        await PlainTextResponse("reached")(scope, receive, send)

    there = set(routes(box.app))
    for r in box.app.router.routes:
        if isinstance(r, APIRoute):
            r.app = reach
    for (method, path), right in RIGHTS.items():
        if (method, path) not in there:
            continue
        reached.clear()
        r = browser.request(method, filled(path))
        if right in ROLES[role]:
            assert r.status_code == 200 and reached, (method, path, r.text)
        else:
            assert r.status_code == 403 and not reached, (method, path)
            assert r.json()["detail"] == NEEDS[right]


def test_an_address_outside_the_list_is_for_admins(box):
    @box.app.get("/api/forgotten")
    def forgotten():
        return "x"

    @box.app.post("/api/forgotten/{thing}")
    def forgotten_too(thing: str):
        return thing

    for role, code in (("viewer", 403), ("operator", 403), ("admin", 200)):
        browser = person(box, role, role)
        assert browser.get("/api/forgotten").status_code == code
        assert browser.head("/api/forgotten").status_code == code
        assert browser.post("/api/forgotten/1").status_code == code
        assert browser.get("/api/nothing-here").status_code == 404
        assert browser.delete("/api/status").status_code == 405


# -- logging in ------------------------------------------------------------------------------


def test_without_accounts_nothing_changes(box):
    c = box.client
    assert c.get("/api/auth").json() == {"required": True, "ok": False}
    r = c.post("/api/login", json={"name": "anna", "password": "x", "token": TOKEN})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert c.get("/api/auth").json() == {"required": True, "ok": True}
    assert c.get("/api/tx/console").json()["refused_you"] is None
    assert c.post("/api/account/password", json={}).status_code == 409


def test_the_first_login_by_name(box):
    first = box.people.add("anna", "viewer")
    c = box.client
    assert c.get("/api/auth").json() == {
        "required": True, "ok": False, "accounts": True, "token": True
    }  # fmt: skip
    for bad in (
        {"name": "anna", "password": "wrong"},
        {"name": "bert", "password": first},
        {"name": None, "password": None},
        {"name": ["anna"], "password": {}},
    ):
        r = c.post("/api/login", json=bad)
        assert r.status_code == 401 and "set-cookie" not in r.headers, bad
        assert r.json()["detail"] == "wrong name or password"
    r = c.post("/api/login", json={"name": "anna", "password": first})
    assert r.json() == {"ok": True, "fresh": True}
    assert "HttpOnly" in r.headers["set-cookie"] and "SameSite=strict" in r.headers["set-cookie"]
    # Nothing but a password of their own, until there is one.
    assert c.get("/api/auth").json()["ok"] is False and c.get("/api/auth").json()["you"]["fresh"]
    assert c.get("/api/status").status_code == 401
    r = c.post("/api/account/password", json={"old": first, "new": "short"})
    assert r.status_code == 422 and "at least 10" in r.json()["detail"]
    r = c.post("/api/account/password", json={"old": first, "new": "a stone in the sea"})
    assert r.status_code == 200
    assert c.get("/api/auth").json()["you"] == {
        "name": "anna", "role": "viewer", "may": [LOOK], "fresh": False, "callsign": None
    }  # fmt: skip
    assert c.get("/api/status").status_code == 200
    c.post("/api/logout")
    assert c.get("/api/status").status_code == 401


def test_many_wrong_passwords_have_to_wait(box):
    box.people.add("anna", "viewer")
    codes = [
        box.client.post("/api/login", json={"name": "anna", "password": "x"}) for _ in range(9)
    ]
    assert [r.status_code for r in codes] == [401] * 5 + [429] * 4
    assert codes[-1].headers["retry-after"] in ("1", "2")
    # The token is not held up by it.
    assert box.client.post("/api/login", json={"token": TOKEN}).status_code == 200


def test_the_token_opens_everything_but_the_transmitter(box):
    box.people.add("anna", "admin")
    for c, headers in (
        (box.client, {"Authorization": f"Bearer {TOKEN}"}),
        (TestClient(box.app, headers={CSRF_HEADER: "1"}), {}),
    ):
        if not headers:
            assert c.post("/api/login", json={"token": TOKEN}).status_code == 200
        you = c.get("/api/auth", headers=headers).json()["you"]
        assert you["name"] == "" and you["may"] == [LOOK, MANAGE, OPERATE]
        assert c.get("/api/people", headers=headers).status_code == 200
        r = c.post("/api/tx/arm", json={}, headers=headers)
        assert r.status_code == 403 and r.json()["detail"] == NEEDS[TRANSMIT]
        assert c.get("/api/tx/console", headers=headers).json()["refused_you"] == NEEDS[TRANSMIT]
        assert c.post("/api/tx/stop", headers=headers).status_code == 200
    assert (
        box.client.get("/api/status", headers={"Authorization": "Bearer ü".encode()}).status_code
        == 401
    )


def test_a_damaged_accounts_file_leaves_the_token(box):
    anna = person(box, "anna", "admin")
    box.people.path.write_text("{")
    assert anna.get("/api/status").status_code == 401
    r = box.client.post("/api/login", json={"name": "anna", "password": anna.password})
    assert r.status_code == 401
    assert box.client.post("/api/login", json={"token": TOKEN}).status_code == 200
    assert "cannot be read" in box.client.get("/api/people").json()["problem"]
    assert box.client.post("/api/tx/arm", json={}).status_code == 403


def test_the_right_to_transmit_is_not_a_role(box):
    admin, viewer = person(box, "anna", "admin"), person(box, "bert", "viewer", "HB9XYZ")
    assert admin.post("/api/tx/preview", json={}).status_code == 403
    assert viewer.post("/api/tx/preview", json={}).status_code != 403
    assert viewer.get("/api/auth").json()["you"]["callsign"] == "HB9XYZ"
    assert viewer.get("/api/tx/console").json()["refused_you"] is None
    assert viewer.post("/api/stations/aprs/start").status_code == 403
    box.people.set_transmit("bert", None, io.StringIO())
    assert viewer.post("/api/tx/preview", json={}).status_code == 403


# -- the names of people --------------------------------------------------------------------


def test_who_started_a_station_has_a_name(box):
    anna = person(box, "anna", "operator")
    name = next(iter(box.m.config.stations))
    assert anna.post(f"/api/stations/{name}/start").status_code == 200
    device = box.m.config.stations[name].device
    plan = {d["name"]: d for d in anna.get("/api/radioplan").json()["radios"]}
    assert plan[device]["now"]["by"].startswith("anna (")
    anna.post(f"/api/stations/{name}/stop")


# -- the People panel -----------------------------------------------------------------------------


def test_people_are_added_and_changed_by_an_admin(box):
    anna, bert = person(box, "anna", "admin"), person(box, "bert", "operator")
    assert bert.get("/api/people").status_code == 403
    assert bert.post("/api/people", json={"name": "x", "role": "admin"}).status_code == 403
    r = anna.post("/api/people", json={"name": "Clara", "role": "viewer"}).json()
    assert r["name"] == "clara" and box.people.log_in("clara", r["password"]).fresh
    assert anna.post("/api/people", json={"name": "clara", "role": "viewer"}).status_code == 422
    assert anna.post("/api/people", json={"name": "x", "role": "root"}).status_code == 422
    assert anna.post("/api/people/bert/role", json={"role": "viewer"}).status_code == 200
    assert bert.get("/api/auth").json()["you"]["role"] == "viewer"
    assert anna.post("/api/people/bert/role").status_code == 422
    assert anna.post("/api/people/bert/off").status_code == 200
    assert bert.get("/api/status").status_code == 401
    assert anna.post("/api/people/bert/on").status_code == 200
    assert "password" in anna.post("/api/people/bert/password").json()
    assert anna.post("/api/people/bert/hello").status_code == 404
    assert anna.delete("/api/people/bert").status_code == 200
    assert anna.delete("/api/people/bert").status_code == 422
    assert anna.delete("/api/people/clara").status_code == 200
    r = anna.delete("/api/people/anna")
    assert r.status_code == 422 and "on the box itself" in r.json()["detail"]
    said = anna.get("/api/people").json()
    assert {e["by"] for e in said["log"] if e["what"] == "removed"} == {"anna"}
    assert "scrypt" not in json.dumps(said)


def test_an_admin_does_not_become_somebody_who_transmits(box):
    anna, bert = person(box, "anna", "admin"), person(box, "bert", "viewer", "HB9XYZ")
    r = anna.post("/api/people/bert/password")
    assert r.status_code == 422 and "sudo sdrbox user password bert" in r.json()["detail"]
    assert "password" not in r.json() and bert.get("/api/status").status_code == 200


def test_no_accounts_on_a_dashboard_without_a_login(example_config_path, tmp_path):
    m = Manager(cfg.load(example_config_path), SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    people = accounts.Accounts(tmp_path / "a.json", tmp_path / "t.json")
    ext = accounts.make_extension(NS(accounts=people), m.config, m)
    app = create_app(m, autostart=False, health_interval=3600, extensions=[ext], accounts=people)
    with TestClient(app, headers={CSRF_HEADER: "1"}) as c:
        assert c.get("/api/people").json()["login"] is False
        r = c.post("/api/people", json={"name": "anna", "role": "admin"})
        assert r.status_code == 409 and "sudo sdrbox token" in r.json()["detail"]
        people.add("anna", "admin")  # on the box: from now on it needs a login
        assert c.get("/api/status").status_code == 401
        assert c.get("/api/auth").json()["token"] is False


# -- what viewers do not see ----------------------------------------------------------------------

PAGE = {"address": 1234, "function": 3, "message": "TREFFPUNKT-7", "protocol": "POCSAG"}
CALL = {"event": "call", "src": 2283001, "dst": 91, "file": "ANRUF-7.wav"}
PLAIN = {"model": "Acurite", "id": 5, "temperature_C": 21.5, "note": "OFFEN-7"}


def heard(box):
    m = box.m
    m.publish("pagers-153", PAGE)
    m.publish("dmr", CALL)
    m.publish("ism-433", PLAIN)
    store = m.extensions["store"].store
    store.add("pager", PAGE, time.time(), "pagers-153")
    store.add("other", CALL, time.time(), "dmr")
    store.add("ism", PLAIN, time.time(), "ism-433")


LOOKS = (
    "/api/feed", "/api/events?once=1", "/api/events?once=1&delta=1", "/api/messages",
    "/api/messages/export.csv", "/api/messages?kind=pager", "/api/messages?q=TREFFPUNKT",
    "/api/messages/export.csv?kind=pager", "/api/tracks", "/api/fleet", "/api/status",
    "/api/kiosk", "/api/map/traffic", "/api/messages/stats", "/api/report",
)  # fmt: skip


def test_viewers_get_no_pager_texts_and_calls(box):
    viewer, operator = person(box, "anna", "viewer"), person(box, "bert", "operator")
    heard(box)
    for path in LOOKS:
        r = viewer.get(path)
        assert r.status_code == 200, (path, r.text[:200])
        assert "TREFFPUNKT" not in r.text and "ANRUF" not in r.text, path
    assert "OFFEN-7" in viewer.get("/api/feed").text
    assert "OFFEN-7" in viewer.get("/api/messages").text
    for path in ("/api/feed", "/api/events?once=1", "/api/messages", "/api/messages/export.csv"):
        r = operator.get(path)
        assert "TREFFPUNKT" in r.text and "ANRUF" in r.text, path
    panels = {who: c.get("/api/status").json() for who, c in (("v", viewer), ("o", operator))}
    for script in ("pagers.js", "calls.js", "autopilot.js"):
        assert not any(p.endswith(script) for p in panels["v"]["panels"]), script
        assert any(p.endswith(script) for p in panels["o"]["panels"]), script
    assert panels["v"]["editable"] is False


def test_the_whole_log_shows_viewers_no_pagers_and_calls(box):
    """Not even which pager address got a message with a certain word (#617)."""
    viewer, operator = person(box, "anna", "viewer"), person(box, "bert", "operator")
    heard(box)

    def found(who, q, **more):
        r = who.get("/api/tracks/find", params={"q": q, **more})
        assert r.status_code == 200, r.text
        return {(s["kind"], s["ident"]) for s in r.json()["senders"]}

    for q, more in (("TREFFPUNKT", {}), ("1234", {}), ("1234", {"kind": "pager"})):
        assert found(operator, q, **more) == {("pager", "1234")}
        assert found(viewer, q, **more) == set(), (q, more)
    assert found(viewer, "ANRUF") == set()
    assert found(viewer, "OFFEN") == found(viewer, "Acurite") == {("ism", "5")}
    path = "/api/tracks/history?kind=pager&ident=1234"
    assert operator.get(path).json()["count"] > 0
    assert viewer.get(path).status_code == 403
    assert viewer.get("/api/tracks/history?kind=ism&ident=5").json()["count"] > 0


def test_an_open_page_ends_when_its_reader_may_not_read_it_any_more(box, monkeypatch):
    from sdrbox import web

    monkeypatch.setattr(web, "STILL_EVERY", 0.05)
    budget = box.app.state.event_budget
    for i, change in enumerate(
        (
            lambda n: box.people.remove(n),
            lambda n: box.people.set_off(n, True),
            lambda n: box.people.set_role(n, "viewer"),
            lambda n: box.people.new_password(n),
        )
    ):
        browser, got = person(box, f"p{i}", "operator"), []

        def read(browser=browser, got=got):
            got.append(browser.get("/api/events").status_code)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        assert wait_for(lambda: budget.active == 1)
        assert reader.is_alive()
        change(f"p{i}")
        # Something new to send again and again: the stream looks when it has something to send,
        # and not twice within STILL_EVERY. The next sign of life comes in 15 s only.
        for k in range(100):
            box.m.publish("ism-433", {"id": f"{i}-{k}"})
            reader.join(0.05)
            if not reader.is_alive():
                break
        assert not reader.is_alive() and got == [200], i
        assert wait_for(lambda: budget.active == 0)


def test_rights_of_the_code_behind_an_address():
    assert access.sees_private() and access.asking().everything  # a command, a thread
    with access.asks(accounts.Person("anna", "viewer", "1")):
        assert not access.sees_private()
    assert access.rights(accounts.Person("x", "nobody", "1")) == frozenset()


# -- the pages ---------------------------------------------------------------------------------

STATIC = Path(access.__file__).parent / "static"


def test_every_control_that_is_greyed_out_exists():
    """whoami.js names controls of other files: a renamed one would be forgotten silently."""
    who = (STATIC / "whoami.js").read_text(encoding="utf-8")
    table = who.split("const CONTROLS = {")[1].split("};")[0]
    files = [f for f in STATIC.iterdir() if f.suffix in (".js", ".html") and f.name != "whoami.js"]
    source = "\n".join(f.read_text(encoding="utf-8") for f in files)
    slugs = {re.sub(r"[^a-z0-9]+", "-", h.lower()).strip("-") for h in
             re.findall(r"<h2[^>]*>([^<`$]+)", source.replace("&amp;", "&"))}  # fmt: skip
    ids = set(re.findall(r"#([a-z][a-z0-9-]*)", table))
    assert len(ids) > 100
    lost = {
        i for i in ids
        if f'"{i}"' not in source and f'\\"{i}\\"' not in source and i.removeprefix("p-") not in slugs
    }  # fmt: skip
    assert not lost
    marks = set(re.findall(r"\[(data-[a-z-]+)", table))
    assert marks and not {m for m in marks if not re.search(rf"{m}[ =>]", source)}


def test_every_page_with_a_login_knows_who_is_there():
    """Who asks /api/auth without dashboardAuth() shows no name and greys nothing out."""
    for page in (*STATIC.glob("*.html"), *STATIC.glob("*.js")):
        if page.name != "login.js":
            assert 'fetch("/api/auth")' not in page.read_text(encoding="utf-8"), page.name


def test_the_pages_say_the_same_as_the_server():
    who = (STATIC / "whoami.js").read_text(encoding="utf-8")
    for right in (OPERATE, MANAGE):
        assert f'{right}: "{NEEDS[right]}"' in who
