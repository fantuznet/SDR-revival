"""`sdrbox drivers`: which USB devices are radios, what they need, and that only
they are changed. Windows' own part (winusb.py) is replaced by a small PC here;
packaging/windows/check_drivers.py runs the real one."""

import io
from dataclasses import replace

import pytest
from sdrbox.cli import main
from sdrbox.inventory import SimulatedBackend
from sdrbox.winusb import UsbNode, WinError

from sdrbox import extensions, windrivers, winusb

COMPOSITE = UsbNode(
    "USB\\VID_0BDA&PID_2838\\00000101",
    ("USB\\VID_0BDA&PID_2838&REV_0100", "USB\\VID_0BDA&PID_2838"),
    service="usbccgp",
    parent="USB\\ROOT_HUB30\\4&1",
)
STICK = UsbNode(
    "USB\\VID_0BDA&PID_2838&MI_00\\6&2A&0&0000",
    ("USB\\VID_0BDA&PID_2838&REV_0100&MI_00", "USB\\VID_0BDA&PID_2838&MI_00"),
    name="Bulk-In, Interface",
    problem=28,
    parent=COMPOSITE.instance,
)
REMOTE = replace(
    STICK,
    instance="USB\\VID_0BDA&PID_2838&MI_01\\6&2A&0&0001",
    hardware_ids=("USB\\VID_0BDA&PID_2838&MI_01",),
)
AIRSPY = UsbNode(
    "USB\\VID_1D50&PID_60A1\\AIRSPY SN:64D062DC2A5F1234",
    ("USB\\VID_1D50&PID_60A1&REV_0010",),
    service="WinUSB",
    has_guid=True,
)
MOUSE = UsbNode("USB\\VID_046D&PID_C077\\5&1", ("USB\\VID_046D&PID_C077",), service="HidUsb")


class Pc:
    """A Windows PC as far as `sdrbox drivers` sees it."""

    def __init__(self, *nodes):
        self.nodes = {n.instance: n for n in nodes}
        self.admin, self.prompt, self.reboot, self.broken = True, 0, False, None
        self.changed, self.asked_as_admin = [], []

    def usb_nodes(self):
        return list(self.nodes.values())

    def assign_winusb(self, instance):
        self.changed.append(instance)
        if self.broken:
            raise WinError(self.broken, "assign WinUSB")
        node = self.nodes[instance]
        self.nodes[instance] = replace(node, service="WINUSB", problem=0, has_guid=True)
        return self.reboot

    def forget(self, instance):
        self.changed.append(instance)
        self.nodes[instance] = replace(self.nodes[instance], service="", problem=28)
        return self.reboot

    def run_as_admin(self, argv):
        self.asked_as_admin.append(argv)
        if self.prompt:
            return self.prompt
        self.admin = True
        try:
            return main(argv[argv.index("drivers") :], io.StringIO())
        finally:
            self.admin = False


@pytest.fixture
def pc(monkeypatch):
    pc = Pc(COMPOSITE, STICK, REMOTE, AIRSPY, MOUSE)
    monkeypatch.setattr(windrivers, "WINDOWS", True)
    monkeypatch.setattr(winusb, "usb_nodes", pc.usb_nodes)
    monkeypatch.setattr(winusb, "is_admin", lambda: pc.admin)
    monkeypatch.setattr(winusb, "run_as_admin", pc.run_as_admin)
    monkeypatch.setattr(windrivers, "ACTIONS", {"install": pc.assign_winusb, "restore": pc.forget})
    return pc


def drivers(*args):
    out = io.StringIO()
    return main(["drivers", *args], out), out.getvalue()


def test_a_radio_is_found_by_the_function_with_its_samples():
    found = windrivers.radios([COMPOSITE, STICK, REMOTE, AIRSPY, MOUSE])
    assert [(r.name, r.serial) for r in found] == [
        ("Airspy", "AIRSPY SN:64D062DC2A5F1234"),
        ("RTL-SDR", "00000101"),  # from the parent: the function's own name has none
    ]
    assert [r.node for r in found] == [AIRSPY, STICK]


def test_a_radio_without_a_serial_number():
    [radio] = windrivers.radios([replace(STICK, parent="USB\\VID_0BDA&PID_2838\\5&3B&0&2")])
    assert radio.serial == "" and radio.label == "RTL-SDR"


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({}, "needs WinUSB"),
        ({"service": "WINUSB", "problem": 0, "has_guid": True}, "ready"),
        # Windows' driver without the GUID: libusb does not see the device.
        ({"service": "WINUSB", "problem": 0}, "needs WinUSB"),
        ({"service": "WINUSB", "problem": 10, "has_guid": True}, "did not start"),
        ({"service": "libusbK", "problem": 0}, "ready"),  # Zadig's others
        ({"service": "libusb0", "problem": 0}, "ready"),
        (
            {"service": "RTL2832UBDA", "problem": 0, "maker": "Realtek", "name": "DVB-T"},
            "has another driver: Realtek DVB-T",
        ),
    ],
)
def test_the_state_of_a_radio(changes, state):
    [radio] = windrivers.radios([replace(STICK, **changes)])
    assert radio.state.startswith(state)
    assert radio.ready == (state == "ready")


def test_status_lists_radios_and_nothing_else(pc):
    code, out = drivers()
    assert code == 1 and "sdrbox drivers install" in out
    assert "00000101" in out and "needs WinUSB" in out and "ready" in out
    assert "046D" not in out and not pc.changed


def test_install_changes_only_the_radio_that_needs_it(pc):
    code, out = drivers("install", "--yes")
    assert code == 0 and pc.changed == [STICK.instance]
    assert "needs WinUSB" not in out.split("STATE")[-1]
    code, out = drivers("install", "--yes")
    assert code == 0 and "Nothing to do" in out and pc.changed == [STICK.instance]


def test_install_goes_through_the_administrator_prompt(pc):
    pc.admin = False
    code, out = drivers("install", "--yes")
    assert code == 0 and pc.changed == [STICK.instance] and "administrator" in out
    [argv] = pc.asked_as_admin
    assert argv[1:] == ["-I", "-m", "sdrbox", "drivers", "install", "--apply", STICK.instance]


def test_no_permission_changes_nothing(pc):
    pc.admin, pc.prompt = False, winusb.CANCELLED
    code, out = drivers("install", "--yes")
    assert code == 1 and "Nothing changed" in out and not pc.changed


def test_the_administrator_part_touches_only_radios(pc):
    code, out = drivers("install", "--apply", MOUSE.instance, STICK.instance)
    assert code == 1 and "not a radio" in out and pc.changed == [STICK.instance]
    pc.admin = False
    assert drivers("install", "--apply", STICK.instance)[0] == 2
    assert pc.changed == [STICK.instance]


def test_install_asks_first(pc, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda: "")
    code, out = drivers("install")
    assert code == 1 and "[y/N]" in out and "Nothing changed" in out and not pc.changed
    monkeypatch.setattr("builtins.input", lambda: "y")
    assert drivers("install")[0] == 0 and pc.changed


def test_install_says_which_driver_goes(pc):
    pc.nodes[STICK.instance] = replace(
        STICK, service="RTL2832UUSB", problem=0, maker="Realtek", name="USB 2.0 TV"
    )
    _, out = drivers("install", "--yes")
    assert "has Realtek USB 2.0 TV now" in out and "restore" in out


def test_a_serial_that_is_not_there(pc):
    code, out = drivers("install", "--yes", "4711")
    assert code == 2 and "No radio 4711" in out and not pc.changed
    assert drivers("restore", "--yes")[0] == 2 and not pc.changed


def test_windows_refuses(pc):
    pc.broken = 0xE0000203
    code, out = drivers("install", "--yes")
    assert code == 1 and "0xE0000203" in out and "Zadig" in out


def test_windows_wants_a_restart(pc):
    pc.reboot = True
    code, out = drivers("install", "--yes")
    assert code == 0 and "Restart Windows" in out


def test_restore_by_serial(pc):
    drivers("install", "--yes")
    code, out = drivers("restore", "--yes", "00000101")
    assert code == 0 and pc.changed == [STICK.instance] * 2 and "needs WinUSB" in out


def test_no_radio_plugged_in(pc):
    pc.nodes = {MOUSE.instance: MOUSE}
    code, out = drivers("install", "--yes")
    assert code == 1 and "Plug it in" in out


def test_linux_needs_no_driver_step(monkeypatch):
    monkeypatch.setattr(windrivers, "WINDOWS", False)
    code, out = drivers("install", "--yes")
    assert code == 2 and "Only Windows" in out
    assert windrivers.make_extension(None, None, None) is None
    assert windrivers.missing_note() == ""


def test_the_health_check_names_the_radio(pc, monkeypatch):
    [result] = windrivers.health()
    assert result.status == "FAIL" and "RTL-SDR 00000101 needs WinUSB" in result.detail
    assert "Radio drivers" in result.detail
    drivers("install", "--yes")
    assert windrivers.health() == []

    def boom():
        raise WinError(5)

    monkeypatch.setattr(winusb, "usb_nodes", boom)
    assert windrivers.health()[0].status == "WARN"
    assert windrivers.missing_note() == ""


def test_devices_says_that_a_driver_is_missing(pc, monkeypatch):
    monkeypatch.setattr("sdrbox.cli.make_backend", lambda *_: SimulatedBackend([]))
    out = io.StringIO()
    assert main(["devices"], out) == 1
    assert "RTL-SDR 00000101" in out.getvalue() and "Start menu" in out.getvalue()
    pc.nodes = {}
    out = io.StringIO()
    assert main(["devices"], out) == 1 and "plugged in?" in out.getvalue()


def test_the_command_is_registered():
    assert "sdrbox.windrivers" in extensions.FEATURES


def test_winusb_helpers(monkeypatch):
    assert winusb._multi("USB\\A\0USB\\B\0\0".encode("utf-16-le")) == ("USB\\A", "USB\\B")
    assert "0xE0000203" in winusb.describe(0xE0000203)
    assert WinError(-1, "x").code == 0xFFFFFFFF
    monkeypatch.setenv("SYSTEMROOT", "W:")
    assert winusb.winusb_inf().startswith("W:") and winusb.winusb_inf().endswith("winusb.inf")
