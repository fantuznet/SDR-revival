"""A small MQTT 3.1.1 client: publish and subscribe with QoS 0, nothing else.

Home Assistant, Node-RED and OpenWebRX+ all talk to a broker such as Mosquitto. What the
box needs of the protocol fits in one file, so no package has to be added on Debian,
Ubuntu, the Raspberry Pi and Windows.

One thread owns the socket. Others hand their messages to a queue that has an end: when the
broker is too slow the oldest are dropped, and the box goes on. While there is no connection
nothing waits, because an old reading must not arrive later as if it were new. `greet` then
says how things stand.

    c = Client("192.168.1.10", on_message=print, subscribe=["openwebrx/+"])
    c.start(); c.publish("sdrbox/hello", "world"); c.stop()
"""

from __future__ import annotations

import contextlib
import selectors
import socket
import ssl
import struct
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

KEEPALIVE = 60  # seconds, as told to the broker
QUIET = 30.0  # ask the broker for a sign of life after this long without a word
DEAD = 75.0  # no word at all for this long: connect again
CONNECT_TIMEOUT = 10.0
WAITS = (2.0, 5.0, 15.0, 30.0, 60.0)  # between tries; the last one repeats
STEADY = 60.0  # a connection this old starts the waits from the beginning
MAX_WAITING = 2000  # messages, and
MAX_WAITING_BYTES = 4 * 1024 * 1024  # their size
MAX_PAYLOAD = 256 * 1024  # what we send, and what we read of one message
MAX_TOPIC = 512  # bytes
MAX_LENGTH = 268_435_455  # the largest number that MQTT's length field can hold

REFUSED = {
    1: "the broker does not speak MQTT 3.1.1",
    2: "the broker refuses the client's name",
    3: "the broker is not ready",
    4: "wrong user name or password",
    5: "the broker does not allow this user",
}


class MqttError(OSError):
    pass


class Message(NamedTuple):
    topic: str
    payload: bytes
    retain: bool = False


# -- packets -------------------------------------------------------------------------


def _length(n: int) -> bytes:
    if not 0 <= n <= MAX_LENGTH:
        raise ValueError("too long for MQTT")
    out = bytearray()
    while True:
        n, low = divmod(n, 128)
        out.append(low | (128 if n else 0))
        if not n:
            return bytes(out)


def _text(s: str | bytes) -> bytes:
    raw = s.encode() if isinstance(s, str) else s
    if len(raw) > 65535:
        raise ValueError("too long for MQTT")
    return struct.pack("!H", len(raw)) + raw


def _packet(head: int, body: bytes) -> bytes:
    return bytes((head,)) + _length(len(body)) + body


def check_topic(topic: str, wildcards: bool = False) -> str:
    """The topic, or ValueError: MQTT refuses some characters, and a broker then hangs up."""
    if not topic or len(topic.encode("utf-8", "replace")) > MAX_TOPIC:
        raise ValueError("a topic has 1 to 512 bytes")
    if any(ord(c) < 32 or 0xD800 <= ord(c) < 0xE000 or ord(c) == 127 for c in topic):
        raise ValueError(f"a topic cannot hold control characters: {topic!r}")
    if not wildcards and ("+" in topic or "#" in topic):
        raise ValueError(f"+ and # are not allowed in the topic {topic!r}")
    return topic


def connect_packet(
    client_id: str, user: str | None, password: str | None, will: Message | None
) -> bytes:
    flags, tail = 0x02, _text(client_id)  # a clean session
    if will is not None:
        flags |= 0x04 | (0x20 if will.retain else 0)
        tail += _text(will.topic) + _text(will.payload)
    if user is not None:
        flags |= 0x80
        tail += _text(user)
        if password is not None:
            flags |= 0x40
            tail += _text(password)
    return _packet(0x10, _text("MQTT") + bytes((4, flags)) + struct.pack("!H", KEEPALIVE) + tail)


def publish_packet(m: Message) -> bytes:
    return _packet(0x31 if m.retain else 0x30, _text(m.topic) + m.payload)


def subscribe_packet(topics: Iterable[str]) -> bytes:
    return _packet(0x82, struct.pack("!H", 1) + b"".join(_text(t) + b"\0" for t in topics))


class Reader:
    """Cuts what comes in into packets. One that is too large is thrown away as it
    comes, never kept."""

    def __init__(self, most: int = MAX_PAYLOAD + MAX_TOPIC + 4):
        self.most = most
        self.skipped = 0  # packets that were too large
        self._buf = bytearray()
        self._skip = 0

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        if self._skip:
            gone = min(self._skip, len(data))
            self._skip -= gone
            data = data[gone:]
        self._buf += data
        out = []
        while (packet := self._next()) is not None:
            out.append(packet)
        return out

    def _next(self) -> tuple[int, bytes] | None:
        buf = self._buf
        size, at = 0, 1
        while True:
            if at >= len(buf):
                return None
            size |= (buf[at] & 127) << (7 * (at - 1))
            at += 1
            if not buf[at - 1] & 128:
                break
            if at > 4:
                raise MqttError("this is not MQTT")
        if size > self.most:
            self.skipped += 1
            self._skip = max(0, at + size - len(buf))
            del buf[: at + size]
            return self._next()
        if len(buf) < at + size:
            return None
        head, body = buf[0], bytes(buf[at : at + size])
        del buf[: at + size]
        return head, body


def parse_publish(head: int, body: bytes) -> Message | None:
    if len(body) < 2:
        return None
    end = 2 + int.from_bytes(body[:2], "big")
    if end > len(body):
        return None
    start = end + 2 if head & 0x06 else end  # QoS 1 or 2 carry a number; we asked for 0
    try:
        topic = body[2:end].decode()
    except UnicodeDecodeError:
        return None
    return Message(topic, body[start:], bool(head & 1))


# -- the client ----------------------------------------------------------------------


class Client:
    """Stays connected to a broker, or keeps trying.

    `greet` is called after every connection and returns messages to send first (what the
    broker may have lost). `on_message` gets what the subscriptions bring. Both run in the
    client's own thread and must be quick."""

    def __init__(
        self,
        host: str,
        port: int = 1883,
        *,
        client_id: str = "sdrbox",
        user: str | None = None,
        password: str | None = None,
        tls: ssl.SSLContext | None = None,
        will: Message | None = None,
        subscribe: Iterable[str] = (),
        on_message: Callable[[Message], Any] | None = None,
        greet: Callable[[], Iterable[Message]] | None = None,
        waits: tuple[float, ...] = WAITS,
        tick: Callable[[], float] = time.monotonic,
    ):
        self.host, self.port = host, port
        self.client_id, self.user, self.password = client_id, user, password
        self.tls, self.will = tls, will
        self.topics = [check_topic(t, wildcards=True) for t in subscribe]
        self.on_message, self.greet = on_message, greet
        self.waits, self.tick = waits, tick
        self.connected = False
        self.error: str | None = None  # why it is not connected
        self.since = time.time()  # of the state `connected`
        self.sent = self.received = self.dropped = self.faults = 0
        self._queue: deque[Message] = deque()
        self._size = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._pause = threading.Event()  # cuts the wait between two tries short
        self._thread: threading.Thread | None = None
        self._bell_out, self._bell_in = socket.socketpair()
        for s in (self._bell_out, self._bell_in):
            s.setblocking(False)

    # -- for other threads -------------------------------------------------------
    def publish(self, topic: str, payload: str | bytes = b"", retain: bool = False) -> None:
        raw = payload.encode() if isinstance(payload, str) else payload
        if len(raw) > MAX_PAYLOAD:
            raise ValueError(f"{topic}: {len(raw)} bytes are too many for one message")
        m = Message(check_topic(topic), raw, retain)
        if self.connected:
            self._put([m])
        else:
            self.dropped += 1

    def _put(self, messages: Iterable[Message]) -> None:
        with self._lock:
            for m in messages:
                self._queue.append(m)
                self._size += len(m.topic) + len(m.payload)
            while len(self._queue) > MAX_WAITING or self._size > MAX_WAITING_BYTES:
                old = self._queue.popleft()
                self._size -= len(old.topic) + len(old.payload)
                self.dropped += 1
        self._ring()

    def _ring(self) -> None:
        with contextlib.suppress(OSError):  # full: it has been rung often enough
            self._bell_in.send(b"!")

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="mqtt", daemon=True)
        self._thread.start()

    def stop(self, last: Iterable[Message] = (), timeout: float = 3.0) -> None:
        """Send what still waits, and `last`, then say goodbye."""
        if self.connected:
            self._put(last)
        self._stop.set()
        self._pause.set()
        self._ring()
        if self._thread:
            self._thread.join(timeout)
        if not self._thread or not self._thread.is_alive():
            self._bell_in.close()
            self._bell_out.close()

    # -- the client's own thread ---------------------------------------------------
    def _state(self, connected: bool, error: str | None = None) -> None:
        if connected != self.connected:
            self.since = time.time()
        self.connected, self.error = connected, error

    def _run(self) -> None:
        tries = 0
        while not self._stop.is_set():
            began = self.tick()
            try:
                self._session()
            except Exception as exc:  # also a fault in `greet`: later it may do
                if not isinstance(exc, OSError | ValueError):  # ssl.SSLError is an OSError
                    self.faults += 1
                self._state(False, self._why(exc))
                with self._lock:
                    self.dropped += len(self._queue)
                    self._queue.clear()
                    self._size = 0
            if self._stop.is_set():
                break
            tries = 1 if self.tick() - began > STEADY else tries + 1
            self._pause.wait(self.waits[min(tries, len(self.waits)) - 1])
        self._state(False, "stopped")

    def _why(self, exc: Exception) -> str:
        where = f"{self.host}:{self.port}"
        if isinstance(exc, MqttError):
            return f"{where}: {exc}"
        if isinstance(exc, ssl.SSLCertVerificationError):
            return f"{where}: its certificate is not trusted: {exc.verify_message}"
        if isinstance(exc, TimeoutError):
            return f"{where}: no answer"
        return f"{where}: {exc.strerror or exc}" if isinstance(exc, OSError) else f"{where}: {exc}"

    def _open(self) -> socket.socket:
        sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            return self.tls.wrap_socket(sock, server_hostname=self.host) if self.tls else sock
        except BaseException:
            sock.close()
            raise

    def _session(self) -> None:
        with self._open() as sock:
            reader = Reader()
            sock.sendall(connect_packet(self.client_id, self.user, self.password, self.will))
            early = self._welcome(sock, reader)
            if self.topics:
                sock.sendall(subscribe_packet(self.topics))
            self._state(True)
            if self.greet is not None:
                for m in self.greet():
                    self._send(sock, m)
            for packet in early:
                self._handle(*packet)
            self._talk(sock, reader)

    def _welcome(self, sock: socket.socket, reader: Reader) -> list[tuple[int, bytes]]:
        end = self.tick() + CONNECT_TIMEOUT
        while self.tick() < end:
            data = sock.recv(4096)
            if not data:
                raise MqttError("the broker hung up")
            packets = reader.feed(data)
            if not packets:
                continue
            head, body = packets[0]
            if head != 0x20 or len(body) != 2:
                raise MqttError("this is not an MQTT broker")
            if body[1]:
                raise MqttError(REFUSED.get(body[1], f"the broker refuses us (code {body[1]})"))
            return packets[1:]
        raise MqttError("no answer")

    def _talk(self, sock: socket.socket, reader: Reader) -> None:
        heard = spoke = asked = self.tick()
        with selectors.DefaultSelector() as sel:
            sel.register(sock, selectors.EVENT_READ, "broker")
            sel.register(self._bell_out, selectors.EVENT_READ, "bell")
            while True:
                if self._send_waiting(sock):
                    spoke = self.tick()
                if self._stop.is_set():
                    sock.sendall(b"\xe0\x00")
                    return
                ready = {key.data for key, _ in sel.select(QUIET / 2)}
                if "bell" in ready:
                    with contextlib.suppress(BlockingIOError):
                        while self._bell_out.recv(4096):
                            pass
                if "broker" in ready:
                    data = sock.recv(65536)
                    while isinstance(sock, ssl.SSLSocket) and data and sock.pending():
                        for packet in reader.feed(data):
                            self._handle(*packet)
                        data = sock.recv(65536)
                    if not data:
                        raise MqttError("the broker hung up")
                    for packet in reader.feed(data):
                        self._handle(*packet)
                    heard = self.tick()
                now = self.tick()
                if now - heard > DEAD:
                    raise MqttError("the broker does not answer any more")
                if now - asked > QUIET and now - min(heard, spoke) > QUIET:
                    sock.sendall(b"\xc0\x00")
                    asked = now

    def _send(self, sock: socket.socket, m: Message) -> None:
        sock.sendall(publish_packet(m))
        self.sent += 1

    def _send_waiting(self, sock: socket.socket) -> int:
        n = 0
        while True:
            with self._lock:
                if not self._queue:
                    return n
                m = self._queue.popleft()
                self._size -= len(m.topic) + len(m.payload)
            self._send(sock, m)
            n += 1

    def _handle(self, head: int, body: bytes) -> None:
        kind = head >> 4
        if kind == 9 and 0x80 in body[2:]:
            self.error = "the broker does not let us read " + ", ".join(
                t for t, code in zip(self.topics, body[2:], strict=False) if code == 0x80
            )
        if kind != 3 or self.on_message is None:
            return
        m = parse_publish(head, body)
        if m is None:
            return
        self.received += 1
        try:
            self.on_message(m)
        except Exception:  # one odd message must not cost the connection
            self.faults += 1
