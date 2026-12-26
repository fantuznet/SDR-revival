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
from collections.abc import Callable

WINDOWS = sys.platform == "win32"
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
    helper = ["env", f"PYTHONPATH={sdrdsp_dir}", python, "-m", "sdrdsp.winpipe"]
    return shlex.join([*helper, *argv])


def station_process(argv: list[str]) -> tuple[list[str], dict]:
    """Pass native sdrdsp arguments straight to Windows Python.

    The bundle's MSYS2 env.exe can interpret an inline JSON plan containing
    drive letters as a path list. Set PYTHONPATH on the child directly so
    quotes and paths survive. Keep shell pipelines and Linux wrappers intact.
    """
    if (
        WINDOWS
        and argv[:1] == ["env"]
        and argv[3:5] == ["-m", "sdrdsp"]
        and argv[1].startswith("PYTHONPATH=")
    ):
        env = {**os.environ, "PYTHONPATH": argv[1].removeprefix("PYTHONPATH=")}
        return argv[2:], {**GROUP, "env": env}
    return argv, GROUP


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
