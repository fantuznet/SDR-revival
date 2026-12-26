"""The Windows device calls behind `sdrbox drivers` (windrivers.py).

Windows carries Microsoft's own WinUSB driver (winusb.inf, signed, on every
Windows 10 and 11). A device that does not ask for it can still get it: Device
Manager offers it under "Let me pick from a list > Universal Serial Bus
devices > WinUsb Device". :func:`assign_winusb` does the same through the setup
API, then writes the interface GUID by which libusb finds the device (Microsoft
documents both steps: "WinUSB (Winusb.sys) installation for developers").

No driver file is downloaded, made or signed here. Zadig makes its own driver
package and has Windows trust a new certificate for it.

Only ctypes; imported on every system, callable on Windows alone.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import subprocess
import sys
from ctypes import wintypes as w
from dataclasses import dataclass

WINUSB_ID = "USB\\MS_COMP_WINUSB"  # the entry of winusb.inf, whatever Windows' language
# The setup class of winusb.inf: "Universal Serial Bus devices".
USB_DEVICE_CLASS = "{88BAE032-5A81-49F0-BC3D-A4FF138216D6}"
# Ours, for every radio: libusb opens a WinUSB device through any GUID it registers.
INTERFACE_GUID = "{8D21E92B-70EA-4A6A-AAD3-EC7D1D2B532C}"
GUID_VALUES = ("DeviceInterfaceGUIDs", "DeviceInterfaceGUID")  # as libusb looks them up
REBOOT_REQUIRED = 3010
CANCELLED = 1223  # the person said no to the administrator prompt


@dataclass(frozen=True)
class UsbNode:
    """One function of a USB device as Windows lists it."""

    instance: str
    hardware_ids: tuple[str, ...]
    service: str = ""  # the driver's service: WINUSB, usbccgp, RTL2832UUSB, ... ("" = none)
    name: str = ""
    maker: str = ""
    problem: int = 0  # Device Manager's code: 28 = no driver
    has_guid: bool = False
    parent: str = ""


class WinError(OSError):
    """A Windows error by number, with Windows' own words for it."""

    def __init__(self, code: int, what: str = ""):
        self.code = code & 0xFFFFFFFF
        super().__init__(f"{what}: {describe(self.code)}" if what else describe(self.code))


def describe(code: int) -> str:
    text = ""
    if sys.platform == "win32":
        with contextlib.suppress(OSError, ValueError, OverflowError):
            text = ctypes.FormatError(ctypes.c_int32(code).value).strip()
    return f"{text} (Windows error 0x{code:08X})" if text else f"Windows error 0x{code:08X}"


# -- structures (setupapi.h, x64 layout) ---------------------------------------

LINE_LEN, MAX_PATH = 256, 260


class GUID(ctypes.Structure):
    _fields_ = [("a", w.DWORD), ("b", w.WORD), ("c", w.WORD), ("d", ctypes.c_ubyte * 8)]


class DevInfo(ctypes.Structure):  # SP_DEVINFO_DATA
    _fields_ = [
        ("cbSize", w.DWORD),
        ("ClassGuid", GUID),
        ("DevInst", w.DWORD),
        ("Reserved", ctypes.c_size_t),
    ]


class InstallParams(ctypes.Structure):  # SP_DEVINSTALL_PARAMS_W
    _fields_ = [
        ("cbSize", w.DWORD),
        ("Flags", w.DWORD),
        ("FlagsEx", w.DWORD),
        ("hwndParent", w.HWND),
        ("InstallMsgHandler", ctypes.c_void_p),
        ("InstallMsgHandlerContext", ctypes.c_void_p),
        ("FileQueue", ctypes.c_void_p),
        ("ClassInstallReserved", ctypes.c_size_t),
        ("Reserved", w.DWORD),
        ("DriverPath", ctypes.c_wchar * MAX_PATH),
    ]


class DriverInfo(ctypes.Structure):  # SP_DRVINFO_DATA_V2_W
    _fields_ = [
        ("cbSize", w.DWORD),
        ("DriverType", w.DWORD),
        ("Reserved", ctypes.c_size_t),
        ("Description", ctypes.c_wchar * LINE_LEN),
        ("MfgName", ctypes.c_wchar * LINE_LEN),
        ("ProviderName", ctypes.c_wchar * LINE_LEN),
        ("DriverDate", w.FILETIME),
        ("DriverVersion", ctypes.c_ulonglong),
    ]


class DriverDetail(ctypes.Structure):  # SP_DRVINFO_DETAIL_DATA_W
    _fields_ = [
        ("cbSize", w.DWORD),
        ("InfDate", w.FILETIME),
        ("CompatIDsOffset", w.DWORD),
        ("CompatIDsLength", w.DWORD),
        ("Reserved", ctypes.c_size_t),
        ("SectionName", ctypes.c_wchar * LINE_LEN),
        ("InfFileName", ctypes.c_wchar * MAX_PATH),
        ("DrvDescription", ctypes.c_wchar * LINE_LEN),
        ("HardwareID", ctypes.c_wchar * 1),
    ]


class PropChange(ctypes.Structure):  # SP_PROPCHANGE_PARAMS with its header
    _fields_ = [
        ("cbSize", w.DWORD),
        ("InstallFunction", w.DWORD),
        ("StateChange", w.DWORD),
        ("Scope", w.DWORD),
        ("HwProfile", w.DWORD),
    ]


class ExecInfo(ctypes.Structure):  # SHELLEXECUTEINFOW
    _fields_ = [
        ("cbSize", w.DWORD),
        ("fMask", w.ULONG),
        ("hwnd", w.HWND),
        ("lpVerb", w.LPCWSTR),
        ("lpFile", w.LPCWSTR),
        ("lpParameters", w.LPCWSTR),
        ("lpDirectory", w.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", w.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", w.LPCWSTR),
        ("hkeyClass", w.HKEY),
        ("dwHotKey", w.DWORD),
        ("hIconOrMonitor", w.HANDLE),
        ("hProcess", w.HANDLE),
    ]


DIGCF_PRESENT, DIGCF_ALLCLASSES = 0x02, 0x04
SPDRP_DEVICEDESC, SPDRP_HARDWAREID, SPDRP_SERVICE = 0x00, 0x01, 0x04
SPDRP_CLASSGUID, SPDRP_MFG, SPDRP_FRIENDLYNAME = 0x08, 0x0B, 0x0C
SPDIT_CLASSDRIVER = 1
DI_ENUMSINGLEINF, DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00010000, 0x00000800
DIF_PROPERTYCHANGE, DICS_PROPCHANGE, DICS_FLAG_GLOBAL, DIREG_DEV = 0x12, 3, 1, 1
KEY_READ, KEY_WRITE, REG_MULTI_SZ = 0x20019, 0x20006, 7
INVALID_HANDLE = ctypes.c_void_p(-1).value


# -- calls: Windows only ----------------------------------------------------------


def _dll(name: str):  # pragma: no cover - Windows only
    return ctypes.WinDLL(name, use_last_error=True)


def _setupapi():  # pragma: no cover - Windows only
    api = _dll("setupapi")
    for fn in (
        "SetupDiGetClassDevsW",
        "SetupDiCreateDeviceInfoList",
        "SetupDiOpenDevRegKey",
    ):
        getattr(api, fn).restype = ctypes.c_void_p
    return api


def _check(ok, what: str) -> None:  # pragma: no cover - Windows only
    if not ok:
        raise WinError(ctypes.get_last_error(), what)


def _multi(raw: bytes) -> tuple[str, ...]:
    """The strings of a REG_MULTI_SZ (or the one of a REG_SZ)."""
    text = raw[: len(raw) // 2 * 2].decode("utf-16-le", "replace")
    return tuple(part for part in text.split("\0") if part)


def _property(api, devs, info, prop: int) -> tuple[str, ...]:  # pragma: no cover - Windows only
    need = w.DWORD(0)
    args = (ctypes.c_void_p(devs), ctypes.byref(info), prop, None)
    api.SetupDiGetDeviceRegistryPropertyW(*args, None, 0, ctypes.byref(need))
    if not need.value or need.value > 65536:
        return ()
    buf = ctypes.create_string_buffer(need.value)
    if not api.SetupDiGetDeviceRegistryPropertyW(*args, buf, need, None):
        return ()
    return _multi(buf.raw)


def _instance_id(devinst: int) -> str:  # pragma: no cover - Windows only
    buf = ctypes.create_unicode_buffer(400)
    return "" if _dll("cfgmgr32").CM_Get_Device_IDW(devinst, buf, 400, 0) else buf.value


def _parent(devinst: int) -> str:  # pragma: no cover - Windows only
    parent = w.DWORD(0)
    if _dll("cfgmgr32").CM_Get_Parent(ctypes.byref(parent), devinst, 0):
        return ""
    return _instance_id(parent.value)


def _problem(devinst: int) -> int:  # pragma: no cover - Windows only
    status, problem = w.ULONG(0), w.ULONG(0)
    _dll("cfgmgr32").CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem), devinst, 0)
    return problem.value


def _guids(api, devs, info, write: str | None = None) -> bool:  # pragma: no cover - Windows only
    """Whether the device registers an interface libusb can open; adds `write`."""
    import winreg

    access = KEY_READ | (KEY_WRITE if write else 0)
    key = api.SetupDiOpenDevRegKey(
        ctypes.c_void_p(devs), ctypes.byref(info), DICS_FLAG_GLOBAL, 0, DIREG_DEV, access
    )
    if key in (None, INVALID_HANDLE):
        if write:
            raise WinError(ctypes.get_last_error(), "open the device's settings")
        return False
    try:
        for value in GUID_VALUES:
            with contextlib.suppress(OSError):
                if winreg.QueryValueEx(key, value)[0]:
                    return True
        if write:
            winreg.SetValueEx(key, GUID_VALUES[0], 0, winreg.REG_MULTI_SZ, [write])
            return True
        return False
    finally:
        winreg.CloseKey(key)


def usb_nodes() -> list[UsbNode]:  # pragma: no cover - Windows only
    """Every plugged-in device function with a USB vendor and product number."""
    api = _setupapi()
    devs = api.SetupDiGetClassDevsW(None, None, None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if devs in (None, INVALID_HANDLE):
        raise WinError(ctypes.get_last_error(), "list the devices")
    out = []
    try:
        info = DevInfo(cbSize=ctypes.sizeof(DevInfo))
        index = 0
        while api.SetupDiEnumDeviceInfo(ctypes.c_void_p(devs), index, ctypes.byref(info)):
            index += 1
            ids = _property(api, devs, info, SPDRP_HARDWAREID)
            if not any(i.upper().startswith("USB\\VID_") for i in ids):
                continue

            def first(prop, info=info):
                return next(iter(_property(api, devs, info, prop)), "")

            out.append(
                UsbNode(
                    instance=_instance_id(info.DevInst),
                    hardware_ids=ids,
                    service=first(SPDRP_SERVICE),
                    name=first(SPDRP_FRIENDLYNAME) or first(SPDRP_DEVICEDESC),
                    maker=first(SPDRP_MFG),
                    problem=_problem(info.DevInst),
                    has_guid=_guids(api, devs, info),
                    parent=_parent(info.DevInst),
                )
            )
    finally:
        api.SetupDiDestroyDeviceInfoList(ctypes.c_void_p(devs))
    return out


def winusb_inf() -> str:
    return os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "INF", "winusb.inf")


def _set_class(api, devs, info, guid: str) -> None:  # pragma: no cover - Windows only
    text = ctypes.create_unicode_buffer(guid)
    done = api.SetupDiSetDeviceRegistryPropertyW(
        devs, ctypes.byref(info), SPDRP_CLASSGUID, text, ctypes.sizeof(text)
    )
    _check(done, "set the device's class")


def _pick_winusb(api, devs, info) -> DriverInfo:  # pragma: no cover - Windows only
    """Select winusb.inf's own entry for the device, as Device Manager's list does."""
    params = InstallParams(cbSize=ctypes.sizeof(InstallParams))
    _check(
        api.SetupDiGetDeviceInstallParamsW(devs, ctypes.byref(info), ctypes.byref(params)),
        "read the install settings",
    )
    params.Flags |= DI_ENUMSINGLEINF
    params.FlagsEx |= DI_FLAGSEX_ALLOWEXCLUDEDDRVS
    params.DriverPath = winusb_inf()
    _check(
        api.SetupDiSetDeviceInstallParamsW(devs, ctypes.byref(info), ctypes.byref(params)),
        "choose winusb.inf",
    )
    _check(
        api.SetupDiBuildDriverInfoList(devs, ctypes.byref(info), SPDIT_CLASSDRIVER),
        "read winusb.inf",
    )
    index = 0
    while True:
        drv = DriverInfo(cbSize=ctypes.sizeof(DriverInfo))
        if not api.SetupDiEnumDriverInfoW(
            devs, ctypes.byref(info), SPDIT_CLASSDRIVER, index, ctypes.byref(drv)
        ):
            raise WinError(ctypes.get_last_error(), "find WinUsb Device in winusb.inf")
        index += 1
        room = ctypes.sizeof(DriverDetail) + 4096
        buf = ctypes.create_string_buffer(room)
        detail = ctypes.cast(buf, ctypes.POINTER(DriverDetail)).contents
        detail.cbSize = ctypes.sizeof(DriverDetail)
        if not api.SetupDiGetDriverInfoDetailW(
            devs, ctypes.byref(info), ctypes.byref(drv), buf, room, None
        ):
            continue
        ids = _multi(buf.raw[DriverDetail.HardwareID.offset :])
        if WINUSB_ID in (i.upper() for i in ids):
            _check(
                api.SetupDiSetSelectedDriverW(devs, ctypes.byref(info), ctypes.byref(drv)),
                "select WinUSB",
            )
            return drv


def assign_winusb(instance: str) -> bool:  # pragma: no cover - Windows only
    """Give one device Windows' WinUSB driver. Needs administrator rights.
    Returns True when Windows wants a restart first. Raises WinError."""
    api = _setupapi()
    devs = ctypes.c_void_p(api.SetupDiCreateDeviceInfoList(None, None))
    if devs.value in (None, INVALID_HANDLE):
        raise WinError(ctypes.get_last_error(), "open the device list")
    try:
        info = DevInfo(cbSize=ctypes.sizeof(DevInfo))
        _check(
            api.SetupDiOpenDeviceInfoW(devs, instance, None, 0, ctypes.byref(info)),
            f"open {instance}",
        )
        # Windows lists the drivers of the device's class, so that comes first.
        # A device that keeps its old driver after all gets its old class back.
        before = next(iter(_property(api, devs.value, info, SPDRP_CLASSGUID)), "")
        _set_class(api, devs, info, USB_DEVICE_CLASS)
        try:
            drv = _pick_winusb(api, devs, info)
            reboot = w.BOOL(0)
            _check(
                _dll("newdev").DiInstallDevice(
                    None, devs, ctypes.byref(info), ctypes.byref(drv), 0, ctypes.byref(reboot)
                ),
                "assign WinUSB",
            )
        except WinError:
            if before:
                with contextlib.suppress(WinError):
                    _set_class(api, devs, info, before)
            raise
        _guids(api, devs.value, info, write=INTERFACE_GUID)
        _restart(api, devs, info)
        return bool(reboot.value)
    finally:
        api.SetupDiDestroyDeviceInfoList(devs)


def _restart(api, devs, info) -> None:  # pragma: no cover - Windows only
    """Stop and start the device: WinUSB reads the interface GUID when it starts."""
    change = PropChange(8, DIF_PROPERTYCHANGE, DICS_PROPCHANGE, DICS_FLAG_GLOBAL, 0)
    _check(
        api.SetupDiSetClassInstallParamsW(
            devs, ctypes.byref(info), ctypes.byref(change), ctypes.sizeof(change)
        ),
        "restart the device",
    )
    _check(
        api.SetupDiCallClassInstaller(DIF_PROPERTYCHANGE, devs, ctypes.byref(info)),
        "restart the device",
    )


def forget(instance: str) -> bool:  # pragma: no cover - Windows only
    """Take a device out and let Windows find its usual driver again (administrator)."""
    tool = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "pnputil.exe")
    reboot = False
    for args in (["/remove-device", instance], ["/scan-devices"]):
        code = subprocess.run(
            [tool, *args], check=False, timeout=120, stdout=subprocess.DEVNULL
        ).returncode
        if code == REBOOT_REQUIRED:
            reboot = True
        elif code:
            raise WinError(code, " ".join(["pnputil", *args]))
    return reboot


def is_admin() -> bool:  # pragma: no cover - Windows only
    return bool(ctypes.WinDLL("shell32").IsUserAnAdmin())


def run_as_admin(argv: list[str]) -> int:  # pragma: no cover - Windows only
    """Start argv after Windows' administrator prompt, wait, return its exit code.
    When it does not start: Windows' error number, CANCELLED for a "no"."""
    info = ExecInfo(cbSize=ctypes.sizeof(ExecInfo))
    info.fMask = 0x00000040 | 0x00000100  # keep the process handle; return when it runs
    info.lpVerb, info.lpFile = "runas", argv[0]
    info.lpParameters = subprocess.list2cmdline(argv[1:])
    info.nShow = 0  # no second window
    shell, kernel = _dll("shell32"), _dll("kernel32")
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        return ctypes.get_last_error() or 1
    process = w.HANDLE(info.hProcess)
    try:
        kernel.WaitForSingleObject(process, 0xFFFFFFFF)
        code = w.DWORD(1)
        kernel.GetExitCodeProcess(process, ctypes.byref(code))
        return code.value
    finally:
        kernel.CloseHandle(process)
