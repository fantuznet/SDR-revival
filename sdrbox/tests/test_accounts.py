"""Accounts (accounts.py): passwords, logins, the two files and `sdrbox user`."""

import io
import json
import os
import stat
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from sdrbox.accounts import (
    CHECKS_AT_ONCE,
    FREE_FAILURES,
    LONGEST_WAIT,
    MAX_ADDRESSES,
    MAX_PEOPLE,
    AccountError,
    Accounts,
    Person,
    TooManyTries,
    Tries,
)

from sdrbox import accounts as mod
from sdrbox import cli


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """The real cost of a check is in one test: the others would wait for it for nothing."""
    monkeypatch.setattr(mod, "SCRYPT_LOG_N", 4)


@pytest.fixture
def box(tmp_path):
    return Accounts(tmp_path / "state" / "accounts.json", tmp_path / "etc" / "transmitters.json")


def own(box, name, role="viewer"):
    """An account with a password of its own, and that password."""
    first = box.add(name, role, "test")
    chosen = f"{name[::-1]}-{first}"
    person = box.choose_password(box.log_in(name, first), first, chosen)
    return person, chosen


# -- passwords ---------------------------------------------------------------------


def test_a_hash_says_how_it_was_made_and_fits_one_password(monkeypatch):
    monkeypatch.undo()
    kept = mod.hashed("grüner Tee im Regen")
    assert kept.startswith("scrypt$15$8$3$") and "Tee" not in kept
    assert mod.fits("grüner Tee im Regen", kept)
    assert mod.fits("gru\u0308ner Tee im Regen", kept)  # typed on another keyboard
    assert not mod.fits("gruener Tee im Regen", kept)
    assert mod.hashed("grüner Tee im Regen") != kept  # a salt of its own


@pytest.mark.parametrize(
    "kept",
    ["", "scrypt", "scrypt$4$8$3$x$y", "md5$4$8$3$YQ==$YQ==", "scrypt$30$8$3$YQ==$YQ==",
     "scrypt$15$8$999$YQ==$YQ==", "scrypt$-1$8$3$YQ==$YQ==", "scrypt$a$8$3$YQ==$YQ=="],
)  # fmt: skip
def test_a_damaged_or_costly_hash_fits_nothing(kept):
    assert mod.fits("x", kept) is False


@pytest.mark.parametrize(
    ("password", "why"),
    [
        (None, "at least"),
        ("short", "at least"),
        ("x" * 300, "more than"),
        ("aaaaaaaaaaaa", "easy"),
        ("anna123456", "easy"),
        ("a stone in the sea", ""),
    ],
)
def test_what_is_no_password(password, why):
    said = mod.refusal(password, "anna")
    assert why in said and bool(said) == bool(why)


# -- accounts ------------------------------------------------------------------------


def test_a_new_person_logs_in_and_chooses_a_password(box):
    assert not box.active and box.rows() == []
    first = box.add("Anna", "operator", "max on the box")
    assert box.active and "Anna" not in json.dumps(box.view())
    person = box.log_in(" ANNA ", first)
    assert (person.name, person.role, person.fresh) == ("anna", "operator", True)
    before = box.session(person)
    person = box.choose_password(person, first, "a stone in the sea")
    assert not person.fresh
    assert box.whose(before) is None and box.whose(box.session(person)) == person
    assert box.log_in("anna", first) is None
    assert box.log_in("anna", "a stone in the sea") == person
    said = json.dumps(box.view())
    assert "scrypt" not in said and "stamp" not in said and box.rows()[0]["id"] not in said
    assert [e["what"] for e in box.view()["log"]] == ["chose a password", "added as operator"]


def test_what_choosing_a_password_refuses(box):
    person, chosen = own(box, "anna")
    for old, new, why in (
        ("wrong", "a stone in the sea", "not right"),
        (chosen, "short", "at least"),
        (chosen, chosen, "have now"),
    ):
        with pytest.raises(AccountError, match=why):
            box.choose_password(person, old, new)
    assert box.log_in("anna", chosen) == person


@pytest.mark.parametrize("name", ["", None, "Ännchen", "a b", "../x", "-a", "x" * 33])
def test_what_is_no_name(box, name):
    with pytest.raises(AccountError):
        box.add(name, "viewer")
    assert not box.active


def test_no_second_account_with_a_name_and_no_other_role(box):
    box.add("anna", "viewer")
    with pytest.raises(AccountError, match="already"):
        box.add("ANNA", "admin")
    with pytest.raises(AccountError, match="one of"):
        box.set_role("anna", "root")
    with pytest.raises(AccountError, match="no account"):
        box.set_role("bert", "admin")


def test_there_is_a_limit_of_people(box, monkeypatch):
    monkeypatch.setattr(mod, "MAX_PEOPLE", 2)
    box.add("a", "viewer")
    box.add("b", "viewer")
    with pytest.raises(AccountError, match="the most"):
        box.add("c", "viewer")
    assert MAX_PEOPLE >= 100


def test_a_change_counts_for_a_login_that_is_open(box):
    person, chosen = own(box, "anna")
    cookie = box.session(person)
    box.set_role("anna", "admin")
    assert box.whose(cookie).role == "admin"
    box.set_off("anna", True)
    assert box.whose(cookie) is None and box.log_in("anna", chosen) is None
    box.set_off("anna", False)
    assert box.whose(cookie) is None  # that one stays closed
    person = box.log_in("anna", chosen)
    cookie = box.session(person)
    box.new_password("anna")
    assert box.whose(cookie) is None and box.log_in("anna", chosen) is None
    box.remove("anna")
    assert not box.active and box.person(person.id) is None
    with pytest.raises(AccountError):
        box.session(person)


def test_the_last_account_goes_on_the_box_only(box):
    box.add("anna", "admin")
    box.add("bert", "viewer")
    box.remove("anna", last=False)
    with pytest.raises(AccountError, match="sudo sdrbox user remove bert"):
        box.remove("bert", last=False)
    box.remove("bert")
    assert not box.active


def test_cookies_that_nobody_signed(box):
    person, _ = own(box, "anna")
    cookie = box.session(person, now=1000)
    assert box.whose(cookie, now=1000) == person
    assert box.whose(cookie, now=1000 + mod.SESSION_MAX_AGE + 1) is None
    assert box.whose(cookie, now=1000 - mod.SESSION_CLOCK_SKEW - 1) is None
    kind, ident, version, issued, signature = cookie.split(".")
    for bad in (
        "", "p", "p....", "x" * 400, "ü" * 5, cookie[:-1], cookie + "0",
        ".".join([kind, ident, "3", issued, signature]),
        ".".join([kind, ident, version, "99999", signature]),
        ".".join([kind, "f" * 16, version, issued, signature]),
    ):  # fmt: skip
        assert box.whose(bad, now=1000) is None, bad


def test_two_programs_change_the_file(box):
    """The dashboard and `sdrbox user`: each sees at once what the other one wrote."""
    other = Accounts(box.path, box.transmitters)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: (box, other)[i % 2].add(f"p{i}", "viewer"), range(16)))
    assert {r["name"] for r in box.rows()} == {f"p{i}" for i in range(16)}
    assert box.rows() == other.rows()
    assert not [p for p in box.path.parent.iterdir() if p.name.startswith(".")]


@pytest.mark.skipif(os.name == "nt", reason="Windows has the real one")
def test_two_programs_change_the_file_on_windows(box, monkeypatch):
    import fcntl

    def locking(fd, mode, _bytes):
        fcntl.flock(fd, fcntl.LOCK_UN if mode == "off" else fcntl.LOCK_EX | fcntl.LOCK_NB)

    windows = SimpleNamespace(LK_NBLCK="on", LK_UNLCK="off", locking=locking)
    monkeypatch.setitem(sys.modules, "msvcrt", windows)
    monkeypatch.setitem(sys.modules, "fcntl", None)
    test_two_programs_change_the_file(box)

    monkeypatch.setattr(mod, "LOCK_WAIT_S", 0.1)
    with open(box.path.with_suffix(".lock"), "rb") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(AccountError, match="cannot write"):
            box.add("late", "viewer")
    box.add("late", "viewer")


@pytest.mark.skipif(os.name == "nt", reason="file modes")
def test_nobody_else_reads_the_file(box):
    box.add("anna", "viewer")
    assert stat.S_IMODE(box.path.stat().st_mode) == 0o600


def edited(box, change):
    data = json.loads(box.path.read_text())
    change(data)
    return json.dumps(data)


@pytest.mark.parametrize(
    "damage",
    [
        lambda box: "",
        lambda box: "{",
        lambda box: "[" * 100_000,
        lambda box: box.path.read_text()[:-40],
        lambda box: edited(box, lambda d: d.pop("key")),
        lambda box: edited(box, lambda d: d.update(version=2)),
        lambda box: edited(box, lambda d: d["accounts"][0].update(role="root")),
        lambda box: edited(box, lambda d: d["accounts"][0].pop("off")),
        lambda box: edited(box, lambda d: d["accounts"].append(d["accounts"][0])),
    ],
)
def test_a_damaged_file_lets_nobody_in_and_stays_as_it_is(box, damage):
    person, chosen = own(box, "anna", "admin")
    cookie = box.session(person)
    text = damage(box)
    box.path.write_text(text)
    assert box.active and "cannot be read" in box.problem
    assert box.whose(cookie) is None and box.log_in("anna", chosen) is None
    with pytest.raises(AccountError, match="stays as it is"):
        box.add("bert", "admin")
    assert box.path.read_text() == text
    assert box.view()["problem"] and box.view()["people"] == []


@pytest.mark.skipif(os.name == "nt", reason="links")
def test_a_link_in_place_of_the_file_is_not_followed(box, tmp_path):
    box.add("anna", "admin")
    box.path.rename(tmp_path / "elsewhere")
    box.path.symlink_to(tmp_path / "elsewhere")
    assert box.active and box.problem and box.rows() == []


# -- slowing down guesses --------------------------------------------------------------


def test_wrong_passwords_cost_more_and_more_time():
    now = [0.0]
    tries = Tries(lambda: now[0])
    waits = []
    for _ in range(FREE_FAILURES - 1):
        tries.begin("a")
    for _ in range(12):
        tries.begin("a")
        with pytest.raises(TooManyTries) as said:
            tries.begin("a")
        waits.append(said.value.wait)
        now[0] += said.value.wait
    assert waits[:4] == [1, 2, 4, 8] and waits[-1] == LONGEST_WAIT
    tries.begin("b")  # another address does not wait
    tries.begin("a")
    tries.right("a")
    tries.begin("a")
    tries.begin("a")
    for i in range(MAX_ADDRESSES + 10):
        tries.begin(f"n{i}")
    assert len(tries._seen) == MAX_ADDRESSES


def test_many_guesses_at_once_get_no_further(box):
    box.add("anna", "admin")

    def guess(i):
        try:
            return box.log_in("anna", f"guess {i}", "1.2.3.4")
        except TooManyTries:
            return "waits"

    with ThreadPoolExecutor(20) as pool:
        said = list(pool.map(guess, range(40)))
    assert said.count(None) == FREE_FAILURES and said.count("waits") == 40 - FREE_FAILURES


def test_few_passwords_are_checked_at_the_same_time(box, monkeypatch):
    first = box.add("anna", "admin")
    lock, seen = threading.Lock(), {"now": 0, "most": 0}
    real = mod.fits

    def fits(*a):
        with lock:
            seen["now"] += 1
            seen["most"] = max(seen["most"], seen["now"])
        try:
            threading.Event().wait(0.02)
            return real(*a)
        finally:
            with lock:
                seen["now"] -= 1

    monkeypatch.setattr(mod, "fits", fits)
    with ThreadPoolExecutor(12) as pool:
        got = list(pool.map(lambda i: box.log_in("anna", first, f"10.0.0.{i}"), range(12)))
    assert all(got) and seen["most"] == CHECKS_AT_ONCE


def test_a_name_that_does_not_exist_is_checked_too(box, monkeypatch):
    box.add("anna", "admin")
    asked = []
    monkeypatch.setattr(mod, "fits", lambda p, kept: asked.append(kept) or True)
    assert box.log_in("bert", "x") is None and len(asked) == 1
    assert box.log_in({"a": 1}, ["x"]) is None and len(asked) == 2


# -- who may transmit ---------------------------------------------------------------------


def test_the_right_to_transmit_belongs_to_one_account(box):
    anna, _ = own(box, "anna")
    assert box.callsign(anna.id) is None
    assert box.set_transmit("anna", " hb9xyz ", io.StringIO(), "root") == 0
    assert box.callsign(anna.id) == "HB9XYZ" and box.view()["people"][0]["transmits"] == "HB9XYZ"
    box.set_off("anna", True)
    assert box.callsign(anna.id) is None
    box.set_off("anna", False)
    assert box.callsign(anna.id) == "HB9XYZ"
    box.remove("anna")
    assert box.callsign(anna.id) is None
    again, _ = own(box, "anna")  # another person with the same name
    assert box.callsign(again.id) is None and box.callsign("") is None
    assert box.set_transmit("anna", "DL1ABC", io.StringIO()) == 0
    assert list(json.loads(box.transmitters.read_text())) == [again.id]
    with pytest.raises(AccountError, match="data on CB"):
        box.set_transmit("anna", "HEZ999", io.StringIO())
    assert box.set_transmit("anna", None, io.StringIO()) == 0
    assert box.callsign(again.id) is None


def test_the_dashboard_makes_no_password_for_who_may_transmit(box):
    """Else an admin could log in as them, and transmit in their name."""
    anna, chosen = own(box, "anna")
    box.set_transmit("anna", "HB9XYZ", io.StringIO())
    with pytest.raises(AccountError, match="sudo sdrbox user password anna"):
        box.new_password("anna", "bert", transmitter=False)
    assert box.log_in("anna", chosen) == anna
    assert box.new_password("anna", "root")
    box.set_transmit("anna", None, io.StringIO())
    assert box.new_password("anna", "bert", transmitter=False)


@pytest.mark.parametrize("text", ["", "[]", "{", '{"ID": 5}', '{"ID": "x"}', "[" * 100_000])
def test_a_damaged_list_of_transmitters_lets_nobody_transmit(box, text):
    anna, _ = own(box, "anna")
    box.set_transmit("anna", "HB9XYZ", io.StringIO())
    assert box.callsign(anna.id)
    box.transmitters.write_text(text.replace("ID", anna.id))
    assert box.callsign(anna.id) is None


def test_a_callsign_has_to_look_like_one(box):
    box.add("anna", "viewer")
    for bad in ("", "HELLO", "12345"):
        with pytest.raises(AccountError, match="call sign"):
            box.set_transmit("anna", bad, io.StringIO())
    with pytest.raises(AccountError, match="no account"):
        box.set_transmit("bert", "HB9XYZ", io.StringIO())
    assert not box.transmitters.exists()


# -- the command -----------------------------------------------------------------------------


@pytest.fixture
def user(box):
    def run(*argv):
        files = ["--accounts-file", str(box.path), "--transmitters-file", str(box.transmitters)]
        out = io.StringIO()
        args = cli.build_parser().parse_args(["user", *files, *argv])
        return args.func(args, out), out.getvalue()

    return run


def test_the_command(user, box):
    assert user("list")[1].startswith("No accounts: the dashboard's token opens everything")
    code, said = user("add", "Anna", "--role", "admin")
    assert code == 0 and "People now log in by name" in said
    first = said.split("anna: ")[1].split("\n")[0]
    assert box.log_in("anna", first).role == "admin"
    assert "People now" not in user("add", "bert")[1]
    assert user("role", "bert", "operator")[0] == 0
    code, said = user("transmit", "bert", "--callsign", "HB9XYZ")
    assert code == 0 and "HB9XYZ in the log" in said and "have not chosen a password" in said
    assert user("off", "anna")[0] == 0
    code, said = user("list")
    assert code == 0
    assert "anna  admin     switched off" in said
    assert "bert  operator  transmits as HB9XYZ, has not chosen a password yet" in said
    assert user("on", "anna")[0] == 0
    assert user("transmit", "bert", "--revoke")[0] == 0
    assert user("password", "bert")[0] == 0
    assert user("remove", "bert")[0] == 0
    assert "the token opens everything again" in user("remove", "anna")[1]
    assert "on the box" in box.view()["log"][0]["by"]


def test_what_the_command_refuses(user, box):
    assert user("off", "anna") == (1, "error: there is no account 'anna'\n")
    user("add", "anna")
    assert user("transmit", "anna")[0] == 2
    assert user("transmit", "anna", "--callsign", "HB9XYZ", "--revoke")[0] == 2
    assert user("transmit", "anna", "--callsign", "nobody")[0] == 1
    box.path.write_text("{")
    assert user("list")[0] == 1 and user("add", "bert")[0] == 1


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="needs root")
def test_a_command_as_root_leaves_the_file_to_the_dashboard(user, box):
    box.path.parent.mkdir()
    os.chown(box.path.parent, 65534, 65534)
    assert user("add", "anna")[0] == 0
    for p in box.path.parent.iterdir():
        assert p.stat().st_uid == 65534, p


def test_the_demo_has_no_accounts_unless_it_is_told_a_file(tmp_path):
    from types import SimpleNamespace as NS

    assert mod.of_args(NS(simulate="demo", accounts_file=None)) is None
    given = mod.of_args(NS(simulate="demo", accounts_file=str(tmp_path / "a.json")))
    assert given.path == tmp_path / "a.json" and not given.active
    assert Person().role == "admin" and not Person().account
