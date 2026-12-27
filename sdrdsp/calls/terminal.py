"""Test mode and the permanent switch, turned on by a person in a terminal.

What is missing is asked for, one answer after the other, before anything is confirmed.
Then two things are said that a person cannot see from there: which file was written, and
whether the dashboard that runs on this computer reads that one. On Windows every copy of
the program has a folder of its own, so a second copy can switch something on that the
open dashboard never looks at.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path
from urllib.parse import urlsplit

from ..boxpaths import WINDOWS
from . import permit, sound

LAW = """That a call is not encrypted does not make it lawful to listen to. In many countries,
Switzerland among them, listening to company, police or rescue radio is an offence without
the consent of its operator or an order by an authority. The box writes your name and your
reason into every recording. What your country says: docs/regions.md, sdrbox regions."""
NOTHING = "nothing was changed"
WAIT_S = 20  # the dashboard starts a program for its answer
MAX_ANSWER = 4 * 1024 * 1024
OPTIONS = '--who "HB9XYZ" --reason "our own network" --freq 451.2125M'


def say(text: str = "", end: str = "\n") -> None:
    print(text, end=end, file=sys.stderr, flush=True)


def command(what: str, whole: bool = False) -> str:
    """`what` is "switch on", "switch off" or "test start", as it is typed on this system."""
    as_whom = "" if WINDOWS else "sudo " if what.startswith("switch") else "sudo -u sdr "
    return f"{as_whom}sdrdsp calls {what}" + (f" {OPTIONS}" if whole else "")


def _answer(question: str) -> str:
    say(question, end=" ")
    try:
        line = sys.stdin.readline()
    except KeyboardInterrupt:
        line = ""
    if not line:  # Ctrl+C, or the end of the input
        say()
        raise ValueError(NOTHING)
    return line.strip().strip("\"'").strip()


def _until_good(question: str, check: Callable, tries: int = 3):
    for _ in range(tries):
        given = _answer(question)
        try:
            check(given)
            return given
        except ValueError as exc:
            say(f"  {exc}")
    raise ValueError(NOTHING)


def _split(channels: str) -> list[str]:
    return [c.strip() for c in re.split(r"[,;]", channels) if c.strip()]


def _name(given: str) -> None:
    if given.lower() in ("yes", "no"):
        raise ValueError("first the name, the yes comes at the end")
    permit.checked(given, "some reason")


def fill_in(args) -> None:
    """Ask for the name, the reason and the channels where the command names no name or no
    reason. A wrong option is said at once, and not asked again."""
    if args.who and args.reason:
        return
    say()
    if not args.who:
        args.who = _until_good("Who answers for it, name or call sign:", _name)
    if not args.reason:
        args.reason = _until_good(
            "Why listening is allowed there:", lambda t: permit.checked(args.who, t)
        )
    if not args.freq:
        args.freq = _split(
            _until_good(
                "Which channels, such as 451.2125M, 451.4M (leave empty for every channel):",
                lambda t: permit.checked(args.who, args.reason, _split(t)),
            )
        )


def _named(channels: Iterable[float]) -> str:
    return ", ".join(f"{hz / 1e6:.5f} MHz" for hz in channels) or "every channel"


def confirm(grant: permit.Grant) -> None:
    """What the permanent switch will do, and a yes to it."""
    say(
        f"\nThis opens {_named(grant.channels)} outside the amateur bands until you switch it "
        f"off.\nRecordings are kept for {grant.keep_s / permit.DAY_S:.0f} days.\n"
        f"Who answers for it: {grant.who}\nWhy: {grant.reason}"
    )

    def yes(given: str) -> None:
        if given.lower() not in ("", "no", "yes"):
            raise ValueError("type the word yes, or only Enter to change nothing")

    if _until_good("Type yes to go on:", yes).lower() != "yes":
        raise ValueError(NOTHING)


# --- the dashboard on this computer -------------------------------------------------------


def _ask_dashboard(url: str, own: bool) -> dict | None:
    """What /api/calls says there. None: nobody answers. {}: a dashboard that wants a login,
    or an older one. The token goes only to an address that the owner set, or over TLS."""
    from ..txguard import _token, _urlopen

    request = urllib.request.Request(url.rstrip("/") + "/api/calls")
    if (own or url.startswith("https:")) and (token := _token()):
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with _urlopen(request, WAIT_S) as answer:
            said = json.loads(answer.read(MAX_ANSWER))
    except urllib.error.HTTPError:
        return {}
    except (OSError, ValueError, http.client.HTTPException):
        return None
    return said if isinstance(said, dict) else {}


def dashboard() -> tuple[str, dict]:
    """The dashboard that runs on this computer: its address, and what it says."""
    from ..inventions.live import DEFAULT_SDRBOX

    own = os.environ.get("SDRBOX_URL")
    if own and urlsplit(own).hostname not in ("127.0.0.1", "localhost", "::1"):
        return "", {}
    plain = DEFAULT_SDRBOX.replace("https:", "http:")
    usual = [plain, DEFAULT_SDRBOX] if WINDOWS else [DEFAULT_SDRBOX, plain]
    for url in [own] if own else usual:
        if (said := _ask_dashboard(url, bool(own))) is not None:
            return url, said
    return "", {}


def _same(a: str, b: Path) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def who_reads_it() -> tuple[bool | None, str]:
    """Whether the dashboard that runs now reads this copy's switches, and a line about it."""
    url, said = dashboard()
    allowed = said.get("allowed")
    theirs = allowed.get("switch_file") if isinstance(allowed, dict) else None
    if said.get("demo"):
        return False, f"The dashboard on {url} runs with made-up radios and reads no switch."
    if isinstance(theirs, str) and theirs.isprintable():
        if _same(theirs, permit.switch_file()):
            return True, f"The dashboard on {url} reads it."
        way = said.get("terminal")
        there = way.get("open") if isinstance(way, dict) else None
        text = f"The dashboard on {url} does NOT read it. It looks in {theirs}"
        if WINDOWS and isinstance(there, str) and there.isprintable():
            text += f"\nTo switch it on there: {there}, and type the command in that window."
        return False, text
    if not url and WINDOWS:
        return None, "No dashboard runs now. One that is started from the same folder reads it."
    return None, ""


# --- both switches ------------------------------------------------------------------------


def turn_on(args, person: bool) -> None:
    """`calls switch on` and `calls test start`. person: somebody typed it, so that notes and
    questions reach them. The dashboard's own request for test mode is none."""
    for_good = args.calls_cmd == "switch"
    what = "switch on" if for_good else "test start"
    path = permit.switch_file() if for_good else permit.test_file()
    asks = person and sys.stdin.isatty() and sys.stderr.isatty()
    if person and not permit.writable(path):
        raise ValueError(f"you may not write {path}. Type: {command(what)}")
    if person:
        say(LAW)
    try:
        if asks:
            fill_in(args)
        permit.checked(args.who, args.reason, args.freq or ())
    except permit.NotAllowed:
        if person:
            say(f"\nThe whole command, for example:\n  {command(what, whole=True)}")
        raise
    reads, note = who_reads_it() if person else (None, "")
    if for_good:
        grant, _ = permit.drafted(args.who, args.reason, args.freq or (), args.keep_days)
        if not args.yes:
            if not asks:
                raise ValueError("read the note above, then run this again with --yes")
            if reads is False:
                say(f"\n{note}")
            confirm(grant)
        permit.switch_on(args.who, args.reason, args.freq or (), args.keep_days)
        done = "The permanent switch is on"
    else:
        permit.start_test(args.who, args.reason, args.hours, args.freq or ())
        done = f"Test mode is on for {args.hours:g} hours"
    if person:
        say(f"\n{done}. It is in {path}")
        for line in (note, sound.missing(sound.PROGRAMS)):
            if line:
                say(line[0].upper() + line[1:])
        say()


def turn_off(args, person: bool) -> None:
    """`calls switch off` and `calls test stop`."""
    for_good = args.calls_cmd == "switch"
    path = permit.switch_file() if for_good else permit.test_file()
    was_on = path.exists()
    if person and was_on and not permit.writable(path):
        what = "switch off" if for_good else "test stop"
        raise ValueError(f"you may not delete {path}. Type: {command(what)}")
    (permit.switch_off if for_good else permit.stop_test)()
    if person:
        name = "The permanent switch" if for_good else "Test mode"
        say(f"{name} is off now." if was_on else f"{name} was not on here: there is no {path}")
        reads, note = who_reads_it()
        if reads is False:
            say(note)
