"""Check `sdrbox drivers` on a Windows machine without a radio (needs administrator).

Windows' setup API can make a device entry with any hardware ID. This makes one
that looks like the sample function of an RTL-SDR, runs
`sdrbox drivers install` and `restore` on it, and reads back what Windows did.
WinUSB cannot start on it, as there is no USB behind it: what is checked is
that Windows accepts the choice of its own driver, binds it to the device and
keeps the interface GUID that libusb looks for. A real radio is still needed
for the rest (issue 336).

    python packaging/windows/check_drivers.py
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import subprocess
import sys
import time

from sdrbox import windrivers, winusb

HARDWARE_IDS = ("USB\\VID_0BDA&PID_2838&REV_0100&MI_00", "USB\\VID_0BDA&PID_2838&MI_00")


DIF_REMOVE, DIF_REGISTERDEVICE, DICD_GENERATE_ID = 0x05, 0x19, 0x01
OTHER_DEVICES = "{4D36E97E-E325-11CE-BFC1-08002BE10318}"  # the class of a device without driver


class MadeUpRadio:
    """A device entry with a radio's hardware IDs, as the `devcon install` tool
    makes one. It is there while this object is open."""

    def __enter__(self) -> MadeUpRadio:
        self._api = api = winusb._setupapi()
        guid = winusb.GUID()
        ctypes.WinDLL("ole32").CLSIDFromString(OTHER_DEVICES, ctypes.byref(guid))
        self._devs = ctypes.c_void_p(api.SetupDiCreateDeviceInfoList(ctypes.byref(guid), None))
        self._info = winusb.DevInfo(cbSize=ctypes.sizeof(winusb.DevInfo))
        name = "Bulk-In, Interface (made up)"
        made = api.SetupDiCreateDeviceInfoW(
            self._devs,
            "SDRBOXCHECK",
            ctypes.byref(guid),
            name,
            None,
            DICD_GENERATE_ID,
            ctypes.byref(self._info),
        )
        winusb._check(made, "make a device")
        ids = ctypes.create_unicode_buffer("\0".join(HARDWARE_IDS) + "\0")
        args = (self._devs, ctypes.byref(self._info), winusb.SPDRP_HARDWAREID)
        named = api.SetupDiSetDeviceRegistryPropertyW(*args, ids, ctypes.sizeof(ids))
        winusb._check(named, "name its hardware")
        self._call(DIF_REGISTERDEVICE, "register it")
        self.instance = winusb._instance_id(self._info.DevInst)
        return self

    def _call(self, function: int, what: str) -> None:
        done = self._api.SetupDiCallClassInstaller(function, self._devs, ctypes.byref(self._info))
        winusb._check(done, what)

    def __exit__(self, *_exc) -> None:
        with contextlib.suppress(winusb.WinError):  # `restore` took it out already
            self._call(DIF_REMOVE, "remove it")
        self._api.SetupDiDestroyDeviceInfoList(self._devs)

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


def behind_the_prompt(verb: str, instance: str) -> int:
    """What the administrator prompt starts: with the account's settings, but
    without those of the launchers."""
    windows = os.environ["SYSTEMROOT"]
    keep = ("SYSTEMROOT", "USERPROFILE", "LOCALAPPDATA", "TEMP")
    env = {name: os.environ[name] for name in keep if name in os.environ}
    env["PATH"] = f"{windows}\\System32;{windows}"
    argv = windrivers.apply_argv(verb, [instance])
    return subprocess.run(argv, env=env, cwd=windows, timeout=180, check=False).returncode


def expect(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        raise SystemExit(1)


def main() -> None:
    expect(winusb.is_admin(), "this runs as administrator")
    with MadeUpRadio() as radio:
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
        p = sdrbox("install", "--yes", "no-such-serial")
        expect(p.returncode == 2 and "No radio" in p.stdout, "a radio that is not there is named")
        p = sdrbox()
        expect("did not start" in p.stdout, "a driver that cannot start is not called ready")
        code = behind_the_prompt("install", radio.instance)
        expect(code == 0 and radio.node().has_guid, "it works without the launchers' settings")
        code = behind_the_prompt("install", "ROOT\\SYSTEM\\0000")
        expect(code == 1, "that part refuses a device that is no radio")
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
