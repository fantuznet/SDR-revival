"""A broker for the tests: enough of MQTT 3.1.1 for mqttclient.py, in the test's process."""

from __future__ import annotations

import contextlib
import socket
import struct
import threading
import time

from sdrbox.mqttclient import Message, Reader, parse_publish, publish_packet


def until(true, seconds: float = 5.0):
    """What `true` returns as soon as it is something."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if got := true():
            return got
        time.sleep(0.01)
    raise AssertionError("it did not happen in time")


def matches(pattern: str, topic: str) -> bool:
    a, b = pattern.split("/"), topic.split("/")
    return len(a) == len(b) and all(x in ("+", y) for x, y in zip(a, b, strict=True))


def _string(body: bytes, at: int) -> tuple[bytes, int]:
    end = at + 2 + struct.unpack_from("!H", body, at)[0]
    return body[at + 2 : end], end


class Broker:
    def __init__(self, user: str | None = None, password: str | None = None, answer: int = 0):
        self.user, self.password, self.answer = user, password, answer
        self.got: list[Message] = []  # in their order
        self.kept: dict[str, bytes] = {}
        self.clients: dict[socket.socket, list[str]] = {}
        self.pings = 0
        self.connects = 0
        self.lock = threading.RLock()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.server.close()
        self.hang_up()

    def hang_up(self) -> None:
        """Every connection is cut, as when the broker is started again."""
        with self.lock:
            for sock in list(self.clients):
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)

    def topics(self) -> list[str]:
        with self.lock:
            return [m.topic for m in self.got]

    def last(self, topic: str) -> bytes | None:
        with self.lock:
            return next((m.payload for m in reversed(self.got) if m.topic == topic), None)

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        reader, will = Reader(), None
        try:
            while data := sock.recv(65536):
                for head, body in reader.feed(data):
                    kind = head >> 4
                    if kind == 1:
                        will, code = self._hello(body)
                        sock.sendall(bytes((0x20, 2, 0, code)))
                        if code:
                            return
                        with self.lock:
                            self.connects += 1
                            self.clients[sock] = []
                    elif kind == 3:
                        self.publish(parse_publish(head, body))
                    elif kind == 8:
                        self._subscribe(sock, body)
                    elif kind == 12:
                        self.pings += 1
                        sock.sendall(b"\xd0\x00")
                    elif kind == 14:
                        will = None
                        return
        except OSError:
            pass
        finally:
            with self.lock:
                self.clients.pop(sock, None)
            sock.close()
            if will is not None:
                self.publish(will)

    def _hello(self, body: bytes):
        _, at = _string(body, 0)
        flags = body[at + 1]
        _, at = _string(body, at + 4)
        will = user = password = None
        if flags & 4:
            topic, at = _string(body, at)
            payload, at = _string(body, at)
            will = Message(topic.decode(), payload, bool(flags & 0x20))
        if flags & 0x80:
            user, at = _string(body, at)
        if flags & 0x40:
            password, at = _string(body, at)
        known = self.user is None or (
            user == self.user.encode() and password == (self.password or "").encode()
        )
        return will, self.answer or (0 if known else 5)

    def _subscribe(self, sock: socket.socket, body: bytes) -> None:
        at, topics = 2, []
        while at < len(body):
            topic, at = _string(body, at)
            topics.append(topic.decode())
            at += 1
        sock.sendall(bytes((0x90, 2 + len(topics))) + body[:2] + bytes(len(topics)))
        with self.lock:
            self.clients[sock] += topics
            for topic, payload in self.kept.items():
                if any(matches(t, topic) for t in topics):
                    sock.sendall(publish_packet(Message(topic, payload, True)))

    def publish(self, m: Message) -> None:
        with self.lock:
            self.got.append(m)
            if m.retain:
                self.kept[m.topic] = m.payload
                if not m.payload:
                    del self.kept[m.topic]
            for sock, topics in self.clients.items():
                if any(matches(t, m.topic) for t in topics):
                    sock.sendall(publish_packet(m._replace(retain=False)))
