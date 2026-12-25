"""Count Airspy timeout and USB log messages in one measured interval (#115)."""

import argparse
import bisect
import json
import os
import re
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdrbox" / "src"))

from sdrbox.fileio import open_readonly_shared

MAX_BYTES = 16 * 1024 * 1024  # each of two logs and one optional marker file
MAX_LINE = 16 * 1024
MAX_EVENTS = 20_000
MAX_LINES = 200_000
TIMEOUT = re.compile(rb"\breadStream\s+timeout\b", re.I)
# What OpenWebRX+ itself logs about a radio. All but the first need its detailed
# log (log_level = DEBUG).
OWN = {
    "source_start": re.compile(rb" - Started sdr source: "),
    "profile": re.compile(rb' - activating profile "'),
    "sample_rate": re.compile(rb"control socket: samp_rate changed to "),
    "frequency": re.compile(rb"control socket: center_freq changed to "),
}
STARTUP = re.compile(rb"device descriptor read|not accepting address|unable to enumerate", re.I)


class InputError(ValueError):
    """A fixed message safe to show without echoing the log."""


def stamp(token):
    """Accept Docker RFC3339Nano and journalctl short-iso-precise, never local time."""
    try:
        value = datetime.fromisoformat(token)
        if value.tzinfo is not None:
            return value.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    raise InputError("expected an ISO timestamp with a timezone")


def lines(path):
    path = Path(path)
    if os.name == "nt":
        # Reject UNC and device namespaces, reserved names and alternate
        # data streams before inspecting the file.
        reserved = (
            os.path.isreserved(path) if hasattr(os.path, "isreserved") else path.is_reserved()
        )
        if path.drive.startswith("\\\\") or ":" in str(path)[len(path.drive) :] or reserved:
            raise InputError("expected a local log file")
    before = path.lstat()
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_size > MAX_BYTES
        or getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise InputError("expected a regular file up to 16 MiB")
    # The shared reader uses nonblocking, no-follow opens on Unix and opens
    # the reparse point itself on Windows. Pin the inspected file before reading.
    with os.fdopen(open_readonly_shared(path), "rb") as source:
        info = os.fstat(source.fileno())
        if (
            not os.path.samestat(before, info)
            or not stat.S_ISREG(info.st_mode)
            or info.st_size > MAX_BYTES
        ):
            raise InputError("expected a regular file up to 16 MiB")
        remaining = MAX_BYTES
        while row := source.readline(MAX_LINE + 1):
            remaining -= len(row)
            if len(row) > MAX_LINE or remaining < 0:
                raise InputError("log exceeds 16 KiB per line or 16 MiB per file")
            yield row.split(maxsplit=1)


def report(args):
    if not 1 <= args.seconds <= 86400 or not 1 <= args.window <= 120:
        raise InputError("duration must be 1–86400 s and comparison window 1–120 s")
    if len(args.port) > 64 or not re.fullmatch(r"[0-9]+-[0-9]+(?:\.[0-9]+)*", args.port):
        raise InputError("expected a USB port such as 1-4 or 1-4.2")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", args.device):
        raise InputError("invalid sdrbox device name")
    stream = re.compile(rb"\bowrx\.source\.sdrbox-" + args.device.encode() + rb"(?=[\s:]|$)")
    # Linux uses both "usb 1-4:" and "usb usb1-port4:" for a direct connection.
    bus, route = args.port.split("-")
    hub, _, port = route.rpartition(".")
    parent = f"{bus}-{hub}" if hub else f"usb{bus}"
    names = (args.port, f"{parent}-port{port}")
    usb = re.compile(rb"\busb (?:" + b"|".join(re.escape(n.encode()) for n in names) + rb"):")
    start = stamp(args.start)
    end = start + timedelta(seconds=args.seconds)
    gap = timedelta(seconds=args.window)
    events = {k: [] for k in ("timeout", "disconnect", "enumeration_error", "profile", "restart")}
    own = {k: [] for k in OWN}
    detailed = False
    rows = {}
    total = 0
    count = 0
    for source, path in (
        ("stream", args.stream),
        ("kernel", args.kernel),
        ("markers", args.markers),
    ):
        if path is None:
            continue
        rows[source] = 0
        for fields in lines(path):
            total += 1
            if total > MAX_LINES:
                raise InputError("more than 200000 log lines")
            if not fields:
                continue
            when = stamp(fields[0].decode("ascii"))
            if len(fields) != 2:
                if source == "markers":
                    raise InputError("expected a timestamp and marker")
                continue  # Docker also timestamps empty log lines.
            if not start <= when < end:
                continue
            message = fields[1]
            kind = None
            if source == "stream":
                if args.source == "openwebrx" and not stream.search(message):
                    continue
                if TIMEOUT.search(message):
                    kind = "timeout"
                elif args.source == "openwebrx":
                    detailed = detailed or b" - DEBUG - " in message
                    for key, pattern in OWN.items():
                        if pattern.search(message):
                            own[key].append(when)
                            count += 1
            elif source == "kernel":
                if not usb.search(message):
                    continue
                if b"USB disconnect" in message:
                    kind = "disconnect"
                elif STARTUP.search(message):
                    kind = "enumeration_error"
            else:
                kind = message.strip().decode("ascii")
                if kind not in ("profile", "restart"):
                    raise InputError("markers must be profile or restart")
            rows[source] += 1
            if kind:
                count += 1
                events[kind].append(when)
            if count > MAX_EVENTS:
                raise InputError("more than 20000 events")

    def near(items, future):
        """The timeouts with one of `items` in the window before them, or `future` after."""
        items = sorted(items)
        return {
            i
            for i, t in enumerate(events["timeout"])
            if bisect.bisect_left(items, t - gap) < bisect.bisect_right(items, t + future)
        }

    # Count each timeout at most once per category, even amid retries.
    counts = {}
    for key, items in events.items():
        if key == "timeout":
            continue
        if key in ("profile", "restart") and not args.markers:
            counts[key] = None
            continue
        future = gap if key in ("disconnect", "enumeration_error") else timedelta()
        counts[key] = len(near(items, future))
    result = {
        "source": args.source,
        "duration_seconds": args.seconds,
        "window_seconds": args.window,
        "matching_lines": rows,
        "messages": {
            key: len(items)
            for key, items in events.items()
            if key not in ("profile", "restart") or args.markers
        },
        "timeout_messages_per_hour": (
            round(len(events["timeout"]) * 3600 / args.seconds, 3) if rows["stream"] else None
        ),
        "timeouts_near_usb_or_after_marker": counts,
    }
    if args.source == "openwebrx":
        after = {key: near(items, timedelta()) for key, items in own.items()}
        known = set().union(*after.values(), near(events["restart"], timedelta()))
        known |= near(events["disconnect"] + events["enumeration_error"], gap)
        seen = {key: detailed or key == "source_start" for key in OWN}
        result["openwebrx_log"] = {
            "detailed": detailed,
            "messages": {k: len(v) if seen[k] else None for k, v in own.items()},
            "timeouts_after": {k: len(v) if seen[k] else None for k, v in after.items()},
            # Without the detailed log a change of sample rate goes unseen.
            "timeouts_with_nothing_near": len(events["timeout"]) - len(known) if detailed else None,
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stream", required=True, help="timestamped OpenWebRX+ or one native RX log"
    )
    parser.add_argument("--kernel", required=True, help="journalctl -k --utc -o short-iso-precise")
    parser.add_argument("--markers", help="optional ISO timestamp followed by profile or restart")
    parser.add_argument("--source", choices=["openwebrx", "native"], default="openwebrx")
    parser.add_argument("--device", default="airspy", help="OpenWebRX+ sdrbox device name")
    parser.add_argument("--port", required=True, help="Linux USB route, for example 1-4")
    parser.add_argument("--start", required=True, help="interval start including UTC offset")
    parser.add_argument("--seconds", type=int, default=3600, help="measured duration, default 3600")
    parser.add_argument("--window", type=int, default=10, help="timing comparison in seconds")
    args = parser.parse_args()
    try:
        print(json.dumps(report(args), indent=2))
    except (OSError, ValueError, OverflowError) as exc:
        # No filenames, original input, receiver IDs or absolute times in reports or errors.
        message = str(exc) if isinstance(exc, InputError) else "invalid or unreadable input"
        parser.error(message)


if __name__ == "__main__":
    main()
