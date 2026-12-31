"""People who share a box: names, passwords and roles for the dashboard.

A box without accounts works as it always has: one token opens everything. With the
first account people log in by name, and each of them may do what their role says
(access.py has the list). The token still opens everything, for programs and for
whoever lost a password, except the transmitter: that needs a person.

    sudo sdrbox user add anna --role operator     prints a password for the first login
    sudo sdrbox user list
    sudo sdrbox user role anna admin
    sudo sdrbox user password anna                a new password for the first login
    sudo sdrbox user off anna                     no login any more, until `on`
    sudo sdrbox user remove anna
    sudo sdrbox user transmit anna --callsign HB9XYZ      and --revoke

Two files, because they have different owners:

- /var/lib/sdrbox/accounts.json belongs to the dashboard, which adds people and takes
  new passwords. Only its hashes are in there (scrypt, one salt each).
- /etc/sdrbox/transmitters.json says who may transmit, by the account's own number, and
  only root writes there. So nobody can give that right to themselves in a browser, and a
  new "anna" does not inherit it from an old one.

Both are read again when they change: a change counts at once, without a restart. When
the accounts cannot be read, nobody logs in by name and nobody transmits. The token
still works then.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
import tempfile
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import fileio, userdata
from .paths import native

log = logging.getLogger(__name__)

KEPT = "accounts.json"
TRANSMITTERS = native("/etc/sdrbox/transmitters.json")
ROLES = {
    "viewer": "looks, and starts nothing",
    "operator": "starts and stops stations, books radios, records",
    "admin": "also changes stations and settings, and adds people",
}
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")
MAX_PEOPLE = 200
MAX_FILE_BYTES = 1 << 20
LOCK_WAIT_S = 10.0  # for another program that changes the accounts just now
MAX_LOG = 200  # changes of accounts that are kept
MIN_PASSWORD, MAX_PASSWORD = 10, 200
SESSION_MAX_AGE = 30 * 86400
SESSION_CLOCK_SKEW = 300
SESSION_PREFIX = "p"  # a person's cookie; the token's starts with a number

# scrypt as in OWASP's password storage list: 32 MiB for each check, and enough rounds
# to make up for not taking more. A Raspberry Pi has to do this next to its decoders.
SCRYPT_LOG_N, SCRYPT_R, SCRYPT_P = 15, 8, 3
MAX_SCRYPT = (17, 8, 5)  # what a file may ask for
CHECKS_AT_ONCE = 2

# Wrong passwords from one address: some are free, then each one costs more waiting.
FREE_FAILURES = 5
LONGEST_WAIT = 60.0
MAX_ADDRESSES = 1000


class AccountError(Exception):
    """What was asked cannot be done, in words for a person."""


class TooManyTries(AccountError):
    def __init__(self, wait: float):
        super().__init__("too many wrong passwords, wait a moment")
        self.wait = wait


@dataclass(frozen=True)
class Person:
    """Who is asking. The holder of the token and an open dashboard are one, too."""

    name: str = ""
    role: str = "admin"
    id: str = ""  # empty: not an account
    fresh: bool = False  # has to choose a password first
    everything: bool = False  # a box without accounts: also the transmitter

    @property
    def account(self) -> bool:
        return bool(self.id)


OPEN = Person(everything=True)  # nobody has to log in, or the token of a box without accounts
TOKEN = Person()  # the token, on a box with accounts


# -- passwords -------------------------------------------------------------------------------


def _bytes(password: str) -> bytes:
    # The same letters typed on another keyboard can be other code points.
    return unicodedata.normalize("NFC", password).encode("utf-8", "surrogatepass")


def _scrypt(password: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
    n = 1 << log_n
    return hashlib.scrypt(
        _bytes(password), salt=salt, n=n, r=r, p=p, maxmem=128 * r * (n + p + 2), dklen=32
    )


def hashed(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, SCRYPT_LOG_N, SCRYPT_R, SCRYPT_P)
    parts = (base64.b64encode(x).decode() for x in (salt, digest))
    return "$".join(["scrypt", f"{SCRYPT_LOG_N}", f"{SCRYPT_R}", f"{SCRYPT_P}", *parts])


def fits(password: str, kept: str) -> bool:
    """Is this the password behind the hash `kept`?"""
    try:
        kind, *numbers, salt, digest = kept.split("$")
        log_n, r, p = (int(x) for x in numbers)
        if kind != "scrypt" or not all(
            1 <= x <= most for x, most in zip((log_n, r, p), MAX_SCRYPT, strict=True)
        ):
            return False
        wanted = base64.b64decode(digest, validate=True)
        got = _scrypt(password, base64.b64decode(salt, validate=True), log_n, r, p)
    except (ValueError, TypeError, OSError, MemoryError):
        return False
    return hmac.compare_digest(got, wanted)


def refusal(password: Any, name: str = "") -> str:
    """Why this is no password to keep; empty when it is one."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        return f"The password needs at least {MIN_PASSWORD} characters."
    if len(password) > MAX_PASSWORD:
        return f"The password has more than {MAX_PASSWORD} characters."
    if len(set(password)) < 4 or (name and name in password.lower() and len(password) < 16):
        return "This password is too easy to guess."
    return ""


def first_password() -> str:
    """One that can be read out: groups of letters and digits that look like no other."""
    letters = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(letters) for _ in range(4)) for _ in range(4))


def clean_name(name: Any) -> str:
    name = str(name if name is not None else "").strip().lower()
    if not NAME.fullmatch(name):
        raise AccountError(
            "A name has up to 32 small letters without accents, digits, dots, - and _, "
            "and starts with a letter or digit."
        )
    return name


def clean_role(role: Any) -> str:
    if role not in ROLES:
        raise AccountError(f"The role is one of: {', '.join(ROLES)}.")
    return str(role)


# -- slowing down guesses ----------------------------------------------------------------------


class Tries:
    """Wrong passwords per address. Each try counts before it is looked at, so that many
    at the same moment get no further than one after the other."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._seen: OrderedDict[str, tuple[int, float]] = OrderedDict()  # failures, free at

    def begin(self, address: str) -> None:
        now = self.clock()
        with self._lock:
            failed, free_at = self._seen.pop(address, (0, 0.0))
            if now < free_at:
                self._seen[address] = (failed, free_at)
                raise TooManyTries(free_at - now)
            if now - free_at > 3600:
                failed = 0
            failed += 1
            over = failed - FREE_FAILURES
            wait = min(LONGEST_WAIT, 2.0 ** min(over, 10)) if over >= 0 else 0.0
            self._seen[address] = (failed, now + wait)
            while len(self._seen) > MAX_ADDRESSES:
                self._seen.popitem(last=False)

    def right(self, address: str) -> None:
        with self._lock:
            self._seen.pop(address, None)


# -- the accounts ---------------------------------------------------------------------------------


def _stamp(path: Path) -> tuple | None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read_regular(path: Path) -> bytes:
    from .tdoa import _read_regular_file

    # Windows does not open a file at the moment another program replaces it.
    return fileio.patiently(lambda: _read_regular_file(path, MAX_FILE_BYTES))


@contextlib.contextmanager
def _alone(fd: int) -> Iterator[None]:
    """Hold an open file for this program alone. OSError when it stays taken on Windows."""
    try:
        import fcntl
    except ImportError:
        import msvcrt

        end = time.monotonic() + LOCK_WAIT_S
        while True:
            try:  # one byte is enough; it may lie past the end of the file
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.02)
        try:
            yield
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX)  # until the file is closed
        yield


def _whole(raw: bytes) -> dict:
    """The accounts file, or ValueError when a part of it is not what it should be."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("not an accounts file of this version")
    if not isinstance(data.get("key"), str) or len(data["key"]) < 32:
        raise ValueError("no key for the logins")
    rows = data.get("accounts")
    if not isinstance(rows, list) or len(rows) > MAX_PEOPLE:
        raise ValueError("no list of accounts")
    seen: set[str] = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("id"), str)
            or not row["id"]
            or not isinstance(row.get("name"), str)
            or not NAME.fullmatch(row["name"])
            or row.get("role") not in ROLES
            or not isinstance(row.get("password"), str)
            or type(row.get("stamp")) is not int
            or type(row.get("off")) is not bool
            or type(row.get("fresh")) is not bool
        ):
            raise ValueError("an account is not complete")
        if {row["id"], row["name"]} & seen:
            raise ValueError("an account is there twice")
        seen |= {row["id"], row["name"]}
    data["log"] = data["log"][-MAX_LOG:] if isinstance(data.get("log"), list) else []
    return data


class Accounts:
    """The two files. `problem` says why the accounts cannot be read."""

    def __init__(
        self,
        path: Path | str,
        transmitters: Path | str = TRANSMITTERS,
        clock: Callable[[], float] = time.time,
    ):
        self.path, self.transmitters = Path(path), Path(transmitters)
        self.clock = clock
        self.tries = Tries()
        self.problem = ""
        self._lock = threading.RLock()
        self._checks = threading.BoundedSemaphore(CHECKS_AT_ONCE)
        self._seen: tuple | None = None
        self._data: dict | None = None
        self._tx_seen: tuple | None = None
        self._tx: dict[str, str] = {}
        self._nobody = ""

    # -- reading --------------------------------------------------------------
    def _load(self) -> dict | None:
        """None: no accounts, or none that can be read (then `problem` says so)."""
        with self._lock:
            try:
                seen = _stamp(self.path)
                if seen is None:
                    self._seen, self._data, self.problem = None, None, ""
                elif seen != self._seen:
                    self._data = _whole(_read_regular(self.path))
                    self._seen, self.problem = seen, ""
            except FileNotFoundError:  # just replaced or removed: the next question sees it
                self._seen = None
            except (OSError, ValueError) as exc:
                # Not the older ones from memory: somebody may just have been removed.
                self._seen, self._data = None, None
                problem = f"the accounts cannot be read ({self.path}: {exc})"
                if problem != self.problem:
                    log.error("%s: only the token opens the dashboard", problem)
                self.problem = problem
            return self._data

    def rows(self) -> list[dict]:
        return list((self._load() or {}).get("accounts") or [])

    @property
    def active(self) -> bool:
        """Do people have accounts here? Also when the file is there and damaged."""
        return bool(self.rows()) or bool(self.problem)

    def _row(self, key: str, value: str) -> dict | None:
        return next((r for r in self.rows() if r[key] == value), None)

    def person(self, ident: str) -> Person | None:
        row = self._row("id", ident)
        if row is None or row["off"]:
            return None
        return Person(row["name"], row["role"], row["id"], row["fresh"])

    def callsign(self, ident: str) -> str | None:
        """The call sign of a person who may transmit, or None."""
        if not ident or self.person(ident) is None:
            return None
        return self._grants().get(ident)

    def _grants(self) -> dict[str, str]:
        with self._lock:
            try:
                seen = _stamp(self.transmitters)
                if seen is None:
                    self._tx, self._tx_seen = {}, None
                elif seen != self._tx_seen:
                    raw = json.loads(_read_regular(self.transmitters).decode("utf-8"))
                    if not isinstance(raw, dict):
                        raise ValueError("not a list of people")
                    self._tx = {
                        k: v for k, v in raw.items() if isinstance(v, str) and 3 <= len(v) <= 20
                    }
                    self._tx_seen = seen
            except (OSError, ValueError, RecursionError) as exc:
                if self._tx_seen is not None or self._tx:
                    log.error("%s: nobody transmits (%s)", self.transmitters, exc)
                self._tx, self._tx_seen = {}, None
            return dict(self._tx)

    # -- logging in -------------------------------------------------------------
    def _right(self, password: str, kept: str) -> bool:
        with self._checks:
            return fits(password, kept)

    def log_in(self, name: Any, password: Any, address: str = "") -> Person | None:
        """The person with this name and password. Takes a while, on purpose, and as long
        for a name that does not exist."""
        self.tries.begin(address)
        name = name.strip().lower() if isinstance(name, str) else ""
        password = password if isinstance(password, str) else ""
        password = password if len(password) <= MAX_PASSWORD else ""
        row = self._row("name", name)
        if not self._nobody:
            with self._checks:
                self._nobody = hashed(secrets.token_hex(16))
        right = self._right(password, row["password"] if row else self._nobody)
        if not right or row is None or row["off"]:
            return None
        self.tries.right(address)
        return self.person(row["id"])

    def session(self, person: Person, now: float | None = None) -> str:
        """The cookie of a login: who, when, and a signature. It ends with the password."""
        data, row = self._load(), self._row("id", person.id)
        if data is None or row is None:
            raise AccountError("this account is gone")
        issued = int(time.time() if now is None else now)
        body = f"{SESSION_PREFIX}.{row['id']}.{row['stamp']}.{issued}"
        return f"{body}.{self._sign(data['key'], body)}"

    @staticmethod
    def _sign(key: str, body: str) -> str:
        return hmac.new(key.encode(), b"sdrbox-person:" + body.encode(), hashlib.sha256).hexdigest()

    def whose(self, cookie: str, now: float | None = None) -> Person | None:
        """The person behind a cookie, as the account is now."""
        data = self._load()
        if data is None or len(cookie) > 300 or not cookie.isascii():
            return None
        body, _, signature = cookie.rpartition(".")
        parts = body.split(".")
        if len(parts) != 4 or parts[0] != SESSION_PREFIX:
            return None
        if not hmac.compare_digest(signature, self._sign(data["key"], body)):
            return None
        _, ident, stamp, issued = parts
        age = int(time.time() if now is None else now) - int(issued)
        row = self._row("id", ident)
        if row is None or str(row["stamp"]) != stamp:
            return None
        if not -SESSION_CLOCK_SKEW <= age <= SESSION_MAX_AGE:
            return None
        return self.person(ident)

    # -- changing -----------------------------------------------------------------
    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """One writer at a time, also between the dashboard and a command."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(self.path.with_suffix(".lock"), flags, 0o600)
            try:
                self._to_the_folders_owner(fd)
                with _alone(fd):
                    yield
            finally:
                os.close(fd)

    def _to_the_folders_owner(self, fd: int) -> None:
        """A command runs as root, and the dashboard must read and write the file."""
        if hasattr(os, "fchown") and os.geteuid() == 0:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise AccountError(f"{self.path.parent}: a file there is not what it should be")
            folder = self.path.parent.stat()
            os.fchown(fd, folder.st_uid, folder.st_gid)

    @contextlib.contextmanager
    def _edit(self, what: str, name: str, by: str) -> Iterator[dict]:
        """Read, change and write back. A file that cannot be read stays as it is."""
        try:
            with self._locked():
                data = self._load()
                if self.problem:
                    raise AccountError(f"{self.problem}. It stays as it is: repair or remove it")
                data = json.loads(json.dumps(data)) if data else self._new()
                yield data
                entry = {"time": round(self.clock()), "what": what, "name": name, "by": by[:80]}
                data["log"] = [*data["log"], entry][-MAX_LOG:]
                self._write(data)
        except OSError as exc:
            raise AccountError(f"cannot write {self.path}: {exc.strerror or exc}") from None

    @staticmethod
    def _new() -> dict:
        return {"version": 1, "key": secrets.token_hex(32), "accounts": [], "log": []}

    def _write(self, data: dict) -> None:
        text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix="." + self.path.name)  # 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                self._to_the_folders_owner(f.fileno())
            fileio.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        self._seen = None

    @staticmethod
    def _find(data: dict, name: str) -> dict:
        for row in data["accounts"]:
            if row["name"] == name:
                return row
        raise AccountError(f"there is no account {name!r}")

    def add(self, name: Any, role: Any, by: str = "") -> str:
        """A new account. Returns the password for the first login."""
        name, role, password = clean_name(name), clean_role(role), first_password()
        kept = hashed(password)
        with self._edit(f"added as {role}", name, by) as data:
            if any(r["name"] == name for r in data["accounts"]):
                raise AccountError(f"there is an account {name!r} already")
            if len(data["accounts"]) >= MAX_PEOPLE:
                raise AccountError(f"{MAX_PEOPLE} accounts are the most")
            data["accounts"].append(
                {
                    "id": secrets.token_hex(8),
                    "name": name,
                    "role": role,
                    "password": kept,
                    "stamp": 1,
                    "off": False,
                    "fresh": True,
                    "added": round(self.clock()),
                }
            )
        return password

    def set_role(self, name: Any, role: Any, by: str = "") -> None:
        name, role = clean_name(name), clean_role(role)
        with self._edit(f"is now {role}", name, by) as data:
            self._find(data, name)["role"] = role

    def set_off(self, name: Any, off: bool, by: str = "") -> None:
        name = clean_name(name)
        with self._edit("switched off" if off else "switched on", name, by) as data:
            row = self._find(data, name)
            row["off"] = bool(off)
            row["stamp"] += 1  # what was open before stays closed when it is on again

    def new_password(self, name: Any, by: str = "", *, transmitter: bool = True) -> str:
        """For somebody who forgot theirs. Returns one for the first login.

        transmitter: whether that may be somebody with the right to transmit. Whoever gets
        to see this password can log in as them, so it goes on the box, like the right."""
        name, password = clean_name(name), first_password()
        kept = hashed(password)
        with self._edit("got a new password", name, by) as data:
            row = self._find(data, name)
            if not transmitter and row["id"] in self._grants():
                raise AccountError(
                    f"{name} may transmit, so a new password is made on the box itself: "
                    f"sudo sdrbox user password {name}"
                )
            row.update(password=kept, fresh=True, stamp=row["stamp"] + 1)
        return password

    def choose_password(self, person: Person, old: Any, new: Any, address: str = "") -> Person:
        """A person's own new password. All their other logins end with it."""
        if why := refusal(new, person.name):
            raise AccountError(why)
        if self.log_in(person.name, old, address) is None:
            raise AccountError("The present password is not right.")
        if new == old:
            raise AccountError("This is the password you have now.")
        kept = hashed(new)
        with self._edit("chose a password", person.name, person.name) as data:
            row = self._find(data, person.name)
            if row["id"] != person.id:
                raise AccountError("this account is gone")
            row.update(password=kept, fresh=False, stamp=row["stamp"] + 1)
        return self.person(person.id) or person

    def remove(self, name: Any, by: str = "", *, last: bool = True) -> None:
        """last: whether the last account may go. Without any, the token transmits again,
        so that is for the person at the box (`sudo sdrbox user remove`)."""
        name = clean_name(name)
        with self._edit("removed", name, by) as data:
            row = self._find(data, name)
            if not last and len(data["accounts"]) == 1:
                raise AccountError(
                    "This is the last account. Without one the box goes back to its token, so "
                    f"it goes on the box itself: sudo sdrbox user remove {name}"
                )
            data["accounts"].remove(row)

    def set_transmit(self, name: Any, callsign: str | None, out: Any, by: str = "") -> int:
        """Who may transmit, with their own call sign; None takes the right away.
        For the command on the box: only root can write that file there."""
        from . import callsigns
        from .cli import write_secret

        name = clean_name(name)
        row = self._row("name", name)
        if row is None:
            raise AccountError(self.problem or f"there is no account {name!r}")
        grants = self._grants()
        if callsign is None:
            grants.pop(row["id"], None)
        else:
            call = callsign.strip().upper()
            if not callsigns.is_ham(call):
                raise AccountError(f"{callsign!r} does not look like an amateur call sign")
            grants[row["id"]] = call
        known = {r["id"] for r in self.rows()}
        text = json.dumps({k: v for k, v in sorted(grants.items()) if k in known})
        if code := write_secret(self.transmitters, text, out):
            return code
        self._tx_seen = None
        what = "may not transmit any more" if callsign is None else f"may transmit as {call}"
        with self._edit(what, name, by):
            pass
        return 0

    # -- for the pages ---------------------------------------------------------------
    def view(self) -> dict:
        """The people, without anything that belongs to their logins."""
        data = self._load() or {}
        may = self._grants()
        return {
            "problem": self.problem,
            "roles": ROLES,
            "people": [
                {
                    "name": r["name"],
                    "role": r["role"],
                    "off": r["off"],
                    "fresh": r["fresh"],
                    "added": r.get("added"),
                    "transmits": may.get(r["id"]),
                }
                for r in sorted(data.get("accounts") or [], key=lambda r: r["name"])
            ],
            "log": [e for e in reversed(data.get("log") or []) if isinstance(e, dict)][:20],
        }


def default_file() -> Path:
    """The dashboard's accounts. When the box has a file, always that one: another, empty
    one in somebody's home folder would open what the first one closes."""
    path = userdata.STATE / KEPT
    try:
        there = os.path.lexists(path)
    except OSError:
        there = True
    return path if there else userdata.default_file(KEPT)


# -- the command -------------------------------------------------------------------------------------


def _by() -> str:
    import getpass

    user = os.environ.get("SUDO_USER")
    if not user:
        with contextlib.suppress(Exception):  # no such user in the system's list
            user = getpass.getuser()
    return f"{user or 'somebody'} on the box"


def _list(accounts: Accounts, out: Any) -> int:
    seen = accounts.view()
    if seen["problem"]:
        out.write(f"error: {seen['problem']}\n")
        return 1
    if not seen["people"]:
        out.write(
            "No accounts: the dashboard's token opens everything.\n"
            "Add the first person with `sudo sdrbox user add <name> --role admin`.\n"
        )
        return 0
    width = max(len(p["name"]) for p in seen["people"])
    for p in seen["people"]:
        more = []
        if p["transmits"]:
            more.append(f"transmits as {p['transmits']}")
        if p["off"]:
            more.append("switched off")
        elif p["fresh"]:
            more.append("has not chosen a password yet")
        out.write(f"  {p['name']:{width}}  {p['role']:8}  {', '.join(more)}".rstrip() + "\n")
    return 0


def cmd_user(args: Any, out: Any) -> int:
    path = args.accounts_file or userdata.box_file(KEPT)
    accounts = Accounts(path, args.transmitters_file or TRANSMITTERS)
    by, name = _by(), getattr(args, "name", None)
    try:
        if args.action == "list":
            return _list(accounts, out)
        if args.action in ("add", "password"):
            first = args.action == "add" and not accounts.active
            password = (
                accounts.add(name, args.role, by)
                if args.action == "add"
                else accounts.new_password(name, by)
            )
            out.write(
                f"Password for the first login of {clean_name(name)}: {password}\n"
                "It is shown only now. The dashboard asks for one of their own at that login.\n"
            )
            if first:
                out.write(
                    "People now log in by name. The token still opens everything except the "
                    "transmitter:\nthat needs `sudo sdrbox user transmit <name> --callsign "
                    "<their call sign>`.\n"
                )
            return 0
        if args.action == "role":
            accounts.set_role(name, args.role, by)
            out.write(f"{clean_name(name)} is now {args.role}: {ROLES[args.role]}.\n")
        elif args.action in ("off", "on"):
            accounts.set_off(name, args.action == "off", by)
            out.write(f"{clean_name(name)} is switched {args.action}.\n")
        elif args.action == "remove":
            accounts.remove(name, by)
            out.write(f"{clean_name(name)} is removed.\n")
            if not accounts.active:
                out.write("No accounts are left: the token opens everything again.\n")
        elif args.action == "transmit":
            if bool(args.callsign) == args.revoke:
                out.write("error: say --callsign <their call sign>, or --revoke\n")
                return 2
            code = accounts.set_transmit(name, None if args.revoke else args.callsign, out, by)
            if code:
                return code
            if args.revoke:
                out.write(f"{clean_name(name)} may not transmit any more. This counts at once.\n")
            else:
                out.write(
                    f"{clean_name(name)} may transmit, with this station's call sign on the air "
                    f"and {args.callsign.strip().upper()} in the log.\n"
                    "sdrbox cannot check a licence: you say that they hold one.\n"
                )
                person = next(r for r in accounts.rows() if r["name"] == clean_name(name))
                if person["fresh"]:
                    out.write(
                        "note: they have not chosen a password of their own yet. Whoever made "
                        "the account\nknows the first one, and could log in with it.\n"
                    )
    except AccountError as exc:
        out.write(f"error: {exc}\n")
        return 1
    return 0


def make_extension(args: Any, config: Any, manager: Any) -> Any:
    accounts = getattr(args, "accounts", None)
    if accounts is None:  # the demo without a file, a test
        return None
    from .extensions import Extension

    class People(Extension):
        name = "people"
        script = "people.js"
        page = "system"

        def routes(self, app: Any) -> None:
            from fastapi import Body, HTTPException

            from . import access

            def by() -> str:
                return access.asking().name or "the dashboard's token"

            def view(**more: Any) -> dict:
                # Without a login nobody could be told apart from the others.
                login = getattr(app.state, "login_required", False) or accounts.active
                return {**accounts.view(), "login": login, **more}

            def answer(work: Callable[[], Any]) -> Any:
                if not getattr(app.state, "login_required", False) and not accounts.active:
                    raise HTTPException(
                        409,
                        "This dashboard has no login. Make a token first: `sudo sdrbox token`, "
                        "then restart sdrbox.",
                    )
                try:
                    return work()
                except AccountError as exc:
                    raise HTTPException(422, str(exc)) from None

            @app.get("/api/people")
            def people():
                return view()

            @app.post("/api/people")
            def add(name: str = Body(max_length=64), role: str = Body(max_length=20)):
                password = answer(lambda: accounts.add(name, role, by()))
                return view(password=password, name=clean_name(name))

            @app.post("/api/people/{name}/{what}")
            def change(name: str, what: str, role: str = Body("", max_length=20, embed=True)):
                if what == "role":
                    answer(lambda: accounts.set_role(name, role, by()))
                elif what in ("off", "on"):
                    answer(lambda: accounts.set_off(name, what == "off", by()))
                elif what == "password":
                    password = answer(lambda: accounts.new_password(name, by(), transmitter=False))
                    return view(password=password, name=clean_name(name))
                else:
                    raise HTTPException(404, "role, password, off or on")
                return view()

            @app.delete("/api/people/{name}")
            def remove(name: str):
                answer(lambda: accounts.remove(name, by(), last=False))
                return view()

    return People()


def add_serve_args(parser: Any) -> None:
    parser.add_argument(
        "--accounts-file",
        help="who may log in by name (default /var/lib/sdrbox/accounts.json; `sdrbox user`)",
    )
    parser.add_argument(
        "--transmitters-file",
        help="who of them may transmit (default /etc/sdrbox/transmitters.json)",
    )


def of_args(args: Any) -> Accounts | None:
    """The accounts for `sdrbox serve`. The demo has none unless it is told a file."""
    given = getattr(args, "accounts_file", None)
    if not given and getattr(args, "simulate", None) is not None:
        return None
    return Accounts(
        given or default_file(), getattr(args, "transmitters_file", None) or TRANSMITTERS
    )


def add_commands(sub: Any) -> None:
    p = sub.add_parser("user", help="people who log in to the dashboard by name, and their roles")
    p.add_argument("--accounts-file", help="default /var/lib/sdrbox/accounts.json")
    p.add_argument("--transmitters-file", help="default /etc/sdrbox/transmitters.json")
    does = p.add_subparsers(dest="action", required=True)
    does.add_parser("list", help="who has an account")
    roles = "; ".join(f"{k}: {v}" for k, v in ROLES.items())
    for action, about in (
        ("add", "a new account; prints a password for the first login"),
        ("role", "give somebody another role"),
        ("password", "a new password for the first login"),
        ("off", "no login any more, until `on`"),
        ("on", "the opposite of `off`"),
        ("remove", "remove an account"),
        ("transmit", "let a licensed person transmit, or not any more"),
    ):
        one = does.add_parser(action, help=about)
        one.add_argument("name")
        if action == "add":
            one.add_argument("--role", choices=list(ROLES), default="viewer", help=roles)
        elif action == "role":
            one.add_argument("role", choices=list(ROLES), help=roles)
        elif action == "transmit":
            one.add_argument("--callsign", help="their own call sign, for the transmit log")
            one.add_argument("--revoke", action="store_true", help="take the right away")
    p.set_defaults(func=cmd_user)
