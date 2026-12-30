"""`sdrbox plan`: who gets which radio, and booking one from a shell.

It asks the dashboard that runs on this computer, because only that one knows who
has a radio now. `sdrbox plan with` is for programs that sdrbox does not run::

    sdrbox plan with airspy --for 10m -- airspy_rx -r pass.raw -f 137.9 -a 2500000

keeps the radio, runs the program, and gives the radio back to what ran before.
"""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from .paths import native
from .scheduler import ScheduleError, parse_duration

TOKEN_FILE = "/etc/sdrbox/token"
CERT_FILE = "/etc/sdrbox/tls/server.crt"
PORT = 8080
API = "/api/radioplan"


class BoxError(RuntimeError):
    """The dashboard did not answer, or not to us."""


def _token() -> str | None:
    if given := os.environ.get("SDRBOX_TOKEN"):
        return given.strip()
    path = native(TOKEN_FILE)
    try:
        return path.read_text().strip() or None
    except PermissionError:
        raise BoxError(f"cannot read {path}: use sudo, or set SDRBOX_TOKEN") from None
    except OSError:
        return None  # no login needed


def ask_box(
    method: str, path: str, body: dict | None = None, radio: str = "", url: str = ""
) -> tuple[int, dict, dict | None]:
    """(status, answer, the question about a radio in use) from the dashboard here."""
    cert = Path(os.environ.get("SDRBOX_CA_CERT") or native(CERT_FILE))
    url = url or f"{'https' if cert.is_file() else 'http'}://127.0.0.1:{PORT}"
    headers = {"X-Sdrbox": "1", "Content-Type": "application/json"}
    if radio:
        headers["X-Sdrbox-Radio"] = radio
    if token := _token():
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url + path, data=data, method=method, headers=headers)
    # Never through a proxy: the token goes to this address only.
    handlers: list = [urllib.request.ProxyHandler({})]
    if url.startswith("https:"):
        context = ssl.create_default_context(cafile=str(cert) if cert.is_file() else None)
        handlers.append(urllib.request.HTTPSHandler(context=context))
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=40) as answer:
            return answer.status, json.loads(answer.read() or b"{}"), None
    except urllib.error.HTTPError as exc:
        try:
            said = json.loads(exc.read() or b"{}")
            kept = json.loads(exc.headers.get("X-Sdrbox-Kept") or "null")
        except ValueError:
            said, kept = {}, None
        return exc.code, said if isinstance(said, dict) else {}, kept
    except (OSError, ValueError) as exc:
        raise BoxError(f"no dashboard at {url}: {exc}") from None


def add_commands(sub) -> None:
    p = sub.add_parser("plan", help="who gets which radio when, and booking one")
    p.add_argument("--url", default="", help=f"the dashboard (default: port {PORT} on this box)")
    p.set_defaults(func=cmd_show, hours=24.0)
    psub = p.add_subparsers(dest="plan_command")
    show = psub.add_parser("show", help="who has each radio, what is planned, what is in the way")
    show.add_argument("--hours", type=float, default=24.0)
    show.set_defaults(func=cmd_show)
    book = psub.add_parser("book", help="keep a radio for a while")
    run = psub.add_parser("with", help="run a program with a radio, then give the radio back")
    for q in (book, run):
        q.add_argument("radio", help="its name in the stations file")
        q.add_argument("--for", dest="length", default="1h", help="how long, e.g. 90s, 20m, 1h30m")
        q.add_argument("--note", default="", help="what for, as others will see it")
        q.add_argument(
            "--take", action="store_true", help="cut short a run that has the radio already"
        )
    book.add_argument("--at", help="when it begins: HH:MM or a date and time (default: now)")
    book.add_argument("--station", help="start this station (default: a program of your own)")
    book.set_defaults(func=cmd_book)
    run.add_argument("command", nargs="+", metavar="-- COMMAND", help="the program and its options")
    run.set_defaults(func=cmd_with)
    end = psub.add_parser("end", help="end a booking, or call it off")
    end.add_argument("id")
    end.set_defaults(func=cmd_end)


def _ask(args, out, *what, **kw) -> dict | None:
    """The answer, or None after saying what went wrong."""
    if args.url:
        kw["url"] = args.url
    try:
        status, said, kept = ask_box(*what, **kw)
    except BoxError as exc:
        out.write(f"error: {exc}\n")
        return None
    if status == 200:
        return said
    detail = said.get("detail")
    out.write(f"error: {detail if isinstance(detail, str) else f'HTTP {status}'}\n")
    if kept and not kept.get("later"):
        out.write("Add --take to cut it short.\n")
    elif status == 401:
        out.write("Set SDRBOX_TOKEN, or use sudo.\n")
    return None


def _clock(iso: str | None, now: datetime) -> str:
    if not iso:
        return ""
    t = datetime.fromisoformat(iso).astimezone()
    return f"{t:%H:%M}" if t.date() == now.astimezone().date() else f"{t:%a %H:%M}"


def cmd_show(args, out) -> int:
    from .cli import _table

    view = _ask(args, out, "GET", f"{API}?hours={args.hours:g}")
    if view is None:
        return 1
    now = datetime.fromisoformat(view["now"])
    rows = [["RADIO", "NOW", "UNTIL", "THEN", "STARTED BY"]]
    for r in view["radios"]:
        n = r["now"]
        rows.append(
            [r["name"], n["text"], _clock(n["until"], now), n["back_to"] or "", n["by"] or ""]
        )
    _table(rows, out)
    plans = [(r["name"], run) for r in view["radios"] for run in r["runs"]]
    if plans:
        rows = [["START", "END", "RADIO", "WHAT", "STATUS"]]
        for name, run in sorted(plans, key=lambda x: x[1]["start"]):
            what = run["title"] + (f" [booking {run['booking']}]" if run.get("booking") else "")
            status = run["status"] + (f": {run['why']}" if run.get("why") else "")
            times = [_clock(run["start"], now), _clock(run["end"], now)]
            rows.append([*times, name, what, status])
        out.write("\n")
        _table(rows, out)
    for w in view["warnings"]:
        out.write(f"warning: {w['text']}\n")
    return 0


def _begin(text: str | None) -> datetime | None:
    if not text:
        return None
    now = datetime.now()  # the wall clock, so that 08:00 stays 08:00 when the clocks change
    try:
        if len(text) <= 5 and ":" in text:
            t = datetime.strptime(text, "%H:%M")
            at = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
            return (at if at > now else at + timedelta(days=1)).astimezone()
        return datetime.fromisoformat(text).astimezone()
    except (ValueError, OverflowError):
        raise ScheduleError(f"bad time {text!r}: use HH:MM or 2026-12-31T21:00") from None


def _book(args, out, body: dict) -> dict | None:
    try:
        body |= {"radio": args.radio, "minutes": parse_duration(args.length).total_seconds() / 60}
        if (start := _begin(getattr(args, "at", None))) is not None:
            body["start"] = start.isoformat()
    except ScheduleError as exc:
        out.write(f"error: {exc}\n")
        return None
    b = _ask(args, out, "POST", f"{API}/book", body, radio="take" if args.take else "")
    if b is not None:
        for run in b["leaves_out"]:
            at = datetime.fromisoformat(run["start"]).astimezone()
            out.write(f"note: {run['title']} at {at:%a %H:%M} is left out\n")
    return b


def cmd_book(args, out) -> int:
    b = _book(args, out, {"note": args.note, "station": args.station})
    if b is None:
        return 1
    start, end = (datetime.fromisoformat(b[k]).astimezone() for k in ("start", "end"))
    out.write(f"{b['device']} is yours from {start:%a %H:%M} until {end:%a %H:%M}")
    out.write(f" (booking {b['id']}, `sdrbox plan end {b['id']}` ends it)\n")
    if b["status"] == "retrying":
        out.write(f"warning: not yet: {b['reason']}\n")
    return 0


def cmd_end(args, out) -> int:
    b = _ask(args, out, "DELETE", f"{API}/book/{quote(args.id, safe='')}")
    if b is None:
        return 1
    out.write(f"The booking of {b['device']} is over.\n")
    return 0


def cmd_with(args, out) -> int:
    """Book, run, give back: also when the program fails or is interrupted."""
    b = _book(args, out, {"note": args.note or Path(args.command[0]).name})
    if b is None:
        return 1
    try:
        if b["status"] != "running":
            out.write(f"error: {b['device']} is not free: {b['reason']}\n")
            return 1
        out.write(f"{b['device']} is yours for {args.length}\n")
        out.flush()
        try:
            return subprocess.run(
                args.command, timeout=parse_duration(args.length).total_seconds(), check=False
            ).returncode
        except subprocess.TimeoutExpired:
            out.write(f"stopped {args.command[0]}: the {args.length} are over\n")
            return 124
        except OSError as exc:
            out.write(f"error: {exc}\n")
            return 127
        except KeyboardInterrupt:
            return 130
    finally:
        _ask(args, out, "DELETE", f"{API}/book/{b['id']}")
