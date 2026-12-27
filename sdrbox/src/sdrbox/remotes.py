"""Radios on other machines: Raspberry Pi edge nodes shared with SoapyRemote.

An edge node (image/pi) runs SoapySDRServer, which lends its radios to any
SoapySDR program on the network. The main box lists the nodes in its
stations file::

    remotes:
      pi4: {host: sdrbox-pi.local, dashboard_ca: /etc/sdrbox/certs/pi4.crt}
      pi3: {host: 192.168.1.42, port: 55132, location: {lat: 46.2, lon: 6.1}}

and their radios then show up in `sdrbox devices` like local ones, with
`node: <name>` and `remote: tcp://host:port` in their attributes, so a device
can match them::

    devices:
      far-airspy: {match: {driver: airspy, node: pi4}}

What works on a remote radio: SoapySDR-based jobs (run: sdrdsp, rtl_433,
OpenWebRX+ through its soapy_remote type, and SDR++ or GNU Radio on a free
station). Tools that open the USB device themselves (readsb, rtl_fm for
direwolf and multimon, record-iq.sh) cannot: run those on the node itself.

The stream crosses the network as 16-bit samples by default: 2.4 MS/s is
~10 MB/s, 10 MS/s ~40 MB/s, so use Ethernet and keep Wi-Fi for RTL rates.

`sdrbox nodes` checks that each node answers. `location:` is optional: the
dashboard's RF map shows the node there (and can set it).

`sudo sdrbox fleet join` puts a node on the Fleet page (fleet.py) and writes
`dashboard_pin:` (which machine it is: tlspin.py) and `key_file:` (its fleet
key). A node that is only watched there, and does not lend its radios, has
`radios: false`. `messages: true` keeps a copy of its message log here (fleetlog.py).
"""

from __future__ import annotations

import socket
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .paths import native
from .tlspin import PIN_RE, PinnedContext

SOAPY_REMOTE_PORT = 55132
DASHBOARD_PORT = 8080


@dataclass(frozen=True)
class Remote:
    name: str
    host: str
    port: int = SOAPY_REMOTE_PORT
    dashboard: int = DASHBOARD_PORT
    location: tuple[float, float] | None = None
    dashboard_tls: bool = True
    dashboard_ca: str | None = None
    dashboard_pin: str | None = None  # the key of its certificate (tlspin.py)
    key_file: str | None = None  # the node's fleet key (fleet.py)
    radios: bool = True  # does it lend its radios with SoapyRemote?
    messages: bool = False  # keep its messages in this box's store (fleetlog.py)?

    @property
    def url(self) -> str:
        return f"tcp://{self.host}:{self.port}"

    @property
    def dashboard_url(self) -> str:
        scheme = "https" if self.dashboard_tls else "http"
        host = f"[{self.host}]" if ":" in self.host and not self.host.startswith("[") else self.host
        return f"{scheme}://{host}:{self.dashboard}"


def _port(name: str, key: str, raw: Any, default: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 65536:
        raise ValueError(f"remote {name!r}: {key} must be a port number, got {value!r}")
    return value


def _file(name: str, key: str, raw: Any) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    value = str(value).strip()
    path = native(value)  # /etc/sdrbox/... on Windows too
    if not value or not path.is_absolute():
        raise ValueError(f"remote {name!r}: {key} must be an absolute path")
    return str(path)


def _location(name: str, raw: Any) -> tuple[float, float] | None:
    if raw is None:
        return None
    try:
        lat, lon = float(raw["lat"]), float(raw["lon"])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"remote {name!r}: location needs {{lat: .., lon: ..}}") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"remote {name!r}: location lat -90..90, lon -180..180")
    return (lat, lon)


def parse(raw: Any) -> list[Remote]:
    """The stations file's `remotes:` section. Raises ValueError when malformed."""
    if raw in (None, {}):
        return []
    if not isinstance(raw, dict):
        raise ValueError("remotes: expected a mapping of name -> {host: ...}")
    out = []
    for name, entry in raw.items():
        if isinstance(entry, str):
            entry = {"host": entry}
        if not isinstance(entry, dict) or not str(entry.get("host", "")).strip():
            raise ValueError(f"remote {name!r}: needs a host, e.g. {{host: sdrbox-pi.local}}")
        host = str(entry["host"]).strip()
        if any(c in host for c in " /,=") or host.startswith("-"):
            raise ValueError(f"remote {name!r}: {host!r} is not a host name or address")
        unknown = set(entry) - {
            "host",
            "port",
            "dashboard",
            "dashboard_tls",
            "dashboard_ca",
            "location",
            "dashboard_pin",
            "key_file",
            "radios",
            "messages",
        }
        if unknown:
            raise ValueError(f"remote {name!r}: unknown key(s) {', '.join(sorted(unknown))}")
        dashboard_tls = entry.get("dashboard_tls", True)
        if not isinstance(dashboard_tls, bool):
            raise ValueError(f"remote {name!r}: dashboard_tls must be true or false")
        dashboard_ca = _file(name, "dashboard_ca", entry)
        pin = entry.get("dashboard_pin")
        if pin is not None:
            pin = str(pin)
            if not PIN_RE.fullmatch(pin):
                raise ValueError(f"remote {name!r}: dashboard_pin must be 64 hexadecimal digits")
            if dashboard_ca or not dashboard_tls:
                raise ValueError(f"remote {name!r}: dashboard_pin stands alone (HTTPS, no CA)")
        key_file = _file(name, "key_file", entry)
        radios = entry.get("radios", True)
        if not isinstance(radios, bool):
            raise ValueError(f"remote {name!r}: radios must be true or false")
        messages = entry.get("messages", False)
        if not isinstance(messages, bool):
            raise ValueError(f"remote {name!r}: messages must be true or false")
        out.append(
            Remote(
                str(name),
                host,
                _port(name, "port", entry, SOAPY_REMOTE_PORT),
                _port(name, "dashboard", entry, DASHBOARD_PORT),
                _location(name, entry.get("location")),
                dashboard_tls,
                dashboard_ca,
                pin,
                key_file,
                radios,
                messages,
            )
        )
    return out


def of(conf) -> list[Remote]:
    """Remotes of a loaded Config (already validated by config.parse)."""
    return parse(conf.sections.get("remotes"))


def lending(remotes: list[Remote]) -> list[Remote]:
    """The nodes whose radios this box may use."""
    return [r for r in remotes if r.radios]


def tcp_open(host: str, port: int, timeout: float = 3.0) -> str | None:
    """None when the port accepts a connection, else why not."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return None
    except OSError as exc:
        return str(exc) or exc.__class__.__name__


def tls_context(remote: Remote) -> ssl.SSLContext:
    """How this node's HTTPS is checked: its pin, its CA file or the system's CAs."""
    if remote.dashboard_pin:
        return PinnedContext(remote.dashboard_pin)
    context = ssl.create_default_context(cafile=remote.dashboard_ca)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def dashboard_state(remote: Remote, timeout: float = 3.0, opener=None) -> str:
    url = remote.dashboard_url + "/api/auth"
    try:
        if opener is not None:
            response = opener(url, timeout=timeout)
        elif remote.dashboard_tls:
            context = tls_context(remote)
            response = urllib.request.urlopen(url, timeout=timeout, context=context)
        else:
            response = urllib.request.urlopen(url, timeout=timeout)
        with response as resp:
            return f"dashboard up (HTTP {resp.status})"
    except urllib.error.HTTPError as exc:
        return f"dashboard up (HTTP {exc.code})"
    except (OSError, ValueError) as exc:
        return f"no dashboard ({getattr(exc, 'reason', exc)})"


def check(remotes: list[Remote], probe=tcp_open) -> list:
    from .health import Result

    out = []
    for r in lending(remotes):
        why = probe(r.host, r.port)
        if why is None:
            out.append(Result(f"node:{r.name}", "soapyremote", "PASS", r.url))
        else:
            out.append(Result(f"node:{r.name}", "soapyremote", "FAIL", f"{r.url}: {why}"))
    return out


def cmd_nodes(args, out) -> int:
    from . import config as cfg

    try:
        remotes = of(cfg.load(args.config))
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if not remotes:
        out.write(f"No remotes in {args.config}. Add e.g.:\n")
        out.write("remotes:\n  pi4: {host: sdrbox-pi.local}\n")
        return 0
    bad = 0
    for r in remotes:
        if not r.radios:
            out.write(
                f"{r.name:<12} {r.dashboard_url:<32} radios not shared; {dashboard_state(r)}\n"
            )
            continue
        why = tcp_open(r.host, r.port)
        state = "SoapyRemote up" if why is None else f"SoapyRemote DOWN ({why})"
        bad += why is not None
        out.write(f"{r.name:<12} {r.url:<32} {state}; {dashboard_state(r)}\n")
    if bad:
        out.write(
            "On the node: systemctl status sdr-soapyremote; the firewall must allow port "
            f"{SOAPY_REMOTE_PORT} from this box (scripts/firewall.sh does for the LAN).\n"
        )
    return 1 if bad else 0


def add_commands(sub) -> None:
    p = sub.add_parser("nodes", help="check the Raspberry Pi edge nodes in 'remotes:'")
    p.set_defaults(func=cmd_nodes)


def make_extension(args, conf, manager):
    remotes = lending(of(conf))
    if remotes:
        manager.health_checks.append(lambda: check(remotes))
    return None
