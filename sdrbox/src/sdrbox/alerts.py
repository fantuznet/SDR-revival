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
      heartbeat: https://hc-ping.com/UUID     # called after each health check, see below

One message per new problem, a reminder every ``repeat_hours`` while it
lasts, and one "resolved" message when it clears. ``sdrbox alerts test``
sends a test message to every target.

A box without power, network or a working card sends nothing at all. `heartbeat:` is an
address of a service that waits for a sign of life and tells you when none comes, such as
healthchecks.io or a push monitor of Uptime Kuma, both also to run at home. The call holds
nothing about the box.
"""

from __future__ import annotations

import json
import logging
import platform
import smtplib
import ssl
import sys
import threading
import time
import urllib.request
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from . import __version__, clocks
from .paths import native

LEVELS = {"PASS": 0, "WARN": 1, "FAIL": 2}
TIMEOUT = 15
RESPONSE_PROBE_BYTES = 1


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
    schedule_conflicts: bool = False
    heartbeat: str | None = None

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
    for key in ("ntfy", "webhook", "heartbeat"):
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
    s.schedule_conflicts = raw.get("schedule_conflicts", False)
    if type(s.schedule_conflicts) is not bool:
        raise AlertError("alerts.schedule_conflicts: true or false")
    if s.schedule_conflicts and s.level != "WARN":
        raise AlertError("alerts.schedule_conflicts needs alerts.level: WARN")
    try:
        s.repeat_s = float(raw.get("repeat_hours", 6)) * 3600
    except (TypeError, ValueError) as exc:
        raise AlertError("alerts.repeat_hours: a number") from exc
    s.ignore = [str(x) for x in raw.get("ignore") or []]
    if not s.targets and not s.heartbeat:
        raise AlertError("alerts: give at least one of ntfy, webhook, email, heartbeat")
    return s


# -- sending ---------------------------------------------------------------------


def _post(url: str, body: bytes, headers: dict[str, str]) -> None:
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        # Delivery only needs the status line. Never retain an arbitrary
        # webhook response: a peer may stream forever or return a huge body.
        r.read(RESPONSE_PROBE_BYTES)


def _call(url: str) -> None:
    with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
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
        password = native(conf["password_file"]).read_text().strip()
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


def send_test(s: Settings) -> dict[str, str]:
    """A test message to every target, and one sign of life."""
    host = platform.node()
    out = send(
        s,
        f"sdrbox {host}: test alert",
        f"This is a test from sdrbox {__version__} on {host}. Alerts work.",
        "default",
    )
    if s.heartbeat:
        beat = Heartbeat(s.heartbeat)
        beat.call()
        out["heartbeat"] = beat.error or "ok"
    return out


class Heartbeat:
    """The sign of life to a service outside. When it stops, that service speaks up."""

    MISSED = 3  # calls in a row that failed, until the health panel says so

    def __init__(self, url: str, call: Callable[[str], None] | None = None):
        self._url, self._ask = url, call or _call
        self._busy = threading.Lock()
        self.last: float | None = None  # the last one that got through
        self.error = ""
        self.failed = 0  # in a row

    def after(self, results: Iterable[dict]) -> None:
        """Call, unless the health checks themselves hang: then the box is not well."""
        from .health import STUCK

        if not any(r.get("check") == STUCK for r in results):
            self.call()

    def call(self) -> None:
        if not self._busy.acquire(blocking=False):
            return  # a slow answer to the one before
        try:
            self._ask(self._url)
            self.last, self.error, self.failed = time.time(), "", 0
        except Exception as exc:  # the address is a secret: only what went wrong
            self.error, self.failed = str(exc).replace(self._url, "..."), self.failed + 1
        finally:
            self._busy.release()

    def health(self) -> list:
        from .health import Result

        if self.failed < self.MISSED:
            return []
        said = f"the last {self.failed} signs of life did not get through: {self.error}"
        return [Result("sdrbox", "heartbeat", "WARN", said)]


# -- deciding what to send -------------------------------------------------------


@dataclass
class Open:
    status: str
    detail: str
    since: float
    sent: float


MOST_WAITING = 50  # messages for a target that cannot be reached
RETRY_S = (240.0, 600.0, 1800.0, 3600.0)
MAX_TEXT = 3500  # characters; ntfy takes 4096 bytes


class Outbox:
    """Sends, and keeps what did not get through: the alert that the network was away is
    worth nothing if it was lost with the network. Later all of it comes in one message."""

    def __init__(self, s: Settings, sender=send, tick=time.monotonic):
        self.s = s
        self.sender = sender
        self.tick = tick
        self.waiting: dict[str, deque[tuple[float, str, str, str]]] = {}
        self._tries: dict[str, int] = {}
        self._next: dict[str, float] = {}
        self._errors: dict[str, str] = {}
        self._lock = threading.Lock()

    def _only(self, targets: list[str]) -> Settings:
        drop = {t: None for t in ("ntfy", "webhook", "email") if t not in targets}
        return replace(self.s, **drop) if drop else self.s

    def send(self, title: str, text: str, priority: str = "high") -> dict[str, str]:
        with self._lock:
            behind = [t for t in self.s.targets if self.waiting.get(t)]
            results: dict[str, str] = {}
            if len(behind) < len(self.s.targets) or not self.s.targets:
                free = [t for t in self.s.targets if t not in behind]
                results = self.sender(self._only(free) if behind else self.s, title, text, priority)
            for target in behind:  # in their order
                results[target] = f"waits: {self._errors.get(target, '')}"
            for target, result in results.items():
                if result != "ok":
                    self._keep(target, (time.time(), title, text, priority), result)
        self.again()
        return results

    def _keep(self, target: str, message: tuple[float, str, str, str], why: str) -> None:
        if target not in self.s.targets:
            return
        if not self.waiting.get(target):
            self.waiting[target] = deque(maxlen=MOST_WAITING)
            self._put_off(target, why)
        self.waiting[target].append(message)

    def _put_off(self, target: str, why: str) -> None:
        n = self._tries.get(target, 0)
        self._tries[target], self._errors[target] = n + 1, why
        self._next[target] = self.tick() + RETRY_S[min(n, len(RETRY_S) - 1)]

    def again(self) -> None:
        """Try what waits, for each target whose time has come."""
        with self._lock:
            for target, kept in self.waiting.items():
                if not kept or self.tick() < self._next[target]:
                    continue
                title, text, priority = self._joined(list(kept))
                result = self.sender(self._only([target]), title, text, priority)
                if (said := result.get(target, "ok")) == "ok":
                    kept.clear()
                    self._tries.pop(target, None)
                else:
                    self._put_off(target, said)

    @staticmethod
    def _joined(kept: list[tuple[float, str, str, str]]) -> tuple[str, str, str]:
        parts = [
            f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(when))} {title}\n{text}"
            for when, title, text, _ in kept
        ]
        text = "\n\n".join(parts)
        if len(text) > MAX_TEXT:  # the newest say most
            text = "(older ones left out)\n" + text[-MAX_TEXT:].partition("\n")[2]
        if len(kept) == 1:
            title = f"{kept[0][1]} (sent late)"
        else:
            title = f"sdrbox: {len(kept)} messages that could not be sent before"
        urgent = any(p == "high" for *_, p in kept)
        return title, text, "high" if urgent else "default"

    def health(self) -> list:
        from .health import Result

        return [
            Result(
                "sdrbox",
                "alerts",
                "WARN",
                f"{len(kept)} messages wait for {target}: {self._errors[target]}",
            )
            for target, kept in list(self.waiting.items())
            if kept
        ]


class Alerter:
    """Turns health results into new / reminder / resolved messages."""

    def __init__(self, s: Settings, host: str | None = None, sender=send, clock=time.time):
        self.s = s
        self.host = host or platform.node() or "sdrbox"
        self.outbox = Outbox(s, sender)
        self.clock = clock
        self._set = clocks.Shift(clock)
        self.open: dict[tuple[str, str], Open] = {}
        self.last: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _ignored(self, r: dict) -> bool:
        return r["device"] in self.s.ignore or r["check"] in self.s.ignore

    def evaluate(self, results: list[dict], *, plan_known: bool = True) -> list[tuple[str, str]]:
        """Messages (title, text) for these results; sends them. Thread-safe."""
        with self._lock:
            if by := self._set.moved():
                for cur in self.open.values():
                    cur.since, cur.sent = cur.since + by, cur.sent + by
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
                if not plan_known and key[1] == "schedule_conflict":
                    continue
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
                "results": self.outbox.send(title, text, prio),
            }
        if not msgs:
            self.outbox.again()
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
            "waiting": {t: len(kept) for t, kept in list(self.outbox.waiting.items()) if kept},
        }


# -- the extension and CLI -------------------------------------------------------


def upcoming_conflicts(scheduler) -> list[dict]:
    """First likely missed run per radio in 15 minutes. No orbital downloads."""
    now = scheduler.now()
    until = now + timedelta(minutes=15)
    rows = {}
    # Keep the ordinary planner horizon. A higher priority run can begin
    # outside the alert window and still displace one that begins inside it.
    for run in scheduler.plan(now, wait=False, everything=True):
        if run.start > until or len(rows) == 16:
            break
        if run.start <= now or run.status != "skipped" or not run.lost_to or run.booking:
            continue
        if run.device in rows:
            continue
        # A booking's free-text note can be private. Never forward run.reason.
        rows[run.device] = {
            "device": run.device,
            "check": "schedule_conflict",
            "status": "WARN",
            "detail": f"{run.schedule[:80]} at {run.start.isoformat(timespec='minutes')} "
            f"may be skipped ({run.rule}). Check the Radio plan.",
        }
    return list(rows.values())


def make_extension(args, config, manager):
    from .extensions import Extension

    sections = getattr(config, "sections", None) or {}
    s = parse(sections.get("alerts"))
    if s is None or getattr(getattr(manager, "settings", None), "demo", False):
        return None
    alerter = Alerter(s)
    beat = Heartbeat(s.heartbeat) if s.heartbeat else None
    forecasting = threading.Lock()

    class Alerts(Extension):
        name = "alerts"

        def attach(self, manager: Any) -> None:
            manager.subscribe("health", self.on_health)
            if (checks := getattr(manager, "health_checks", None)) is not None:
                checks.append(alerter.outbox.health)
                if beat is not None:
                    checks.append(beat.health)

        def on_health(self, results: list[dict]) -> None:
            # Sending can take seconds (SMTP): never hold up the health loop.
            threading.Thread(
                target=self._evaluate, args=(results,), name="alerts", daemon=True
            ).start()

        def _evaluate(self, results: list[dict]) -> None:
            if beat is not None:
                beat.after(results)
            if s.targets:
                self._tell(results)

        def _tell(self, results: list[dict]) -> None:
            if not s.schedule_conflicts:
                alerter.evaluate(results)
                return
            planner = getattr(manager, "scheduler", None)
            # An unavailable or busy planner must neither suppress normal health
            # alerts nor report that an earlier scheduling conflict has cleared.
            if planner is None or not forecasting.acquire(blocking=False):
                alerter.evaluate(results, plan_known=False)
                return
            try:
                forecast = upcoming_conflicts(planner)
            except Exception:
                logging.getLogger(__name__).exception("cannot forecast radio conflicts")
                forecast = None
            finally:
                forecasting.release()
            if forecast is None:
                alerter.evaluate(results, plan_known=False)
            else:
                alerter.evaluate([*results, *forecast])

        def status(self) -> dict | None:
            life = {"heartbeat": {"last": beat.last, "error": beat.error}} if beat else {}
            return {
                **alerter.status(),
                **life,
                "can_test": bool(getattr(args, "allow_edit", False)),
            }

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
    res = send_test(s)
    for target, result in res.items():
        out.write(f"{target}: {result}\n")
    return 0 if all(v == "ok" for v in res.values()) else 1


def add_commands(sub) -> None:
    a = sub.add_parser("alerts", help="send alerts (ntfy, webhook, e-mail) on health problems")
    asub = a.add_subparsers(dest="alerts_cmd", required=True)
    t = asub.add_parser("test", help="send a test message to every configured target")
    t.set_defaults(func=cmd_alerts)
