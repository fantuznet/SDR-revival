"""Ask a radio on USB whether it is alive, and reset its port (Linux).

The kernel keeps a device in its list with the serial number it read when it was
plugged in. A radio whose processor stands still stays in that list, so `lsusb`
shows it, although it answers nothing. Three things tell more, without a driver and
without taking the radio from a program that uses it:

    answers()  the standard question every USB device must answer (its device
               descriptor, on the control endpoint)
    claimed()  whether some program has the radio open, also one of another user
    reset()    the reset a host does when a device is plugged in. It needs the device
               to answer. If it does not, Linux tries the port anew and may switch its
               power off and on, where the hub can. After that the device can be gone
               from the list until somebody plugs it in again.

The udev rule of this repository lets group plugdev open these device files.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import os
from pathlib import Path

from . import oscompat

SYSFS_USB = Path("/sys/bus/usb/devices")
DEV_USB = Path("/dev/bus/usb")
ASK_MS = 1000
_DESCRIPTOR = 18  # bytes of a device descriptor


class _Control(ctypes.Structure):
    """struct usbdevfs_ctrltransfer of linux/usbdevice_fs.h."""

    _fields_ = (
        ("bRequestType", ctypes.c_uint8),
        ("bRequest", ctypes.c_uint8),
        ("wValue", ctypes.c_uint16),
        ("wIndex", ctypes.c_uint16),
        ("wLength", ctypes.c_uint16),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    )


# _IOWR('U', 0, struct usbdevfs_ctrltransfer) and _IO('U', 20)
USBDEVFS_CONTROL = 3 << 30 | ctypes.sizeof(_Control) << 16 | ord("U") << 8 | 0
USBDEVFS_RESET = ord("U") << 8 | 20
# A device that refuses the question (EPIPE) is alive. These say that nothing came back.
_SILENT = (errno.ETIMEDOUT, errno.EPROTO, errno.EILSEQ, getattr(errno, "ETIME", 62), errno.EIO)


def _ioctl(fd: int, request: int, arg) -> int:
    import fcntl

    return fcntl.ioctl(fd, request, arg)


def node(busnum: str, devnum: str, root: Path = DEV_USB) -> Path:
    """Its device file. ValueError for numbers that are none."""
    return root / f"{int(busnum):03d}" / f"{int(devnum):03d}"


def answers(path: Path, timeout_ms: int = ASK_MS, ioctl=_ioctl) -> bool | None:
    """Whether the device answers. None: it cannot be asked (gone, no access, no Linux)."""
    if oscompat.WINDOWS:
        return None
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    try:
        data = ctypes.create_string_buffer(_DESCRIPTOR)
        # Device to host, standard, device: GET_DESCRIPTOR(device)
        ask = _Control(0x80, 6, 1 << 8, 0, _DESCRIPTOR, timeout_ms, ctypes.addressof(data))
        ioctl(fd, USBDEVFS_CONTROL, ask)
    except OSError as exc:
        if exc.errno in _SILENT:
            return False
        return True if exc.errno == errno.EPIPE else None
    finally:
        os.close(fd)
    return True


def claimed(port: str, sysfs: Path = SYSFS_USB) -> bool:
    """Whether a program has the device open for its work: Linux then names the driver
    of the interface "usbfs". `port` is its name in sysfs, such as 1-4.2."""
    for driver in sysfs.glob(f"{port}:*/driver"):
        with contextlib.suppress(OSError):
            if Path(os.readlink(driver)).name == "usbfs":
                return True
    return False


def reset(path: Path, ioctl=_ioctl) -> str:
    """Reset the device's port. "" when Linux reached it again, else why not."""
    if oscompat.WINDOWS:
        return "only on Linux"
    try:
        fd = os.open(path, os.O_WRONLY | getattr(os, "O_CLOEXEC", 0))
    except OSError as exc:
        return f"cannot open {path}: {exc.strerror}"
    try:
        ioctl(fd, USBDEVFS_RESET, 0)
    except OSError as exc:
        return f"the device did not come back after the reset ({exc.strerror})"
    finally:
        os.close(fd)
    return ""
