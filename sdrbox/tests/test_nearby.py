"""Boxes that find each other on one network (nearby.py). That real programs understand
it was tried with python-zeroconf 0.148, both ways."""

import io
import socket
import struct
import time
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sdrbox.cli import main
from sdrbox.remotes import Remote

from sdrbox import fleet, nearby, online

PIN = "ab" * 32


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(online, "FOLDER", tmp_path / "online")


@pytest.fixture
def box():
    """A box that answers on a free port of this computer, and where."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        at = s.getsockname()
    a = nearby.Announcer("attic box", 8080, lambda: PIN, lambda: True, at)
    a.start()
    yield at
    a.stop()


def test_a_box_is_found(box):
    (found,) = nearby.look(3.0, to=box, enough=PIN)
    assert found == ("attic box", "127.0.0.1", 8080, nearby.__version__, PIN)


def test_an_answer_from_outside_the_network_does_not_count(box, monkeypatch):
    monkeypatch.setattr(nearby, "_near", lambda address: address != "127.0.0.1")
    assert nearby.look(0.6, to=box) == []


def test_the_switch_is_off_until_somebody_turns_it_on():
    out = io.StringIO()
    assert not nearby.announced()
    assert main(["fleet", "announce", "on"], out) == 0 and nearby.announced()
    assert "fingerprint" in out.getvalue()
    assert main(["fleet", "announce", "off"], out) == 0 and not nearby.announced()


def test_a_silent_box_opens_no_port(monkeypatch):
    a = nearby.Announcer("x", 8080, lambda: PIN)
    monkeypatch.setattr(a, "_open", lambda: pytest.fail("opened"))
    a.start()
    time.sleep(0.1)
    a.stop()
    assert a.error is None


@pytest.mark.parametrize("who", ["192.168.1.7", "10.8.0.3", "169.254.1.1"])
def test_only_neighbours_get_an_answer(who):
    assert nearby._near(who) and not nearby._near("8.8.8.8") and not nearby._near("x")


def test_an_answer_goes_through():
    data = nearby.answer("Küche.dach", 9443, PIN, "192.168.1.9")
    (found,) = nearby.read_answer(data, "192.168.1.9")
    assert found.name == "Küche.dach" and found.port == 9443 and found.pin == PIN
    # To an ordinary port: the question comes back with its number.
    number, repeat = nearby.asked(nearby.question(77))
    data = nearby.answer("a", 1, "", "10.0.0.1", number, repeat)
    assert struct.unpack_from("!3H", data) == (77, 0x8400, 1)
    assert nearby.read_answer(data, "10.0.0.1")[0].pin == ""
    assert nearby.asked(data) is None  # an answer is no question
    assert nearby.read_answer(nearby.question(), "10.0.0.1") == []


def test_what_a_stranger_says_is_only_data():
    data = nearby.answer("<img src=x>\x07", 80, "zz" * 32, "10.0.0.1")
    (found,) = nearby.read_answer(data, "10.0.0.66")
    assert found.host == "10.0.0.66"  # the sender, whatever address it names
    assert found.pin == "" and "\x07" not in found.name


@given(st.binary(max_size=300))
def test_any_packet_is_read_without_harm(data):
    nearby.asked(data)
    nearby.read_answer(data, "10.0.0.1")
    head = struct.pack("!6H", 0, 0x8400, 0, 4, 0, 0)
    nearby.read_answer(head + data, "10.0.0.1")
    nearby.asked(struct.pack("!6H", 0, 0, 1, 0, 0, 0) + data)


def test_a_name_that_points_at_itself_ends():
    assert nearby.asked(struct.pack("!6H", 0, 0, 1, 0, 0, 0) + b"\xc0\x0c") is None


def test_a_paired_box_is_found_at_its_new_address(monkeypatch):
    asked = []

    class Ask:
        def __init__(self, remote):
            self.remote = remote

        def __call__(self, method, path, timeout):
            asked.append(self.remote.host)
            return (200, b"{}") if self.remote.host == "10.0.0.9" else (0, b"no route")

    monkeypatch.setattr(fleet, "Asker", Ask)
    now = [1000.0]
    r = Remote("attic", "10.0.0.5", key_file="/k", dashboard_pin=PIN)
    f = fleet.Fleet([r], SimpleNamespace(), make_asker=Ask, clock=lambda: now[0])
    (w,) = f._watchers.values()
    here = [nearby.Found("other", "10.0.0.8", 8080, "", "cd" * 32),
            nearby.Found("liar", "10.0.0.7", 8080, "", PIN),
            nearby.Found("attic", "10.0.0.9", 8080, "", PIN)]  # fmt: skip
    looks = []
    monkeypatch.setattr(nearby, "look", lambda *a, **k: looks.append(1) or here)
    w.look()
    f.search()
    assert not looks  # it may only be restarting
    now[0] += 120
    f.search()
    assert looks and asked == ["10.0.0.5", "10.0.0.7", "10.0.0.9"]  # never the other box
    assert w.view().moved == "10.0.0.9" and w.view().remote.host == "10.0.0.5"
    w.look()
    assert asked[-1] == "10.0.0.9"
    (one, two, three) = f.around()
    assert one["paired"] is None and two["paired"] == three["paired"] == "attic"


@pytest.mark.parametrize(
    ("host", "simulate", "there"),
    [("0.0.0.0", None, True), ("127.0.0.1", None, False), ("0.0.0.0", "demo", False)],
)
def test_who_can_be_announced(host, simulate, there):
    args = SimpleNamespace(host=host, port=8080, simulate=simulate, ssl_certfile=None)
    assert (fleet._announcer(args) is not None) is there
