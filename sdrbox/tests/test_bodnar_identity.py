"""USB paths can be reused between discovery and a queued clock command."""

import struct
import sys

import pytest

from sdrbox import bodnar

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux hidraw")


def clock(serial="AB123"):
    return bodnar.DeviceInfo("/dev/hidraw3", bodnar.CLASSIC, "LBE-1418", serial, "0.9")


@pytest.mark.parametrize("action", ["set", "identify"])
@pytest.mark.parametrize(
    ("info", "serial", "expected"),
    [
        ((3, 0x1DD2, 0x2211), b"AB123", "AB123"),
        ((3, 0x1DD2, 0x2443), b"AB123", "AB123"),
        ((3, 0x1234, 0x2210), b"AB123", "AB123"),
        ((5, 0x1DD2, 0x2210), b"AB123", "AB123"),
        ((3, 0x1DD2, 0x2210), b"AB1234", "AB123"),
        ((3, 0x1DD2, 0x2210), b"", ""),
        ((3, 0x1DD2, 0x2210), b"0000000000", "0000000000"),
        ((3, 0x1DD2, 0x2210), b"", "AB123"),
        (None, b"", "AB123"),
    ],
)
def test_reused_path_blocks_all_commands_and_closes_fd(monkeypatch, action, info, serial, expected):
    import fcntl

    closed = []

    def ioctl(fd, request, buffer):
        assert fd == 68
        if info is None:
            raise OSError("unplugged")
        if request == 0x80084803:
            return struct.pack("=IHH", *info)
        assert request == 0x81004808
        return serial.ljust(len(buffer), b"\0")

    with monkeypatch.context() as patch:
        patch.setattr(fcntl, "ioctl", ioctl)
        patch.setattr(bodnar.os, "open", lambda path, flags: 68)
        patch.setattr(bodnar.os, "close", closed.append)
        with pytest.raises(bodnar.BodnarError, match=r"identity|USB serial"):
            if action == "set":
                bodnar.apply(
                    clock(expected), bodnar.Change(out1=False), force=True, confirm_drive=True
                )
            else:
                bodnar.identify(clock(expected), 1)
    assert closed == [68]


def test_matched_handle_allows_identify_on_same_fd(monkeypatch):
    import fcntl

    calls = []

    def ioctl(fd, request, buffer, *args):
        calls.append((fd, request))
        if request == 0x80084803:
            return struct.pack("=IHH", 3, 0x1DD2, 0x2210)
        if request == 0x81004808:
            return b"AB123".ljust(len(buffer), b"\0")
        assert buffer[1:3] == bytes((bodnar.CMD_IDENTIFY, 1))
        return len(buffer)

    with monkeypatch.context() as patch:
        patch.setattr(fcntl, "ioctl", ioctl)
        patch.setattr(bodnar.os, "open", lambda path, flags: 68)
        patch.setattr(bodnar.os, "close", lambda fd: calls.append((fd, "closed")))
        bodnar.identify(clock(), 1)
    assert calls == [(68, 0x80084803), (68, 0x81004808), (68, 0xC03C4806), (68, "closed")]


@pytest.mark.parametrize(("opened", "ok"), [(b"0000000000", True), (b"AB123", False)])
def test_an_only_clock_must_match_the_open_handle(monkeypatch, opened, ok):
    """The USB list shows no usable serial: the open handle must show the same one."""
    import fcntl

    unit, sent = clock("0000000000"), []

    def ioctl(fd, request, buffer, *args):
        if request == 0x80084803:
            return struct.pack("=IHH", 3, 0x1DD2, 0x2210)
        if request == 0x81004808:
            return opened.ljust(len(buffer), b"\0")
        sent.append(buffer[1:3])
        return len(buffer)

    with monkeypatch.context() as patch:
        patch.setattr(fcntl, "ioctl", ioctl)
        patch.setattr(bodnar.os, "open", lambda path, flags: 68)
        patch.setattr(bodnar.os, "close", lambda fd: None)
        if ok:
            bodnar.identify(unit, 1, only_clock=lambda: [unit])
        else:
            with pytest.raises(bodnar.BodnarError, match="identity changed"):
                bodnar.identify(unit, 1, only_clock=lambda: [unit])
    assert len(sent) == ok
