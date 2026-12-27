"""Process handling that works the same on Linux and Windows.

sdrbox starts decoders and sdrdsp as child processes, each in its own process
group so that a stop reaches a whole pipeline (``rtl_fm | multimon-ng``) and
nothing else. Linux does that with sessions and ``killpg``. Windows has no
sessions and no ``SIGKILL``: a child gets its own console process group, a
gentle stop is a Ctrl-Break to that group, and a hard stop ends the process
tree with ``taskkill /T /F``.

Decoder pipelines are POSIX shell lines. The Windows bundle ships a POSIX
shell and tools (MSYS2 ``sh``, ``env``, ``dd`` from conda-forge), so
:func:`shell_argv` runs the same line there; BusyBox works too.
"""

from __future__ import annotations

import contextlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence

WINDOWS = sys.platform == "win32"


def build_commit() -> str:
    """The commit that a Windows download was built from (packaging/windows/build.ps1
    writes it into build.txt beside the launchers), or an empty text."""
    try:
        path = os.path.join(os.environ["SDRBOX_HOME"], "build.txt")
        with open(path, encoding="utf-8-sig") as f:
            word, _, commit = f.readline().strip().partition(" ")
    except (KeyError, OSError, UnicodeError):
        return ""
    known = word == "commit" and 7 <= len(commit) <= 64 and commit.isalnum()
    return commit[:8] if known else ""


SIGKILL = getattr(signal, "SIGKILL", 9)
SIGTERM = signal.SIGTERM
SIGINT = signal.SIGINT
TASKKILL_TIMEOUT = 2

if WINDOWS:
    GROUP: dict = {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)}
else:
    GROUP = {"start_new_session": True}


# How sdrdsp hands samples to a decoder in a shell pipeline. On Linux the
# samples go out on fd 3 and sdrdsp's own stdout is moved to stderr
# (``sdrdsp ... --out fd:3 3>&1 1>&2 | decoder``). A native Windows program
# only inherits fds 0-2, so there sdrdsp writes the samples to fd 1 and moves
# its own messages to stderr itself (sdrdsp.sinks.sample_fd).
SAMPLE_FD = 1 if WINDOWS else 3
SAMPLE_REDIRECT = "" if WINDOWS else " 3>&1 1>&2"


def sample_out(rate: int | str | None = None) -> str:
    """The sdrdsp ``--out`` value for samples piped to a decoder."""
    return f"fd:{SAMPLE_FD}" + (f":{rate}" if rate is not None else "")


# Where a decoder's command names the file its samples come from.
SAMPLES = "@samples@"


def sample_reader(argv: list[str], stdin: str, python: str, sdrdsp_dir: str | os.PathLike) -> str:
    """The shell words of a decoder that reads samples from the pipe before it.

    ``stdin`` is what this decoder calls its standard input. On Windows a
    program reads that as text, where a byte 0x1A ends it, so
    ``sdrdsp.winpipe`` hands it the samples through a named pipe instead.
    """
    if not WINDOWS:
        return shlex.join([a.replace(SAMPLES, stdin) for a in argv])
    return shlex.join([*_winpipe(python, sdrdsp_dir), *argv])


def prompt_lines(python: str, sdrdsp_dir: str | os.PathLike) -> str:
    """What goes before a decoder that holds its text back on Windows.

    Written to a pipe there, Dire Wolf's text waits until 4 KB have come
    together; ``sdrdsp.winpipe`` tells it that it writes to a screen.
    """
    return shlex.join([*_winpipe(python, sdrdsp_dir), "--lines"]) + " " if WINDOWS else ""


def _winpipe(python: str, sdrdsp_dir: str | os.PathLike) -> list[str]:
    return ["env", f"PYTHONPATH={sdrdsp_dir}", python, "-m", "sdrdsp.winpipe"]


def direct(
    argv: Sequence[str], env: Mapping[str, str] | None = None
) -> tuple[list[str], Mapping[str, str] | None]:
    """``env PYTHONPATH=... python -m sdrdsp ...`` without the ``env`` on Windows.

    On Linux ``env`` becomes the Python it starts. On Windows env.exe stays in
    front of it: ending the process sdrbox knows then leaves sdrdsp running,
    and it keeps the radio. The bundle's MSYS2 env.exe can also take an inline
    JSON plan containing drive letters for a path list. So Python is started
    directly there, with PYTHONPATH in its environment. Shell pipelines and
    everything on Linux stay as they are. ``env`` None: this process's own.
    """
    argv = list(argv)
    if (
        WINDOWS
        and argv[:1] == ["env"]
        and argv[3:5] == ["-m", "sdrdsp"]
        and argv[1].startswith("PYTHONPATH=")
    ):
        base = os.environ if env is None else env
        return argv[2:], {**base, "PYTHONPATH": argv[1].removeprefix("PYTHONPATH=")}
    return argv, env


def station_process(argv: list[str]) -> tuple[list[str], dict]:
    """How a station's command is started: its arguments and Popen's options."""
    argv, env = direct(argv)
    return argv, GROUP if env is None else {**GROUP, "env": env}


def low_priority(argv: list[str], options: dict) -> tuple[list[str], dict]:
    """``argv`` and Popen ``options`` for long work that must not slow a receiver:
    it gets the processor and the disk when nothing else wants them."""
    if WINDOWS:
        below = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x4000)
        return argv, {**options, "creationflags": options.get("creationflags", 0) | below}
    front = ["nice", "-n", "19"] if shutil.which("nice") else []
    if shutil.which("ionice"):
        front += ["ionice", "-c", "3"]
    return [*front, *argv], options


def end_well_on_break() -> None:
    """Let Ctrl-Break, how Windows stops a program without a window, end the dashboard
    with 0. Its web server closes everything first and then raises the signal again,
    which ended Python with 3, as after a crash."""
    if WINDOWS:
        signal.signal(signal.SIGBREAK, lambda *_: sys.exit(0))


def signal_group(pid: int, sig: int, *, fallback: Callable[[], None] | None = None) -> None:
    """Send ``sig`` to the process group led by ``pid`` (see the module docstring)."""
    if not WINDOWS:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pid, sig)
        return
    if sig in (SIGTERM, SIGINT):
        try:
            os.kill(pid, signal.CTRL_BREAK_EVENT)
            return
        except OSError:
            pass  # no console to share (started from a service): end the tree instead
    try:
        result = subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=TASKKILL_TIMEOUT,
        )
        if result.returncode == 0:
            return
    except (OSError, subprocess.TimeoutExpired):
        pass
    # A missing, failed or wedged taskkill must not prevent reaping the
    # leader. Prefer Popen.kill's process handle where available.
    with contextlib.suppress(OSError):
        if fallback is not None:
            fallback()
        else:
            os.kill(pid, SIGTERM)


def shell_argv(script: str) -> list[str]:
    """argv that runs a POSIX shell line on this system."""
    if not WINDOWS:
        return ["sh", "-c", script]
    if shutil.which("sh"):
        return ["sh", "-c", script]
    busybox = shutil.which("busybox")
    if busybox:
        return [busybox, "sh", "-c", script]
    return ["cmd", "/d", "/s", "/c", script]
