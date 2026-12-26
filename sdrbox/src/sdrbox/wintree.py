"""All processes of one station on Windows, held in a job object.

A Windows process group gets a Ctrl-Break, and that is all it can do: a
program may take it for something else (rtl_433 hops to its next frequency),
and once the first process of a station has gone, ``taskkill /T`` no longer
finds the ones it started. rtl_433 behind ``sdrbox gain launch`` then kept the
radio. A job object knows every process inside it, whoever started it and
whether that one still runs. It ends them all when sdrbox itself goes, too.

Only ctypes; imported on every system, does something on Windows alone.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import threading
import time
from collections.abc import Iterable
from ctypes import wintypes as w

WINDOWS = sys.platform == "win32"
# How long the rest of a station may take to close its radio and files after
# the Ctrl-Break once its first process has gone.
GRACE = 2.0
POLL = 0.05

ACCOUNTING, EXTENDED_LIMITS = 1, 9  # JOBOBJECTINFOCLASS
KILL_ON_JOB_CLOSE = 0x2000


class _Accounting(ctypes.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
    _fields_ = [
        ("TotalUserTime", w.LARGE_INTEGER),
        ("TotalKernelTime", w.LARGE_INTEGER),
        ("ThisPeriodTotalUserTime", w.LARGE_INTEGER),
        ("ThisPeriodTotalKernelTime", w.LARGE_INTEGER),
        ("TotalPageFaultCount", w.DWORD),
        ("TotalProcesses", w.DWORD),
        ("ActiveProcesses", w.DWORD),
        ("TotalTerminatedProcesses", w.DWORD),
    ]


class _BasicLimits(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
    _fields_ = [
        ("PerProcessUserTimeLimit", w.LARGE_INTEGER),
        ("PerJobUserTimeLimit", w.LARGE_INTEGER),
        ("LimitFlags", w.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", w.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", w.DWORD),
        ("SchedulingClass", w.DWORD),
    ]


class _Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", ctypes.c_ulonglong * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _kernel32():  # pragma: no cover - Windows only
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    k.CreateJobObjectW.argtypes = (ctypes.c_void_p, w.LPCWSTR)
    k.AssignProcessToJobObject.argtypes = (w.HANDLE, w.HANDLE)
    k.SetInformationJobObject.argtypes = (w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD)
    k.QueryInformationJobObject.argtypes = (
        w.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        w.DWORD,
        ctypes.c_void_p,
    )
    k.TerminateJobObject.argtypes = (w.HANDLE, w.UINT)
    k.CloseHandle.argtypes = (w.HANDLE,)
    return k


class Tree:
    """The job object around a process and everything it starts from now on."""

    def __init__(self, api, handle: int):
        self._api = api
        self._handle: int | None = handle
        self._lock = threading.Lock()

    def running(self) -> int:
        """How many processes are left."""
        info = _Accounting()
        with self._lock:
            if self._handle is None or not self._api.QueryInformationJobObject(
                self._handle, ACCOUNTING, ctypes.byref(info), ctypes.sizeof(info), None
            ):
                return 0
        return info.ActiveProcesses

    def kill(self) -> bool:
        with self._lock:
            return self._handle is not None and bool(self._api.TerminateJobObject(self._handle, 1))

    def close(self) -> None:
        """End what is left and give the job object back."""
        with self._lock:
            handle, self._handle = self._handle, None
            if handle is not None:
                self._api.TerminateJobObject(handle, 1)
                self._api.CloseHandle(handle)


def around(proc: subprocess.Popen) -> Tree | None:
    """Hold a process just started in a job object. None on Linux, or when
    Windows refuses: stopping then works through the process group alone."""
    process = getattr(proc, "_handle", None) if WINDOWS else None
    if process is None:
        return None
    api = _kernel32()  # pragma: no cover - Windows only, as is the rest
    handle = api.CreateJobObjectW(None, None)
    if not handle:
        return None
    limits = _Limits()
    limits.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
    if not (
        api.SetInformationJobObject(
            handle, EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
        )
        and api.AssignProcessToJobObject(handle, int(process))
    ):
        api.CloseHandle(handle)
        return None
    return Tree(api, handle)


def end(trees: Iterable[Tree | None], grace: float = GRACE) -> None:
    """End what the stations' first processes left behind, after one shared wait."""
    left = [t for t in trees if t is not None]
    until = time.monotonic() + grace
    while any(t.running() for t in left) and time.monotonic() < until:
        time.sleep(POLL)
    for t in left:
        t.kill()
