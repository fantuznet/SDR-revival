"""Hand piped samples to a Windows decoder that would read them as text.

On Windows a program's standard input is a text stream unless the program
says otherwise: a byte 0x1A ends it and pairs of 0x0D 0x0A lose a byte.
rtl_433 and AIS-catcher do not say otherwise, so samples on a pipe soon stop.
Both open a *named* file in binary, and a Windows named pipe is opened by name
like a file. So::

    sdrdsp iq ... --out fd:1 | python -m sdrdsp.winpipe rtl_433 -r cs16:@samples@ ...

starts the decoder with ``@samples@`` replaced by the name of a fresh pipe
and copies standard input into it, byte for byte. It ends with the decoder's
own exit code. When the samples end, the decoder sees the end of its file;
when the decoder ends first, the program before it in the pipeline finds its
pipe closed, as in any shell pipeline.

The pipe takes one reader, on this computer only.

Dire Wolf reads its standard input properly, but holds its text back until
4 KB have come together: on a quiet channel a packet waits for hours, and it
is lost when the station stops. On a screen it writes every line at once, so::

    rtl_fm ... | python -m sdrdsp.winpipe --lines direwolf ... -

tells the decoder that its output is a screen. Nothing else changes.

Only Windows needs either (sdrbox oscompat.sample_reader and prompt_lines,
inventions.feeds).
"""

from __future__ import annotations

import os
import secrets
import struct
import subprocess
import sys
import threading

PLACEHOLDER = "@samples@"
LINES = "--lines"
CHUNK = 64 * 1024
# What the pipe holds before the writer waits: half a second at 2 MS/s and four
# bytes a sample, for a decoder that is busy for a moment.
PIPE_BYTES = 4 * 1024 * 1024


def command_line(argv: list[str], name: str) -> list[str]:
    """argv with the pipe's name filled in; exactly one place must ask for it."""
    if sum(a.count(PLACEHOLDER) for a in argv) != 1:
        raise ValueError(f"the decoder's command needs {PLACEHOLDER} once, where its file goes")
    return [a.replace(PLACEHOLDER, name) for a in argv]


def copy(source: int, sink: int) -> int:
    """Bytes from one descriptor to another until the source ends or the
    reader goes away. Returns how many got through."""
    total = 0
    while True:
        chunk = os.read(source, CHUNK)
        if not chunk:
            return total
        view = memoryview(chunk)
        while view:
            try:
                n = os.write(sink, view)
            except OSError:  # the decoder closed its file or ended
                return total
            total += n
            view = view[n:]


def _create(name: str) -> int:
    """A one-way byte pipe for one local reader; a Win32 handle."""
    import _winapi

    outbound, first_instance = 0x00000002, 0x00080000
    reject_remote = 0x00000008  # with 0: byte mode, blocking
    return _winapi.CreateNamedPipe(
        name, outbound | first_instance, reject_remote, 1, PIPE_BYTES, 0, 0, _winapi.NULL
    )


def _feed(handle: int) -> None:
    """Wait for the decoder to open the pipe, then copy standard input into it."""
    import _winapi
    import msvcrt

    try:
        _winapi.ConnectNamedPipe(handle)
    except OSError as exc:
        # 535 ERROR_PIPE_CONNECTED: it was quicker than we were.
        if exc.winerror != 535:
            raise
    msvcrt.setmode(0, os.O_BINARY)
    sink = msvcrt.open_osfhandle(handle, os.O_BINARY)
    try:
        copy(0, sink)
    finally:
        # What is still in the pipe stays readable; then the reader sees the end.
        os.close(sink)


def pipe_name() -> str:
    """A fresh name both decoders open as a plain file.

    rtl_433 takes the format from the name too: `cs16:` in front is not seen
    before a backslash (it could be a drive, C:\\), and a part such as 868M or
    am would be read as a frequency or a format. So forward slashes, which
    Windows accepts, and one word of letters and digits.
    """
    return f"//./pipe/sdrboxsamples{os.getpid()}x{secrets.token_hex(8)}"


def run(argv: list[str]) -> int:
    name = pipe_name()
    command = command_line(argv, name)
    handle = _create(name)
    try:
        # The same console group as this process, so a stop reaches both.
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL)
    except OSError as exc:
        print(f"{command[0]}: {exc.strerror or exc}", file=sys.stderr)
        return 127
    feeder = threading.Thread(target=_feed, args=(handle,), name="samples", daemon=True)
    feeder.start()
    return proc.wait()


# What a C program knows of an open file (the runtime's own flags).
FOPEN, FPIPE, FDEV = 0x01, 0x08, 0x40


def open_files(handles: list[int]) -> bytes:
    """The runtime's list of open files: input is a pipe, the rest a screen.

    A program built with Microsoft's C runtime (msvcrt or the newer one, so
    MinGW's too) takes its files from this list if its parent hands one over.
    `isatty` answers with the FDEV flag, and output to a screen is not held
    back. The handles are still the pipes.
    """
    flags = bytes([FOPEN | FPIPE, *[FOPEN | FDEV] * (len(handles) - 1)])
    return struct.pack("<i", len(handles)) + flags + struct.pack(f"<{len(handles)}Q", *handles)


def run_lines(argv: list[str]) -> int:
    """Run a 64-bit decoder that writes its text as if to a screen."""
    import _winapi
    import ctypes
    import msvcrt
    from ctypes import wintypes as w

    class StartupInfo(ctypes.Structure):  # STARTUPINFOW; subprocess hides the last part
        _fields_ = [
            ("cb", w.DWORD),
            ("lpReserved", w.LPWSTR),
            ("lpDesktop", w.LPWSTR),
            ("lpTitle", w.LPWSTR),
            ("place_and_size", w.DWORD * 7),
            ("dwFlags", w.DWORD),
            ("wShowWindow", w.WORD),
            ("cbReserved2", w.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("std", w.HANDLE * 3),
        ]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [
            ("hProcess", w.HANDLE),
            ("hThread", w.HANDLE),
            ("dwProcessId", w.DWORD),
            ("dwThreadId", w.DWORD),
        ]

    me = _winapi.GetCurrentProcess()
    handles = [
        int(
            _winapi.DuplicateHandle(
                me, msvcrt.get_osfhandle(fd), me, 0, True, _winapi.DUPLICATE_SAME_ACCESS
            )
        )
        for fd in (0, 1, 2)
    ]
    files = open_files(handles)
    buffer = ctypes.create_string_buffer(files, len(files))
    start = StartupInfo()
    start.cb = ctypes.sizeof(start)
    start.dwFlags = _winapi.STARTF_USESTDHANDLES
    start.cbReserved2 = len(files)
    start.lpReserved2 = ctypes.cast(buffer, ctypes.c_void_p)
    start.std[:] = handles
    made = ProcessInformation()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    command = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    # The same console group as this process, so a stop reaches both.
    ok = kernel32.CreateProcessW(
        None, command, None, None, True, 0, None, None, ctypes.byref(start), ctypes.byref(made)
    )
    error = ctypes.get_last_error()
    for handle in handles:
        _winapi.CloseHandle(handle)
    if not ok:
        print(f"{argv[0]}: {ctypes.FormatError(error).strip()}", file=sys.stderr)
        return 127
    _winapi.CloseHandle(made.hThread)
    _winapi.WaitForSingleObject(made.hProcess, _winapi.INFINITE)
    return _winapi.GetExitCodeProcess(made.hProcess)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if sys.platform != "win32":
        print("sdrdsp.winpipe is for Windows: elsewhere a plain pipe works", file=sys.stderr)
        return 2
    try:
        code = run_lines(args[1:]) if args[:1] == [LINES] else run(args)
    except ValueError as exc:
        print(f"sdrdsp.winpipe: {exc}", file=sys.stderr)
        return 2
    sys.stdout.flush()
    sys.stderr.flush()
    # The feeder may still wait in the system for samples or for a decoder that
    # never opened its file: end without it.
    os._exit(code & 0xFFFFFFFF if code >= 0 else 1)


if __name__ == "__main__":
    sys.exit(main())
