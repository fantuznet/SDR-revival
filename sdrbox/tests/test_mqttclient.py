"""The MQTT client: its packets, a broker that goes away, limits, and the real mosquitto."""

import shutil
import socket
import subprocess
import time

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mqttbroker import Broker, until
from sdrbox.mqttclient import (
    MAX_PAYLOAD,
    MAX_WAITING,
    Client,
    Message,
    MqttError,
    Reader,
    check_topic,
    connect_packet,
    parse_publish,
    publish_packet,
    subscribe_packet,
)

FAST = (0.05,)


def test_the_packets_are_those_of_the_standard():
    # MQTT 3.1.1, 3.1 to 3.8: written out by hand.
    assert connect_packet("a", None, None, None) == bytes.fromhex(
        "100d00044d51545404 02 003c000161"
    )
    assert publish_packet(Message("a/b", b"x")) == bytes.fromhex("3006 0003 612f62 78")
    assert publish_packet(Message("a/b", b"x", True))[0] == 0x31
    assert subscribe_packet(["a/+"]) == bytes.fromhex("8208 0001 0003 612f2b 00")
    # A will and a login: flags user, password, will retained, clean session.
    body = connect_packet("a", "u", "p", Message("t", b"gone", True))
    assert body[9] == 0xE6
    assert body.endswith(bytes.fromhex("0001 61 0001 74 0004 676f6e65 0001 75 0001 70"))


@given(st.lists(st.binary(max_size=400), max_size=6), st.integers(1, 97))
def test_packets_survive_any_cut(payloads, step):
    stream = b"".join(publish_packet(Message("t/x", p)) for p in payloads)
    reader, out = Reader(), []
    for at in range(0, len(stream), step):
        out += reader.feed(stream[at : at + step])
    assert [parse_publish(*p).payload for p in out] == payloads


def test_a_packet_that_is_too_large_is_never_kept():
    reader = Reader(most=100)
    big = publish_packet(Message("t", b"x" * 5000))
    out = []
    for at in range(0, len(big), 700):
        out += reader.feed(big[at : at + 700])
        assert len(reader._buf) <= 700
    out += reader.feed(publish_packet(Message("t", b"after")))
    assert [parse_publish(*p).payload for p in out] == [b"after"]
    assert reader.skipped == 1


@given(st.binary(max_size=300))
def test_nonsense_from_the_network_is_only_an_error(data):
    reader = Reader()
    try:
        for packet in reader.feed(data):
            parse_publish(*packet)
    except MqttError:
        pass


@pytest.mark.parametrize("bad", ["", "a\nb", "a/+", "#", "\ud800", "x" * 600])
def test_topics_that_a_broker_would_hang_up_on(bad):
    with pytest.raises(ValueError):
        check_topic(bad)


def test_it_talks_and_listens():
    seen = []
    with Broker("me", "secret") as b:
        c = Client("127.0.0.1", b.port, user="me", password="secret", subscribe=["in/+"],
                   on_message=seen.append, will=Message("box", b"offline", True),
                   greet=lambda: [Message("box", b"online", True)])  # fmt: skip
        c.start()
        until(lambda: c.connected)
        c.publish("out", "grüezi")
        until(lambda: "out" in b.topics())
        assert b.topics() == ["box", "out"]  # what greets comes first
        assert b.last("out") == "grüezi".encode()
        until(lambda: any(b.clients.values()))
        b.publish(Message("in/a", b"1"))
        b.publish(Message("else", b"2"))
        until(lambda: seen)
        assert [(m.topic, m.payload) for m in seen] == [("in/a", b"1")]
        c.stop([Message("box", b"offline", True)])
        until(lambda: b.last("box") == b"offline")
        assert b.topics().count("box") == 2  # said goodbye: no will on top


def test_the_will_speaks_when_the_box_is_gone():
    with Broker() as b:
        c = Client("127.0.0.1", b.port, will=Message("box", b"offline", True), waits=(9.0,))
        c.start()
        until(lambda: c.connected)
        b.hang_up()
        until(lambda: b.last("box") == b"offline")
        c.stop()


def test_it_comes_back_and_greets_again_without_old_messages():
    with Broker() as b:
        c = Client("127.0.0.1", b.port, waits=FAST, greet=lambda: [Message("hello", b"")])
        c.start()
        until(lambda: c.connected)
        b.hang_up()
        until(lambda: not c.connected)
        c.publish("reading", "old")
        assert c.dropped == 1
        until(lambda: b.connects == 2 and c.connected)
        c.publish("reading", "new")
        until(lambda: b.last("reading"))
        assert b.last("reading") == b"new"
        assert b.topics().count("hello") == 2
        c.stop()


@pytest.mark.parametrize(
    ("answer", "words"), [(5, "does not allow this user"), (4, "wrong user"), (77, "code 77")]
)
def test_a_refusal_is_told_in_words(answer, words):
    with Broker(answer=answer) as b:
        c = Client("127.0.0.1", b.port, waits=(9.0,))
        c.start()
        assert words in until(lambda: c.error)
        assert not c.connected
        c.stop()


def test_no_broker_there():
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    c = Client("127.0.0.1", port, waits=(9.0,))
    c.start()
    assert f"127.0.0.1:{port}: " in until(lambda: c.error)
    began = time.monotonic()
    c.stop()  # does not wait for the next try
    assert time.monotonic() - began < 2


def test_what_waits_has_an_end():
    c = Client("127.0.0.1", 1)
    c.connected = True  # nobody reads the queue: a broker that hangs
    for i in range(MAX_WAITING + 50):
        c.publish("t", str(i))
    assert len(c._queue) == MAX_WAITING and c.dropped == 50
    assert c._queue[-1].payload == str(MAX_WAITING + 49).encode()  # the newest are kept
    for _ in range(40):
        c.publish("t", b"x" * MAX_PAYLOAD)
    assert c._size <= 4 * 1024 * 1024
    with pytest.raises(ValueError):
        c.publish("t", b"x" * (MAX_PAYLOAD + 1))
    c.connected = False
    c.stop()


def test_a_broker_that_says_nothing_is_left(monkeypatch):
    from sdrbox import mqttclient

    monkeypatch.setattr(mqttclient, "QUIET", 0.1)
    monkeypatch.setattr(mqttclient, "DEAD", 0.6)
    with Broker() as b:
        c = Client("127.0.0.1", b.port, waits=(9.0,))
        c.start()
        until(lambda: b.pings >= 2)
        assert c.connected
        time.sleep(0.8)
        assert c.connected and b.pings < 20  # asked now and then, not all the time
        c.stop()
    with socket.create_server(("127.0.0.1", 0)) as s:
        c = Client("127.0.0.1", s.getsockname()[1], waits=(9.0,))
        c.start()
        conn, _ = s.accept()
        conn.recv(1000)
        conn.sendall(b"\x20\x02\x00\x00")  # yes, and never a word again
        until(lambda: c.connected)
        assert "does not answer any more" in until(lambda: c.error)
        c.stop()
        conn.close()


def test_a_listener_that_fails_does_not_cost_the_connection():
    def boom(_m):
        raise RuntimeError("no")

    with Broker() as b:
        c = Client("127.0.0.1", b.port, subscribe=["x"], on_message=boom)
        c.start()
        until(lambda: any(b.clients.values()))
        b.publish(Message("x", b""))
        until(lambda: c.faults == 1)
        assert c.connected
        c.stop()


def test_a_fault_in_the_greeting_is_no_end():
    broken = [True]

    def greet():
        if broken:
            broken.clear()
            raise KeyError("no")
        return []

    with Broker() as b:
        c = Client("127.0.0.1", b.port, waits=FAST, greet=greet)
        c.start()
        until(lambda: b.connects == 2 and c.connected)
        assert c.faults == 1
        c.stop()


# -- the real one --------------------------------------------------------------------


@pytest.fixture
def mosquitto(tmp_path):
    program = shutil.which("mosquitto") or shutil.which("mosquitto", path="/usr/sbin")
    if program is None:
        pytest.skip("mosquitto is not installed")
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    conf = tmp_path / "m.conf"
    conf.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\n")
    p = subprocess.Popen(
        [program, "-c", str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )

    def up():
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
        except OSError:
            return False
        return True

    until(up)
    yield port
    p.terminate()
    p.wait(5)


def test_with_mosquitto(mosquitto):
    seen = []
    a = Client("127.0.0.1", mosquitto, client_id="a", will=Message("s/box", b"offline", True))
    b = Client("127.0.0.1", mosquitto, client_id="b", subscribe=["s/+"], on_message=seen.append)
    a.start()
    until(lambda: a.connected)
    a.publish("s/box", "online", retain=True)
    a.publish("s/long", "x" * 100_000)
    until(lambda: a.sent == 2)
    time.sleep(0.2)
    b.start()
    assert until(lambda: seen)[0] == Message("s/box", b"online", True)
    for i in range(500):
        a.publish("s/n", str(i))
    until(lambda: len(seen) == 501)
    assert [m.payload for m in seen[1:]] == [str(i).encode() for i in range(500)]
    b.stop()
    a.stop()
