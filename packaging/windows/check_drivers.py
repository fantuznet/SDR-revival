"""Check `sdrbox drivers` on a Windows machine without a radio (needs administrator).

Windows can make a device in software (SwDeviceCreate) with any hardware ID.
This makes one that looks like the sample function of an RTL-SDR, runs
`sdrbox drivers install` and `restore` on it, and reads back what Windows did.
WinUSB cannot start on it, as there is no USB behind it: what is checked is
that Windows accepts the choice of its own driver, binds it to the device and
keeps the interface GUID that libusb looks for. A real radio is still needed
for the rest (issue 336).

    python packaging/windows/check_drivers.py
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import threading
import time
from ctypes import wintypes as w

from sdrbox import windrivers, winusb

HARDWARE_IDS = ("USB\\VID_0BDA&PID_2838&REV_0100&MI_00", "USB\\VID_0BDA&PID_2838&MI_00")


class CreateInfo(ctypes.Structure):  # SW_DEVICE_CREATE_INFO
    _fields_ = [
        ("cbSize", w.ULONG),
        ("pszInstanceId", w.LPCWSTR),
        ("pszzHardwareIds", ctypes.c_void_p),
        ("pszzCompatibleIds", ctypes.c_void_p),
        ("pContainerId", ctypes.c_void_p),
        ("CapabilityFlags", w.ULONG),
        ("pszDeviceDescription", w.LPCWSTR),
        ("pszDeviceLocation", w.LPCWSTR),
        ("pSecurityDescriptor", ctypes.c_void_p),
    ]


CREATED = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p, w.LPCWSTR)


class SoftwareRadio:
    """A device that is there while this object is open."""

    def __enter__(self) -> SoftwareRadio:
        done, self.instance = threading.Event(), ""
        self.result = 0

        def created(_dev, result, _context, instance):
            self.result, self.instance = result, instance or ""
            done.set()

        self._callback = CREATED(created)
        ids = ctypes.create_unicode_buffer("\0".join(HARDWARE_IDS) + "\0\0")
        info = CreateInfo(
            cbSize=ctypes.sizeof(CreateInfo),
            pszInstanceId="check",
            pszzHardwareIds=ctypes.cast(ids, ctypes.c_void_p),
            pszDeviceDescription="Bulk-In, Interface (made up)",
        )
        self._api, self._handle = ctypes.WinDLL("cfgmgr32"), ctypes.c_void_p()
        code = self._api.SwDeviceCreate(
            "SDRBOXCHECK",
            "HTREE\\ROOT\\0",
            ctypes.byref(info),
            0,
            None,
            self._callback,
            None,
            ctypes.byref(self._handle),
        )
        if code or not done.wait(30) or self.result < 0:
            raise OSError(f"SwDeviceCreate: 0x{(code or self.result) & 0xFFFFFFFF:08X}")
        return self

    def __exit__(self, *_exc) -> None:
        self._api.SwDeviceClose(self._handle)

    def node(self) -> winusb.UsbNode:
        found = [r.node for r in windrivers.plugged_in() if r.node.instance == self.instance]
        if len(found) != 1:
            raise SystemExit(f"FAIL {self.instance} is not in the list of radios")
        return found[0]


def sdrbox(*args: str) -> subprocess.CompletedProcess:
    argv = [sys.executable, "-m", "sdrbox", "drivers", *args]
    p = subprocess.run(argv, capture_output=True, text=True, timeout=180, check=False)
    print(f"$ sdrbox drivers {' '.join(args)}  (exit {p.returncode})\n{p.stdout}{p.stderr}")
    return p


def expect(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        raise SystemExit(1)


def main() -> None:
    expect(winusb.is_admin(), "this runs as administrator")
    with SoftwareRadio() as radio:
        node = radio.node()
        print(node)
        expect(not node.service, "Windows has no driver for the made-up RTL-SDR")
        p = sdrbox()
        expect(p.returncode == 1 and "needs WinUSB" in p.stdout, "`sdrbox drivers` says so")
        sdrbox("install", "--yes")
        node = radio.node()
        print(node)
        expect(node.service.upper() == "WINUSB", "Windows' WinUSB driver is on the device")
        expect(node.has_guid, "libusb finds an interface GUID on it")
        sdrbox("install", "--yes", "nothing-with-this-serial")
        p = sdrbox("restore", "--yes", radio.instance)
        time.sleep(2)
        left = [r.node for r in windrivers.plugged_in() if r.node.instance == radio.instance]
        print(left)
        expect(
            p.returncode == 0 and all(n.service.upper() != "WINUSB" for n in left),
            "`sdrbox drivers restore` takes it off again",
        )
    print("the driver step works on a made-up device")


if __name__ == "__main__":
    main()
