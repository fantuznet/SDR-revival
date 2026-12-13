import io
from types import SimpleNamespace

from sdrbox.cli import build_parser

from sdrbox import extensions, rtlserial

THREE = """Found 3 device(s):
  0:  Realtek, RTL2838UHIDIR, SN: 00000001
  1:  Nooelec, NESDR SMArt v5, SN: 00000001
  2:  Realtek, RTL2838UHIDIR, SN: 00000003

Using device 0: Generic RTL2832U OEM
Found Rafael Micro R820T tuner
"""
ONE = """Found 1 device(s):
  0:  Realtek, RTL2838UHIDIR, SN: 00000001
"""


class FakeTools:
    def __init__(self, listing, eeprom=(0, "Configuration successfully written.\n")):
        self.listing, self.eeprom, self.calls = listing, eeprom, []

    def __call__(self, argv, timeout, stdin):
        self.calls.append((list(argv), stdin))
        if argv[0] == "rtl_test":
            return 0, self.listing
        return self.eeprom


def args(action="list", index=None, serial=None, **kw):
    base = {"several": False, "yes": False, "dry_run": False}
    base.update(kw)
    return SimpleNamespace(
        action=action,
        index=index,
        serial=serial,
        rtl_test="rtl_test",
        rtl_eeprom="rtl_eeprom",
        **base,
    )


def test_registered_and_parsed():
    assert "sdrbox.rtlserial" in extensions.FEATURES
    a = build_parser().parse_args(["rtl-serial", "set", "0", "00001090", "--yes"])
    assert (a.action, a.index, a.serial, a.yes) == ("set", 0, "00001090", True)


def test_parse_and_duplicates():
    sticks = rtlserial.parse(THREE)
    assert [(s.index, s.serial) for s in sticks] == [
        (0, "00000001"),
        (1, "00000001"),
        (2, "00000003"),
    ]
    assert sticks[1].vendor == "Nooelec" and sticks[1].product == "NESDR SMArt v5"
    assert rtlserial.duplicates(sticks) == {"00000001": [0, 1]}


def test_list_flags_duplicates():
    out = io.StringIO()
    assert rtlserial.cmd_rtl_serial(args(), out, FakeTools(THREE)) == 0
    assert "Sticks 0, 1 share serial 00000001" in out.getvalue()
    out = io.StringIO()
    assert rtlserial.cmd_rtl_serial(args(), out, FakeTools(ONE)) == 0
    assert "All serials are different" in out.getvalue()


def test_no_stick():
    out = io.StringIO()
    tools = FakeTools("No supported devices found.\n")
    assert rtlserial.cmd_rtl_serial(args(), out, tools) == 1
    assert "No RTL-SDR stick found" in out.getvalue() and "No supported devices" in out.getvalue()


def test_set_writes_with_one_stick_after_confirmation():
    tools = FakeTools(ONE)
    out = io.StringIO()
    code = rtlserial.cmd_rtl_serial(args("set", 0, "00001090"), out, tools, ask=lambda q: "y")
    assert code == 0
    assert tools.calls[-1] == (["rtl_eeprom", "-d", "0", "-s", "00001090"], "y\n")
    assert 'serial: "00001090"' in out.getvalue() and "plug it back in" in out.getvalue()


def test_set_asks_and_can_be_declined():
    tools = FakeTools(ONE)
    out = io.StringIO()
    assert rtlserial.cmd_rtl_serial(args("set", 0, "1090"), out, tools, ask=lambda q: "") == 1
    assert all(c[0][0] != "rtl_eeprom" for c in tools.calls)
    assert "Nothing written" in out.getvalue()


def test_set_refuses_ambiguous_or_bad_requests():
    sticks = rtlserial.parse(THREE)
    assert "3 sticks are plugged in" in rtlserial.check_set(sticks, 0, "00001090", False)
    assert rtlserial.check_set(sticks, 0, "00001090", True) is None
    assert "already used by stick 2" in rtlserial.check_set(sticks, 0, "00000003", True)
    assert "no stick with index 7" in rtlserial.check_set(sticks, 7, "00001090", True)
    assert "1 to 8 letters" in rtlserial.check_set(sticks, 0, "too-long-serial", True)
    assert "already has serial" in rtlserial.check_set(sticks, 2, "00000003", True)
    assert "no RTL-SDR stick" in rtlserial.check_set([], 0, "1", True)


def test_set_dry_run_and_failure():
    tools = FakeTools(ONE)
    out = io.StringIO()
    assert rtlserial.cmd_rtl_serial(args("set", 0, "00000433", dry_run=True), out, tools) == 0
    assert "(dry run) rtl_eeprom -d 0 -s 00000433" in out.getvalue()
    assert all(c[0][0] != "rtl_eeprom" for c in tools.calls)
    busy = FakeTools(ONE, eeprom=(1, "usb_claim_interface error -6\n"))
    out = io.StringIO()
    assert rtlserial.cmd_rtl_serial(args("set", 0, "00000433", yes=True), out, busy) == 1
    assert "usb_claim_interface error -6" in out.getvalue() and "Stop sdrbox" in out.getvalue()
    out = io.StringIO()
    assert rtlserial.cmd_rtl_serial(args("set"), out, FakeTools(ONE)) == 2


def test_real_runner_reports_missing_tool():
    code, text = rtlserial.run(["/nonexistent/rtl_test", "-t"], 5.0)
    assert code == 127 and "cannot run" in text
