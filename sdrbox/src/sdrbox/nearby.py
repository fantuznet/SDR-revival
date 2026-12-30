"""Finding other boxes on the same network: DNS service discovery over multicast DNS.

A box that may be found (`sdrbox fleet announce on`, off by default) answers the
question "who is an _sdrbox._tcp here?" (RFC 6762, RFC 6763) with its name, port,
version and the pin of its certificate's key (tlspin.py). It never speaks unasked and
never says a key or a pairing code. `sdrbox fleet nearby` and the Fleet page ask.

What answers is data from any machine on the network: it is shown, and trusted for
nothing. A paired box that no longer answers at its address is looked for by its pin;
the HTTPS question that follows proves the pin before anything is sent.

Multicast stays within one network: not through a router, not through WireGuard.
This is the small part of the protocol that both sides need, so that it runs on Windows
too and needs no package. Avahi beside it is no trouble: it finds these boxes, and
they answer on the same port.
"""

from __future__ import annotations

import contextlib
import ipaddress
import re
import select
import socket
import struct
import threading
import time
from collections.abc import Callable
from typing import Any, NamedTuple

from . import __version__, online
from .fleetnode import clip
from .paths import WINDOWS
from .tlspin import PIN_RE

GROUP, PORT = "224.0.0.251", 5353
SERVICE = "_sdrbox._tcp.local"
A, PTR, TXT, SRV, ANY = 1, 12, 16, 33, 255
IN, FLUSH = 1, 0x8000
MARK = "announce"  # the switch, beside those of online.py
TTL = 120
MAX_PACKET = 9000
MAX_FOUND = 32
A_SECOND = 20  # answers, whoever asks


class Found(NamedTuple):
    name: str
    host: str
    port: int
    version: str
    pin: str  # "" when it says none


# -- packets -------------------------------------------------------------------------


def _name(labels: list[str]) -> bytes:
    out = b""
    for label in labels:
        raw = label.encode("utf-8")[:63]
        out += bytes([len(raw)]) + raw
    return out + b"\0"


def _read_name(data: bytes, at: int) -> tuple[list[str], int]:
    """(labels, where the next field starts). ValueError when it makes no sense."""
    labels: list[str] = []
    after = -1
    for _ in range(64):  # a name that points at itself would never end
        if at >= len(data):
            break
        n = data[at]
        if n == 0:
            return labels, after if after >= 0 else at + 1
        if n & 0xC0 == 0xC0:
            if at + 1 >= len(data):
                break
            after = after if after >= 0 else at + 2
            at = (n & 0x3F) << 8 | data[at + 1]
            continue
        if n & 0xC0 or at + 1 + n > len(data):
            break
        labels.append(data[at + 1 : at + 1 + n].decode("utf-8", "replace"))
        at += 1 + n
    raise ValueError("not a DNS name")


def _is_service(labels: list[str]) -> bool:
    return ".".join(labels).lower() == SERVICE


def question(number: int = 0) -> bytes:
    return struct.pack("!6H", number, 0, 1, 0, 0, 0) + _name(SERVICE.split(".")) + struct.pack(
        "!2H", PTR, IN
    )  # fmt: skip


def asked(data: bytes) -> tuple[int, bytes] | None:
    """(number, the question itself) when a packet asks for this service."""
    try:
        number, flags, count = struct.unpack_from("!3H", data)
        if flags & 0x8000 or not count:
            return None
        at = 12
        for _ in range(min(count, 32)):
            start = at
            labels, at = _read_name(data, at)
            kind, _ = struct.unpack_from("!2H", data, at)
            at += 4
            if _is_service(labels) and kind in (PTR, ANY):
                return number, _name(labels) + struct.pack("!2H", kind, IN)
            if at <= start:
                return None
    except (struct.error, ValueError):
        pass
    return None


def answer(
    name: str, port: int, pin: str, address: str, number: int = 0, repeat: bytes = b""
) -> bytes:
    """`number` and `repeat` (the question) go back to somebody who asked from an
    ordinary port, as RFC 6762 6.7 wants it."""
    host = re.sub(r"[^A-Za-z0-9-]+", "-", name).strip("-") or "sdrbox"
    service, me = SERVICE.split("."), [clip(name, 40), *SERVICE.split(".")]
    target = _name([host, "local"])
    alone = IN if repeat else IN | FLUSH
    texts = [f"version={__version__}", *([f"key={pin}"] if pin else [])]
    records = [
        (service, PTR, IN, _name(me)),
        (me, SRV, alone, struct.pack("!3H", 0, 0, port) + target),
        (me, TXT, alone, b"".join(bytes([len(t)]) + t.encode() for t in texts)),
        ([host, "local"], A, alone, socket.inet_aton(address)),
    ]
    ttl = 10 if repeat else TTL
    out = struct.pack("!6H", number, 0x8400, 1 if repeat else 0, len(records), 0, 0) + repeat
    for labels, kind, group, data in records:
        out += _name(labels) + struct.pack("!2HIH", kind, group, ttl, len(data)) + data
    return out


def read_answer(data: bytes, sender: str) -> list[Found]:
    """The boxes a packet names. The address is the sender's: what it says of others
    is not believed."""
    names, ports, texts = [], {}, {}
    try:
        _, flags, questions, a, b, c = struct.unpack_from("!6H", data)
        if not flags & 0x8000:
            return []
        at = 12
        for _ in range(min(questions, 32)):
            at = _read_name(data, at)[1] + 4
        for _ in range(min(a + b + c, 64)):
            labels, at = _read_name(data, at)
            kind, _, _, size = struct.unpack_from("!2HIH", data, at)
            at += 10
            body, key = data[at : at + size], tuple(labels)
            if len(body) < size:
                break
            if kind == PTR and _is_service(labels):
                names.append(tuple(_read_name(data, at)[0]))
            elif kind == SRV and size > 6:
                ports[key] = struct.unpack_from("!H", body, 4)[0]
            elif kind == TXT:
                texts[key] = _texts(body)
            at += size
    except (struct.error, ValueError):
        return []
    out = []
    for name in dict.fromkeys(names):
        if len(name) < 2 or not _is_service(list(name[1:])) or not ports.get(name):
            continue
        said = texts.get(name, {})
        pin = said.get("key", "").lower()
        out.append(
            Found(clip(name[0], 80), sender, ports[name], clip(said.get("version", ""), 40),
                  pin if PIN_RE.fullmatch(pin) else "")
        )  # fmt: skip
    return out


def _texts(body: bytes) -> dict[str, str]:
    out, at = {}, 0
    while at < len(body):
        n = body[at]
        word = body[at + 1 : at + 1 + n].decode("utf-8", "replace")
        key, _, value = word.partition("=")
        out.setdefault(key.lower(), value)
        at += 1 + n
    return out


# -- the network ---------------------------------------------------------------------


def _interfaces() -> list[int]:
    try:
        return [i for i, _ in socket.if_nameindex()]
    except (AttributeError, OSError):
        return []


def _on(index: int) -> bytes:
    """An interface as IP_MULTICAST_IF wants it: struct ip_mreqn, or 0.0.0.x on Windows."""
    if WINDOWS:
        return struct.pack("!I", index)
    return struct.pack("=4s4si", bytes(4), bytes(4), index)


def _join(index: int) -> bytes:
    group = socket.inet_aton(GROUP)
    return group + (struct.pack("!I", index) if WINDOWS else struct.pack("=4si", bytes(4), index))


def _near(address: str) -> bool:
    """A neighbour, not somebody who had a packet sent in another's name from outside."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_private or ip.is_link_local or ip.is_loopback


def look(
    seconds: float = 1.5, to: tuple[str, int] = (GROUP, PORT), enough: str = ""
) -> list[Found]:
    """The boxes that answer in this time, by name. `enough`: stop at this pin."""
    found: dict[tuple, Found] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        end = time.monotonic() + seconds
        again = 0.0
        while (now := time.monotonic()) < end and len(found) < MAX_FOUND:
            if now >= again:  # a packet gets lost now and then, on WiFi above all
                again = now + max(0.3, seconds / 3)
                _send_everywhere(s, question(), to)
            if not select.select([s], [], [], max(0.0, min(end, again) - now))[0]:
                continue
            with contextlib.suppress(OSError):  # Windows: "nobody listens there"
                data, (sender, _) = s.recvfrom(MAX_PACKET)
                for box in read_answer(data, sender) if _near(sender) else ():
                    found[box.pin or (box.name, box.host, box.port)] = box
                    if enough and box.pin == enough:
                        return [box]
    return sorted(found.values(), key=lambda b: (b.name.lower(), b.host))


def _send_everywhere(s: socket.socket, data: bytes, to: tuple[str, int]) -> None:
    sent = False
    if to[0] == GROUP:
        for index in _interfaces():
            with contextlib.suppress(OSError):  # one that is down, or takes no multicast
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, _on(index))
                s.sendto(data, to)
                sent = True
    if not sent:
        s.sendto(data, to)


def announced() -> bool:
    return online.is_on(MARK)


def announce(on: bool) -> None:
    online.put(MARK, on)


class Announcer:
    """Answers whoever asks for a box, while the switch is on."""

    def __init__(
        self,
        name: str,
        port: int,
        pin: Callable[[], str],
        wanted: Callable[[], bool] = announced,
        at: tuple[str, int] = ("", PORT),
    ):
        self.name, self.port = name, port
        self.error: str | None = None
        self._pin = pin
        self._wanted = wanted
        self._at = at
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _open(self) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):  # beside Avahi
                with contextlib.suppress(OSError):
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            s.bind(self._at)
            for index in _interfaces():
                with contextlib.suppress(OSError):
                    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, _join(index))
        except OSError:
            s.close()
            raise
        return s

    def _reply(self, s: socket.socket, data: bytes, who: Any) -> bool:
        found = asked(data)
        if found is None or not _near(who[0]):
            return False
        number, repeat = found
        # The address of ours that this neighbour can reach.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(who[:2])
            mine = probe.getsockname()[0]
        if who[1] == PORT and mine.startswith("127."):
            return False  # nobody else hears that
        if who[1] == PORT:  # another responder's own question: everybody may hear the answer
            packet = answer(self.name, self.port, self._pin(), mine)
            with contextlib.suppress(OSError):
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(mine))
            s.sendto(packet, (GROUP, PORT))
        else:
            s.sendto(answer(self.name, self.port, self._pin(), mine, number, repeat), who)
        return True

    def serve(self) -> None:
        """Until the switch goes off, an interface comes or goes, or the end."""
        shape, window, sent = _interfaces(), 0.0, 0
        with self._open() as s:
            self.error = None
            checked = time.monotonic()
            while not self._stop.is_set():
                if time.monotonic() - checked > 5:
                    checked = time.monotonic()
                    if not self._wanted() or _interfaces() != shape:
                        return
                if not select.select([s], [], [], 1.0)[0]:
                    continue
                with contextlib.suppress(OSError):
                    data, who = s.recvfrom(MAX_PACKET)
                    if time.monotonic() - window > 1:
                        window, sent = time.monotonic(), 0
                    if sent < A_SECOND and self._reply(s, data, who):
                        sent += 1

    def _run(self) -> None:
        while not self._stop.is_set():
            if self._wanted():
                try:
                    self.serve()
                except (OSError, ValueError) as exc:
                    self.error = clip(exc)
            self._stop.wait(3)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="fleet-announce", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(3)
