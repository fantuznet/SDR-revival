"""Alerts: tell someone when a station dies, a radio goes away or the disk fills.

The health check (every ``--health-interval`` seconds, 5 minutes by default)
already finds these problems; this sends them out, so a box in a club shack
doesn't fail for days unnoticed. Configured in the stations file::

    alerts:
      ntfy: https://ntfy.sh/hb9xyz-sdrbox     # phone push (ntfy app), or your own server
      webhook: https://chat.example/hooks/abc # JSON POST {"text": ...} (Matrix hookshot,
                                              # Mattermost, Rocket.Chat, Slack, Discord)
      email:
        to: [ops@example.org]
        smtp: mail.example.org:587            # STARTTLS; :465 = TLS
        from: sdrbox@example.org
        user: sdrbox@example.org
        password_file: /etc/sdrbox/smtp-password
      level: FAIL          # FAIL (default) or WARN
      repeat_hours: 6      # remind while a problem lasts; 0 = once
      ignore: [usb]        # checks never to alert on (device or check name)

One message per new problem, a reminder every ``repeat_hours`` while it
lasts, and one "resolved" message when it clears. ``sdrbox alerts test``
sends a test message to every target.
"""

from __future__ import annotations

import json
import platform
import smtplib
import ssl
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from . import __version__

LEVELS = {"PASS": 0, "WARN": 1, "FAIL": 2}
TIMEOUT = 15
RESPONSE_PROBE_BYTES = 1
TEST_EVERY = 60.0  # seconds between test alerts from the dashboard


class AlertError(ValueError):
    pass


@dataclass
class Settings:
    ntfy: str | None = None
    webhook: str | None = None
    email: dict[str, Any] | None = None
    level: str = "FAIL"
    repeat_s: float = 6 * 3600
    ignore: list[str] = field(default_factory=list)

    @property
    def targets(self) -> list[str]:
        return [t for t in ("ntfy", "webhook", "email") if getattr(self, t)]


def parse(raw: Any) -> Settings | None:
    """The `alerts:` section, or None when it is absent or empty."""
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise AlertError("alerts: must be a mapping")
    s = Settings()
    for key in ("ntfy", "webhook"):
        url = raw.get(key)
        if url is not None:
            if not isinstance(url, str) or not url.startswith(("https://", "http://")):
                raise AlertError(f"alerts.{key}: needs an http(s) URL")
            setattr(s, key, url)
    email = raw.get("email")
    if email is not None:
        if not isinstance(email, dict) or not email.get("to") or not email.get("smtp"):
            raise AlertError("alerts.email: needs at least `to` and `smtp`")
        to = email["to"]
        email = dict(email, to=[to] if isinstance(to, str) else list(to))
        s.email = email
    level = str(raw.get("level", "FAIL")).upper()
    if level not in ("WARN", "FAIL"):
        raise AlertError("alerts.level: WARN or FAIL")
    s.level = level
    try:
        s.repeat_s = float(raw.get("repeat_hours", 6)) * 3600
    except (TypeError, ValueError) as exc:
        raise AlertError("alerts.repeat_hours: a number") from exc
    s.ignore = [str(x) for x in raw.get("ignore") or []]
    if not s.targets:
        raise AlertError("alerts: give at least one of ntfy, webhook, email")
    return s


# -- sending ---------------------------------------------------------------------


def _post(url: str, body: bytes, headers: dict[str, str]) -> None:
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        # Delivery only needs the status line. Never retain an arbitrary
        # webhook response: a peer may stream forever or return a huge body.
        r.read(RESPONSE_PROBE_BYTES)


def _mail(conf: dict[str, Any], title: str, text: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = title
    msg["From"] = conf.get("from") or conf.get("user") or f"sdrbox@{platform.node()}"
    msg["To"] = ", ".join(conf["to"])
    msg.set_content(text)
    host, _, port = str(conf["smtp"]).partition(":")
    port_n = int(port or 587)
    password = None
    if conf.get("password_file"):
        password = Path(conf["password_file"]).read_text().strip()
    ctx = ssl.create_default_context()
    if port_n == 465:
        server: smtplib.SMTP = smtplib.SMTP_SSL(host, port_n, timeout=TIMEOUT, context=ctx)
    else:
        server = smtplib.SMTP(host, port_n, timeout=TIMEOUT)
    with server:
        if port_n != 465 and port_n != 25:
            server.starttls(context=ctx)
        if conf.get("user") and password:
            server.login(conf["user"], password)
        server.send_message(msg)


def send(
    s: Settings,
    title: str,
    text: str,
    priority: str = "high",
    post: Callable[[str, bytes, dict[str, str]], None] = _post,
    mail: Callable[[dict[str, Any], str, str], None] = _mail,
) -> dict[str, str]:
    """Send to every target. Returns {target: "ok" | error}."""
    results: dict[str, str] = {}
    if s.ntfy:
        try:
            post(
                s.ntfy,
                text.encode(),
                {"Title": title.encode("ascii", "replace").decode(), "Priority": priority,
                 "Tags": "satellite_antenna"},
            )  # fmt: skip
            results["ntfy"] = "ok"
        except Exception as exc:
            results["ntfy"] = str(exc)
    if s.webhook:
        try:
            body = json.dumps({"text": f"{title}\n{text}", "title": title, "body": text})
            post(s.webhook, body.encode(), {"Content-Type": "application/json"})
            results["webhook"] = "ok"
        except Exception as exc:
            results["webhook"] = str(exc)
    if s.email:
        try:
            mail(s.email, title, text)
            results["email"] = "ok"
        except Exception as exc:
            results["email"] = str(exc)
    return results


# -- deciding what to send -------------------------------------------------------


@dataclass
class Open:
    status: str
    detail: str
    since: float
    sent: float


class Alerter:
    """Turns health results into new / reminder / resolved messages."""

    def __init__(self, s: Settings, host: str | None = None, sender=send, clock=time.time):
        self.s = s
        self.host = host or platform.node() or "sdrbox"
        self.sender = sender
        self.clock = clock
        self.open: dict[tuple[str, str], Open] = {}
        self.last: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _ignored(self, r: dict) -> bool:
        return r["device"] in self.s.ignore or r["check"] in self.s.ignore

    def evaluate(self, results: list[dict]) -> list[tuple[str, str]]:
        """Messages (title, text) for these results; sends them. Thread-safe."""
        with self._lock:
            now = self.clock()
            floor = LEVELS[self.s.level]
            seen: set[tuple[str, str]] = set()
            new, remind, resolved = [], [], []
            for r in results:
                if self._ignored(r) or LEVELS.get(r["status"], 0) < floor:
                    continue
                key = (r["device"], r["check"])
                seen.add(key)
                cur = self.open.get(key)
                line = f"{r['status']} {r['device']} {r['check']}: {r['detail']}"
                if cur is None:
                    self.open[key] = Open(r["status"], r["detail"], now, now)
                    new.append(line)
                elif self.s.repeat_s and now - cur.sent >= self.s.repeat_s:
                    cur.sent, cur.status, cur.detail = now, r["status"], r["detail"]
                    hours = (now - cur.since) / 3600
                    remind.append(f"{line} (for {hours:.0f} h)")
            for key in [k for k in self.open if k not in seen]:
                cur = self.open.pop(key)
                mins = (now - cur.since) / 60
                resolved.append(f"OK {key[0]} {key[1]} (was {cur.status} for {mins:.0f} min)")
            msgs = []
            if new:
                msgs.append((f"sdrbox {self.host}: {len(new)} new problem(s)", "\n".join(new)))
            if remind:
                msgs.append((f"sdrbox {self.host}: still failing", "\n".join(remind)))
            if resolved:
                msgs.append((f"sdrbox {self.host}: resolved", "\n".join(resolved)))
        for title, text in msgs:
            prio = "default" if title.endswith("resolved") else "high"
            self.last = {
                "time": now,
                "title": title,
                "results": self.sender(self.s, title, text, prio),
            }
        return msgs

    def status(self) -> dict[str, Any]:
        return {
            "targets": self.s.targets,
            "level": self.s.level,
            "open": [
                {"device": k[0], "check": k[1], "status": v.status, "since": v.since}
                for k, v in self.open.items()
            ],
            "last": self.last,
        }


# -- the extension and CLI -------------------------------------------------------


def make_extension(args, config, manager):
    from .extensions import Extension

    sections = getattr(config, "sections", None) or {}
    s = parse(sections.get("alerts"))
    if s is None or getattr(getattr(manager, "settings", None), "demo", False):
        return None
    alerter = Alerter(s)

    class Alerts(Extension):
        name = "alerts"

        def attach(self, manager: Any) -> None:
            manager.subscribe("health", self.on_health)

        def on_health(self, results: list[dict]) -> None:
            # Sending can take seconds (SMTP): never hold up the health loop.
            threading.Thread(
                target=alerter.evaluate, args=(results,), name="alerts", daemon=True
            ).start()

        def status(self) -> dict | None:
            return alerter.status()

        def routes(self, app: Any) -> None:
            from fastapi import HTTPException

            last = [0.0]

            @app.post("/api/alerts/test")
            def test_alert():
                # One test a minute: the button must not turn into a spam cannon.
                now = time.monotonic()
                if last[0] and now - last[0] < TEST_EVERY:
                    raise HTTPException(429, f"one test every {TEST_EVERY:g} s")
                last[0] = now
                host = alerter.host
                return send(
                    s,
                    f"sdrbox {host}: test alert",
                    f"This is a test from the sdrbox {__version__} dashboard on {host}.",
                    "default",
                )

    return Alerts()


def cmd_alerts(args, out=sys.stdout) -> int:
    from . import config as cfg

    try:
        conf = cfg.load(Path(args.config))
        s = parse(conf.sections.get("alerts"))
    except (OSError, cfg.ConfigError, AlertError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    if s is None:
        out.write(f"no `alerts:` section in {args.config} (see docs/maintenance.md)\n")
        return 2
    host = platform.node()
    res = send(
        s,
        f"sdrbox {host}: test alert",
        f"This is a test from sdrbox {__version__} on {host}. Alerts work.",
        "default",
    )
    for target, result in res.items():
        out.write(f"{target}: {result}\n")
    return 0 if all(v == "ok" for v in res.values()) else 1


def add_commands(sub) -> None:
    a = sub.add_parser("alerts", help="send alerts (ntfy, webhook, e-mail) on health problems")
    asub = a.add_subparsers(dest="alerts_cmd", required=True)
    t = asub.add_parser("test", help="send a test message to every configured target")
    t.set_defaults(func=cmd_alerts)
