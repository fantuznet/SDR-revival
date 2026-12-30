"""A process that cannot take more memory than it is given, nor outlive the one that began it.

A voice decoder is old C code that reads what came over the air. On Linux the limits are
those of the process (`setrlimit`), on Windows those of a job object. There the process is
held until it is inside, so that nothing it starts can be outside of it.
"""

from __future__ import annotations

import ctypes
import subprocess
from typing import Any

from ..boxpaths import WINDOWS

SUSPENDED = 0x4
EXTENDED_LIMITS = 9
# End all with the job, a limit for them together, and no window that waits for an answer
# when one of them crashes.
FLAGS = 0x2000 | 0x200 | 0x400


class _Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = (
        ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
        ("flags", ctypes.c_uint32),
        ("least_set", ctypes.c_size_t), ("most_set", ctypes.c_size_t),
        ("processes", ctypes.c_uint32), ("affinity", ctypes.c_size_t),
        ("priority", ctypes.c_uint32), ("scheduling", ctypes.c_uint32),
        ("io", ctypes.c_ulonglong * 6),
        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
        ("process_peak", ctypes.c_size_t), ("job_peak", ctypes.c_size_t),
    )  # fmt: skip


class Popen(subprocess.Popen):
    """`subprocess.Popen` with a limit of `memory` bytes. Use it in a `with` block."""

    def __init__(self, argv: list[str], memory: int, **more: Any):
        self._job = None
        if not WINDOWS:
            super().__init__(argv, preexec_fn=lambda: _limit(memory), **more)
            return
        self._job = _job(memory)  # pragma: no cover - Windows only, as is the rest
        try:
            super().__init__(argv, creationflags=SUSPENDED, **more)
            _enter(self._job, int(self._handle))  # type: ignore[attr-defined]
        except BaseException:
            if getattr(self, "_handle", None):
                self.kill()
            self._leave()
            raise

    def _leave(self) -> None:
        job, self._job = self._job, None
        if job:  # pragma: no cover - Windows only
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(job))  # type: ignore[attr-defined]

    def __exit__(self, *exc: Any) -> None:
        try:
            super().__exit__(*exc)
        finally:
            self._leave()


def _limit(memory: int) -> None:  # pragma: no cover - in the child
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _job(memory: int) -> int:  # pragma: no cover - Windows only
    k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    k.CreateJobObjectW.restype = ctypes.c_void_p
    job = k.CreateJobObjectW(None, None)
    limits = _Limits(flags=FLAGS, job_memory=memory)
    if not job or not k.SetInformationJobObject(
        ctypes.c_void_p(job), EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
    ):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    return job


def _enter(job: int, process: int) -> None:  # pragma: no cover - Windows only
    k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    if not k.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(process)):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    if ctypes.windll.ntdll.NtResumeProcess(ctypes.c_void_p(process)):  # type: ignore[attr-defined]
        raise OSError("Windows does not let the process go on")
